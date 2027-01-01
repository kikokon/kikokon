"""TW-402: Knopf „CI neu starten“ für sporadische Fehler (PR-Dispatch, Run-Auswertung & Merge-Gate)."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from ninja.errors import HttpError

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.ai_assistant.router import merge_approved_pull_request
from apps.ai_assistant.schemas import WorktreeMergeIn
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task
from apps.tasks.services_forgejo import get_ci_state

FORGEJO = "http://forgejo.test"
SHA_1 = "1a2b3c4d" + "1" * 32
SHA_2 = "9f8e7d6c" + "2" * 32
PR_BRANCH = "ai/tw-402"
OLD_RED = {"state": "failure", "statuses": [{
    "context": "CI / frontend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:00:00Z",
    "target_url": "/team/tw/actions/runs/50/jobs/0",
}]}


def _resp(status_code: int, payload=None):
    r = MagicMock()
    r.status_code = status_code
    if payload is None:
        r.json.side_effect = ValueError("No JSON")
        r.text = ""
    else:
        r.json.return_value = payload
        r.text = str(payload)
    return r


def _forgejo_pr(sha: str = SHA_1, *, number: int = 42, head_ref: str = PR_BRANCH):
    return {
        "number": number,
        "html_url": f"{FORGEJO}/team/tw/pulls/{number}",
        "state": "open",
        "merged": False,
        "mergeable": True,
        "updated_at": "2026-12-20T14:00:00Z",
        "head": {"ref": head_ref, "sha": sha},
        "base": {"ref": "main"},
        "title": "[TW-402] CI neu starten",
    }


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class CiPerJobStatusEvaluationTests(TestCase):
    """Per-Job-Auswertung in get_ci_state: neuerer grüner Lauf je Job schlägt alten roten, ohne Sicherheitsregel aufzuweichen."""

    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git",
        )
        self.task = Task.objects.create(title="CI-Status", project=self.project, forgejo_pr_number=42)

    @patch("apps.tasks.services_forgejo.requests")
    def test_old_red_pr_status_plus_newer_green_dispatch_status_is_green(self, req):
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {
                    "context": "CI / frontend (pull_request)",
                    "status": "success",
                    "updated_at": "2026-12-20T14:00:00Z",
                },
                {
                    "context": "CI / backend (pull_request)",
                    "status": "failure",
                    "updated_at": "2026-12-20T14:02:00Z",
                },
                {
                    "context": "CI / frontend (workflow_dispatch)",
                    "status": "success",
                    "updated_at": "2026-12-20T14:15:00Z",
                },
                {
                    "context": "CI / backend (workflow_dispatch)",
                    "status": "success",
                    "updated_at": "2026-12-20T14:16:00Z",
                },
            ],
        })

        ci = get_ci_state(self.task, SHA_1)
        self.assertEqual(ci["state"], "success")
        self.assertEqual(ci["failed_jobs"], [])

    @patch("apps.tasks.services_forgejo.requests")
    def test_old_red_pr_status_plus_newer_red_dispatch_status_stays_red(self, req):
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {
                    "context": "CI / backend (pull_request)",
                    "status": "failure",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/50/jobs/1",
                    "updated_at": "2026-12-20T14:02:00Z",
                },
                {
                    "context": "CI / backend (workflow_dispatch)",
                    "status": "failure",
                    "target_url": f"{FORGEJO}/team/tw/actions/runs/51/jobs/1",
                    "updated_at": "2026-12-20T14:16:00Z",
                },
            ],
        })

        ci = get_ci_state(self.task, SHA_1)
        self.assertEqual(ci["state"], "failure")
        self.assertEqual(ci["run_url"], f"{FORGEJO}/team/tw/actions/runs/51/jobs/1")

    @patch("apps.tasks.services_forgejo.requests")
    def test_older_or_undated_green_dispatch_never_overrides_red_status(self, req):
        # 1. Älterer grüner Lauf darf neueren roten nicht überstimmen
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / backend (workflow_dispatch)", "status": "success", "updated_at": "2026-12-20T13:50:00Z"},
                {"context": "CI / backend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:02:00Z"},
            ],
        })
        self.assertEqual(get_ci_state(self.task, SHA_1)["state"], "failure")

        # 2. Undatierter grüner Lauf darf datierten roten nicht überstimmen (fail-closed)
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / backend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:02:00Z"},
                {"context": "CI / backend (workflow_dispatch)", "status": "success"},
            ],
        })
        self.assertEqual(get_ci_state(self.task, SHA_1)["state"], "failure")

        # 3. Nur ein von zwei roten Jobs hat einen neueren grünen Lauf -> bleibt rot
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / backend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:02:00Z"},
                {"context": "CI / frontend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:02:00Z"},
                {"context": "CI / backend (workflow_dispatch)", "status": "success", "updated_at": "2026-12-20T14:16:00Z"},
            ],
        })
        self.assertEqual(get_ci_state(self.task, SHA_1)["state"], "failure")

    @patch("apps.tasks.services_forgejo.requests")
    def test_only_old_red_status_stays_red(self, req):
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / backend (pull_request)", "status": "failure", "updated_at": "2026-12-20T14:02:00Z"},
            ],
        })
        self.assertEqual(get_ci_state(self.task, SHA_1)["state"], "failure")


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="secret-token")
class CiRestartHaltActionTests(TestCase):
    """Halt-Aktion „CI neu starten“ bei CI_FAILED: asynchroner Dispatch, Run-ID-Tracking & Merge-Gate."""

    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git",
        )
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="Flaky CI",
            project=self.project,
            release=self.release,
            status="REVIEW",
            forgejo_pr_number=42,
            forgejo_pr_url=f"{FORGEJO}/team/tw/pulls/42",
            forgejo_pr_approval={
                "repo": f"{FORGEJO}/api/v1/repos/team/tw",
                "number": 42,
                "head_sha": SHA_1,
                "base": "main",
            },
        )
        self.headers = {"X-KIKokon-User": "morgan"}

    def _create_ci_wait_run(self, **context):
        return AutomationRun.objects.create(
            task=self.task,
            state="ACTIVE",
            step="CI_WAIT",
            branch=PR_BRANCH,
            context={"pr_number": 42, "pr_url": self.task.forgejo_pr_url, **context},
            triggered_by="morgan",
        )

    @patch("apps.ai_assistant.automation.run_in_background")
    @patch("apps.tasks.services_forgejo.requests")
    def test_ci_failed_offers_restart_ci_and_dispatches_asynchronously_with_pr_branch(self, req, bg):
        # 1. CI schlägt fehl -> Halt CI_FAILED bietet „CI neu starten“ an (kein automatisches Wiederholen)
        run = self._create_ci_wait_run()
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "state": "failure",
                "statuses": [
                    {
                        "context": "CI / frontend (pull_request)",
                        "status": "failure",
                        "target_url": f"{FORGEJO}/team/tw/actions/runs/50/jobs/0",
                        "updated_at": "2026-12-20T14:00:00Z",
                    },
                ],
            }),
        ]
        automation.advance(run.id)
        run.refresh_from_db()

        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertIn("restart_ci", run.halt_actions)
        req.post.assert_not_called()

        # 2. Klick auf „CI neu starten“ über die API: KEIN synchroner Forgejo-Aufruf im Request!
        req.get.reset_mock(side_effect=True)
        req.post.reset_mock()
        res = self.client.post(
            f"/api/v1/automation/runs/{run.id}/action",
            data=json.dumps({"action": "restart_ci"}),
            content_type="application/json",
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200, res.content)
        req.post.assert_not_called()
        req.get.assert_not_called()
        bg.assert_called_once()

        run.refresh_from_db()
        self.assertEqual((run.state, run.step), ("ACTIVE", "CI_WAIT"))
        self.assertTrue(any("CI neu starten" in (h.get("note") or "") for h in run.history))

        # 3. Hintergrund-Worker löst Dispatch mit ref=<PR-Branch> aus und merkt Zeit + bekannte Runs
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {"workflow_runs": [{"id": 50, "index_in_repo": 50, "workflow_id": "ci-cd.yml", "head_sha": SHA_1, "event": "pull_request", "status": "failure"}]}),
        ]
        req.post.return_value = _resp(204)
        self.assertEqual(automation.advance(run.id), automation.WAIT)

        req.post.assert_called_once()
        post_url = req.post.call_args.args[0]
        self.assertTrue(post_url.endswith("/actions/workflows/ci-cd.yml/dispatches"), post_url)
        self.assertEqual(req.post.call_args.kwargs.get("json"), {"ref": PR_BRANCH, "return_run_info": True})

        run.refresh_from_db()
        dispatch = run.context.get("ci_dispatch") or {}
        self.assertFalse(dispatch.get("pending_dispatch"))
        self.assertEqual(dispatch.get("sha"), SHA_1)
        self.assertEqual(dispatch.get("branch"), PR_BRANCH)
        self.assertTrue(dispatch.get("dispatched_at"))
        self.assertIn(50, dispatch.get("known_run_ids") or [])

        # 4. Neuer Lauf startet (in_progress) -> WAIT, alter roter Commit-Status wird ignoriert
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "workflow_runs": [
                    {"id": 50, "index_in_repo": 50, "workflow_id": "ci-cd.yml", "head_sha": SHA_1, "event": "pull_request", "status": "failure"},
                    {
                        "id": 51,
                        "head_sha": SHA_1,
                        "event": "workflow_dispatch", "workflow_id": "ci-cd.yml",
                        "status": "in_progress",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/51",
                        "created_at": "2026-12-20T14:20:00Z",
                    },
                ],
            }),
            _resp(200, []),  # kein Job wartet auf einen Runner (TW-809)
        ]
        self.assertEqual(automation.advance(run.id), automation.WAIT)
        run.refresh_from_db()
        self.assertEqual(run.context["ci_dispatch"]["run_id"], 51)

        # 5. Neuer Lauf #51 wird grün -> Automatiklauf geht auf MERGE_READY (obwohl alter Commit-Status weiter rot wäre)
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "workflow_runs": [
                    {"id": 50, "index_in_repo": 50, "workflow_id": "ci-cd.yml", "head_sha": SHA_1, "event": "pull_request", "status": "failure"},
                    {
                        "id": 51,
                        "head_sha": SHA_1,
                        "event": "workflow_dispatch", "workflow_id": "ci-cd.yml",
                        "status": "completed",
                        "conclusion": "success",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/51",
                        "completed_at": "2026-12-20T14:25:00Z",
                    },
                ],
            }),
            _resp(200, OLD_RED),  # rot aus dem Lauf, den der Neustart ersetzt
        ]
        automation.advance(run.id)
        run.refresh_from_db()
        self.assertEqual((run.state, run.step, run.halt_code), ("HALTED", "MERGE", "MERGE_READY"))

        # 6. Merge-Gate in merge_approved_pull_request prüft denselben Dispatch-Lauf #51 und lässt Merge zu
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "workflow_runs": [
                    {"id": 50, "index_in_repo": 50, "workflow_id": "ci-cd.yml", "head_sha": SHA_1, "event": "pull_request", "status": "failure"},
                    {
                        "id": 51,
                        "head_sha": SHA_1,
                        "event": "workflow_dispatch", "workflow_id": "ci-cd.yml",
                        "status": "completed",
                        "conclusion": "success",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/51",
                        "completed_at": "2026-12-20T14:25:00Z",
                    },
                ],
            }),
            _resp(200, OLD_RED),  # rot aus dem Lauf, den der Neustart ersetzt
            _resp(200, {**_forgejo_pr(SHA_1), "merged": True, "state": "closed"}),
        ]
        req.post.reset_mock()
        req.post.return_value = _resp(201, {"merged": True})
        with patch("apps.ai_assistant.router._record_pr_merge"):
            out = merge_approved_pull_request(self.task, WorktreeMergeIn(), actor="morgan")
        self.assertTrue(out["success"])

    @patch("apps.tasks.services_forgejo.requests")
    def test_new_red_dispatch_run_stays_red_and_blocks_merge(self, req):
        run = self._create_ci_wait_run(
            ci_dispatch={
                "pending_dispatch": False,
                "sha": SHA_1,
                "branch": PR_BRANCH,
                "dispatched_at": "2026-12-20T14:15:00Z",
                "run_id": 52,
                "known_run_ids": [50],
            },
        )
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "workflow_runs": [
                    {
                        "id": 52,
                        "head_sha": SHA_1,
                        "event": "workflow_dispatch", "workflow_id": "ci-cd.yml",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/52",
                        "completed_at": "2026-12-20T14:22:00Z",
                    },
                ],
            }),
        ]
        automation.advance(run.id)
        run.refresh_from_db()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_FAILED"))
        self.assertEqual(run.context["ci_failure"]["run_url"], f"{FORGEJO}/team/tw/actions/runs/52")

        # Merge-Gate lehnt den roten Dispatch-Lauf ab
        req.get.side_effect = [
            _resp(200, _forgejo_pr(SHA_1)),
            _resp(200, {
                "workflow_runs": [
                    {
                        "id": 52,
                        "head_sha": SHA_1,
                        "event": "workflow_dispatch", "workflow_id": "ci-cd.yml",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": f"{FORGEJO}/team/tw/actions/runs/52",
                    },
                ],
            }),
        ]
        with self.assertRaises(HttpError) as ctx:
            merge_approved_pull_request(self.task, WorktreeMergeIn(), actor="morgan")
        self.assertEqual(ctx.exception.status_code, 409)

    @patch("apps.tasks.services_forgejo.requests")
    def test_dispatch_for_old_head_does_not_apply_to_newer_commit_sha(self, req):
        AutomationRun.objects.create(
            task=self.task,
            state="HALTED",
            step="MERGE",
            halt_code="MERGE_READY",
            context={
                "ci_dispatch": {
                    "pending_dispatch": False,
                    "sha": SHA_1,
                    "branch": PR_BRANCH,
                    "dispatched_at": "2026-12-20T14:15:00Z",
                    "run_id": 51,
                    "known_run_ids": [50],
                },
            },
        )
        # Neuer Commit SHA_2 hat nur roten Status -> alter Dispatch auf SHA_1 gilt NICHT für SHA_2!
        req.get.return_value = _resp(200, {
            "state": "failure",
            "statuses": [
                {"context": "CI / backend (pull_request)", "status": "failure", "updated_at": "2026-12-20T15:00:00Z"},
            ],
        })
        ci = get_ci_state(self.task, SHA_2)
        self.assertEqual(ci["state"], "failure")
