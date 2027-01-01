"""TW-797: Kennung, Name, E-Mail und Abmelden bei der Anmeldung über den Proxy."""
import json
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.db import OperationalError
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.collaboration.models import UserProfile
from config import auth, proxy_accounts, write_protection
from config.profiles import load_config, resolve_proxy_identity_headers, resolve_proxy_logout_url
from config.tests_proxy_access import GROUPS, PASSWORD, PROXY, SECRET, ProxyTestCase

ANNA_ID = "3f1c-anna"
OTHER_ID = "9b7e-andere"
LOGOUT_URL = "https://anmeldung.example.org/oauth2/sign_out"


def wire(text: str) -> str:
    """WSGI liefert die UTF-8-Bytes des Proxys als Latin-1-Text."""
    return text.encode().decode("latin-1")


class IdentityTestCase(ProxyTestCase):
    def setUp(self):
        super().setUp()
        auth._proxy_hint_times.clear()

    def state(self, user="anna", subject=None, name=None, email=None, groups="tw-dev", **headers):
        for header, value in (("X-Forwarded-Subject", subject), ("X-Forwarded-Name", name), ("X-Forwarded-Email", email)):
            if value is not None:
                headers[header] = wire(value)
        response = self.read(wire(user), groups, "/api/v1/auth/status", **headers)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def link(self, user, subject):
        proxy_accounts.set_subject(user, subject)
        user.refresh_from_db()

    def assert_no_access(self, reason, *args, **kwargs):
        state = self.state(*args, **kwargs)
        self.assertEqual((state["authenticated"], state["username"], state["access_denied"]), (False, "", reason))


ACTIVE = override_settings(
    KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_SECRET=SECRET,
    KIKOKON_PROXY_GROUP_ROLES=GROUPS, KIKOKON_PROXY_IDENTITY_HEADERS=True,
)


@ACTIVE
class NameAndEmailTests(IdentityTestCase):
    def test_name_and_email_with_umlauts_are_shown_and_stored(self):
        self.link(self.anna, ANNA_ID)
        state = self.state(subject=ANNA_ID, name="Müller-Straßer, Zoë", email="zoë.müller@example.org")
        self.assertEqual(
            (state["username"], state["display_name"], state["email"]),
            ("anna", "Müller-Straßer, Zoë", "zoë.müller@example.org"),
        )
        self.anna.refresh_from_db()
        self.assertEqual((self.anna.profile.display_name, self.anna.email), ("Müller-Straßer, Zoë", "zoë.müller@example.org"))
        # Ohne Name und E-Mail bleibt der letzte Stand.
        state = self.state(subject=ANNA_ID)
        self.assertEqual((state["display_name"], state["email"]), ("Müller-Straßer, Zoë", "zoë.müller@example.org"))

    def test_first_and_last_name_from_two_claims_are_joined(self):
        self.link(self.anna, ANNA_ID)
        # oauth2-proxy verbindet zwei Angaben in einem Header mit einem Komma ohne Leerzeichen.
        for sent, shown in (("Zoë,Müller-Straßer", "Zoë Müller-Straßer"), (",Müller", "Müller"), ("Zoë,", "Zoë"), ("Müller, Zoë", "Müller, Zoë")):
            with self.subTest(sent=sent):
                self.assertEqual(self.state(subject=ANNA_ID, name=sent)["display_name"], shown)

    def test_origin_is_logged_but_never_decides(self):
        headers = {"X-Forwarded-Participant": "AT:TEST:FREMD"}
        self.assertTrue(self.state(subject=OTHER_ID, user="zoe", **headers)["authenticated"])
        with self.assertLogs("config.auth", "WARNING") as logs:
            self.assertFalse(self.state(subject=OTHER_ID, user="zoe", groups="fremd", **headers)["authenticated"])
        self.assertIn("(Teilnehmer AT:TEST:FREMD)", logs.output[0])
        auth._proxy_denied_times.clear()
        with self.assertLogs("config.auth", "WARNING") as logs:
            self.state(user="zoe", groups="fremd", **{"X-Forwarded-Participant": "x) gefälscht"})
        self.assertNotIn("Teilnehmer", logs.output[0])

    def test_control_characters_and_excess_length_are_not_taken_over(self):
        self.link(self.anna, ANNA_ID)
        for name in ("Anna\x07", "Anna\u202eX", "Anna\u200b", "A" * 151):
            with self.subTest(name=ascii(name[:10])):
                self.assertEqual(self.state(subject=ANNA_ID, name=name)["display_name"], "Anna")
        for email in ("keine-adresse", "a@b@example.org", "a@example.org, b@example.org", "a\x07@example.org", "a" * 250 + "@example.org"):
            with self.subTest(email=ascii(email[:20])):
                self.assertNotIn("email", self.state(subject=ANNA_ID, email=email))
        self.anna.refresh_from_db()
        self.assertEqual((self.anna.profile.display_name, self.anna.email), ("Anna", ""))

    def test_unusable_subject_and_long_user_name_are_denied(self):
        self.link(self.anna, ANNA_ID)
        for subject in (f"{ANNA_ID},{OTHER_ID}", f"{ANNA_ID}, {ANNA_ID}", "a b", "jörg", "x\x07", "x" * 256):
            with self.subTest(subject=ascii(subject[:20])):
                self.assert_no_access(auth.PROXY_NOT_VERIFIED, subject=subject)
        self.assert_no_access(auth.PROXY_NO_ACCESS, "a" * 151)

    def test_email_never_selects_an_account(self):
        User.objects.filter(pk=self.anna.pk).update(email="anna@example.org")
        self.link(self.anna, ANNA_ID)
        state = self.state("neu", subject=OTHER_ID, email="anna@example.org")
        self.assertEqual((state["username"], state["display_name"]), ("neu", "neu"))

    def test_failed_update_of_name_does_not_deny_access(self):
        self.link(self.anna, ANNA_ID)
        with patch("config.proxy_accounts.UserProfile.objects.filter", side_effect=OperationalError("gesperrt")), \
                self.assertLogs("config.proxy_accounts", "WARNING"):
            self.assertEqual(self.state(subject=ANNA_ID, name="Neu")["display_name"], "Neu")


@ACTIVE
class SubjectTests(IdentityTestCase):
    def test_same_name_with_other_subject_does_not_get_the_account(self):
        self.link(self.anna, ANNA_ID)
        for name in ("anna", "ANNA"):
            for groups in ("tw-dev", "tw-admins"):
                with self.subTest(name=name, groups=groups), override_settings(KIKOKON_PROXY_CREATE_ACCOUNTS=True):
                    self.assert_no_access(auth.PROXY_NOT_LINKED, name, subject=OTHER_ID, groups=groups)
        response = self.write("anna", "tw-admins", **{"X-Forwarded-Subject": OTHER_ID})
        self.assertEqual((response.status_code, response.json()["code"]), (403, "proxy_access_denied"))
        self.assertEqual(User.objects.count(), 1)

    def test_subject_is_case_sensitive(self):
        self.link(self.anna, ANNA_ID)
        self.assert_no_access(auth.PROXY_NOT_LINKED, subject=ANNA_ID.upper())

    def test_new_name_keeps_the_account(self):
        self.link(self.anna, ANNA_ID)
        with override_settings(KIKOKON_PROXY_CREATE_ACCOUNTS=True):
            state = self.state("anna.neu", subject=ANNA_ID, name="Anna Neu")
        self.assertEqual((state["username"], state["display_name"]), ("anna", "Anna Neu"))
        self.assertEqual(User.objects.count(), 1)

    def test_new_name_does_not_take_over_the_account_of_that_name(self):
        self.link(self.anna, ANNA_ID)
        eva = self.account("eva", "ADMIN")
        self.link(eva, OTHER_ID)
        self.assertEqual(self.state("eva", subject=ANNA_ID)["username"], "anna")

    def test_linked_account_needs_the_subject(self):
        self.link(self.anna, ANNA_ID)
        with self.assertLogs("config.auth", "WARNING") as log:
            self.assert_no_access(auth.PROXY_NOT_VERIFIED)
        self.assertIn("X-Forwarded-Subject", log.output[0])
        self.assertNotIn(ANNA_ID, "".join(log.output))

    def test_without_subject_nobody_gets_in(self):
        # Mit „Connection: X-Forwarded-Subject“ kann der Browser manche Proxys dazu bringen, die Kennung wegzulassen.
        for user in ("anna", "unbekannt"):
            for source in ("group", "profile"):
                with self.subTest(user=user, source=source), override_settings(KIKOKON_PROXY_ROLE_SOURCE=source):
                    self.assert_no_access(auth.PROXY_NOT_VERIFIED, user, groups="tw-admins")
        self.assertIsNone(UserProfile.objects.get(user=self.anna).proxy_subject)

    def test_existing_account_is_not_taken_over_silently(self):
        self.assert_no_access(auth.PROXY_NOT_LINKED, subject=ANNA_ID)
        self.assertIsNone(UserProfile.objects.get(user=self.anna).proxy_subject)

    def test_locked_accounts_stay_locked(self):
        self.link(self.anna, ANNA_ID)
        User.objects.filter(pk=self.anna.pk).update(is_active=False)
        self.assert_no_access(auth.PROXY_ACCOUNT_LOCKED, subject=ANNA_ID, groups="tw-admins")
        self.assert_no_access(auth.PROXY_ACCOUNT_LOCKED, "umbenannt", subject=ANNA_ID, groups="tw-admins")
        self.assert_no_access(auth.PROXY_NOT_VERIFIED, "anna")
        # Gleicher Name, nachweislich andere Person: nicht gesperrt, aber auch kein fremdes Konto
        self.assert_no_access(auth.PROXY_NOT_LINKED, "anna", subject=OTHER_ID, groups="tw-admins")

    def test_lock_without_subject_applies_to_every_similar_name(self):
        self.account("weiß", "ADMIN", is_active=False)
        weiss = self.account("weiss", "DEVELOPER")
        self.link(weiss, OTHER_ID)
        self.assert_no_access(auth.PROXY_ACCOUNT_LOCKED, "weiss", subject=OTHER_ID)
        self.link(User.objects.get(username="weiß"), "frueher-1")
        self.assertEqual(self.state("weiss", subject=OTHER_ID)["username"], "weiss")

    def test_database_error_denies(self):
        with patch("config.auth.proxy_accounts.find_by_subject", side_effect=OperationalError("db.example.org")):
            response = self.read("anna", "tw-dev", "/api/v1/auth/status", **{"X-Forwarded-Subject": ANNA_ID})
        self.assertEqual((response.status_code, response.json()["detail"]), (503, auth.PROXY_CHECK_FAILED))


@ACTIVE
class FirstAdminTests(IdentityTestCase):
    """Die Umstellung sperrt keinen Administrator aus, der sich gültig anmeldet."""

    def setUp(self):
        super().setUp()
        self.chefin = self.account("chefin", "ADMIN")

    def subject_of(self, user):
        return UserProfile.objects.get(user=user).proxy_subject

    def test_admin_group_links_the_own_account_with_a_log_entry(self):
        self.link(self.anna, ANNA_ID)
        UserProfile.objects.filter(user=self.anna).update(role="ADMIN")
        with self.assertLogs("config.proxy_accounts", "WARNING") as log:
            state = self.state("chefin", subject="id-chefin", groups="tw-admins")
        self.assertEqual((state["username"], state["role"]), ("chefin", "ADMIN"))
        self.assertEqual(self.subject_of(self.chefin), "id-chefin")
        self.assertIn("chefin", log.output[0])
        self.assertNotIn("id-chefin", log.output[0])
        self.assert_no_access(auth.PROXY_NOT_LINKED, "chefin", subject=OTHER_ID, groups="tw-admins")

    @override_settings(KIKOKON_PROXY_ROLE_SOURCE="profile")
    def test_role_from_the_account_alone_never_links(self):
        """Sonst übernähme jemand durch Umbenennen im Anmeldedienst das Admin-Konto."""
        for name in ("CHEFIN", "chefin"):
            for groups in ("", "tw-dev"):
                with self.subTest(name=name, groups=groups):
                    self.assert_no_access(auth.PROXY_NOT_LINKED, name, subject="eve", groups=groups)
        self.assertIsNone(self.subject_of(self.chefin))
        self.link(self.chefin, "id-chefin")
        self.assertEqual(self.state("chefin", subject="id-chefin", groups="")["role"], "ADMIN")

    @override_settings(KIKOKON_PROXY_ROLE_SOURCE="profile")
    def test_admin_group_does_not_link_an_account_with_a_lower_role(self):
        self.assert_no_access(auth.PROXY_NOT_LINKED, "anna", subject=ANNA_ID, groups="tw-admins")

    def test_simultaneous_first_visit_never_replaces_a_link(self):
        def other_wins():
            UserProfile.objects.filter(user=self.chefin).update(proxy_subject=OTHER_ID)

        with patch("config.proxy_accounts._serialise", side_effect=other_wins):
            self.assert_no_access(auth.PROXY_NOT_LINKED, "chefin", subject="id-chefin", groups="tw-admins")
        self.assertEqual(self.subject_of(self.chefin), OTHER_ID)

    def test_similar_spelling_or_missing_admin_group_never_links(self):
        self.account("weiß", "ADMIN")
        self.assertEqual(self.state("weiss", subject="id-weiss", groups="tw-admins")["username"], "weiss")
        self.assert_no_access(auth.PROXY_NOT_LINKED, "chefin", subject="id-chefin", groups="tw-dev")
        self.assertFalse(UserProfile.objects.filter(proxy_subject__isnull=False).exists())


@override_settings(
    KIKOKON_PROXY_IDENTITY_HEADERS=True, KIKOKON_PROXY_ROLE_SOURCE="profile", KIKOKON_PROXY_GROUP_ROLES={"tw-dev": "DEVELOPER"}
)
class UnlinkedAdminWarningTests(IdentityTestCase):
    def setUp(self):
        super().setUp()
        self.chefin = self.account("chefin", "ADMIN")

    def test_warning_names_the_command_until_an_active_admin_is_linked(self):
        self.link(self.anna, ANNA_ID)
        with self.assertLogs("config.proxy_accounts", "WARNING") as log:
            self.assertTrue(proxy_accounts.warn_if_no_admin_linked())
        self.assertIn("python manage.py proxy_accounts --link", log.output[0])
        self.link(self.chefin, "id-chefin")
        self.assertFalse(proxy_accounts.warn_if_no_admin_linked())
        User.objects.filter(pk=self.chefin.pk).update(is_active=False)
        self.assertTrue(proxy_accounts.warn_if_no_admin_linked())

    def test_no_query_without_switch_or_with_admin_group(self):
        for change in ({"KIKOKON_PROXY_IDENTITY_HEADERS": False}, {"KIKOKON_PROXY_GROUP_ROLES": GROUPS}):
            with self.subTest(change=change), override_settings(**change), self.assertNumQueries(0), \
                    patch("config.proxy_accounts.threading.Thread") as thread:
                self.assertFalse(proxy_accounts.warn_if_no_admin_linked())
                proxy_accounts.start_admin_check()
                thread.assert_not_called()

    def test_start_neither_waits_nor_fails(self):
        with patch("config.proxy_accounts.threading.Thread") as thread, self.assertNumQueries(0):
            proxy_accounts.start_admin_check()
        self.assertTrue(thread.call_args.kwargs["daemon"])
        thread.return_value.start.assert_called_once_with()
        with patch("config.proxy_accounts.warn_if_no_admin_linked", side_effect=OperationalError("db.example.org")), \
                patch("config.proxy_accounts.connection.close") as close, \
                self.assertLogs("config.proxy_accounts", "WARNING") as log:
            thread.call_args.kwargs["target"]()
        close.assert_called_once_with()
        self.assertNotIn("db.example.org", log.output[0])


@ACTIVE
@override_settings(KIKOKON_PROXY_CREATE_ACCOUNTS=True)
class FirstVisitTests(IdentityTestCase):
    def test_account_is_created_once_without_password_and_own_role(self):
        for _ in range(2):
            state = self.state("jörg", subject="id-joerg", name="Jörg Beispiel", email="joerg@example.org", groups="tw-po")
            self.assertEqual((state["username"], state["display_name"], state["role"]), ("jörg", "Jörg Beispiel", "PRODUCT_OWNER"))
        user = User.objects.get(username="jörg")
        self.assertEqual((user.profile.proxy_subject, user.profile.role, user.email), ("id-joerg", "", "joerg@example.org"))
        self.assertFalse(user.has_usable_password() or user.is_staff or user.is_superuser)
        # Die Rolle hängt weiter allein an der Gruppe, auch wenn das Konto Vorrang hat.
        for source in ("group", "profile"):
            with override_settings(KIKOKON_PROXY_ROLE_SOURCE=source):
                self.assertEqual(self.state("jörg", subject="id-joerg", groups="tw-admins")["role"], "ADMIN")
                self.assert_no_access(auth.PROXY_NO_ACCESS, "jörg", subject="id-joerg", groups="")

    def test_nothing_is_created_without_switch_role_or_subject(self):
        with override_settings(KIKOKON_PROXY_CREATE_ACCOUNTS=False):
            self.assertEqual(self.state("neu", subject="id-neu")["username"], "neu")
        self.assert_no_access(auth.PROXY_NO_ACCESS, "neu", subject="id-neu", groups="fremd")
        self.assert_no_access(auth.PROXY_NOT_VERIFIED, "neu")
        self.assertEqual(User.objects.count(), 1)

    def race(self, subject):
        """Eine zweite Anfrage legt das Konto an, nachdem die erste keines gefunden hat."""
        def first_wins():
            user = User.objects.create(username="neu")
            UserProfile.objects.create(user=user, role="", proxy_subject=subject)

        return patch("config.proxy_accounts._serialise", side_effect=first_wins)

    def test_simultaneous_first_visit_ends_in_one_account(self):
        with self.race("id-neu"):
            self.assertEqual(self.state("neu", subject="id-neu")["username"], "neu")
        self.assertEqual(User.objects.filter(username="neu").count(), 1)

    def test_simultaneous_first_visit_of_two_people_with_one_name(self):
        with self.race("id-andere"):
            self.assert_no_access(auth.PROXY_NOT_LINKED, "NEU", subject="id-neu")
        self.assertEqual(User.objects.filter(username__iexact="neu").count(), 1)

    def test_database_refuses_a_second_account_with_the_same_subject(self):
        self.link(self.anna, ANNA_ID)
        with patch("config.proxy_accounts.find_by_subject", side_effect=[None, self.anna]):
            self.assertEqual(proxy_accounts.create("neu", ANNA_ID, "", ""), self.anna)
        self.assertEqual(User.objects.count(), 1)

    def test_team_list_shows_a_valid_role(self):
        self.state("neu", subject="id-neu")
        people = self.read("neu", "tw-dev", "/api/v1/collaboration/users", **{"X-Forwarded-Subject": "id-neu"}).json()
        self.assertEqual({person["role"] for person in people}, {"DEVELOPER"})


class SwitchOffTests(IdentityTestCase):
    """Ohne Schalter könnte ein Browser die neuen Header durch einen alten Proxy schicken."""

    HEADERS = {"subject": OTHER_ID, "name": "Chefin", "email": "chefin@example.org"}

    @ACTIVE
    @override_settings(KIKOKON_PROXY_IDENTITY_HEADERS=False, KIKOKON_PROXY_CREATE_ACCOUNTS=True)
    def test_headers_have_no_effect_and_links_do_not_lock_out(self):
        self.link(self.anna, ANNA_ID)
        state = self.state(**self.HEADERS)
        self.assertEqual((state["username"], state["display_name"]), ("anna", "Anna"))
        self.assertNotIn("email", state)
        self.assertEqual(self.state("neu", **self.HEADERS)["display_name"], "neu")
        self.assertEqual(User.objects.count(), 1)

    @override_settings(
        KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_SECRET="",
        KIKOKON_PROXY_GROUP_ROLES=GROUPS, KIKOKON_PROXY_IDENTITY_HEADERS=True,
    )
    def test_address_alone_is_not_enough(self):
        state = self.state(**self.HEADERS)
        self.assertEqual((state["username"], state["display_name"]), ("anna", "Anna"))

    @ACTIVE
    def test_foreign_sender_or_wrong_secret_gets_nothing(self):
        self.link(self.anna, ANNA_ID)
        headers = {**self.headers("anna", "tw-admins"), "X-Forwarded-Subject": ANNA_ID, "X-Forwarded-Name": "Anna"}
        for extra, address in (({}, "192.0.2.99"), ({"X-KIKokon-Proxy-Secret": "falsch"}, PROXY), ({"X-KIKokon-Proxy-Secret": ""}, "192.0.2.99")):
            state = self.client.get("/api/v1/auth/status", headers={**headers, **extra}, REMOTE_ADDR=address).json()
            self.assertEqual((state["authenticated"], state["username"]), (False, ""))
            self.assertNotIn("display_name", state)


@ACTIVE
@override_settings(KIKOKON_PROXY_LOGOUT_URL=LOGOUT_URL)
class LogoutTests(IdentityTestCase):
    def setUp(self):
        super().setUp()
        self.link(self.anna, ANNA_ID)

    def test_logout_names_only_the_configured_address_and_ends_the_session(self):
        with override_settings(KIKOKON_PROFILE="heimserver"):
            admin = write_protection.create_account("mit-passwort", PASSWORD, role="ADMIN")
            client = Client(REMOTE_ADDR=PROXY)
            login = client.post("/api/v1/auth/login", json.dumps({"username": admin["username"], "password": PASSWORD}),
                                content_type="application/json")
            self.assertEqual(login.json()["via"], "session")
            headers = {**self.headers("anna", "tw-dev"), "X-Forwarded-Subject": ANNA_ID, "X-CSRFToken": client.cookies["csrftoken"].value}
            response = client.post("/api/v1/auth/logout?rd=https://fremd.example.net", json.dumps({"rd": "https://fremd.example.net"}),
                                   content_type="application/json", headers=headers)
            self.assertEqual((response.status_code, response.json()["logout_url"]), (200, LOGOUT_URL), response.content)
            # Ohne neue Anmeldung am Proxy: weder die alte Sitzung noch sonst ein Zugang
            self.assertEqual(client.get("/api/v1/tasks").status_code, 401)
            self.assertFalse(client.get("/api/v1/auth/status").json()["authenticated"])

    def test_address_is_only_named_to_people_from_the_proxy(self):
        self.assertEqual(self.state(subject=ANNA_ID)["logout_url"], LOGOUT_URL)
        self.assertNotIn("logout_url", self.client.get("/api/v1/auth/status").json())


@ACTIVE
class AccountLinkTests(IdentityTestCase):
    def setUp(self):
        super().setUp()
        self.chefin = self.account("chefin", "ADMIN")
        self.link(self.chefin, "id-chefin")

    def patch(self, account, body, user="chefin", subject="id-chefin", groups="tw-admins"):
        client = Client()
        headers = {**self.headers(user, groups), "X-Forwarded-Subject": subject}
        client.get("/api/v1/auth/status", headers=headers, REMOTE_ADDR=PROXY)
        headers["X-CSRFToken"] = client.cookies["csrftoken"].value
        return client.patch(f"/api/v1/auth/accounts/{account.pk}", json.dumps(body), content_type="application/json",
                            headers=headers, REMOTE_ADDR=PROXY)

    def test_admin_links_and_unlinks(self):
        response = self.patch(self.anna, {"proxy_subject": f" {ANNA_ID} "})
        self.assertEqual((response.status_code, response.json()["proxy_subject"]), (200, ANNA_ID), response.content)
        self.assertEqual(self.state(subject=ANNA_ID)["username"], "anna")
        self.assertEqual(self.patch(self.anna, {"proxy_subject": ""}).json()["proxy_subject"], "")
        self.assert_no_access(auth.PROXY_NOT_LINKED, subject=ANNA_ID)

    def test_other_changes_keep_the_link(self):
        self.link(self.anna, ANNA_ID)
        self.assertEqual(self.patch(self.anna, {"role": "OPERATOR"}).json()["proxy_subject"], ANNA_ID)

    def test_conflict_unusable_value_and_own_account_are_refused(self):
        self.assertEqual(self.patch(self.anna, {"proxy_subject": "id-chefin"}).status_code, 409)
        self.assertEqual(self.patch(self.anna, {"proxy_subject": "zwei worte"}).status_code, 400)
        self.assertEqual(self.patch(self.chefin, {"proxy_subject": ""}).status_code, 400)
        self.assertEqual(UserProfile.objects.get(user=self.chefin).proxy_subject, "id-chefin")
        self.assertIsNone(UserProfile.objects.get(user=self.anna).proxy_subject)

    def test_only_admins_may_link_or_read_subjects(self):
        self.link(self.anna, ANNA_ID)
        for groups in ("tw-dev", "tw-po"):
            self.assertEqual(self.patch(self.anna, {"proxy_subject": "neu"}, "anna", ANNA_ID, groups).status_code, 403)
        self.assertNotIn(ANNA_ID, self.read("anna", "tw-dev", "/api/v1/collaboration/users", **{"X-Forwarded-Subject": ANNA_ID}).content.decode())

    def test_command_lists_links_and_unlinks(self):
        out = StringIO()
        call_command("proxy_accounts", "--link", "anna", ANNA_ID, stdout=out)
        self.assertEqual(UserProfile.objects.get(user=self.anna).proxy_subject, ANNA_ID)
        call_command("proxy_accounts", stdout=out)
        self.assertRegex(out.getvalue(), rf"anna\s+{ANNA_ID}")
        call_command("proxy_accounts", "--unlink", "anna", stdout=out)
        self.assertIsNone(UserProfile.objects.get(user=self.anna).proxy_subject)
        for args in (("--link", "fehlt", "x"), ("--link", "anna", "id-chefin"), ("--link", "anna", "a b"), ("--link", "anna", "")):
            with self.subTest(args=args), self.assertRaises(CommandError):
                call_command("proxy_accounts", *args, stdout=out)

    def test_linking_an_admin_without_profile_keeps_the_admin(self):
        root = User.objects.create_superuser("root-test", password=PASSWORD)
        self.link(root, "id-root")
        self.assertTrue(write_protection.has_admin_account())
        self.assertEqual(UserProfile.objects.get(user=root).role, "ADMIN")


class InitialSetupTests(IdentityTestCase):
    @ACTIVE
    @override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_PROXY_CREATE_ACCOUNTS=True, KIKOKON_PROXY_ROLE_SOURCE="profile")
    def test_setup_does_not_make_a_stranger_admin(self):
        self.assertEqual(self.state("admin", subject="eve")["role"], "DEVELOPER")
        write_protection.complete_initial_setup("admin", PASSWORD)
        profile = UserProfile.objects.get(user__username="admin")
        self.assertEqual((profile.role, profile.proxy_subject), ("ADMIN", None))
        self.assert_no_access(auth.PROXY_NOT_LINKED, "admin", subject="eve")


class WithoutProxyTests(TestCase):
    """Heimbetrieb: Antworten der API ohne ein einziges neues Feld."""

    @override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[],
                       KIKOKON_PROXY_IDENTITY_HEADERS=True, KIKOKON_PROXY_LOGOUT_URL=LOGOUT_URL)
    def test_answers_are_unchanged(self):
        write_protection.create_account("admin-test", PASSWORD, role="ADMIN")
        client = Client()
        fields = {
            "write_protection", "forced_off", "strict_auth", "password_set", "setup_required", "setup_code_required",
            "admin_username", "brand_product_name", "brand_logo_data_url", "authenticated", "username", "role", "via", "access_denied",
        }
        forged = {"X-Forwarded-User": "admin-test", "X-Forwarded-Subject": "x", "X-Forwarded-Name": "Chefin"}
        self.assertEqual(set(client.get("/api/v1/auth/status", headers=forged).json()), fields)
        login = client.post("/api/v1/auth/login", json.dumps({"username": "admin-test", "password": PASSWORD}), content_type="application/json")
        self.assertEqual((set(login.json()), login.json()["via"]), (fields, "session"))
        (account,) = client.get("/api/v1/auth/accounts").json()
        self.assertEqual(set(account), {
            "id", "username", "display_name", "role", "is_active", "has_password", "avatar_color", "last_login", "date_joined",
        })


class ConfigurationTests(SimpleTestCase):
    def logout(self, value, trusted="192.0.2.1"):
        return resolve_proxy_logout_url(load_config({"KIKOKON_PROXY_LOGOUT_URL": value, "KIKOKON_TRUSTED_PROXIES": trusted}))

    def test_allowed_logout_addresses(self):
        for value in ("", LOGOUT_URL, f"{LOGOUT_URL}?rd=https%3A%2F%2Fidp.example.org%2Flogout", "/oauth2/sign_out",
                      "http://localhost:4180/oauth2/sign_out", "http://127.0.0.1/ab", "http://[::1]:8080/ab"):
            with self.subTest(value=value):
                self.assertEqual(self.logout(value), value)

    def test_unsafe_logout_addresses_stop_startup_only_with_proxy(self):
        for value in ("http://anmeldung.example.org/ab", "//fremd.example.net", "/\\fremd.example.net", "javascript:alert(1)",
                      "https://", "https://name:wort@example.org/ab", "https://example.org\\@fremd.example.net", "oauth2/sign_out",
                      "https://example.org/a b", "https://example.org/\nab", "http://localhost.example.net/", "https://example.org:x/"):
            with self.subTest(value=value):
                with self.assertRaisesMessage(ImproperlyConfigured, "KIKOKON_PROXY_LOGOUT_URL") as caught:
                    self.logout(value)
                self.assertNotIn("example", str(caught.exception))
                self.assertEqual(self.logout(value, trusted=""), "")

    def test_identity_headers_need_the_secret(self):
        def switch(value, trusted="192.0.2.1", secret=""):
            return resolve_proxy_identity_headers(
                load_config({"KIKOKON_PROXY_IDENTITY_HEADERS": value, "KIKOKON_TRUSTED_PROXIES": trusted}), secret)

        self.assertFalse(switch(""))
        self.assertTrue(switch("true", secret=SECRET))
        self.assertFalse(switch("true", trusted=""))
        with self.assertRaisesMessage(ImproperlyConfigured, "KIKOKON_PROXY_SECRET_FILE"):
            switch("true")
        # Ein Tippfehler schaltete die Prüfung der Kennung sonst still ab.
        for value in ("false", "0", "no", "off", "True", "1", "YES"):
            with self.subTest(value=value):
                self.assertEqual(switch(value, secret=SECRET), value.lower() in ("true", "1", "yes"))
        for value in ("ture", "on", "ja"):
            with self.subTest(value=value):
                with self.assertRaisesMessage(ImproperlyConfigured, "KIKOKON_PROXY_IDENTITY_HEADERS"):
                    switch(value, secret=SECRET)
                self.assertFalse(switch(value, trusted=""))
