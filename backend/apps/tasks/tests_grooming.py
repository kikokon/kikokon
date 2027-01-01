"""TW-165: Backlog-Grooming – die KI schlägt vor, der PO entscheidet jeden Vorschlag einzeln."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import SystemSettings
from apps.tasks import grooming
from apps.tasks.models import BacklogGroomingSession, Task, TaskLink

BASE = "/api/v1/grooming/sessions"


def _answer(suggestions, text="Ich sehe zwei Dubletten.", notes=""):
    block = json.dumps({"suggestions": suggestions, "notes": notes}, ensure_ascii=False)
    return {"text": f"{text}\n\n```grooming\n{block}\n```", "model": "claude-code-cli · sonnet"}


@patch("apps.tasks.grooming_router.run_in_background")
class BacklogGroomingTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", target_objective="Schnelle Planung")
        self.thread = ProjectThread.objects.create(project=self.project, title="Board")
        self.a = Task.objects.create(title="Filter im Board", description="Filter nach Status", project=self.project, tags=["ui"])
        self.b = Task.objects.create(title="Board filtern", description="Status-Filter bauen", project=self.project, tags=["board"])
        self.c = Task.objects.create(title="Alter Export", project=self.project, status="REFINEMENT")
        self.d = Task.objects.create(title="tabelle", project=self.project, priority="LOW")
        self.done = Task.objects.create(title="Schon in Arbeit", project=self.project, status="IN_PROGRESS")
        self.headers = {"X-KIKokon-User": "morgan"}

    def _post(self, url, body=None):
        return self.client.post(url, data=json.dumps(body or {}), content_type="application/json", headers=self.headers)

    def _start(self, suggestions, bg, note=""):
        res = self._post(BASE, {"project_id": str(self.project.id), "note": note})
        self.assertEqual(res.status_code, 202, res.content)
        with patch("apps.tasks.grooming.call_model", return_value=_answer(suggestions)) as model:
            fn, *args = bg.call_args.args
            fn(*args)
        return self.client.get(f"{BASE}/{res.json()['id']}").json(), model

    def _decide(self, session, kind, action="apply"):
        sid = next(s["id"] for s in session["suggestions"] if s["kind"] == kind and s["state"] in ("OPEN", "FAILED"))
        return self._post(f"{BASE}/{session['id']}/suggestions/{sid}/{action}")

    # -- Sitzung und KI-Runde -----------------------------------------------------------------

    def test_session_covers_only_the_open_backlog_and_the_round_runs_in_the_background(self, bg):
        res = self._post(BASE, {"project_id": str(self.project.id), "note": "Bitte nur sichere Dubletten."})
        self.assertEqual(res.status_code, 202, res.content)
        body = res.json()
        self.assertEqual((body["task_count"], body["job"]["status"], body["created_by"]), (4, "RUNNING", "morgan"))
        bg.assert_called_once()
        self.assertEqual(self._post(f"{BASE}/{body['id']}/messages", {"content": "noch eine"}).status_code, 409)

        session = BacklogGroomingSession.objects.get(id=body["id"])
        prompt = grooming.build_prompt(session)
        for expected in (f"- {self.a.task_key} Filter im Board [TODO, MEDIUM", "Filter nach Status", f"- {self.thread.thread_key} Board", "PO: Bitte nur sichere Dubletten."):
            self.assertIn(expected, prompt)
        self.assertNotIn("Schon in Arbeit", prompt)  # nicht mehr im offenen Backlog
        self.assertEqual(len(self.client.get(f"{BASE}?project_id={self.project.id}").json()), 1)

    def test_suggestions_are_validated_and_bad_ones_are_dropped_with_a_note(self, bg):
        session, _ = self._start([
            {"kind": "MERGE", "keep": self.a.task_key, "merge": [self.b.task_key], "rationale": "Derselbe Filter."},
            {"kind": "CLOSE", "task": self.b.task_key, "rationale": "Kommt schon im Zusammenlegen vor."},
            {"kind": "CLOSE", "task": "TW-99999", "rationale": "Gibt es nicht."},
            {"kind": "CLOSE", "task": self.done.task_key, "rationale": "Nicht Teil der Sitzung."},
            {"kind": "UPDATE", "task": self.d.task_key, "title": "tabelle", "rationale": "Ändert nichts."},
            {"kind": "LINK", "source": self.c.task_key, "target": self.c.task_key, "relation": "BLOCKS", "rationale": "Auf sich selbst."},
            {"kind": "THREAD", "tasks": [self.c.task_key], "thread": "TH-999", "rationale": "Thread fehlt."},
            {"kind": "DELETE", "task": self.c.task_key, "rationale": "Unbekannte Art."},
            {"kind": "CLOSE", "task": self.c.task_key},
        ], bg)
        self.assertEqual([s["kind"] for s in session["suggestions"]], ["MERGE"])
        self.assertEqual(session["suggestions"][0]["kind_label"], "Zusammenlegen")
        note = [m for m in session["messages"] if m["role"] == "SYSTEM"][-1]["content"]
        self.assertIn("8 Vorschlag/Vorschläge der KI wurden nicht übernommen", note)
        self.assertEqual(session["job"]["status"], "DONE")
        # nichts wurde geändert
        self.assertEqual(Task.objects.filter(status="WONT_DO").count(), 0)

    def test_answer_without_block_or_with_broken_json_changes_nothing(self, bg):
        res = self._post(BASE, {"project_id": str(self.project.id)})
        fn, *args = bg.call_args.args
        with patch("apps.tasks.grooming.call_model", return_value={"text": "Welche Tasks sind dir wichtig?", "model": "m"}):
            fn(*args)
        session = self.client.get(f"{BASE}/{res.json()['id']}").json()
        self.assertEqual((session["suggestions"], session["job"]["status"]), ([], "DONE"))
        self._post(f"{BASE}/{session['id']}/messages", {"content": "Alle."})
        fn, *args = bg.call_args.args
        with patch("apps.tasks.grooming.call_model", return_value={"text": "```grooming\n{kaputt\n```", "model": "m"}):
            fn(*args)
        session = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual(session["job"]["status"], "FAILED")
        self.assertIn("kein gültiges JSON", session["job"]["error"])

    # -- Entscheiden --------------------------------------------------------------------------

    def test_merge_keeps_one_task_and_discards_the_others_without_deleting_anything(self, bg):
        session, _ = self._start([
            {"kind": "MERGE", "keep": self.a.task_key, "merge": [self.b.task_key], "rationale": "Derselbe Filter."},
        ], bg)
        before = Task.objects.count()
        res = self._decide(session, "MERGE")
        self.assertEqual(res.status_code, 200, res.content)
        s = res.json()["suggestions"][0]
        self.assertEqual((s["state"], s["decided_by"]), ("APPLIED", "morgan"))
        self.a.refresh_from_db(); self.b.refresh_from_db()
        self.assertEqual(Task.objects.count(), before)
        self.assertEqual(self.b.status, "WONT_DO")
        self.assertIn(f"Zusammengeführt aus {self.b.task_key}: Board filtern", self.a.description)
        self.assertIn("Status-Filter bauen", self.a.description)
        self.assertEqual(self.a.tags, ["ui", "board"])
        self.assertTrue(TaskLink.objects.filter(source_task=self.b, target_task=self.a, link_type="DUPLICATES").exists())
        self.assertTrue(Comment.objects.filter(task=self.b, content__contains="zusammengelegt und verworfen").exists())
        self.assertEqual(self._decide(res.json(), "MERGE").status_code if any(x["state"] == "OPEN" for x in res.json()["suggestions"]) else 409, 409)

    def test_close_update_link_and_thread_apply_exactly_what_was_shown(self, bg):
        session, _ = self._start([
            {"kind": "CLOSE", "task": self.c.task_key, "rationale": "Export gibt es nicht mehr."},
            {"kind": "UPDATE", "task": self.d.task_key, "title": "Tabellenansicht für Tasks", "priority": "HIGH", "rationale": "Titel war unklar."},
            {"kind": "LINK", "source": self.a.task_key, "target": self.d.task_key, "relation": "BLOCKS", "rationale": "Erst der Filter."},
            {"kind": "THREAD", "tasks": [self.a.task_key, self.d.task_key], "thread": self.thread.thread_key.lower(), "rationale": "Gehört zum Board."},
        ], bg)
        update = next(s for s in session["suggestions"] if s["kind"] == "UPDATE")
        self.assertEqual((update["changes"], update["before"]), ({"title": "Tabellenansicht für Tasks", "priority": "HIGH"}, {"title": "tabelle", "priority": "LOW"}))
        for kind in ("CLOSE", "UPDATE", "LINK", "THREAD"):
            self.assertEqual(self._decide(session, kind).status_code, 200)
        for t in (self.a, self.c, self.d):
            t.refresh_from_db()
        self.assertEqual(self.c.status, "WONT_DO")
        self.assertEqual((self.d.title, self.d.priority, self.d.thread_id), ("Tabellenansicht für Tasks", "HIGH", self.thread.id))
        self.assertEqual(self.a.thread_id, self.thread.id)
        self.assertTrue(TaskLink.objects.filter(source_task=self.a, target_task=self.d, link_type="BLOCKS").exists())
        final = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual((final["open_suggestions"], final["applied_suggestions"]), (0, 4))

    def test_reject_changes_nothing_and_a_decided_suggestion_cannot_be_decided_again(self, bg):
        session, _ = self._start([{"kind": "CLOSE", "task": self.c.task_key, "rationale": "Überholt."}], bg)
        res = self._decide(session, "CLOSE", "reject")
        self.assertEqual(res.json()["suggestions"][0]["state"], "REJECTED")
        self.c.refresh_from_db()
        self.assertEqual(self.c.status, "REFINEMENT")
        sid = session["suggestions"][0]["id"]
        self.assertEqual(self._post(f"{BASE}/{session['id']}/suggestions/{sid}/apply").status_code, 409)
        self.assertEqual(self._post(f"{BASE}/{session['id']}/suggestions/gibtesnicht/apply").status_code, 404)

    def test_apply_checks_the_current_state_and_fails_visibly_without_partial_changes(self, bg):
        session, _ = self._start([
            {"kind": "MERGE", "keep": self.a.task_key, "merge": [self.b.task_key, self.c.task_key], "rationale": "Alles eins."},
            {"kind": "UPDATE", "task": self.d.task_key, "title": "Tabellenansicht", "rationale": "Klarer."},
        ], bg)
        Task.objects.filter(id=self.c.id).update(status="IN_PROGRESS")  # inzwischen begonnen
        Task.objects.filter(id=self.d.id).update(title="Tabelle (vom PO geändert)")
        res = self._decide(session, "MERGE")
        self.assertEqual(res.status_code, 200, res.content)
        merged = next(s for s in res.json()["suggestions"] if s["kind"] == "MERGE")
        self.assertEqual(merged["state"], "FAILED")
        self.assertIn("nicht mehr im offenen Backlog", merged["result"])
        self.a.refresh_from_db(); self.b.refresh_from_db()
        self.assertEqual((self.b.status, self.a.description), ("TODO", "Filter nach Status"))  # nichts halb zusammengelegt
        res = self._decide(session, "UPDATE")
        self.assertIn("inzwischen geändert", next(s for s in res.json()["suggestions"] if s["kind"] == "UPDATE")["result"])
        self.d.refresh_from_db()
        self.assertEqual(self.d.title, "Tabelle (vom PO geändert)")

    def test_mutual_block_is_refused(self, bg):
        TaskLink.objects.create(source_task=self.d, target_task=self.a, link_type="BLOCKS")
        session, _ = self._start([
            {"kind": "LINK", "source": self.a.task_key, "target": self.d.task_key, "relation": "BLOCKS", "rationale": "Umgekehrt."},
        ], bg)
        res = self._decide(session, "LINK")
        self.assertEqual(res.json()["suggestions"][0]["state"], "FAILED")
        self.assertEqual(TaskLink.objects.filter(link_type="BLOCKS").count(), 1)

    def test_new_round_replaces_open_suggestions_and_keeps_decided_ones(self, bg):
        session, _ = self._start([
            {"kind": "CLOSE", "task": self.c.task_key, "rationale": "Überholt."},
            {"kind": "UPDATE", "task": self.d.task_key, "title": "Tabellenansicht", "rationale": "Klarer."},
        ], bg)
        self._decide(session, "CLOSE", "reject")
        self.assertEqual(self._post(f"{BASE}/{session['id']}/messages", {"content": "Bitte nur noch Verknüpfungen."}).status_code, 202)
        fn, *args = bg.call_args.args
        with patch("apps.tasks.grooming.call_model", return_value=_answer([
            {"kind": "LINK", "source": self.a.task_key, "target": self.b.task_key, "relation": "RELATES_TO", "rationale": "Beide Filter."},
        ])) as model:
            fn(*args)
        self.assertIn("Bereits entschieden (nicht erneut vorschlagen):", model.call_args.args[0])
        self.assertIn(f"- CLOSE {self.c.task_key}: abgelehnt", model.call_args.args[0])
        final = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual([(s["kind"], s["state"]) for s in final["suggestions"]], [("CLOSE", "REJECTED"), ("LINK", "OPEN")])

    # -- Grenzen ------------------------------------------------------------------------------

    def test_limits_pause_orphaned_round_and_closed_session(self, bg):
        cfg = SystemSettings.get_solo()
        cfg.grooming_max_tasks = 5
        cfg.grooming_description_chars = 6
        cfg.save()
        for i in range(4):
            Task.objects.create(title=f"Mehr {i}", project=self.project)
        res = self._post(BASE, {"project_id": str(self.project.id)})
        body = res.json()
        self.assertEqual(body["task_count"], 5)
        self.assertIn("mehr als 5 offene Tasks", body["messages"][0]["content"])
        prompt = grooming.build_prompt(BacklogGroomingSession.objects.get(id=body["id"]))
        self.assertIn("  Filter…", prompt)

        BacklogGroomingSession.objects.filter(id=body["id"]).update(
            job={"status": "RUNNING", "started_at": (timezone.now() - timedelta(minutes=20)).isoformat()}
        )
        self.assertEqual(self.client.get(f"{BASE}/{body['id']}").json()["job"]["status"], "FAILED")

        closed = self._post(f"{BASE}/{body['id']}/close").json()
        self.assertEqual(closed["status"], "CLOSED")
        self.assertEqual(self._post(f"{BASE}/{body['id']}/messages", {"content": "weiter"}).status_code, 409)

        Project.objects.filter(id=self.project.id).update(is_paused=True)
        self.assertEqual(self._post(BASE, {"project_id": str(self.project.id)}).status_code, 423)
        empty = Project.objects.create(name="Leer")
        self.assertEqual(self._post(BASE, {"project_id": str(empty.id)}).status_code, 409)
