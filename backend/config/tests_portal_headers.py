"""TW-830: Benutzer aus den X-PVP-Kopfzeilen eines Portals (R-Profil)."""
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase, override_settings

from apps.collaboration.models import UserProfile
from config import auth, proxy_accounts
from config.portal_headers import read
from config.profiles import load_config, resolve_proxy_identity_headers, resolve_proxy_input
from config.tests_proxy_access import PROXY, SECRET, ProxyTestCase

ZOE = {
    "X-PVP-USERID": "zoe@example.org", "X-PVP-GID": "AT:TEST:1:Zoe==", "X-PVP-GIVEN-NAME": "Zo&#235;",
    "X-PVP-PRINCIPAL-NAME": "M&#xFC;ller &#38; Sohn", "X-PVP-MAIL": "zoe@example.org",
    "X-PVP-ROLES": "APP_LESEN(OKZ=TEST-01);APP_ADMIN(OKZ=TEST-02);", "X-PVP-PARTICIPANT-ID": "AT:TEST:FREMD",
}


class PortalHeaderTests(SimpleTestCase):
    def test_references_are_decoded_exactly_once(self):
        user = read({**ZOE, "X-PVP-MAIL": "a&#38;#64;b"}.get)
        self.assertEqual((user.username, user.name, user.email), ("zoe@example.org", "Zoë Müller & Sohn", "a&#64;b"))
        self.assertEqual(user.roles, ZOE["X-PVP-ROLES"])

    def test_both_spellings_of_the_given_name(self):
        headers = {k: v for k, v in ZOE.items() if k != "X-PVP-GIVEN-NAME"}
        self.assertEqual(read({**headers, "X-PVP-GIVENNAME": "Zoe"}.get).name, "Zoe Müller & Sohn")
        self.assertEqual(read(headers.get).name, "Müller & Sohn")

    def test_impossible_reference_never_becomes_text(self):
        for reference in ("&#55296;", "&#x110000;", "&#0;"):
            self.assertEqual(read({"X-PVP-USERID": f"a{reference}b"}.get).username, "a\x00b")

    def test_without_user_headers_there_is_no_portal_user(self):
        self.assertIsNone(read({"X-PVP-PARTICIPANT-ID": "AT:TEST"}.get))


class PortalInputConfigTests(SimpleTestCase):
    def resolve(self, secret=SECRET, **env):
        base = {"KIKOKON_PROFILE": "organisation", "KIKOKON_TRUSTED_PROXIES": PROXY, "KIKOKON_PROXY_INPUT": "pvp",
                "KIKOKON_PROXY_GROUP_FORMAT": "parameters"}
        return resolve_proxy_input(load_config(environ={**base, **env}), secret)

    def test_values(self):
        self.assertEqual(self.resolve(), "pvp")
        self.assertEqual(self.resolve(KIKOKON_PROXY_INPUT=""), "forwarded")
        self.assertEqual(self.resolve(KIKOKON_TRUSTED_PROXIES="", KIKOKON_PROXY_INPUT="kaputt"), "forwarded")

    def test_identity_is_always_read_from_the_portal(self):
        config = load_config(environ={"KIKOKON_TRUSTED_PROXIES": PROXY})
        self.assertTrue(resolve_proxy_identity_headers(config, SECRET, "pvp"))
        self.assertFalse(resolve_proxy_identity_headers(config, SECRET, "forwarded"))

    def test_incomplete_settings_stop_the_start(self):
        for variable, secret, env in (
            ("KIKOKON_PROXY_INPUT", SECRET, {"KIKOKON_PROXY_INPUT": "r-profil"}),
            ("KIKOKON_PROXY_SECRET_FILE", "", {}),
            ("KIKOKON_PROXY_GROUP_FORMAT", SECRET, {"KIKOKON_PROXY_GROUP_FORMAT": "plain"}),
        ):
            with self.subTest(env=env), self.assertRaisesRegex(ImproperlyConfigured, variable):
                self.resolve(secret, **env)


PORTAL = override_settings(
    KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_SECRET=SECRET,
    KIKOKON_PROXY_INPUT="pvp", KIKOKON_PROXY_IDENTITY_HEADERS=True, KIKOKON_PROXY_ROLE_SOURCE="group",
    KIKOKON_PROXY_GROUP_FORMAT="parameters", KIKOKON_PROXY_ORGANISATIONS=(("OKZ", "TEST-01"),),
    KIKOKON_PROXY_GROUP_ROLES={"APP_ADMIN": "ADMIN", "APP_LESEN": "DEVELOPER"},
)


@PORTAL
class PortalAccessTests(ProxyTestCase):
    def setUp(self):
        super().setUp()
        auth._proxy_hint_times.clear()
        auth._proxy_denied_times.clear()

    def call(self, changes=None, path="/api/v1/auth/status", secret=SECRET):
        headers = {k: v for k, v in {**ZOE, "X-KIKokon-Proxy-Secret": secret, **(changes or {})}.items() if v is not None}
        return self.client.get(path, headers=headers, REMOTE_ADDR=PROXY)

    def assert_no_access(self, changes=None, **kwargs):
        response = self.call(changes, "/api/v1/tasks", **kwargs)
        self.assertEqual((response.status_code, response.json()["code"]), (403, "proxy_access_denied"), changes)
        self.assertFalse(self.call(changes, **kwargs).json()["authenticated"])

    def test_portal_user_is_signed_in_with_name_and_role(self):
        state = self.call().json()
        self.assertEqual(
            (state["username"], state["display_name"], state["email"], state["role"], state["via"]),
            ("zoe@example.org", "Zoë Müller & Sohn", "zoe@example.org", "DEVELOPER", "proxy"),
        )

    def test_account_follows_the_gid(self):
        proxy_accounts.set_subject(self.anna, ZOE["X-PVP-GID"])
        self.assertEqual(self.call({"X-PVP-USERID": "neuer.name"}).json()["username"], "anna")
        self.assertEqual(UserProfile.objects.get(user=self.anna).display_name, "Zoë Müller & Sohn")

    def test_missing_or_unusable_identity_gives_no_access(self):
        for changes in (
            {"X-PVP-GID": None}, {"X-PVP-GID": ""}, {"X-PVP-USERID": None}, {"X-PVP-ROLES": None}, {"X-PVP-GID": "a b"},
            {"X-PVP-USERID": "a&#7;b"}, {"X-PVP-USERID": "a&#55296;b"}, {"X-PVP-USERID": "a&#8203;b"},
        ):
            self.assert_no_access(changes)

    def test_header_sent_twice_gives_no_access(self):
        # WSGI verbindet doppelte Header mit einem Komma.
        for name in ("X-PVP-USERID", "X-PVP-GID", "X-PVP-MAIL", "X-PVP-ROLES"):
            for joined in (f"{ZOE[name]},{ZOE[name]}", f"{ZOE[name]}, x"):
                self.assert_no_access({name: joined})
        self.assert_no_access({"X-PVP-ROLES": "APP_LESEN(OKZ=TEST-01),APP_ADMIN(OKZ=TEST-01)"})

    def test_citizens_never_get_access(self):
        """„[citizen]“ steht im R-Profil für Bürgerinnen und Bürger. Kennung und Rolle ändern daran nichts."""
        accounts = User.objects.count()
        for name in (
            "[citizen]", "[CITIZEN]", " [Citizen] ", "[ citizen ]", "&#91;citizen&#93;", "&#x5B;citizen&#x5d;", "[&#99;itizen]",
            "&#38;#91;citizen&#93;", "&lsqb;citizen&rsqb;",
        ):
            with self.subTest(name=name), override_settings(KIKOKON_PROXY_CREATE_ACCOUNTS=True):
                changes = {"X-PVP-USERID": name, "X-PVP-ROLES": "APP_ADMIN(OKZ=TEST-01)"}
                self.assert_no_access(changes)
                self.assertIn("Bürgerinnen und Bürger", self.call(changes).json()["access_denied"])
        self.assertEqual(User.objects.count(), accounts)
        # Eine schon verknüpfte Kennung hilft ebenso wenig.
        proxy_accounts.set_subject(self.anna, ZOE["X-PVP-GID"])
        self.assert_no_access({"X-PVP-USERID": "[citizen]"})

    def test_open_bracket_inside_brackets_gives_no_role(self):
        for roles in ("APP_ADMIN(OKZ=TEST-01,OKZ=a(b)", "APP_ADMIN(OKZ=TEST-01,OKZ=a, APP_LESEN(OKZ=TEST-01)"):
            self.assert_no_access({"X-PVP-ROLES": roles})

    def test_more_roles_than_readable_give_no_access(self):
        role = "APP_ADMIN(OKZ=TEST-01);"
        self.assertTrue(self.call({"X-PVP-ROLES": role.ljust(32767, "x")}).json()["authenticated"])
        self.assert_no_access({"X-PVP-ROLES": role.ljust(32768, "x")})

    def test_withdrawn_role_counts_at_once(self):
        self.assertTrue(self.call().json()["authenticated"])
        self.assert_no_access({"X-PVP-ROLES": "APP_LESEN(OKZ=TEST-02)"})

    def test_origin_never_decides(self):
        for origin in ("AT:TEST:FREMD", "TEST-01", None):
            state = self.call({"X-PVP-PARTICIPANT-ID": origin, "X-PVP-OU-OKZ": origin}).json()
            self.assertEqual(state["role"], "DEVELOPER")
            self.assert_no_access({"X-PVP-PARTICIPANT-ID": origin, "X-PVP-OU-OKZ": "TEST-01", "X-PVP-ROLES": "APP_LESEN(OKZ=TEST-02)"})

    def test_denied_login_is_logged_with_origin(self):
        with self.assertLogs("config.auth", "WARNING") as logs:
            self.assert_no_access({"X-PVP-ROLES": "GEHEIM(OKZ=TEST-02)"})
        text = "\n".join(logs.output)
        self.assertIn("AT:TEST:FREMD", text)
        self.assertNotIn("GEHEIM", text)

    def test_without_the_bridge_secret_portal_headers_are_rejected(self):
        for secret in (None, "falsch"):
            self.assert_no_access(secret=secret)

    def test_forwarded_headers_have_no_effect_next_to_the_portal(self):
        forged = {"X-Forwarded-User": "anna", "X-Forwarded-Groups": "APP_ADMIN(OKZ=TEST-01)", "X-Forwarded-Subject": "x",
                  "X-Forwarded-Name": "Chefin", "X-Forwarded-Email": "chefin@example.org"}
        self.assertEqual(self.call(forged).json(), self.call().json())
        nobody = {name: None for name in ZOE}
        self.assertFalse(self.call({**forged, **nobody}).json()["authenticated"])
        self.assertEqual(self.call({**forged, **nobody}, "/api/v1/tasks").status_code, 401)

    def test_portal_headers_have_no_effect_without_the_setting(self):
        with override_settings(KIKOKON_PROXY_INPUT="forwarded"):
            self.assertFalse(self.call().json()["authenticated"])
            self.assertEqual(self.call(path="/api/v1/tasks").status_code, 401)


@PORTAL
@override_settings(
    ALLOWED_HOSTS=["kikokon.example.org"], CSRF_TRUSTED_ORIGINS=["https://portal.example.org"], KIKOKON_PROXY_LOGOUT_URL="/portal-abmelden",
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"), SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True,
)
class TwoAddressTests(ProxyTestCase):
    """TW-847: Der Browser kennt nur portal.example.org, das Portal ruft kikokon.example.org auf. Den Pfad entfernt nginx vorher."""

    def setUp(self):
        super().setUp()
        self.browser = Client(enforce_csrf_checks=True)
        self.portal = {**ZOE, "Host": "kikokon.example.org", "X-Forwarded-Proto": "https", "X-KIKokon-Proxy-Secret": SECRET}

    def status(self):
        return self.browser.get("/api/v1/auth/status", headers=self.portal, REMOTE_ADDR=PROXY)

    def save(self, path="/api/v1/tasks", **headers):
        return self.browser.post(path, {"title": "Neu"}, content_type="application/json", REMOTE_ADDR=PROXY, headers={**self.portal, **headers})

    def test_sign_in_save_and_sign_out_work(self):
        state = self.status().json()
        self.assertEqual((state["authenticated"], state["username"], state["role"]), (True, "zoe@example.org", "DEVELOPER"))
        self.assertIn("/portal-abmelden", str(state))
        token = {"X-CSRFToken": self.browser.cookies["csrftoken"].value}
        for origin in ({"Origin": "https://portal.example.org"}, {"Referer": "https://portal.example.org/org.example.kikokon-t/tasks"}):
            response = self.save(**token, **origin)
            self.assertEqual(response.status_code, 201, response.content)
        response = self.save("/api/v1/auth/logout", **token, Origin="https://portal.example.org")
        self.assertEqual(response.status_code, 200, response.content)

    def test_foreign_address_is_still_refused(self):
        self.status()
        token = {"X-CSRFToken": self.browser.cookies["csrftoken"].value}
        for origin in ("https://fremd.example.org", "http://portal.example.org", "https://portal.example.org.fremd.example.org", "null"):
            with self.subTest(origin):
                self.assertEqual(self.save(**token, Origin=origin).status_code, 403)
        self.assertEqual(self.save(**token).status_code, 403)
        self.assertEqual(self.save(Origin="https://portal.example.org").status_code, 403)
        # Die Adresse des Portals gehört nicht zu den erlaubten Zieladressen, und ein mitgeschickter Name zählt nie
        self.assertEqual(self.save(**token, Origin="https://portal.example.org", Host="portal.example.org").status_code, 400)
        self.assertEqual(self.save(**token, Origin="https://fremd.example.org", **{"X-Forwarded-Host": "fremd.example.org"}).status_code, 403)
