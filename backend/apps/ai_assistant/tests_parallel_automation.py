"""TW-579: Warnung beim Start eines zweiten Automatiklaufs in derselben Anwendung / demselben Projekt."""
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun, ConceptAutomationRun, ReleaseAutomationRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectThread
from apps.tasks.models import Task

PO = {"HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER", "HTTP_X_KIKOKON_USER": "po-test"}


@patch("apps.ai_assistant.automation.run_in_background")
class ParallelAutomationWarningTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project_a = Project.objects.create(name="JSF/EAP", repo_path="/home/runner/jsf")
        self.app_a1 = Application.objects.create(name="JSF-App", repo_path="/home/runner/jsf")
        self.app_a2 = Application.objects.create(name="EAP-Admin", repo_path="/home/runner/eap-admin")
        ProjectApplication.objects.create(project=self.project_a, application=self.app_a1, is_primary=True)
        ProjectApplication.objects.create(project=self.project_a, application=self.app_a2, is_primary=False)

        self.project_b = Project.objects.create(name="Anderes Projekt", repo_path="/home/runner/other")
        self.app_b = Application.objects.create(name="Andere App", repo_path="/home/runner/other")
        ProjectApplication.objects.create(project=self.project_b, application=self.app_b, is_primary=True)

        self.rel_a1_first = ProjectRelease.objects.create(
            project=self.project_a, application=self.app_a1, version="DRAFT-34", title="JSF Umstellung",
        )
        self.rel_a1_second = ProjectRelease.objects.create(
            project=self.project_a, application=self.app_a1, version="DRAFT-35", title="JSF Nachzug",
        )
        self.rel_a2 = ProjectRelease.objects.create(
            project=self.project_a, application=self.app_a2, version="v1.0", title="Admin Release",
        )
        self.rel_b = ProjectRelease.objects.create(
            project=self.project_b, application=self.app_b, version="v2.0", title="Fremdes Release",
        )

        self.task_a1_first = Task.objects.create(
            title="Basis-Task", project=self.project_a, application=self.app_a1, release=self.rel_a1_first, status="TODO",
        )
        self.task_a1_second = Task.objects.create(
            title="Zweiter Task", project=self.project_a, application=self.app_a1, release=self.rel_a1_second, status="TODO",
        )
        self.task_a2 = Task.objects.create(
            title="Admin Task", project=self.project_a, application=self.app_a2, release=self.rel_a2, status="TODO",
        )
        self.task_b = Task.objects.create(
            title="Fremder Task", project=self.project_b, application=self.app_b, release=self.rel_b, status="TODO",
        )

    def _start_release(self, release, **payload):
        return self.client.post(
            f"/api/v1/automation/releases/{release.id}/start",
            payload,
            content_type="application/json",
            **PO,
        )

    def _start_task(self, task, **payload):
        return self.client.post(
            f"/api/v1/automation/tasks/{task.id}/start",
            payload,
            content_type="application/json",
            **PO,
        )

    def _start_concept(self, thread, **payload):
        return self.client.post(
            f"/api/v1/automation/concepts/{thread.id}/start",
            payload,
            content_type="application/json",
            **PO,
        )

    def test_release_start_returns_409_with_other_run_details_in_same_application_and_starts_with_confirm(self, _bg):
        first_run = ReleaseAutomationRun.objects.create(
            release=self.rel_a1_first,
            state="ACTIVE",
            current_task=self.task_a1_first,
            triggered_by="po-test",
        )

        res = self._start_release(self.rel_a1_second)
        self.assertEqual(res.status_code, 409, res.content)
        body = res.json()
        self.assertEqual(body["code"], "PARALLEL_AUTOMATION_RUN")
        self.assertEqual(len(body["parallel_runs"]), 1)
        other = body["parallel_runs"][0]
        self.assertEqual(other["id"], str(first_run.id))
        self.assertEqual(other["kind"], "RELEASE")
        self.assertEqual(other["release_version"], "DRAFT-34")
        self.assertEqual(other["current_task_key"], self.task_a1_first.task_key)
        self.assertEqual(other["state"], "ACTIVE")
        self.assertEqual(other["state_label"], "läuft")
        self.assertIn(f"release={self.rel_a1_first.id}", other["route"])
        self.assertFalse(ReleaseAutomationRun.objects.filter(release=self.rel_a1_second).exists())

        # Ausdrückliche Bestätigung startet den zweiten Lauf; beide Status-Antworten verweisen aufeinander
        confirmed = self._start_release(self.rel_a1_second, confirm_parallel=True)
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        data = confirmed.json()
        self.assertEqual(data["run"]["state"], "ACTIVE")
        self.assertEqual([r["id"] for r in data["parallel_runs"]], [str(first_run.id)])

        first_status = self.client.get(f"/api/v1/automation/releases/{self.rel_a1_first.id}", role="PRODUCT_OWNER").json()
        self.assertEqual([r["release_version"] for r in first_status["parallel_runs"]], ["DRAFT-35"])

    def test_halted_run_in_same_application_also_triggers_warning(self, _bg):
        ReleaseAutomationRun.objects.create(
            release=self.rel_a1_first,
            state="HALTED",
            halt_code="MERGE",
            halt_reason="Wartet auf Merge",
            current_task=self.task_a1_first,
        )

        res = self._start_release(self.rel_a1_second)
        self.assertEqual(res.status_code, 409)
        body = res.json()
        self.assertEqual(body["code"], "PARALLEL_AUTOMATION_RUN")
        self.assertEqual(body["parallel_runs"][0]["state"], "HALTED")
        self.assertEqual(body["parallel_runs"][0]["state_label"], "hält an")

    def test_other_application_in_same_project_and_other_project_start_without_warning(self, _bg):
        ReleaseAutomationRun.objects.create(
            release=self.rel_a1_first,
            state="ACTIVE",
            current_task=self.task_a1_first,
        )

        res_same_project_other_app = self._start_release(self.rel_a2)
        self.assertEqual(res_same_project_other_app.status_code, 200, res_same_project_other_app.content)
        self.assertEqual(res_same_project_other_app.json()["parallel_runs"], [])

        res_other_project = self._start_release(self.rel_b)
        self.assertEqual(res_other_project.status_code, 200, res_other_project.content)
        self.assertEqual(res_other_project.json()["parallel_runs"], [])

    def test_finished_or_cancelled_run_in_same_application_does_not_warn(self, _bg):
        ReleaseAutomationRun.objects.create(release=self.rel_a1_first, state="DONE")
        ReleaseAutomationRun.objects.create(release=self.rel_a1_first, state="CANCELLED")

        res = self._start_release(self.rel_a1_second)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["parallel_runs"], [])

    def test_project_release_without_app_and_app_release_share_primary_application_scope(self, _bg):
        rel_implicit = ProjectRelease.objects.create(
            project=self.project_a, application=None, version="DRAFT-36", title="Implizit Hauptanwendung",
        )
        Task.objects.create(title="Implizit Task", project=self.project_a, release=rel_implicit, status="TODO")
        rel_app_only = ProjectRelease.objects.create(
            project=None, application=self.app_a1, version="APP-1", title="Nur Anwendung",
        )
        Task.objects.create(title="App Task", project=self.project_a, application=self.app_a1, release=rel_app_only, status="TODO")

        ReleaseAutomationRun.objects.create(release=rel_app_only, state="ACTIVE")
        res = self._start_release(rel_implicit)
        self.assertEqual(res.status_code, 409)
        other = res.json()["parallel_runs"][0]
        self.assertEqual(other["release_version"], "APP-1")
        self.assertIn(f"/applications?application={self.app_a1.id}&release={rel_app_only.id}", other["route"])

    def test_project_without_primary_application_warns_within_same_project_only(self, _bg):
        proj1 = Project.objects.create(name="Ohne App 1", repo_path="/home/runner/p1")
        proj2 = Project.objects.create(name="Ohne App 2", repo_path="/home/runner/p2")
        r1 = ProjectRelease.objects.create(project=proj1, version="1.0", title="R1")
        r2 = ProjectRelease.objects.create(project=proj1, version="2.0", title="R2")
        r3 = ProjectRelease.objects.create(project=proj2, version="1.0", title="R3")
        Task.objects.create(title="T1", project=proj1, release=r1, status="TODO")
        Task.objects.create(title="T2", project=proj1, release=r2, status="TODO")
        Task.objects.create(title="T3", project=proj2, release=r3, status="TODO")

        ReleaseAutomationRun.objects.create(release=r1, state="ACTIVE")
        self.assertEqual(self._start_release(r2).status_code, 409)
        self.assertEqual(self._start_release(r3).status_code, 200)

    def test_task_and_concept_automation_warn_for_same_application_and_deduplicate_child_run(self, _bg):
        child_run = AutomationRun.objects.create(task=self.task_a1_first, state="ACTIVE", step="IMPLEMENT")
        parent_run = ReleaseAutomationRun.objects.create(
            release=self.rel_a1_first, state="ACTIVE", current_task=self.task_a1_first, current_run=child_run,
        )

        # Task in derselben Anwendung: warnt genau einmal (Release-Lauf, nicht doppelt mit Kind-Lauf)
        task_state = self.client.get(f"/api/v1/automation/tasks/{self.task_a1_second.id}", role="PRODUCT_OWNER").json()
        self.assertEqual([r["id"] for r in task_state["parallel_runs"]], [str(parent_run.id)])
        res_task = self._start_task(self.task_a1_second)
        self.assertEqual(res_task.status_code, 409)
        self.assertEqual([r["id"] for r in res_task.json()["parallel_runs"]], [str(parent_run.id)])
        self.assertEqual(self._start_task(self.task_a1_second, confirm_parallel=True).status_code, 200)

        # Der von parent_run gesteuerte Task meldet seinen eigenen Eltern-Lauf NICHT als parallelen Lauf,
        # wohl aber den nun parallel gestarteten Task-Lauf auf task_a1_second
        child_state = self.client.get(f"/api/v1/automation/tasks/{self.task_a1_first.id}", role="PRODUCT_OWNER").json()
        self.assertEqual([r["kind"] for r in child_state["parallel_runs"]], ["TASK"])
        self.assertEqual([r["current_task_key"] for r in child_state["parallel_runs"]], [self.task_a1_second.task_key])

        # Task in anderer Anwendung desselben Projekts startet ohne Warnung
        self.assertEqual(self._start_task(self.task_a2).status_code, 200)

        # Konzept-Automatik in derselben Anwendung warnt; mit confirm_parallel=True startet sie
        concept = ProjectThread.objects.create(project=self.project_a, title="Konzept JSF", thread_kind="CONCEPT")
        feature = ProjectThread.objects.create(project=self.project_a, title="Teil", source_concept=concept)
        Task.objects.create(
            title="Konzept-Task", project=self.project_a, application=self.app_a1,
            thread=feature, release=self.rel_a1_second, status="TODO",
        )
        res_concept = self._start_concept(concept)
        self.assertEqual(res_concept.status_code, 409)
        self.assertEqual(res_concept.json()["code"], "PARALLEL_AUTOMATION_RUN")
        self.assertTrue(any(r["id"] == str(parent_run.id) for r in res_concept.json()["parallel_runs"]))
        res_concept_ok = self._start_concept(concept, confirm_parallel=True)
        self.assertEqual(res_concept_ok.status_code, 200)
        self.assertTrue(ConceptAutomationRun.objects.filter(thread=concept, state="ACTIVE").exists())
