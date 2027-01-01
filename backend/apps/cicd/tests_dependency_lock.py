"""TW-466: Die Backend-Installationspfade verwenden gehashte Lockfiles."""
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase
import yaml
from config.private_markers import private_only

ROOT = Path(__file__).resolve().parents[3]


@skipUnless((ROOT / "docker/backend.Dockerfile").exists(), "Repository-Dateien fehlen")
class BackendDependencyLockTests(SimpleTestCase):
    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_locked_installation_and_sbom(self):
        dockerfile = (ROOT / "docker/backend.Dockerfile").read_text()
        self.assertIn("COPY requirements.lock requirements-organisation.lock", dockerfile)
        self.assertIn("ARG BACKEND_REQUIREMENTS=requirements.lock", dockerfile)
        self.assertIn('--require-hashes -r "$BACKEND_REQUIREMENTS"', dockerfile)
        jobs = yaml.safe_load((ROOT / ".forgejo/workflows/ci-cd.yml").read_text())["jobs"]
        tests = "\n".join(step.get("run", "") for step in jobs["backend-tests"]["steps"])
        audit = "\n".join(step.get("run", "") for step in jobs["security-audit"]["steps"])
        self.assertIn("--require-hashes -r requirements.lock", tests)
        self.assertIn("--require-hashes -r requirements-organisation.lock", tests)
        self.assertIn("cyclonedx-py requirements requirements.lock", audit)
        self.assertIn("pip-audit --require-hashes -r requirements-organisation.lock", audit)

    def test_lockfiles_pin_and_hash_dependencies(self):
        locked = {}
        for filename in ("requirements.lock", "requirements-organisation.lock"):
            with self.subTest(filename=filename):
                path = ROOT / "backend" / filename
                self.assertTrue(path.is_file(), filename)
                lines = path.read_text().replace("\\\n", "").splitlines()
                entries = {}
                for line in lines:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    self.assertRegex(line, r"^[\w.\[\]-]+==[^\s]+")
                    self.assertRegex(line, r"--hash=sha256:[0-9a-f]{64}(?:\s|$)")
                    entries[line.split("==")[0]] = line.split("--hash")[0].strip()
                locked[filename] = entries
        base = (ROOT / "backend/requirements.lock").read_text()
        organisation = (ROOT / "backend/requirements-organisation.lock").read_text()
        # TW-497: Der PostgreSQL-Treiber gehört zum Standard-Image; das Organisations-Lockfile ist
        # inhaltsgleich und bleibt nur für bestehende Build-Aufrufe erhalten.
        for source in (base, organisation):
            self.assertRegex(source, r"(?m)^psycopg\[binary\]==")
            self.assertRegex(source, r"(?m)^psycopg-binary==")
        self.assertEqual(locked["requirements.lock"], locked["requirements-organisation.lock"])
        self.assertRegex(
            (ROOT / "backend/requirements.txt").read_text(), r"(?m)^psycopg\[binary\]>=3\.3,<4$"
        )

    def test_organisation_input_has_no_relative_constraint(self):
        # TW-525: GitHubs Abhängigkeitsgraph kopiert die .in-Datei ohne requirements.lock in ein
        # temporäres Verzeichnis; ein "-c requirements.lock" in der Datei bricht die Auswertung ab.
        source = (ROOT / "backend/requirements-organisation.in").read_text()
        self.assertNotRegex(source, r"(?m)^\s*(?:-c|--constraint)\b")
        self.assertRegex(source, r"(?m)^-r requirements\.txt$")
        # Der Pin auf requirements.lock wandert in den dokumentierten Compile-Aufruf.
        guide = (ROOT / "docs/mitentwickeln/entwicklung.md").read_text(encoding="utf-8")
        self.assertRegex(
            guide,
            r"uv pip compile [^\n]*--constraint requirements\.lock [^\n]*"
            r"requirements-organisation\.in -o requirements-organisation\.lock",
        )
