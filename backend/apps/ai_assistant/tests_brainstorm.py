"""TW-96: Brainstorming für Tasks als gespeicherte Sitzungen mit Hintergrund-Runden."""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import brainstorm_router as br
from apps.ai_assistant.models import BrainstormSession
from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import SystemSettings

BASE = "/api/v1/brainstorm/sessions"


def _worker(result=None):
    worker = MagicMock()
    worker.resolve_cli_profile.return_value = ({"id": "worker-claude", "name": "Claude"}, "claude", None)
    worker.execute_cli.return_value = result or {
        "success": True, "output": "# Filter fürs Board\n\nZiel: …", "model": "claude-code-cli · opus", "duration_ms": 4200,
    }
    return worker


@patch("apps.ai_assistant.brainstorm_router.run_in_background")
class BrainstormSessionTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(
            name="TW", repo_path="/home/runner/repos/tw", target_objective="Schnelle Planung", architectural_rules="Nur abwärtskompatibel",
        )
        self.thread = ProjectThread.objects.create(project=self.project, title="Board", objective="Übersicht behalten")

    def _post(self, url, body=None, **headers):
        return self.client.post(url, data=json.dumps(body or {}), content_type="application/json", headers=headers)

    def _create(self, **body):
        return self._post(BASE, {"project_id": str(self.project.id), **body}, **{"X-KIKokon-User": "morgan"}).json()

    def _turn(self, session_id, bg, text="Wie filtern wir das Board?", worker=None, **extra):
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=worker or _worker()) as cls:
            res = self._post(f"{BASE}/{session_id}/turns", {"text": text, "cli": "worker-claude", **extra})
            if res.status_code == 202:
                fn, *args = bg.call_args.args
                fn(*args)
        return res, cls.return_value

    def test_round_runs_in_the_background_and_the_history_stays_on_the_server(self, bg):
        session = self._create(thread_id=str(self.thread.id))
        self.assertEqual((session["state"], session["rounds"], session["created_by"]), ("IDLE", 0, "morgan"))
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()) as cls:
            res = self._post(f"{BASE}/{session['id']}/turns", {"text": "Wie filtern wir das Board?", "cli": "worker-claude", "use_repo_context": True})
            self.assertEqual(res.status_code, 202, res.content)
            self.assertEqual(res.json()["state"], "RUNNING")
            cls.return_value.execute_cli.assert_not_called()  # die Anfrage wartet nicht auf die KI
            self.assertEqual(self._post(f"{BASE}/{session['id']}/turns", {"text": "zweite"}).status_code, 409)
            fn, *args = bg.call_args.args
            fn(*args)
        call = cls.return_value.execute_cli.call_args.kwargs
        self.assertEqual((call["cli"], call["cwd"]), ("worker-claude", "/home/runner/repos/tw"))
        for expected in ("Projekt: TW", "Projekt-Ziel: Schnelle Planung", "Feature-Thread / Epic: Board", "Anweisung:\nWie filtern wir das Board?"):
            self.assertIn(expected, call["prompt"])

        got = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual((got["state"], got["rounds"], got["title"]), ("IDLE", 1, "Filter fürs Board"))
        self.assertEqual([m["role"] for m in got["messages"]], ["user", "assistant"])
        self.assertEqual(got["messages"][1]["model"], "claude-code-cli · opus")

        res, worker = self._turn(session["id"], bg, text="Bitte kürzer.")
        self.assertIn("Bisheriger Brainstorming-Verlauf:", worker.execute_cli.call_args.kwargs["prompt"])
        self.assertIn("[Runde 1 - Nutzer]\nWie filtern wir das Board?", worker.execute_cli.call_args.kwargs["prompt"])
        self.assertIn("Neue Rückfrage / Verfeinerung:\nBitte kürzer.", worker.execute_cli.call_args.kwargs["prompt"])
        self.assertIsNone(worker.execute_cli.call_args.kwargs["cwd"])  # ohne Haken kein Repo-Kontext
        self.assertEqual(self.client.get(f"{BASE}/{session['id']}").json()["rounds"], 2)

    def test_several_sessions_run_side_by_side(self, bg):
        a, b = self._create(title="A"), self._create(title="B")
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            self.assertEqual(self._post(f"{BASE}/{a['id']}/turns", {"text": "eins"}).status_code, 202)
            self.assertEqual(self._post(f"{BASE}/{b['id']}/turns", {"text": "zwei"}).status_code, 202)
        listed = {s["title"]: s for s in self.client.get(f"{BASE}?project_id={self.project.id}").json()}
        self.assertEqual((listed["A"]["state"], listed["B"]["state"]), ("RUNNING", "RUNNING"))
        self.assertEqual(self.client.get(f"{BASE}?project_id=00000000-0000-0000-0000-000000000009").json(), [])

    def test_failed_round_keeps_the_input_and_can_be_repeated_without_a_duplicate(self, bg):
        session = self._create()
        res, _ = self._turn(session["id"], bg, worker=_worker({"success": False, "error": "Zeitüberschreitung nach 600s."}))
        got = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual((got["state"], got["rounds"]), ("FAILED", 1))
        self.assertIn("Zeitüberschreitung", got["error"])
        self.assertEqual(got["messages"][-1]["text"], "Wie filtern wir das Board?")

        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()) as cls:
            res = self._post(f"{BASE}/{session['id']}/retry?cli=worker-claude")
            self.assertEqual(res.status_code, 202, res.content)
            fn, *args = bg.call_args.args
            fn(*args)
        prompt = cls.return_value.execute_cli.call_args.kwargs["prompt"]
        self.assertIn("Anweisung:\nWie filtern wir das Board?", prompt)
        self.assertNotIn("Bisheriger Brainstorming-Verlauf", prompt)
        got = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual((got["state"], [m["role"] for m in got["messages"]]), ("IDLE", ["user", "assistant"]))
        self.assertEqual(self._post(f"{BASE}/{session['id']}/retry").status_code, 409)

    def test_orphaned_round_fails_after_the_configured_limit(self, bg):
        cfg = SystemSettings.get_solo()
        cfg.brainstorm_timeout_minutes = 5
        cfg.save()
        session = self._create()
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            self._post(f"{BASE}/{session['id']}/turns", {"text": "eins"})
        BrainstormSession.objects.filter(id=session["id"]).update(run_started_at=timezone.now() - timedelta(minutes=7))
        self.assertEqual(self.client.get(f"{BASE}/{session['id']}").json()["state"], "RUNNING")
        BrainstormSession.objects.filter(id=session["id"]).update(run_started_at=timezone.now() - timedelta(minutes=9))
        got = self.client.get(f"{BASE}/{session['id']}").json()
        self.assertEqual(got["state"], "FAILED")
        self.assertIn("nicht abgeschlossen", got["error"])
        # ein spät eintreffendes Ergebnis der alten Runde wird verworfen
        fn, *args = bg.call_args.args
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            fn(*args)
        self.assertEqual(self.client.get(f"{BASE}/{session['id']}").json()["rounds"], 1)
        self.assertEqual(len(self.client.get(f"{BASE}/{session['id']}").json()["messages"]), 1)

    def test_cancel_frees_the_session_and_discards_the_late_result(self, bg):
        session = self._create()
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            self._post(f"{BASE}/{session['id']}/turns", {"text": "eins"})
            self.assertEqual(self.client.delete(f"{BASE}/{session['id']}").status_code, 409)
            self.assertEqual(self._post(f"{BASE}/{session['id']}/cancel").json()["state"], "FAILED")
            fn, *args = bg.call_args.args
            fn(*args)
        self.assertEqual(len(self.client.get(f"{BASE}/{session['id']}").json()["messages"]), 1)
        self.assertEqual(self.client.delete(f"{BASE}/{session['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"{BASE}/{session['id']}").status_code, 404)

    def test_guards_pause_unknown_profile_empty_input_and_archive(self, bg):
        session = self._create()
        self.assertEqual(self._post(f"{BASE}/{session['id']}/turns", {"text": "  "}).status_code, 400)
        bad = _worker()
        bad.resolve_cli_profile.return_value = (None, "", "Unbekanntes Worker-Profil oder CLI: x.")
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=bad):
            self.assertEqual(self._post(f"{BASE}/{session['id']}/turns", {"text": "eins", "cli": "x"}).status_code, 400)
        Project.objects.filter(id=self.project.id).update(is_paused=True)
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            self.assertEqual(self._post(f"{BASE}/{session['id']}/turns", {"text": "eins"}).status_code, 423)
        Project.objects.filter(id=self.project.id).update(is_paused=False)
        self.assertEqual(BrainstormSession.objects.get(id=session["id"]).messages, [])
        bg.assert_not_called()

        res = self.client.put(f"{BASE}/{session['id']}", json.dumps({"title": "Umbenannt", "is_archived": True}), content_type="application/json")
        self.assertEqual((res.json()["title"], res.json()["is_archived"]), ("Umbenannt", True))
        self.assertEqual(self.client.get(BASE).json(), [])
        self.assertEqual(len(self.client.get(f"{BASE}?include_archived=true").json()), 1)
        with patch("apps.ai_assistant.worker_service.WorkerService", return_value=_worker()):
            self.assertEqual(self._post(f"{BASE}/{session['id']}/turns", {"text": "eins"}).status_code, 409)

    def test_session_can_start_from_a_finished_round_of_the_prompt_history(self, bg):
        session = self._create(seed={"user_text": "Alter Auftrag", "assistant_text": "## Alter Entwurf\nInhalt", "model": "worker-agy-cli", "duration_ms": 900})
        self.assertEqual((session["rounds"], session["title"], session["state"]), (1, "Alter Entwurf", "IDLE"))
        res, worker = self._turn(session["id"], bg, text="Weiter damit.")
        self.assertEqual(res.status_code, 202, res.content)
        self.assertIn("[Runde 1 - Nutzer]\nAlter Auftrag", worker.execute_cli.call_args.kwargs["prompt"])

    def test_documents_and_image_names_go_into_the_prompt_and_long_history_is_cut(self, bg):
        session = self._create()
        res, worker = self._turn(session["id"], bg, text="", docs=[{"name": "Lastenheft.md", "content": "Kapitel 1"}], image_names=["flipchart.png"])
        self.assertEqual(res.status_code, 202, res.content)
        prompt = worker.execute_cli.call_args.kwargs["prompt"]
        self.assertIn("--- Angehängtes Dokument: Lastenheft.md (9 Zeichen) ---\nKapitel 1", prompt)
        self.assertIn("[Angehängter Screenshot/Bild: flipchart.png]", prompt)
        self.assertIn("Bitte analysiere das angehängte Dokument", prompt)
        stored = self.client.get(f"{BASE}/{session['id']}").json()["messages"][0]
        self.assertEqual((stored["doc_names"], stored["image_names"]), (["Lastenheft.md"], ["flipchart.png"]))
        self.assertNotIn("Kapitel 1", json.dumps(stored))  # der Dokumentinhalt wird nicht im Verlauf gespeichert

        big = BrainstormSession.objects.get(id=session["id"])
        big.messages = [{"role": "user", "text": "alt " + "x" * 50000}, {"role": "assistant", "text": "y" * 50000},
                        {"role": "user", "text": "jung"}, {"role": "assistant", "text": "Antwort"}]
        big.save()
        prompt = br.build_prompt(big, "weiter", [], [])
        self.assertIn("[… ältere Runden gekürzt]", prompt)
        self.assertIn("[Runde 2 - Nutzer]\njung", prompt)
        self.assertNotIn("alt xxx", prompt)
