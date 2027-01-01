import json
from django.test import TestCase
from config.test_client import ApiReader
from django.contrib.auth.models import User
from django.utils import timezone

from apps.collaboration.models import Comment, Notification, UserProfile
from apps.projects.models import Project, ProjectThread
from apps.servicedesk.models import ServiceDeskTicket
from apps.tasks.models import Task


class InboxApiTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.po_user = User.objects.create(username="morgan")
        UserProfile.objects.create(
            user=self.po_user,
            display_name="Morgan (PO)",
            role="PRODUCT_OWNER",
        )
        self.dev_user = User.objects.create(username="lead_dev")
        UserProfile.objects.create(
            user=self.dev_user,
            display_name="Ing. Steiner",
            role="DEVELOPER",
        )
        self.arch_user = User.objects.create(username="architekt")
        UserProfile.objects.create(
            user=self.arch_user,
            display_name="Dr. Leitner",
            role="ARCHITECT",
        )

        self.project = Project.objects.create(name="ThreadWeaver Core")
        self.thread_arch = ProjectThread.objects.create(
            project=self.project,
            title="Inbox Kanban Architektur",
            objective="Architektur-Gate prüfen",
            phase="ARCH_APPROVAL",
            priority="HIGH",
        )
        self.thread_code = ProjectThread.objects.create(
            project=self.project,
            title="Code Review Thread",
            objective="Vier-Augen-Prüfung",
            phase="PEER_REVIEW",
            priority="MEDIUM",
            arch_approved_by="architekt",
            arch_approved_at=timezone.now(),
        )
        self.review_task = Task.objects.create(
            title="Posteingang Kanban implementieren",
            description="Review-Task für PO Freigabe",
            status="REVIEW",
            priority="CRITICAL",
            category="FRONTEND_UI",
            project=self.project,
            thread=self.thread_arch,
            is_for_developer=False,
        )
        self.approved_task = Task.objects.create(
            title="Bereits freigegebener Task",
            status="APPROVED",
            priority="LOW",
            category="BACKEND_SERVICE",
            project=self.project,
            thread=self.thread_arch,
        )
        self.paused_task = Task.objects.create(
            title="Pausierter KI-Task mit Rückfrage",
            status="IN_PROGRESS",
            priority="HIGH",
            category="BACKEND_SERVICE",
            project=self.project,
            thread=self.thread_arch,
            is_paused=True,
        )
        self.mention_noti = Notification.objects.create(
            recipient=self.dev_user,
            actor_name="Morgan",
            title="Erwähnung von @Morgan",
            message="Morgan hat dich in 'Posteingang Kanban' erwähnt: Bitte API prüfen",
            link_url=f"/tasks?task={self.review_task.id}",
            is_read=False,
        )
        self.system_noti = Notification.objects.create(
            recipient=self.po_user,
            actor_name="System",
            title="CI-Build Hinweis",
            message="Neuer Build für Staging verfügbar.",
            link_url="/",
            is_read=False,
        )
        self.sd_ticket = ServiceDeskTicket.objects.create(
            helix_ticket_id="INC000999",
            title="Login hängt mobil",
            description="Auf schmalen Viewports hängt der Login.",
            severity="2_HIGH",
            status="NEW",
            project=self.project,
        )
        self.ai_question_comment = Comment.objects.create(
            task=self.review_task,
            author_name="Antigravity CLI",
            is_ai_agent=True,
            agent_name="Antigravity CLI",
            content="Soll der Filter beim Neuladen zurückgesetzt werden?",
        )

    def _headers(self, username: str, role: str) -> dict:
        return {
            "HTTP_X_KIKOKON_USER": username,
            "HTTP_X_KIKOKON_ROLE": role,
        }

    def test_list_inbox_returns_team_items_and_excludes_done_by_default(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.dev_user.username, role="DEVELOPER",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("revision", data)
        self.assertIn("items", data)
        self.assertIn("counts", data)

        ids = {item["id"] for item in data["items"]}
        self.assertIn(f"review-{self.review_task.id}", ids)
        self.assertIn(f"paused-{self.paused_task.id}", ids)
        self.assertIn(f"arch-{self.thread_arch.id}", ids)
        self.assertIn(f"code-{self.thread_code.id}", ids)
        self.assertIn(f"noti-{self.mention_noti.id}", ids)
        self.assertIn(f"noti-{self.system_noti.id}", ids)
        self.assertNotIn(f"sd-{self.sd_ticket.id}", ids)
        admin_items = self.client.get("/api/v1/collaboration/inbox", role="ADMIN").json()["items"]
        self.assertIn(f"sd-{self.sd_ticket.id}", {item["id"] for item in admin_items})
        self.assertIn(f"aiq-{self.ai_question_comment.id}", ids)

        # Completed item must be excluded when include_completed=false
        self.assertNotIn(f"review-{self.approved_task.id}", ids)
        self.assertTrue(all(item["triage_status"] != "DONE" for item in data["items"]))

        # When include_completed=true, approved task appears in DONE column
        resp_all = self.client.get(
            "/api/v1/collaboration/inbox?include_completed=true",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        self.assertEqual(resp_all.status_code, 200)
        all_items = {item["id"]: item for item in resp_all.json()["items"]}
        self.assertIn(f"review-{self.approved_task.id}", all_items)
        self.assertEqual(all_items[f"review-{self.approved_task.id}"]["triage_status"], "DONE")

    def test_triage_move_persists_across_requests(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.dev_user.username, role="DEVELOPER",
        )
        self.assertEqual(resp.status_code, 200)
        review_item = next(
            i for i in resp.json()["items"] if i["id"] == f"review-{self.review_task.id}"
        )
        self.assertEqual(review_item["triage_status"], "READY_FOR_REVIEW")

        move_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": review_item["id"],
                "target_status": "WAITING",
                "expected_version": review_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(move_resp.status_code, 200)
        moved = move_resp.json()["item"]
        self.assertEqual(moved["triage_status"], "WAITING")
        self.assertNotEqual(moved["version"], review_item["version"])

        # Subsequent GET reflects persisted column
        resp_after = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        after_item = next(
            i for i in resp_after.json()["items"] if i["id"] == review_item["id"]
        )
        self.assertEqual(after_item["triage_status"], "WAITING")

    def test_task_review_approval_enforces_role_and_sets_task_approved(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.dev_user.username, role="DEVELOPER",
        )
        review_item = next(
            i for i in resp.json()["items"] if i["id"] == f"review-{self.review_task.id}"
        )
        self.assertFalse(review_item["can_approve"])
        self.assertNotIn("DONE", review_item["allowed_target_statuses"])

        # Developer tries to approve -> HTTP 403 Forbidden
        forbidden_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": review_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": review_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(forbidden_resp.status_code, 403)
        self.review_task.refresh_from_db()
        self.assertEqual(self.review_task.status, "REVIEW")

        # Product Owner approves -> HTTP 200 and Task becomes APPROVED (FREIGEGEBEN)
        ok_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": review_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": review_item["version"],
            }),
            content_type="application/json",
            **self._headers("morgan", "PRODUCT_OWNER"),
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.review_task.refresh_from_db()
        self.assertEqual(self.review_task.status, "APPROVED")
        self.assertEqual(ok_resp.json()["item"]["triage_status"], "DONE")

    def test_arch_gate_and_code_gate_role_enforcement(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.dev_user.username, role="DEVELOPER",
        )
        items = {i["id"]: i for i in resp.json()["items"]}
        arch_item = items[f"arch-{self.thread_arch.id}"]
        code_item = items[f"code-{self.thread_code.id}"]

        # Developer cannot approve architecture gate
        resp_forb = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": arch_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": arch_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_forb.status_code, 403)

        # Architect can approve architecture gate
        resp_arch = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": arch_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": arch_item["version"],
            }),
            content_type="application/json",
            **self._headers("architekt", "ARCHITECT"),
        )
        self.assertEqual(resp_arch.status_code, 200)
        self.thread_arch.refresh_from_db()
        self.assertIsNotNone(self.thread_arch.arch_approved_at)
        self.assertEqual(self.thread_arch.phase, "PEER_REVIEW")

        # Architect who approved architecture cannot also approve code (Vier-Augen-Prinzip)
        resp_same = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": code_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": code_item["version"],
            }),
            content_type="application/json",
            **self._headers("architekt", "ARCHITECT"),
        )
        self.assertIn(resp_same.status_code, (400, 403))

        # Lead Dev can approve code gate
        resp_dev = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": code_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": code_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_dev.status_code, 200)
        self.thread_code.refresh_from_db()
        self.assertIsNotNone(self.thread_code.peer_reviewed_at)
        self.assertEqual(self.thread_code.phase, "DOCS_READY")

    def test_stale_version_conflict_blocks_overwrite_and_revision_changes(self):
        rev_before = self.client.get(
            "/api/v1/collaboration/inbox/revision",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        self.assertEqual(rev_before.status_code, 200)
        initial_rev = rev_before.json()["revision"]

        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        review_item = next(
            i for i in resp.json()["items"] if i["id"] == f"review-{self.review_task.id}"
        )

        # Simulate concurrent update by another user / worker
        first_move = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": review_item["id"],
                "target_status": "WAITING",
                "expected_version": review_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(first_move.status_code, 200)

        # Stale client tries to move with old expected_version -> 409 Conflict
        stale_move = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": review_item["id"],
                "target_status": "NEW",
                "expected_version": review_item["version"],
            }),
            content_type="application/json",
            **self._headers("morgan", "PRODUCT_OWNER"),
        )
        self.assertEqual(stale_move.status_code, 409)

        # Revision endpoint reflects change
        rev_after = self.client.get(
            "/api/v1/collaboration/inbox/revision",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        self.assertEqual(rev_after.status_code, 200)
        self.assertNotEqual(rev_after.json()["revision"], initial_rev)

    def test_mention_completion_respects_assignee_permission(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.arch_user.username, role="ARCHITECT",
        )
        noti_item = next(
            i for i in resp.json()["items"] if i["id"] == f"noti-{self.mention_noti.id}"
        )
        # Architect is neither recipient (lead_dev) nor PO/Admin -> 403
        resp_forb = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": noti_item["id"],
                "target_status": "DONE",
                "expected_version": noti_item["version"],
            }),
            content_type="application/json",
            **self._headers("architekt", "ARCHITECT"),
        )
        self.assertEqual(resp_forb.status_code, 403)

        # Recipient lead_dev can mark mention done -> marks Notification.is_read = True
        resp_ok = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": noti_item["id"],
                "target_status": "DONE",
                "expected_version": noti_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_ok.status_code, 200)
        self.mention_noti.refresh_from_db()
        self.assertTrue(self.mention_noti.is_read)

    def test_paused_task_and_service_desk_permissions_and_revision_parity(self):
        resp_list = self.client.get(
            "/api/v1/collaboration/inbox?include_completed=false",
            username=self.dev_user.username, role="DEVELOPER",
        )
        resp_rev = self.client.get(
            "/api/v1/collaboration/inbox/revision",
            username=self.dev_user.username, role="DEVELOPER",
        )
        self.assertEqual(resp_list.status_code, 200)
        self.assertEqual(resp_rev.status_code, 200)
        self.assertEqual(resp_list.json()["revision"], resp_rev.json()["revision"])

        items = {i["id"]: i for i in resp_list.json()["items"]}
        paused_item = items[f"paused-{self.paused_task.id}"]
        self.assertNotIn(f"sd-{self.sd_ticket.id}", items)
        admin_items = self.client.get("/api/v1/collaboration/inbox", role="ADMIN").json()["items"]
        sd_item = next(item for item in admin_items if item["id"] == f"sd-{self.sd_ticket.id}")

        # Developer cannot unpause task (Not-Aus)
        resp_unpause_forb = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": paused_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": paused_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_unpause_forb.status_code, 403)
        self.paused_task.refresh_from_db()
        self.assertTrue(self.paused_task.is_paused)

        # PO can unpause task
        resp_unpause_ok = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": paused_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": paused_item["version"],
            }),
            content_type="application/json",
            **self._headers("morgan", "PRODUCT_OWNER"),
        )
        self.assertEqual(resp_unpause_ok.status_code, 200)
        self.paused_task.refresh_from_db()
        self.assertFalse(self.paused_task.is_paused)

        # Developer can triage SD ticket to WAITING, cannot resolve (DONE)
        resp_sd_move = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": sd_item["id"],
                "target_status": "WAITING",
                "expected_version": sd_item["version"],
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_sd_move.status_code, 200)
        self.sd_ticket.refresh_from_db()
        self.assertEqual(self.sd_ticket.status, "IN_ANALYSIS")

        updated_sd_version = resp_sd_move.json()["item"]["version"]
        resp_sd_done_forb = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": sd_item["id"],
                "target_status": "DONE",
                "expected_version": updated_sd_version,
            }),
            content_type="application/json",
            **self._headers("lead_dev", "DEVELOPER"),
        )
        self.assertEqual(resp_sd_done_forb.status_code, 403)

        resp_sd_done_ok = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": sd_item["id"],
                "target_status": "DONE",
                "expected_version": updated_sd_version,
            }),
            content_type="application/json",
            **self._headers("morgan", "PRODUCT_OWNER"),
        )
        self.assertEqual(resp_sd_done_ok.status_code, 200)
        self.sd_ticket.refresh_from_db()
        self.assertEqual(self.sd_ticket.status, "RESOLVED")

    def test_mention_notification_enriches_task_project_and_thread_metadata(self):
        other_project = Project.objects.create(name="Anderes Projekt")
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        self.assertEqual(resp.status_code, 200)
        noti_item = next(
            i for i in resp.json()["items"] if i["id"] == f"noti-{self.mention_noti.id}"
        )
        self.assertEqual(noti_item["task_id"], str(self.review_task.id))
        self.assertEqual(noti_item["task_key"], self.review_task.task_key)
        self.assertEqual(noti_item["project_id"], str(self.project.id))
        self.assertEqual(noti_item["thread_id"], str(self.thread_arch.id))
        self.assertEqual(noti_item["thread_key"], self.thread_arch.thread_key)

        # Filtering by a different project excludes task-linked notifications from self.project
        resp_other = self.client.get(
            f"/api/v1/collaboration/inbox?project_id={other_project.id}",
            username=self.po_user.username, role="PRODUCT_OWNER",
        )
        self.assertEqual(resp_other.status_code, 200)
        other_ids = {i["id"] for i in resp_other.json()["items"]}
        self.assertNotIn(f"noti-{self.mention_noti.id}", other_ids)

    def test_completed_arch_and_code_gates_cannot_be_reopened_from_inbox(self):
        resp = self.client.get(
            "/api/v1/collaboration/inbox",
            username=self.arch_user.username, role="ARCHITECT",
        )
        arch_item = next(
            i for i in resp.json()["items"] if i["id"] == f"arch-{self.thread_arch.id}"
        )
        approve_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": arch_item["id"],
                "target_status": "DONE",
                "action": "APPROVE",
                "expected_version": arch_item["version"],
            }),
            content_type="application/json",
            **self._headers("architekt", "ARCHITECT"),
        )
        self.assertEqual(approve_resp.status_code, 200)
        done_item = approve_resp.json()["item"]
        self.assertEqual(done_item["triage_status"], "DONE")
        self.assertFalse(done_item["can_transition"])
        self.assertEqual(done_item["allowed_target_statuses"], [])

        reopen_resp = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": done_item["id"],
                "target_status": "NEW",
                "expected_version": done_item["version"],
            }),
            content_type="application/json",
            **self._headers("architekt", "ARCHITECT"),
        )
        self.assertEqual(reopen_resp.status_code, 403)
