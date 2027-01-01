"""TW-411: Statuskarten des Dashboards (Automatik, KI-Läufe, Warteschlange, nächste Releases)."""
from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.models import (
    AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun,
)
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task

DEV = {"HTTP_X_KIKOKON_ROLE": "DEVELOPER", "HTTP_X_KIKOKON_USER": "dana"}
URL = "/api/v1/dashboard/overview"


class DashboardOverviewTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.p1 = Project.objects.create(name="Eins", repo_path="/tmp/eins")
        self.p2 = Project.objects.create(name="Zwei", repo_path="/tmp/zwei")
        self.now = timezone.now()

    def _get(self, query=""):
        res = self.client.get(f"{URL}{query}")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _exec(self, task, status, phase="", ago=timedelta(0), duration_ms=0, started=True):
        run = AgentExecutionRun.objects.create(
            task=task, title="Worker-CLI", status=status, phase=phase, total_duration_ms=duration_ms,
        )
        created = self.now - ago
        AgentExecutionRun.objects.filter(id=run.id).update(
            created_at=created, started_at=created if started else None,
        )
        run.refresh_from_db()
        return run

    # --- Kriterium 2: Automatikläufe -------------------------------------------------------

    def test_automation_card_lists_open_runs_of_all_three_kinds_and_marks_halted(self):
        t1 = Task.objects.create(title="Task eins", project=self.p1, status="IN_PROGRESS")
        AutomationRun.objects.create(task=t1, step="IMPLEMENT")
        concept = ProjectThread.objects.create(project=self.p1, title="Konzept", thread_kind="CONCEPT")
        ConceptAutomationRun.objects.create(thread=concept, state="HALTED", halt_code="TASK", halt_reason="hält")
        release = ProjectRelease.objects.create(project=self.p1, title="R", version="1.0")
        ReleaseAutomationRun.objects.create(release=release)
        t_done = Task.objects.create(title="Fertig", project=self.p1, status="REVIEW")
        AutomationRun.objects.create(task=t_done, state="DONE")
        t_cancel = Task.objects.create(title="Abgebrochen", project=self.p1, status="TODO")
        AutomationRun.objects.create(task=t_cancel, state="CANCELLED")

        card = self._get()["automation"]
        kinds = sorted(item["kind"] for item in card["items"])
        self.assertEqual(kinds, ["CONCEPT", "RELEASE", "TASK"])
        self.assertEqual(card["total"], 3)
        by_kind = {item["kind"]: item for item in card["items"]}
        self.assertTrue(by_kind["CONCEPT"]["halted"])
        self.assertFalse(by_kind["TASK"]["halted"])
        self.assertEqual(by_kind["TASK"]["route"], f"/tasks?task={t1.id}")
        self.assertEqual(by_kind["TASK"]["step_label"], "Umsetzung")
        self.assertEqual(by_kind["RELEASE"]["route"], f"/projects?project={self.p1.id}")
        self.assertIn("created_at", by_kind["TASK"])
        self.assertEqual(card["error"], "")

    # --- Kriterium 3: KI-Läufe -----------------------------------------------------------

    def test_ai_card_shows_running_always_and_finished_only_within_24h(self):
        task = Task.objects.create(title="T", project=self.p1)
        running = self._exec(task, "PENDING", "LAEUFT", ago=timedelta(hours=30))
        answer = self._exec(task, "PENDING", "WARTET_AUF_ANTWORT", ago=timedelta(minutes=5))
        recent = self._exec(task, "SUCCESS", ago=timedelta(hours=2), duration_ms=60_000)
        warning = self._exec(task, "WARNING", ago=timedelta(hours=1), duration_ms=1000)
        failed = self._exec(task, "FAILED", ago=timedelta(hours=23), duration_ms=1000)
        self._exec(task, "SUCCESS", ago=timedelta(hours=25), duration_ms=1000)  # endete vor 25 h
        queued = self._exec(task, "PENDING", "WARTET", started=False)

        card = self._get()["ai_runs"]
        ids = [item["id"] for item in card["items"]]
        # Laufende oben (neueste zuerst), danach die übrigen, neueste zuerst
        self.assertEqual(ids, [str(answer.id), str(running.id), str(warning.id), str(recent.id), str(failed.id)])
        self.assertNotIn(str(queued.id), ids)
        first = card["items"][0]
        self.assertTrue(first["running"])
        self.assertEqual(first["phase"], "WARTET_AUF_ANTWORT")
        self.assertEqual(first["task_id"], str(task.id))
        self.assertEqual(card["items"][3]["duration_ms"], 60_000)
        self.assertGreater(card["items"][1]["duration_ms"], 29 * 3600 * 1000)

    # --- Kriterium 4: Warteschlange ------------------------------------------------------

    def test_queue_card_lists_waiting_ai_runs_and_pending_automation_tasks(self):
        waiting_task = Task.objects.create(title="Wartet auf Worker", project=self.p1)
        waiting = self._exec(waiting_task, "PENDING", "WARTET", ago=timedelta(minutes=7), started=False)
        concept = ProjectThread.objects.create(project=self.p1, title="Konzept", thread_kind="CONCEPT")
        child = ProjectThread.objects.create(project=self.p1, title="Teil", source_concept=concept)
        done = Task.objects.create(title="Schon bearbeitet", project=self.p1, thread=child, status="DONE", plan_step=1)
        current = Task.objects.create(title="In Arbeit", project=self.p1, thread=child, status="IN_PROGRESS", plan_step=2)
        pending = Task.objects.create(title="Steht aus", project=self.p1, thread=child, status="TODO", plan_step=3)
        merged = Task.objects.create(
            title="Gemergt", project=self.p1, thread=child, status="REVIEW", plan_step=4, forgejo_pr_merged=True,
        )
        crun = ConceptAutomationRun.objects.create(thread=concept, current_task=current)
        ConceptAutomationRun.objects.filter(id=crun.id).update(created_at=self.now - timedelta(minutes=30))
        release = ProjectRelease.objects.create(project=self.p1, title="R", version="2.0")
        rel_task = Task.objects.create(title="Release-Task", project=self.p1, release=release, status="TODO")
        ReleaseAutomationRun.objects.create(release=release)

        card = self._get()["queue"]
        by_task = {item["task_id"]: item for item in card["items"]}
        self.assertIn(str(waiting_task.id), by_task)
        self.assertEqual(by_task[str(waiting_task.id)]["source"], "AI_RUN")
        self.assertGreaterEqual(by_task[str(waiting_task.id)]["wait_minutes"], 7)
        self.assertEqual(by_task[str(waiting_task.id)]["id"], f"exec-{waiting.id}")
        self.assertIn(str(pending.id), by_task)
        self.assertEqual(by_task[str(pending.id)]["source"], "CONCEPT")
        self.assertGreaterEqual(by_task[str(pending.id)]["wait_minutes"], 30)
        self.assertIn(str(rel_task.id), by_task)
        self.assertEqual(by_task[str(rel_task.id)]["source"], "RELEASE")
        for gone in (done, current, merged):
            self.assertNotIn(str(gone.id), by_task)

    def test_queue_ignores_closed_automation_runs(self):
        concept = ProjectThread.objects.create(project=self.p1, title="Konzept", thread_kind="CONCEPT")
        child = ProjectThread.objects.create(project=self.p1, title="Teil", source_concept=concept)
        task = Task.objects.create(title="Steht aus", project=self.p1, thread=child, status="TODO")
        ConceptAutomationRun.objects.create(thread=concept, state="CANCELLED")
        self.assertEqual(self._get()["queue"]["items"], [])

    # --- Kriterium 5 und 6: Releases -----------------------------------------------------

    def test_release_card_shows_next_three_not_on_prod_sorted_by_date_without_date_last(self):
        mk = ProjectRelease.objects.create
        mk(project=self.p1, version="0.9", title="Prod", status="DEPLOYED_PROD", target_date=date(2026, 1, 1))
        none = mk(project=self.p1, version="9.0", title="Ohne Datum")
        late = mk(project=self.p1, version="3.0", title="Spät", target_date=date(2027, 3, 1), target_date_kind="SOFT")
        early = mk(project=self.p1, version="1.0", title="Früh", target_date=date(2027, 1, 1), status="DEPLOYED_TEST")

        card = self._get()["releases"]
        self.assertEqual([r["version"] for r in card["items"]], ["1.0", "3.0", "9.0"])
        self.assertEqual(card["total"], 3)
        self.assertEqual(card["items"][1]["target_date_kind"], "SOFT")
        self.assertEqual(card["items"][0]["status"], "DEPLOYED_TEST")
        self.assertIsNone(card["items"][2]["target_date"])
        mk(project=self.p1, version="0.5", title="Noch früher", target_date=date(2026, 12, 30))
        card = self._get()["releases"]
        self.assertEqual([r["version"] for r in card["items"]], ["0.5", "1.0", "3.0"])
        self.assertEqual(card["total"], 4)
        self.assertNotIn(str(none.id), [r["id"] for r in card["items"]])
        self.assertTrue(late and early)

    def test_release_progress_counts_review_and_later_without_wont_do(self):
        release = ProjectRelease.objects.create(project=self.p1, version="1.0", title="R")
        for status in ("REVIEW", "DONE", "IN_PROGRESS", "WONT_DO"):
            Task.objects.create(title=status, project=self.p1, release=release, status=status)
        empty = ProjectRelease.objects.create(project=self.p1, version="2.0", title="Leer")

        items = {r["id"]: r for r in self._get()["releases"]["items"]}
        self.assertEqual(
            (items[str(release.id)]["done_tasks"], items[str(release.id)]["total_tasks"],
             items[str(release.id)]["progress_percent"]),
            (2, 3, 67),
        )
        self.assertEqual(items[str(empty.id)]["total_tasks"], 0)
        self.assertIsNone(items[str(empty.id)]["progress_percent"])
        self.assertEqual(items[str(release.id)]["route"], f"/projects?project={self.p1.id}")

    # --- Kriterium 1: Projektfilter ------------------------------------------------------

    def test_project_filter_applies_to_all_four_cards(self):
        t1 = Task.objects.create(title="Eins", project=self.p1)
        t2 = Task.objects.create(title="Zwei", project=self.p2)
        AutomationRun.objects.create(task=t1)
        AutomationRun.objects.create(task=t2)
        self._exec(t1, "SUCCESS", ago=timedelta(hours=1))
        self._exec(t2, "PENDING", "LAEUFT")
        self._exec(t1, "PENDING", "WARTET", started=False)
        self._exec(t2, "PENDING", "WARTET", started=False)
        r1 = ProjectRelease.objects.create(project=self.p1, version="1.0", title="R1")
        r2 = ProjectRelease.objects.create(project=self.p2, version="1.0", title="R2")

        all_data = self._get()
        self.assertEqual(all_data["automation"]["total"], 2)
        self.assertEqual(all_data["ai_runs"]["total"], 2)
        self.assertEqual(all_data["queue"]["total"], 2)
        self.assertEqual(all_data["releases"]["total"], 2)

        one = self._get(f"?project_id={self.p1.id}")
        self.assertEqual([i["route"] for i in one["automation"]["items"]], [f"/tasks?task={t1.id}"])
        self.assertEqual([i["task_id"] for i in one["ai_runs"]["items"]], [str(t1.id)])
        self.assertEqual([i["task_id"] for i in one["queue"]["items"]], [str(t1.id)])
        self.assertEqual([i["id"] for i in one["releases"]["items"]], [str(r1.id)])
        self.assertNotIn(str(r2.id), [i["id"] for i in one["releases"]["items"]])

    # --- Grenzen, leere Karten und Fehler ------------------------------------------------

    def test_each_card_is_capped_at_ten_entries(self):
        for i in range(12):
            task = Task.objects.create(title=f"T{i}", project=self.p1)
            AutomationRun.objects.create(task=task)
            self._exec(task, "SUCCESS", ago=timedelta(minutes=i))
            self._exec(task, "PENDING", "WARTET", started=False)
        data = self._get()
        for key in ("automation", "ai_runs", "queue"):
            self.assertEqual(len(data[key]["items"]), 10, key)
            self.assertEqual(data[key]["total"], 12, key)

    def test_empty_cards_return_empty_lists(self):
        data = self._get()
        for key in ("automation", "ai_runs", "queue", "releases"):
            self.assertEqual(data[key], {"items": [], "total": 0, "error": ""})

    def test_failure_in_one_card_keeps_the_others(self):
        ProjectRelease.objects.create(project=self.p1, version="1.0", title="R")
        with patch("apps.ai_assistant.dashboard_overview.automation_card", side_effect=RuntimeError("kaputt")):
            data = self._get()
        self.assertEqual(data["automation"]["items"], [])
        self.assertTrue(data["automation"]["error"])
        self.assertEqual(data["releases"]["total"], 1)
        self.assertEqual(data["releases"]["error"], "")
