import json
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant import router as ai_router
from apps.ai_assistant.followups import FOLLOWUP_TAG, add_followup_instruction, parse_followups
from apps.ai_assistant.models import AgentExecutionRun
from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink

OUTPUT = """Umgesetzt, Tests grün.

```folgetasks
[
  {"title": "Sortierung in Pulse-Tabelle prüfen", "description": "Gleiches removableSort-Muster in PulsePage.tsx", "priority": "high"},
  {"title": "Bestehender Task", "description": "gibt es schon"},
  {"title": "  ", "description": "ohne Titel"},
  {"title": "Tests für Inbox-Filter", "priority": "egal"},
  {"title": "Vierter Eintrag zu viel"},
  {"title": "Fünfter"}
]
```"""


class FollowupParseTests(TestCase):
    def test_parse_limits_and_validates(self):
        items = parse_followups(OUTPUT)
        self.assertEqual(
            [i["title"] for i in items],
            ["Sortierung in Pulse-Tabelle prüfen", "Bestehender Task", "Tests für Inbox-Filter"],
        )
        self.assertEqual(items[0]["priority"], "HIGH")
        self.assertEqual(items[2]["priority"], "MEDIUM")  # ungültige Priorität → MEDIUM
        self.assertEqual(parse_followups("kein Block"), [])
        self.assertEqual(parse_followups("```folgetasks\nkein json\n```"), [])

    def test_system_settings_limit_and_zero_disables(self):
        cfg = SystemSettings.get_solo()
        cfg.followup_tasks_max_per_run = 0
        cfg.save(update_fields=["followup_tasks_max_per_run"])
        self.assertEqual(add_followup_instruction("Basis-Prompt"), "Basis-Prompt")
        self.assertEqual(parse_followups(OUTPUT), [])

        cfg.followup_tasks_max_per_run = 5
        cfg.save(update_fields=["followup_tasks_max_per_run"])
        self.assertIn("Höchstens 5 Einträge", add_followup_instruction("Basis-Prompt"))
        self.assertEqual(len(parse_followups(OUTPUT)), 5)

        # Settings-API validiert Bereich 0..10
        bad = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"followup_tasks_max_per_run": 11}),
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 422)
        ok = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"followup_tasks_max_per_run": 2}),
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["followup_tasks_max_per_run"], 2)


class FollowupFlowTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, title="Release", version="1")
        self.task = Task.objects.create(
            title="TW-97 Sortierung", project=self.project, status="IN_PROGRESS", release=self.release
        )
        Task.objects.create(title="Bestehender Task", project=self.project, status="TODO")

    def _run(self, output):
        body = {
            "cli": "claude",
            "prompt": "Task",
            "async_mode": True,
            "task_id": str(self.task.id),
            "use_repo_context": True,
            "use_isolated_worktree": True,
            "agent_skill": "test-driven-development",
        }
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            r = self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        args = bg.call_args.args
        if SystemSettings.get_solo().followup_tasks_max_per_run > 0:
            self.assertIn("```folgetasks", args[4])
        else:
            self.assertNotIn("```folgetasks", args[4])
        with patch(
            "apps.ai_assistant.router.WorkerService.execute_cli",
            return_value={"success": True, "output": output, "duration_ms": 5, "model": "worker-claude-cli"},
        ), patch("apps.ai_assistant.router.TaskWorktreeService.prepare_worktree", return_value={"supported": False}):
            ai_router._run_worker_async(*args[1:])
        return AgentExecutionRun.objects.get(id=args[1])

    def test_followup_kind(self):
        self._run('''```folgetasks
        [{"title": "Bestand", "task_kind": "PRUEFUNG"}, {"title": "Fehler", "task_kind": "UNBEKANNT"}]
        ```''')
        self.assertEqual(Task.objects.get(title="Bestand").task_kind, "PRUEFUNG")
        self.assertFalse(Task.objects.filter(title="Fehler").exists())

    def test_followups_created_in_todo_with_source_release_and_shown_in_inbox(self):
        run = self._run(OUTPUT)
        created = [
            t for t in Task.objects.filter(project=self.project) if FOLLOWUP_TAG in (t.tags or [])
        ]
        titles = sorted(t.title for t in created)
        self.assertEqual(
            titles,
            ["Sortierung in Pulse-Tabelle prüfen", "Tests für Inbox-Filter"],
        )  # Duplikat übersprungen
        for t in created:
            self.assertEqual(t.status, "TODO")
            self.assertEqual(t.release_id, self.release.id)
            self.assertTrue(
                TaskLink.objects.filter(source_task=self.task, target_task=t, link_type="RELATES_TO").exists()
            )
            self.assertIn(self.task.task_key, t.description)
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(run.steps[-1]["type"], "FOLLOWUPS")
        self.assertEqual(run.steps[-1]["title"], "2 Folgetask(s) angelegt")
        comment = Comment.objects.get(task=self.task, is_ai_agent=True)
        self.assertIn("To Do", comment.content)
        self.assertNotIn("?", comment.content)  # Info, keine KI-Rückfrage im Posteingang
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")

        # Im Posteingang erscheint ein Hinweis für die neuen Folgetasks in „To Do“
        inbox = self.client.get(f"/api/v1/collaboration/inbox?project_id={self.project.id}").json()
        fu_items = [i for i in inbox["items"] if i["id"].startswith("followup-")]
        self.assertEqual(len(fu_items), 2)
        self.assertEqual(fu_items[0]["kind"], "SYSTEM_NOTICE")
        self.assertEqual(fu_items[0]["source_status"], "TODO")
        self.assertIn("To Do", fu_items[0]["subtitle"])
        self.assertIn(self.release.version, fu_items[0]["subtitle"])

        # Quittieren im Posteingang funktioniert
        ack = self.client.post(
            "/api/v1/collaboration/inbox/transition",
            data=json.dumps({
                "item_id": fu_items[0]["id"],
                "target_status": "DONE",
                "expected_version": fu_items[0]["version"],
            }),
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(ack.status_code, 200, ack.content)
        self.assertEqual(ack.json()["item"]["triage_status"], "DONE")

        # Startet der zweite Folgetask (IN_PROGRESS), verschwindet der offene Hinweis automatisch
        other = next(t for t in created if f"followup-{t.id}" != fu_items[0]["id"])
        other.status = "IN_PROGRESS"
        other.save(update_fields=["status"])
        inbox_after = self.client.get(f"/api/v1/collaboration/inbox?project_id={self.project.id}").json()
        self.assertEqual([i for i in inbox_after["items"] if i["id"].startswith("followup-")], [])

        # Bestehende Folgetasks im Status REFINEMENT bleiben im Posteingang sichtbar
        legacy = Task.objects.create(
            project=self.project, title="Alter Folgetask", status="REFINEMENT", tags=[FOLLOWUP_TAG]
        )
        inbox_legacy = self.client.get(f"/api/v1/collaboration/inbox?project_id={self.project.id}").json()
        legacy_items = [i for i in inbox_legacy["items"] if i["id"] == f"followup-{legacy.id}"]
        self.assertEqual(len(legacy_items), 1)
        self.assertIn("Schärfung", legacy_items[0]["subtitle"])

    def _followups(self):
        return [t for t in Task.objects.filter(project=self.project) if FOLLOWUP_TAG in (t.tags or [])]

    def test_followups_do_not_join_the_plan_thread(self):
        """Hotfix 1.0.3: Folgetasks zählen nicht zum Konzept, sonst wird dessen Plan nie fertig."""
        from apps.projects.models import ProjectThread
        from apps.tasks.plan_order import concept_tasks

        concept = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        plan = ProjectThread.objects.create(project=self.project, title="Plan", source_concept=concept)
        Task.objects.filter(id=self.task.id).update(thread=plan)
        self._run(OUTPUT)
        created = self._followups()
        self.assertEqual(len(created), 2)
        self.assertTrue(all(t.thread_id is None for t in created))
        self.assertEqual([t.id for t in concept_tasks(concept)], [self.task.id])

    def test_a_followup_gets_no_followup_instruction_and_creates_no_tasks(self):
        """Keine Ketten: Ein Folgetask erzeugt selbst keine Folgetasks, Hinweise bleiben als Kommentar."""
        Task.objects.filter(id=self.task.id).update(tags=[FOLLOWUP_TAG])
        self.task.refresh_from_db()
        self.assertEqual(add_followup_instruction("Basis-Prompt", task=self.task), "Basis-Prompt")
        body = {
            "cli": "claude", "prompt": "Task", "async_mode": True, "task_id": str(self.task.id),
            "use_repo_context": True, "use_isolated_worktree": True,
        }
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.client.post("/api/v1/ai/worker/execute", data=body, content_type="application/json")
        self.assertNotIn("```folgetasks", bg.call_args.args[4])
        from apps.ai_assistant.followups import create_followups

        self.assertEqual(create_followups(self.task, parse_followups(OUTPUT)), [])
        self.assertEqual([t.id for t in self._followups()], [self.task.id])
        comment = Comment.objects.get(task=self.task, is_ai_agent=True)
        self.assertIn("ohne eigenen Task", comment.content)
        self.assertIn("Sortierung in Pulse-Tabelle prüfen", comment.content)

    def test_low_priority_becomes_a_note_and_known_titles_are_skipped(self):
        Task.objects.create(title="Schon erledigt", project=self.project, status="DONE")
        out = (
            "Fertig.\n```folgetasks\n"
            '[{"title": "Kleinigkeit", "description": "Randfall", "priority": "LOW"},'
            ' {"title": "Schon erledigt", "priority": "HIGH"},'
            ' {"title": "Echter Fehler", "description": "Datenverlust beim Löschen", "priority": "HIGH"}]\n```'
        )
        self._run(out)
        self.assertEqual([t.title for t in self._followups()], ["Echter Fehler"])
        comment = Comment.objects.get(task=self.task, is_ai_agent=True)
        self.assertIn("Echter Fehler", comment.content)
        self.assertIn("Kleinigkeit: Randfall", comment.content)
        self.assertIn("geringe Priorität", comment.content)

    def test_instruction_asks_only_for_real_defects(self):
        text = add_followup_instruction("Basis-Prompt")
        self.assertIn("nur im Ausnahmefall", text)
        self.assertIn("keine fehlenden Tests", text)
        self.assertNotIn("LOW", text)

    def test_instruction_names_configured_inventory_repo(self):
        cfg = SystemSettings.get_solo()
        for url, expected in (
            ("http://forgejo.test/team/infra-inventar.git", "Repository wie `infra-inventar`, die"),
            ("http://forgejo.test/team/infra-inventar/", "Repository wie `infra-inventar`, die"),
            ("", "Repository (z. B. einem Inventar), die"),
        ):
            with self.subTest(url=url):
                cfg.concept_inventory_git_url = url
                cfg.save(update_fields=["concept_inventory_git_url"])
                self.assertIn(expected, add_followup_instruction("Basis-Prompt"))

    def test_zero_limit_creates_no_followups(self):
        cfg = SystemSettings.get_solo()
        cfg.followup_tasks_max_per_run = 0
        cfg.save(update_fields=["followup_tasks_max_per_run"])
        self._run(OUTPUT)
        self.assertFalse(any(FOLLOWUP_TAG in (t.tags or []) for t in Task.objects.all()))

    def test_no_followups_on_redesign(self):
        self._run(OUTPUT + "\nNEEDS_REDESIGN: passt nicht mehr")
        self.assertFalse(any(FOLLOWUP_TAG in (t.tags or []) for t in Task.objects.all()))

    def test_followup_with_application_hint_binds_target_application_in_same_project(self):
        from apps.projects.models_applications import Application

        hof_app = Application.objects.create(
            name="infra-inventar",
            git_url="http://192.0.2.221:3030/team/infra-inventar.git",
            repo_path="/home/runner/repos/infra-inventar",
        )
        out_with_app = (
            "Umsetzung erledigt.\n\n"
            "```folgetasks\n"
            '[{"title": "INVENTAR.md Abschnitt 3 ergaenzen", '
            '"description": "Meter 3 & 4 dokumentieren", '
            '"priority": "MEDIUM", "application": "infra-inventar"}]\n'
            "```\n"
        )
        self._run(out_with_app)
        fu = Task.objects.get(title="INVENTAR.md Abschnitt 3 ergaenzen")
        self.assertEqual(fu.project_id, self.project.id)
        self.assertEqual(fu.application_id, hof_app.id)
        self.assertEqual(fu.status, "TODO")
        self.assertIsNone(fu.release_id)  # Fremd-Anwendung erbt nicht das Projekt-Release einer anderen Anwendung

    def test_followup_inherits_open_application_release_and_skips_deployed_release(self):
        from apps.ai_assistant.followups import create_followups
        from apps.projects.models_applications import Application

        app = Application.objects.create(name="geraetesteuerung", repo_path="/home/runner/repos/geraetesteuerung")
        open_rel = ProjectRelease.objects.create(application=app, version="2.0.0", title="V2", status="READY")
        src = Task.objects.create(title="Sensor-Treiber", application=app, status="IN_PROGRESS", release=open_rel)
        created = create_followups(src, [{"title": "Treiber-Tests ergänzen", "description": "", "priority": "MEDIUM"}])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].status, "TODO")
        self.assertEqual(created[0].application_id, app.id)
        self.assertEqual(created[0].release_id, open_rel.id)

        deployed_rel = ProjectRelease.objects.create(
            application=app, version="1.9.0", title="Alt", status="DEPLOYED_PROD"
        )
        src_deployed = Task.objects.create(
            title="Alt-Task", application=app, status="IN_PROGRESS", release=deployed_rel
        )
        created_deployed = create_followups(
            src_deployed, [{"title": "Nacharbeiten Alt", "description": "", "priority": "MEDIUM"}]
        )
        self.assertEqual(len(created_deployed), 1)
        self.assertEqual(created_deployed[0].status, "TODO")
        self.assertIsNone(created_deployed[0].release_id)
