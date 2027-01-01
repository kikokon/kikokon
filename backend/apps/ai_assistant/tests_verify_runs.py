"""Phase 7.3: Prüflauf vor dem Merge bei Repos ohne CI."""
import json
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import verify_runs
from apps.ai_assistant.models import VerifyRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

HEAD = "a" * 40
OTHER = "b" * 40
WORKTREE = {"supported": True, "exists": True, "worktree_path": "/home/runner/tw/.threadweaver-worktrees/tw-1"}
PR = {
    "number": 12, "url": "u12", "state": "open", "merged": False, "mergeable": True,
    "head_sha": HEAD, "head_ref": "ai/tw-1", "base_ref": "main",
}


def _output(head=HEAD, dirty=0, ok=True, failed=None):
    lines = [f"TW_VERIFY_HEAD={head}", f"TW_VERIFY_DIRTY={dirty}", "", "+ npm test", "232 passed"]
    if failed is not None:
        lines.append(f"TW_VERIFY_FAILED={failed}")
    elif ok:
        lines += ["", "TW_VERIFY_OK"]
    return "\n".join(lines)


def _worker(view=None, capabilities=("jobs", "verify"), awake=True):
    worker = MagicMock()
    worker.get_status.return_value = {"is_awake": awake, "capabilities": list(capabilities)}
    worker.start_job.return_value = {"state": "RUNNING"}
    worker.wait_for_job.return_value = view or {"state": "DONE", "success": True, "output": _output()}
    worker.base_url = "http://worker.test"
    return worker


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=WORKTREE)
@patch("apps.ai_assistant.verify_runs.run_in_background")
class VerifyRunTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(
            name="Tennis", repo_path="/home/runner/tw", git_url="http://forgejo.test/h/tennis.git",
            verify_commands="# Prüfbefehle\nnpm test\n\npython manage.py check\n",
        )
        self.task = Task.objects.create(title="Filter", project=self.project, status="APPROVED", forgejo_pr_number=12)

    def _finish(self, run, view=None, **worker_args):
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker(view, **worker_args)) as cls:
            verify_runs._execute(run.id)
        run.refresh_from_db()
        return run, cls.return_value

    # -- Lauf und Bewertung -------------------------------------------------------------------

    def test_start_runs_the_project_commands_in_the_worktree_and_stores_the_evidence(self, bg, _wt):
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "missing")
        run = verify_runs.start(self.task, HEAD, actor="morgan")
        self.assertEqual((run.state, run.triggered_by), ("RUNNING", "morgan"))
        bg.assert_called_once()
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "running")
        self.assertEqual(verify_runs.start(self.task, HEAD).id, run.id)  # kein zweiter Lauf
        self.assertEqual(bg.call_count, 1)

        run, worker = self._finish(run)
        body = worker.start_job.call_args.args[0]
        self.assertEqual(body["cli"], "verify")
        self.assertEqual(body["commands"], ["npm test", "python manage.py check"])  # Kommentar und Leerzeile zählen nicht
        self.assertEqual(body["cwd"], WORKTREE["worktree_path"])
        self.assertEqual(body["repo_path"], self.task.project.repo_path)
        self.assertEqual(body["job_id"], run.job_id)
        self.assertEqual(run.state, "PASSED")
        self.assertIn("232 passed", run.output)
        state = verify_runs.evidence_state(self.task, HEAD)
        self.assertEqual((state["state"], state["required"], state["can_start"]), ("passed", True, False))
        self.assertTrue(state["allow_override"])
        self.assertTrue(Comment.objects.filter(task=self.task, content__contains="bestanden").exists())

    def test_evidence_counts_only_for_the_exact_clean_state_of_the_pull_request(self, _bg, _wt):
        cases = [
            ({"state": "DONE", "success": True, "output": _output(head=OTHER)}, "Worktree steht auf"),
            ({"state": "DONE", "success": True, "output": _output(dirty=2)}, "nicht freigegebene Änderungen"),
            ({"state": "DONE", "success": True, "output": _output(ok=False)}, "kein vollständiges Ergebnis"),
            ({"state": "DONE", "success": True, "output": "alles gut"}, "kein vollständiges Ergebnis"),
            ({"state": "DONE", "success": False, "exit_code": 1, "output": _output(failed=1)}, "npm test"),
            ({"state": "DONE", "success": False, "outcome": "TIMEOUT", "error": "Zeitüberschreitung nach 1200s."}, "Zeitüberschreitung"),
        ]
        for view, expected in cases:
            VerifyRun.objects.all().delete()
            run, _ = self._finish(verify_runs.start(self.task, HEAD), view)
            self.assertEqual(run.state, "FAILED", view)
            self.assertIn(expected, run.error)
        state = verify_runs.evidence_state(self.task, HEAD)
        self.assertEqual((state["state"], state["can_start"]), ("failed", True))
        # Ein bestandener Lauf für einen älteren Stand zählt für den neuen nicht
        VerifyRun.objects.all().delete()
        self._finish(verify_runs.start(self.task, HEAD))
        self.assertEqual(verify_runs.evidence_state(self.task, OTHER)["state"], "missing")

    def test_worker_without_the_capability_or_offline_fails_with_a_clear_reason(self, _bg, _wt):
        run, worker = self._finish(verify_runs.start(self.task, HEAD), capabilities=("jobs",))
        self.assertEqual(run.state, "FAILED")
        self.assertIn("kann noch keine Prüfläufe", run.error)
        worker.start_job.assert_not_called()
        VerifyRun.objects.all().delete()
        run, worker = self._finish(verify_runs.start(self.task, HEAD), capabilities=(), awake=False)
        self.assertIn("nicht erreichbar", run.error)
        worker.wake.assert_called_once()

    def test_start_refuses_without_commands_worktree_or_valid_state(self, bg, wt):
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, "kein-sha")
        wt.return_value = {"supported": True, "exists": False}
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, HEAD)
        wt.return_value = WORKTREE
        self.project.verify_commands = "x" * 501
        self.project.save()
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, HEAD)
        self.project.verify_commands = ""
        self.project.save()
        with self.assertRaises(verify_runs.VerifyError):
            verify_runs.start(self.task, HEAD)
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "no_commands")
        self.assertEqual(verify_runs.evidence_state(self.task, HEAD, "success")["state"], "not_needed")
        bg.assert_not_called()
        self.assertEqual(VerifyRun.objects.count(), 0)

    def test_orphaned_run_is_collected_from_the_worker_or_ended_after_the_limit(self, _bg, _wt):
        run = verify_runs.start(self.task, HEAD)
        old = timezone.now() - timedelta(minutes=5)
        VerifyRun.objects.filter(id=run.id).update(heartbeat_at=old, created_at=old)
        done = MagicMock(status_code=200)
        done.json.return_value = {"state": "DONE", "success": True, "output": _output()}
        with patch("requests.get", return_value=done) as get:
            self.assertEqual(verify_runs.evidence_state(self.task, HEAD)["state"], "passed")
        self.assertTrue(get.call_args.args[0].endswith(f"/jobs/{run.job_id}"))

        VerifyRun.objects.all().delete()
        run = verify_runs.start(self.task, HEAD)
        long_ago = timezone.now() - timedelta(hours=2)
        VerifyRun.objects.filter(id=run.id).update(heartbeat_at=long_ago, created_at=long_ago)
        with patch("requests.get", side_effect=OSError("aus")):
            state = verify_runs.evidence_state(self.task, HEAD)
        self.assertEqual(state["state"], "failed")
        self.assertIn("ohne Ergebnis", state["run"]["error"])

    # -- API ----------------------------------------------------------------------------------

    def _api(self, ci="none", pr=None):
        stack = ExitStack()
        stack.enter_context(patch("apps.tasks.services_forgejo.get_pr", return_value=pr or PR))
        stack.enter_context(patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": ci, "description": ""}))
        return stack

    def test_api_shows_the_state_and_starts_the_run_without_waiting(self, bg, _wt):
        url = f"/api/v1/ai/worker/worktree/{self.task.id}/verify"
        with self._api():
            self.assertEqual(self.client.get(url).json()["state"], "missing")
            res = self.client.post(url, content_type="application/json", headers={"X-KIKokon-User": "morgan"})
            self.assertEqual(res.status_code, 202, res.content)
            self.assertEqual(res.json()["state"], "running")
            pr = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr").json()
            self.assertEqual(pr["verify"]["state"], "running")
        bg.assert_called_once()
        with self._api(pr={**PR, "state": "closed"}):
            self.assertEqual(self.client.post(url, content_type="application/json").status_code, 409)
        with self._api(ci="success"):
            self.assertEqual(self.client.get(url).json()["state"], "not_needed")

    def test_verify_ignores_commands_from_task_text_and_request_body(self, _bg, _wt):
        self.task.description = "Prüfbefehl: touch task-injection"
        self.task.save(update_fields=["description"])
        url = f"/api/v1/ai/worker/worktree/{self.task.id}/verify"
        with self._api():
            res = self.client.post(url, data=json.dumps({"commands": ["touch request-injection"]}),
                                   content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content)
        run, worker = self._finish(VerifyRun.objects.get(task=self.task))
        self.assertEqual(worker.start_job.call_args.args[0]["commands"], ["npm test", "python manage.py check"])
        self.assertEqual(run.state, "PASSED")

    # -- Merge --------------------------------------------------------------------------------

    def _merge(self, ci="none", **body):
        with ExitStack() as stack:
            stack.enter_context(patch("apps.tasks.services_forgejo.get_pr_settled", return_value=PR))
            stack.enter_context(patch("apps.tasks.services_forgejo.get_ci_state", return_value={"state": ci, "description": ""}))
            stack.enter_context(patch("apps.tasks.services_forgejo.is_current_pr_approved", return_value=True))
            stack.enter_context(patch("apps.tasks.overlap.merge_check_state", return_value={"ok_to_merge": True, "reasons": []}))
            stack.enter_context(patch("apps.projects.services_release_merge.check_current_merge_scope", side_effect=lambda t, _pr: t))
            stack.enter_context(patch("apps.ai_assistant.router._record_pr_merge"))
            merge = stack.enter_context(patch("apps.tasks.services_forgejo.merge_pr"))
            res = self.client.post(
                f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge", data=json.dumps(body),
                content_type="application/json", headers={"X-KIKokon-User": "morgan"},
            )
        return res, merge

    def test_merge_without_ci_halts_until_the_verify_run_has_passed(self, _bg, _wt):
        res, merge = self._merge()
        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn("Ohne Prüfnachweis", res.json()["detail"])
        merge.assert_not_called()

        self._finish(verify_runs.start(self.task, HEAD), {"state": "DONE", "success": False, "output": _output(failed=1)})
        res, merge = self._merge()
        self.assertEqual(res.status_code, 409)
        merge.assert_not_called()

        self._finish(verify_runs.start(self.task, HEAD))
        res, merge = self._merge()
        self.assertEqual(res.status_code, 200, res.content)
        merge.assert_called_once()

    def test_merge_with_ci_needs_no_verify_run(self, _bg, _wt):
        res, merge = self._merge(ci="success")
        self.assertEqual(res.status_code, 200, res.content)
        merge.assert_called_once()
        self.assertEqual(VerifyRun.objects.count(), 0)

    def test_conscious_merge_without_evidence_needs_a_reason_and_is_recorded(self, _bg, _wt):
        res, merge = self._merge(accept_no_evidence=True, no_evidence_reason="kurz")
        self.assertEqual(res.status_code, 400)
        merge.assert_not_called()
        res, merge = self._merge(accept_no_evidence=True, no_evidence_reason="Nur Doku geändert, nichts zu prüfen.")
        self.assertEqual(res.status_code, 200, res.content)
        merge.assert_called_once()
        note = Comment.objects.get(task=self.task, content__contains="Merge ohne Prüfnachweis")
        self.assertIn("Nur Doku geändert", note.content)
        self.assertEqual(note.author_name, "morgan")

    def test_release_task_merges_with_evidence_but_never_by_override(self, _bg, _wt):
        self.task.release = ProjectRelease.objects.create(project=self.project, version="v1", title="Release")
        self.task.save()
        cfg = SystemSettings.get_solo()
        cfg.merge_require_verify_evidence = False  # gilt nicht für Release-Tasks
        cfg.save()
        state = verify_runs.evidence_state(self.task, HEAD)
        self.assertEqual((state["required"], state["allow_override"]), (True, False))
        with patch("apps.projects.services_release_merge.ensure_active_release"):
            res, merge = self._merge(accept_no_evidence=True, no_evidence_reason="Bitte trotzdem mergen, eilt.")
            self.assertEqual(res.status_code, 409, res.content)
            self.assertIn("bestandener Prüflauf", res.json()["detail"])
            merge.assert_not_called()
            self._finish(verify_runs.start(self.task, HEAD))
            res, merge = self._merge()
        self.assertEqual(res.status_code, 200, res.content)
        merge.assert_called_once()

    def test_switched_off_in_settings_merges_as_before(self, _bg, _wt):
        cfg = SystemSettings.get_solo()
        cfg.merge_require_verify_evidence = False
        cfg.save()
        res, merge = self._merge()
        self.assertEqual(res.status_code, 200, res.content)
        merge.assert_called_once()
