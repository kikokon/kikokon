"""TW-821: Eine neue Architektur-Freigabe lässt die Code-Freigabe verfallen."""
from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch

from django.test import override_settings

from apps.collaboration.models import Comment
from apps.projects.models import ProjectThread
from apps.projects.router import _execute_thread_docs_generation
from apps.projects.tests_solo_mode import SoloModeTestCase

ANNA = "anna (API-Token „CI“)"
BERTA = "berta (API-Token „CI“)"
APPROVED_AT = datetime(2026, 3, 4, 9, 5, tzinfo=dt_timezone.utc)


@override_settings(TIME_ZONE="UTC")
class ArchitectureReapprovalTests(SoloModeTestCase):
    def approve_arch(self, **who):
        return self.send(f"/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture", **who)

    def approve_arch_in_inbox(self, **who):
        # Der Posteingang bietet nur fehlende Architektur-Freigaben an.
        ProjectThread.objects.filter(pk=self.thread.pk, phase="SPECIFICATION").update(arch_approved_by="", arch_approved_at=None)
        return self.send("/collaboration/inbox/transition", {
            "item_id": f"arch-{self.thread.id}", "action": "APPROVE", "target_status": "DONE",
        }, **who)

    def set_phase(self, phase):
        return self.send(
            f"/projects/{self.project.id}/threads/{self.thread.id}", {"title": "Freigaben", "phase": phase}, method="put",
        )

    def code_approved_and_reset(self, by=ANNA, phase="SPECIFICATION"):
        Comment.objects.all().delete()
        ProjectThread.objects.filter(pk=self.thread.pk).update(
            phase="DOCS_READY", arch_approved_by="chris", peer_reviewed_by=by, peer_reviewed_at=APPROVED_AT,
        )
        self.assertEqual(self.set_phase(phase).status_code, 200)

    def assert_code_approval_expired(self):
        self.thread.refresh_from_db()
        self.assertEqual(
            (self.thread.phase, self.thread.arch_approved_by, self.thread.peer_reviewed_by, self.thread.peer_reviewed_at),
            ("PEER_REVIEW", ANNA, "", None),
        )
        entry = Comment.objects.get()
        self.assertEqual((entry.thread_id, entry.is_ai_agent), (self.thread.id, True))
        self.assertIn(f"Code-Freigabe von {ANNA} vom 04.03.2026 09:05 ist verfallen", entry.content)

    def test_new_architecture_approval_voids_the_code_approval(self):
        for approve in (self.approve_arch, self.approve_arch_in_inbox):
            with self.subTest(approve=approve.__name__):
                self.code_approved_and_reset()
                response = approve()
                self.assertEqual(response.status_code, 200, response.content)
                self.assert_code_approval_expired()
                for phase in ("DOCS_READY", "COMPLETED"):
                    self.assertEqual(self.set_phase(phase).status_code, 400)
                # Dieselbe Person bleibt gesperrt, eine andere darf.
                self.assertEqual(self.approve().status_code, 400)
                self.assertEqual(self.approve_in_inbox().status_code, 403)
                self.assertEqual(self.approve(user="berta", role="DEVELOPER").status_code, 200)

    def test_solo_mode_allows_the_same_person_again_and_records_it(self):
        self.switch()
        self.code_approved_and_reset()
        self.assertEqual(self.approve_arch().status_code, 200)
        self.assertEqual(self.approve_in_inbox().status_code, 200)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.peer_reviewed_by, ANNA)
        texts = [c.content for c in Comment.objects.order_by("created_at")]
        self.assertEqual(len(texts), 2)
        self.assertIn("verfallen", texts[0])
        self.assertIn("Einzelbetrieb", texts[1])

    def test_without_reset_nothing_is_recorded(self):
        ProjectThread.objects.filter(pk=self.thread.pk).update(phase="SPECIFICATION", arch_approved_by="", arch_approved_at=None)
        self.assertEqual(self.approve_arch().status_code, 200)
        self.assertEqual(self.approve(user="berta", role="DEVELOPER").status_code, 200)
        self.thread.refresh_from_db()
        self.assertEqual((self.thread.phase, self.thread.peer_reviewed_by), ("DOCS_READY", BERTA))
        self.assertFalse(Comment.objects.exists())

    def test_finished_threads_stay_unchanged(self):
        fields = ("phase", "arch_approved_by", "peer_reviewed_by", "peer_reviewed_at")
        for phase in ("DOCS_READY", "COMPLETED"):
            ProjectThread.objects.filter(pk=self.thread.pk).update(
                phase=phase, peer_reviewed_by="berta", peer_reviewed_at=APPROVED_AT,
            )
            before = ProjectThread.objects.values_list(*fields).get(pk=self.thread.pk)
            for approve in (self.approve_arch, self.approve_arch_in_inbox):
                with self.subTest(phase=phase, approve=approve.__name__):
                    self.assertEqual(approve().status_code, 400 if approve == self.approve_arch else 403)
                    self.assertEqual(ProjectThread.objects.values_list(*fields).get(pk=self.thread.pk), before)
                    self.assertFalse(Comment.objects.exists())

    def test_approval_and_history_entry_are_saved_together(self):
        for approve in (self.approve_arch, self.approve_arch_in_inbox):
            with self.subTest(approve=approve.__name__):
                self.code_approved_and_reset()
                with patch.object(Comment.objects, "create", side_effect=RuntimeError("kein Eintrag")):
                    try:
                        self.assertEqual(approve().status_code, 500)
                    except RuntimeError:
                        pass
                self.thread.refresh_from_db()
                self.assertEqual((self.thread.phase, self.thread.peer_reviewed_by), ("SPECIFICATION", ANNA))

    def test_running_documentation_does_not_complete_the_thread(self):
        ProjectThread.objects.filter(pk=self.thread.pk).update(
            phase="DOCS_READY", peer_reviewed_by="berta", peer_reviewed_at=APPROVED_AT,
        )

        def answer(*args, **kwargs):
            # Während das Modell schreibt: zurücksetzen und Architektur neu freigeben.
            ProjectThread.objects.filter(pk=self.thread.pk).update(phase="SPECIFICATION")
            self.assertEqual(self.approve_arch().status_code, 200)
            return "=== DOKUMENTATION ===\nText"

        with patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=True), \
                patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion", side_effect=answer), \
                patch("builtins.open"), patch("os.makedirs"):
            _execute_thread_docs_generation(self.project.id, self.thread.id, "anna")
        self.thread.refresh_from_db()
        self.assertEqual((self.thread.phase, self.thread.peer_reviewed_by), ("PEER_REVIEW", ""))
        self.assertNotEqual(self.thread.status, "COMPLETED")
