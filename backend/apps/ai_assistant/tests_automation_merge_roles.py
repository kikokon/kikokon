"""TW-600: Rollenprüfung für „merge“ im Task-Automatiklauf (`POST /api/v1/automation/runs/{id}/action`)."""
import json
from secrets import token_urlsafe
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task

FORGEJO = "http://forgejo.example.org"
HEAD_SHA = "a" * 40


@patch("apps.ai_assistant.automation.run_in_background")
class AutomationMergeRoleTests(TestCase):
    """Nur PRODUCT_OWNER und ADMIN dürfen den PR aus dem Automatiklauf mergen."""

    def setUp(self):
        self.project = Project.objects.create(
            name="Testprojekt",
            git_url=f"{FORGEJO}/team/app.git",
        )
        self.release = ProjectRelease.objects.create(
            project=self.project,
            title="Release 1",
            version="1.0",
        )
        self.task = Task.objects.create(
            title="PR-Merge absichern",
            description="Nur berechtigte Rollen dürfen mergen.",
            project=self.project,
            status="APPROVED",
            release=self.release,
            forgejo_pr_number=12,
            forgejo_pr_url=f"{FORGEJO}/team/app/pulls/12",
            forgejo_pr_approval={
                "repo": f"{FORGEJO}/api/v1/repos/team/app",
                "number": 12,
                "head_sha": HEAD_SHA,
                "base": "main",
            },
        )
        self.run = AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="MERGE",
            halt_code="MERGE_READY",
            halt_reason="PR #12 ist freigegeben. Die CI-Prüfung ist grün.",
            halt_actions=["merge", "resume", "cancel"],
            history=[{"at": "2026-12-27T09:00:00+00:00", "kind": "HALT", "note": "Halt vor Merge"}],
            triggered_by="dev-test",
        )

    def _post_action(self, run_id, action, *, role: str, username: str = "role-test"):
        token = token_urlsafe()
        with override_settings(
            KIKOKON_API_TOKEN=token,
            KIKOKON_API_TOKEN_ROLE=role,
            KIKOKON_API_TOKEN_USER=username,
        ):
            return self.client.post(
                f"/api/v1/automation/runs/{run_id}/action",
                data=json.dumps({"action": action}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )

    @patch("apps.ai_assistant.router.merge_approved_pull_request")
    def test_non_po_roles_receive_403_without_merge_and_halt_stays_unchanged(self, merge_mock, _bg):
        initial_history = list(self.run.history)
        for role in ("DEVELOPER", "OPERATOR", "SECURITY", "ARCHITECT"):
            with self.subTest(role=role):
                res = self._post_action(self.run.id, "merge", role=role, username=f"{role.lower()}-test")
                self.assertEqual(res.status_code, 403, f"Rolle {role}: {res.content}")
                merge_mock.assert_not_called()
                self.run.refresh_from_db()
                self.assertEqual(self.run.state, "HALTED")
                self.assertEqual(self.run.step, "MERGE")
                self.assertEqual(self.run.halt_code, "MERGE_READY")
                self.assertEqual(self.run.halt_actions, ["merge", "resume", "cancel"])
                self.assertEqual(self.run.history, initial_history)

    @patch("apps.ai_assistant.router.merge_approved_pull_request")
    def test_whitespace_padded_merge_action_also_requires_po_or_admin(self, merge_mock, _bg):
        res = self._post_action(self.run.id, " merge ", role="DEVELOPER", username="dev-test")
        self.assertEqual(res.status_code, 403, res.content)
        merge_mock.assert_not_called()
        self.run.refresh_from_db()
        self.assertEqual((self.run.state, self.run.halt_code), ("HALTED", "MERGE_READY"))

    @patch("apps.ai_assistant.router.merge_approved_pull_request")
    def test_product_owner_and_admin_can_merge_at_halt(self, merge_mock, _bg):
        def _mark_merged(task, _opts, *, actor=""):
            Task.objects.filter(pk=task.pk).update(forgejo_pr_merged=True, status="REVIEW")
            return {"success": True, "message": "PR #12 gemergt.", "pr_number": 12, "pr_url": task.forgejo_pr_url}

        merge_mock.side_effect = _mark_merged

        for role in ("PRODUCT_OWNER", "ADMIN"):
            with self.subTest(role=role):
                merge_mock.reset_mock()
                task = Task.objects.create(
                    title=f"Merge-Task {role}",
                    project=self.project,
                    status="APPROVED",
                    release=self.release,
                    forgejo_pr_number=12,
                    forgejo_pr_url=f"{FORGEJO}/team/app/pulls/12",
                )
                run = AutomationRun.objects.create(
                    task=task,
                    state="HALTED",
                    step="MERGE",
                    halt_code="MERGE_READY",
                    halt_reason="PR #12 ist freigegeben.",
                    halt_actions=["merge", "resume", "cancel"],
                )
                res = self._post_action(run.id, "merge", role=role, username=f"{role.lower()}-test")
                self.assertEqual(res.status_code, 200, f"Rolle {role}: {res.content}")
                merge_mock.assert_called_once()
                self.assertEqual(res.json()["state"], "DONE")

    def test_developer_can_still_resume_at_merge_halt(self, _bg):
        res = self._post_action(self.run.id, "resume", role="DEVELOPER", username="dev-test")
        self.assertEqual(res.status_code, 200, res.content)
        self.run.refresh_from_db()
        self.assertEqual(self.run.state, "ACTIVE")
        self.assertEqual(self.run.step, "CI_WAIT")

    @patch("apps.ai_assistant.router.merge_approved_pull_request")
    def test_concept_run_and_overview_do_not_expose_merge_bypass(self, merge_mock, _bg):
        thread = ProjectThread.objects.create(
            project=self.project,
            title="Konzept",
            thread_kind="CONCEPT",
        )
        concept_run = ConceptAutomationRun.objects.create(
            thread=thread,
            state="HALTED",
            halt_code="TASK",
            halt_reason="TW-1 wartet auf Merge.",
            halt_actions=["resume", "skip_task", "cancel"],
            current_task=self.task,
            current_run=self.run,
        )
        token = token_urlsafe()
        with override_settings(
            KIKOKON_API_TOKEN=token,
            KIKOKON_API_TOKEN_ROLE="ARCHITECT",
            KIKOKON_API_TOKEN_USER="arch-test",
        ):
            res_concept = self.client.post(
                f"/api/v1/automation/concept-runs/{concept_run.id}/action",
                data=json.dumps({"action": "merge"}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )
            self.assertEqual(res_concept.status_code, 409, res_concept.content)

            res_overview = self.client.post(
                f"/api/v1/automation/overview/TASK/{self.run.id}/action",
                data=json.dumps({"action": "merge"}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {token}",
            )
            self.assertEqual(res_overview.status_code, 403, res_overview.content)

        merge_mock.assert_not_called()
