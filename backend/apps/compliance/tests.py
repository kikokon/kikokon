import json
from django.test import TestCase, Client
from apps.projects.models import Project, ProjectThread
from apps.tasks.models import Task
from apps.compliance.models import DataProcessingRecord, SecurityAlert


class ComplianceTests(TestCase):
    def setUp(self):
        self.client = Client()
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

        resp = self.client.post(f"/api/v1/compliance/threads/{self.thread.id}/acceptance-protocol?tester_name=Morgan")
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
