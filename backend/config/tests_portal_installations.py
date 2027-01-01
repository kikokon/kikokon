"""TW-831: Organisation anzeigen und zwischen Installationen wechseln."""
import json
from importlib import import_module

from django.db import connection
from django.db.models import JSONField, Value
from django.test import SimpleTestCase, TestCase, override_settings

from apps.system_settings import installations
from apps.system_settings.models import SystemSettings, WorkerCommandAuditLog
from config import portal_roles
from config.tests_portal_headers import PORTAL, ZOE
from config.tests_proxy_access import PROXY, SECRET, ProxyTestCase

NORD = {"organisations": "OKZ=TEST-02", "name": "Amt Nord", "url": "https://nord.example.org"}
SUED = {"organisations": "OKZ=TEST-03,OKZ=TEST-04", "name": "Amt Süd", "url": "https://sued.example.org/kikokon"}
HERE = "APP_LESEN(OKZ=TEST-01)"


BAD_ADDRESSES = (
    "", "http://nord.example.org", "//nord.example.org", "/pfad", "nord.example.org", "javascript:alert(1)", "ftp://localhost",
    "https://", "https://a:b@nord.example.org", "https://nord.example.org\\@boese.example.org", "https://nord.example.org/a b",
    "http://localhost.example.org", "http://localhost@boese.example.org", "https://nord.example.org:x",
    "https://nord.example.org?rolle=ADMIN", "https://nord.example.org/#a", "http://127.0.0.1",
    "https://a<b", "https://a|b", "https://%zz", "https://999.999.999.999", "https://nord.example.org%40fremd.example.org",
    "https://1.2.3", "https://a.0x1", "https://-a.example.org", "https://a..example.org", "https://.example.org", "https://a_b.example.org",
    f"https://{'a' * 64}.example.org", "https://nord.example.org:99999",
)


def names(state):
    return [entry["name"] for entry in state.get("other_installations", [])]


@PORTAL
class InstallationChoiceTests(ProxyTestCase):
    def setUp(self):
        super().setUp()
        self.store(NORD, SUED)

    def store(self, *entries, name="Amt Mitte"):
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(other_installations=list(entries), organisation_name=name)

    def call(self, roles, path="/api/v1/auth/status", **headers):
        sent = {**ZOE, "X-KIKokon-Proxy-Secret": SECRET, "X-PVP-ROLES": roles, **headers}
        return self.client.get(path, headers=sent, REMOTE_ADDR=PROXY)

    def state(self, roles, **kwargs):
        return self.call(roles, **kwargs).json()

    def test_two_entitlements_give_the_own_and_exactly_one_other_organisation(self):
        response = self.call(f"{HERE};APP_ADMIN(OKZ=TEST-02)")
        state = response.json()
        self.assertEqual((state["authenticated"], state["role"], state["organisation"]), (True, "DEVELOPER", "Amt Mitte"))
        self.assertEqual(state["other_installations"], [{"name": NORD["name"], "url": NORD["url"]}])
        self.assertNotIn("Süd", response.content.decode())
        self.assertNotIn("sued", response.content.decode())

    def test_one_entitlement_or_empty_list_gives_no_choice(self):
        self.assertNotIn("other_installations", self.state(HERE))
        self.store()
        state = self.state(f"{HERE};APP_LESEN(OKZ=TEST-02)")
        self.assertNotIn("other_installations", state)
        self.assertEqual(state["organisation"], "Amt Mitte")

    def test_withdrawn_entitlement_disappears_with_the_next_request(self):
        self.assertEqual(names(self.state(f"{HERE};APP_LESEN(OKZ=TEST-04)")), ["Amt Süd"])
        self.assertEqual(names(self.state(HERE)), [])

    def test_entry_without_access_here_names_only_the_entitled_organisations(self):
        for roles, expected in (
            ("APP_LESEN(OKZ=TEST-02)", ["Amt Nord"]), ("APP_LESEN(OKZ=TEST-02,OKZ=TEST-03)", ["Amt Nord", "Amt Süd"]), ("", []),
            ("APP_LESEN(OKZ=TEST-99)", []),
        ):
            with self.subTest(roles=roles):
                response = self.call(roles)
                state = response.json()
                self.assertFalse(state["authenticated"])
                self.assertTrue(state["access_denied"])
                self.assertEqual(names(state), expected)
                self.assertNotIn("organisation", state)
                self.assertNotIn("Mitte", response.content.decode())
                if not expected:
                    self.assertNotIn("Amt", response.content.decode())
                    self.assertNotIn("example.org", response.content.decode())
                denied = self.call(roles, "/api/v1/tasks")
                self.assertEqual((denied.status_code, set(denied.json()), denied.json()["app"]), (403, {"code", "detail", "app"}, "kikokon"))

    def test_roles_that_prove_nothing_name_no_organisation(self):
        for roles in (
            "ANDERE_APP(OKZ=TEST-02)", "APP_LESEN", "APP_LESEN()", "APP_LESEN(OKZ=TEST-02,BEREICH=7)", "APP_LESEN(OKZ=test-02)",
            "APP_LESEN(OKZ=TEST-02", "APP_LESEN(OKZ=TEST-02),APP_LESEN(OKZ=TEST-03)",
        ):
            with self.subTest(roles=roles):
                self.assertEqual(names(self.state(roles)), [])

    def test_role_without_parameter_opens_only_this_installation(self):
        with override_settings(KIKOKON_PROXY_GROUP_ROLES={"APP_ADMIN()": "ADMIN", "APP_LESEN": "DEVELOPER"}):
            state = self.state("APP_ADMIN")
            self.assertEqual((state["role"], names(state)), ("ADMIN", []))

    def test_other_denials_never_lead_elsewhere(self):
        self.account(ZOE["X-PVP-USERID"], "DEVELOPER", is_active=False)
        state = self.state("APP_LESEN(OKZ=TEST-02)")
        self.assertIn("gesperrt", state["access_denied"])
        self.assertEqual(names(state), [])
        self.assertEqual(names(self.state("APP_LESEN(OKZ=TEST-02)", **{"X-KIKokon-Proxy-Secret": "falsch"})), [])

    def test_entry_for_this_installation_is_no_choice(self):
        self.store({**NORD, "organisations": "OKZ=TEST-01"})
        self.assertEqual(names(self.state(HERE)), [])
        self.store(NORD)
        with override_settings(KIKOKON_PROXY_ORGANISATIONS=(("OKZ", "TEST-01"), ("OKZ", "TEST-02"))):
            self.assertEqual(names(self.state("APP_LESEN(OKZ=TEST-01,OKZ=TEST-02)")), [])

    def with_own(self, text):
        return override_settings(KIKOKON_PROXY_ORGANISATIONS=portal_roles.parse_organisations(text))

    def test_departments_of_one_organisation_give_the_highest_role_and_no_choice(self):
        own = {**NORD, "organisations": "OKZ=TEST-*", "name": "Amt Mitte"}
        self.store(own, {**SUED, "organisations": "OKZ=ANDERS-*"})
        with self.with_own("OKZ=TEST-*"):
            state = self.state("APP_LESEN(OKZ=TEST-ABT01);APP_ADMIN(OKZ=TEST-ABT02)")
            self.assertEqual((state["role"], names(state)), ("ADMIN", []))
            state = self.state("APP_LESEN(OKZ=TEST-ABT01);APP_ADMIN(OKZ=ANDERS-ABT01);APP_LESEN(OKZ=ANDERS-ABT02)")
            self.assertEqual((state["role"], state["organisation"], names(state)), ("DEVELOPER", "Amt Mitte", ["Amt Süd"]))

    def test_two_organisations_elsewhere_are_both_offered(self):
        self.store({**NORD, "organisations": "OKZ=NORD-*"}, {**SUED, "organisations": "OKZ=SUED-*"})
        with self.with_own("OKZ=TEST-*"):
            state = self.state("APP_LESEN(OKZ=NORD-ABT01);APP_LESEN(OKZ=SUED-ABT01);APP_LESEN(OKZ=NORD-ABT02)")
            self.assertEqual((state["authenticated"], names(state)), (False, ["Amt Nord", "Amt Süd"]))
            for value in ("NORD", "NORDX", "NORDX-ABT01", "NORD-", "*", "NORD-*", "NORD-&#42;"):
                self.assertEqual(names(self.state(f"APP_LESEN(OKZ={value})")), [], value)

    def test_entry_overlapping_with_this_installation_is_no_choice(self):
        role = "APP_LESEN(OKZ=TEST-ABT-1,OKZ=TEST-ABT-2,OKZ=ANDERS-1)"
        for own, other, offered in (
            ("OKZ=TEST-*", "OKZ=TEST-ABT-1", False), ("OKZ=TEST-ABT-1", "OKZ=TEST-*", False), ("OKZ=TEST-*", "OKZ=TEST-*", False),
            ("OKZ=TEST-*", "OKZ=TEST-ABT-*", False), ("OKZ=TEST-ABT-*", "OKZ=TEST-*", False),
            ("OKZ=TEST-*", "OKZ=ANDERS-*,OKZ=TEST-ABT-1", False), ("OKZ=*", "OKZ=ANDERS-*", False),
            ("OKZ=TEST-*,BEREICH=*", "OKZ=TEST-ABT-1", False), ("OKZ=TEST-ABT-1", "OKZ=TEST-*,BEREICH=*", False),
            ("OKZ=TEST-*", "OKZ=ANDERS-*", True), ("OKZ=TEST-ABT-1", "OKZ=TEST-ABT-2", True), ("OKZ=TESTX-*", "OKZ=TEST-*", True),
        ):
            with self.subTest(own=own, other=other), self.with_own(own):
                self.store({**NORD, "organisations": other})
                self.assertEqual(names(self.state(role)), ["Amt Nord"] if offered else [])

    def test_any_value_overlaps_with_a_fixed_one(self):
        role = "APP_LESEN(OKZ=TEST-ABT01,BEREICH=7)"
        for own, other, offered in (
            ("OKZ=TEST-*,BEREICH=7", "OKZ=TEST-ABT01,BEREICH=*", False), ("OKZ=TEST-ABT01,BEREICH=*", "OKZ=TEST-*,BEREICH=7", False),
            ("OKZ=TEST-*,BEREICH=8", "OKZ=TEST-ABT01,BEREICH=7", True), ("OKZ=ANDERS-1,BEREICH=7", "OKZ=TEST-ABT01,BEREICH=*", True),
        ):
            with self.subTest(own=own, other=other), self.with_own(own):
                self.store({**NORD, "organisations": other})
                self.assertEqual(names(self.state(role)), ["Amt Nord"] if offered else [])

    def test_a_key_only_one_side_demands_means_no_overlap(self):
        for own, other in (("OKZ=TEST-*,BEREICH=7", "OKZ=TEST-ABT01"), ("OKZ=TEST-*", "OKZ=TEST-ABT01,BEREICH=7")):
            with self.subTest(own=own, other=other):
                self.assertFalse(portal_roles.share_a_role(portal_roles.parse_organisations(own), portal_roles.parse_organisations(other)))

    def test_stored_unclear_pattern_is_ignored(self):
        for value in ("TEST*", "*-02", "TEST-0*", "TEST-&#42;"):
            self.store({**NORD, "organisations": f"OKZ={value}"}, SUED)
            self.assertEqual(names(self.state(f"{HERE};APP_LESEN(OKZ=TEST-02,OKZ=TEST-03,OKZ={value})")), ["Amt Süd"], value)

    def test_name_from_a_pattern_is_the_part_before_the_separator(self):
        self.store(name="")
        for own, expected in (("OKZ=TEST-*", "TEST"), ("OKZ=TEST,OKZ=TEST-*", "TEST"), ("OKZ=TEST/A-*,BEREICH=7-*", "TEST/A")):
            role = "APP_LESEN(OKZ=TEST/A-1,BEREICH=7-1)" if "BEREICH" in own else "APP_LESEN(OKZ=TEST-ABT01)"
            with self.subTest(own=own), self.with_own(own):
                self.assertEqual(self.state(role)["organisation"], expected)

    def test_address_in_the_request_changes_nothing(self):
        roles = "APP_LESEN(OKZ=TEST-02)"
        expected = self.state(roles)
        for query in ("next=https://boese.example.org", "url=https://boese.example.org", "weitergeleitet=1"):
            self.assertEqual(self.state(roles, path=f"/api/v1/auth/status?{query}"), expected)
        self.assertEqual(self.state(roles, **{"Referer": "https://boese.example.org", "X-Forwarded-Host": "boese.example.org"}), expected)

    def test_without_a_name_the_value_from_the_configuration_is_shown(self):
        self.store(name="")
        self.assertEqual(self.state(HERE)["organisation"], "TEST-01")
        with override_settings(KIKOKON_PROXY_ORGANISATIONS=(("OKZ", "*"),)):
            self.assertNotIn("organisation", self.state(HERE))

    def test_forwarded_groups_work_like_portal_roles(self):
        with override_settings(KIKOKON_PROXY_INPUT="forwarded"):
            state = self.client.get("/api/v1/auth/status", REMOTE_ADDR=PROXY, headers={
                "X-Forwarded-User": "zoe", "X-KIKokon-Proxy-Secret": SECRET, "X-Forwarded-Subject": "zoe-1",
                "X-Forwarded-Groups": f"{HERE},APP_LESEN(OKZ=TEST-02)",
            }).json()
        self.assertEqual((state["organisation"], names(state)), ("Amt Mitte", ["Amt Nord"]))

    def test_plain_groups_give_no_choice(self):
        with override_settings(KIKOKON_PROXY_INPUT="forwarded", KIKOKON_PROXY_GROUP_FORMAT="plain", KIKOKON_PROXY_ORGANISATIONS=(),
                               KIKOKON_PROXY_GROUP_ROLES={"gruppe": "DEVELOPER"}):
            state = self.read("zoe", "gruppe,APP_LESEN(OKZ=TEST-02)", "/api/v1/auth/status", **{"X-Forwarded-Subject": "zoe-1"}).json()
        self.assertEqual((state["authenticated"], names(state)), (True, []))

    def test_unusable_stored_entry_never_blocks_the_sign_in(self):
        broken = [{**NORD, key: value} for key in ("name", "url", "organisations") for value in (5, None, ["a"], {"a": 1}, True, "")]
        self.store("kaputt", {"name": "Amt Ost"}, {**NORD, "organisations": "OKZ="}, *broken, NORD)
        self.assertEqual(names(self.state(f"{HERE};APP_LESEN(OKZ=TEST-02)")), ["Amt Nord"])
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)


    def test_stored_address_is_checked_again_before_it_is_offered(self):
        for url in BAD_ADDRESSES:
            with self.subTest(url=url):
                self.store({**NORD, "url": url})
                for roles in (f"{HERE};APP_LESEN(OKZ=TEST-02)", "APP_LESEN(OKZ=TEST-02)"):
                    self.assertEqual(names(self.state(roles)), [])

    def test_rule_with_its_own_parameter_counts_completely(self):
        self.store({**NORD, "organisations": "OKZ=TEST-02,BEREICH=*"})
        with override_settings(KIKOKON_PROXY_GROUP_ROLES={"APP_ADMIN(BEREICH=7)": "ADMIN"}):
            self.assertEqual(names(self.state("APP_ADMIN(OKZ=TEST-02)")), [])
            self.assertEqual(names(self.state("APP_ADMIN(OKZ=TEST-02,BEREICH=8)")), [])
            self.assertEqual(names(self.state("APP_ADMIN(OKZ=TEST-02,BEREICH=7)")), ["Amt Nord"])


@override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="")
class WithoutProxyTests(TestCase):
    def test_status_stays_unchanged(self):
        before = self.client.get("/api/v1/auth/status").json()
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(other_installations=[NORD], organisation_name="Amt Mitte")
        after = self.client.get("/api/v1/auth/status", headers={"X-PVP-ROLES": "APP_LESEN(OKZ=TEST-02)", "X-Forwarded-User": "zoe"})
        self.assertEqual({**after.json(), "brand_product_name": ""}, {**before, "brand_product_name": ""})
        self.assertNotIn("organisation", after.json())
        self.assertNotIn("other_installations", after.json())


class CleanTests(SimpleTestCase):
    def assert_rejected(self, *entries):
        with self.assertRaises(ValueError):
            installations.clean(list(entries))

    def test_only_https_and_localhost_addresses(self):
        for url in (
            "https://portal.example.org/org.example.kikokon-t/", "https://portal.example.org/org.example.kikokon-u",
            "https://nord.example.org", "https://nord.example.org:8443/a", "http://localhost", "http://localhost:3001",
            "https://NORD.example.org", "https://192.0.2.7", "https://[2001:db8::1]:8443", "https://nord", "https://xn--mnchen-3ya.example.org",
        ):
            self.assertEqual(installations.clean([{**NORD, "url": f" {url} "}])[0]["url"], url)
        for url in BAD_ADDRESSES:
            with self.subTest(url=url):
                self.assert_rejected({**NORD, "url": url})

    def test_name_and_parameter_are_required_and_readable(self):
        for change in (
            {"name": " "}, {"name": "a\nb"}, {"organisations": ""}, {"organisations": "TEST-02"}, {"organisations": "OKZ=*"},
            {"organisations": "APP(OKZ=TEST-02)"}, {"organisations": "OKZ=TEST-02;OKZ=TEST-03"},
            {"organisations": "OKZ=TEST*"}, {"organisations": "OKZ=TEST-02,OKZ=*-ABT01"}, {"organisations": "OKZ=TEST-&#42;"},
        ):
            with self.subTest(change=change):
                self.assert_rejected({**NORD, **change})
        with self.assertRaisesRegex(ValueError, "Amt Nord.*Stern"):
            installations.clean([{**NORD, "organisations": "OKZ=TEST*"}])
        self.assertEqual(installations.clean([{**NORD, "organisations": "OKZ=TEST-*"}])[0]["organisations"], "OKZ=TEST-*")
        self.assertEqual(installations.clean([{**NORD, "organisations": "OKZ=TEST-02,BEREICH=*"}])[0]["organisations"], "OKZ=TEST-02,BEREICH=*")

    def test_same_address_twice_is_one_installation(self):
        self.assert_rejected(NORD, {**SUED, "url": "https://NORD.example.org/"})

    def test_role_without_parameter_or_with_another_name_leads_nowhere(self):
        roles = portal_roles.parse("APP_ADMIN(OKZ=TEST-02);APP_LESEN;FREMD(OKZ=TEST-02)")
        for rules, count in ((("APP_ADMIN()", "APP_LESEN"), 0), (("app_admin",), 1), (("APP_ADMIN(OKZ=TEST-01)",), 1)):
            with self.subTest(rules=rules):
                found = installations.entitled([NORD], roles, [portal_roles.parse_rule(rule) for rule in rules], ())
                self.assertEqual(len(found), count)


@PORTAL
class InstallationSettingsTests(ProxyTestCase):
    def send(self, method, payload=None, roles="APP_ADMIN(OKZ=TEST-01)", path="/api/v1/settings/"):
        headers = {**ZOE, "X-KIKokon-Proxy-Secret": SECRET, "X-PVP-ROLES": roles, "Origin": "http://testserver"}
        return getattr(self.client, method)(
            path, data=json.dumps(payload) if payload is not None else None, content_type="application/json",
            headers=headers, REMOTE_ADDR=PROXY,
        )

    def test_default_is_empty(self):
        state = self.send("get").json()
        self.assertEqual((state["organisation_name"], state["other_installations"]), ("", []))

    def test_admin_saves_and_resets_the_list_with_a_record(self):
        response = self.send("put", {"organisation_name": " Amt Mitte ", "other_installations": [NORD, SUED]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["organisation_name"], response.json()["other_installations"]), ("Amt Mitte", [NORD, SUED]))
        self.assertEqual(self.send("post", path="/api/v1/settings/reset").json()["other_installations"], [])
        entries = WorkerCommandAuditLog.objects.filter(field_name="other_installations").order_by("created_at")
        self.assertEqual([entry.action for entry in entries], ["UPDATE", "RESET"])

    def test_invalid_address_is_rejected_and_nothing_is_saved(self):
        response = self.send("put", {"organisation_name": "Neu", "other_installations": [NORD, {**SUED, "url": "http://sued.example.org"}]})
        self.assertEqual(response.status_code, 422)
        self.assertIn("https://", response.json()["detail"])
        self.assertIn("Amt Süd", response.json()["detail"])
        stored = SystemSettings.get_solo()
        self.assertEqual((stored.organisation_name, stored.other_installations), ("", []))

    def test_damaged_list_can_be_read_and_repaired(self):
        SystemSettings.get_solo()
        for stored, shown in (("kaputt", []), ({"a": 1}, []), (None, []), ([5, {**NORD, "url": 7}], [{**NORD, "url": ""}])):
            with self.subTest(stored=stored):
                SystemSettings.objects.filter(pk=1).update(other_installations=Value(stored, JSONField()))
                response = self.send("get")
                self.assertEqual((response.status_code, response.json()["other_installations"]), (200, shown))
                self.assertEqual(self.send("put", {"other_installations": [NORD]}).json()["other_installations"], [NORD])

    def test_only_admins_read_or_change_the_list(self):
        self.assertEqual(self.send("get", roles=HERE).status_code, 403)
        self.assertEqual(self.send("put", {"other_installations": [NORD]}, roles=HERE).status_code, 403)

    def test_changing_the_targets_needs_a_sign_in(self):
        with override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_TRUSTED_PROXIES=[], KIKOKON_WRITE_PROTECTION="off"):
            response = self.client.put(
                "/api/v1/settings/", data=json.dumps({"other_installations": [NORD]}), content_type="application/json",
                headers={"X-KIKokon-Role": "ADMIN", "Origin": "http://testserver"},
            )
        self.assertIn(response.status_code, (401, 403), response.content)
        self.assertEqual(SystemSettings.get_solo().other_installations, [])


class MigrationTests(TestCase):
    def test_older_version_can_write_without_the_new_columns(self):
        operations = import_module("apps.system_settings.migrations.0068_other_installations").Migration.operations
        self.assertEqual(
            {o.name: (o.field.get_default(), o.field.db_default) for o in operations},
            {"organisation_name": ("", ""), "other_installations": ([], [])},
        )
        SystemSettings.get_solo()
        columns = [f.column for f in SystemSettings._meta.concrete_fields if f.name not in ("organisation_name", "other_installations")]
        listed = ", ".join(f'"{column}"' for column in columns)
        with connection.cursor() as cursor:
            cursor.execute("CREATE TEMPORARY TABLE old_row AS SELECT * FROM system_settings_systemsettings")
            cursor.execute("DELETE FROM system_settings_systemsettings")
            cursor.execute(f"INSERT INTO system_settings_systemsettings ({listed}) SELECT {listed} FROM old_row")
        stored = SystemSettings.objects.get(pk=1)
        self.assertEqual((stored.organisation_name, stored.other_installations), ("", []))
