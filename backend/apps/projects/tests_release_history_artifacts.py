"""TW-418: Enduser-Änderungsbericht und Prozessdiagramm bleiben am Release und lassen sich nachträglich per KI erzeugen."""
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects import release_artifacts
from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release_deploy import _record_confirmation
from apps.tasks.models import Task, TaskLink

KI_ANSWER = """```markdown
# Update 1.0

- Die Anmeldung klappt wieder.
```

```mermaid
flowchart LR
  START(["Start"]) --> TW1["Anmeldung"]
  click TW1 "javascript:alert(1)"
  TW1 --> ENDE(["Fertig"])
```

Kurz erklärt."""


def _profile(*_args, **_kwargs):
    return {"id": "claude-sonnet"}, "claude", None


class _Base(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Winter", goal="Stabil")
        self.a = Task.objects.create(title="Anmeldung reparieren", project=self.project, release=self.release, category="BUGFIX")
        self.b = Task.objects.create(title="Filter", project=self.project, release=self.release)
        TaskLink.objects.create(source_task=self.a, target_task=self.b, link_type="BLOCKS")
        self.url = f"/api/v1/projects/{self.project.id}/releases/{self.release.id}"

    def _put(self, payload, user="morgan"):
        return self.client.put(self.url, data=json.dumps(payload), content_type="application/json", HTTP_X_KIKOKON_USER=user)

    def _release_json(self):
        rows = ApiReader().get(f"/api/v1/projects/{self.project.id}/releases/").json()
        return next(r for r in rows if r["id"] == str(self.release.id))


class CaptureOnPromoteTests(_Base):
    def test_prod_promote_stores_report_and_automatic_diagram(self):
        res = self._put({"status": "DEPLOYED_PROD"})
        self.assertEqual(res.status_code, 200, res.content)
        self.release.refresh_from_db()
        a, b = f"TW{self.a.task_number}", f"TW{self.b.task_number}"
        self.assertTrue(self.release.history_diagram.startswith("flowchart LR"))
        self.assertIn(f'{a}["TW-{self.a.task_number}: Anmeldung reparieren"]', self.release.history_diagram)
        self.assertIn(f"{a} --> {b}", self.release.history_diagram)
        self.assertIn("Anmeldung reparieren", self.release.release_notes_user)
        self.assertIsNotNone(self.release.history_captured_at)
        # AK2: aus der Datenbank und über die API wieder abrufbar
        body = self._release_json()
        self.assertEqual(body["history_diagram"], self.release.history_diagram)
        self.assertEqual(body["release_notes_user"], self.release.release_notes_user)

    def test_confirmed_prod_deploy_keeps_exactly_the_shown_report_and_diagram(self):
        self.release.release_notes_user = "Mein Bericht"
        self.release.process_diagram = "flowchart TD\n  X --> Y"
        self.release.save()
        stage = ProjectStage.objects.create(project=self.project, name="Prod", stage_type="production")
        deployment = ReleaseStageDeployment.objects.create(
            release=self.release, stage=stage, stage_role="PROD", status=ReleaseStageDeployment.Status.PENDING,
            image_refs={"web": "registry.test/web@sha256:" + "c" * 64}, deploy_url="https://deployer.test/x",
        )
        with patch("apps.projects.services_release_deploy.request_worker_update", return_value=""):
            self.assertTrue(_record_confirmation(self.release, stage, deployment))
        self.release.refresh_from_db()
        self.assertEqual((self.release.release_notes_user, self.release.history_diagram), ("Mein Bericht", "flowchart TD\n  X --> Y"))

    def test_second_promote_does_not_replace_stored_artifacts(self):
        self._put({"status": "DEPLOYED_PROD"})
        ProjectRelease.objects.filter(pk=self.release.pk).update(history_diagram="flowchart LR\n  A --> B")
        self._put({"release_notes_user": "Bearbeitet"})
        self.release.refresh_from_db()
        release_artifacts.capture_on_promote(self.release.pk)
        self.release.refresh_from_db()
        self.assertEqual((self.release.release_notes_user, self.release.history_diagram), ("Bearbeitet", "flowchart LR\n  A --> B"))

    def test_test_deploy_captures_nothing(self):
        self._put({"status": "DEPLOYED_TEST"})
        self.release.refresh_from_db()
        self.assertEqual((self.release.history_diagram, self.release.history_captured_at), ("", None))

    def test_capture_problems_never_break_the_promote(self):
        with patch("apps.projects.release_artifacts.build_release_diagram", side_effect=RuntimeError("kaputt")):
            res = self._put({"status": "DEPLOYED_PROD"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["status"], "DEPLOYED_PROD")


class EditReportTests(_Base):
    def test_edit_records_who_and_when(self):
        body = self._put({"release_notes_user": "Neue Fassung"}).json()
        self.assertEqual(body["release_notes_user"], "Neue Fassung")
        self.assertEqual(body["release_notes_updated_by"], "morgan")
        self.assertIsNotNone(body["release_notes_updated_at"])
        # Andere Änderungen lassen die Änderungsinfo stehen
        stamp = body["release_notes_updated_at"]
        body = self._put({"title": "Anders", "release_notes_user": "Neue Fassung"}, user="robin").json()
        self.assertEqual((body["release_notes_updated_by"], body["release_notes_updated_at"]), ("morgan", stamp))

    def test_application_release_edit_records_the_change_too(self):
        app = Application.objects.create(name="App")
        rel = ProjectRelease.objects.create(application=app, version="2.0", title="App-Release")
        res = self.client.put(
            f"/api/v1/projects/applications/{app.id}/releases/{rel.id}", data=json.dumps({"release_notes_user": "App-Bericht"}),
            content_type="application/json", HTTP_X_KIKOKON_USER="sam",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["release_notes_updated_by"], "sam")


@patch("apps.ai_assistant.worker_service.WorkerService.resolve_cli_profile", _profile)
@patch("apps.ai_assistant.router.run_in_background")
class GenerateWithAiTests(_Base):
    client_class = ApiReader

    def setUp(self):
        super().setUp()
        self.gen_url = f"{self.url}/history-artifacts"

    def _start(self, overwrite=False):
        return self.client.post(self.gen_url, data=json.dumps({"overwrite": overwrite}), content_type="application/json",
                                HTTP_X_KIKOKON_USER="morgan")

    def _finish(self, status="SUCCESS", summary=KI_ANSWER):
        self.release.refresh_from_db()
        run = AgentExecutionRun.objects.get(id=self.release.history_generation["run_id"])
        self.assertEqual(run.queue_entry.project_id, self.release.project_id, "Sonst gilt die Projektzuordnung der Worker nicht.")
        run.status, run.summary = status, summary
        run.save()

    def test_generation_runs_in_background_and_stores_both_artifacts(self, bg):
        res = self._start()
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual(res.json()["state"]["status"], "RUNNING")
        bg.assert_called_once()
        prompt = bg.call_args.args[4]
        self.assertIn("Anmeldung reparieren", prompt)
        self.assertIn("```mermaid", prompt)
        self.release.refresh_from_db()
        self.assertEqual(self.release.release_notes_user, "")  # nichts synchron gespeichert
        self._finish()
        body = self.client.get(self.gen_url).json()
        self.assertEqual(body["state"]["status"], "DONE", body)
        self.release.refresh_from_db()
        self.assertEqual(self.release.release_notes_user, "# Update 1.0\n\n- Die Anmeldung klappt wieder.")
        self.assertTrue(self.release.history_diagram.startswith("flowchart LR"))
        self.assertNotIn("click", self.release.history_diagram)
        self.assertEqual(body["release"]["history_diagram"], self.release.history_diagram)
        self.assertEqual(self.release.release_notes_updated_by, "KI (morgan)")

    def test_failure_is_reported_and_can_be_retried(self, bg):
        self._start()
        self._finish(status="FAILED", summary="Worker nicht erreichbar")
        state = self.client.get(self.gen_url).json()["state"]
        self.assertEqual(state["status"], "FAILED")
        self.assertIn("Worker nicht erreichbar", state["error"])
        self.release.refresh_from_db()
        self.assertEqual((self.release.release_notes_user, self.release.history_diagram), ("", ""))
        self.assertEqual(self._start().status_code, 202)
        self._finish(summary="Ich weiß nicht.")
        state = self.client.get(self.gen_url).json()["state"]
        self.assertEqual(state["status"], "FAILED")
        self.assertIn("kein Flussdiagramm", state["error"])

    def test_existing_artifacts_need_explicit_confirmation(self, bg):
        ProjectRelease.objects.filter(pk=self.release.pk).update(release_notes_user="Von Hand", history_diagram="flowchart LR\n  A --> B")
        res = self._start()
        self.assertEqual(res.status_code, 409, res.content)
        bg.assert_not_called()
        self.assertEqual(self._start(overwrite=True).status_code, 202)
        self._finish()
        self.client.get(self.gen_url)
        self.release.refresh_from_db()
        self.assertTrue(self.release.release_notes_user.startswith("# Update 1.0"))

    def test_only_missing_artifacts_are_filled(self, bg):
        ProjectRelease.objects.filter(pk=self.release.pk).update(release_notes_user="Bearbeiteter Bericht")
        self.assertEqual(self._start().status_code, 202)
        self._finish()
        self.client.get(self.gen_url)
        self.release.refresh_from_db()
        self.assertEqual(self.release.release_notes_user, "Bearbeiteter Bericht")
        self.assertTrue(self.release.history_diagram.startswith("flowchart LR"))

    def test_report_edited_during_the_run_is_kept(self, bg):
        self._start()
        self._put({"release_notes_user": "Inzwischen geschrieben"})
        self._finish()
        self.client.get(self.gen_url)
        self.release.refresh_from_db()
        self.assertEqual(self.release.release_notes_user, "Inzwischen geschrieben")
        self.assertTrue(self.release.history_diagram.startswith("flowchart LR"))

    def test_second_start_while_running_is_rejected(self, bg):
        self._start()
        self.assertEqual(self._start().status_code, 409)

    def test_application_release_has_the_same_endpoint(self, bg):
        app = Application.objects.create(name="App")
        rel = ProjectRelease.objects.create(application=app, version="2.0", title="App-Release")
        Task.objects.create(title="App-Task", project=self.project, release=rel)
        url = f"/api/v1/projects/applications/{app.id}/releases/{rel.id}/history-artifacts"
        self.assertEqual(self.client.get(url).json()["state"]["status"], "NONE")
        self.assertEqual(self.client.post(url, data="{}", content_type="application/json").status_code, 202)
        other = Application.objects.create(name="Fremd")
        self.assertEqual(self.client.get(f"/api/v1/projects/applications/{other.id}/releases/{rel.id}/history-artifacts").status_code, 404)


@override_settings(KIKOKON_API_TOKEN="geheim-tw418")
class AccessNeedsLoginTests(_Base):
    def test_artifacts_are_not_reachable_without_login(self):
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project.id}/releases/").status_code, 401)
        self.assertEqual(self.client.get(f"{self.url}/history-artifacts").status_code, 401)
        self.assertEqual(self.client.post(f"{self.url}/history-artifacts", data="{}", content_type="application/json").status_code, 401)

    def test_logged_in_user_can_read_them(self):
        res = self.client.get(f"{self.url}/history-artifacts", HTTP_AUTHORIZATION="Bearer geheim-tw418")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn("history_diagram", res.json()["release"])
