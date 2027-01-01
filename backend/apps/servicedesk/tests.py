import json
from django.test import TestCase, Client, override_settings
from config.test_client import ApiReader
from apps.projects.models import Project
from apps.tasks.models import Task, TaskAttachment
from apps.servicedesk.models import ServiceDeskTicket


class ServiceDeskTests(TestCase):
    def setUp(self):
        self.client = ApiReader()
        self.project = Project.objects.create(name="Fleet Management", is_self=True)

    def test_generic_webhook_creates_ticket_and_task(self):
        payload = {
            "external_ticket_id": "INC0000998811",
            "title": "ESP32 Sensor liefert ungültige CRC-Prüfsumme",
            "description": "Nach Update auf Firmware 2.1 liefert der Flur-Sensor CRC Errors im Sekundentakt.",
            "submitter_email": "operator@example.org",
            "ticket_type": "INCIDENT",
            "severity": "2_HIGH",
            "target_route": "/tasks",
            "prefilled_state": {"category": "HARDWARE", "priority": "HIGH"},
            "auto_reproduce_with_ai": False,
        }
        payload["task_kind"] = "PRUEFUNG"
        secret = "-".join(("servicedesk", "test", "secret"))
        with override_settings(WEBHOOK_SECRET=secret):
            resp = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps(payload),
                content_type="application/json",
                headers={"X-Webhook-Secret": secret},
            )
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual(data["external_ticket_id"], "INC0000998811")
        self.assertIsNotNone(data["created_task_id"])

        # Check created Task
        task = Task.objects.get(id=data["created_task_id"])
        self.assertEqual(task.task_kind, "PRUEFUNG")
        self.assertIn("INC0000998811", task.title)
        self.assertEqual(task.priority, "HIGH")
        self.assertEqual(data["created_task_key"], task.task_key)
        self.assertEqual(data["created_task_title"], task.title)
        self.assertEqual(data["created_task_status"], task.status)
        self.assertFalse(data["is_archived"])
        self.assertIsNone(data["archived_at"])

    def test_archive_and_unarchive_ticket_filtering(self):
        ticket = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC000604632-A",
            title="Archivierbares Ticket",
            description="Testbeschreibung",
            status="NEW",
            project=self.project,
        )

        # Standard list includes active ticket
        resp_before = self.client.get("/api/v1/servicedesk/tickets", role="ADMIN")
        self.assertEqual(resp_before.status_code, 200)
        self.assertEqual([t["id"] for t in resp_before.json()], [str(ticket.id)])

        # Archive ticket
        resp_arch = self.client.post(f"/api/v1/servicedesk/tickets/{ticket.id}/archive?archived=true", content_type="application/json")
        self.assertEqual(resp_arch.status_code, 200)
        arch_data = resp_arch.json()
        self.assertTrue(arch_data["is_archived"])
        self.assertIsNotNone(arch_data["archived_at"])

        # Status remains orthogonal
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "NEW")
        self.assertTrue(ticket.is_archived)

        # Hidden by default, visible with include_archived=true
        self.assertEqual(self.client.get("/api/v1/servicedesk/tickets", role="ADMIN").json(), [])
        resp_incl = self.client.get("/api/v1/servicedesk/tickets?include_archived=true", role="ADMIN")
        self.assertEqual(resp_incl.status_code, 200)
        self.assertEqual(len(resp_incl.json()), 1)
        self.assertTrue(resp_incl.json()[0]["is_archived"])

        # Restore ticket
        resp_restore = self.client.post(f"/api/v1/servicedesk/tickets/{ticket.id}/archive?archived=false", content_type="application/json")
        self.assertEqual(resp_restore.status_code, 200)
        self.assertFalse(resp_restore.json()["is_archived"])
        self.assertIsNone(resp_restore.json()["archived_at"])
        self.assertEqual(len(self.client.get("/api/v1/servicedesk/tickets", role="ADMIN").json()), 1)

    def test_create_task_for_ticket_is_idempotent_and_links_attachments(self):
        ticket = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC000604632-B",
            title="Verwaistes Alt-Ticket ohne Task",
            description="Wurde durch alten Bug ohne Task gespeichert.",
            severity="1_CRITICAL",
            status="NEW",
            project=self.project,
        )
        attachment = TaskAttachment.objects.create(
            ticket=ticket,
            filename="screenshot.png",
            stored_name="screenshot.png",
            size_bytes=128,
        )

        # First call creates exactly one task
        r1 = self.client.post(f"/api/v1/servicedesk/tickets/{ticket.id}/create-task?task_kind=PRUEFUNG", content_type="application/json")
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertTrue(d1["created"])
        self.assertIsNotNone(d1["task_id"])
        self.assertIsNotNone(d1["task_key"])
        self.assertEqual(d1["ticket"]["status"], "TASK_CREATED")
        self.assertEqual(d1["ticket"]["created_task_id"], d1["task_id"])

        created_task = Task.objects.get(id=d1["task_id"])
        self.assertEqual(created_task.task_kind, "PRUEFUNG")
        self.assertEqual(created_task.priority, "CRITICAL")
        self.assertEqual(created_task.project_id, self.project.id)
        attachment.refresh_from_db()
        self.assertEqual(attachment.task_id, created_task.id)

        # Second call is idempotent: returns existing task, no duplicate
        task_count_before = Task.objects.count()
        r2 = self.client.post(f"/api/v1/servicedesk/tickets/{ticket.id}/create-task", content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertFalse(d2["created"])
        self.assertEqual(d2["task_id"], d1["task_id"])
        self.assertEqual(Task.objects.count(), task_count_before)

    def test_create_task_preserves_resolved_status(self):
        ticket = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC000604632-RES",
            title="Bereits gelöstes Ticket ohne Task",
            description="Dokumentation nachtragen",
            status="RESOLVED",
            project=self.project,
        )
        resp = self.client.post(f"/api/v1/servicedesk/tickets/{ticket.id}/create-task", content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["created"])
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "RESOLVED")
        self.assertIsNotNone(ticket.created_task_id)

    def test_backfill_missing_tasks_dry_run_and_execute(self):
        other_project = Project.objects.create(name="Anderes Projekt")
        existing_task = Task.objects.create(title="Schon da", project=self.project)

        t_ok = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC-OK",
            title="Hat schon Task",
            description="ok",
            status="TASK_CREATED",
            project=self.project,
            created_task=existing_task,
        )
        t_missing_1 = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC-MISS-1",
            title="Alt-Ticket 1",
            description="fehlt 1",
            severity="2_HIGH",
            status="NEW",
            project=self.project,
        )
        t_missing_other = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC-MISS-OTHER",
            title="Alt-Ticket anderes Projekt",
            description="fehlt 2",
            status="NEW",
            project=other_project,
        )
        t_archived = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC-ARCH",
            title="Archiviertes Ticket ohne Task",
            description="ignorieren",
            status="NEW",
            project=self.project,
            is_archived=True,
        )

        # Dry run default (scoped to self.project)
        r_dry = self.client.post(
            f"/api/v1/servicedesk/tickets/backfill-missing-tasks?project_id={self.project.id}", content_type="application/json"
        )
        self.assertEqual(r_dry.status_code, 200)
        dry_data = r_dry.json()
        self.assertTrue(dry_data["dry_run"])
        self.assertEqual(dry_data["missing_count"], 1)
        self.assertEqual(dry_data["created_count"], 0)
        self.assertEqual(dry_data["ticket_ids"], [str(t_missing_1.id)])
        # Verify no mutations occurred
        t_missing_1.refresh_from_db()
        self.assertIsNone(t_missing_1.created_task_id)

        # Dry run global (both active orphaned tickets, excluding archived & already-linked)
        r_dry_all = self.client.post("/api/v1/servicedesk/tickets/backfill-missing-tasks?dry_run=true", content_type="application/json")
        self.assertEqual(r_dry_all.status_code, 200)
        self.assertEqual(r_dry_all.json()["missing_count"], 2)
        self.assertEqual(
            set(r_dry_all.json()["ticket_ids"]),
            {str(t_missing_1.id), str(t_missing_other.id)},
        )

        # Execute backfill
        r_exec = self.client.post("/api/v1/servicedesk/tickets/backfill-missing-tasks?dry_run=false", content_type="application/json")
        self.assertEqual(r_exec.status_code, 200)
        exec_data = r_exec.json()
        self.assertFalse(exec_data["dry_run"])
        self.assertEqual(exec_data["created_count"], 2)

        t_ok.refresh_from_db()
        t_missing_1.refresh_from_db()
        t_missing_other.refresh_from_db()
        t_archived.refresh_from_db()
        self.assertEqual(t_ok.created_task_id, existing_task.id)
        self.assertIsNotNone(t_missing_1.created_task_id)
        self.assertEqual(t_missing_1.status, "TASK_CREATED")
        self.assertIsNotNone(t_missing_other.created_task_id)
        self.assertIsNone(t_archived.created_task_id)

        # Second execution is idempotent
        r_exec2 = self.client.post("/api/v1/servicedesk/tickets/backfill-missing-tasks?dry_run=false", content_type="application/json")
        self.assertEqual(r_exec2.status_code, 200)
        self.assertEqual(r_exec2.json()["missing_count"], 0)
        self.assertEqual(r_exec2.json()["created_count"], 0)

    def test_assistant_help(self):
        payload = {"user_query": "Wie funktioniert der Not-Aus?", "context_route": "/"}
        resp = self.client.post("/api/v1/servicedesk/assistant/help", json.dumps(payload), content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("Not-Aus", data["answer"])
        self.assertEqual(data["deep_link_route"], "/tasks")


class ServiceDeskApiTests(TestCase):
    client_class = ApiReader

    def test_generic_webhook_list_and_assistant_help(self):
        import json
        from apps.projects.models import Project

        proj = Project.objects.create(name="Support App")
        with override_settings(WEBHOOK_SECRET="servicedesk-api-secret"):
            res = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                data=json.dumps({
                    "external_ticket_id": "INC-9001",
                    "title": "Login schlägt sporadisch fehl",
                    "description": "HTTP 502 nach Timeout",
                    "severity": "2_HIGH",
                    "submitter_email": "user@example.org",
                    "project_id": str(proj.id),
                }),
                content_type="application/json",
                headers={"X-Webhook-Secret": "servicedesk-api-secret"},
            )
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["external_ticket_id"], "INC-9001")

        lst = self.client.get("/api/v1/servicedesk/tickets", role="ADMIN")
        self.assertEqual(lst.status_code, 200)
        self.assertEqual(len(lst.json()), 1)

        hlp = self.client.post(
            "/api/v1/servicedesk/assistant/help",
            data=json.dumps({"user_query": "Wo sehe ich meine Tasks?", "current_route": "/tasks"}),
            content_type="application/json",
        )
        self.assertEqual(hlp.status_code, 200)
        self.assertIn("answer", hlp.json())
