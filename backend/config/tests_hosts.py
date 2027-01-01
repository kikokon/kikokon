"""TW-876: Erlaubte Adressen der Compose-Vorlagen und saubere Logzeilen."""
import re

import yaml
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase, override_settings

from config.hosts import split_lan
from config.log_text import one_line
from config.profiles import load_config, validate_startup_config
from config.tests_deploy_templates import COMPOSE_FILE, PORTAINER_FILE


class LanHostsTests(SimpleTestCase):
    def status(self, host):
        return Client().get("/api/v1/health", headers={"Host": host}).status_code

    def test_lan_allows_addresses_that_no_foreign_site_can_use(self):
        allowed, lan = split_lan(["localhost", "LAN", "kikokon.example.org", "punkt.example.org."], ["https://portal.example.org:8443", "https://*.example.net"])
        self.assertEqual(allowed, ["*"])
        with override_settings(ALLOWED_HOSTS=allowed, LAN_HOSTS=lan):
            for host in ("localhost:8000", "192.0.2.10:3080", "[2001:db8::1]:3080", "raspberrypi", "kikokon-backend:8000", "pi.local", "pi.lan",
                         "pi.home.arpa", "pi.internal", "kikokon.example.org", "portal.example.org:8443", "a.example.net", "PORTAL.Example.org",
                         "portal.example.org.", "pi.local.", "punkt.example.org"):
                with self.subTest(host=host):
                    self.assertEqual(self.status(host), 200)
            for host in ("fremd.example.com", "192.0.2.10.example.com", "local.example.com", "portal.example.org.example.com", "pi.local.example.com", "a b"):
                with self.subTest(host=host):
                    self.assertEqual(self.status(host), 400)

            forwarded = Client().get("/api/v1/health", headers={"Host": "fremd.example.com", "X-Forwarded-Host": "localhost"})
            self.assertEqual(forwarded.status_code, 400)

    def test_without_lan_nothing_changes(self):
        for hosts in (["*"], ["kikokon.example.org"], []):
            self.assertEqual(split_lan(hosts, ["https://portal.example.org"]), (hosts, None))

    def test_templates_allow_lan_by_default_and_always_localhost(self):
        for path in (COMPOSE_FILE, PORTAINER_FILE, COMPOSE_FILE.with_name("docker-compose.login-proxy.yml")):
            with self.subTest(path=path.name):
                environment = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["backend"]["environment"]
                self.assertIn("DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,${DJANGO_ALLOWED_HOSTS:-lan}", environment)

    def test_organisation_rejects_lan(self):
        from config.tests_organisation_profile import _valid_org_env

        with self.assertRaisesRegex(ImproperlyConfigured, "DJANGO_ALLOWED_HOSTS"):
            validate_startup_config(load_config(environ=_valid_org_env(self, DJANGO_ALLOWED_HOSTS="kikokon.example.org,lan")))


class PortainerTemplateIsNeutralTests(SimpleTestCase):
    def test_no_assumptions_about_other_services(self):
        text = PORTAINER_FILE.read_text(encoding="utf-8")
        for word in ("Grafana", "belegt", "Sovereign", "Stack-Name"):
            self.assertNotIn(word, text)
        self.assertEqual(set(yaml.safe_load(text)["volumes"]), {"kikokon_doctor", "kikokon_data", "kikokon_docs"})

    def test_data_volumes_are_never_created_silently(self):
        """Ohne Angabe oder mit falschem Namen startet nichts. Ein neu angelegtes Volume hieße leere Datenbank."""
        template = yaml.safe_load(PORTAINER_FILE.read_text(encoding="utf-8"))
        for key, variable in (("kikokon_data", "KIKOKON_DATA_VOLUME"), ("kikokon_docs", "KIKOKON_DOCS_VOLUME")):
            volume = template["volumes"][key]
            self.assertIs(volume["external"], True)
            self.assertRegex(volume["name"], rf"^\$\{{{variable}:\?[^}}]+\}}$")
        mounts = template["services"]["backend"]["volumes"]
        self.assertIn("kikokon_data:/app/data", mounts)
        self.assertIn("kikokon_docs:/app/docs", mounts)


class OneLineTests(SimpleTestCase):
    def test_no_line_break_or_control_character_survives(self):
        self.assertEqual(one_line("a\r\nb\x1b[31m\x00c\u2028d\x85e\u202ef", 50), "a b [31m c d e f")
        self.assertEqual(one_line("x" * 99, 60), "x" * 60)
        self.assertEqual(one_line(None, 5), "")
