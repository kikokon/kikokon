"""Von Hand mitgegebene Dateien im Konzept-Chat: suchen, merken, Vorrang im Prompt, Anzeige des Gelesenen."""
import json
from unittest.mock import MagicMock, patch

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.ai_assistant import concept_service as svc
from apps.projects.models import Project, ProjectThread, ThreadConversationMessage
from apps.system_settings.models import SystemSettings
from config.test_client import ApiReader

FORGEJO = "http://forgejo.test:3030"
FILES = [
    "README.md",
    "backend/metrics.py",
    "backend/geheim/api_token.py",
    "deploy/waechter/README.md",
    "deploy/waechter/compose.yml",
    "deploy/waechter/grafana/tafel.json",
    "docs/betrieb.md",
    "docs/ablauf.md",
    "logo.png",
]


def _resp(data, status=200):
    r = MagicMock(status_code=status)
    r.json.return_value = data
    r.raise_for_status.return_value = None
    return r


def _request(paths=(), search=()):
    return "```dateien\n" + json.dumps({"paths": list(paths), "search": list(search)}) + "\n```"


def _tree(paths):
    return {"tree": [{"type": "blob", "path": p} for p in paths], "truncated": False}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class ConceptFilesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = ApiReader(HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER")
        self.project = Project.objects.create(
            name="Beispiel", repo_path="/srv/repos/beispiel", git_url=f"{FORGEJO}/team/beispiel.git"
        )
        self.thread = ProjectThread.objects.create(
            project=self.project, title="Überwachung", thread_kind="CONCEPT", ai_provider="worker-claude"
        )
        self.url = f"/api/v1/concepts/{self.thread.id}"

    def _put_paths(self, paths):
        return self.client.put(f"{self.url}/context-paths", data=json.dumps({"paths": paths}), content_type="application/json")

    def _forgejo(self, url, **_):
        return _resp(_tree(FILES)) if "/git/trees/" in url else _resp({"default_branch": "main"})

    def _search(self, q):
        return self.client.get(f"{self.url}/repo-files", {"q": q})

    def _send(self, text="Wie geht es weiter?", contents=None, answers=("ok",), retry=False):
        """Eine Runde mit gemocktem Worker; liefert (Antwort, gelesene Pfade, Prompt)."""
        read = []

        def worker_post(url, json=None, **_):
            if url.endswith("/repo/file-tree"):
                return _resp({"success": True, "commit_sha": "a" * 40, "files": [{"path": p} for p in FILES]})
            read.extend(json["paths"])
            return _resp({"files": [
                {"path": p, "content": (contents or {}).get(p, f"Inhalt von {p}")} for p in json["paths"]
            ]})

        with patch("apps.ai_assistant.repo_context.requests.post", side_effect=worker_post), patch(
            "apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}
        ), patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)), patch(
            "apps.ai_assistant.worker_service.WorkerService.execute_cli",
            side_effect=[
                {"success": True, "output": a, "model": "worker-claude-cli", "duration_ms": 1}
                if isinstance(a, str) else a for a in answers
            ],
        ) as cli:
            r = self.client.post(
                f"{self.url}/{'retry' if retry else 'messages'}",
                data=json.dumps({} if retry else {"text": text}), content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content)
        self.prompts = [call.kwargs["prompt"] for call in cli.call_args_list]
        return r.json(), read, cli.call_args.kwargs["prompt"]

    # --- Repo fehlt auf dem Worker --------------------------------------------

    def _send_without_clone(self, ensure, answers=("Idee ohne Code",)):
        """Eine Runde, bei der der Worker den Repo-Ordner nicht kennt (HTTP 400 wie im Agenten)."""
        cloned = []

        def worker_post(url, json=None, **_):
            if url.endswith("/repo/ensure"):
                cloned.append(json["repo_path"])
                return _resp(*ensure)
            if cloned and ensure[1] == 200:
                return _resp({"success": True, "commit_sha": "a" * 40, "files": [{"path": "README.md"}], "message": ""}
                             if url.endswith("/repo/file-tree") else {"files": [{"path": "README.md", "content": "Hallo"}]})
            bad = _resp({"success": False, "message": "repo_path ungültig oder nicht erlaubt"}, 400)
            bad.raise_for_status.side_effect = requests.HTTPError("400")
            return bad

        with patch("requests.post", side_effect=worker_post), patch(
            "apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}
        ), patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)), patch(
            "apps.ai_assistant.worker_service.WorkerService.execute_cli",
            side_effect=[{"success": True, "output": a, "model": "worker-claude-cli", "duration_ms": 1} for a in answers],
        ) as cli:
            r = self.client.post(f"{self.url}/messages", data=json.dumps({"text": "Neue App"}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(cloned, ["/srv/repos/beispiel"])
        return r.json(), cli

    def test_round_runs_without_repo_and_names_the_reason(self):
        for provider in ("worker-claude", "worker-codex"):
            with self.subTest(provider):
                ProjectThread.objects.filter(id=self.thread.id).update(ai_provider=provider)
                data, cli = self._send_without_clone(({"success": False, "message": "Git-Ziel ist nicht freigegeben."}, 400))
                self.assertEqual(data["job"]["status"], "DONE")
                self.assertIn("Git-Ziel ist nicht freigegeben.", data["job"]["repo_unavailable"])
                self.assertIsNone(cli.call_args.kwargs["cwd"])
                self.assertIn("Git-Ziel ist nicht freigegeben.", cli.call_args.kwargs["prompt"])
                self.assertNotIn("Lies Dateien im Projekt-Repo selbst", cli.call_args.kwargs["prompt"])

    def test_missing_clone_is_created_and_used(self):
        data, cli = self._send_without_clone(({"success": True, "cloned": True}, 200))
        self.assertNotIn("repo_unavailable", data["job"])
        self.assertEqual(cli.call_args.kwargs["cwd"], "/srv/repos/beispiel")

    def test_file_request_without_repo_is_not_repeated(self):
        data, cli = self._send_without_clone(
            ({"success": False, "message": "abgelehnt"}, 400), answers=(_request(["README.md"]),)
        )
        self.assertEqual(cli.call_count, 1)
        self.assertIn("auf dem Worker nicht lesbar", data["messages"][-1]["content"])

    # --- Suchen -------------------------------------------------------------

    @patch("apps.ai_assistant.inventory_context.requests.get")
    def test_search_finds_folders_and_files_without_secrets(self, get):
        get.side_effect = self._forgejo
        self.assertEqual(self._search("Wächter").json()["items"], [
            "deploy/waechter/", "deploy/waechter/grafana/",
            "deploy/waechter/README.md", "deploy/waechter/compose.yml", "deploy/waechter/grafana/tafel.json",
        ])
        self.assertEqual(self._search("token").json()["items"], [])
        self.assertEqual(self._search("logo").json()["items"], [])
        self.assertEqual(len([c for c in get.call_args_list if "/git/trees/" in c.args[0]]), 1)  # danach aus dem Zwischenspeicher

    @patch("apps.projects.code_map._scan_via_worker", return_value={"success": False, "message": "Worker schläft."})
    @patch("apps.ai_assistant.inventory_context.requests.get", side_effect=requests.ConnectionError("weg"))
    def test_search_names_the_reason_when_no_list_is_available(self, _get, _scan):
        data = self._search("metrics").json()
        self.assertEqual(data["items"], [])
        self.assertIn("nicht abrufbar", data["message"])

    # --- Merken -------------------------------------------------------------

    def test_selection_is_stored_and_validated(self):
        r = self._put_paths(["deploy/waechter/", "backend/metrics.py", "backend/metrics.py"])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["context_paths"], ["deploy/waechter/", "backend/metrics.py"])
        for bad in ("../etc/passwd", "/etc/hosts", ".env", "backend/geheim/api_token.py", " "):
            self.assertEqual(self._put_paths([bad]).status_code, 400, bad)
        self.assertEqual(self._put_paths([f"docs/{i}.md" for i in range(9)]).status_code, 422)
        self.thread.refresh_from_db()
        self.assertEqual(self.thread.concept_context_paths, ["deploy/waechter/", "backend/metrics.py"])

    # --- Vorrang und Anzeige ------------------------------------------------

    def test_chosen_files_come_first_in_every_round(self):
        self._put_paths(["docs/betrieb.md", "deploy/waechter/"])
        for _ in range(2):
            data, read, prompt = self._send("Was steht in ablauf.md?")
            self.assertEqual(read[0], "docs/betrieb.md")
            self.assertEqual(read[1], "deploy/waechter/README.md")
            self.assertIn("docs/ablauf.md", read)
            self.assertIn("Inhalt von docs/betrieb.md", prompt)
            self.assertEqual(data["context_paths"], ["docs/betrieb.md", "deploy/waechter/"])

    def test_chosen_file_survives_a_long_history(self):
        self._put_paths(["docs/betrieb.md"])
        for i in range(4):
            ThreadConversationMessage.objects.create(thread=self.thread, role="USER", content=f"Runde {i} " + "alt " * 7000)
        with patch("apps.ai_assistant.concept_service.maybe_summarize", return_value=False):
            data, _, prompt = self._send(contents={"docs/betrieb.md": "Anfang " + "x" * 9000 + " Ende-Betrieb"})
        self.assertIn("Ende-Betrieb", prompt)
        self.assertLessEqual(len(prompt.encode("utf-8")), 100000)
        self.assertIn({"path": "docs/betrieb.md", "cut": False}, data["job"]["repo_files"])

    def test_round_reports_what_was_read_and_what_is_missing(self):
        self._put_paths(["docs/gibtsnicht.md", "docs/betrieb.md"])
        data, _, prompt = self._send()
        shown = [f["path"] for f in data["job"]["repo_files"]]
        self.assertEqual(shown[0], "docs/betrieb.md")
        for path in shown:
            self.assertIn(f"--- {path} ---", prompt)
        self.assertEqual(data["job"]["repo_missing"], ["docs/gibtsnicht.md"])

    def test_cut_files_are_reported_as_cut_or_left_out(self):
        from apps.ai_assistant.repo_context import files_in_prompt

        full = "Kopf\n--- a.py ---\n" + "a\n" * 50 + "--- b.py ---\n" + "b\n" * 50 + "--- c.py ---\nc"
        kept = full[: full.index("b\nb") + 10] + "\n[… gekürzt]"
        self.assertEqual(files_in_prompt(["a.py", "b.py", "c.py"], full, kept),
                         [{"path": "a.py", "cut": False}, {"path": "b.py", "cut": True}])
        self.assertEqual(files_in_prompt(["a.py"], full, ""), [])

    # --- Die KI fordert Dateien an -------------------------------------------

    def test_requested_file_is_loaded_and_the_round_repeated(self):
        data, _, _ = self._send(answers=[_request(["docs/ablauf.md"]), "Laut Ablauf gilt X."])
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("Inhalt von docs/ablauf.md", self.prompts[1])
        self.assertIn("docs/ablauf.md", self.prompts[1].split("NACHGELADEN")[1])
        self.assertEqual([m["content"] for m in data["messages"]], ["Wie geht es weiter?", "Laut Ablauf gilt X."])
        self.assertEqual(data["messages"][1]["duration_ms"], 2)
        self.assertEqual(data["job"]["repo_requested"], ["docs/ablauf.md"])

    def test_search_words_find_files_by_name(self):
        self._send(answers=[_request(search=["tafel"]), "fertig"])
        self.assertIn("Inhalt von deploy/waechter/grafana/tafel.json", self.prompts[1])

    def test_at_most_two_repeats_then_the_gap_is_named(self):
        ask = _request(["docs/ablauf.md"])
        data, _, _ = self._send(answers=[ask, ask, ask, ask])
        self.assertEqual(len(self.prompts), 3)
        self.assertIn("```dateien", self.prompts[0])
        self.assertNotIn("```dateien", self.prompts[2])
        answer = data["messages"][1]["content"]
        self.assertNotIn("```dateien", answer)
        self.assertIn("docs/ablauf.md", answer)
        self.assertEqual(data["job"]["status"], "DONE")

    def test_answer_text_of_the_last_round_is_kept_without_the_block(self):
        ask = _request(["docs/ablauf.md"])
        data, _, _ = self._send(answers=[ask, ask, "Meine Einschätzung.\n" + ask])
        self.assertEqual(data["messages"][1]["content"], "Meine Einschätzung.")

    def test_secrets_and_unknown_files_are_not_loaded_but_named(self):
        _, read, _ = self._send(answers=[_request(["backend/geheim/api_token.py", "../x.py", "docs/fehlt.md"]), "fertig"])
        self.assertNotIn("../x.py", read)
        self.assertNotIn("backend/geheim/api_token.py", read)
        self.assertIn("docs/fehlt.md", self.prompts[1].split("nicht gefunden")[1].splitlines()[0])

    def test_requests_and_chosen_files_share_the_first_places(self):
        self._put_paths(["docs/betrieb.md", "backend/metrics.py"])
        _, read, _ = self._send(answers=[_request(["docs/ablauf.md"]), "fertig"])
        second_round = read[len(read) // 2:]
        self.assertEqual(second_round[:3], ["docs/ablauf.md", "docs/betrieb.md", "backend/metrics.py"])

    def test_broken_block_is_not_a_request(self):
        data, _, _ = self._send(answers=["Antwort\n```dateien\nkein json\n```"])
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(data["messages"][1]["content"], "Antwort")

    def test_can_be_switched_off_and_needs_repo_context(self):
        cfg = SystemSettings.get_solo()
        cfg.concept_file_requests_max = 0
        cfg.save()
        self._send()
        self.assertNotIn("```dateien", self.prompts[0])
        cfg.concept_file_requests_max = 2
        cfg.save()
        self.thread.concept_use_repo_context = False
        self.thread.save()
        self._send()
        self.assertNotIn("```dateien", self.prompts[0])

    def test_other_model_in_the_repeat_is_rejected(self):
        other = {"success": True, "output": "Antwort", "model": "anderes-modell", "duration_ms": 1}
        data, _, _ = self._send(answers=[_request(["docs/ablauf.md"]), other])
        self.assertEqual((data["job"]["status"], data["job"]["error_code"]), ("FAILED", 409))
        self.assertEqual(data["messages"], [])

    def test_each_repeat_extends_the_time_limit_and_is_visible(self):
        """Drei Läufe zu je 10 Minuten überschreiten die Frist von 15 Minuten, nach der ein Lauf als abgebrochen gilt."""
        old = "2026-01-01T00:00:00+00:00"
        self.thread.concept_job = {"status": "RUNNING", "kind": "message", "started_at": old}
        self.thread.save()
        svc._note_repeat(self.thread, 1)
        self.thread.refresh_from_db()
        self.assertGreater(self.thread.concept_job["started_at"], old)
        self.assertEqual((self.thread.concept_job["status"], self.thread.concept_job["repeat"]), ("RUNNING", 1))

    # --- Mit mehr Kontext wiederholen -----------------------------------------

    def test_retry_asks_the_same_question_and_replaces_the_answer(self):
        self._send("Erste Frage", answers=["Erste Antwort"])
        self._send("Was steht im Betrieb?", answers=["Das weiß ich nicht."])
        before = list(self.thread.conversation.values_list("id", flat=True))
        self._put_paths(["docs/betrieb.md"])
        data, read, prompt = self._send(retry=True, answers=["Im Betrieb steht Y."])
        self.assertEqual(read[0], "docs/betrieb.md")
        self.assertEqual(prompt.count("Was steht im Betrieb?"), 1)
        self.assertNotIn("Das weiß ich nicht.", prompt)
        self.assertIn("Erste Antwort", prompt)
        self.assertEqual([m["content"] for m in data["messages"]],
                         ["Erste Frage", "Erste Antwort", "Was steht im Betrieb?", "Im Betrieb steht Y."])
        self.assertEqual(list(self.thread.conversation.values_list("id", flat=True)), before)
        self.assertEqual((data["job"]["status"], data["job"]["kind"]), ("DONE", "retry"))

    def test_failed_retry_keeps_the_old_answer(self):
        self._send(answers=["Alte Antwort"])
        failed = {"success": False, "error": "CLI abgebrochen"}
        data, _, _ = self._send(retry=True, answers=[failed])
        self.assertEqual(data["job"]["status"], "FAILED")
        self.assertEqual(data["messages"][1]["content"], "Alte Antwort")

    def test_retry_uses_the_repo_even_if_it_was_switched_off(self):
        self.thread.concept_use_repo_context = False
        self.thread.save()
        self._send()
        _, read, _ = self._send(retry=True)
        self.assertTrue(read)

    def _retry_status(self):
        return self.client.post(f"{self.url}/retry", data="{}", content_type="application/json").status_code

    def test_retry_needs_an_answer_a_repo_and_no_executed_action(self):
        self.assertEqual(self._retry_status(), 400)
        self._send()
        answer = self.thread.conversation.get(role="ASSISTANT")
        answer.executed_actions = [{"index": 0, "ok": True}]
        answer.save()
        self.assertEqual(self._retry_status(), 409)
        answer.executed_actions = []
        answer.save()
        self.project.repo_path = ""
        self.project.save()
        self.assertEqual(self._retry_status(), 400)
