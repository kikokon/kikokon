"""Folgetasks aus TH-30: PUT für Anwendungs-Releases (TW-145), Hintergrundlauf erst nach dem Commit (TW-149),
KI-Start nur in „In Bearbeitung“ (TW-128)."""
import json
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase

from apps.ai_assistant import automation
from apps.ai_assistant import router as ai_router
from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Application, Project, ProjectRelease
from apps.tasks.models import Task


class ApplicationReleaseUpdateTests(TestCase):
    """TW-145"""

    def setUp(self):
        self.app = Application.objects.create(name="Gerätesteuerung")
        self.release = ProjectRelease.objects.create(application=self.app, version="0.1", title="Erstes")
        self.url = f"/api/v1/projects/applications/{self.app.id}/releases/{self.release.id}"

    def _put(self, body, url=None):
        return self.client.put(url or self.url, data=json.dumps(body), content_type="application/json")

    def test_core_fields_can_be_updated(self):
        base = ProjectRelease.objects.create(application=self.app, version="0.0", title="Basis")
        res = self._put({
            "goal": "Hotfix für die Pumpensteuerung", "constraints": "Kein Schemawechsel",
            "target_branch": "hotfix/0.1", "base_release_id": str(base.id), "target_structure": "  nur backend/  ",
        })
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(
            (data["goal"], data["constraints"], data["target_branch"], data["base_release_id"], data["target_structure"]),
            ("Hotfix für die Pumpensteuerung", "Kein Schemawechsel", "hotfix/0.1", str(base.id), "nur backend/"),
        )
        self.assertEqual(data["application_id"], str(self.app.id))
        self.assertEqual(data["title"], "Erstes")  # nicht gesendete Felder bleiben

    def test_base_release_is_validated(self):
        self.assertEqual(self._put({"base_release_id": str(self.release.id)}).status_code, 400)
        self.assertEqual(self._put({"base_release_id": "00000000-0000-0000-0000-00000000dead"}).status_code, 400)

    def test_release_of_another_application_is_not_reachable(self):
        other = Application.objects.create(name="Andere")
        res = self._put({"goal": "fremd"}, url=f"/api/v1/projects/applications/{other.id}/releases/{self.release.id}")
        self.assertEqual(res.status_code, 404)
        self.release.refresh_from_db()
        self.assertEqual(self.release.goal, "")


class BackgroundStartAfterCommitTests(TestCase):
    """TW-149"""

    def test_thread_starts_only_after_the_surrounding_transaction_commits(self):
        for module in (ai_router, automation):
            with self.subTest(module=module.__name__), patch.object(module.threading, "Thread") as thread:
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    with transaction.atomic():
                        module.run_in_background(print, "x")
                        thread.assert_not_called()  # die Transaktion ist noch offen
                self.assertEqual(len(callbacks), 1)
                thread.assert_called_once()
                self.assertEqual(thread.call_args.kwargs["target"], print)
                thread.return_value.start.assert_called_once()

    def test_nothing_starts_when_the_transaction_rolls_back(self):
        with patch.object(ai_router.threading, "Thread") as thread:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                try:
                    with transaction.atomic():
                        ai_router.run_in_background(print, "x")
                        raise RuntimeError("Abbruch")
                except RuntimeError:
                    pass
            self.assertEqual(callbacks, [])
            thread.assert_not_called()


class LateStatusStartTests(TestCase):
    """TW-128: Eine KI-Umsetzung startet nur in „In Bearbeitung“ – auch nicht aus Review, Freigegeben, Erledigt, Blockiert."""

    def test_late_statuses_are_rejected_by_the_backend(self):
        project = Project.objects.create(name="P")
        release = ProjectRelease.objects.create(project=project, title="Release", version="1")
        for status in ("REVIEW", "APPROVED", "DONE", "CLOSED", "BLOCKED"):
            with self.subTest(status=status), patch("apps.ai_assistant.router.run_in_background") as bg:
                task = Task.objects.create(title=f"Task {status}", project=project, status=status, release=release)
                res = self.client.post(
                    "/api/v1/ai/worker/execute",
                    data=json.dumps({"cli": "claude", "prompt": "Setze um", "task_id": str(task.id), "async_mode": True}),
                    content_type="application/json",
                )
                self.assertEqual(res.status_code, 409, res.content)
                self.assertIn("In Bearbeitung", res.json()["detail"])
                bg.assert_not_called()
                self.assertFalse(AgentExecutionRun.objects.filter(task=task).exists())
