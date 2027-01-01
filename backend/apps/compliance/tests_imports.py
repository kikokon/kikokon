"""Tests für TW-429: Design Guides, Umsetzungsvorlagen und Prüfkatalog als Import + Ausschlussliste."""
from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from config.test_client import ApiReader
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.compliance.models import CheckCatalog
from apps.projects.models_applications import DesignGuide, ImplementationTemplate
from config.private_markers import find_private

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_DESIGN_BUNDLE = REPO_ROOT / "docs" / "vorlagen" / "design-guides.example.yaml"
EXAMPLE_CHECK_CATALOG = REPO_ROOT / "docs" / "governance" / "pruefkatalog.example.md"
PRIVATE_RICHTLINIE = REPO_ROOT / "docs" / "governance" / "richtlinie-3.15-v4.0.md"

# Landes-, Personen- und Heimnetz-Begriffe prüft zusätzlich config.private_markers (TW-439).
FORBIDDEN_PUBLIC_MARKERS: tuple[str, ...] = (
    "landesdesign",
    "192.168.",
)



class DesignGuideImportTests(TestCase):
    def test_example_design_bundle_exists_and_is_strictly_neutral(self):
        self.assertTrue(
            EXAMPLE_DESIGN_BUNDLE.is_file(),
            f"Neutrales Beispiel fehlt: {EXAMPLE_DESIGN_BUNDLE}",
        )
        content = EXAMPLE_DESIGN_BUNDLE.read_text(encoding="utf-8").lower()
        for marker in FORBIDDEN_PUBLIC_MARKERS:
            self.assertNotIn(
                marker,
                content,
                f"Verbotener privater Begriff {marker!r} im öffentlichen Beispiel gefunden.",
            )
        self.assertEqual(find_private(content), [])

    def test_import_example_file_via_api_creates_guide_and_template_idempotently(self):
        raw = EXAMPLE_DESIGN_BUNDLE.read_bytes()
        resp = self.client.post(
            "/api/v1/projects/design-guides/import-file",
            {
                "file": SimpleUploadedFile(
                    EXAMPLE_DESIGN_BUNDLE.name,
                    raw,
                    content_type="application/x-yaml",
                ),
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertGreaterEqual(body["guides_created"], 1)
        self.assertGreaterEqual(body["templates_created"], 1)
        self.assertEqual(DesignGuide.objects.count(), body["guides_created"])
        self.assertEqual(ImplementationTemplate.objects.count(), body["templates_created"])

        guide = DesignGuide.objects.first()
        tpl = ImplementationTemplate.objects.select_related("design_guide").first()
        self.assertIsNotNone(guide)
        self.assertIsNotNone(tpl)
        self.assertEqual(tpl.design_guide_id, guide.id)
        self.assertTrue(guide.tokens_json)

        # Erneuter Import ist idempotent (keine Duplikate)
        resp_again = self.client.post(
            "/api/v1/projects/design-guides/import-file",
            {
                "file": SimpleUploadedFile(
                    EXAMPLE_DESIGN_BUNDLE.name,
                    raw,
                    content_type="application/x-yaml",
                ),
            },
        )
        self.assertEqual(resp_again.status_code, 200)
        body_again = resp_again.json()
        self.assertEqual(body_again["guides_created"], 0)
        self.assertEqual(body_again["templates_created"], 0)
        self.assertEqual(DesignGuide.objects.count(), body["guides_created"])
        self.assertEqual(ImplementationTemplate.objects.count(), body["templates_created"])

    def test_import_design_guides_command_from_file_and_dry_run(self):
        out_dry = io.StringIO()
        call_command("import_design_guides", str(EXAMPLE_DESIGN_BUNDLE), "--dry-run", stdout=out_dry)
        self.assertEqual(DesignGuide.objects.count(), 0)
        self.assertEqual(ImplementationTemplate.objects.count(), 0)

        out = io.StringIO()
        call_command("import_design_guides", str(EXAMPLE_DESIGN_BUNDLE), stdout=out)
        self.assertGreaterEqual(DesignGuide.objects.count(), 1)
        self.assertGreaterEqual(ImplementationTemplate.objects.count(), 1)

    @override_settings(FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN="tok")
    @patch("requests.get")
    def test_import_design_guide_from_repo_url_enforces_ssrf(self, mock_get):
        class FakeResp:
            def __init__(self, status_code=200, text=""):
                self.status_code = status_code
                self.text = text
                self.encoding = "utf-8"

            def iter_content(self, chunk_size):
                yield self.text.encode(self.encoding)

            def close(self):
                pass

        bundle_yaml = EXAMPLE_DESIGN_BUNDLE.read_text(encoding="utf-8")
        mock_get.return_value = FakeResp(200, bundle_yaml)

        # Fremder Host wird durch SSRF-Schutz (FORGEJO_BASE_URL) blockiert
        blocked = self.client.post(
            "/api/v1/projects/design-guides/import",
            {
                "git_url": "http://169.254.169.254/org/design.git",
                "file_path": "docs/design-guides.yaml",
            },
            content_type="application/json",
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(DesignGuide.objects.count(), 0)

        # Konfigurierter Forgejo-Host lädt und importiert die Datei
        ok = self.client.post(
            "/api/v1/projects/design-guides/import",
            {
                "git_url": "https://git.example.org/example-org/design-system.git",
                "file_path": "docs/vorlagen/design-guides.example.yaml",
                "ref": "main",
            },
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["source_type"], "REPO")
        self.assertGreaterEqual(DesignGuide.objects.count(), 1)

    def test_rejects_approved_template_without_pinned_commit_and_secret_paths(self):
        bad_yaml = (
            "implementation_templates:\n"
            "  - name: Ohne-Commit\n"
            "    status: APPROVED\n"
        )
        res = self.client.post(
            "/api/v1/projects/design-guides/import",
            {"content": bad_yaml},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(ImplementationTemplate.objects.count(), 0)

        with override_settings(FORGEJO_BASE_URL="https://git.example.org"):
            traversal = self.client.post(
                "/api/v1/projects/design-guides/import",
                {
                    "git_url": "https://git.example.org/example-org/design.git",
                    "file_path": "../.env",
                },
                content_type="application/json",
            )
            self.assertEqual(traversal.status_code, 400)


class CheckCatalogImportTests(TestCase):
    client_class = ApiReader

    def test_example_check_catalog_exists_and_is_strictly_neutral(self):
        self.assertTrue(
            EXAMPLE_CHECK_CATALOG.is_file(),
            f"Neutraler Beispiel-Prüfkatalog fehlt: {EXAMPLE_CHECK_CATALOG}",
        )
        content = EXAMPLE_CHECK_CATALOG.read_text(encoding="utf-8").lower()
        for marker in FORBIDDEN_PUBLIC_MARKERS:
            self.assertNotIn(
                marker,
                content,
                f"Verbotener privater Begriff {marker!r} im öffentlichen Beispiel-Prüfkatalog gefunden.",
            )
        self.assertEqual(find_private(content), [])

    def test_import_example_catalog_via_api_creates_catalog_and_parses_items(self):
        raw = EXAMPLE_CHECK_CATALOG.read_bytes()
        resp = self.client.post(
            "/api/v1/compliance/check-catalogs/import-file",
            {
                "file": SimpleUploadedFile(
                    EXAMPLE_CHECK_CATALOG.name,
                    raw,
                    content_type="text/markdown",
                ),
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["created"])
        self.assertGreaterEqual(body["section_count"], 2)
        self.assertGreaterEqual(body["item_count"], 4)
        self.assertGreaterEqual(body["mandatory_rule_count"], 2)

        catalog = CheckCatalog.objects.get(id=body["catalog_id"])
        self.assertEqual(catalog.source_type, "FILE")
        self.assertTrue(catalog.sections)
        self.assertTrue(catalog.mandatory_rules)

        # Abruf über List- und Detail-Endpunkt
        list_resp = self.client.get("/api/v1/compliance/check-catalogs")
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(len(list_resp.json()), 1)

        detail_resp = self.client.get(f"/api/v1/compliance/check-catalogs/{catalog.id}")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.json()["slug"], catalog.slug)

        # Erneuter Import aktualisiert idempotent
        resp_again = self.client.post(
            "/api/v1/compliance/check-catalogs/import-file",
            {
                "file": SimpleUploadedFile(
                    EXAMPLE_CHECK_CATALOG.name,
                    raw,
                    content_type="text/markdown",
                ),
            },
        )
        self.assertEqual(resp_again.status_code, 200)
        self.assertFalse(resp_again.json()["created"])
        self.assertTrue(resp_again.json()["updated"])
        self.assertEqual(CheckCatalog.objects.count(), 1)

    def test_import_check_catalog_command_from_file_and_dry_run(self):
        call_command("import_check_catalog", str(EXAMPLE_CHECK_CATALOG), "--dry-run", stdout=io.StringIO())
        self.assertEqual(CheckCatalog.objects.count(), 0)

        call_command("import_check_catalog", str(EXAMPLE_CHECK_CATALOG), stdout=io.StringIO())
        self.assertEqual(CheckCatalog.objects.count(), 1)

    @override_settings(FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN="tok")
    @patch("requests.get")
    def test_import_check_catalog_from_repo_url_enforces_ssrf(self, mock_get):
        class FakeResp:
            def __init__(self, status_code=200, text=""):
                self.status_code = status_code
                self.text = text
                self.encoding = "utf-8"

            def iter_content(self, chunk_size):
                yield self.text.encode(self.encoding)

            def close(self):
                pass

        mock_get.return_value = FakeResp(200, EXAMPLE_CHECK_CATALOG.read_text(encoding="utf-8"))

        blocked = self.client.post(
            "/api/v1/compliance/check-catalogs/import",
            {
                "git_url": "http://169.254.169.254/org/gov.git",
                "file_path": "docs/governance/pruefkatalog.md",
            },
            content_type="application/json",
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(CheckCatalog.objects.count(), 0)

        ok = self.client.post(
            "/api/v1/compliance/check-catalogs/import",
            {
                "git_url": "https://git.example.org/example-org/governance.git",
                "file_path": "docs/governance/pruefkatalog.example.md",
                "ref": "main",
            },
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["created"])
        catalog = CheckCatalog.objects.get(id=ok.json()["catalog_id"])
        self.assertEqual(catalog.source_type, "REPO")
        self.assertEqual(catalog.source_url, "https://git.example.org/example-org/governance.git")

    def test_private_richtlinie_315_imports_when_present(self):
        if not PRIVATE_RICHTLINIE.is_file():
            self.skipTest("Private Richtlinie 3.15 ist im öffentlichen Export nicht enthalten.")

        call_command("import_check_catalog", str(PRIVATE_RICHTLINIE), stdout=io.StringIO())
        catalog = CheckCatalog.objects.first()
        self.assertIsNotNone(catalog)
        self.assertEqual(catalog.version, "4.0")
        self.assertGreaterEqual(len(catalog.sections), 10)
        self.assertGreaterEqual(len(catalog.mandatory_rules), 10)

    def test_import_yaml_check_catalog_and_delete(self):
        yaml_catalog = (
            "name: Kompakt-Prüfkatalog\n"
            "slug: kompakt-katalog\n"
            "version: '2.1'\n"
            "sections:\n"
            "  - code: SEC\n"
            "    title: Sicherheit\n"
            "    items:\n"
            "      - id: SEC-01\n"
            "        question: Ist TLS aktiviert?\n"
            "        answer_type: JA/NEIN\n"
            "mandatory_rules:\n"
            "  - id: M-01\n"
            "    rule: Keine Zugangsdaten im Code.\n"
        )
        res = self.client.post(
            "/api/v1/compliance/check-catalogs/import",
            {"content": yaml_catalog, "filename": "kompakt.yaml"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["created"])
        self.assertEqual(body["slug"], "kompakt-katalog")
        self.assertEqual(body["version"], "2.1")
        self.assertEqual(body["item_count"], 1)
        self.assertEqual(body["mandatory_rule_count"], 1)

        del_res = self.client.delete(f"/api/v1/compliance/check-catalogs/{body['catalog_id']}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(CheckCatalog.objects.count(), 0)
