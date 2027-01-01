"""TW-794: Der Anmelde-Proxy weist sich mit Adresse und Geheimnis aus, nginx reicht Benutzer nur auf Wunsch weiter."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

import yaml
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter

from apps.collaboration.models import UserProfile
from apps.tasks.models import Task
from config import auth, write_protection
from config.profiles import load_config, resolve_proxy_secret

try:  # gunicorn braucht Unix
    from gunicorn.config import Config
    from gunicorn.http.parser import RequestParser
    from gunicorn.http.wsgi import create
except ImportError:
    RequestParser = None

REPO_ROOT = Path(__file__).resolve().parents[2]
NGINX_CONF = REPO_ROOT / "docker" / "nginx.conf"
SWITCH_SCRIPT = REPO_ROOT / "docker" / "nginx-login-proxy.sh"
PROXY = "192.0.2.1"
STRANGER = "192.0.2.99"
SECRET = "test-proxy-geheimnis-0123456789-abcdef"
HEADER = "X-KIKokon-Proxy-Secret"
GROUPS = {"tw-admins": "ADMIN", "tw-dev": "DEVELOPER"}


class SecretTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create(username="chefin", is_superuser=True)
        UserProfile.objects.create(user=self.admin, display_name="Chefin", role="ADMIN")
        auth._proxy_hint_times.clear()

    def call(self, path="/api/v1/tasks", *, address=PROXY, secret=None, user="chefin", client=None, method="get", **headers):
        sent = {"X-Forwarded-Groups": "tw-admins", "Origin": "http://testserver", **headers}
        if user is not None:
            sent["X-Forwarded-User"] = user
        if secret is not None:
            sent[HEADER] = secret
        extra = {"data": '{"title": "Neu"}', "content_type": "application/json"} if method == "post" else {}
        return getattr(client or Client(), method)(path, headers=sent, REMOTE_ADDR=address, **extra)

    def status(self, **kwargs):
        return self.call("/api/v1/auth/status", **kwargs).json()

    def assert_rejected(self, **kwargs):
        for method in ("get", "post"):
            response = self.call(method=method, **kwargs)
            self.assertEqual((response.status_code, response.json().get("code")), (403, "proxy_access_denied"))
            self.assertNotIn(SECRET, response.content.decode())
        self.assertFalse(Task.objects.exists())
        state = self.status(**kwargs)
        self.assertEqual((state["authenticated"], state["username"], state["role"]), (False, "", ""))
        self.assertTrue(state["access_denied"])


class SecretRules:
    """Gilt in jedem Profil, sobald ein Geheimnis eingerichtet ist."""

    def test_address_and_secret_together_sign_the_user_in(self):
        state = self.status(secret=SECRET)
        self.assertEqual((state["username"], state["role"], state["via"]), ("chefin", "ADMIN", "proxy"))
        self.assertEqual(self.call(secret=SECRET).status_code, 200)

    def test_right_address_without_valid_secret_is_rejected(self):
        for secret in (None, "", " ", "falsch", SECRET[:-1], SECRET + "x", SECRET.upper(), "gehäim"):
            with self.subTest(secret=secret):
                self.assert_rejected(secret=secret)

    def test_right_secret_from_foreign_address_is_rejected(self):
        self.assert_rejected(secret=SECRET, address=STRANGER)

    def test_forwarded_for_does_not_replace_the_sender_address(self):
        self.assert_rejected(secret=SECRET, address=STRANGER, **{"X-Forwarded-For": PROXY})

    def test_doubled_headers_never_count(self):
        # gunicorn verbindet doppelte Header mit Komma, nginx mit Komma und Leerzeichen.
        for joint in (",", ", "):
            for secret in (joint.join((SECRET, SECRET)), joint.join(("falsch", SECRET)), joint.join((SECRET, "falsch"))):
                with self.subTest(secret=secret):
                    self.assert_rejected(secret=secret)
            self.assert_rejected(secret=SECRET, user=joint.join(("anna", "chefin")))

    def test_rejected_header_does_not_fall_back_to_another_identity(self):
        client = Client()
        client.force_login(self.admin)
        token = write_protection.create_token("Test", created_by="chefin", role="ADMIN")["token"]
        extra = {"Authorization": f"Bearer {token}", "X-KIKokon-User": "chefin", "X-KIKokon-Role": "ADMIN"}
        self.assert_rejected(client=client, **extra)
        self.assert_rejected(client=client, secret=SECRET, address=STRANGER, **extra)

    def test_secret_alone_is_no_sign_in(self):
        for user in (None, "", " \t"):
            with self.subTest(user=user):
                self.assertEqual(self.call(secret=SECRET, user=user).status_code, 401)
                self.assertFalse(self.status(secret=SECRET, user=user)["authenticated"])

    def test_foreign_address_without_valid_secret_stays_without_effect(self):
        for secret in (None, "falsch"):
            self.assertEqual(self.call(secret=secret, address=STRANGER).status_code, 401)
            self.assertEqual(self.status(secret=secret, address=STRANGER)["access_denied"], "")

    def test_forwarded_role_is_never_used(self):
        User.objects.create(username="neuling")
        response = self.call(secret=SECRET, user="neuling", **{"X-Forwarded-Groups": "", "X-Forwarded-Role": "ADMIN"})
        self.assertEqual(response.status_code, 403)

    def test_health_answers_despite_rejected_header(self):
        self.assertEqual(self.call("/api/v1/health").status_code, 200)

    def test_unreadable_database_and_missing_secret_stay_a_temporary_error(self):
        with patch.object(write_protection, "_read", side_effect=OperationalError("x")), self.assertLogs("kikokon.api", "ERROR"):
            self.assertEqual(self.call("/api/v1/auth/status").status_code, 503)

    def test_log_names_the_setting_once_and_never_the_secret(self):
        with self.assertLogs("config.auth", "WARNING") as logs:
            for _ in range(3):
                self.call(secret="geheim-falsch")
                self.call(secret=SECRET, address=STRANGER)
        text = "\n".join(logs.output)
        self.assertEqual(len(logs.output), 2, text)
        self.assertIn("KIKOKON_PROXY_SECRET_FILE", text)
        self.assertIn("KIKOKON_TRUSTED_PROXIES", text)
        for value in (SECRET, "geheim-falsch", "chefin"):
            self.assertNotIn(value, text)

    def test_error_page_shows_neither_sent_nor_expected_secret(self):
        request = RequestFactory().get("/", headers={"X-Forwarded-User": "chefin", HEADER: "gesendet-geheim"}, REMOTE_ADDR=PROXY)
        for debug in (True, False):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                try:
                    with patch.object(auth.KIKokonAuth, "_log_proxy_hint", side_effect=RuntimeError("Testfehler")):
                        auth.KIKokonAuth.forwarded_user(request)
                except RuntimeError:
                    kind, error, trace = sys.exc_info()
                    # Ohne den Rahmen dieses Tests, der die Werte selbst enthält
                    reporter = ExceptionReporter(request, kind, error, trace.tb_next)
                pages = reporter.get_traceback_html() + reporter.get_traceback_text()
                self.assertIn("forwarded_user", pages)
                for value in ("gesendet-geheim", SECRET):
                    self.assertNotIn(value, pages)

    def test_comparison_takes_constant_time(self):
        with patch("config.auth.hmac.compare_digest", return_value=False) as compare:
            self.call(secret="falsch")
        self.assertIn(((b"falsch", SECRET.encode()),), compare.call_args_list)


@override_settings(
    KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY],
    KIKOKON_PROXY_GROUP_ROLES=GROUPS, KIKOKON_PROXY_SECRET=SECRET,
)
class OrganisationSecretTests(SecretRules, SecretTestCase):
    @override_settings(KIKOKON_PROXY_SECRET="")
    def test_without_configured_secret_nobody_gets_in(self):
        self.assert_rejected()
        self.assert_rejected(secret="")


@override_settings(
    KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY],
    KIKOKON_PROXY_GROUP_ROLES=GROUPS, KIKOKON_PROXY_SECRET=SECRET,
)
class HomeSecretTests(SecretRules, SecretTestCase):
    @override_settings(KIKOKON_PROXY_SECRET="")
    def test_address_only_keeps_working_with_a_warning_at_startup(self):
        self.assertEqual(self.status()["role"], "ADMIN")
        self.assertEqual(self.status(address=STRANGER)["access_denied"], "")
        with self.assertLogs("config.auth", "WARNING") as logs:
            self.assertTrue(auth.warn_if_proxy_secret_missing())
        self.assertIn("KIKOKON_PROXY_SECRET_FILE", logs.output[0])
        self.assertIn("organisation.md", logs.output[0])

    @override_settings(KIKOKON_PROXY_SECRET="")
    def test_address_only_never_counts_through_nginx(self):
        # nginx reicht mit eingeschaltetem Schalter auch Header eines Browsers weiter, der den Proxy umgeht.
        self.assert_rejected(**{auth.NGINX_SWITCH_HEADER: "on"})
        self.assert_rejected(secret="irgendwas", **{auth.NGINX_SWITCH_HEADER: "on"})

    def test_no_warning_with_secret_or_without_proxy(self):
        with self.assertNoLogs("config.auth", "WARNING"):
            self.assertFalse(auth.warn_if_proxy_secret_missing())
            with override_settings(KIKOKON_PROXY_SECRET="", KIKOKON_TRUSTED_PROXIES=[]):
                self.assertFalse(auth.warn_if_proxy_secret_missing())

    @override_settings(KIKOKON_PROXY_SECRET="", KIKOKON_TRUSTED_PROXIES=[])
    def test_without_proxy_the_headers_stay_without_effect(self):
        client = Client()
        client.force_login(self.admin)
        self.assertEqual(self.call(client=client, secret="egal", user="fremd").status_code, 200)
        self.assertEqual(self.call(secret="egal").status_code, 401)


class SecretFileTests(SimpleTestCase):
    def secret(self, content=None, **env):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "proxy-secret")
            if content is not None:
                path.write_bytes(content if isinstance(content, bytes) else content.encode())
            values = {"KIKOKON_TRUSTED_PROXIES": PROXY, "KIKOKON_PROXY_SECRET_FILE": str(path), **env}
            return resolve_proxy_secret(load_config(environ=values))

    def test_file_is_read_without_the_final_newline(self):
        for content in (SECRET, SECRET + "\n", SECRET + "\r\n"):
            self.assertEqual(self.secret(content), SECRET)

    def test_unusable_file_stops_startup_in_every_profile_without_naming_content(self):
        unusable = (
            None, "", "\n", "zu-kurz", SECRET + "\n" + SECRET, SECRET + "," + SECRET, SECRET + " x",
            "<zufallswert-mit-mindestens-32-zeichen>", "change-me-" + "x" * 40, "ü" * 40, b"\xff" * 40,
        )
        for profile in ("heimserver", "organisation"):
            for content in unusable:
                with self.subTest(profile=profile, content=content):
                    with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_PROXY_SECRET_FILE") as raised:
                        self.secret(content, KIKOKON_PROFILE=profile)
                    self.assertNotIn(SECRET, str(raised.exception))
                    self.assertNotIn("zu-kurz", str(raised.exception))
                    self.assertTrue(raised.exception.__suppress_context__ or raised.exception.__context__ is None)

    def test_secret_is_mandatory_only_in_organisation_and_only_with_proxy(self):
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_PROXY_SECRET_FILE"):
            self.secret(KIKOKON_PROFILE="organisation", KIKOKON_PROXY_SECRET_FILE="")
        self.assertEqual(self.secret(KIKOKON_PROFILE="heimserver", KIKOKON_PROXY_SECRET_FILE=""), "")
        for profile in ("heimserver", "organisation"):
            self.assertEqual(self.secret(KIKOKON_PROFILE=profile, KIKOKON_TRUSTED_PROXIES=""), "")

    def test_django_hides_the_secret_in_error_reports(self):
        clean = SafeExceptionReporterFilter().cleanse_setting
        for name in ("KIKOKON_PROXY_SECRET", "HTTP_X_KIKOKON_PROXY_SECRET"):
            self.assertNotIn(SECRET, str(clean(name, SECRET)))


@skipUnless(RequestParser, "gunicorn läuft nur unter Unix")
class GunicornHeaderTests(SimpleTestCase):
    """Was der Server des Images aus doppelten Headern und Unterstrichen macht."""

    def environ(self, *lines: str) -> dict:
        raw = "\r\n".join(["GET /api/v1/tasks HTTP/1.1", "Host: testserver", *lines, "", ""]).encode()
        config = Config()
        request = next(RequestParser(config, iter([raw]), (PROXY, 1234)))
        return create(request, None, (PROXY, 1234), ("127.0.0.1", 8000), config)[1]

    def test_underscore_spelling_never_reaches_the_application(self):
        environ = self.environ("X_Forwarded_User: chefin", "X-Forwarded_Groups: tw-admins", f"X_KIKokon_Proxy_Secret: {SECRET}",
                               "X_Forwarded_Subject: 3f1c", "X-Forwarded_Name: Chefin", "X_Forwarded_Email: chefin@example.org")
        self.assertEqual([key for key in environ if "FORWARDED" in key or "SECRET" in key], [])

    def test_doubled_headers_are_joined_with_a_comma(self):
        environ = self.environ(
            "X-Forwarded-User: anna", "x-forwarded-user: chefin", f"{HEADER}: falsch", f"{HEADER}: {SECRET}", "X_Forwarded_User: eva",
        )
        self.assertEqual(environ["HTTP_X_FORWARDED_USER"], "anna,chefin")
        self.assertEqual(environ["HTTP_X_KIKOKON_PROXY_SECRET"], f"falsch,{SECRET}")


@override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="")
class NoOpenAccessThroughLoginProxyTests(TestCase):
    def test_missing_user_never_means_open_home_use(self):
        def write(**headers):
            request = RequestFactory().post("/api/v1/tasks", headers=headers)
            return auth.KIKokonAuth()(request)

        with patch("config.write_protection.is_enabled", return_value=False), patch(
            "config.write_protection.is_setup_required", return_value=False
        ):
            self.assertIsNotNone(write())
            self.assertIsNone(write(**{auth.NGINX_SWITCH_HEADER: "on"}))
            self.assertIsNone(write(**{auth.NGINX_SWITCH_HEADER: "on", "X-KIKokon-User": "chefin", "X-KIKokon-Role": "ADMIN"}))


class NginxSwitchTests(SimpleTestCase):
    def switch(self, value: str | None, *, leftover: bool = False, target: str = "login-proxy.inc"):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "switch.sh").write_text(SWITCH_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            if leftover:
                (folder / target).write_text("alt", encoding="utf-8")
            env = {key: val for key, val in os.environ.items() if key != "KIKOKON_LOGIN_PROXY_ENABLED"}
            if value is not None:
                env["KIKOKON_LOGIN_PROXY_ENABLED"] = value
            result = subprocess.run(
                [shutil.which("sh"), "switch.sh", target], cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=30,
            )
            written = folder / target
            return result, written.read_text(encoding="utf-8") if written.is_file() else None

    @skipUnless(shutil.which("sh"), "braucht eine Shell")
    def test_default_and_off_write_nothing_and_remove_leftovers(self):
        for value in (None, "", "false", "False", "0", "no"):
            with self.subTest(value=value):
                result, content = self.switch(value, leftover=True)
                self.assertEqual((result.returncode, content), (0, None), result.stderr)

    @skipUnless(shutil.which("sh"), "braucht eine Shell")
    def test_on_passes_user_groups_and_proof_but_never_a_role(self):
        for value in ("true", "True", "1", "yes"):
            with self.subTest(value=value):
                result, content = self.switch(value)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    re.findall(r"^proxy_set_header (\S+) (\S+);$", content, re.MULTILINE),
                    [
                        ("X-Forwarded-User", "$http_x_forwarded_user"),
                        ("X-Forwarded-Groups", "$http_x_forwarded_groups"),
                        ("X-Forwarded-Subject", "$http_x_forwarded_subject"),
                        ("X-Forwarded-Name", "$http_x_forwarded_name"),
                        ("X-Forwarded-Email", "$http_x_forwarded_email"),
                        ("X-Forwarded-Participant", "$http_x_forwarded_participant"),
                        (HEADER, "$http_x_kikokon_proxy_secret"),
                        (auth.NGINX_SWITCH_HEADER, "on"),
                    ],
                )
                self.assertNotIn("Role", content)

    @skipUnless(shutil.which("sh"), "braucht eine Shell")
    def test_unclear_value_or_unwritable_folder_stops_the_container(self):
        result, content = self.switch("ein")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(content)
        self.assertIn("KIKOKON_LOGIN_PROXY_ENABLED", result.stderr)
        result, _ = self.switch("true", target="fehlt/login-proxy.inc")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("KIKOKON_LOGIN_PROXY_ENABLED", result.stderr)

    def test_every_way_to_the_backend_clears_the_headers_first(self):
        blocks = re.findall(r"location\s+(\S+)\s*\{([^}]*proxy_pass[^}]*)\}", NGINX_CONF.read_text(encoding="utf-8").replace("${", "$"))
        self.assertEqual([name for name, _ in blocks], ["/api/", "/media/"] if blocks else [])
        for name, body in blocks:
            with self.subTest(location=name):
                for header in ("X-Forwarded-User", "X-Forwarded-Role", "X-Forwarded-Groups", "X-Forwarded-Subject",
                               "X-Forwarded-Name", "X-Forwarded-Email", "X-Forwarded-Participant", HEADER):
                    self.assertRegex(body, rf'proxy_set_header {header} "";')
                # Das Sternchen macht die Datei freiwillig: Ohne Schalter und in Vorschauen fehlt sie.
                self.assertIn("include /etc/nginx/conf.d/login-proxy*.inc;", body)

    def test_nginx_never_accepts_underscore_spellings(self):
        for path in (NGINX_CONF, SWITCH_SCRIPT, REPO_ROOT / "docker" / "frontend.Dockerfile"):
            self.assertNotIn("underscores_in_headers on", path.read_text(encoding="utf-8"))

    def test_image_runs_the_switch_after_rendering_the_template(self):
        dockerfile = (REPO_ROOT / "docker" / "frontend.Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY docker/nginx-login-proxy.sh /docker-entrypoint.d/26-nginx-login-proxy.sh", dockerfile)
        self.assertRegex(dockerfile, r"chmod 755 [^\n]*/docker-entrypoint\.d/26-nginx-login-proxy\.sh")


class TemplateTests(SimpleTestCase):
    def documents(self, name):
        return [doc for doc in yaml.safe_load_all((REPO_ROOT / "openshift" / name).read_text(encoding="utf-8")) if doc]

    def test_openshift_mounts_the_secret_as_optional_file(self):
        deployment = next(doc for doc in self.documents("backend-deployment.yaml") if doc["kind"] == "Deployment")
        pod = deployment["spec"]["template"]["spec"]
        volume = next(v for v in pod["volumes"] if v["name"] == "proxy-secret")["secret"]
        # Ohne Anmelde-Proxy gibt es das Secret nicht, der Pod muss trotzdem starten.
        self.assertTrue(volume["optional"])
        mount = next(m for m in pod["containers"][0]["volumeMounts"] if m["name"] == "proxy-secret")
        self.assertTrue(mount["readOnly"])
        example = self.documents("config-secrets.example.yaml")
        config = next(doc for doc in example if doc["kind"] == "ConfigMap")["data"]
        secret = next(doc for doc in example if doc["metadata"]["name"] == volume["secretName"])
        (key,) = secret["stringData"]
        self.assertEqual(config["KIKOKON_PROXY_SECRET_FILE"], f"{mount['mountPath']}/{key}")
        self.assertRegex(secret["stringData"][key], r"^<.*>$")

    def test_openshift_example_is_off_and_trusts_no_network(self):
        config = next(doc for doc in self.documents("config-secrets.example.yaml") if doc["kind"] == "ConfigMap")["data"]
        self.assertNotIn("KIKOKON_TRUSTED_PROXIES", config)
        self.assertEqual(config["KIKOKON_LOGIN_PROXY_ENABLED"], "false")
        frontend = next(doc for doc in self.documents("frontend-deployment.yaml") if doc["kind"] == "Deployment")
        (container,) = frontend["spec"]["template"]["spec"]["containers"]
        switch = next(entry for entry in container["env"] if entry["name"] == "KIKOKON_LOGIN_PROXY_ENABLED")
        self.assertEqual(
            switch["valueFrom"]["configMapKeyRef"],
            {"name": "kikokon-config", "key": "KIKOKON_LOGIN_PROXY_ENABLED", "optional": True},
        )

    def test_compose_addition_uses_a_secret_file_and_leaves_the_base_untouched(self):
        addition = yaml.safe_load((REPO_ROOT / "docker" / "docker-compose.login-proxy.yml").read_text(encoding="utf-8"))
        services = addition["services"]
        self.assertEqual(services["backend"]["secrets"], ["kikokon_proxy_secret"])
        self.assertIn("KIKOKON_PROXY_SECRET_FILE=/run/secrets/kikokon_proxy_secret", services["backend"]["environment"])
        self.assertIn("KIKOKON_LOGIN_PROXY_ENABLED=true", services["frontend"]["environment"])
        # Leer heißt „nicht gesetzt“: Dann entscheidet das Betriebsprofil.
        self.assertIn("KIKOKON_PROXY_ROLE_SOURCE=${KIKOKON_PROXY_ROLE_SOURCE:-}", services["backend"]["environment"])
        example = (REPO_ROOT / "deploy" / "compose.env.example").read_text(encoding="utf-8")
        self.assertIn("\nKIKOKON_PROXY_ROLE_SOURCE=\n", example)
        self.assertNotIn("secrets", services["frontend"])
        self.assertRegex(addition["secrets"]["kikokon_proxy_secret"]["file"], r"^\$\{KIKOKON_PROXY_SECRET_SOURCE:\?")
        for name in ("docker/docker-compose.yml", "docker-compose.portainer.yml"):
            self.assertNotIn("LOGIN_PROXY", (REPO_ROOT / name).read_text(encoding="utf-8"))
