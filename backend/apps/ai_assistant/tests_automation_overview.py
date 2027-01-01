"""TW-496: zentrale Übersicht aller Automatikläufe (Task, Konzept, Release) und der Warteschlange."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.models import (
    AgentExecutionRun, AutomationRun, ConceptAutomationRun, ReleaseAutomationRun,
)
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task

ADMIN = {"HTTP_X_KIKOKON_ROLE": "ADMIN", "HTTP_X_KIKOKON_USER": "alex"}
DEV = {"HTTP_X_KIKOKON_ROLE": "DEVELOPER", "HTTP_X_KIKOKON_USER": "dana"}
URL = "/api/v1/automation/overview"


@patch("apps.ai_assistant.automation.resume_orphaned_automation_runs", return_value=0)
@patch("apps.ai_assistant.automation.run_in_background")
class AutomationOverviewTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.p1 = Project.objects.create(name="Eins", repo_path="/tmp/eins")
        self.p2 = Project.objects.create(name="Zwei", repo_path="/tmp/zwei")
        now = timezone.now()
        # Task-Lauf (läuft, frischer Heartbeat) mit wartendem KI-Lauf
        self.task1 = Task.objects.create(title="Task eins", project=self.p1, status="IN_PROGRESS")
        self.waiting_exec = AgentExecutionRun.objects.create(
            task=self.task1, title="Worker-CLI", status="PENDING", phase="WARTET", triggered_by="dana",
        )
        self.task_run = AutomationRun.objects.create(
            task=self.task1, step="EVALUATE", triggered_by="dana", heartbeat_at=now,
            execution_run=self.waiting_exec, profile_id="claude",
        )
        # Konzept-Lauf (hält an) in Projekt zwei
        self.concept = ProjectThread.objects.create(project=self.p2, title="Konzept", thread_kind="CONCEPT")
        self.concept_run = ConceptAutomationRun.objects.create(
            thread=self.concept, state="HALTED", halt_code="TASK", halt_reason="Task hält",
            halt_actions=["resume", "skip_task", "cancel"], triggered_by="alex",
        )
        # Release-Lauf (aktiv, aber Heartbeat veraltet = hängt)
        self.release = ProjectRelease.objects.create(project=self.p1, title="R", version="1.0")
        self.release_run = ReleaseAutomationRun.objects.create(
            release=self.release, triggered_by="alex", heartbeat_at=now - timedelta(hours=1),
        )
        # Abgeschlossener Task-Lauf erscheint nur ohne Standardfilter
        self.task2 = Task.objects.create(title="Task zwei", project=self.p2, status="REVIEW")
        AutomationRun.objects.create(task=self.task2, state="DONE", triggered_by="dana")

    def _get(self, query="", headers=DEV):
        res = self.client.get(f"{URL}{query}", role=headers["HTTP_X_KIKOKON_ROLE"])
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _post(self, path, body=None, headers=ADMIN):
        return self.client.post(
            path, data=json.dumps(body or {}), content_type="application/json", **headers,
        )

    def test_lists_open_runs_of_all_three_kinds_with_state_and_links(self, _bg, _resume):
        data = self._get()
        by_kind = {item["kind"]: item for item in data["items"]}
        self.assertEqual(set(by_kind), {"TASK", "CONCEPT", "RELEASE"})
        self.assertEqual(data["total"], 3)
        self.assertEqual(by_kind["TASK"]["display_state"], "WAITING")
        self.assertEqual(by_kind["TASK"]["execution_run_id"], str(self.waiting_exec.id))
        self.assertEqual(by_kind["TASK"]["route"], f"/tasks?task={self.task1.id}")
        self.assertEqual(by_kind["CONCEPT"]["display_state"], "HALTED")
        self.assertEqual(by_kind["CONCEPT"]["route"], f"/projects?project={self.p2.id}&thread={self.concept.id}")
        self.assertEqual(by_kind["RELEASE"]["display_state"], "RUNNING")
        self.assertTrue(by_kind["RELEASE"]["stale"])
        self.assertFalse(by_kind["TASK"]["stale"])
        self.assertEqual(by_kind["RELEASE"]["route"], f"/projects?project={self.p1.id}")
        self.assertEqual(by_kind["RELEASE"]["project_name"], "Eins")
        self.assertEqual(data["counts"], {"RUNNING": 1, "WAITING": 1, "HALTED": 1, "PAUSED": 0})

    def test_non_admin_sees_all_runs_but_may_not_act(self, _bg, _resume):
        # Abweichung TW-496: KIKokon kennt keine Projektmitglieder – alle sehen alle Läufe.
        data = self._get(headers=DEV)
        self.assertEqual(data["total"], 3)
        self.assertFalse(data["can_act"])
        self.assertTrue(self._get(headers=ADMIN)["can_act"])
        res = self._post(f"{URL}/CONCEPT/{self.concept_run.id}/action", {"action": "cancel"}, headers=DEV)
        self.assertEqual(res.status_code, 403)
        self.concept_run.refresh_from_db()
        self.assertEqual(self.concept_run.state, "HALTED")

    def test_filters_by_state_kind_project_and_user(self, _bg, _resume):
        self.assertEqual(self._get("?state=ALL")["total"], 4)
        self.assertEqual([i["kind"] for i in self._get("?state=DONE")["items"]], ["TASK"])
        self.assertEqual([i["kind"] for i in self._get("?state=HALTED")["items"]], ["CONCEPT"])
        self.assertEqual([i["kind"] for i in self._get("?state=WAITING")["items"]], ["TASK"])
        self.assertEqual([i["kind"] for i in self._get("?kind=RELEASE")["items"]], ["RELEASE"])
        self.assertEqual({i["kind"] for i in self._get(f"?project_id={self.p1.id}")["items"]}, {"TASK", "RELEASE"})
        self.assertEqual({i["kind"] for i in self._get("?triggered_by=alex")["items"]}, {"CONCEPT", "RELEASE"})
        res = self.client.get(f"{URL}?state=KAPUTT")
        self.assertEqual(res.status_code, 422)

    def test_paging_instead_of_fixed_limit(self, _bg, _resume):
        for i in range(5):
            task = Task.objects.create(title=f"Alt {i}", project=self.p1, status="REVIEW")
            AutomationRun.objects.create(task=task, state="CANCELLED")
        first = self._get("?state=ALL&limit=4&offset=0")
        second = self._get("?state=ALL&limit=4&offset=4")
        third = self._get("?state=ALL&limit=4&offset=8")
        self.assertEqual((first["total"], len(first["items"]), len(second["items"]), len(third["items"])), (9, 4, 4, 1))
        ids = [i["id"] for i in first["items"] + second["items"] + third["items"]]
        self.assertEqual(len(set(ids)), 9)

    def test_load_grouped_by_profile_and_user(self, _bg, _resume):
        load = self._get()["load"]
        users = {row["key"]: row["total"] for row in load["by_user"]}
        self.assertEqual(users, {"dana": 1, "alex": 2})
        profiles = {row["key"]: row["total"] for row in load["by_profile"]}
        self.assertEqual(profiles.get("claude"), 1)
        self.assertEqual(sum(profiles.values()), 3)

    def test_child_task_run_names_its_parent(self, _bg, _resume):
        ConceptAutomationRun.objects.filter(id=self.concept_run.id).update(
            current_task=self.task1, current_run=self.task_run,
        )
        item = next(i for i in self._get()["items"] if i["kind"] == "TASK")
        self.assertEqual(item["parent_kind"], "CONCEPT")

    def test_admin_pauses_and_resumes_release_run_from_the_list(self, _bg, _resume):
        item = next(i for i in self._get(headers=ADMIN)["items"] if i["kind"] == "RELEASE")
        self.assertIn("pause", [a["id"] for a in item["actions"]])
        res = self._post(f"{URL}/RELEASE/{self.release_run.id}/action", {"action": "pause"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["pause_requested"])
        # Am nächsten sicheren Punkt hält der Lauf an: dann erscheint er als pausiert
        ReleaseAutomationRun.objects.filter(id=self.release_run.id).update(
            state="HALTED", halt_code="PAUSE_REQUESTED", halt_actions=["resume", "cancel"],
        )
        item = next(i for i in self._get(headers=ADMIN)["items"] if i["kind"] == "RELEASE")
        self.assertEqual(item["display_state"], "PAUSED")
        with patch("apps.ai_assistant.release_automation._spawn"):
            res = self._post(f"{URL}/RELEASE/{self.release_run.id}/action", {"action": "resume"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["display_state"], "RUNNING")
        self.release_run.refresh_from_db()
        self.assertEqual((self.release_run.state, self.release_run.pause_requested), ("ACTIVE", False))

    def test_admin_cancels_concept_and_task_runs(self, _bg, _resume):
        res = self._post(f"{URL}/CONCEPT/{self.concept_run.id}/action", {"action": "cancel"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["display_state"], "CANCELLED")
        res = self._post(f"{URL}/TASK/{self.task_run.id}/action", {"action": "cancel"})
        self.assertEqual(res.status_code, 200, res.content)
        self.task_run.refresh_from_db()
        self.assertEqual(self.task_run.state, "CANCELLED")

    def test_pause_is_rejected_where_not_supported(self, _bg, _resume):
        res = self._post(f"{URL}/TASK/{self.task_run.id}/action", {"action": "pause"})
        self.assertEqual(res.status_code, 409)
        res = self._post(f"{URL}/KAPUTT/{self.task_run.id}/action", {"action": "cancel"})
        self.assertEqual(res.status_code, 404)


@patch("apps.ai_assistant.automation.resume_orphaned_automation_runs", return_value=0)
class AutomationQueueTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="Eins", repo_path="/tmp/eins")
        self.task = Task.objects.create(title="Task", project=self.project, status="IN_PROGRESS")
        now = timezone.now()
        self.holder = AgentExecutionRun.objects.create(
            task=self.task, title="Läuft", status="PENDING", phase="LAEUFT", started_at=now,
            poll_heartbeat_at=now, model_name="claude",
        )
        self.first = AgentExecutionRun.objects.create(task=self.task, title="Erster", status="PENDING", phase="WARTET")
        self.second = AgentExecutionRun.objects.create(task=self.task, title="Zweiter", status="PENDING", phase="WARTET")
        AgentExecutionRun.objects.filter(id=self.first.id).update(created_at=now - timedelta(minutes=170))
        AgentExecutionRun.objects.filter(id=self.second.id).update(created_at=now - timedelta(minutes=5))
        self.auto = AutomationRun.objects.create(task=self.task, step="EVALUATE", execution_run=self.second)

    def test_queue_shows_holder_and_waiting_runs_in_order_with_warning(self, _resume):
        queue = self.client.get(URL).json()["queue"]
        self.assertEqual(queue["holder"]["id"], str(self.holder.id))
        self.assertEqual([w["id"] for w in queue["waiting"]], [str(self.first.id), str(self.second.id)])
        self.assertEqual([w["position"] for w in queue["waiting"]], [1, 2])
        self.assertTrue(queue["waiting"][0]["near_limit"])
        self.assertFalse(queue["waiting"][1]["near_limit"])
        self.assertEqual(queue["waiting"][1]["automation_run_id"], str(self.auto.id))
        self.assertEqual(queue["max_wait_minutes"], 180)
        self.assertFalse(queue["can_reorder"])

    def test_only_admin_cancels_a_waiting_run(self, _resume):
        res = self.client.post(f"{URL}/queue/{self.first.id}/cancel", content_type="application/json", **DEV)
        self.assertEqual(res.status_code, 403)
        res = self.client.post(f"{URL}/queue/{self.first.id}/cancel", content_type="application/json", **ADMIN)
        self.assertEqual(res.status_code, 200, res.content)
        self.first.refresh_from_db()
        self.assertEqual((self.first.status, self.first.phase), ("FAILED", ""))
        self.assertIn("alex", self.first.summary)
        queue = self.client.get(URL).json()["queue"]
        self.assertEqual([w["id"] for w in queue["waiting"]], [str(self.second.id)])
        # Der laufende Lauf hält die Sperre: Abbrechen geht nur in der Warteschlange
        res = self.client.post(f"{URL}/queue/{self.holder.id}/cancel", content_type="application/json", **ADMIN)
        self.assertEqual(res.status_code, 409)
