import json
from unittest.mock import patch

from django.test import TestCase, TransactionTestCase

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink
from apps.tasks.overlap import find_merged_overlaps, find_overlaps, parse_surface, store_analysis_result

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


def _surface(files, symbols=()):
    return {"status": "DONE", "files": list(files), "symbols": list(symbols)}


class OverlapApplicationScopeTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/repos/main")
        self.other_project = Project.objects.create(name="Q")
        self.main = Application.objects.create(name="Main", repo_path="/repos/main")
        self.other = Application.objects.create(name="Other", repo_path="/repos/other")
        ProjectApplication.objects.create(project=self.project, application=self.main, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=self.other)
        ProjectApplication.objects.create(project=self.other_project, application=self.main, is_primary=True)

    def _task(self, **fields):
        return Task.objects.create(title="Task", touch_surface=_surface(["backend/router.py"]), **fields)

    def _assert_scope(self, task, matching, foreign):
        for contexts, expected in ((matching, True), (foreign, False)):
            for context in contexts:
                candidate = self._task(status="IN_PROGRESS", **context)
                with self.subTest(context=context, expected=expected, merged=False):
                    active_ids = [o["task_id"] for o in find_overlaps(task, with_worktrees=False)]
                    self.assertEqual(active_ids.count(str(candidate.id)), int(expected))
                candidate.status = "REVIEW"
                candidate.forgejo_pr_merged = True
                candidate.save()
                with self.subTest(context=context, expected=expected, merged=True):
                    merged_ids = [o["task_id"] for o in find_merged_overlaps(task)]
                    self.assertEqual(merged_ids.count(str(candidate.id)), int(expected))

    def test_explicit_primary_application_matches_legacy_and_projectless_tasks(self):
        task = self._task(project=self.project, application=self.main)
        self._assert_scope(task, [
            {"project": self.project, "application": self.main},
            {"project": self.project},
            {"project": self.other_project},
            {"application": self.main},
        ], [
            {"project": self.project, "application": self.other},
            {"application": self.other},
        ])

    def test_legacy_task_uses_primary_application(self):
        task = self._task(project=self.project)
        self._assert_scope(task, [
            {"project": self.project, "application": self.main},
            {"application": self.main},
        ], [{"project": self.project, "application": self.other}])

    def test_projectless_task_uses_its_application(self):
        task = self._task(application=self.other)
        self._assert_scope(task, [
            {"project": self.project, "application": self.other},
            {"application": self.other},
        ], [
            {"project": self.project},
            {"application": self.main},
        ])

    def test_project_without_primary_application_keeps_legacy_scope(self):
        legacy = Project.objects.create(name="Legacy", repo_path="/repos/legacy")
        task = self._task(project=legacy)
        self._assert_scope(task, [{"project": legacy}], [
            {"project": legacy, "application": self.other},
            {"project": self.project},
        ])

    def test_task_without_project_or_application_has_no_scope(self):
        self._assert_scope(self._task(), [], [{}, {"application": self.other}])

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
    def test_parallel_decision_works_across_projects_with_same_application(self, _wt):
        task = self._task(project=self.project, application=self.main)
        other = self._task(project=self.other_project, status="IN_PROGRESS")
        res = self.client.post(
            f"/api/v1/tasks/{task.id}/overlap/decision",
            data=json.dumps({"action": "PARALLEL", "task_ids": [str(other.id)], "reason": "Andere Methoden der Datei"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["unresolved_task_ids"], [])
        task.refresh_from_db()
        task.status = "IN_PROGRESS"
        task.save()
        other.status = "TODO"
        other.save()
        state = self.client.get(f"/api/v1/tasks/{other.id}/overlap").json()
        self.assertEqual([o["task_id"] for o in state["overlaps"]], [str(task.id)])
        self.assertEqual(state["unresolved_task_ids"], [])


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class OverlapTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.running = Task.objects.create(
            title="Filter reparieren",
            project=self.project,
            status="IN_PROGRESS",
            touch_surface=_surface(["backend/apps/tasks/router.py"], ["backend/apps/tasks/router.py::update_task"]),
        )
        release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(title="Statuswechsel prüfen", project=self.project, status="TODO", release=release)

    def _move(self, task=None):
        t = task or self.task
        return self.client.put(f"/api/v1/tasks/{t.id}", data=json.dumps({"status": "IN_PROGRESS"}), content_type="application/json")

    def _decide(self, **body):
        return self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/decision", data=json.dumps(body), content_type="application/json")

    def test_shared_doc_file_is_only_a_hint(self, _wt):
        """Zwei Tasks teilen nur die README: kein Hindernis, aber sichtbar (TH-29, A18)."""
        self.running.touch_surface = _surface(["README.md", "backend/apps/tasks/router.py"])
        self.running.save()
        self.task.touch_surface = _surface(["README.md", "docs/setup.MD", "frontend/src/App.tsx"])
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertEqual(state["overlaps"], [])
        self.assertEqual(state["unresolved_task_ids"], [])
        self.assertTrue(state["can_start"])
        self.assertEqual([h["task_id"] for h in state["doc_hints"]], [str(self.running.id)])
        self.assertEqual(state["doc_hints"][0]["files"], ["README.md"])
        self.assertEqual(self._move().status_code, 200)

    def test_doc_file_plus_code_file_still_blocks(self, _wt):
        self.running.touch_surface = _surface(["README.md", "backend/apps/tasks/router.py"])
        self.running.save()
        self.task.touch_surface = _surface(["README.md", "backend/apps/tasks/router.py"])
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertEqual(state["doc_hints"], [])
        self.assertEqual(state["overlaps"][0]["files"], ["README.md", "backend/apps/tasks/router.py"])
        self.assertEqual(state["overlaps"][0]["doc_files"], ["README.md"])
        self.assertEqual(self._move().status_code, 409)

    def test_doc_patterns_are_configurable(self, _wt):
        self.running.touch_surface = _surface(["README.md"])
        self.running.save()
        self.task.touch_surface = _surface(["README.md"])
        self.task.save()
        cfg = SystemSettings.get_solo()
        cfg.overlap_doc_file_patterns = ""
        cfg.save()
        self.assertEqual(self._move().status_code, 409)
        cfg.overlap_doc_file_patterns = "docs/*, *.md"
        cfg.save()
        self.assertEqual(self._move().status_code, 200)

    def test_parse_surface_reads_last_json_block(self, _wt):
        text = 'Analyse…\n```json\n{"files": ["./a.py", "a.py", "b\\\\c.ts"], "symbols": ["a.py::f"], "note": "x"}\n```'
        self.assertEqual(parse_surface(text), {"files": ["a.py", "b/c.ts"], "symbols": ["a.py::f"], "note": "x"})
        self.assertIsNone(parse_surface("keine Liste"))

    def test_move_requires_analysis_first(self, _wt):
        """Ohne den automatischen Start (Phase 5.1) bleibt es bei der Meldung."""
        s = SystemSettings.get_solo()
        s.overlap_auto_start_enabled = False
        s.save()
        res = self._move()
        self.assertEqual(res.status_code, 409)
        self.assertIn("Überschneidungsprüfung", res.json()["detail"])

    def test_projects_without_repo_are_not_checked(self, _wt):
        project = Project.objects.create(name="Q")
        release = ProjectRelease.objects.create(project=project, title="Release", version="1")
        other = Task.objects.create(title="Ohne Repo", project=project, release=release)
        self.assertEqual(self._move(other).status_code, 200)

    def test_check_can_be_switched_off(self, _wt):
        s = SystemSettings.get_solo()
        s.overlap_check_enabled = False
        s.save()
        self.assertEqual(self._move().status_code, 200)

    def test_no_overlap_allows_start(self, _wt):
        self.task.touch_surface = _surface(["frontend/src/pages/SettingsPage.tsx"])
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertTrue(state["can_start"])
        self.assertEqual(self._move().status_code, 200)

    def test_overlap_blocks_until_decided_parallel(self, _wt):
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"], ["backend/apps/tasks/router.py::update_task()"])
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertFalse(state["can_start"])
        self.assertEqual(state["overlaps"][0]["task_key"], self.running.task_key)
        self.assertEqual(state["overlaps"][0]["symbols"], ["backend/apps/tasks/router.py::update_task"])
        self.assertEqual(self._move().status_code, 409)

        self.assertEqual(self._decide(action="PARALLEL", task_ids=[str(self.running.id)], reason="kurz").status_code, 400)
        res = self._decide(action="PARALLEL", task_ids=[str(self.running.id)], reason="Andere Methode, abgestimmt mit Team")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["can_start"])
        self.assertTrue(TaskLink.objects.filter(source_task=self.task, target_task=self.running, link_type="RELATES_TO").exists())
        self.assertEqual(self._move().status_code, 200)

    def test_parallel_can_be_disallowed(self, _wt):
        s = SystemSettings.get_solo()
        s.overlap_allow_parallel = False
        s.save()
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"])
        self.task.save()
        res = self._decide(action="PARALLEL", task_ids=[str(self.running.id)], reason="Bitte trotzdem parallel")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self._decide(action="SKIP", reason="ohne Prüfung bitte").status_code, 400)

    def test_sequential_waits_for_other_task(self, _wt):
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"])
        self.task.save()
        res = self._decide(action="SEQUENTIAL", task_ids=[str(self.running.id)])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["blockers"][0]["task_id"], str(self.running.id))
        res = self._move()
        self.assertEqual(res.status_code, 409)
        self.assertIn("wartet auf", res.json()["detail"])
        # Freigegeben (PR offen) reicht nicht – erst wenn der andere Task in main ist
        self.running.status = "APPROVED"
        self.running.save()
        self.assertEqual(self._move().status_code, 409)
        self.running.status = "CLOSED"
        self.running.save()
        self.assertEqual(self._move().status_code, 200)

    def test_deciding_one_overlap_keeps_another_found_only_in_the_worktree(self, wt):
        worktree_only = Task.objects.create(title="Worktree-Konflikt", project=self.project, status="IN_PROGRESS")
        planned_file = "backend/apps/tasks/router.py"
        worktree_file = "frontend/src/App.tsx"
        self.task.touch_surface = _surface([planned_file, worktree_file])
        self.task.save()
        wt.side_effect = lambda task, **_: (
            {"exists": True, "changed_files": [worktree_file]} if task == worktree_only else NO_WORKTREE
        )

        res = self._decide(action="SEQUENTIAL", task_ids=[str(self.running.id)])

        self.assertEqual(res.status_code, 200, res.content)
        state = res.json()
        self.assertEqual(state["unresolved_task_ids"], [str(worktree_only.id)])
        self.assertFalse(state["can_start"])

    def test_individual_decisions_keep_earlier_parallel_approval_after_history_rotates(self, _wt):
        other = Task.objects.create(title="Weiterer Konflikt", project=self.project, status="IN_PROGRESS")
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"])
        self.task.overlap_decision = {
            "history": [{"action": "PARALLEL", "task_ids": [str(self.running.id)]}] + [{"action": "SEQUENTIAL"}] * 19,
        }
        self.task.save()

        res = self._decide(action="SEQUENTIAL", task_ids=[str(other.id)])

        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["unresolved_task_ids"], [])
        self.task.refresh_from_db()
        self.assertEqual(len(self.task.overlap_decision["history"]), 20)
        self.assertEqual(self.task.overlap_decision["parallel_task_ids"], [str(self.running.id)])

    def test_combine_moves_requirements_into_other_task(self, _wt):
        self.task.description = "Statuswechsel nur mit Prüfung"
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"])
        self.task.save()
        res = self._decide(action="COMBINE", task_ids=[str(self.running.id)])
        self.assertEqual(res.status_code, 200)
        self.task.refresh_from_db()
        self.running.refresh_from_db()
        self.assertEqual(self.task.status, "WONT_DO")
        self.assertIn("Statuswechsel nur mit Prüfung", self.running.description)
        self.assertEqual(self.task.overlap_decision["action"], "COMBINE")

    def test_actual_worktree_changes_count_as_overlap(self, wt):
        self.running.touch_surface = {}
        self.running.save()
        wt.return_value = {"supported": True, "exists": True, "changed_files": ["backend/apps/tasks/router.py"]}
        self.task.touch_surface = _surface(["backend/apps/tasks/router.py"])
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertEqual(state["overlaps"][0]["source"], "Worktree")

    @patch("apps.ai_assistant.router.run_in_background")
    def test_analysis_runs_in_background_and_stores_result(self, bg, _wt):
        res = self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["surface"]["status"], "RUNNING")
        run = AgentExecutionRun.objects.get(task=self.task)
        self.assertEqual(run.status, "PENDING")
        args = bg.call_args[0]
        self.assertEqual(args[-2], "touch_surface")
        self.assertTrue(args[8])  # isolierter Worktree, nicht im Haupt-Repo
        # zweiter Start, solange der Lauf noch wartet -> 409
        self.assertEqual(self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze").status_code, 409)

        store_analysis_result(self.task, {"success": True, "output": '```json\n{"files": ["x.py"], "symbols": []}\n```'})
        self.task.refresh_from_db()
        self.assertEqual(self.task.touch_surface["status"], "DONE")
        self.assertEqual(self.task.touch_surface["files"], ["x.py"])

    def test_orphaned_analysis_is_marked_failed(self, _wt):
        run = AgentExecutionRun.objects.create(title="a", status="FAILED", model_name="m", skill_used="none", summary="Timeout")
        self.task.touch_surface = {"status": "RUNNING", "run_id": str(run.id)}
        self.task.save()
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertEqual(state["surface"]["status"], "FAILED")
        self.assertTrue(state["needs_analysis"])


QUOTA_OUTPUT = (
    "error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 59h36m59s.\n"
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached.","error_code":429}'
)


@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class OverlapModelChoiceTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Statuswechsel prüfen", project=self.project, status="TODO")

    def _analyze(self, query=""):
        return self.client.post(f"/api/v1/tasks/{self.task.id}/overlap/analyze{query}")

    def _surface(self):
        self.task.refresh_from_db()
        return self.task.touch_surface

    def test_without_profile_uses_analysis_route_claude(self, _wt, bg):
        res = self._analyze()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(bg.call_args[0][3], "worker-claude")  # cli-Argument des Hintergrundlaufs
        self.assertEqual(res.json()["surface"]["profile_id"], "worker-claude")

    def test_route_from_settings_and_explicit_profile(self, _wt, bg):
        s = SystemSettings.get_solo()
        s.ai_worker_routes = {**s.ai_worker_routes, "ANALYSIS": "worker-gemini"}
        s.save()
        self._analyze()
        self.assertEqual(bg.call_args[0][3], "worker-gemini")
        AgentExecutionRun.objects.all().update(status="FAILED")
        self._analyze("?profile=worker-codex")
        self.assertEqual(bg.call_args[0][3], "worker-codex")
        AgentExecutionRun.objects.all().update(status="FAILED")
        self._analyze("?cli=agy")  # älterer Aufruf mit Adapter
        self.assertEqual(bg.call_args[0][3], "worker-agy")

    def test_disabled_or_unknown_profile_is_rejected(self, _wt, bg):
        s = SystemSettings.get_solo()
        s.ai_worker_profiles = [dict(p, enabled=(p["id"] != "worker-gemini")) for p in s.ai_worker_profiles]
        s.save()
        self.assertEqual(self._analyze("?profile=worker-gemini").status_code, 400)
        self.assertEqual(self._analyze("?profile=gibtsnicht").status_code, 400)
        bg.assert_not_called()

    def test_quota_error_without_fallback_shows_reason(self, _wt, bg):
        s = SystemSettings.get_solo()
        s.overlap_quota_fallback_enabled = False
        s.save()
        self._analyze("?profile=worker-agy")
        # So meldet der Worker heute: success=False, Fehlertext nur in output, error leer
        store_analysis_result(self.task, {"success": False, "output": QUOTA_OUTPUT, "error": None})
        surface = self._surface()
        self.assertEqual(surface["status"], "FAILED")
        self.assertIn("Kontingent von Google Antigravity CLI erschöpft (Reset in 59h36m59s)", surface["error"])
        self.assertIn("anderes Modell", surface["error"])

    def test_other_failure_shows_cli_output(self, _wt, bg):
        self._analyze()
        store_analysis_result(self.task, {"success": False, "output": "claude: command not found", "error": None})
        surface = self._surface()
        self.assertEqual(surface["status"], "FAILED")
        self.assertEqual(surface["error"], "Claude Code CLI: claude: command not found")
        self.assertEqual(bg.call_count, 1)  # kein Kontingent-Fehler → kein zweiter Versuch

    def test_quota_error_retries_once_with_next_profile(self, _wt, bg):
        self._analyze("?profile=worker-agy")
        AgentExecutionRun.objects.all().update(status="FAILED")
        store_analysis_result(self.task, {"success": False, "output": QUOTA_OUTPUT})
        surface = self._surface()
        self.assertEqual(surface["status"], "RUNNING")
        self.assertEqual(surface["profile_id"], "worker-claude")  # Route bevorzugt
        self.assertIn("neuer Versuch mit Claude Code CLI", surface["info"])
        self.assertEqual(bg.call_count, 2)
        # zweiter Kontingent-Fehler → kein weiterer Versuch, echter Fehler bleibt stehen
        AgentExecutionRun.objects.all().update(status="FAILED")
        store_analysis_result(self.task, {"success": False, "error": "429 rate limit, resets at 5pm"})
        surface = self._surface()
        self.assertEqual(surface["status"], "FAILED")
        self.assertIn("Kontingent von Claude Code CLI erschöpft (Reset um 5pm)", surface["error"])
        self.assertEqual(bg.call_count, 2)
        self.assertEqual(surface["tried_profiles"], ["worker-agy", "worker-claude"])

    def test_fixed_profile_pauses_instead_of_switching(self, _wt, bg):
        self.assertEqual(self._analyze("?profile=worker-agy&fixed=true").status_code, 200)
        self.assertTrue(self._surface()["fixed_profile"])
        AgentExecutionRun.objects.all().update(status="FAILED")
        store_analysis_result(self.task, {"success": False, "output": QUOTA_OUTPUT})
        surface = self._surface()
        # Kein zweiter Lauf mit einer anderen CLI, obwohl die Ausweichregel eingeschaltet ist
        self.assertEqual(bg.call_count, 1)
        self.assertEqual(surface["status"], "FAILED")
        self.assertEqual(surface["profile_id"], "worker-agy")
        self.assertTrue(surface["quota_pause"])
        self.assertIn("Kontingentpause", surface["error"])
        self.assertIn("Reset in 59h36m59s", surface["error"])
        self.assertNotIn("anderes Modell", surface["error"])
        state = self.client.get(f"/api/v1/tasks/{self.task.id}/overlap").json()
        self.assertTrue(state["surface"]["quota_pause"])
        self.assertTrue(state["surface"]["fixed_profile"])

    def test_retry_after_pause_uses_the_same_profile(self, _wt, bg):
        self._analyze("?profile=worker-agy&fixed=true")
        AgentExecutionRun.objects.all().update(status="FAILED")
        store_analysis_result(self.task, {"success": False, "output": QUOTA_OUTPUT})
        self.assertEqual(self._analyze("?profile=worker-agy&fixed=true").status_code, 200)
        self.assertEqual(bg.call_count, 2)
        self.assertEqual(bg.call_args[0][3], "worker-agy")
        surface = self._surface()
        self.assertEqual(surface["status"], "RUNNING")
        self.assertFalse(surface.get("quota_pause"))

    def test_fixed_profile_other_failure_is_no_pause(self, _wt, bg):
        self._analyze("?profile=worker-agy&fixed=true")
        store_analysis_result(self.task, {"success": False, "output": "agy: command not found"})
        surface = self._surface()
        self.assertEqual(surface["status"], "FAILED")
        self.assertFalse(surface["quota_pause"])

    def test_without_fixed_profile_the_fallback_still_applies(self, _wt, bg):
        self._analyze("?profile=worker-agy")
        self.assertFalse(self._surface()["fixed_profile"])
        AgentExecutionRun.objects.all().update(status="FAILED")
        store_analysis_result(self.task, {"success": False, "output": QUOTA_OUTPUT})
        self.assertEqual(bg.call_count, 2)
        self.assertEqual(self._surface()["status"], "RUNNING")


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class OverlapDecisionAtomicTests(TestCase):
    """TW-256: Entscheidungen speichern Verknüpfungen und Historie gemeinsam und verlieren nichts."""

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/repos/main")
        surface = _surface(["backend/apps/tasks/router.py"])
        self.task = Task.objects.create(title="Neu", project=self.project, status="TODO", touch_surface=surface)
        self.first = Task.objects.create(title="Erster", project=self.project, status="IN_PROGRESS", touch_surface=surface)
        self.second = Task.objects.create(title="Zweiter", project=self.project, status="IN_PROGRESS", touch_surface=surface)

    def test_interleaved_requests_keep_both_history_entries(self, _wt):
        from apps.tasks.overlap import decide

        # Zwei Requests haben den Task geladen, bevor einer von beiden gespeichert hat.
        request_a = Task.objects.get(pk=self.task.pk)
        request_b = Task.objects.get(pk=self.task.pk)
        decide(request_a, "SEQUENTIAL", [str(self.first.id)], "", actor="po-a")
        decide(request_b, "PARALLEL", [str(self.second.id)], "Andere Methode, abgestimmt", actor="po-b")

        stored = Task.objects.get(pk=self.task.pk).overlap_decision
        self.assertEqual([e["by"] for e in stored["history"]], ["po-a", "po-b"])
        self.assertEqual(stored["action"], "PARALLEL")
        self.assertEqual(stored["parallel_task_ids"], [str(self.second.id)])
        self.assertEqual(request_b.overlap_decision, stored)
        self.assertTrue(TaskLink.objects.filter(source_task=self.first, target_task=self.task, link_type="BLOCKS").exists())
        self.assertTrue(TaskLink.objects.filter(source_task=self.task, target_task=self.second, link_type="RELATES_TO").exists())

    def test_failed_history_save_rolls_back_links(self, _wt):
        from apps.tasks.overlap import decide

        with patch.object(Task, "save", side_effect=RuntimeError("DB weg")):
            with self.assertRaises(RuntimeError):
                decide(self.task, "SEQUENTIAL", [str(self.first.id)], "", actor="po")
        self.assertFalse(TaskLink.objects.filter(target_task=self.task).exists())
        self.assertEqual(Task.objects.get(pk=self.task.pk).overlap_decision or {}, {})


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class OverlapDecisionConcurrencyTests(TransactionTestCase):
    """TW-256: Zwei echte, gleichzeitige Entscheidungen für denselben Task (eigene Threads/Verbindungen)."""

    def test_concurrent_decisions_are_serialized(self, _wt):
        import threading
        import time

        from django.db import OperationalError, connection

        from apps.tasks import overlap

        project = Project.objects.create(name="P", repo_path="/repos/main")
        surface = _surface(["backend/apps/tasks/router.py"])
        task = Task.objects.create(title="Neu", project=project, status="TODO", touch_surface=surface)
        others = [
            Task.objects.create(title=f"Lauf {i}", project=project, status="IN_PROGRESS", touch_surface=surface)
            for i in range(2)
        ]
        barrier = threading.Barrier(2)
        errors = []
        original_lock = overlap._lock_task

        first_attempt = threading.local()

        def lock_after_barrier(task_id):
            if not getattr(first_attempt, "done", False):
                first_attempt.done = True
                barrier.wait(timeout=5)  # beide Requests starten ihre Transaktion gleichzeitig
            return original_lock(task_id)

        def run(index):
            # Beide Requests laden den Task, bevor einer von beiden gespeichert hat.
            stale = Task.objects.get(pk=task.pk)
            try:
                # Die In-Memory-Test-DB (SQLite, shared cache) wartet nicht wie die Datei-DB auf den
                # busy_timeout, sondern meldet sofort „table is locked“. Das Warten wird hier mit
                # Wiederholungen nachgebildet; die Transaktion ist dann schon zurückgerollt.
                for _attempt in range(200):
                    try:
                        overlap.decide(stale, "SEQUENTIAL", [str(others[index].id)], "", actor=f"po-{index}")
                        break
                    except OperationalError as exc:
                        if "locked" not in str(exc):
                            raise
                        time.sleep(0.01)
                else:
                    raise AssertionError("Sperre wurde nie frei")
            except Exception as exc:  # pragma: no cover - nur zur Diagnose
                errors.append(exc)
            finally:
                connection.close()

        # overlap_state() liest nach dem Commit nur noch; im Test weggelassen, damit ein
        # „locked“ dort keinen Wiederholungsversuch einer bereits gespeicherten Entscheidung auslöst.
        with patch.object(overlap, "_lock_task", side_effect=lock_after_barrier), \
                patch.object(overlap, "overlap_state", return_value={}):
            threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)

        self.assertEqual(errors, [])
        history = Task.objects.get(pk=task.pk).overlap_decision["history"]
        self.assertEqual(sorted(e["by"] for e in history), ["po-0", "po-1"])
        self.assertEqual(TaskLink.objects.filter(target_task=task, link_type="BLOCKS").count(), 2)
