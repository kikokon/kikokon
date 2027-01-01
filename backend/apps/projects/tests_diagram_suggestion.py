"""TW-111 (Zusatz): Die KI schlägt ein Prozessdiagramm vor – asynchron, geprüft, nie von selbst übernommen."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects import diagram_suggestion as ds
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink

GOOD = """Hier ist der Vorschlag:

```mermaid
%%{init: {"securityLevel": "loose"}}%%
flowchart LR
  START(["Antrag"]) --> TW1["Datenmodell<br/>Kern"]
  TW1 --> TW2["Filter"]
  click TW1 "javascript:alert(1)"
  %% Kommentar
  TW2 --> ENDE(["Fertig"])
```

Erst das Modell, dann der Filter."""


def _profile(*_args, **_kwargs):
    return {"id": "claude-sonnet"}, "claude", None


@patch("apps.ai_assistant.worker_service.WorkerService.resolve_cli_profile", _profile)
@patch("apps.ai_assistant.router.run_in_background")
class DiagramSuggestionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0", title="Board", goal="Schneller filtern")
        self.a = Task.objects.create(title="Datenmodell", description="Tabellen\nanlegen", project=self.project, release=self.release)
        self.b = Task.objects.create(title="Filter", project=self.project, release=self.release, status="IN_PROGRESS")
        self.outside = Task.objects.create(title="Vorarbeit", project=self.project)
        TaskLink.objects.create(source_task=self.a, target_task=self.b, link_type="BLOCKS")
        TaskLink.objects.create(source_task=self.outside, target_task=self.a, link_type="BLOCKS")
        TaskLink.objects.create(source_task=self.a, target_task=self.b, link_type="RELATES_TO")
        self.url = f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/diagram-suggestion"

    def _start(self):
        return self.client.post(self.url, content_type="application/json", HTTP_X_KIKOKON_USER="morgan")

    def _finish_run(self, status="SUCCESS", summary=GOOD):
        run = AgentExecutionRun.objects.get()
        run.status, run.summary = status, summary
        run.save()
        return run

    def test_start_queues_a_run_and_returns_at_once(self, bg):
        self.assertEqual(self.client.get(self.url).json()["status"], "NONE")
        res = self._start()
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual((res.json()["status"], res.json()["actor"], res.json()["task_count"]), ("RUNNING", "morgan", 2))
        run = AgentExecutionRun.objects.get()
        self.assertEqual((run.status, run.task_id, run.triggered_by), ("PENDING", None, "morgan"))
        self.assertIn("Prozessdiagramm-Vorschlag: Release 1.0", run.title)
        bg.assert_called_once()
        args = bg.call_args.args
        self.assertEqual(args[3], "claude-sonnet")  # Worker-Profil der Route „Analyse“
        self.assertEqual(args[5], 600)  # Zeitlimit aus den Einstellungen
        self.assertFalse(args[7] or args[8])  # kein Repository, kein Worktree
        self.release.refresh_from_db()
        self.assertEqual(self.release.process_diagram, "")

    def test_prompt_carries_tasks_order_and_rules(self, bg):
        self._start()
        prompt = bg.call_args.args[4]
        self.assertIn(f"TW{self.a.task_number} | Status TODO | Datenmodell | Tabellen anlegen", prompt)
        self.assertIn(f"TW{self.a.task_number} muss vor TW{self.b.task_number} fertig sein", prompt)
        self.assertIn(f"TW{self.outside.task_number} muss vor TW{self.a.task_number} fertig sein (liegt außerhalb dieses Releases)", prompt)
        self.assertEqual(prompt.count("muss vor"), 2)
        self.assertIn("Ziel: Schneller filtern", prompt)
        self.assertIn("Keine `click`-Zeilen", prompt)
        self.assertNotIn("Vorarbeit", prompt)

    def test_finished_run_becomes_a_checked_suggestion_but_not_the_diagram(self, bg):
        self._start()
        run = AgentExecutionRun.objects.get()
        self.assertEqual(run.queue_entry.project_id, self.project.id, "Sonst gilt die Projektzuordnung der Worker nicht.")
        self._finish_run()
        body = self.client.get(self.url).json()
        self.assertEqual(body["status"], "DONE")
        self.assertEqual(body["code"].split("\n")[0], "flowchart LR")
        self.assertIn('TW1["Datenmodell Kern"]', body["code"])
        for bad in ("click", "%%", "javascript", "<br"):
            self.assertNotIn(bad, body["code"])
        self.assertIn("Erst das Modell", body["explanation"])
        self.assertNotIn("flowchart", body["explanation"])
        self.release.refresh_from_db()
        self.assertEqual(self.release.process_diagram, "")
        # Das Ergebnis ist gemerkt: Der Lauf darf danach verschwinden
        AgentExecutionRun.objects.all().delete()
        self.assertEqual(self.client.get(self.url).json()["status"], "DONE")

    def test_unusable_answers_fail_with_a_reason(self, bg):
        cases = {
            "Ich kann dazu nichts sagen.": "kein Flussdiagramm",
            "```mermaid\nsequenceDiagram\n  A->>B: hi\n```": "kein Flussdiagramm",
            '```mermaid\nflowchart LR\n  A["<img src=x onerror=alert(1)>"] --> B\n```': "HTML",
            "```mermaid\nflowchart LR\n```": "leer",
            "flowchart LR\n" + "  A --> B\n" * 4000: "zu lang",
        }
        for answer, reason in cases.items():
            with self.subTest(reason=reason):
                with self.assertRaises(ds.DiagramSuggestionError) as ctx:
                    ds.extract_diagram(answer)
                self.assertIn(reason, str(ctx.exception))
        self._start()
        self._finish_run(summary="Ich kann dazu nichts sagen.")
        body = self.client.get(self.url).json()
        self.assertEqual((body["status"], body["code"]), ("FAILED", ""))
        self.assertIn("kein Flussdiagramm", body["error"])

    def test_plain_answer_without_fence_is_accepted(self, bg):
        self.assertEqual(ds.extract_diagram("graph TD\n  A --> B"), "graph TD\n  A --> B")

    def test_failed_and_orphaned_runs_end_as_failed(self, bg):
        self._start()
        self._finish_run(status="FAILED", summary="Kontingent erschöpft")
        self.assertEqual(self.client.get(self.url).json()["error"], "Kontingent erschöpft")

        self.client.delete(self.url)
        AgentExecutionRun.objects.all().delete()
        self._start()
        self.assertEqual(self.client.get(self.url).json()["status"], "RUNNING")
        state = ProjectRelease.objects.get(id=self.release.id).diagram_suggestion
        state["started_at"] = (timezone.now() - timedelta(minutes=71)).isoformat()
        ProjectRelease.objects.filter(id=self.release.id).update(diagram_suggestion=state)
        body = self.client.get(self.url).json()
        self.assertEqual(body["status"], "FAILED")
        self.assertIn("unterbrochen", body["error"])

        self.client.delete(self.url)
        self._start()
        AgentExecutionRun.objects.all().delete()
        self.assertIn("gibt es nicht mehr", self.client.get(self.url).json()["error"])

    def test_only_one_suggestion_at_a_time_and_discard_clears(self, bg):
        self._start()
        self.assertEqual(self._start().status_code, 409)
        self.assertEqual(AgentExecutionRun.objects.count(), 1)
        self.assertEqual(self.client.delete(self.url).json()["status"], "NONE")
        self.assertEqual(self._start().status_code, 202)
        # Das Ergebnis des verworfenen Laufs landet nicht beim neuen
        first, second = AgentExecutionRun.objects.order_by("created_at")
        AgentExecutionRun.objects.filter(id=first.id).update(status="SUCCESS", summary=GOOD)
        self.assertEqual(self.client.get(self.url).json()["status"], "RUNNING")
        self.assertEqual(self.client.get(self.url).json()["run_id"], str(second.id))

    def test_guards(self, bg):
        empty = ProjectRelease.objects.create(project=self.project, version="2.0", title="Leer")
        res = self.client.post(f"/api/v1/projects/{self.project.id}/releases/{empty.id}/diagram-suggestion", content_type="application/json")
        self.assertEqual(res.status_code, 400)
        other = Project.objects.create(name="Anderes")
        self.assertEqual(self.client.post(f"/api/v1/projects/{other.id}/releases/{self.release.id}/diagram-suggestion", content_type="application/json").status_code, 404)
        Project.objects.filter(id=self.project.id).update(is_paused=True)
        self.assertEqual(self._start().status_code, 423)
        Project.objects.filter(id=self.project.id).update(is_paused=False)
        with patch("apps.ai_assistant.worker_service.WorkerService.resolve_cli_profile", lambda *a, **k: (None, "", "Kein Profil für Analyse.")):
            res = self._start()
        self.assertEqual((res.status_code, res.json()["detail"]), (409, "Kein Profil für Analyse."))
        self.assertEqual(AgentExecutionRun.objects.count(), 0)
        bg.assert_not_called()

    def test_timeout_setting_is_used_and_bounded(self, bg):
        put = lambda body: self.client.put("/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"}, data=json.dumps(body), content_type="application/json")
        self.assertEqual(put({"diagram_suggestion_timeout_minutes": 4}).json()["diagram_suggestion_timeout_minutes"], 4)
        self.assertEqual(put({"diagram_suggestion_timeout_minutes": 1}).status_code, 422)
        self._start()
        self.assertEqual(bg.call_args.args[5], 240)
        self.assertEqual(SystemSettings.get_solo().diagram_suggestion_timeout_minutes, 4)

    def test_application_release_diagram_suggestion_lifecycle_and_guards(self, bg):
        app = Application.objects.create(name="Login-Modul")
        other_app = Application.objects.create(name="Portal")
        app_release = ProjectRelease.objects.create(application=app, version="2.0.1", title="Patch", release_kind="PATCH")
        t1 = Task.objects.create(title="Token-Fix", application=app, release=app_release)
        t2 = Task.objects.create(title="Audit-Log", application=app, release=app_release)
        TaskLink.objects.create(source_task=t1, target_task=t2, link_type="BLOCKS")
        url = f"/api/v1/projects/applications/{app.id}/releases/{app_release.id}/diagram-suggestion"

        self.assertEqual(self.client.get(url).json()["status"], "NONE")
        res = self.client.post(url, content_type="application/json", HTTP_X_KIKOKON_USER="morgan")
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual((res.json()["status"], res.json()["task_count"]), ("RUNNING", 2))
        self.assertIn(f"TW{t1.task_number} muss vor TW{t2.task_number} fertig sein", bg.call_args.args[4])

        self._finish_run()
        self.assertEqual(self.client.get(url).json()["status"], "DONE")
        self.assertEqual(self.client.delete(url).json()["status"], "NONE")
        self.assertEqual(
            self.client.post(f"/api/v1/projects/applications/{other_app.id}/releases/{app_release.id}/diagram-suggestion", content_type="application/json").status_code,
            404,
        )

        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        Project.objects.filter(id=self.project.id).update(is_paused=True)
        linked_url = f"/api/v1/projects/applications/{app.id}/releases/{self.release.id}/diagram-suggestion"
        self.assertEqual(self.client.post(linked_url, content_type="application/json").status_code, 423)
