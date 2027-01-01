from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun, AutomationRun
from apps.ai_assistant.router import start_background_cli_run
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.cicd.services_forgejo import process_forgejo_webhook
from apps.collaboration.models import Comment
from apps.projects.models import ProjectRelease
from apps.projects.models_applications import Application
from apps.tasks.models import Task


class TaskDummyPhaseTests(TestCase):
    client_class = ApiReader

    def test_existing_task_has_inactive_defaults(self):
        task = Task.objects.create(title="Vorhandener Task", status="REVIEW")
        response = self.client.get(f"/api/v1/tasks/{task.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ui_phase"], "")
        self.assertEqual(response.json()["dummy_state"], {})
        self.assertEqual(response.json()["status"], "REVIEW")

    def test_dummy_state_round_trips_independently_of_task_status(self):
        state = {
            "archived_pr": {"number": 123},
            "dummy_release_id": "7382a8d7-6483-4ad6-b05b-685f884349de",
            "switch_task_number": 301,
            "round": 2,
            "approved_by": "po",
            "approved_at": "2026-12-17T06:00:00Z",
        }
        response = self.client.post(
            "/api/v1/tasks", {"title": "Klick-Dummy", "ui_phase": "DUMMY", "dummy_state": state},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["ui_phase"], "DUMMY")
        self.assertEqual(response.json()["dummy_state"], state)
        url = f"/api/v1/tasks/{response.json()['id']}"
        response = self.client.put(url, {"status": "REVIEW"}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        detail = self.client.get(url).json()
        self.assertEqual(detail["ui_phase"], "DUMMY")
        self.assertEqual(detail["dummy_state"], state)
        self.assertEqual(detail["status"], "REVIEW")

    def test_invalid_phase_and_state_are_rejected(self):
        task = Task.objects.create(title="Klick-Dummy")
        for payload in ({"ui_phase": "REVIEW"}, {"dummy_state": []}, {"dummy_state": None}):
            with self.subTest(payload=payload):
                response = self.client.put(f"/api/v1/tasks/{task.pk}", payload, content_type="application/json")
                self.assertEqual(response.status_code, 422)

    def transition(self, task, action, role="PRODUCT_OWNER"):
        return self.client.post(
            f"/api/v1/tasks/{task.pk}/dummy/{action}",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="po", HTTP_X_KIKOKON_ROLE=role,
        )

    def test_open_dummy_pr_cannot_be_approved_or_returned(self):
        task = Task.objects.create(
            title="Klick-Dummy", ui_phase="DUMMY", status="REVIEW", forgejo_pr_number=123,
        )
        response = self.transition(task, "approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("gemergt", response.json()["detail"])
        self.assertEqual(self.transition(task, "return").status_code, 409)
        task.refresh_from_db()
        self.assertEqual((task.ui_phase, task.status, task.forgejo_pr_number), ("DUMMY", "REVIEW", 123))

    def test_generic_update_cannot_bypass_dummy_approval(self):
        task = Task.objects.create(
            title="Klick-Dummy", ui_phase="DUMMY", status="REVIEW", forgejo_pr_number=123,
        )
        response = self.client.put(
            f"/api/v1/tasks/{task.pk}", {"ui_phase": "UMSETZUNG"}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)
        task.refresh_from_db()
        self.assertEqual(task.ui_phase, "DUMMY")

    def test_dummy_merge_captures_active_release_and_rounds_keep_all_prs(self):
        app = Application.objects.create(name="Portal")
        active = ProjectRelease.objects.create(application=app, version="1", order=1)
        later = ProjectRelease.objects.create(application=app, version="2", order=2)
        task = Task.objects.create(
            title="Klick-Dummy", application=app, release=later,
            ui_phase="DUMMY", status="REVIEW", forgejo_pr_number=123,
        )
        comment = Comment.objects.create(task=task, author_name="Kunde", content="Suche ergänzen")
        AgentExecutionRun.objects.create(task=task, title="Erste Runde", status="SUCCESS")

        def merge(number):
            return process_forgejo_webhook("pull_request", {
                "action": "closed", "pull_request": {
                    "number": number, "merged": True, "body": str(task.pk), "base": {"ref": "main"},
                },
            })

        self.assertTrue(merge(123)["handled"])
        task.refresh_from_db()
        self.assertEqual(task.status, "REVIEW")
        self.assertEqual(task.dummy_state["dummy_release_id"], str(active.pk))
        self.assertEqual(self.transition(task, "return").status_code, 200)
        task.refresh_from_db()
        self.assertEqual((task.ui_phase, task.status, task.forgejo_pr_number), ("DUMMY", "TODO", None))
        self.assertEqual(task.dummy_state["round"], 2)
        self.assertNotIn("dummy_release_id", task.dummy_state)
        self.assertFalse(self._has_ai_result_across_endpoints(task))
        self.assertEqual(Comment.objects.get(pk=comment.pk).content, "Suche ergänzen")
        self.assertEqual(TaskWorktreeService()._branch_name(task), f"ai/tw-{task.task_number}-dummy-2")

        ProjectRelease.objects.filter(pk=active.pk).update(status="DEPLOYED_PROD")
        Task.objects.filter(pk=task.pk).update(status="REVIEW", forgejo_pr_number=124)
        self.assertTrue(merge(124)["handled"])
        self.assertEqual(self.transition(task, "approve").status_code, 200)
        self.assertEqual(self.transition(task, "return").status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.dummy_state["round"], 3)
        self.assertEqual(
            [(entry["number"], entry["round"], entry["dummy_release_id"]) for entry in task.dummy_state["archived_prs"]],
            [(123, 1, str(active.pk)), (124, 2, str(later.pk))],
        )
        self.assertFalse(merge(123)["handled"])
        self.assertFalse(merge(124)["handled"])

    def test_new_task_proposes_dummy_for_ui_categories_and_respects_opt_out(self):
        app = Application.objects.create(name="Portal", dummy_profile="WEB_MOCK")
        no_dummy = Application.objects.create(name="API")
        for application, category, override, expected in (
            (app, "FRONTEND_UI", {}, "DUMMY"),
            (app, "FEATURE_FULLSTACK", {}, "DUMMY"),
            (app, "FRONTEND_UI", {"ui_phase": ""}, ""),
            (app, "BACKEND_SERVICE", {}, ""),
            (no_dummy, "FRONTEND_UI", {}, ""),
        ):
            with self.subTest(category=category, override=override, app=application.name):
                response = self.client.post("/api/v1/tasks", {
                    "title": "Neuer Task", "application_id": str(application.pk), "category": category, **override,
                }, content_type="application/json")
                self.assertEqual(response.status_code, 201)
                created = response.json()
                self.assertEqual(created["ui_phase"], expected)
                if expected:
                    self.assertEqual(created["dummy_state"]["round"], 1)
                    self.assertEqual(created["dummy_state"]["switch_task_number"], created["task_number"])

    def test_setting_dummy_phase_initializes_state(self):
        task = Task.objects.create(title="Klick-Dummy")
        response = self.client.put(
            f"/api/v1/tasks/{task.pk}", {"ui_phase": "DUMMY"}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["dummy_state"], {"round": 1, "switch_task_number": task.task_number})

    def test_dummy_approval_archives_all_pr_fields_and_return_starts_a_new_round(self):
        approval = {"number": 123, "head_sha": "a" * 40, "base": "main"}
        task = Task.objects.create(
            title="Klick-Dummy", ui_phase="DUMMY", status="REVIEW", dummy_state={"round": 2},
            forgejo_pr_number=123, forgejo_pr_url="https://forgejo.test/pulls/123",
            forgejo_pr_merged=True, forgejo_pr_approval=approval,
        )
        self.assertEqual(self.transition(task, "approve", role="DEVELOPER").status_code, 403)
        response = self.transition(task, "approve")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["ui_phase"], "UMSETZUNG")
        task.refresh_from_db()
        self.assertEqual(task.status, "TODO")
        self.assertIsNone(task.forgejo_pr_number)
        self.assertEqual(task.forgejo_pr_url, "")
        self.assertFalse(task.forgejo_pr_merged)
        self.assertEqual(task.forgejo_pr_approval, {})
        self.assertEqual(task.dummy_state["archived_prs"][-1], {
            "round": 2, "dummy_release_id": None,
            "number": 123, "url": "https://forgejo.test/pulls/123", "merged": True, "approval": approval,
        })
        self.assertEqual(task.dummy_state["approved_by"], "po")
        self.assertTrue(task.dummy_state["approved_at"])
        self.assertEqual(self.transition(task, "approve").status_code, 409)

        late_event = process_forgejo_webhook("pull_request", {
            "action": "closed", "pull_request": {"number": 123, "merged": True, "body": str(task.pk)},
        })
        self.assertFalse(late_event["handled"])
        response = self.transition(task, "return")
        self.assertEqual(response.status_code, 200, response.content)
        task.refresh_from_db()
        self.assertEqual((task.ui_phase, task.status), ("DUMMY", "TODO"))
        self.assertIsNone(task.forgejo_pr_number)
        self.assertEqual(task.forgejo_pr_url, "")
        self.assertFalse(task.forgejo_pr_merged)
        self.assertEqual(task.forgejo_pr_approval, {})
        self.assertEqual(task.dummy_state["round"], 3)
        self.assertEqual(task.dummy_state["archived_prs"][0]["number"], 123)
        self.assertNotIn("approved_by", task.dummy_state)
        self.assertNotIn("approved_at", task.dummy_state)

    def test_return_cannot_overwrite_an_implementation_pr(self):
        task = Task.objects.create(
            title="Umsetzung", ui_phase="UMSETZUNG", status="REVIEW",
            dummy_state={"archived_pr": {"number": 123}}, forgejo_pr_number=124,
        )
        self.assertEqual(self.transition(task, "return").status_code, 409)
        task.refresh_from_db()
        self.assertEqual(task.forgejo_pr_number, 124)

    def _has_ai_result_across_endpoints(self, task):
        detail = self.client.get(f"/api/v1/tasks/{task.pk}").json()["has_ai_result"]
        listed = next(
            t for t in self.client.get("/api/v1/tasks").json() if t["id"] == str(task.pk)
        )["has_ai_result"]
        paged = next(
            t for t in self.client.get("/api/v1/tasks/paged").json()["items"] if t["id"] == str(task.pk)
        )["has_ai_result"]
        self.assertEqual(detail, listed)
        self.assertEqual(detail, paged)
        return detail

    def test_has_ai_result_is_scoped_to_current_ui_phase(self):
        task = Task.objects.create(
            title="Klick-Dummy mit späterer Umsetzung",
            ui_phase="DUMMY",
            status="IN_PROGRESS",
        )
        self.assertFalse(self._has_ai_result_across_endpoints(task))

        # Abgeschlossener Dummy-Lauf zählt in der DUMMY-Phase
        AgentExecutionRun.objects.create(task=task, title="Dummy-Lauf", status="SUCCESS")
        self.assertTrue(self._has_ai_result_across_endpoints(task))

        # Dummy-PR wird erstellt und vom PO freigegeben -> Wechsel nach UMSETZUNG / TODO
        Task.objects.filter(pk=task.pk).update(
            status="REVIEW",
            forgejo_pr_number=123,
            forgejo_pr_url="https://forgejo.test/pulls/123",
            forgejo_pr_merged=True,
        )
        approved = self.transition(task, "approve")
        self.assertEqual(approved.status_code, 200)
        self.assertFalse(approved.json()["has_ai_result"])

        # Start der Umsetzung: früherer Dummy-Lauf darf nicht als fertige Umsetzung zählen
        Task.objects.filter(pk=task.pk).update(status="IN_PROGRESS")
        self.assertFalse(self._has_ai_result_across_endpoints(task))

        # Erst ein abgeschlossener Umsetzungslauf setzt has_ai_result wieder auf True
        AgentExecutionRun.objects.create(task=task, title="Umsetzungslauf", status="SUCCESS")
        self.assertTrue(self._has_ai_result_across_endpoints(task))

    def test_returning_to_dummy_ignores_implementation_runs(self):
        task = Task.objects.create(
            title="Rückkehr in Dummy-Phase",
            ui_phase="UMSETZUNG",
            status="IN_PROGRESS",
            dummy_state={"archived_pr": {"number": 123, "url": "https://forgejo.test/pulls/123", "merged": True, "approval": {}}},
        )
        AgentExecutionRun.objects.create(task=task, title="Abgebrochene Umsetzung", status="SUCCESS")
        self.assertTrue(self._has_ai_result_across_endpoints(task))

        automation = AutomationRun.objects.create(task=task, state="HALTED")
        returned = self.transition(task, "return")
        self.assertEqual(returned.status_code, 200)
        automation.refresh_from_db()
        self.assertEqual(automation.state, "CANCELLED")
        self.assertFalse(returned.json()["has_ai_result"])
        self.assertFalse(self._has_ai_result_across_endpoints(task))
        task.refresh_from_db()
        self.assertEqual(task.dummy_state["archived_prs"][0]["number"], 123)
        AgentExecutionRun.objects.create(task=task, title="Neue Dummy-Runde", status="SUCCESS")
        self.assertTrue(self._has_ai_result_across_endpoints(task))

    def test_run_inherits_task_ui_phase_and_ignores_non_result_umsetzung_runs(self):
        task = Task.objects.create(title="Phasen-Zuordnung", ui_phase="DUMMY", status="IN_PROGRESS")
        with patch("apps.ai_assistant.router.run_in_background"):
            dummy_run = start_background_cli_run(
                task=task,
                cli="claude",
                prompt="Dummy bauen",
                timeout_sec=60,
                auto_wake=False,
                use_repo_context=True,
                use_isolated_worktree=True,
                cwd=None,
                repo_override=None,
                actor="po",
            )
        self.assertEqual(dummy_run.ui_phase, "DUMMY")
        AgentExecutionRun.objects.filter(pk=dummy_run.pk).update(status="WARNING")

        Task.objects.filter(pk=task.pk).update(ui_phase="UMSETZUNG")
        # Auch über task_id=<uuid> übernimmt save() die aktuelle Phase; FAILED/NEEDS_REDESIGN zählt nicht als Ergebnis
        AgentExecutionRun.objects.create(task_id=task.pk, title="Fehlversuch", status="FAILED")
        redesign_run = AgentExecutionRun.objects.create(
            task_id=task.pk,
            title="Stop",
            status="WARNING",
            summary="NEEDS_REDESIGN: Widerspruch",
        )
        self.assertEqual(redesign_run.ui_phase, "UMSETZUNG")
        self.assertFalse(self._has_ai_result_across_endpoints(task))
