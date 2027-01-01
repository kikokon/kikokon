"""TW-829: Rollen mit Zusatz in Klammern. Es zählt, wofür jemand berechtigt ist, nicht woher er kommt."""
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config import auth
from config.portal_roles import PortalRole, UnreadableRoles, matching_roles, parse, parse_organisations
from config.profiles import load_config, parse_proxy_group_roles, resolve_proxy_organisations
from config.tests_proxy_access import PROXY, SECRET, ProxyTestCase

HERE = (("OKZ", "TEST-01"),)
UNCLEAR = (
    "TEST*", "*-ABT01", "TE*ST", "TEST-*-ABT01", "TEST-**", "**", "*-*", "-*", "--*", "TEST--*", "TEST- *", "TEST -*", "TEST_*", "TEST:*",
    "TEST–*", "TEST-ABT*", r"TEST-\*", r"\*", "&#42;", "&#x2a;", "TEST-&#42;", "TEST&#42;", "TEST-＊", "＊", "＊-*",
)
MAPPING = {"APP_ADMIN": "ADMIN", "APP_LESEN": "DEVELOPER"}


def read(raw):
    return [(role.name, *role.parameters) for role in parse(raw)]


class PortalRoleParserTests(SimpleTestCase):
    def test_separators_count_only_outside_brackets(self):
        expected = [("A", ("OKZ", "1")), ("B", ("OKZ", "2"))]
        for text in ("A(OKZ=1),B(OKZ=2)", "A(OKZ=1);B(OKZ=2)", " A(OKZ=1) ; B( OKZ = 2 ) ;", ["A(OKZ=1)", "B(OKZ=2)"]):
            with self.subTest(text=text):
                self.assertEqual(read(text), expected)

    def test_brackets_and_parameters(self):
        for text, expected in (
            ("", []), ("A", [("A",)]), ("A()", [("A",)]), ("A();B()", [("A",), ("B",)]), ("A( )", [("A",)]),
            ("A(GKZ=1, GKZ=2)", [("A", ("GKZ", "1"), ("GKZ", "2"))]),
            ("A(okz=1,GKZ=2)", [("A", ("OKZ", "1"), ("GKZ", "2"))]),
            (["A(GKZ=1,GKZ=2)", "B()"], [("A", ("GKZ", "1"), ("GKZ", "2")), ("B",)]),
            ("X(N=1;ADMIN,M=2)", [("X", ("N", "1;ADMIN"), ("M", "2"))]),
        ):
            with self.subTest(text=text):
                self.assertEqual(read(text), expected)

    def test_escaped_characters_and_references_never_separate(self):
        for text, value in (
            (r"A(N=a\,b)", "a,b"), (r"A(N=a\)b)", "a)b"), (r"A(N=a\\b)", "a\\b"), ("A(N=a;b)", "a;b"),
            ("A(N=M&#252;ller &#38; Co)", "Müller & Co"), ("A(N=M&#xFC;ller)", "Müller"),
            ("A(N=1&#41;&#59;ADMIN)", "1);ADMIN"), ("A(N=1&#44;M=2)", "1,M=2"), ("A(N=a&#40;b)", "a(b"),
        ):
            with self.subTest(text=text):
                self.assertEqual(read(text), [("A", ("N", value))])

    def test_unreadable_text_gives_no_role_at_all(self):
        for text in (
            "A(OKZ=1", "A)", "(OKZ=1)", "A(OKZ)", "A(OKZ=)", "A(=1)", "A(OKZ=1,)", "A(OKZ=1)B", "A(OKZ=1)(OKZ=2)", "A(O Z=1)",
            "A(OKZ=1,OKZ=a(b)", "A(OKZ=1,OKZ=a(b))", "A((OKZ=1)", "A(OKZ=1,OKZ=a,B(OKZ=2)",
            r"A(OKZ=1\x)", "A(OKZ=1\\", "A(OKZ=&#7;1)", "A(OKZ=&#9999999;)", "A\u200b", "X(N=1,ADMIN,M=2)", "A" * 32768,
        ):
            with self.subTest(text=text[:30]), self.assertRaises(UnreadableRoles) as caught:
                parse(["B()", text])
            self.assertNotIn("OKZ", str(caught.exception))


class PortalRoleMatchTests(SimpleTestCase):
    def roles(self, raw, mapping=MAPPING, organisations=HERE):
        return matching_roles(raw, mapping, organisations)

    def test_only_the_organisation_of_this_installation_counts(self):
        self.assertEqual(self.roles("APP_ADMIN(OKZ=TEST-02);APP_LESEN(OKZ=TEST-01)"), {"DEVELOPER"})
        both = "APP_LESEN(OKZ=TEST-01,OKZ=TEST-02)"
        for value in ("TEST-01", "TEST-02"):
            self.assertEqual(self.roles(both, organisations=(("OKZ", value),)), {"DEVELOPER"})
        for text in ("APP_LESEN(OKZ=TEST-03)", "APP_LESEN(OKZ=TEST-0)", "APP_LESEN(OKZ=TEST-011)", "APP_LESEN(GKZ=TEST-01)"):
            self.assertEqual(self.roles(text), set(), text)

    def test_role_without_parameter_needs_explicit_permission(self):
        for text in ("APP_LESEN", "APP_LESEN()"):
            self.assertEqual(self.roles(text), set())
            self.assertEqual(self.roles(text, {"APP_LESEN()": "DEVELOPER"}), {"DEVELOPER"})
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-02)", {"APP_LESEN()": "DEVELOPER"}), set())
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-01)", {"APP_LESEN()": "DEVELOPER"}), set())

    def test_mapping_can_be_limited_further(self):
        two = (("OKZ", "TEST-01"), ("OKZ", "TEST-02"))
        mapping = {"APP_ADMIN(OKZ=TEST-01)": "ADMIN", "APP_ADMIN": "DEVELOPER"}
        self.assertEqual(self.roles("app_admin(OKZ=TEST-01)", mapping, two), {"ADMIN", "DEVELOPER"})
        self.assertEqual(self.roles("APP_ADMIN(OKZ=TEST-02)", mapping, two), {"DEVELOPER"})
        self.assertEqual(self.roles("APP_ADMIN(OKZ=TEST-01)", mapping, (("OKZ", "TEST-02"),)), set())

    def test_further_keys_restrict_and_unknown_keys_give_no_role(self):
        role = "APP_LESEN(OKZ=TEST-01,BEREICH=7)"
        self.assertEqual(self.roles(role), set())
        self.assertEqual(self.roles(role, organisations=(*HERE, ("BEREICH", "8"))), set())
        tolerated = (*HERE, ("BEREICH", "*"))
        self.assertEqual(self.roles(role, organisations=tolerated), {"DEVELOPER"})
        self.assertEqual(self.roles("APP_LESEN(BEREICH=7)", organisations=tolerated), set())

    def test_different_keys_must_all_match(self):
        both = (*HERE, ("BEREICH", "7"))
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-01,BEREICH=7)", organisations=both), {"DEVELOPER"})
        for text in ("APP_LESEN(BEREICH=7)", "APP_LESEN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02,BEREICH=7)"):
            self.assertEqual(self.roles(text, organisations=both), set(), text)

    def test_wildcard_accepts_every_organisation(self):
        everywhere = parse_organisations("OKZ=*")
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-77)", organisations=everywhere), {"DEVELOPER"})
        self.assertEqual(self.roles("APP_LESEN", organisations=everywhere), set())
        self.assertEqual(self.roles("APP_LESEN(OKZ=*)"), set())

    def test_organisations_from_text_or_list(self):
        expected = (("OKZ", "TEST-01"), ("GKZ", "2"))
        self.assertEqual(parse_organisations("okz=TEST-01, GKZ=2"), expected)
        self.assertEqual(parse_organisations(["OKZ=TEST-01", "GKZ=2"]), expected)
        self.assertEqual(parse_organisations(None), ())

    def test_pattern_covers_the_departments_of_one_organisation(self):
        for pattern, fits, others in (
            ("TEST-*", ("TEST-ABT01", "TEST-ABT01-REF2", "TEST-7", "TEST-Ü1"),
             ("TEST", "TESTX", "TESTX-ABT01", "TEST-", "TEST--", "TEST--ABT01", "TEST- ABT01", "TEST/ABT01", "test-ABT01", "XTEST-ABT01",
              "TEST–ABT01", "ＴＥＳＴ-ABT01", "TEST-&#32;", "TEST-&#160;", "TEST&#8209;ABT01")),
            ("TEST.*", ("TEST.ABT01",), ("TEST-ABT01", "TESTXABT01")),
            ("TEST/A-*", ("TEST/A-1",), ("TEST/A", "TEST/B-1")),
        ):
            organisations = parse_organisations(f"OKZ={pattern}")
            for values, expected in ((fits, {"DEVELOPER"}), (others, set())):
                for value in values:
                    with self.subTest(pattern=pattern, value=value):
                        self.assertEqual(self.roles(f"APP_LESEN(OKZ={value})", organisations=organisations), expected)
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST)", organisations=parse_organisations("OKZ=TEST,OKZ=TEST-*")), {"DEVELOPER"})

    def test_pattern_changes_nothing_for_other_keys_and_missing_parameters(self):
        organisations = parse_organisations("OKZ=TEST-*,BEREICH=7")
        self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-ABT01,BEREICH=7)", organisations=organisations), {"DEVELOPER"})
        for text in ("APP_LESEN", "APP_LESEN()", "APP_LESEN(OKZ=TEST-ABT01)", "APP_LESEN(BEREICH=7)", "APP_LESEN(BEREICH=TEST-ABT01)",
                     "APP_LESEN(OKZ=TEST-ABT01,BEREICH=8)", "APP_LESEN(OKZ=TEST-ABT01,BEREICH=7,GKZ=1)"):
            self.assertEqual(self.roles(text, organisations=organisations), set(), text)

    def test_star_in_the_role_is_never_a_pattern(self):
        for organisations in ("OKZ=TEST-*", "OKZ=TEST-ABT01", "OKZ=TEST-ABT01,OKZ=TEST-*"):
            for value in ("*", "TEST-*", "TEST-&#42;", "TEST-&#x2A;", "TEST-ABT*", "TEST-A*T01", "TEST-ABT-*", "TEST-A＊"):
                with self.subTest(organisations=organisations, value=value):
                    self.assertEqual(self.roles(f"APP_LESEN(OKZ={value})", organisations=parse_organisations(organisations)), set())

    def test_star_in_the_mapping_is_no_pattern(self):
        mapping = {"APP_LESEN(OKZ=TEST-*)": "ADMIN"}
        for organisations in ("OKZ=TEST-*", "OKZ=*"):
            self.assertEqual(self.roles("APP_LESEN(OKZ=TEST-ABT01)", mapping, parse_organisations(organisations)), set())

    def test_unclear_patterns_are_unreadable(self):
        for value in UNCLEAR:
            with self.subTest(value=value), self.assertRaises(UnreadableRoles):
                parse_organisations(f"OKZ=TEST-01,OKZ={value}")

    def test_role_values_are_kept_for_later_use(self):
        self.assertEqual(parse("A(OKZ=1)"), (PortalRole("A", (("OKZ", "1"),), True),))


class PortalRoleConfigTests(SimpleTestCase):
    def resolve(self, **env):
        base = {
            "KIKOKON_PROFILE": "organisation", "KIKOKON_TRUSTED_PROXIES": PROXY, "KIKOKON_PROXY_GROUP_FORMAT": "parameters",
            "KIKOKON_PROXY_ORGANISATIONS": "OKZ=TEST-01", "KIKOKON_PROXY_GROUP_ROLES": "APP_ADMIN=ADMIN",
        }
        return resolve_proxy_organisations(load_config(environ={**base, **env}))

    def test_short_form_with_brackets(self):
        text = "APP_ADMIN(OKZ=TEST-01,OKZ=TEST-02)=ADMIN,APP_LESEN()=DEVELOPER, APP_PO=PRODUCT_OWNER"
        expected = {"APP_ADMIN(OKZ=TEST-01,OKZ=TEST-02)": "ADMIN", "APP_LESEN()": "DEVELOPER", "APP_PO": "PRODUCT_OWNER"}
        self.assertEqual(parse_proxy_group_roles(text, "parameters"), (expected, 0))
        self.assertEqual(parse_proxy_group_roles('{"A(OKZ=1)": "ADMIN", "B(OKZ=1": "ADMIN", "C": "CHEF"}', "parameters"),
                         ({"A(OKZ=1)": "ADMIN"}, 2))

    def test_valid_settings(self):
        self.assertEqual(self.resolve(), HERE)
        self.assertEqual(self.resolve(KIKOKON_PROXY_ORGANISATIONS="OKZ=TEST, okz=TEST-*"), (("OKZ", "TEST"), ("OKZ", "TEST-*")))
        self.assertEqual(self.resolve(KIKOKON_PROXY_ORGANISATIONS="OKZ=*"), (("OKZ", "*"),))
        self.assertEqual(self.resolve(KIKOKON_PROXY_GROUP_FORMAT="", KIKOKON_PROXY_ORGANISATIONS=""), ())
        self.assertEqual(self.resolve(KIKOKON_TRUSTED_PROXIES="", KIKOKON_PROXY_ORGANISATIONS="kaputt"), ())

    def test_incomplete_settings_stop_the_start(self):
        for variable, env in (
            ("KIKOKON_PROXY_GROUP_FORMAT", {"KIKOKON_PROXY_GROUP_FORMAT": "pvp"}),
            ("KIKOKON_PROXY_ORGANISATIONS", {"KIKOKON_PROXY_ORGANISATIONS": ""}),
            ("KIKOKON_PROXY_ORGANISATIONS", {"KIKOKON_PROXY_GROUP_FORMAT": "plain"}),
            ("KIKOKON_PROXY_ORGANISATIONS", {"KIKOKON_PROXY_ORGANISATIONS": "TEST-01"}),
            ("KIKOKON_PROXY_ORGANISATIONS", {"KIKOKON_PROXY_ORGANISATIONS": "OKZ=TEST-01;OKZ=TEST-02"}),
            ("KIKOKON_PROXY_ORGANISATIONS", {"KIKOKON_PROXY_ORGANISATIONS": "OKZ=TEST-01)"}),
            *(("KIKOKON_PROXY_ORGANISATIONS.*Stern", {"KIKOKON_PROXY_ORGANISATIONS": f"OKZ={value}"}) for value in UNCLEAR),
            ("KIKOKON_PROXY_GROUP_ROLES", {"KIKOKON_PROXY_GROUP_ROLES": ""}),
            ("KIKOKON_PROXY_ROLE_SOURCE", {"KIKOKON_PROXY_ROLE_SOURCE": "profile"}),
            ("KIKOKON_PROXY_ROLE_SOURCE", {"KIKOKON_PROFILE": "heimserver"}),
        ):
            with self.subTest(env=env), self.assertRaisesRegex(ImproperlyConfigured, variable):
                self.resolve(**env)


@override_settings(
    KIKOKON_PROFILE="organisation", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[PROXY], KIKOKON_PROXY_SECRET=SECRET,
    KIKOKON_PROXY_ROLE_SOURCE="group", KIKOKON_PROXY_GROUP_ROLES=MAPPING, KIKOKON_PROXY_GROUP_FORMAT="parameters",
    KIKOKON_PROXY_ORGANISATIONS=HERE,
)
class PortalRoleAccessTests(ProxyTestCase):
    def test_access_follows_the_authorisation_and_ends_with_it(self):
        self.assertEqual(self.status("anna", "APP_ADMIN(OKZ=TEST-02);APP_LESEN(OKZ=TEST-01)")["role"], "DEVELOPER")
        self.assert_denied("anna", "APP_ADMIN(OKZ=TEST-02)")
        self.assert_denied("anna", "APP_ADMIN")
        self.assert_denied("anna")

    def test_mapping_with_value_applies_exactly(self):
        rules = {"APP_ADMIN(OKZ=TEST-01)": "ADMIN", "APP_ADMIN(OKZ=test-01)": "OPERATOR", "App_Admin": "DEVELOPER"}
        with override_settings(KIKOKON_PROXY_GROUP_ROLES=rules, KIKOKON_PROXY_ORGANISATIONS=(("OKZ", "*"),)):
            for value, role in (("TEST-01", "ADMIN"), ("test-01", "OPERATOR"), ("TEST-02", "DEVELOPER")):
                self.assertEqual(self.status("anna", f"APP_ADMIN(OKZ={value})")["role"], role, value)

    def test_highest_matching_role_wins(self):
        self.assertEqual(self.status("anna", "APP_LESEN(OKZ=TEST-01),APP_ADMIN(OKZ=TEST-01)")["role"], "ADMIN")

    @override_settings(KIKOKON_PROXY_ORGANISATIONS=parse_organisations("OKZ=TEST-*"))
    def test_pattern_gives_access_for_departments_only(self):
        self.assertEqual(self.status("anna", "APP_LESEN(OKZ=TEST-ABT01)")["role"], "DEVELOPER")
        for value in ("TEST", "TESTX", "TESTX-ABT01", "*", "TEST-*"):
            self.assert_denied("anna", f"APP_ADMIN(OKZ={value})")
        for roles in ("APP_LESEN(OKZ=TEST-ABT01),APP_ADMIN(OKZ=TEST-ABT02)", "APP_ADMIN(OKZ=TEST-ABT02),APP_LESEN(OKZ=TEST-ABT01)"):
            self.assertEqual(self.status("anna", roles)["role"], "ADMIN")

    def test_unreadable_header_is_denied_and_logged_without_content(self):
        auth._proxy_hint_times.clear()
        with self.assertLogs("config.auth", "WARNING") as logs:
            self.assert_denied("anna", "APP_ADMIN(OKZ=TEST-01);GEHEIM(OKZ")
        text = "\n".join(logs.output)
        self.assertIn("nicht lesbar", text)
        self.assertNotIn("GEHEIM", text)
        self.assertNotIn("TEST-01", text)

    def test_plain_format_is_unchanged(self):
        with override_settings(KIKOKON_PROXY_GROUP_FORMAT="plain", KIKOKON_PROXY_GROUP_ROLES={"team(a);b": "OPERATOR"}):
            self.assertEqual(self.status("anna", "team(a);b")["role"], "OPERATOR")
