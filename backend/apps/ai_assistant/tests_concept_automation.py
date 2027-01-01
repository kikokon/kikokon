"""Phase 6.2: Automatiklauf fürs Konzept – Reihenfolge aus dem Plan, Task für Task, Halt vor jedem Merge."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import automation, concept_automation
from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun
from apps.cicd.services_forgejo import mark_pr_merged
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task, TaskLink
from apps.tasks.plan_order import concept_tasks, next_ready, waiting_for

NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


class PlanOrderTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.concept = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        self.api = ProjectThread.objects.create(project=self.project, title="API", source_concept=self.concept, position=1)
        self.ui = ProjectThread.objects.create(project=self.project, title="UI", source_concept=self.concept, position=2)

    def _task(self, title, thread, step, **extra):
        return Task.objects.create(title=title, project=self.project, thread=thread, plan_step=step, **extra)

    def test_order_follows_plan_steps(self):
        b = self._task("B", self.ui, 2)
        a = self._task("A", self.api, 1)
        c = self._task("C", self.api, 3)
        self.assertEqual([t.title for t in concept_tasks(self.concept)], ["A", "B", "C"])
        self.assertEqual(next_ready(concept_tasks(self.concept)), a)
        self.assertEqual((b.plan_step, c.plan_step), (2, 3))

    def test_task_links_move_a_blocker_in_front_of_its_plan_step(self):
        a = self._task("A", self.api, 1)
        b = self._task("B", self.api, 2)
        TaskLink.objects.create(source_task=b, target_task=a, link_type="BLOCKS")
        self.assertEqual([t.title for t in concept_tasks(self.concept)], ["B", "A"])
        self.assertEqual(waiting_for(a), [b.task_key])

    def test_blocking_thread_orders_and_blocks_all_tasks_of_the_thread(self):
        ui = self._task("Maske", self.ui, 1)
        api = self._task("Endpunkt", self.api, 2)
        self.ui.blocked_by.add(self.api)
        self.assertEqual([t.title for t in concept_tasks(self.concept)], ["Endpunkt", "Maske"])
        self.assertEqual(waiting_for(ui), [f"Thread {self.api.thread_key}"])
        self.assertEqual(next_ready(concept_tasks(self.concept)), api)
        # In main gemergt genügt: der Nachfolger ist dran, auch wenn der Task noch auf Review steht
        Task.objects.filter(id=api.id).update(status="REVIEW", forgejo_pr_merged=True)
        self.assertEqual(waiting_for(Task.objects.get(id=ui.id)), [])

    def test_a_cycle_keeps_the_plan_order(self):
        a = self._task("A", self.api, 1)
        b = self._task("B", self.api, 2)
        TaskLink.objects.create(source_task=b, target_task=a, link_type="BLOCKS")
        TaskLink.objects.create(source_task=a, target_task=b, link_type="BLOCKS")
        self.assertEqual([t.title for t in concept_tasks(self.concept)], ["A", "B"])

    def test_next_task_respects_blocking_threads(self):
        self._task("Maske", self.ui, 1)
        api = self._task("Endpunkt", self.api, 2)
        self.ui.blocked_by.add(self.api)
        url = f"/api/v1/projects/{self.project.id}/threads/{self.ui.id}/next-task"
        data = self.client.get(url).json()
        self.assertIsNone(data["task_id"])
        self.assertEqual(len(data["blocked_task_ids"]), 1)
        self.assertEqual(data["blocked_by_threads"][0]["thread_key"], self.api.thread_key)
        Task.objects.filter(id=api.id).update(status="CLOSED")
        data = self.client.get(url).json()
        self.assertEqual(data["title"], "Maske")
        self.assertEqual(data["blocked_by_threads"], [])

    def test_merged_blocker_no_longer_blocks_the_start(self):
        from apps.tasks.overlap import open_blockers

        a = self._task("A", self.api, 1, status="REVIEW")
        b = self._task("B", self.api, 2)
        TaskLink.objects.create(source_task=a, target_task=b, link_type="BLOCKS")
        self.assertEqual(open_blockers(b), [a])
        Task.objects.filter(id=a.id).update(forgejo_pr_merged=True)
        self.assertEqual(open_blockers(b), [])


@patch("apps.ai_assistant.automation.run_in_background")
@patch("apps.ai_assistant.router.run_in_background")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class ConceptAutomationTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="2.0")
        self.concept = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        self.thread = ProjectThread.objects.create(
            project=self.project, title="Umsetzung", source_concept=self.concept, position=1
        )
        self.first = self._task("Erster", 1)
        self.second = self._task("Zweiter", 2)
        TaskLink.objects.create(source_task=self.first, target_task=self.second, link_type="BLOCKS")
        self.headers = {"X-KIKokon-User": "morgan"}

    def _task(self, title, step, **extra):
        values = {"status": "TODO", "release": self.release, **extra}
        return Task.objects.create(title=title, project=self.project, thread=self.thread, plan_step=step, **values)

    def _preview(self):
        return self.client.get(f"/api/v1/automation/concepts/{self.concept.id}").json()

    def _start(self, **body):
        return self.client.post(
            f"/api/v1/automation/concepts/{self.concept.id}/start",
            data=json.dumps(body), content_type="application/json", headers=self.headers,
        )

    def _act(self, run, action):
        return self.client.post(
            f"/api/v1/automation/concept-runs/{run.id}/action",
            data=json.dumps({"action": action}), content_type="application/json", headers=self.headers,
        )

    def _run(self):
        return ConceptAutomationRun.objects.get(thread=self.concept)

    def _advance(self):
        run = self._run()
        outcome = concept_automation.advance(run.id)
        run.refresh_from_db()
        return outcome, run

    def _child_halts_before_merge(self, task):
        AutomationRun.objects.filter(task=task).update(
            state="HALTED", step="MERGE", halt_code="MERGE_READY", halt_reason="PR #12 ist freigegeben.",
            halt_actions=["merge", "resume", "cancel"],
        )
        Task.objects.filter(id=task.id).update(status="APPROVED", forgejo_pr_number=12)

    # -- Vorbereiten -------------------------------------------------------------------------

    def test_preview_shows_order_release_profile_and_checkpoints(self, _wt, _cli, _bg):
        data = self._preview()
        self.assertTrue(data["can_start"])
        self.assertEqual([(t["title"], t["state"]) for t in data["tasks"]], [("Erster", "next"), ("Zweiter", "waiting")])
        self.assertEqual(data["tasks"][1]["waiting_for"], [self.first.task_key])
        self.assertEqual(data["releases"], [
            {"id": str(self.release.id), "version": "2.0", "title": "Release", "status": "PLANNED",
             "target_branch": "main", "task_count": 2}
        ])
        self.assertTrue(data["default_profile"]["id"])
        self.assertTrue(any("PR mergen" in c for c in data["checkpoints"]))
        self.assertTrue(any("Prod" in c for c in data["checkpoints"]))
        self.assertIsNone(data["run"])
        self.assertFalse(ConceptAutomationRun.objects.exists())  # Vorbereiten startet nichts

    def test_preview_names_tasks_where_the_run_would_halt(self, _wt, _cli, _bg):
        Task.objects.filter(id=self.first.id).update(release=None)
        data = self._preview()
        self.assertEqual(data["tasks"][0]["state"], "attention")
        self.assertIn("Release", data["tasks"][0]["note"])
        self.assertTrue(any(self.first.task_key in w for w in data["warnings"]))

    def test_start_needs_a_concept_with_open_tasks(self, _wt, _cli, _bg):
        res = self.client.post(f"/api/v1/automation/concepts/{self.thread.id}/start", data="{}", content_type="application/json")
        self.assertEqual(res.status_code, 409)
        Task.objects.filter(thread=self.thread).update(status="CLOSED")
        res = self._start()
        self.assertEqual(res.status_code, 409)
        self.assertIn("erledigt", res.json()["detail"])

    # -- Ablauf ------------------------------------------------------------------------------

    def test_runs_task_by_task_and_continues_only_after_the_merge(self, _wt, _cli, bg):
        res = self._start(profile_id="worker-claude", only_profile=True)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["run"]["state"], "ACTIVE")
        self.assertEqual(self._start().status_code, 409)  # höchstens ein offener Lauf je Konzept

        outcome, run = self._advance()
        self.assertEqual((outcome, run.current_task_id), (automation.WAIT, self.first.id))
        child = AutomationRun.objects.get(task=self.first)
        self.assertEqual((child.profile_id, child.only_profile, child.triggered_by), ("worker-claude", True, "morgan"))
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        self._child_halts_before_merge(self.first)
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state, run.halt_code), (automation.STOP, "HALTED", "TASK"))
        self.assertIn(self.first.task_key, run.halt_reason)
        self.assertIn("PR #12", run.halt_reason)
        self.assertEqual(concept_automation.wake_waiting_runs(), 0)  # ohne Merge geht es nicht weiter
        self.assertFalse(AutomationRun.objects.filter(task=self.second).exists())

        # Der Mensch mergt: der Task-Lauf ist fertig und das Konzept geht von selbst weiter
        bg.reset_mock()
        self.assertTrue(mark_pr_merged(Task.objects.get(id=self.first.id)))
        self.assertEqual(AutomationRun.objects.get(task=self.first).state, "DONE")
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")
        self.assertEqual(bg.call_count, 1)

        outcome, run = self._advance()
        self.assertEqual((outcome, run.current_task_id), (automation.WAIT, self.second.id))
        self.assertEqual(AutomationRun.objects.get(task=self.second).state, "ACTIVE")

        Task.objects.filter(id=self.second.id).update(status="REVIEW", forgejo_pr_merged=True)
        AutomationRun.objects.filter(task=self.second).update(state="DONE")
        outcome, run = self._advance()
        self.assertEqual((outcome, run.state), (automation.STOP, "DONE"))
        self.assertIsNotNone(run.finished_at)
        data = self._preview()
        self.assertEqual([t["state"] for t in data["tasks"]], ["done", "done"])
        self.assertFalse(data["can_start"])

    def test_answering_the_task_halt_wakes_the_concept_run(self, _wt, _cli, bg):
        Task.objects.filter(id=self.first.id).update(release=None)
        self._start()
        self._advance()
        automation.advance(AutomationRun.objects.get(task=self.first).id)  # hält: Release fehlt
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK"))
        self.assertIn("Release", run.halt_reason)
        Task.objects.filter(id=self.first.id).update(release=self.release)
        child = AutomationRun.objects.get(task=self.first)
        res = self.client.post(
            f"/api/v1/automation/runs/{child.id}/action", data=json.dumps({"action": "resume"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertEqual(run.state, "ACTIVE")

    def test_task_waiting_on_an_unfinished_blocker_halts_and_can_be_skipped(self, _wt, _cli, _bg):
        outside = Task.objects.create(title="Fremd", project=self.project, status="IN_PROGRESS")
        TaskLink.objects.create(source_task=outside, target_task=self.first, link_type="BLOCKS")
        self._start()
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "WAITING"))
        self.assertIn(outside.task_key, run.halt_reason)
        self.assertFalse(AutomationRun.objects.exists())
        self.assertEqual(self._act(run, "skip_task").status_code, 200)
        _, run = self._advance()
        # Der zweite wartet auf den übersprungenen ersten: der Lauf sagt das und startet nichts
        self.assertEqual((run.state, run.halt_code), ("HALTED", "WAITING"))
        self.assertIn(self.first.task_key, run.halt_reason)
        self.assertEqual(run.context["skipped"], [str(self.first.id)])
        self.assertEqual(self._preview()["tasks"][0]["state"], "skipped")

    def _halt_on_task_start(self):
        ConceptAutomationRun.objects.filter(thread=self.concept).update(
            state="HALTED", halt_code="TASK_START", halt_reason="Worker-Profil „Codex CLI“ ist deaktiviert.",
            halt_actions=["resume", "skip_task", "cancel"],
        )
        return self._run()

    def _act_with_profile(self, run, action, **profile):
        return self.client.post(
            f"/api/v1/automation/concept-runs/{run.id}/action",
            data=json.dumps({"action": action, **profile}), content_type="application/json", headers=self.headers,
        )

    def test_resume_can_switch_the_worker_profile(self, _wt, _cli, _bg):
        """TW-347/Hotfix: Das Profil des Konzept-Laufs lässt sich beim Fortsetzen wechseln."""
        self._start(profile_id="worker-codex", only_profile=True)
        run = self._halt_on_task_start()
        res = self._act_with_profile(run, "resume", profile_id="worker-claude", only_profile=False)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["run"]["profile_id"], res.json()["run"]["only_profile"]), ("worker-claude", False))
        run.refresh_from_db()
        self.assertIn("Codex CLI", run.history[-2]["note"])
        self.assertIn("Claude Code CLI", run.history[-2]["note"])
        _, run = self._advance()
        child = AutomationRun.objects.get(task=self.first)
        self.assertEqual((child.profile_id, child.only_profile), ("worker-claude", False))

    def test_resume_can_switch_back_to_the_route(self, _wt, _cli, _bg):
        self._start(profile_id="worker-codex", only_profile=True)
        run = self._halt_on_task_start()
        self.assertEqual(self._act_with_profile(run, "resume", profile_id="", only_profile=True).status_code, 200)
        run.refresh_from_db()
        self.assertEqual((run.profile_id, run.only_profile), ("", False))  # ohne Profil kein „nur dieses“

    def test_resume_without_profile_keeps_the_profile(self, _wt, _cli, _bg):
        self._start(profile_id="worker-codex", only_profile=True)
        run = self._halt_on_task_start()
        self.assertEqual(self._act(run, "resume").status_code, 200)
        run.refresh_from_db()
        self.assertEqual((run.profile_id, run.only_profile), ("worker-codex", True))

    def test_unknown_profile_is_rejected_and_the_halt_stays(self, _wt, _cli, _bg):
        self._start(profile_id="worker-codex", only_profile=True)
        run = self._halt_on_task_start()
        res = self._act_with_profile(run, "resume", profile_id="gibt-es-nicht")
        self.assertEqual(res.status_code, 409)
        run.refresh_from_db()
        self.assertEqual((run.state, run.profile_id), ("HALTED", "worker-codex"))

    def test_existing_task_run_is_adopted(self, _wt, _cli, _bg):
        existing = automation.start_run(self.first, actor="morgan")
        self._start()
        _, run = self._advance()
        self.assertEqual(run.current_run_id, existing.id)
        self.assertEqual(AutomationRun.objects.filter(task=self.first).count(), 1)

    def test_cancelled_task_run_halts_the_concept_run(self, _wt, _cli, _bg):
        self._start()
        self._advance()
        child = AutomationRun.objects.get(task=self.first)
        automation.apply_action(child, "cancel", actor="morgan")
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "TASK_CANCELLED"))

    def test_cancel_leaves_the_task_run_alone(self, _wt, _cli, _bg):
        self._start()
        _, run = self._advance()
        res = self._act(run, "cancel")
        self.assertEqual(res.json()["run"]["state"], "CANCELLED")
        self.assertEqual(AutomationRun.objects.get(task=self.first).state, "ACTIVE")
        self.assertEqual(concept_automation.advance(run.id), automation.STOP)
        self.assertEqual(self._act(run, "resume").status_code, 409)
        self.assertTrue(self._preview()["can_start"])

    def test_pause_halts_the_concept_run(self, _wt, _cli, _bg):
        self._start()
        ProjectThread.objects.filter(id=self.concept.id).update(is_paused=True)
        _, run = self._advance()
        self.assertEqual((run.state, run.halt_code), ("HALTED", "PAUSED"))
        self.assertFalse(AutomationRun.objects.exists())

    def test_orphaned_concept_run_is_resumed_once(self, _wt, _cli, bg):
        self._start()
        run = self._run()
        bg.reset_mock()
        ConceptAutomationRun.objects.filter(id=run.id).update(heartbeat_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(automation.resume_orphaned_automation_runs(), 1)
        self.assertEqual(automation.resume_orphaned_automation_runs(), 0)
        self.assertEqual(bg.call_count, 1)
