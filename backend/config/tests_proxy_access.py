"""TW-793: Zugang über den Anmelde-Proxy nur für freigegebene, nicht gesperrte Konten."""
import json
import unicodedata
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from ninja.errors import HttpError

from apps.collaboration.models import UserProfile
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config import write_protection
from config import auth
from config.auth import KIKokonAuth
from config.profiles import load_config, parse_proxy_group_roles, proxy_role_source, resolve_proxy_role_source

PROXY = "192.0.2.1"
SECRET = "test-proxy-geheimnis-0123456789-abcdef"
PASSWORD = "sicheres-passwort"
GROUPS = {"tw-po": "PRODUCT_OWNER", "tw-dev": "DEVELOPER", "tw-admins": "ADMIN"}
ACCOUNT_QUERY = "config.auth.User.objects.select_related"
DB_ERROR = OperationalError('connection to server at "db.example.org" failed: SELECT auth_user')


class ProxyTestCase(TestCase):
    def setUp(self):
        # Die Drosselung der Meldungen gilt je Prozess: Reste anderer Tests würden hier Meldungen unterdrücken.
        auth._proxy_hint_times.clear()
        auth._proxy_denied_times.clear()
        self.anna = self.account("anna", "DEVELOPER")

    def account(self, username, role=None, **extra):
        user = User.objects.create(username=username, **extra)
        if role:
            UserProfile.objects.create(user=user, display_name=username.title(), role=role)
        return user

    def headers(self, user, groups=None):
        result = {"X-Forwarded-User": user, "Origin": "http://testserver", "X-KIKokon-Proxy-Secret": SECRET}
        if groups is not None:
            result["X-Forwarded-Groups"] = groups
        return result

    def read(self, user, groups=None, path="/api/v1/tasks", **headers):
        return self.client.get(path, headers={**self.headers(user, groups), **headers}, REMOTE_ADDR=PROXY)

    def write(self, user, groups=None, **headers):
        client = Client()
        return client.post(
            "/api/v1/tasks", data=json.dumps({"title": "Neu"}), content_type="application/json",
            headers={**self.headers(user, groups), **headers}, REMOTE_ADDR=PROXY,
        )

    def status(self, user, groups=None):
        return self.read(user, groups, "/api/v1/auth/status").json()

    def assert_denied(self, user, groups=None, status_code=403, **headers):
        for response in (self.read(user, groups, **headers), self.write(user, groups, **headers)):
            self.assertEqual(response.status_code, status_code, response.content)
            self.assertEqual(response.json()["code"], "proxy_access_denied")
        self.assertFalse(Task.objects.exists())
        self.assertEqual(self.read(user, groups, "/api/v1/openapi.json", **headers).status_code, status_code)
        state = self.status(user, groups)
        if status_code == 503:
            # Vorübergehend: Die Oberfläche behält ihren Stand, statt die Seite auszuhängen.
            self.assertEqual(self.read(user, groups, "/api/v1/auth/status").status_code, 503)
            self.assertEqual(state, response.json())
            return
        self.assertEqual((state["authenticated"], state["role"], state["username"]), (False, "", ""))
        self.assertEqual(state["access_denied"], response.json()["detail"])


@override_settings(
    KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_GROUP_ROLES=GROUPS,
)
class ProxyAccessHomeTests(ProxyTestCase):
    def test_locked_account_is_denied_even_as_admin_with_group(self):
        self.account("gesperrt", "ADMIN", is_active=False)
        for name in ("gesperrt", "GESPERRT"):
            with self.subTest(name=name):
                self.assert_denied(name, "tw-admins")

    def test_locked_account_with_umlaut_is_recognised_in_utf8_header(self):
        self.account("jörg", "ADMIN", is_active=False)
        # WSGI liefert die UTF-8-Bytes des Proxys als Latin-1-Text.
        self.assert_denied("jörg".encode().decode("latin-1"), "tw-admins")

    def test_locked_account_is_recognised_in_any_unicode_spelling(self):
        for stored, sent in (
            ("jörg", "JÖRG"), ("gésperrt", "GÉSPERRT"), ("straße", "STRASSE"),
            (unicodedata.normalize("NFD", "zoé"), "zoé"), ("müller", unicodedata.normalize("NFD", "Müller")),
        ):
            self.account(stored, "ADMIN", is_active=False)
            with self.subTest(sent=sent):
                self.assert_denied(sent.encode().decode("latin-1"), "tw-admins")

    def test_exact_name_wins_and_ambiguous_spelling_is_denied(self):
        self.account("Jörg", "ADMIN")
        self.assertEqual(self.status("JÖRG".encode().decode("latin-1"))["username"], "Jörg")
        self.account("jörg", "OPERATOR")
        self.assertEqual(self.status("jörg".encode().decode("latin-1"))["role"], "OPERATOR")
        self.assertEqual(self.status("Jörg".encode().decode("latin-1"))["role"], "ADMIN")
        self.assert_denied("JÖRG".encode().decode("latin-1"), "tw-admins")

    def test_unusual_characters_in_user_name_are_denied(self):
        for name in ("anna,chefin", "anna, anna", "anna，x", "anna\u200b", "\u200b", "an\u00adna", "anna\x07", "\x1f",
                     "anna\u202e", "anna\ufe0f", "anna\u3164", "anna\u2028"):
            with self.subTest(name=ascii(name)):
                self.assert_denied(name.encode().decode("latin-1"), "tw-admins")
        self.assertEqual(self.status("dr. neu-ling@example.org", "tw-dev")["role"], "DEVELOPER")

    def test_names_that_look_like_an_api_token_are_denied(self):
        for name in ("anna (API-Token „CI“)", "anna (API-Token)", "anna (api-token x)", "anna(API-Token)", "(API-Token)"):
            with self.subTest(name=name):
                self.assert_denied(name.encode().decode("latin-1"), "tw-admins")
        self.assertEqual(self.status("api-token", "tw-dev")["role"], "DEVELOPER")

    def test_only_a_comma_separates_groups(self):
        self.assertEqual(self.status("neuling", "tw-dev, tw-admins")["role"], "ADMIN")
        for groups in ("fremd;tw-admins", "tw-admins;fremd", ";tw-admins"):
            with self.subTest(groups=groups):
                self.assert_denied("neuling", groups)
        with override_settings(KIKOKON_PROXY_GROUP_ROLES={"team;a": "OPERATOR"}):
            self.assertEqual(self.status("neuling", "team;a")["role"], "OPERATOR")

    def test_unicode_whitespace_cannot_bypass_the_lock(self):
        self.account("gesperrt", "ADMIN", is_active=False)
        for space in "\u00a0\u1680\u2003\u2009\u202f\u205f\u3000\u0085":
            for name in (f"gesperrt{space}", f"{space}gesperrt", f"ge{space}sperrt", f"gesperrt {space} ", space):
                with self.subTest(name=ascii(name)):
                    self.assert_denied(name.encode().decode("latin-1"), "tw-admins")
        # Einzelnes Byte, das kein gültiges UTF-8 ist
        for name in ("gesperrt\xa0", "\xa0gesperrt"):
            with self.subTest(name=ascii(name)):
                self.assert_denied(name, "tw-admins")
        self.assert_denied(" \tgesperrt \t", "tw-admins")

    def test_similar_name_never_gets_a_foreign_account(self):
        self.account("weiss", "ADMIN")
        self.assert_denied("weiß".encode().decode("latin-1"))
        state = self.status("weiß".encode().decode("latin-1"), "tw-dev")
        self.assertEqual((state["username"], state["role"]), ("weiß", "DEVELOPER"))
        self.account("kim-fass", "ADMIN")
        # Langes s, Kelvin-K, Ligatur und Vollbreite: abgewiesen, auch mit Gruppe
        for name in ("wei\u017fs", "\u212aim-fass", "kim-fa\u017f\u017f", "\uff57eiss", "o\ufb03ce", "\u212bsa"):
            for groups in (None, "tw-dev"):
                with self.subTest(name=ascii(name), groups=groups):
                    self.assert_denied(name.encode().decode("latin-1"), groups)
        self.assertEqual(self.status("WEISS")["username"], "weiss")

    def test_stored_compatibility_name_is_not_given_to_a_similar_user(self):
        self.account("\u212aim", "ADMIN")
        self.assert_denied("kim")
        self.assertEqual(self.status("kim", "tw-dev")["username"], "kim")

    def test_locked_account_wins_over_same_name_in_other_case(self):
        self.account("Anna", "ADMIN", is_active=False)
        self.assert_denied("anna")

    def test_without_group_and_profile_no_access(self):
        self.account("ohneprofil", is_superuser=True)
        for name in ("neuling", "ohneprofil", "admin"):
            for groups in (None, "", "fremde-gruppe"):
                with self.subTest(name=name, groups=groups):
                    self.assert_denied(name, groups)

    def test_denied_user_cannot_fall_back_to_comfort_headers_session_or_token(self):
        self.assertFalse(write_protection.is_enabled())
        admin = self.account("chef", "ADMIN")
        admin.set_password(PASSWORD)
        admin.save()
        token = write_protection.create_token("Test", created_by="chef", role="ADMIN")["token"]
        self.client.force_login(admin)
        self.assert_denied("neuling", **{
            "X-KIKokon-User": "chef", "X-KIKokon-Role": "ADMIN", "Authorization": f"Bearer {token}",
        })

    def test_profile_has_priority_and_group_only_fills_the_gap(self):
        self.assertEqual(self.status("anna", "tw-admins")["role"], "DEVELOPER")
        self.assertEqual(self.status("anna")["role"], "DEVELOPER")
        self.assertEqual(self.status("neuling", "tw-po")["role"], "PRODUCT_OWNER")
        self.assertEqual(self.status("anna")["access_denied"], "")

    @override_settings(KIKOKON_PROXY_ROLE_SOURCE="group")
    def test_group_priority_can_be_enabled(self):
        self.assertEqual(self.status("anna", "tw-admins")["role"], "ADMIN")
        self.assert_denied("anna")

    def test_database_error_denies_without_internal_details(self):
        self.account("chefin", "ADMIN")
        with patch("config.auth.User.objects.values_list", side_effect=DB_ERROR), self.assertLogs("config.auth", "ERROR"):
            self.assert_denied("chefin", "tw-admins", status_code=503)
        with patch(ACCOUNT_QUERY, side_effect=DB_ERROR), self.assertLogs(level="WARNING") as logs:
            self.assert_denied("chefin", "tw-admins", status_code=503)
            text = self.read("chefin", "tw-admins").content.decode() + str(self.status("chefin")) + "\n".join(logs.output)
        self.assertIn("OperationalError", text)
        for secret in ("db.example.org", "SELECT", "Traceback"):
            self.assertNotIn(secret, text)

    def test_status_is_unavailable_when_settings_are_unreadable(self):
        with patch.object(write_protection, "_read", side_effect=DB_ERROR), self.assertLogs("kikokon.api", "ERROR") as logs:
            response = self.read("anna", path="/api/v1/auth/status")
            self.assertEqual((response.status_code, response.json()["code"]), (503, "proxy_access_denied"))
            self.assertEqual(self.client.get("/api/v1/auth/status").json()["access_denied"], "")
        self.assertNotIn("db.example.org", "\n".join(logs.output))

    def test_health_stays_reachable_for_denied_user(self):
        self.assertEqual(self.read("neuling", path="/api/v1/health").status_code, 200)


@override_settings(
    KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_GROUP_ROLES=GROUPS,
    KIKOKON_PROXY_SECRET=SECRET,
)
class ProxyAccessOrganisationTests(ProxyTestCase):
    def test_removed_group_takes_effect_on_next_request(self):
        self.account("chefin", "ADMIN")
        self.assertEqual(self.read("chefin", "tw-po,tw-dev").status_code, 200)
        self.assertEqual(self.status("chefin", "tw-po,tw-dev")["role"], "PRODUCT_OWNER")
        self.assertEqual(self.status("chefin", "tw-dev")["role"], "DEVELOPER")
        # Dieselbe Browser-Sitzung, Gruppe entzogen: Die Rolle ADMIN im Profil hilft nicht.
        self.assert_denied("chefin", "")
        self.assert_denied("chefin")

    def test_locked_account_and_unknown_user_are_denied(self):
        User.objects.filter(pk=self.anna.pk).update(is_active=False)
        self.assert_denied("anna", "tw-admins")
        self.assert_denied("neuling")

    @override_settings(KIKOKON_PROXY_ROLE_SOURCE="profile")
    def test_profile_priority_can_be_enabled(self):
        self.assertEqual(self.status("anna", "tw-admins")["role"], "DEVELOPER")
        self.assertEqual(self.status("anna")["role"], "DEVELOPER")

    @override_settings(KIKOKON_PROXY_GROUP_ROLES={})
    def test_without_any_group_mapping_the_profile_decides(self):
        self.assertEqual(self.status("anna", "tw-admins")["role"], "DEVELOPER")
        self.assert_denied("neuling", "tw-admins")


@override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
class LoginWithoutProxyTests(TestCase):
    """Passwort-Anmeldung und API-Token bleiben ohne Proxy unverändert."""

    def test_password_session_and_token(self):
        write_protection.create_account("morgan", PASSWORD, role="PRODUCT_OWNER")
        login = self.client.post(
            "/api/v1/auth/login", data=json.dumps({"username": "morgan", "password": PASSWORD}),
            content_type="application/json", headers={"Origin": "http://testserver"},
        )
        self.assertEqual((login.json()["via"], login.json()["role"]), ("session", "PRODUCT_OWNER"))
        # Header ohne vertrauten Proxy bleiben wirkungslos und sperren niemanden aus.
        forged = {"X-Forwarded-User": "neuling", "X-Forwarded-Groups": "tw-admins"}
        self.assertEqual(self.client.get("/api/v1/tasks", headers=forged).status_code, 200)
        token = write_protection.create_token("Worker", created_by="morgan", role="DEVELOPER")["token"]
        response = Client().get("/api/v1/auth/status", headers={"Authorization": f"Bearer {token}", **forged})
        self.assertEqual((response.json()["via"], response.json()["role"]), ("token", "DEVELOPER"))

    def test_django_session_database_error_denies(self):
        user = User.objects.create(username="chef", is_superuser=True)
        self.client.force_login(user)
        SystemSettings.get_solo()
        self.assertEqual(self.client.get("/api/v1/tasks").status_code, 200)
        with patch.object(KIKokonAuth, "_find_accounts", side_effect=DB_ERROR), self.assertLogs("config.auth", "ERROR") as logs:
            self.assertEqual(self.client.get("/api/v1/tasks").status_code, 401)
        self.assertNotIn("db.example.org", "\n".join(logs.output))

    def test_only_proxy_and_fixed_token_count_in_the_organisation_profile(self):
        """Sonst ginge ein Passwort in KIKokon am Anmeldedienst vorbei."""
        write_protection.create_account("chef", PASSWORD, role="ADMIN")
        User.objects.filter(username="chef").update(is_staff=True, is_superuser=True)
        self.client.force_login(User.objects.get(username="chef"))
        self.assertEqual(self.client.get("/api/v1/tasks").status_code, 200)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        proxy = {"KIKOKON_TRUSTED_PROXIES": [PROXY], "KIKOKON_PROXY_SECRET": SECRET}
        for extra in ({}, proxy):
            with self.subTest(extra=extra), override_settings(
                KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="fester-test-token", KIKOKON_API_TOKEN_ROLE="ADMIN", **extra
            ):
                self.assertEqual(self.client.get("/api/v1/tasks").status_code, 401)
                self.assertFalse(self.client.get("/api/v1/auth/status").json()["authenticated"])
                for path in ("/admin/", "/admin/login/", "/admin/auth/user/"):
                    self.assertEqual(self.client.get(path).status_code, 404, path)
                admin_login = Client().post("/admin/login/", {"username": "chef", "password": PASSWORD})
                self.assertEqual((admin_login.status_code, admin_login.cookies), (404, {}))
                token = {"Authorization": "Bearer fester-test-token"}
                self.assertEqual(Client().get("/api/v1/tasks", headers=token).status_code, 200)
                self.assertEqual(Client().get("/api/v1/health").status_code, 200)

    def test_citizens_from_an_openid_proxy_never_get_access(self):
        with override_settings(
            KIKOKON_PROFILE="organisation", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_SECRET=SECRET,
            KIKOKON_PROXY_GROUP_ROLES=GROUPS, KIKOKON_PROXY_IDENTITY_HEADERS=True, KIKOKON_PROXY_CREATE_ACCOUNTS=True,
        ):
            for name in ("[citizen]", "[Citizen]", "&#91;citizen&#93;"):
                headers = {
                    "X-Forwarded-User": name, "X-Forwarded-Subject": "kennung-1", "X-Forwarded-Groups": "tw-admins",
                    "X-KIKokon-Proxy-Secret": SECRET,
                }
                response = self.client.get("/api/v1/tasks", headers=headers, REMOTE_ADDR=PROXY)
                self.assertEqual((response.status_code, response.json()["code"]), (403, "proxy_access_denied"), name)
        self.assertFalse(User.objects.exists())

    def test_password_login_is_refused_without_checking_in_the_organisation_profile(self):
        write_protection.create_account("morgan", PASSWORD, role="ADMIN")
        with override_settings(KIKOKON_PROFILE="organisation"), patch.object(write_protection, "authenticate_account") as check:
            for name, password in (("morgan", PASSWORD), ("morgan", "falsch"), ("unbekannt", "falsch")):
                response = self.client.post(
                    "/api/v1/auth/login", data=json.dumps({"username": name, "password": password}),
                    content_type="application/json", headers={"Origin": "http://testserver"},
                )
                self.assertEqual(response.status_code, 403)
                self.assertIn("Anmeldedienst", response.json()["detail"])
                self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        check.assert_not_called()

    def test_django_session_never_takes_a_similar_account(self):
        """Zwei Konten, nur in der Schreibweise verschieden: Es zählt das angemeldete, nicht das ältere."""
        first = User.objects.create(username="Anna")
        UserProfile.objects.create(user=first, display_name="Erste", role="ADMIN")
        second = User.objects.create(username="anna")
        UserProfile.objects.create(user=second, display_name="Zweite", role="DEVELOPER")
        self.client.force_login(second)
        status = self.client.get("/api/v1/auth/status").json()
        self.assertEqual((status["username"], status["role"]), ("anna", "DEVELOPER"))

    @override_settings(WEBHOOK_SECRET="test-webhook-geheimnis")
    def test_webhook_secret_with_umlaut_is_rejected(self):
        for provided in ("geheimnis-für-test", "falsch"):
            with self.subTest(provided=provided), self.assertRaises(HttpError) as caught:
                auth.verify_webhook_secret(RequestFactory().post("/", HTTP_X_WEBHOOK_SECRET=provided))
            self.assertEqual(caught.exception.status_code, 401)


@override_settings(
    KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_GROUP_ROLES=GROUPS,
)
class ProxyDenialLogTests(ProxyTestCase):
    """Abgelehnte Anmeldungen stehen gedrosselt mit Name und Grund im Log (TW-794)."""

    def setUp(self):
        super().setUp()
        auth._proxy_denied_times.clear()
        self.addCleanup(auth._proxy_denied_times.clear)

    def denials(self, *calls):
        with self.assertLogs("config.auth", "WARNING") as logs:
            auth.logger.warning("Ende")
            for call in calls:
                call()
        return [record.getMessage() for record in logs.records][1:]

    def test_name_and_reason_are_logged_once_per_minute(self):
        self.account("gesperrt", "ADMIN", is_active=False)
        lines = self.denials(
            lambda: self.status("gesperrt", "geheime-gruppe"), lambda: self.read("gesperrt", "geheime-gruppe"),
            lambda: self.write("GESPERRT", "geheime-gruppe"), lambda: self.status("neuling", "geheime-gruppe"),
        )
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("„gesperrt“", lines[0])
        self.assertIn("ist gesperrt", lines[0])
        self.assertIn("„neuling“", lines[1])
        self.assertIn("keine Rolle", lines[1])
        for secret in ("geheime-gruppe", SECRET):
            self.assertNotIn(secret, "\n".join(lines))
        with patch("config.auth.time.monotonic", return_value=auth.time.monotonic() + 61):
            self.assertEqual(len(self.denials(lambda: self.status("gesperrt"))), 1)

    def test_name_cannot_forge_log_lines(self):
        names = ("anna\r\nERROR gefälscht", "anna\u2028zeile", "anna\u202ex", "anna\x1b[31m", "x" * 5000)
        lines = self.denials(*(lambda n=n: self.status(n.encode().decode("latin-1")) for n in names))
        self.assertEqual(len(lines), len(names))
        for line in lines:
            self.assertTrue(line.isprintable(), ascii(line))
            self.assertLess(len(line), 400)

    def test_many_different_names_do_not_fill_the_log(self):
        lines = self.denials(*(lambda n=n: self.status(f"fremd-{n}") for n in range(auth.PROXY_DENIED_LOG_LIMIT + 10)))
        self.assertEqual(len(lines), auth.PROXY_DENIED_LOG_LIMIT + 1)
        self.assertIn("weitere", lines[-1])

    def test_successful_sign_in_is_not_logged(self):
        self.assertEqual(self.denials(lambda: self.status("anna")), [])


class ProxyRoleSourceConfigTests(SimpleTestCase):
    def source(self, **env):
        return resolve_proxy_role_source(load_config(environ={"KIKOKON_TRUSTED_PROXIES": PROXY, **env}))

    def test_without_proxy_nothing_stops_startup(self):
        for env in ({"KIKOKON_PROXY_GROUP_ROLES": "kaputt"}, {"KIKOKON_PROXY_ROLE_SOURCE": "gruppe"}):
            with self.subTest(env=env):
                self.assertEqual(self.source(KIKOKON_PROFILE="organisation", KIKOKON_TRUSTED_PROXIES="", **env), "group")

    def test_defaults_per_profile_and_override(self):
        self.assertEqual(self.source(KIKOKON_PROFILE="organisation"), "group")
        for profile in ("heimserver", "entwicklung"):
            self.assertEqual(self.source(KIKOKON_PROFILE=profile), "profile")
            self.assertEqual(self.source(KIKOKON_PROFILE=profile, KIKOKON_PROXY_ROLE_SOURCE=""), "profile")
        self.assertEqual(self.source(KIKOKON_PROFILE="organisation", KIKOKON_PROXY_ROLE_SOURCE=""), "group")
        self.assertEqual(self.source(KIKOKON_PROFILE="organisation", KIKOKON_PROXY_ROLE_SOURCE=" Profile "), "profile")
        self.assertEqual(self.source(KIKOKON_PROFILE="heimserver", KIKOKON_PROXY_ROLE_SOURCE="group"), "group")
        self.assertEqual(settings.KIKOKON_PROXY_ROLE_SOURCE, proxy_role_source())

    def test_unknown_value_stops_startup(self):
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_PROXY_ROLE_SOURCE"):
            self.source(KIKOKON_PROXY_ROLE_SOURCE="gruppe")

    def test_unreadable_group_mapping_stops_startup_only_with_group_priority(self):
        broken = {"KIKOKON_PROXY_GROUP_ROLES": '{"tw-admins": '}
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_PROXY_GROUP_ROLES"):
            self.source(KIKOKON_PROFILE="organisation", **broken)
        self.assertEqual(self.source(KIKOKON_PROFILE="heimserver", **broken), "profile")
        for useless in ("tw-admins=ADMINISTRATOR", "tw-admins", '["tw-admins"]', {"tw-admins": None}):
            with self.subTest(useless=useless), self.assertRaisesRegex(ImproperlyConfigured, "gültige Rolle") as raised:
                self.source(KIKOKON_PROFILE="organisation", KIKOKON_PROXY_GROUP_ROLES=useless)
            self.assertNotIn("tw-admins", str(raised.exception))
        for valid in ("tw-dev=DEVELOPER,tw-admins=ADMINISTRATOR", "", "{}", '{"tw-admins": "ADMIN"}', "tw-admins=ADMIN"):
            self.assertEqual(self.source(KIKOKON_PROFILE="organisation", KIKOKON_PROXY_GROUP_ROLES=valid), "group")

    def test_useless_entries_are_counted_and_reported_without_their_value(self):
        roles, unusable = parse_proxy_group_roles("tw-dev=developer, geheim-gruppe=ADMINISTRATOR, geheim-rest,")
        self.assertEqual((roles, unusable), ({"tw-dev": "DEVELOPER"}, 2))
        with override_settings(
            KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_GROUP_ROLES=roles, KIKOKON_PROXY_GROUP_ROLES_UNUSABLE=unusable,
        ):
            with self.assertLogs("config.auth", "WARNING") as logs:
                self.assertTrue(auth.warn_if_proxy_roles_incomplete())
        text = "\n".join(logs.output)
        self.assertIn("KIKOKON_PROXY_GROUP_ROLES", text)
        self.assertIn("2", text)
        self.assertNotIn("geheim", text)

    def test_missing_mapping_is_reported_only_for_group_priority_with_proxy(self):
        def warned(**values):
            base = {"KIKOKON_PROFILE": "organisation", "KIKOKON_TRUSTED_PROXIES": [PROXY], "KIKOKON_PROXY_GROUP_ROLES": {}}
            with override_settings(**{**base, **values}):
                return auth.warn_if_proxy_roles_incomplete()

        with self.assertLogs("config.auth", "WARNING") as logs:
            self.assertTrue(warned())
        self.assertIn("KIKOKON_PROXY_GROUP_ROLES", logs.output[0])
        with self.assertNoLogs("config.auth", "WARNING"):
            self.assertFalse(warned(KIKOKON_PROXY_GROUP_ROLES=GROUPS))
            self.assertFalse(warned(KIKOKON_TRUSTED_PROXIES=[]))
            self.assertFalse(warned(KIKOKON_PROXY_ROLE_SOURCE="profile"))
            self.assertFalse(warned(KIKOKON_PROFILE="heimserver"))
