"""TW-403: CI-Halt und PR-Ansicht zeigen geprüften Stand (sha7 + Zeitpunkt), Vergleich, Job und Link."""
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task
from apps.tasks.services_forgejo import get_ci_state

FORGEJO = "http://forgejo.test"
SHA_1 = "1a2b3c4d" + "1" * 32
SHA_2 = "9f8e7d6c" + "2" * 32
SHA_OTHER = "00001111" + "0" * 32


def _resp(status_code: int, payload):
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = payload
    r.text = str(payload)
    return r


def _forgejo_pr(sha: str, *, number: int = 12, updated_at: str = "2026-12-20T14:00:00Z"):
    return {
        "number": number,
        "html_url": f"{FORGEJO}/team/tw/pulls/{number}",
        "state": "open",
        "merged": False,
        "mergeable": True,
        "updated_at": updated_at,
        "head": {"ref": "ai/tw-403", "sha": sha},
        "base": {"ref": "main"},
        "title": "[TW-403] Test",
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class ForgejoCiStateDetailsTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git",
        )
        self.task = Task.objects.create(title="CI-Details", project=self.project, forgejo_pr_number=12)

    @patch("apps.tasks.services_forgejo.requests")
    def test_multiple_statuses_extracts_single_red_job_url_and_timestamp(self, req):
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {
                    "context": "CI / frontend (pull_request)",
                    "status": "success",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/41/jobs/0",
                    "updated_at": "2026-12-20T14:05:00Z",
                },
                {
                    "context": "CI / backend-tests (pull_request)",
                    "status": "failure",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/41/jobs/1",
                    "updated_at": "2026-12-20T14:07:30Z",
                },
                {
                    "context": "CI / lint (pull_request)",
                    "status": "success",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/41/jobs/2",
                    "updated_at": "2026-12-20T14:06:00Z",
                },
            ],
        })

        ci = get_ci_state(self.task, SHA_1, include_run_fallback=True)

        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["sha"], SHA_1)
        self.assertEqual(ci["sha7"], SHA_1[:7])
        self.assertEqual(ci["failed_job"], "CI / backend-tests (pull_request)")
        self.assertEqual(ci["failed_jobs"], ["CI / backend-tests (pull_request)"])
        self.assertEqual(ci["run_url"], f"{FORGEJO}/team/tw/actions/runs/41/jobs/1")
        self.assertEqual(ci["checked_at"], "2026-12-20T14:07:30Z")
        # target_url war vorhanden: kein zusätzlicher Aufruf von /actions/runs
        self.assertEqual(req.get.call_count, 1)

    @patch("apps.tasks.services_forgejo.requests")
    def test_missing_target_url_falls_back_to_actions_runs_filtered_by_head_sha(self, req):
        req.get.side_effect = [
            _resp(200, {
                "state": "failure",
                "statuses": [
                    {"context": "CI / frontend", "status": "success", "target_url": f"{FORGEJO}/team/tw/actions/runs/9/jobs/0"},
                    {"context": "CI / backend-tests", "status": "failure", "target_url": "", "updated_at": "2026-12-20T14:12:00Z"},
                ],
            }),
            _resp(200, {
                "total_count": 2,
                "workflow_runs": [
                    {
                        "id": 99,
                        "head_sha": SHA_OTHER,
                        "status": "failure",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/99",
                    },
                    {
                        "id": 100,
                        "head_sha": SHA_1,
                        "status": "failure",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/100",
                        "updated_at": "2026-12-20T14:12:05Z",
                    },
                ],
            }),
        ]

        ci = get_ci_state(self.task, SHA_1, include_run_fallback=True)

        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["failed_job"], "CI / backend-tests")
        self.assertEqual(ci["run_url"], f"{FORGEJO}/team/tw/actions/runs/100")
        self.assertEqual(req.get.call_count, 2)
        self.assertTrue(req.get.call_args_list[1].args[0].endswith("/actions/runs"))

    @patch("apps.tasks.services_forgejo.requests")
    def test_missing_target_url_and_no_matching_actions_run_returns_empty_link(self, req):
        req.get.side_effect = [
            _resp(200, {
                "state": "failure",
                "statuses": [
                    {"context": "CI / backend-tests", "status": "failure"},
                ],
            }),
            _resp(200, {
                "total_count": 1,
                "workflow_runs": [
                    {"id": 99, "head_sha": SHA_OTHER, "status": "failure", "html_url": f"{FORGEJO}/team/tw/actions/runs/99"},
                ],
            }),
        ]

        ci = get_ci_state(self.task, SHA_1, include_run_fallback=True)

        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["failed_job"], "CI / backend-tests")
        self.assertEqual(ci["run_url"], "")

    @patch("apps.tasks.services_forgejo.requests")
    def test_relative_and_unsafe_target_urls_are_handled_safely(self, req):
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / test", "status": "failure", "target_url": "/team/tw/actions/runs/55/jobs/0"},
            ],
        })
        ci = get_ci_state(self.task, SHA_1, include_run_fallback=True)
        self.assertEqual(ci["run_url"], f"{FORGEJO}/team/tw/actions/runs/55/jobs/0")

        req.get.side_effect = [
            _resp(200, {
                "state": "failure",
                "statuses": [
                    {"context": "CI / test", "status": "failure", "target_url": "javascript:alert(1)"},
                ],
            }),
            _resp(404, {}),
        ]
        ci_unsafe = get_ci_state(self.task, SHA_1, include_run_fallback=True)
        self.assertEqual(ci_unsafe["run_url"], "")

    @patch("apps.tasks.services_forgejo.requests")
    def test_actions_run_fallback_builds_web_url_when_only_id_and_api_url_are_present(self, req):
        req.get.side_effect = [
            _resp(200, {"state": "failure", "statuses": [{"context": "CI / test", "status": "failure"}]}),
            _resp(200, {
                "workflow_runs": [
                    {
                        "id": 77,
                        "head_sha": SHA_1,
                        "status": "failure",
                        "url": f"{FORGEJO}/api/v1/repos/team/tw/actions/runs/77",
                        "updated_at": "2026-12-20T14:40:00Z",
                    },
                ],
            }),
        ]
        ci = get_ci_state(self.task, SHA_1, include_run_fallback=True)
        self.assertEqual(ci["run_url"], f"{FORGEJO}/team/tw/actions/runs/77")
        self.assertEqual(ci["checked_at"], "2026-12-20T14:40:00Z")


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class CiHaltAndPrViewTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git",
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="CI-Halt prüfen",
            project=self.project,
            release=self.release,
            status="REVIEW",
            forgejo_pr_number=12,
            forgejo_pr_url=f"{FORGEJO}/team/tw/pulls/12",
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    def _create_ci_wait_run(self, **context):
        return AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="CI_WAIT",
            context={"pr_number": 12, "pr_url": self.task.forgejo_pr_url, **context},
            triggered_by="morgan",
        )

    def _mock_forgejo(self, req, *, pr_sha: str, statuses: list, runs_payload=None):
        responses = [
            _resp(200, _forgejo_pr(pr_sha)),
            _resp(200, {"state": "failure", "statuses": statuses}),
        ]
        if runs_payload is not None:
            responses.append(_resp(200, runs_payload))
        req.get.side_effect = responses

    @patch("apps.tasks.services_forgejo.requests")
    def test_first_and_second_failure_same_commit_marks_same_stand_in_halt_history_and_pr_view(self, req):
        run = self._create_ci_wait_run()
        statuses = [
            {
                "context": "CI / frontend",
                "status": "success",
                "target_url": f"{FORGEJO}/team/tw/actions/runs/50/jobs/0",
                "updated_at": "2026-12-20T14:00:00Z",
            },
            {
                "context": "CI / backend-tests",
                "status": "failure",
                "target_url": f"{FORGEJO}/team/tw/actions/runs/50/jobs/1",
                "updated_at": "2026-12-20T14:02:00Z",
            },
        ]

        # 1. CI-Fehler auf SHA_1
        self._mock_forgejo(req, pr_sha=SHA_1, statuses=statuses)
        automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertEqual(run.context.get("last_failed_ci_sha"), SHA_1)
        run_link = f"{FORGEJO}/team/tw/actions/runs/50/jobs/1"
        for text in (run.halt_reason, run.history[-1]["note"]):
            self.assertIn(SHA_1[:7], text)
            self.assertIn("CI / backend-tests", text)
            self.assertIn(run_link, text)
            self.assertNotIn("gleicher Stand wie beim letzten Fehler", text)

        # Erneut prüfen per Aktion -> 2. CI-Fehler auf demselben Stand SHA_1 (Worktree unverändert)
        with patch("apps.ai_assistant.automation._spawn"):
            res = self.client.post(
                f"/api/v1/automation/runs/{run.id}/action",
                data='{"action": "resume"}',
                content_type="application/json",
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200)
        self._mock_forgejo(req, pr_sha=SHA_1, statuses=statuses)
        unchanged_wt = {"supported": True, "exists": True, "head_sha": SHA_1, "uncommitted_files": []}
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=unchanged_wt):
            automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        for text in (run.halt_reason, run.history[-1]["note"]):
            self.assertIn(SHA_1[:7], text)
            self.assertIn(f"Kein neuer Stand – die CI-Prüfung bezieht sich weiter auf Commit {SHA_1[:7]}", text)
            self.assertIn("gleicher Stand wie beim letzten Fehler", text)
            self.assertIn("CI / backend-tests", text)
            self.assertIn(run_link, text)

        # Serialisierung des Automatiklaufs (API)
        auto_data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}", headers=self.headers).json()["run"]
        self.assertEqual(auto_data["ci_failure"]["sha7"], SHA_1[:7])
        self.assertEqual(auto_data["ci_failure"]["failed_job"], "CI / backend-tests")
        self.assertEqual(auto_data["ci_failure"]["run_url"], run_link)
        self.assertTrue(auto_data["ci_failure"]["same_as_last_failure"])
        self.assertEqual(auto_data["ci_failure"]["stand_label"], "gleicher Stand wie beim letzten Fehler")
        self.assertTrue(auto_data["ci_failure"]["checked_at"])

        # PR-Ansicht des Tasks zeigt denselben Stand, Job und Link
        self._mock_forgejo(req, pr_sha=SHA_1, statuses=statuses)
        pr_data = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr", headers=self.headers).json()
        self.assertEqual(pr_data["ci_state"], "failure")
        self.assertEqual(pr_data["ci_details"]["sha7"], SHA_1[:7])
        self.assertEqual(pr_data["ci_details"]["failed_job"], "CI / backend-tests")
        self.assertEqual(pr_data["ci_details"]["run_url"], run_link)
        self.assertTrue(pr_data["ci_details"]["same_as_last_failure"])
        self.assertEqual(pr_data["ci_details"]["stand_label"], "gleicher Stand wie beim letzten Fehler")

    @patch("apps.tasks.services_forgejo.requests")
    def test_second_failure_on_new_commit_marks_new_stand_and_updates_last_failed_sha(self, req):
        run = self._create_ci_wait_run(last_failed_ci_sha=SHA_1)
        run_link = f"{FORGEJO}/team/tw/actions/runs/51/jobs/0"
        statuses = [
            {
                "context": "CI / frontend-tests",
                "status": "failure",
                "target_url": run_link,
                "updated_at": "2026-12-20T14:20:00Z",
            },
        ]

        self._mock_forgejo(req, pr_sha=SHA_2, statuses=statuses)
        automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertEqual(run.context.get("last_failed_ci_sha"), SHA_2)
        for text in (run.halt_reason, run.history[-1]["note"]):
            self.assertIn(SHA_2[:7], text)
            self.assertIn("neuer Stand", text)
            self.assertIn("CI / frontend-tests", text)
            self.assertIn(run_link, text)

        auto_data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}", headers=self.headers).json()["run"]
        self.assertFalse(auto_data["ci_failure"]["same_as_last_failure"])
        self.assertEqual(auto_data["ci_failure"]["stand_label"], "neuer Stand")
        self.assertEqual(auto_data["ci_failure"]["previous_sha7"], SHA_1[:7])

        # PR-Ansicht zeigt ebenfalls "neuer Stand"
        self._mock_forgejo(req, pr_sha=SHA_2, statuses=statuses)
        pr_data = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr", headers=self.headers).json()
        self.assertFalse(pr_data["ci_details"]["same_as_last_failure"])
        self.assertEqual(pr_data["ci_details"]["stand_label"], "neuer Stand")
        self.assertEqual(pr_data["ci_details"]["sha7"], SHA_2[:7])
        self.assertEqual(pr_data["ci_details"]["run_url"], run_link)

    @patch("apps.tasks.services_forgejo.requests")
    def test_ci_halt_with_missing_target_url_uses_actions_runs_fallback(self, req):
        run = self._create_ci_wait_run()
        statuses = [
            {"context": "CI / lint", "status": "success", "target_url": f"{FORGEJO}/team/tw/actions/runs/60/jobs/0"},
            {"context": "CI / backend-tests", "status": "failure", "target_url": "", "updated_at": "2026-12-20T14:30:00Z"},
        ]
        runs_payload = {
            "total_count": 2,
            "workflow_runs": [
                {"id": 60, "head_sha": SHA_OTHER, "status": "failure", "html_url": f"{FORGEJO}/team/tw/actions/runs/60"},
                {"id": 61, "head_sha": SHA_1, "status": "failure", "html_url": f"{FORGEJO}/team/tw/actions/runs/61"},
            ],
        }

        self._mock_forgejo(req, pr_sha=SHA_1, statuses=statuses, runs_payload=runs_payload)
        automation.advance(run.id)
        run.refresh_from_db()

        expected_link = f"{FORGEJO}/team/tw/actions/runs/61"
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        for text in (run.halt_reason, run.history[-1]["note"]):
            self.assertIn(SHA_1[:7], text)
            self.assertIn("CI / backend-tests", text)
            self.assertIn(expected_link, text)

    @patch("apps.tasks.services_forgejo.requests")
    def test_ci_halt_without_any_run_url_still_reports_commit_and_job_cleanly(self, req):
        run = self._create_ci_wait_run()
        statuses = [
            {"context": "CI / backend-tests", "status": "failure", "updated_at": "2026-12-20T14:30:00Z"},
        ]
        self._mock_forgejo(req, pr_sha=SHA_1, statuses=statuses, runs_payload={"workflow_runs": []})
        automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        for text in (run.halt_reason, run.history[-1]["note"]):
            self.assertIn(SHA_1[:7], text)
            self.assertIn("CI / backend-tests", text)
            self.assertNotIn("Lauf:", text)
        auto_data = self.client.get(f"/api/v1/automation/tasks/{self.task.id}", headers=self.headers).json()["run"]
        self.assertEqual(auto_data["ci_failure"]["run_url"], "")
