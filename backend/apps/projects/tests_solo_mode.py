"""TW-796: Schalter „Einzelbetrieb“ für die eigene Freigabe in der Peer-Review."""
import json
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import SystemSettings, WorkerCommandAuditLog
from apps.tasks.models import Task
from config import write_protection

HINT = "Einzelbetrieb"
WHERE = "Einstellungen → Allgemein"


@override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
class SoloModeTestCase(TestCase):
    def setUp(self):
        write_protection.complete_initial_setup("anna", "-".join(("sicheres", "passwort", "1")))
        write_protection.set_enabled(True)
        User.objects.create(username="berta")
        self.project = Project.objects.create(name="Testprojekt")
        self.thread = ProjectThread.objects.create(
            project=self.project, title="Freigaben", phase="PEER_REVIEW",
            arch_approved_by="anna", arch_approved_at=timezone.now(),
        )
        self.clients = {}

    def switch(self, value=True):
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(solo_mode_enabled=value)

    def client_for(self, user="anna", role="ADMIN"):
        if (user, role) not in self.clients:
            token = write_protection.create_token("CI", created_by=user, role=role)["token"]
            self.clients[user, role] = Client(headers={"Authorization": f"Bearer {token}", "Origin": "http://testserver"})
        return self.clients[user, role]

    def send(self, path, body=None, *, user="anna", role="ADMIN", method="post"):
        return getattr(self.client_for(user, role), method)(
            f"/api/v1{path}", data=json.dumps(body or {}), content_type="application/json"
        )

    def approve(self, **who):
        return self.send(f"/projects/{self.project.id}/threads/{self.thread.id}/approve-code", **who)

    def approve_in_inbox(self, version="", **who):
        return self.send("/collaboration/inbox/transition", {
            "item_id": f"code-{self.thread.id}", "action": "APPROVE", "target_status": "DONE", "expected_version": version,
        }, **who)

    def item(self, **who):
        items = self.client_for(**who).get("/api/v1/collaboration/inbox").json()["items"]
        return next(i for i in items if i["id"] == f"code-{self.thread.id}")

    def assert_open(self):
        self.thread.refresh_from_db()
        self.assertEqual((self.thread.phase, self.thread.peer_reviewed_by), ("PEER_REVIEW", ""))
        self.assertFalse(Comment.objects.exists())


class ReviewTests(SoloModeTestCase):
    def test_switched_off_the_same_person_is_refused_and_told_where_to_look(self):
        self.assertFalse(SystemSettings.get_solo().solo_mode_enabled)
        direct, inbox = self.approve(), self.approve_in_inbox()
        self.assertEqual((direct.status_code, inbox.status_code), (400, 403))
        self.assertIn("Vier-Augen-Prinzip verletzt: Code-Review (anna (API-Token „CI“)) darf nicht durch dieselbe Person", direct.json()["detail"])
        item = self.item()
        self.assertFalse(item["can_approve"])
        self.assertEqual(item["assignee_display"], "Developer (Vier-Augen)")
        for text in (direct.json()["detail"], inbox.json()["detail"], item["permission_hint"]):
            self.assertIn("darf nicht durch dieselbe Person erfolgen wie die Architektur-Freigabe (anna).", text)
            self.assertIn(HINT, text)
            self.assertIn(WHERE, text)
        self.assert_open()

    def test_switched_on_the_same_person_may_approve_and_it_is_recorded(self):
        self.switch()
        for approve in (self.approve, self.approve_in_inbox):
            with self.subTest(approve=approve.__name__):
                Comment.objects.all().delete()
                ProjectThread.objects.filter(pk=self.thread.pk).update(phase="PEER_REVIEW", peer_reviewed_by="", peer_reviewed_at=None)
                response = approve()
                self.assertEqual(response.status_code, 200, response.content)
                self.thread.refresh_from_db()
                self.assertEqual((self.thread.phase, self.thread.peer_reviewed_by), ("DOCS_READY", "anna (API-Token „CI“)"))
                entry = Comment.objects.get()
                self.assertEqual(entry.thread_id, self.thread.id)
                self.assertIn(HINT, entry.content)
                self.assertIn("anna (API-Token „CI“)", entry.content)
                self.assertIsNotNone(entry.created_at)
                # Niemand darf den Eintrag nachträglich ändern.
                change = self.send(f"/collaboration/comments/{entry.id}", {"content": "x"}, method="patch")
                self.assertEqual(change.status_code, 403)

    def test_inbox_shows_the_exception_before_approving(self):
        before = self.item()["version"]
        self.switch()
        item = self.item()
        self.assertTrue(item["can_approve"])
        self.assertIn("DONE", item["allowed_target_statuses"])
        self.assertIn(HINT, item["permission_hint"])
        self.assertEqual(item["assignee_display"], "Developer")
        # Eine Ansicht von vor dem Umschalten gilt als veraltet.
        self.assertNotEqual(item["version"], before)
        self.assertEqual(self.approve_in_inbox(version=before).status_code, 409)
        self.assert_open()

    def test_second_person_is_no_exception_even_when_switched_on(self):
        self.switch()
        self.assertEqual(self.item(user="berta", role="DEVELOPER")["permission_hint"], "")
        self.assertEqual(self.approve(user="berta", role="DEVELOPER").status_code, 200)
        self.assertFalse(Comment.objects.exists())

    def test_all_other_checks_stay(self):
        self.switch()
        for role in ("PRODUCT_OWNER", "OPERATOR", "SECURITY"):
            with self.subTest(role=role):
                self.assertEqual(self.approve(role=role).status_code, 403)
                self.assertEqual(self.approve_in_inbox(role=role).status_code, 403)
        for model, pk in ((ProjectThread, self.thread.pk), (Project, self.project.pk)):
            with self.subTest(paused=model.__name__):
                model.objects.filter(pk=pk).update(is_paused=True)
                self.assertEqual(self.approve().status_code, 409)
                self.assertEqual(self.approve_in_inbox().status_code, 403)
                model.objects.filter(pk=pk).update(is_paused=False)
        ProjectThread.objects.filter(pk=self.thread.pk).update(arch_approved_by="", arch_approved_at=None)
        self.assertEqual(self.approve().status_code, 400)
        self.assertEqual(self.approve_in_inbox().status_code, 400)
        self.assert_open()

    def test_thread_and_protocol_do_not_claim_a_second_person(self):
        def protocol():
            with TemporaryDirectory() as folder, override_settings(DATA_DIR=Path(folder)):
                return self.send(f"/compliance/threads/{self.thread.id}/acceptance-protocol").json()["markdown_content"]

        Task.objects.create(project=self.project, thread=self.thread, title="Fertig", status="DONE")
        self.switch()
        self.assertTrue(self.approve().json()["peer_review_same_person"])
        text = protocol()
        self.assertIn("ohne Vier-Augen-Prinzip", text)
        self.assertNotIn("Vier-Augen-Review", text)
        ProjectThread.objects.filter(pk=self.thread.pk).update(peer_reviewed_by="berta")
        thread = self.client_for().get(f"/api/v1/projects/{self.project.id}/threads/").json()[0]
        self.assertFalse(thread["peer_review_same_person"])
        text = protocol()
        self.assertIn("Architektur + Vier-Augen-Review", text)
        self.assertIn("**Code-Review / Vier-Augen-Prinzip (Stufe 4):** ✅ Ja (von berta", text)


class SwitchTests(SoloModeTestCase):
    def put(self, value, **who):
        return self.send("/settings/", {"solo_mode_enabled": value}, method="put", **who)

    def enabled(self):
        return SystemSettings.objects.get(pk=1).solo_mode_enabled

    def test_only_a_signed_in_admin_can_switch(self):
        SystemSettings.get_solo()
        for role in ("PRODUCT_OWNER", "ARCHITECT", "DEVELOPER", "OPERATOR", "SECURITY"):
            with self.subTest(role=role):
                self.assertEqual(self.put(True, role=role).status_code, 403)
        write_protection.set_enabled(False)
        spoofed = Client(headers={"X-KIKokon-User": "anna", "X-KIKokon-Role": "ADMIN", "Origin": "http://testserver"})
        response = spoofed.put("/api/v1/settings/", data='{"solo_mode_enabled": true}', content_type="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertIn(HINT, response.json()["detail"])
        self.assertFalse(self.enabled())
        self.assertFalse(WorkerCommandAuditLog.objects.exists())

    def test_every_change_is_recorded_with_the_person(self):
        self.assertTrue(self.put(True).json()["solo_mode_enabled"])
        self.assertEqual(self.put(True).status_code, 200)  # unverändert: kein Eintrag
        self.assertFalse(self.put(False).json()["solo_mode_enabled"])
        self.put(True)
        self.assertEqual(self.send("/settings/reset").status_code, 200)
        self.assertFalse(self.enabled())
        entries = WorkerCommandAuditLog.objects.filter(field_name="solo_mode_enabled").order_by("created_at")
        self.assertEqual(
            [(e.actor, e.action, e.old_value, e.new_value) for e in entries],
            [("anna (API-Token „CI“)", action, old, new) for action, old, new in (
                ("UPDATE", "false", "true"), ("UPDATE", "true", "false"), ("UPDATE", "false", "true"), ("RESET", "true", "false"),
            )],
        )


class MigrationTests(SimpleTestCase):
    def test_column_has_a_database_default(self):
        """Eine ältere Version kennt die Spalte nicht und muss trotzdem schreiben können."""
        (operation,) = import_module("apps.system_settings.migrations.0067_solo_mode").Migration.operations
        self.assertEqual((operation.name, operation.field.default, operation.field.db_default), ("solo_mode_enabled", False, False))
