"""TW-869: Fehlversuche dürfen die Worker nicht belegen."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import OperationalError, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings

from config.api import api
from config.test_client import JsonTestClient

from .models import LoginAttempt, SystemSettings


def attempt(name="po-test", endpoint="login", address="192.0.2.1", code="", forwarded="", browser=None, password="po-test"):
    data = {"username": name, "password": password}
    if endpoint == "setup":
        data["setup_code"] = code
    return (browser or Client()).post(
        f"/api/v1/auth/{endpoint}", data, content_type="application/json",
        HTTP_ORIGIN="http://testserver", REMOTE_ADDR=address, HTTP_X_FORWARDED_FOR=forwarded,
    )


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
class LoginLimitTests(TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("apps.system_settings.login_limit.time", return_value=150))
        SystemSettings.get_solo()
        SystemSettings.objects.update(login_address_limit=2, login_pair_limit=1, login_window_seconds=15)

    @patch("config.write_protection.authenticate_account", return_value=None)
    def test_pair_address_and_spoofing(self, check):
        self.assertEqual(attempt().status_code, 401)
        blocked = attempt("PO-test", forwarded="192.0.2.2")
        self.assertEqual(blocked.status_code, 429)
        self.assertIn(blocked["Retry-After"], blocked.json()["detail"])
        self.assertEqual(attempt("po-test2").status_code, 401)
        self.assertEqual(attempt("po-test3").status_code, 429)
        self.assertEqual(attempt(address="192.0.2.2").status_code, 401)
        self.assertEqual(check.call_count, 3)

    @patch("config.write_protection.verify_setup_code", return_value=False)
    def test_setup_even_with_changing_names(self, verify):
        self.assertEqual(attempt(endpoint="setup", code="po-test").status_code, 403)
        self.assertEqual(attempt("po-test2", endpoint="setup").status_code, 429)
        self.assertEqual(attempt(endpoint="setup", code="po-test").status_code, 429)
        verify.assert_called_once()

    @override_settings(KIKOKON_TRUSTED_PROXIES=["192.0.2.1"])
    @patch("config.write_protection.authenticate_account", return_value=None)
    def test_trusted_proxy_uses_last_hop(self, check):
        self.assertEqual(attempt(forwarded="192.0.2.2").status_code, 401)
        self.assertEqual(attempt(forwarded="192.0.2.3, 192.0.2.2").status_code, 429)
        self.assertEqual(attempt(forwarded="192.0.2.3").status_code, 401)

    def known_browser(self):
        browser = Client()
        self.assertEqual(attempt(browser=browser).status_code, 200)
        self.assertEqual(attempt(endpoint="logout", browser=browser).status_code, 200)
        return browser

    def test_known_browser_behind_blocked_proxy(self):
        User.objects.create_user(username="po-test", password="po-test")
        browser = self.known_browser()
        self.assertEqual(attempt(password="po-test2").status_code, 401)
        self.assertEqual(attempt("po-test2").status_code, 401)
        self.assertEqual(attempt().status_code, 429)
        self.assertEqual(attempt(browser=browser).status_code, 200)

    def test_device_limit_is_independent_of_address_and_other_browsers(self):
        User.objects.create_user(username="po-test", password="po-test")
        first, second = self.known_browser(), self.known_browser()
        self.assertIn("kikokon_device", first.cookies)
        self.assertEqual(attempt(browser=first, password="po-test2").status_code, 401)
        self.assertEqual(attempt(browser=first, address="192.0.2.2").status_code, 429)
        self.assertEqual(attempt(browser=second).status_code, 200)
        self.assertEqual(attempt().status_code, 200)

    def test_foreign_or_invalid_device(self):
        User.objects.create_user(username="po-test", password="po-test")
        browser = self.known_browser()
        self.assertIn("kikokon_device", browser.cookies)
        self.assertEqual(attempt("po-test2").status_code, 401)
        self.assertEqual(attempt("po-test2", browser=browser).status_code, 429)
        self.assertEqual(attempt(password="po-test2").status_code, 401)
        blocked = attempt()
        with patch("django.core.signing.time.time", return_value=4102444800):
            self.assertEqual(attempt(browser=browser).status_code, 429)
        browser.cookies["kikokon_device"] = browser.cookies["kikokon_device"].value + "x"
        response = attempt(browser=browser)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.content, blocked.content)

    @override_settings(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_PATH="/po-test/")
    def test_device_cookie_attributes(self):
        User.objects.create_user(username="po-test", password="po-test")
        response = attempt()
        self.assertIn("kikokon_device", response.cookies)
        cookie = response.cookies["kikokon_device"]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/po-test/")
        self.assertEqual(cookie["max-age"], 365 * 86400)

    @patch("config.write_protection.authenticate_account", return_value=None)
    def test_ipv6_network(self, check):
        self.assertEqual(attempt(address="2001:db8::1").status_code, 401)
        self.assertEqual(attempt(address="2001:db8::2").status_code, 429)
        self.assertEqual(attempt(address="2001:db8:0:1::1").status_code, 401)

    def test_expiry_and_success_behind_shared_proxy(self):
        User.objects.create_user(username="po-test", password="po-test")
        with patch("config.write_protection.authenticate_account", return_value=None):
            self.assertEqual(attempt().status_code, 401)
            self.assertEqual(attempt("po-test2").status_code, 401)
        self.clock.return_value = 164
        self.assertEqual(attempt()["Retry-After"], "1")
        self.clock.return_value = 165
        self.assertEqual(attempt().status_code, 200)
        self.assertEqual(attempt().status_code, 200)
        self.assertFalse(LoginAttempt.objects.filter(expires__lte=165).exists())
        for row in LoginAttempt.objects.all():
            self.assertRegex(row.key, r"^[0-9a-f]{64}$")
            self.assertEqual(row.count, 0)

    def test_equivalent_failures(self):
        from django.contrib.auth.hashers import PBKDF2PasswordHasher

        User.objects.create_user(username="po-test", password="po-test2")
        User.objects.create_user(username="po-test2", is_active=False, password="po-test")
        SystemSettings.objects.update(login_address_limit=5)
        with patch.object(PBKDF2PasswordHasher, "verify", return_value=False) as verify:
            responses = [attempt(name) for name in ("po-test", "po-test2", "po-test3")]
        self.assertEqual(verify.call_count, 3)
        self.assertEqual({r.status_code for r in responses}, {401})
        self.assertEqual(len({r.content for r in responses}), 1)

    @patch("config.write_protection.authenticate_account", return_value=None)
    def test_locked(self, check):
        with patch.object(SystemSettings.objects, "filter", side_effect=OperationalError):
            self.assertEqual(attempt().status_code, 503)
        with patch.object(LoginAttempt.objects, "bulk_create", side_effect=OperationalError):
            self.assertEqual(attempt().status_code, 503)
            self.assertEqual(attempt(endpoint="setup", code="po-test").status_code, 503)
        check.assert_not_called()

    @patch("config.write_protection.start_session", side_effect=OperationalError)
    def test_locked_session(self, start):
        account = {"username": "po-test", "role": "ADMIN"}
        with patch("config.write_protection.authenticate_account", return_value=account):
            self.assertEqual(attempt().status_code, 503)
        with patch("config.write_protection.complete_initial_setup", return_value=account):
            self.assertEqual(attempt(endpoint="setup", address="127.0.0.1").status_code, 503)

    def test_settings(self):
        client = JsonTestClient.as_user(api, "po-test", admin=True)
        values = {"login_address_limit": 20, "login_pair_limit": 4, "login_window_seconds": 10}
        self.assertEqual(client.put("/settings/", json=values).status_code, 200)
        saved = client.get("/settings/").json()
        for field, value in values.items():
            self.assertEqual(saved[field], value)
            for invalid in (0, 100000):
                self.assertEqual(client.put("/settings/", json={field: invalid}).status_code, 422)
        reset = client.post("/settings/reset").json()
        self.assertEqual([reset[field] for field in values], [30, 5, 15])


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
class WorkerTests(TransactionTestCase):
    @patch("config.write_protection.authenticate_account", return_value=None)
    def test_health_during_failed_logins(self, check):
        SystemSettings.get_solo()
        self.enterContext(patch("apps.system_settings.login_limit.time", return_value=150))
        SystemSettings.objects.update(login_pair_limit=1)
        self.client.get("/api/v1/health")

        def send(login):
            try:
                return attempt() if login else Client().get("/api/v1/health")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            start = monotonic()
            failures = [workers.submit(send, True) for _ in range(10)]
            health = workers.submit(send, False).result()
            self.assertEqual(health.status_code, 200)
            self.assertLess(monotonic() - start, 1)
            statuses = [job.result().status_code for job in failures]
            self.assertEqual(statuses.count(401), 1)
            self.assertTrue(set(statuses) <= {401, 429, 503})
            check.assert_called_once()
