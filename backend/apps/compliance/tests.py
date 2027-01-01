import json
from django.test import TestCase, Client
from config.test_client import ApiReader
from apps.projects.models import Project, ProjectThread
from apps.tasks.models import Task
from apps.compliance.models import DataProcessingRecord, SecurityAlert


class ComplianceTests(TestCase):
    def setUp(self):
        self.client = ApiReader()
        self.project = Project.objects.create(name="Smart Home Fleet", status="ACTIVE")
        self.thread = ProjectThread.objects.create(project=self.project, title="MQTT Encryption Stream")

    def test_create_and_list_gdpr_record(self):
        record = DataProcessingRecord.objects.create(
            project=self.project,
            activity_name="Sensor-Telemetrie Protokollierung",
            data_categories=["IP-Adresse", "Sensordaten", "Zeitstempel"],
            recipients=["Lokales MQTT", "Home Assistant"],
            processing_systems=["PostgreSQL", "Home Assistant OS"],
        )
        resp = self.client.get("/api/v1/compliance/gdpr-records")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(len(data) >= 1)
        self.assertEqual(data[0]["activity_name"], "Sensor-Telemetrie Protokollierung")

    def test_ingest_security_alert_creates_task(self):
        payload = {
            "project_id": str(self.project.id),
            "cve_id": "CVE-2026-9999",
            "package_name": "aiohttp",
            "vulnerable_version": "3.8.0",
            "patched_version": "3.9.0",
            "severity": "CRITICAL",
            "summary": "Mögliche Header-Injection in aiohttp",
            "auto_create_task": True,
        }
        resp = self.client.post("/api/v1/compliance/security-alerts", json.dumps(payload), content_type="application/json")
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual(data["package_name"], "aiohttp")
        self.assertIsNotNone(data["created_task_id"])

        # Check created Task
        task = Task.objects.get(id=data["created_task_id"])
        self.assertIn("CVE-Behebung", task.title)
        self.assertEqual(task.priority, "CRITICAL")

    def test_generate_acceptance_protocol(self):
        from django.utils import timezone
        # Create a done task in the thread and complete both governance gates (W2)
        Task.objects.create(thread=self.thread, title="TLS Zertifikat hinterlegen", status="DONE", story_points=2)
        self.thread.arch_approved_by = "Dr. Leitner"
        self.thread.arch_approved_at = timezone.now()
        self.thread.peer_reviewed_by = "Ing. Steiner"
        self.thread.peer_reviewed_at = timezone.now()
        self.thread.save()

        resp = self.client.post(f"/api/v1/compliance/threads/{self.thread.id}/acceptance-protocol?tester_name=Morgan", content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        proto = resp.json()
        self.assertEqual(proto["status"], "APPROVED")
        self.assertIn("Formelles Abnahmeprotokoll", proto["markdown_content"])


    def test_cve_ingest_deduplicates_and_respects_dismissed(self):
        payload = {
            "project_id": str(self.project.id),
            "cve_id": "CVE-2026-4242",
            "package_name": "urllib3",
            "vulnerable_version": "2.0.0",
            "patched_version": "2.2.2",
            "severity": "HIGH",
            "summary": "Header smuggling",
            "auto_create_task": True,
        }
        r1 = self.client.post("/api/v1/compliance/security-alerts", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(r1.status_code, 201)
        alert_id = r1.json()["id"]
        task_id = r1.json()["created_task_id"]

        # Second build reports same CVE -> 200, no duplicate alert or task
        r2 = self.client.post("/api/v1/compliance/security-alerts", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["id"], alert_id)
        self.assertEqual(SecurityAlert.objects.filter(cve_id="CVE-2026-4242").count(), 1)

        # Ignore (DISMISSED)
        r_dismiss = self.client.put(
            f"/api/v1/compliance/security-alerts/{alert_id}",
            data=json.dumps({"status": "DISMISSED", "ignore_reason": "Nicht im Runtime-Pfad genutzt"}),
            content_type="application/json",
        )
        self.assertEqual(r_dismiss.status_code, 200)
        self.assertEqual(r_dismiss.json()["status"], "DISMISSED")
        self.assertIn("Nicht im Runtime-Pfad genutzt", r_dismiss.json()["summary"])
        self.assertEqual(Task.objects.get(id=task_id).status, "WONT_DO")

        # Subsequent build still keeps it DISMISSED
        r3 = self.client.post("/api/v1/compliance/security-alerts", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["status"], "DISMISSED")
        self.assertEqual(SecurityAlert.objects.filter(cve_id="CVE-2026-4242").count(), 1)


class CiAuditSecurityAlertTests(TestCase):
    client_class = ApiReader

    """TW-504: Ingest aller Stufen aus dem CI-Audit und automatisches Auflösen."""

    URL = "/api/v1/compliance/security-alerts"

    def setUp(self):
        self.project = Project.objects.create(name="KIKokon", status="ACTIVE")

    def _post(self, url, payload, **extra):
        return self.client.post(url, data=json.dumps(payload), content_type="application/json", **extra)

    def _alert(self, **overrides):
        payload = {
            "project_id": str(self.project.id),
            "cve_id": "CVE-2026-137940",
            "package_name": "pillow",
            "vulnerable_version": "13.0.0",
            "patched_version": "",
            "severity": "MEDIUM",
            "summary": "pillow issue",
            "auto_create_task": False,
            "source": "CI_AUDIT",
        }
        payload.update(overrides)
        return payload

    def test_medium_without_fix_is_listed_without_task(self):
        resp = self._post(self.URL, self._alert())
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual((data["status"], data["source"], data["patched_version"]), ("OPEN", "CI_AUDIT", ""))
        self.assertIsNone(data["created_task_id"])
        self.assertEqual(Task.objects.count(), 0)
        listed = self.client.get(f"{self.URL}?project_id={self.project.id}&status=OPEN", role="ADMIN").json()
        self.assertEqual([a["package_name"] for a in listed], ["pillow"])

    def test_alert_can_request_a_check(self):
        response = self._post(self.URL, self._alert(auto_create_task=True, task_kind="PRUEFUNG"))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Task.objects.get(pk=response.json()["created_task_id"]).task_kind, "PRUEFUNG")

    def test_high_creates_task_once(self):
        payload = self._alert(cve_id="CVE-2026-4242", package_name="urllib3", severity="HIGH", auto_create_task=True)
        self.assertEqual(self._post(self.URL, payload).status_code, 201)
        self.assertEqual(self._post(self.URL, payload).status_code, 200)
        self.assertEqual(SecurityAlert.objects.filter(cve_id="CVE-2026-4242").count(), 1)
        self.assertEqual(Task.objects.count(), 1)

    def test_excepted_finding_is_dismissed_with_reason_and_no_task(self):
        payload = self._alert(severity="CRITICAL", status="DISMISSED", dismiss_reason="Nur Build-Zeit", auto_create_task=True)
        resp = self._post(self.URL, payload)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["status"], "DISMISSED")
        self.assertIn("[Ausnahme]: Nur Build-Zeit", resp.json()["summary"])
        self.assertEqual(Task.objects.count(), 0)

    def test_existing_open_alert_becomes_dismissed_when_exception_added(self):
        first = self._post(self.URL, self._alert(severity="HIGH", auto_create_task=True)).json()
        resp = self._post(self.URL, self._alert(severity="HIGH", status="DISMISSED", dismiss_reason="bewertet"))
        self.assertEqual(resp.json()["id"], first["id"])
        self.assertEqual(resp.json()["status"], "DISMISSED")
        self.assertEqual(Task.objects.get(id=first["created_task_id"]).status, "WONT_DO")

    def test_expired_exception_reopens_and_creates_task(self):
        first = self._post(self.URL, self._alert(severity="HIGH", status="DISMISSED", dismiss_reason="bis Q1")).json()
        self.assertEqual(first["status"], "DISMISSED")
        resp = self._post(self.URL, self._alert(severity="HIGH", auto_create_task=True))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual((data["id"], data["status"]), (first["id"], "OPEN"))
        self.assertNotIn("[Ausnahme]:", data["summary"])
        self.assertIsNotNone(data["created_task_id"])
        self.assertEqual(Task.objects.count(), 1)

    def test_manually_ignored_alert_stays_dismissed(self):
        first = self._post(self.URL, self._alert(severity="HIGH", status="DISMISSED", dismiss_reason="bis Q1")).json()
        self.client.put(
            f"{self.URL}/{first['id']}", data=json.dumps({"status": "DISMISSED", "ignore_reason": "PO"}),
            content_type="application/json",
        )
        resp = self._post(self.URL, self._alert(severity="HIGH", auto_create_task=True))
        self.assertEqual(resp.json()["status"], "DISMISSED")
        self.assertEqual(Task.objects.count(), 0)

    def test_invalid_status_or_source_rejected(self):
        self.assertEqual(self._post(self.URL, self._alert(status="RESOLVED")).status_code, 400)
        self.assertEqual(self._post(self.URL, self._alert(source="ROGUE")).status_code, 400)

    def test_ci_audit_reports_with_webhook_secret_but_without_login(self):
        from config import write_protection
        from django.test import Client, override_settings

        write_protection.complete_initial_setup("admin-test", "nur-fuer-den-test-1")
        write_protection.set_enabled(True)
        ci = Client()

        def post(url, payload, **extra):
            return ci.post(url, data=json.dumps(payload), content_type="application/json", **extra)

        with override_settings(WEBHOOK_SECRET="audit-secret"):
            secret = {"HTTP_X_WEBHOOK_SECRET": "audit-secret"}
            # Der Endpunkt für angemeldete Rollen nimmt das Webhook-Secret nicht an
            self.assertEqual(post(self.URL, self._alert(), **secret).status_code, 401)
            url = f"{self.URL}/ci-audit"
            self.assertEqual(post(url, self._alert()).status_code, 401)
            self.assertEqual(post(url, self._alert(), HTTP_X_WEBHOOK_SECRET="falsch").status_code, 401)
            self.assertEqual(post(url, self._alert(source="MANUAL"), **secret).status_code, 400)
            self.assertEqual(SecurityAlert.objects.count(), 0)
            self.assertEqual(post(url, self._alert(), **secret).status_code, 201)
            self.assertEqual(post(url, self._alert(), **secret).status_code, 200)
        alert = SecurityAlert.objects.get()
        self.assertEqual((alert.package_name, alert.severity, alert.status), ("pillow", "MEDIUM", "OPEN"))

    def test_resolve_missing_only_touches_open_ci_audit_entries(self):
        from django.test import override_settings

        gone = SecurityAlert.objects.create(
            project=self.project, cve_id="CVE-1", package_name="old", severity="LOW", summary="x", source="CI_AUDIT",
        )
        still = SecurityAlert.objects.create(
            project=self.project, cve_id="CVE-2026-137940", package_name="Pillow", severity="MEDIUM",
            summary="x", source="CI_AUDIT",
        )
        manual = SecurityAlert.objects.create(
            project=self.project, cve_id="CVE-3", package_name="manual", severity="HIGH", summary="x",
        )
        dismissed = SecurityAlert.objects.create(
            project=self.project, cve_id="CVE-4", package_name="ign", severity="HIGH", summary="x",
            source="CI_AUDIT", status="DISMISSED",
        )
        body = {
            "project_id": str(self.project.id),
            "source": "CI_AUDIT",
            "active": [{"cve_id": "cve-2026-137940", "package_name": "pillow", "vulnerable_version": "13.0.0"}],
        }
        with override_settings(WEBHOOK_SECRET="audit-secret"):
            self.assertEqual(self._post(f"{self.URL}/resolve-missing", body).status_code, 401)
            self.assertEqual(
                self._post(f"{self.URL}/resolve-missing", dict(body, source="MANUAL"),
                           HTTP_X_WEBHOOK_SECRET="audit-secret").status_code,
                400,
            )
            resp = self._post(f"{self.URL}/resolve-missing", body, HTTP_X_WEBHOOK_SECRET="audit-secret")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["resolved"], 1)
        statuses = {a.id: a.status for a in SecurityAlert.objects.all()}
        self.assertEqual(statuses[gone.id], "RESOLVED")
        self.assertEqual(statuses[still.id], "OPEN")
        self.assertEqual(statuses[manual.id], "OPEN")
        self.assertEqual(statuses[dismissed.id], "DISMISSED")

        # Taucht der Fund erneut auf, wird er wieder geöffnet (ohne neuen Task).
        again = self._post(self.URL, self._alert(cve_id="CVE-1", package_name="old", severity="LOW"))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["status"], "OPEN")
        self.assertEqual(Task.objects.count(), 0)
