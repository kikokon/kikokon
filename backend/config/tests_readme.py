"""TW-499: Öffentliches README auf Englisch, deutsche Fassung als README.de.md.

Prüft Sprachfassungen, gegenseitige Verlinkung, Claim und Logo, lokale Links und Bilder sowie,
dass der Quick start nur Dateien und Werte nutzt, die im Exportbaum vorhanden sind.
"""
import re
from pathlib import Path

import yaml
from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
README_EN = REPO_ROOT / "README.md"
README_DE = REPO_ROOT / "README.de.md"
COMPOSE_FILE = REPO_ROOT / "docker" / "docker-compose.yml"

# Markdown-Links/Bilder und HTML-Attribute src/srcset/href.
LOCAL_TARGET = re.compile(r"\]\(([^)\s]+)\)|(?:src|srcset|href)=\"([^\"]+)\"")
# Altes Bild, Altnamen und Hinweise auf den privaten Betrieb.
FORBIDDEN = re.compile(
    r"musterland|smart-home|threadweaver|antigravity|imac|ai[\s_-]*task[\s_-]*manager|home-lab"
    r"|heimaufbau|\bbmf\b|landes|behörde",
    re.IGNORECASE,
)


def _quick_start_commands(text: str, heading: str) -> str:
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    return "\n".join(re.findall(r"```bash\n(.*?)```", section, re.DOTALL))


class PublicReadmeTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.en = README_EN.read_text(encoding="utf-8")
        cls.de = README_DE.read_text(encoding="utf-8")

    def test_languages_link_each_other(self):
        self.assertIn('href="README.de.md"', self.en)
        self.assertIn('href="README.md"', self.de)
        self.assertIn("## Quick start", self.en)
        self.assertIn("## Schnellstart", self.de)
        self.assertNotIn("Schnellstart", self.en)

    def test_claim_and_logo_per_language(self):
        self.assertIn("Many Threads. One Solution.", self.en)
        self.assertIn("docs/brand/01-Logo/KIKokon-mit-Claim-EN-light.svg", self.en)
        self.assertIn("docs/brand/01-Logo/KIKokon-mit-Claim-EN-dark.svg", self.en)
        self.assertIn("Viele Fäden. Ein Ergebnis.", self.de)

    def test_license_and_trademark_exception(self):
        for text in (self.en, self.de):
            self.assertIn("EUPL 1.2", text)
            for target in ("LICENSE", "NOTICE", "TRADEMARKS.md", "SECURITY.md", "CONTRIBUTING.md"):
                self.assertIn(f"]({target})", text, target)

    def test_no_old_picture_or_legacy_names(self):
        for name, text in (("README.md", self.en), ("README.de.md", self.de)):
            with self.subTest(readme=name):
                self.assertEqual(FORBIDDEN.findall(text), [])

    def test_local_links_and_images_exist(self):
        for name, text in (("README.md", self.en), ("README.de.md", self.de)):
            targets = [a or b for a, b in LOCAL_TARGET.findall(text)]
            self.assertIn("docs/installation.md", targets)
            for target in targets:
                if "://" in target or target.startswith("#"):
                    continue
                with self.subTest(readme=name, target=target):
                    self.assertTrue((REPO_ROOT / target.split("#", 1)[0]).exists(), target)

    def test_quick_start_matches_compose_template(self):
        compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
        services = compose["services"]
        required = set(re.findall(r"\$\{(\w+):\?", COMPOSE_FILE.read_text(encoding="utf-8")))
        for text, heading in ((self.en, "## Quick start"), (self.de, "## Schnellstart")):
            commands = _quick_start_commands(text, heading)
            with self.subTest(heading=heading):
                self.assertIn("-f docker/docker-compose.yml up -d", commands)
                # Alle Pflichtwerte der Vorlage werden in der Env-Datei des Quick start gesetzt.
                for variable in required:
                    self.assertIn(f"{variable}=", commands, variable)
                # SQLite: keine Datenbank-URL und kein PostgreSQL-Profil.
                self.assertNotIn("DATABASE_URL", commands)
                self.assertNotIn("postgres", commands.lower())
                self.assertIn(f"docker exec {services['backend']['container_name']} ", commands)
                self.assertIn("/api/v1/health", commands)
                # TW-565: Backend-Port 8000 ist nicht mehr veröffentlicht; Zugriff läuft über Frontend/Proxy.
                self.assertNotIn("localhost:8000", commands)
            with self.subTest(heading=heading, check="bind_host_documented"):
                section = text.split(heading, 1)[1].split("\n## ", 1)[0]
                self.assertIn("KIKOKON_BIND_HOST", section)
                self.assertIn("127.0.0.1", section)
        self.assertTrue(
            (REPO_ROOT / "backend/apps/projects/management/commands/seed_demo.py").is_file()
        )
        self.assertNotIn("ports", services["backend"])
        self.assertIn("${KIKOKON_BIND_HOST:-127.0.0.1}:80:8080", services["frontend"]["ports"])
