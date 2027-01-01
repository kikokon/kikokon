import os
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from requests import ConnectionError

from apps.ai_assistant import release_automation
from apps.ai_assistant.models import AutomationRun
from apps.ai_assistant.release_automation import _evaluate_gate
from apps.cicd.models import BuildRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

SHA = "a" * 40
IMAGE = "Build Multi-Arch Images & Push to Forgejo"
GREEN = {"id": 7938, "name": IMAGE, "head_branch": "main", "head_sha": SHA, "event": "push",
         "status": "success", "run_number": 1731, "workflow_id": "ci-cd.yml"}
API = "https://example.org/api/v1/repos/team/project"


def response(data):
    return Mock(status_code=200, json=Mock(return_value=data))


@override_settings(FORGEJO_BASE_URL="https://example.org", FORGEJO_API_TOKEN=os.urandom(16).hex())
class BuildFallbackTests(TestCase):
    def setUp(self):
        project = Project.objects.create(name="po-test", git_url="https://example.org/team/project.git",
                                         repo_path="project")
        self.task = Task.objects.create(title="Test", project=project)
        self.gate = {"merge_commit": SHA, "target_branch": "main", "repo": "team/project",
                     "project_id": str(project.pk)}

    def evaluate(self, jobs=(GREEN,), statuses=()):
        with patch("apps.tasks.services_forgejo.requests.get") as get:
            get.side_effect = [
                response({"statuses": list(statuses)}),
                response({"total_count": len(jobs), "workflow_runs": list(jobs)}),
            ]
            return _evaluate_gate(self.task, self.gate)

    def test_green_push_with_queued_teststage(self):
        state, reason, _ = self.evaluate(statuses=[
            {"context": "CI / Test-Stage auf dem Worker-Host aktualisieren (push)",
             "status": "pending", "description": "Blocked by required conditions"},
        ])
        self.assertEqual(state, "PASS", reason)
        self.assertIn("Image-Bau grün, Meldung fehlt", reason)

    def test_running_check_of_another_workflow_blocks_the_proof_without_a_report(self):
        """TW-780: Auch ohne Build-Meldung zählt eine laufende Prüfung desselben Commits."""
        rust = {"context": "Kern-Worker / Rust-Prüfungen (push)", "status": "pending", "description": "Has started running"}
        state, reason, _ = self.evaluate(statuses=[rust])
        self.assertEqual(state, "WAIT")
        self.assertIn("Rust-Prüfungen", reason)
        self.assertEqual(self.evaluate(statuses=[{**rust, "status": "success"}])[0], "PASS")

    def test_failed_notification_keeps_the_image_valid_but_red_checks_veto_it(self):
        report = {**GREEN, "id": 7939, "name": "Build-Meldung an KIKokon", "status": "failure"}
        statuses = [{"context": "CI / Build-Meldung an KIKokon (push)", "status": "failure"}]
        self.assertEqual(self.evaluate(jobs=[GREEN, report], statuses=statuses)[0], "PASS")
        statuses.append({"context": "CI / Tests (push)", "status": "failure"})
        self.assertEqual(self.evaluate(jobs=[GREEN, report], statuses=statuses)[0], "FAILED")

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
           return_value={"supported": True, "exists": False, "changed_files": []})
    def test_release_records_push_proof_and_starts_the_next_task_once(self, *_):
        release = ProjectRelease.objects.create(project=self.task.project, title="Release", version="1.0")
        self.task.release = release
        self.task.release_position = 1
        self.task.save()
        second = Task.objects.create(title="Zweiter", project=self.task.project, release=release, release_position=2)
        run = release_automation.start_run(release, actor="po-test")
        release_automation.advance(run.id)
        run.refresh_from_db()
        self.assertEqual(run.current_task_id, self.task.pk, run.halt_reason)
        Task.objects.filter(pk=self.task.pk).update(status="REVIEW", forgejo_pr_number=12, forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.task).update(state="DONE")
        pr = {"url": "https://example.org/team/project/pulls/12", "merge_commit_sha": SHA,
              "merged": True, "base_ref": "main"}
        with patch("apps.tasks.services_forgejo.get_pr", return_value=pr), \
                patch("apps.tasks.services_forgejo.requests.get") as get:
            get.side_effect = [response({"statuses": []}), response({"total_count": 1, "workflow_runs": [GREEN]})]
            release_automation.advance(run.id)
            release_automation.advance(run.id)
        run.refresh_from_db()
        self.assertIn("merges", run.context, run.halt_reason)
        proof = run.context["merges"][str(self.task.pk)]
        self.assertEqual((proof["forgejo_run_id"], proof["build_commit"]), (1731, SHA))
        self.assertFalse(BuildRun.objects.exists())
        self.assertEqual(AutomationRun.objects.filter(task=second).count(), 1)

    def test_only_exact_push_job_can_pass(self):
        for changes in ({"event": "pull_request"}, {"head_sha": "b" * 40}, {"head_branch": "other"},
                        {"event": "workflow_dispatch"}, {"workflow_id": "other.yml"}, {"name": "Tests"},
                        {"status": "skipped"}, {"status": "completed"}, {"status": "unknown"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.evaluate([{**GREEN, **changes}])[0], "WAIT")
        self.assertEqual(self.evaluate([{k: v for k, v in GREEN.items() if k != "status"}])[0], "WAIT")
        red = {**GREEN, "id": 7937, "name": "Tests", "status": "failure"}
        self.assertEqual(self.evaluate([GREEN, red])[0], "FAILED")
        self.assertEqual(self.evaluate(statuses=[{"context": "Tests (push)", "status": "failure"}])[0], "FAILED")

    def test_commit_success_cannot_replace_a_missing_or_skipped_image_job(self):
        for jobs, description in (([], "Has succeeded"), ([{**GREEN, "name": "Tests"}], "Has succeeded"),
                                  ([{**GREEN, "status": "skipped"}], "Has been skipped")):
            with self.subTest(jobs=jobs):
                statuses = [{"context": f"CI / {IMAGE} (push)", "status": "success", "description": description}]
                self.assertEqual(self.evaluate(jobs, statuses)[0], "WAIT")

    def test_latest_run_and_latest_attempt_per_job(self):
        older = {**GREEN, "run_number": 1730, "id": 7941}
        skipped = {**GREEN, "id": 7939, "status": "skipped"}
        self.assertEqual(self.evaluate([older, skipped, GREEN])[0], "WAIT")
        self.assertEqual(self.evaluate([older, GREEN, {**skipped, "id": 7937}])[0], "PASS")
        self.assertEqual(self.evaluate([{**older, "status": "failure"}, GREEN])[0], "PASS")

    def test_tasks_on_second_page(self):
        unrelated = [{**GREEN, "id": 8000 + i, "head_sha": "b" * 40} for i in range(50)]
        with patch("apps.tasks.services_forgejo.requests.get") as get:
            get.side_effect = [
                response({"statuses": []}),
                response({"total_count": 51, "workflow_runs": unrelated}),
                response({"total_count": 51, "workflow_runs": [GREEN]}),
            ]
            state, reason, proof = _evaluate_gate(self.task, self.gate)
        self.assertEqual(state, "PASS", reason)
        self.assertEqual(proof["forgejo_run_id"], 1731)
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [f"{API}/commits/{SHA}/status", f"{API}/actions/tasks", f"{API}/actions/tasks"])
        self.assertEqual([call.kwargs["params"] for call in get.call_args_list[1:]],
                         [{"limit": 50, "page": 1}, {"limit": 50, "page": 2}])

    def test_tasks_404_blocks(self):
        with patch("apps.tasks.services_forgejo.requests.get") as get:
            get.side_effect = [response({"statuses": []}), Mock(status_code=404)]
            state, reason, _ = _evaluate_gate(self.task, self.gate)
        self.assertEqual(state, "WAIT")
        self.assertIn("HTTP 404", reason)

    def test_task_search_is_bounded(self):
        unrelated = [{**GREEN, "id": 8000 + i, "head_sha": "b" * 40} for i in range(50)]
        with patch("apps.tasks.services_forgejo.requests.get") as get:
            get.side_effect = [response({"statuses": []})] + [
                response({"total_count": 1000, "workflow_runs": unrelated}) for _ in range(5)
            ]
            self.assertEqual(_evaluate_gate(self.task, self.gate)[0], "WAIT")
        self.assertEqual(get.call_count, 6)

    def test_wait_reasons(self):
        for description, reason in (("Waiting to run", "Image-Bau wartet auf einen Runner"),
                                    ("Blocked by required conditions", "Image-Bau wartet auf vorherige Prüfungen"),
                                    ("Has started running", "Image-Bau läuft")):
            statuses = [{"context": f"CI / {IMAGE} (push)", "status": "pending", "description": description}]
            state, message, _ = self.evaluate([], statuses)
            self.assertEqual(state, "WAIT")
            self.assertIn(reason, message)
        state, message, _ = self.evaluate([{**GREEN, "status": "running"}])
        self.assertEqual(state, "WAIT")
        self.assertIn("Image-Bau läuft", message)

    def test_unavailable_forgejo_blocks(self):
        with patch("apps.tasks.services_forgejo.requests.get", side_effect=ConnectionError):
            state, reason, _ = _evaluate_gate(self.task, self.gate)
            self.assertNotEqual(state, "PASS")
            self.assertIn("nicht erreichbar", reason)
