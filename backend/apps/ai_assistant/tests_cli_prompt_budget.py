from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.ai_assistant import concept_service as svc


def _b(s: str) -> int:
    return len(s.encode("utf-8"))


class CliPromptBudgetTests(SimpleTestCase):
    def test_small_prompt_is_unchanged(self):
        out = svc.fit_cli_prompt("SYS", "Frage", ["Repo", "Inventar"], 100000)
        self.assertEqual(out, "Frage\n\nRepo\n\nInventar")

    def test_extras_are_cut_fairly_and_stay_under_limit(self):
        repo = "=== REPO-KONTEXT ===\n" + "ä" * 80000
        inv = "=== INVENTAR ===\n" + "x" * 5000
        out = svc.fit_cli_prompt("SYS" * 100, "Verlauf\n=== NEUE NACHRICHT ===\nWie weiter?", [repo, inv], 60000)
        self.assertLessEqual(_b("SYS" * 100) + 2 + _b(out), 60000)
        self.assertIn("Wie weiter?", out)
        self.assertIn("x" * 5000, out)  # kleines Inventar bleibt ganz
        self.assertIn("=== REPO-KONTEXT ===", out)
        self.assertIn("gekürzt", out)

    def test_huge_history_keeps_new_message_at_the_end(self):
        history = "alt " * 60000 + "\n=== NEUE NACHRICHT ===\nBitte Stromspitzen prüfen"
        out = svc.fit_cli_prompt("S", history, ["R" * 50000], 100000)
        self.assertLessEqual(_b("S") + 2 + _b(out), 100000)
        self.assertTrue(out.split("\n\n")[0].endswith("Bitte Stromspitzen prüfen"))

    def test_chosen_repos_go_first_and_general_context_is_cut(self):
        repos = [f"=== VERWANDTE ANWENDUNG „{n}“ ===\n" + n * 17000 for n in "AB"]
        for history in (10000, 60000, 300000):
            with self.subTest(history=history):
                user = "v" * history + "\nNeue Frage"
                text, kept, general = svc.fit_cli_parts("S" * 12000, user, ["R" * 50000, "I" * 32000], 100000, repos)
                self.assertEqual(kept, repos)
                self.assertTrue(text.endswith("Neue Frage"))
                total = 12000 + 2 + _b("\n\n".join(t for t in [text, *kept, *general] if t))
                self.assertLessEqual(total, 100000)

    def test_limit_holds_when_almost_nothing_fits(self):
        out = svc.fit_cli_prompt("S" * 97000, "v" * 9000, ["R" * 5000], 100000, ["A" * 5000])
        self.assertLessEqual(97000 + 2 + _b(out), 100000)

    def test_report_names_cut_and_dropped_repos(self):
        repo = {"name": "A", "status": "ok", "reason": "", "files": ["a.sql", "b.sql"], "text": "Kopf\n--- a.sql ---\nx\n--- b.sql ---\ny"}
        cut = svc.related_repo_report([repo, repo], ["Kopf\n--- a.sql ---\nx", ""])
        self.assertEqual([(r["status"], r["files"]) for r in cut], [("cut", ["a.sql"]), ("dropped", [])])

    @patch("apps.ai_assistant.inventory_context.build_inventory_context", return_value="=== INVENTAR ===\n" + "i" * 90000)
    @patch("apps.ai_assistant.repo_context.build_concept_repo_context", return_value="=== REPO ===\n" + "r" * 90000)
    @patch("apps.ai_assistant.concept_service._cli_prompt_max_bytes", return_value=100000)
    def test_cli_call_gets_bounded_prompt(self, _max, _repo, _inv):
        thread = SimpleNamespace(
            ai_provider="worker-claude", ai_model="", thread_key="TH-29", thread_kind="CONCEPT",
            project=SimpleNamespace(repo_path="/home/runner/repos/x"),
        )
        with patch("apps.ai_assistant.worker_service.WorkerService.execute_cli",
                   return_value={"success": True, "output": "ok"}) as cli:
            try:
                svc.call_model(thread, "SYS", "Neue Frage", use_repo_context=True)
            except Exception:  # noqa: BLE001 - nur der übergebene Prompt interessiert hier
                pass
        prompt = cli.call_args.kwargs["prompt"]
        self.assertLessEqual(_b(prompt), 100000)
        self.assertIn("Neue Frage", prompt)
        self.assertIn("=== REPO ===", prompt)
        self.assertIn("=== INVENTAR ===", prompt)
