"""TW-822: Kein Fehlalarm „überlappende Tasks“, wenn deren Merge-Commit schon im PR-Stand enthalten ist."""
import json
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease
from apps.projects.services_release_merge import merge_release
from apps.tasks.models import Task, TaskLink
from apps.tasks.overlap import drop_contained_overlaps, merge_check_state
from config.test_client import ApiReader

FORGEJO = "http://forgejo.example.org"
API = f"{FORGEJO}/api/v1/repos/team/app"
FILE = "backend/apps/tasks/router.py"
HEAD, NEW_HEAD, MERGE_A, MERGE_B, FOREIGN = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)


class FakeForgejo:
    """Git-Server mit einem Commit-Graphen: Commit → alle seine Vorfahren. FOREIGN hat keine gemeinsame Historie."""

    def __init__(self):
        self.ancestors = {HEAD: {MERGE_A}, NEW_HEAD: {HEAD, MERGE_A, MERGE_B}, MERGE_A: set(), MERGE_B: set(), FOREIGN: set()}
        self.prs = {}
        self.calls = []
        self.compare_error = None
        self.pr_errors = {}
        self.clock = SimpleNamespace(now=0.0, monotonic=lambda: self.clock.now)
        self.delay = 0
        self.timeouts = []

    def pr(self, number, head, *, merged="", state="open"):
        self.prs[number] = {
            "number": number, "html_url": f"{FORGEJO}/team/app/pulls/{number}", "state": "closed" if merged else state,
            "merged": bool(merged), "merge_commit_sha": merged, "mergeable": True,
            "head": {"sha": head, "ref": f"ai/tw-{number}"}, "base": {"ref": "main"},
        }

    @staticmethod
    def _response(status, data):
        resp = requests.Response()
        resp.status_code = status
        resp._content = json.dumps(data).encode()
        return resp

    def get(self, url, timeout=None, **_kwargs):
        path = url.removeprefix(API)
        self.calls.append(path)
        limit = sum(timeout) if isinstance(timeout, tuple) else timeout
        self.timeouts.append((self.clock.now, limit))
        self.clock.now += min(self.delay, limit)
        if path in self.pr_errors:
            return self.pr_errors[path]
        if match := re.fullmatch(r"/pulls/(\d+)", path):
            pr = self.prs.get(int(match[1]))
            return self._response(200, pr) if pr else self._response(404, {})
        if match := re.fullmatch(r"/compare/(\w+)\.\.\.(\w+)", path):
            if self.compare_error:
                raise self.compare_error
            base, right = match.groups()
            if base not in self.ancestors or right not in self.ancestors:
                return self._response(404, {})
            if FOREIGN in (base, right):
                return self._response(200, {"total_commits": 0})  # so antwortet Forgejo ohne gemeinsamen Vorfahren
            missing = (self.ancestors[right] | {right}) - self.ancestors[base] - {base}
            return self._response(200, {"total_commits": len(missing)})
        if "/status" in path:
            return self._response(200, {"state": "success", "statuses": [{"context": "ci", "status": "success"}]})
        return self._response(404, {})

    def post(self, url, **_kwargs):
        number = int(re.search(r"/pulls/(\d+)/merge$", url)[1])
        self.prs[number].update(merged=True, state="closed", merge_commit_sha=NEW_HEAD)
        return self._response(200, {})

    def compares(self):
        return [path for path in self.calls if path.startswith("/compare/")]


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="test")
@patch(
    "apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status",
    return_value={"supported": True, "exists": False, "changed_files": []},
)
class ContainedOverlapTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.server = FakeForgejo()
        for method in ("get", "post"):
            self.enterContext(patch(f"apps.tasks.services_forgejo.requests.{method}", getattr(self.server, method)))
        self.project = Project.objects.create(name="App", repo_path="/srv/repos/app", git_url=f"{FORGEJO}/team/app.git")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="R1", status="PLANNED")
        self.task = Task.objects.create(
            title="Mein Task", project=self.project, release=self.release, status="APPROVED", forgejo_pr_number=60,
            forgejo_pr_approval={"repo": API, "number": 60, "head_sha": HEAD, "base": "main"},
            touch_surface={"status": "DONE", "files": [FILE], "symbols": []},
        )
        Task.objects.filter(pk=self.task.pk).update(created_at=timezone.now() - timedelta(days=2))
        self.task.refresh_from_db()
        self.server.pr(60, HEAD)
        self.contained = self._merged("Enthalten", 41, MERGE_A)

    def _merged(self, title, number, commit):
        self.server.pr(number, FOREIGN, merged=commit)
        # Ein Promote setzt den Abschluss neu: später als die Analyse des Tasks
        return Task.objects.create(
            title=title, project=self.project, status="CLOSED", forgejo_pr_merged=True, forgejo_pr_number=number,
            completed_at=timezone.now(), touch_surface={"status": "DONE", "files": [FILE], "symbols": []},
        )

    def _assert_blocked(self, *tasks, text=""):
        state = merge_check_state(self.task)
        self.assertFalse(state["ok_to_merge"])
        self.assertTrue(state["requires_override"])
        self.assertCountEqual([o["task_key"] for o in state["merged_overlaps"]], [t.task_key for t in tasks])
        reasons = " ".join(state["reasons"])
        self.assertIn("Seit der Analyse wurden überlappende Tasks nach main gemergt", reasons)
        self.assertIn(text, reasons)
        return reasons

    def test_contained_merge_commit_does_not_block(self, _wt):
        state = merge_check_state(self.task)
        self.assertEqual((state["ok_to_merge"], state["merged_overlaps"], state["reasons"]), (True, [], []))
        preview = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge-check").json()
        self.assertTrue(preview["ok_to_merge"], preview)

    def test_missing_merge_commit_blocks_and_only_that_task_is_named(self, _wt):
        other = self._merged("Fehlt", 42, MERGE_B)
        reasons = self._assert_blocked(other)
        self.assertNotIn(self.contained.task_key, reasons)
        self.assertNotIn("nicht prüfbar", reasons)

    def test_unrelated_history_is_no_proof(self, _wt):
        self.contained.delete()
        self._assert_blocked(self._merged("Fremd", 42, FOREIGN))

    def test_unverifiable_state_blocks_and_names_the_reason(self, _wt):
        key = self.contained.task_key
        for name, change, text in (
            ("Server weg", lambda: setattr(self.server, "compare_error", requests.ConnectionError("aus")), "nicht erreichbar"),
            ("Commit unbekannt", lambda: self.server.pr(41, FOREIGN, merged="9" * 40), "HTTP 404"),
            ("Commit fehlt", lambda: self.server.prs[41].update(merge_commit_sha=None), "keinen Merge-Commit"),
            ("Nicht gemergt", lambda: self.server.pr(41, FOREIGN, state="closed"), "nicht gemergt"),
            ("PR unbekannt", lambda: self.server.prs.pop(41), "404"),
            ("Eigener PR unbekannt", lambda: self.server.prs.pop(60), "404"),
        ):
            with self.subTest(name):
                cache.clear()
                self.server.pr(60, HEAD)
                self.server.pr(41, FOREIGN, merged=MERGE_A)
                self.server.compare_error = None
                change()
                reasons = self._assert_blocked(self.contained, text=text)
                self.assertIn(f"nicht prüfbar: {key}", reasons)

    def test_task_without_pull_request_number_blocks(self, _wt):
        Task.objects.filter(pk=self.contained.pk).update(forgejo_pr_number=None)
        self._assert_blocked(self.contained, text="kein Pull-Request")

    def test_other_repository_is_not_comparable(self, _wt):
        other = Project.objects.create(name="Lib", git_url=f"{FORGEJO}/team/lib.git")
        with patch("apps.tasks.overlap._overlap_candidates", return_value=Task.objects.filter(pk=self.contained.pk)):
            Task.objects.filter(pk=self.contained.pk).update(project=other)
            self._assert_blocked(self.contained, text="anderes Repository")

    def test_unreachable_server_is_asked_once(self, _wt):
        others = [self._merged(f"Weiterer {n}", n, MERGE_A) for n in (43, 44, 45)]
        self.server.compare_error = requests.ConnectionError("aus")
        self._assert_blocked(self.contained, *others, text="nicht erreichbar")
        self.assertEqual(len(self.server.compares()), 1)

    def test_result_is_kept_per_pr_head_and_rechecked_after_a_new_commit(self, _wt):
        other = self._merged("Fehlt noch", 42, MERGE_B)
        self._assert_blocked(other)
        known = list(self.server.compares())
        self.server.calls.clear()
        self._assert_blocked(other)
        self.assertEqual(self.server.calls, ["/pulls/60"])
        self.server.pr(60, NEW_HEAD)
        self.assertTrue(merge_check_state(self.task)["ok_to_merge"])
        self.assertTrue(self.server.compares())
        self.assertFalse(set(known) & set(self.server.compares()))

    def test_time_budget_limits_every_request(self, _wt):
        others = [self._merged(f"Weiterer {n}", n, MERGE_A) for n in (43, 44, 45)]
        for delay in (4, 9, 60):
            with self.subTest(delay=delay), patch("apps.tasks.overlap.time", self.server.clock):
                cache.clear()
                self.server.clock.now, self.server.delay, self.server.timeouts = 0.0, delay, []
                state = merge_check_state(self.task)
                self.assertFalse(state["ok_to_merge"])
                # Welche Tasks noch in die Zeit passen, hängt von der Reihenfolge ab.
                self.assertTrue(any(other.task_key in " ".join(state["reasons"]) for other in others))
                self.assertIn("dauert zu lange", " ".join(state["reasons"]))
                self.assertLessEqual(self.server.clock.now, 15)
                for start, limit in self.server.timeouts:
                    self.assertLessEqual(start + limit, 15)

    def test_known_proof_counts_after_an_outage(self, _wt):
        self.assertTrue(merge_check_state(self.task)["ok_to_merge"])
        for name in ("Ausfall", "Zeitbudget"):
            with self.subTest(name), patch("apps.tasks.overlap.time", self.server.clock):
                new = self._merged(name, 40, MERGE_B)
                self.server.clock.now, self.server.delay = 0.0, 0
                self.server.compare_error = requests.ConnectionError("aus") if name == "Ausfall" else None
                order = [{"task_id": str(t.pk), "task_key": t.task_key} for t in (new, self.contained)]
                if name == "Zeitbudget":
                    self.server.delay = 60
                with patch("apps.tasks.overlap.CONTAINED_BUDGET_SECONDS", 5):
                    rest = drop_contained_overlaps(self.task, order, HEAD)
                self.assertEqual([o["task_key"] for o in rest], [new.task_key])
                self.assertTrue(rest[0]["check_error"])
                new.delete()
                cache.delete(f"overlap:merge-commit:{API}:40")

    def test_server_text_is_not_shown(self, _wt):
        for number, blocked in ((41, "fremder PR"), (60, "eigener PR")):
            with self.subTest(blocked):
                cache.clear()
                response = self.server._response(502, {})
                response._content = b"proxy intern.example.org: upstream 192.0.2.7"
                self.server.pr_errors = {f"/pulls/{number}": response}
                reasons = self._assert_blocked(self.contained, text="HTTP 502")
                self.assertNotIn("intern.example.org", reasons)
                self.assertNotIn("192.0.2.7", reasons)

    def test_failed_check_is_repeated(self, _wt):
        self.server.compare_error = requests.ConnectionError("aus")
        self._assert_blocked(self.contained)
        self.server.compare_error = None
        self.assertTrue(merge_check_state(self.task)["ok_to_merge"])

    def test_other_locks_and_override_stay(self, _wt):
        blocker = Task.objects.create(title="Blocker", project=self.project, status="IN_PROGRESS")
        TaskLink.objects.create(source_task=blocker, target_task=self.task, link_type="BLOCKS")
        state = merge_check_state(self.task)
        self.assertEqual((state["ok_to_merge"], state["requires_override"], state["allow_override"]), (False, True, True))
        self.assertEqual([b["task_key"] for b in state["blockers"]], [blocker.task_key])
        self.assertEqual(state["merged_overlaps"], [])
        blocker.delete()

        other = self._merged("Fehlt", 42, MERGE_B)
        url = f"/api/v1/ai/worker/worktree/{self.task.id}/pr/merge"
        denied = self.client.post(url, data="{}", content_type="application/json")
        self.assertEqual(denied.status_code, 409)
        self.assertIn(other.task_key, denied.json()["detail"])
        accepted = self.client.post(
            url, data=json.dumps({"override_stage3": True, "override_reason": "Bewusst geprüft und freigegeben"}),
            content_type="application/json",
        )
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.task.refresh_from_db()
        self.assertEqual(self.task.overlap_decision["last_merge_override"]["task_ids"], [str(other.id)])

    @patch("apps.ai_assistant.automation.run_in_background")
    def test_automation_merge_no_longer_halts(self, _bg, _wt):
        run = AutomationRun.objects.create(
            task=self.task, state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_reason="PR #60 ist freigegeben.",
            halt_actions=["merge", "resume", "cancel"],
        )
        res = self.client.post(
            f"/api/v1/automation/runs/{run.id}/action", data=json.dumps({"action": "merge"}), content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertEqual((run.state, run.halt_code), ("DONE", ""), run.halt_reason)
        self.assertTrue(self.server.prs[60]["merged"])

    def test_release_merge_no_longer_skips_the_task(self, _wt):
        result = merge_release(self.release)
        self.assertEqual(result["skipped"], [])
        self.assertEqual([m["pr_number"] for m in result["merged"]], [60])
