"""TW-470: SBOM-Komponentenliste je Projekt und Anwendung (Ingest, Kennzahlen, Liste, Download)."""
import json

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.projects.models import Application, Project, SbomSnapshot
from apps.system_settings.models import SystemSettings

SECRET = "sbom-list-secret"
HEADERS = {"X-Webhook-Secret": SECRET}

CYCLONEDX_DOC = {
    "bomFormat": "CycloneDX",
    "specVersion": "1.5",
    "components": [
        {
            "bom-ref": "pkg:npm/react@19.0.0",
            "type": "library",
            "name": "react",
            "version": "19.0.0",
            "purl": "pkg:npm/react@19.0.0",
            "licenses": [{"license": {"id": "MIT"}}],
        },
        {
            "bom-ref": "pkg:npm/%40types/node@22.0.0",
            "type": "library",
            "group": "@types",
            "name": "node",
            "version": "22.0.0",
            "purl": "pkg:npm/%40types/node@22.0.0",
            "licenses": [{"expression": "MIT OR Apache-2.0"}],
        },
        {
            "bom-ref": "pkg:pypi/django@5.2.0",
            "type": "library",
            "name": "django",
            "version": "5.2.0",
            "purl": "pkg:pypi/django@5.2.0",
            "licenses": [{"license": {"name": "BSD-3-Clause"}}],
        },
    ],
    "vulnerabilities": [
        {
            "id": "CVE-2026-0001",
            "ratings": [{"severity": "high"}],
            "affects": [{"ref": "pkg:pypi/django@5.2.0"}],
        },
        {
            "id": "CVE-2026-0002",
            "ratings": [{"severity": "critical"}, {"severity": "medium"}],
            "affects": [{"ref": "pkg:pypi/django@5.2.0"}],
        },
    ],
}


def _component(name, version="1.0.0", license_="MIT", vulns=None, license_issue=None):
    comp = {"name": name, "version": version, "type": "library", "license": license_, "purl": f"pkg:npm/{name}@{version}"}
    if vulns is not None:
        comp["vulnerabilities"] = vulns
    if license_issue is not None:
        comp["license_issue"] = license_issue
    return comp


@override_settings(WEBHOOK_SECRET=SECRET)
class SbomComponentIngestTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="SBOM-Projekt", git_url="https://git.example.org/team/sbom.git")
        self.app = Application.objects.create(name="SBOM-Anwendung")

    def _post_metrics(self, payload, headers=HEADERS):
        return self.client.post(
            "/api/v1/projects/sbom-metrics",
            data=json.dumps(payload),
            content_type="application/json",
            headers=headers,
        )

    def test_metrics_call_with_components_stores_list_and_computes_metrics(self):
        res = self._post_metrics({
            "project_id": str(self.project.id),
            "scanner": "cyclonedx+audit",
            "sbom_format": "CycloneDX 1.5",
            # Getrennt gemeldete Zahlen werden durch die aus der Liste berechneten ersetzt
            "components_total": 999,
            "vuln_high": 42,
            "commit_sha": "abc1234",
            "components": [
                _component("react", license_issue=False),
                _component("left-pad", license_="WTFPL", license_issue=True,
                           vulns=[{"id": "CVE-2026-1", "severity": "HIGH"}, {"id": "CVE-2026-2", "severity": "low"}]),
                _component("lodash", vulns=[{"id": "GHSA-aaaa-bbbb-cccc", "severity": "CRITICAL"}], license_issue=False),
            ],
        })
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["sbom_components_total"], 3)
        self.assertEqual(body["sbom_vuln_critical"], 1)
        self.assertEqual(body["sbom_vuln_high"], 1)
        self.assertEqual(body["sbom_vuln_medium"], 0)
        self.assertEqual(body["sbom_vuln_low"], 1)
        self.assertEqual(body["sbom_license_issues"], 1)
        snap = SbomSnapshot.objects.get(project=self.project)
        self.assertEqual(snap.commit_sha, "abc1234")
        self.assertEqual(len(snap.components), 3)
        self.project.refresh_from_db()
        self.assertEqual(self.project.sbom_components_total, 3)
        self.assertEqual(self.project.sbom_commit_sha, "abc1234")

    def test_metrics_without_components_keeps_reported_numbers_and_no_list(self):
        res = self._post_metrics({"project_id": str(self.project.id), "scanner": "trivy", "components_total": 12, "vuln_high": 2})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["sbom_components_total"], 12)
        self.assertFalse(SbomSnapshot.objects.filter(project=self.project).exists())
        detail = self.client.get(f"/api/v1/projects/{self.project.id}").json()
        self.assertFalse(detail["sbom_has_components"])
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project.id}/sbom/components").status_code, 404)

    def test_metrics_call_targets_application(self):
        res = self._post_metrics({
            "application_id": str(self.app.id),
            "scanner": "cyclonedx",
            "commit_sha": "def5678",
            "components": [_component("express", vulns=[{"id": "CVE-2026-9", "severity": "MEDIUM"}])],
        })
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["application_id"], str(self.app.id))
        self.app.refresh_from_db()
        self.assertEqual(self.app.sbom_components_total, 1)
        self.assertEqual(self.app.sbom_vuln_medium, 1)
        self.assertEqual(self.app.sbom_commit_sha, "def5678")
        self.assertTrue(SbomSnapshot.objects.filter(application=self.app).exists())
        listing = self.client.get(f"/api/v1/projects/applications/{self.app.id}/sbom/components")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()["components"][0]["name"], "express")
        usage = self.client.get(f"/api/v1/projects/applications/{self.app.id}/usage").json()
        self.assertTrue(usage["sbom_has_components"])
        self.assertEqual(usage["sbom_source_kind"], "application")
        self.assertEqual(usage["sbom_source_id"], str(self.app.id))

    def test_new_list_replaces_previous_state(self):
        self._post_metrics({"project_id": str(self.project.id), "scanner": "x", "components": [_component("a"), _component("b")]})
        self._post_metrics({"project_id": str(self.project.id), "scanner": "x", "commit_sha": "new", "components": [_component("c")]})
        self.assertEqual(SbomSnapshot.objects.filter(project=self.project).count(), 1)
        snap = SbomSnapshot.objects.get(project=self.project)
        self.assertEqual([c["name"] for c in snap.components], ["c"])
        self.assertEqual(snap.commit_sha, "new")

    def test_new_numbers_without_list_drop_stale_list(self):
        self._post_metrics({"project_id": str(self.project.id), "scanner": "x", "components": [_component("a")]})
        # Nur Scanner/Report-URL ändern: Liste bleibt
        self._post_metrics({"project_id": str(self.project.id), "scanner": "x", "report_url": "https://ci.example.org/r"})
        self.assertTrue(SbomSnapshot.objects.filter(project=self.project).exists())
        # Neue Zahlen ohne Liste: alte Liste passt nicht mehr und wird entfernt
        res = self._post_metrics({"project_id": str(self.project.id), "scanner": "x", "components_total": None})
        self.assertFalse(res.json()["sbom_has_components"])
        self.assertFalse(SbomSnapshot.objects.filter(project=self.project).exists())

    def test_metrics_ingest_requires_secret_before_storing(self):
        payload = {"project_id": str(self.project.id), "scanner": "x", "components": [_component("a")]}
        self.assertEqual(self._post_metrics(payload, headers={}).status_code, 401)
        self.assertEqual(self._post_metrics(payload, headers={"X-Webhook-Secret": "falsch"}).status_code, 401)
        self.assertFalse(SbomSnapshot.objects.exists())

    def test_metrics_ingest_rejects_oversized_body(self):
        cfg = SystemSettings.get_solo()
        cfg.sbom_max_upload_kb = 1
        cfg.save()
        payload = {"project_id": str(self.project.id), "scanner": "x",
                   "components": [_component(f"paket-{i}") for i in range(50)]}
        res = self._post_metrics(payload)
        self.assertEqual(res.status_code, 413, res.content)
        self.assertFalse(SbomSnapshot.objects.exists())


@override_settings(WEBHOOK_SECRET=SECRET)
class SbomUploadTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Upload-Projekt")
        self.app = Application.objects.create(name="Upload-Anwendung")

    def _upload(self, body, query="", headers=HEADERS, content_type="application/json"):
        return self.client.post(
            f"/api/v1/projects/sbom-upload?{query}",
            data=body,
            content_type=content_type,
            headers=headers,
        )

    def test_upload_parses_cyclonedx_and_keeps_file_for_download(self):
        raw = json.dumps(CYCLONEDX_DOC)
        res = self._upload(raw, f"project_id={self.project.id}&commit_sha=feedbee&scanner=trivy")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["sbom_components_total"], 3)
        self.assertEqual(body["sbom_vuln_critical"], 1)
        self.assertEqual(body["sbom_vuln_high"], 1)
        self.assertEqual(body["sbom_format"], "CycloneDX 1.5")
        self.assertEqual(body["sbom_commit_sha"], "feedbee")

        listing = self.client.get(f"/api/v1/projects/{self.project.id}/sbom/components")
        self.assertEqual(listing.status_code, 200)
        data = listing.json()
        self.assertEqual(data["commit_sha"], "feedbee")
        self.assertTrue(data["has_document"])
        by_name = {c["name"]: c for c in data["components"]}
        self.assertEqual(by_name["@types/node"]["license"], "MIT OR Apache-2.0")
        self.assertEqual(by_name["django"]["license"], "BSD-3-Clause")
        self.assertEqual(
            sorted((v["id"], v["severity"]) for v in by_name["django"]["vulnerabilities"]),
            [("CVE-2026-0001", "HIGH"), ("CVE-2026-0002", "CRITICAL")],
        )
        self.assertEqual(by_name["react"]["vulnerabilities"], [])

        download = self.client.get(f"/api/v1/projects/{self.project.id}/sbom/download")
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download["Content-Disposition"])
        self.assertIn(".cdx.json", download["Content-Disposition"])
        self.assertEqual(json.loads(download.content), CYCLONEDX_DOC)

    def test_upload_multipart_file_for_application(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile("bom.json", json.dumps(CYCLONEDX_DOC).encode(), content_type="application/json")
        res = self.client.post(
            f"/api/v1/projects/sbom-upload?application_id={self.app.id}",
            data={"file": upload},
            headers=HEADERS,
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.app.refresh_from_db()
        self.assertEqual(self.app.sbom_components_total, 3)
        download = self.client.get(f"/api/v1/projects/applications/{self.app.id}/sbom/download")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(json.loads(download.content)["bomFormat"], "CycloneDX")

    def test_upload_requires_secret(self):
        raw = json.dumps(CYCLONEDX_DOC)
        self.assertEqual(self._upload(raw, f"project_id={self.project.id}", headers={}).status_code, 401)
        self.assertEqual(
            self._upload(raw, f"project_id={self.project.id}", headers={"X-Webhook-Secret": "nope"}).status_code, 401
        )
        with override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=False):
            self.assertEqual(self._upload(raw, f"project_id={self.project.id}").status_code, 401)
        self.assertFalse(SbomSnapshot.objects.exists())

    def test_upload_rejects_oversized_file(self):
        cfg = SystemSettings.get_solo()
        cfg.sbom_max_upload_kb = 1
        cfg.save()
        doc = dict(CYCLONEDX_DOC, metadata={"padding": "x" * 4096})
        res = self._upload(json.dumps(doc), f"project_id={self.project.id}")
        self.assertEqual(res.status_code, 413, res.content)
        self.assertFalse(SbomSnapshot.objects.exists())

    def test_upload_rejects_non_cyclonedx(self):
        self.assertEqual(self._upload("kein json", f"project_id={self.project.id}").status_code, 400)
        self.assertEqual(
            self._upload(json.dumps({"spdxVersion": "SPDX-2.3"}), f"project_id={self.project.id}").status_code, 400
        )
        self.assertFalse(SbomSnapshot.objects.exists())


class SbomReadTests(TestCase):
    client_class = ApiReader

    def test_download_without_file_builds_cyclonedx_from_list(self):
        project = Project.objects.create(name="Liste ohne Datei")
        SbomSnapshot.objects.create(
            project=project,
            commit_sha="1234567890",
            scanner="cyclonedx+audit",
            components=[{"name": "react", "version": "19.0.0", "type": "library", "license": "MIT",
                         "purl": "pkg:npm/react@19.0.0", "license_issue": False,
                         "vulnerabilities": [{"id": "CVE-2026-5", "severity": "HIGH"}]}],
        )
        detail = self.client.get(f"/api/v1/projects/{project.id}").json()
        self.assertTrue(detail["sbom_has_components"])
        listed = next(p for p in self.client.get("/api/v1/projects/").json() if p["id"] == str(project.id))
        self.assertTrue(listed["sbom_has_components"])

        res = self.client.get(f"/api/v1/projects/{project.id}/sbom/download")
        self.assertEqual(res.status_code, 200)
        doc = json.loads(res.content)
        self.assertEqual(doc["bomFormat"], "CycloneDX")
        self.assertEqual(doc["components"][0]["name"], "react")
        self.assertEqual(doc["components"][0]["licenses"], [{"expression": "MIT"}])
        self.assertEqual(doc["vulnerabilities"][0]["id"], "CVE-2026-5")
        self.assertEqual(doc["vulnerabilities"][0]["ratings"], [{"severity": "high"}])

    def test_download_without_snapshot_is_404(self):
        project = Project.objects.create(name="Ohne SBOM")
        self.assertEqual(self.client.get(f"/api/v1/projects/{project.id}/sbom/download").status_code, 404)
