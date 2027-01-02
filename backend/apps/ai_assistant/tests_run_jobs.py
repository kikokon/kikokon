"""KI-Läufe als Jobs auf dem Worker: Bewertung, Abfrage, Wiederaufnahme nach Neustart."""
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import requests
from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant import worker_service as worker_module
from apps.ai_assistant import router as ai_router
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import AgentExecutionRun, PromptLog
from apps.ai_assistant.schemas import AgentExecutionRunOut
from apps.ai_assistant.run_outcome import classify_run, extract_test_evidence, is_failed_test_evidence
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


def _resp(status=200, data=None):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = data if data is not None else {}
    return resp


class ClassifyRunTests(SimpleTestCase):
    def test_clean_run_with_changes_is_success(self):
        verdict = classify_run(ok=True, cli_outcome="OK", output="fertig", write_run=True, has_changes=True)
        self.assertEqual(verdict["status"], "SUCCESS")
        self.assertTrue(verdict["usable"])

    def test_timeout_with_changes_is_warning_not_failure(self):
        # TW-137: fertiger Code im Worktree, die CLI lief ins Zeitlimit
        verdict = classify_run(ok=False, cli_outcome="ZEITLIMIT", output="", write_run=True, has_changes=True)
        self.assertEqual(verdict["status"], "WARNING")
        self.assertEqual(verdict["cli_outcome"], "ZEITLIMIT")
        self.assertIn("nicht sauber beendet", verdict["title"])
        self.assertFalse(verdict["usable"])

    def test_timeout_without_changes_is_failure(self):
        verdict = classify_run(ok=False, cli_outcome="ZEITLIMIT", output="", write_run=True, has_changes=False)
        self.assertEqual(verdict["status"], "FAILED")

    def test_interrupted_with_changes_is_warning(self):
        verdict = classify_run(ok=False, cli_outcome="UNTERBROCHEN", output="", write_run=True, has_changes=True)
        self.assertEqual(verdict["status"], "WARNING")

    def test_clean_run_without_changes_is_warning(self):
        # TW-133: Exit-Code 0, aber nichts geändert
        verdict = classify_run(ok=True, cli_outcome="OK", output="Alles erledigt.", write_run=True, has_changes=False)
        self.assertEqual(verdict["status"], "WARNING")
        self.assertIn("Keine Änderung", verdict["title"])

    def test_read_only_sandbox_without_changes_is_failure(self):
        # TH-30: Die CLI meldet einen schreibgeschützten Sandbox-Modus und ändert nichts
        verdict = classify_run(
            ok=True, cli_outcome="OK", write_run=True, has_changes=False,
            output="I cannot write files: the sandbox is read-only mode.",
        )
        self.assertEqual(verdict["status"], "FAILED")
        self.assertEqual(verdict["cli_outcome"], "KEINE_SCHREIBRECHTE")
        self.assertFalse(verdict["usable"])

    def test_hung_after_output_counts_as_result(self):
        # agy -p: Ergebnis ausgegeben, Prozess beendet sich nicht
        verdict = classify_run(ok=False, cli_outcome="HING", output="Analyse: …", write_run=False, has_changes=None)
        self.assertEqual(verdict["status"], "SUCCESS")
        self.assertTrue(verdict["usable"])
        self.assertEqual(verdict["cli_outcome"], "HING")

    def test_hung_without_output_is_failure(self):
        verdict = classify_run(ok=False, cli_outcome="HING", output="", write_run=False, has_changes=None)
        self.assertEqual(verdict["status"], "FAILED")

    def test_hung_write_run_with_changes_is_success(self):
        verdict = classify_run(ok=False, cli_outcome="HING", output="Umsetzung fertig", write_run=True, has_changes=True)
        self.assertEqual(verdict["status"], "SUCCESS")

    def test_read_only_run_is_judged_by_cli_alone(self):
        self.assertEqual(
            classify_run(ok=True, cli_outcome="OK", output="x", write_run=False, has_changes=None)["status"], "SUCCESS"
        )
        self.assertEqual(
            classify_run(ok=False, cli_outcome="FEHLER", output="", write_run=False, has_changes=None)["status"], "FAILED"
        )

    def test_unknown_worktree_state_falls_back_to_cli(self):
        verdict = classify_run(ok=True, cli_outcome="OK", output="x", write_run=True, has_changes=None)
        self.assertEqual(verdict["status"], "SUCCESS")

    def test_failed_run_with_changes_points_to_diff(self):
        verdict = classify_run(ok=False, cli_outcome="FEHLER", output="", write_run=True, has_changes=True)
        self.assertEqual(verdict["status"], "FAILED")
        self.assertIn("Änderungen", verdict["title"])


class QuotaPauseTests(SimpleTestCase):
    QUOTA = "error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 59h36m59s."

    def test_quota_error_is_a_pause_not_a_failure(self):
        observed_at = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        verdict = classify_run(
            ok=False, cli_outcome="FEHLER", output="", write_run=True, has_changes=False, error_text=self.QUOTA,
            observed_at=observed_at,
        )
        self.assertEqual(verdict["status"], "WARNING")
        self.assertEqual(verdict["cli_outcome"], "KONTINGENT")
        self.assertEqual(verdict["title"], "Kontingentpause")
        self.assertIn("Reset in 59h36m59s", verdict["detail"])
        self.assertEqual(verdict["quota_reset_at"], observed_at + timedelta(hours=59, minutes=36, seconds=59))
        self.assertIn("Erneut versuchen", verdict["detail"])
        self.assertFalse(verdict["usable"])

    def test_pause_keeps_existing_changes(self):
        verdict = classify_run(
            ok=False, cli_outcome="FEHLER", output="", write_run=True, has_changes=True, error_text=self.QUOTA
        )
        self.assertEqual(verdict["cli_outcome"], "KONTINGENT")
        self.assertIn("bleiben erhalten", verdict["detail"])

    def test_read_only_run_pauses_too(self):
        verdict = classify_run(
            ok=False, cli_outcome="FEHLER", output="", write_run=False, has_changes=None,
            error_text="Claude usage limit reached. Your limit resets at 5pm.",
        )
        self.assertEqual(verdict["cli_outcome"], "KONTINGENT")
        self.assertIn("Reset um 5pm", verdict["detail"])

    def test_successful_run_that_mentions_quota_is_no_pause(self):
        verdict = classify_run(
            ok=True, cli_outcome="OK", output="Ich habe das Feld quota ergänzt.", write_run=True, has_changes=True,
            error_text="",
        )
        self.assertEqual(verdict["status"], "SUCCESS")
        self.assertEqual(verdict["cli_outcome"], "OK")

    def test_timeout_is_not_a_pause(self):
        verdict = classify_run(
            ok=False, cli_outcome="ZEITLIMIT", output="", write_run=True, has_changes=False, error_text=self.QUOTA
        )
        self.assertEqual(verdict["cli_outcome"], "ZEITLIMIT")
        self.assertEqual(verdict["status"], "FAILED")

    def test_quota_word_far_before_the_end_is_ignored(self):
        text = "Der Task behandelt quota-Regeln. " + "x" * 3000 + " Segmentation fault"
        verdict = classify_run(ok=False, cli_outcome="FEHLER", output="", write_run=False, has_changes=None, error_text=text)
        self.assertEqual(verdict["status"], "FAILED")
        self.assertEqual(verdict["cli_outcome"], "FEHLER")

    def test_other_failure_stays_a_failure(self):
        verdict = classify_run(
            ok=False, cli_outcome="FEHLER", output="", write_run=False, has_changes=None, error_text="command not found"
        )
        self.assertEqual(verdict["status"], "FAILED")


class TestEvidenceTests(SimpleTestCase):
    def test_django_result(self):
        out = "…\nRan 412 tests in 38.120s\n\nOK (skipped=3)\nFertig."
        self.assertEqual(extract_test_evidence(out), "Ran 412 tests in 38.120s OK (skipped=3)")

    def test_last_result_wins(self):
        out = "Ran 5 tests in 0.1s\n\nFAILED (failures=1)\n…\n Tests  96 passed (96)\n"
        self.assertEqual(extract_test_evidence(out), "Tests 96 passed (96)")

    def test_test_results_in_markdown_summaries(self):
        examples = (
            ("- `python manage.py test` → `Ran 1040 tests … OK`", "Ran 1040 tests … OK"),
            ("1. **Django:** `Ran 1 test in 0.125s OK`.", "Ran 1 test in 0.125s OK"),
            ("- `Ran 5 tests in 1.2s\n\nFAILED (failures=1)`", "Ran 5 tests in 1.2s FAILED (failures=1)"),
            ("- Vitest: **Tests** `12 passed (12)`", "Tests 12 passed (12)"),
            ("- Vitest: `Tests 1 failed | 11 passed (12)`", "Tests 1 failed | 11 passed (12)"),
            ("- pytest: `14 passed, 1 skipped in 0.23s`", "14 passed, 1 skipped in 0.23s"),
            ("- `pytest` → `14 passed`", "14 passed"),
            ("- `14 passed, 1 failed in 0.23s`", "14 passed, 1 failed in 0.23s"),
            ("- `=== 1 failed, 14 passed in 0.23s ===`", "=== 1 failed, 14 passed in 0.23s ==="),
            # Ergebnis und Status in deutschen Anführungszeichen, getrennt durch „/“ (TW-378)
            (
                "- `python manage.py test`: „Ran 1427 tests in 118.975s“ / „OK“",
                "Ran 1427 tests in 118.975s / OK",
            ),
            ("(`Ran 5 tests in 0.101s` / `FAILED (failures=3)`)", "Ran 5 tests in 0.101s / FAILED (failures=3)"),
            ('- "Ran 7 tests in 0.5s" | "OK"', "Ran 7 tests in 0.5s | OK"),
        )
        for summary, expected in examples:
            with self.subTest(summary=summary):
                self.assertEqual(extract_test_evidence(summary), expected)

    def test_alle_tests_gruen_formulation(self):
        evidence = extract_test_evidence("Prüfung abgeschlossen: alle Tests grün (1243).")
        self.assertEqual(evidence, "alle Tests grün (1243)")
        self.assertFalse(is_failed_test_evidence(evidence))

    def test_count_tests_erfolgreich_formulation(self):
        evidence = extract_test_evidence("Backend-Prüfung: 1243 Tests erfolgreich")
        self.assertEqual(evidence, "1243 Tests erfolgreich")
        self.assertFalse(is_failed_test_evidence(evidence))

    def test_markdown_table_row_formulation(self):
        table = (
            "| Bereich | Ergebnis | Status |\n"
            "| --- | --- | --- |\n"
            "| Backend | 1243 passed | ✅ |\n"
            "| Frontend | nicht geändert | ⏭️ |\n"
        )
        evidence = extract_test_evidence(table)
        self.assertEqual(evidence, "| Backend | 1243 passed | ✅ |")
        self.assertFalse(is_failed_test_evidence(evidence))

    def test_tests_ok_ratio_formulation(self):
        evidence = extract_test_evidence("Ergebnis: Tests OK: 1243/1243")
        self.assertEqual(evidence, "Tests OK: 1243/1243")
        self.assertFalse(is_failed_test_evidence(evidence))

    def test_tw_tests_marker_line_and_placeholders(self):
        self.assertEqual(
            extract_test_evidence("Zusammenfassung\n\nTW_TESTS: 1243 passed"),
            "TW_TESTS: 1243 passed",
        )
        self.assertEqual(
            extract_test_evidence("- **TW_TESTS:** `Backend 1616 passed (Frontend nicht geändert)`"),
            "TW_TESTS: Backend 1616 passed (Frontend nicht geändert)",
        )
        self.assertEqual(
            extract_test_evidence("Ran 12 tests in 0.5s FAILED\nFix angewendet.\nTW_TESTS: Ran 12 tests in 0.4s OK"),
            "TW_TESTS: Ran 12 tests in 0.4s OK",
        )
        for non_evidence in (
            "TW_TESTS: <Ergebnis>",
            "TW_TESTS: …",
            "TW_TESTS: ...",
            "TW_TESTS: keine Tests ausgeführt",
            "TW_TESTS: nicht ausgeführt",
            "Die Prompt-Vorlage fordert TW_TESTS: 12 passed am Ende an.",
        ):
            with self.subTest(non_evidence=non_evidence):
                self.assertEqual(extract_test_evidence(non_evidence), "")

    def test_new_offline_dependency_evidence_keeps_real_errors_separate(self):
        for real_errors in (0, 1):
            with self.subTest(real_errors=real_errors):
                marker = (
                    f"TW_TESTS: 120 passed, 9 skipped, 0 failed, {real_errors} errors, "
                    "env-limited=12 (neues-paket)"
                )
                output = f"Ran {141 + real_errors} tests in 4.2s\nFAILED (errors={12 + real_errors}, skipped=9)\n\n{marker}"
                self.assertEqual(extract_test_evidence(output), marker)
                self.assertEqual(is_failed_test_evidence(marker), bool(real_errors))

    def test_multiline_bullet_and_plain_django_report(self):
        plain = (
            "Prüfergebnisse\n"
            "Backend (cd backend && /tmp/tw-venv/bin/python manage.py check && "
            "/tmp/tw-venv/bin/python manage.py test --parallel=auto):\n"
            "System check identified no issues (0 silenced).\n"
            "Ran 1616 tests in 43.654s\n"
            "OK\n"
            "Gezielter Auth-/Schreibschutz-Testlauf "
            "(apps.system_settings.tests_trusted_proxy_auth apps.system_settings.tests_write_protection):\n"
            "Ran 24 tests in 10.021s\n"
            "OK\n"
            "Frontend: Keine Frontend-Dateien geändert (frontend/node_modules ist im Worktree nicht installiert, "
            "daher oxlint: not found)."
        )
        self.assertEqual(extract_test_evidence(plain), "Ran 24 tests in 10.021s OK")
        bulleted = (
            "### Prüfergebnisse\n"
            "- Backend (`cd backend && /tmp/tw-venv/bin/python manage.py test --parallel=auto`):\n"
            "  - `System check identified no issues (0 silenced).`\n"
            "  - `Ran 1616 tests in 43.654s`\n"
            "  - `OK`\n"
            "- Gezielter Auth-/Schreibschutz-Testlauf:\n"
            "  - `Ran 24 tests in 10.021s`\n"
            "  - `OK`\n"
        )
        self.assertEqual(extract_test_evidence(bulleted), "Ran 24 tests in 10.021s OK")

    def test_existing_jakarta_and_apex_markers_unchanged(self):
        sha = "a" * 40
        self.assertEqual(extract_test_evidence(f"TW_JAKARTA_VERIFIED={sha}"), f"TW_JAKARTA_VERIFIED={sha}")
        self.assertFalse(is_failed_test_evidence(f"TW_JAKARTA_VERIFIED={sha}"))
        self.assertEqual(extract_test_evidence("TW_APEX_VALIDATED=src/apex/rot"), "TW_APEX_VALIDATED=src/apex/rot")
        self.assertFalse(is_failed_test_evidence("TW_APEX_VALIDATED=src/apex/rot"))

    def test_failed_test_evidence_detection(self):
        failed_outputs = (
            "alle Tests fehlgeschlagen (2)",
            "alle Tests grün (1241/1243)",
            "2 Tests fehlgeschlagen",
            "1241/1243 Tests erfolgreich",
            "| Backend | 1240 passed, 3 failed | ❌ |",
            "| Backend | 1241/1243 | ❌ |",
            "| Backend | 2 fehlgeschlagen | ❌ |",
            "Tests OK: 1241/1243",
            "Tests FAILED: 2/1243",
            "TW_TESTS: 1240 passed, 3 failed",
            "TW_TESTS: 1241/1243",
            "TW_TESTS: 2 Tests fehlgeschlagen",
            "TW_TESTS: FAILED (failures=1)",
            "TW_TESTS: 120 passed, 9 skipped, 1 failed, 0 errors, env-limited=12 (neues-paket)",
            "TW_TESTS: 120 passed, 9 skipped, 0 failed, 1 error, env-limited=12 (neues-paket)",
            "Ran 12 tests in 3.4s FAILED (failures=2)",
            "- pytest: `14 passed, 1 error in 0.23s`",
            "- Vitest: `Tests 1 failed | 11 passed (12)`",
        )
        for output in failed_outputs:
            with self.subTest(failed=output):
                evidence = extract_test_evidence(output)
                self.assertTrue(evidence, f"Kein Nachweis extrahiert aus: {output}")
                self.assertTrue(is_failed_test_evidence(evidence), f"Nicht als Fehler erkannt: {evidence}")

        passing_outputs = (
            "alle Tests grün (1243)",
            "1243 Tests erfolgreich",
            "1243 Tests erfolgreich (0 fehlgeschlagen)",
            "| Backend | 1243 passed | ✅ |",
            "| Backend | 1243 passed, 0 failed | ✅ |",
            "Tests OK: 1243/1243",
            "TW_TESTS: 1243 passed",
            "TW_TESTS: 1243 passed, 0 failed, 0 errors",
            "TW_TESTS: 120 passed, 9 skipped, 0 failed, 0 errors, env-limited=12 (neues-paket)",
            "TW_TESTS: 0 passed, 0 failed, 0 errors, env-limited=unknown (Systemcheck: neues-paket)",
            "TW_TESTS: Ran 129 tests in 4.2s OK (skipped=9)",
            "TW_TESTS: Backend 1616/1616 OK (Frontend nicht geändert)",
            "Ran 412 tests in 38.120s\n\nOK (skipped=3)",
            "- pytest: `14 passed, 1 skipped in 0.23s`",
            "- Vitest: `Tests 96 passed (96)`",
        )
        for output in passing_outputs:
            with self.subTest(passing=output):
                evidence = extract_test_evidence(output)
                self.assertTrue(evidence, f"Kein Nachweis extrahiert aus: {output}")
                self.assertFalse(is_failed_test_evidence(evidence), f"Fälschlich als Fehler erkannt: {evidence}")

    def test_no_evidence(self):
        self.assertEqual(extract_test_evidence("Ich habe die Datei geändert."), "")
        self.assertEqual(extract_test_evidence("- `python manage.py test` → Ran 1040 tests"), "")
        self.assertEqual(extract_test_evidence("- `pytest` und `vitest run` sind vorgesehen."), "")
        self.assertEqual(extract_test_evidence("| Datei | 12 Zeilen | ✅ |"), "")
        self.assertEqual(extract_test_evidence(""), "")


@patch.object(worker_module, "JOB_POLL_SECONDS", 0)
@patch.object(WorkerService, "resolve_cli_profile", lambda self, cli, purpose: ({"adapter": cli}, cli, None))
class ExecuteCliJobModeTests(TestCase):
    AWAKE_JOBS = {"is_awake": True, "capabilities": ["cli_versions", "codex", "jobs", "idle_exit"]}
    AWAKE_OLD = {"is_awake": True}

    def test_agent_with_jobs_starts_job_and_polls(self):
        started = []
        progress = []
        done = {"state": "DONE", "outcome": "OK", "success": True, "output": "fertig", "exit_code": 0,
                "duration_ms": 1200, "changed_files_count": 2, "model": "worker-claude-cli", "job_id": "abc"}
        with patch.object(WorkerService, "get_status", return_value=self.AWAKE_JOBS), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(202, {"state": "RUNNING", "job_id": "abc"})
            req.get.side_effect = [_resp(200, {"state": "RUNNING", "elapsed_sec": 5}), _resp(200, done)]
            res = WorkerService().execute_cli(
                "claude", "Hallo", timeout_sec=60, job_id="abc",
                on_job_started=lambda job_id, log_id: started.append((job_id, log_id)),
                on_progress=progress.append,
            )
        self.assertTrue(res["success"])
        self.assertEqual(res["cli_outcome"], "OK")
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["changed_files_count"], 2)
        url, body = req.post.call_args.args[0], req.post.call_args.kwargs["json"]
        self.assertTrue(url.endswith("/jobs"))
        self.assertEqual(body["job_id"], "abc")
        self.assertEqual(body["idle_exit_sec"], 90)
        self.assertEqual(len(progress), 1)
        # Der Prompt steht schon vor dem Ende in der Historie und bekommt danach die Antwort
        log = PromptLog.objects.get()
        self.assertEqual(started, [("abc", log.id)])
        self.assertEqual(log.response_text, "fertig")
        self.assertEqual(log.duration_ms, 1200)

    def test_idle_exit_comes_from_settings(self):
        settings = SystemSettings.get_solo()
        settings.ai_cli_idle_exit_seconds = 0
        settings.save()
        with patch.object(WorkerService, "get_status", return_value=self.AWAKE_JOBS), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(202, {"state": "DONE", "outcome": "OK", "success": True, "output": "x"})
            WorkerService().execute_cli("claude", "Hallo", timeout_sec=60)
        self.assertEqual(req.post.call_args.kwargs["json"]["idle_exit_sec"], 0)
        req.get.assert_not_called()

    def test_old_agent_uses_execute(self):
        with patch.object(WorkerService, "get_status", return_value=self.AWAKE_OLD), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(200, {"success": True, "output": "alt", "duration_ms": 10})
            res = WorkerService().execute_cli("claude", "Hallo", timeout_sec=60)
        self.assertTrue(req.post.call_args.args[0].endswith("/execute"))
        self.assertNotIn("job_id", req.post.call_args.kwargs["json"])
        self.assertTrue(res["success"])
        self.assertEqual(res["cli_outcome"], "OK")
        self.assertEqual(PromptLog.objects.get().response_text, "alt")

    def test_old_agent_timeout_text_becomes_outcome(self):
        with patch.object(WorkerService, "get_status", return_value=self.AWAKE_OLD), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(200, {"success": False, "error": "Zeitüberschreitung nach 900s"})
            res = WorkerService().execute_cli("claude", "Hallo", timeout_sec=60)
        self.assertFalse(res["success"])
        self.assertEqual(res["cli_outcome"], "ZEITLIMIT")

    def test_refused_job_is_a_failure_with_reason(self):
        with patch.object(WorkerService, "get_status", return_value=self.AWAKE_JOBS), \
                patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.post.return_value = _resp(400, {"error": "Unbekannte CLI"})
            res = WorkerService().execute_cli("claude", "Hallo", timeout_sec=60)
        self.assertFalse(res["success"])
        self.assertIn("Unbekannte CLI", res["error"])
        req.get.assert_not_called()


@patch.object(worker_module, "JOB_POLL_SECONDS", 0)
class WaitForJobTests(TestCase):
    def test_short_outage_is_survived(self):
        done = {"state": "DONE", "outcome": "HUNG", "success": False, "output": "Ergebnis"}
        with patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.get.side_effect = [requests.ConnectionError("weg"), requests.ConnectionError("weg"), _resp(200, done)]
            data = WorkerService().wait_for_job("j1", 60)
        self.assertEqual(data["outcome"], "HUNG")
        self.assertEqual(WorkerService.job_result(data, "agy")["cli_outcome"], "HING")

    def test_unknown_job_is_lost(self):
        with patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.get.return_value = _resp(404, {"error": "unbekannt"})
            data = WorkerService().wait_for_job("j1", 60)
        self.assertEqual(data["outcome"], "LOST")
        self.assertEqual(WorkerService.job_result(data, "claude")["cli_outcome"], "UNTERBROCHEN")

    def test_long_outage_ends_the_wait(self):
        with patch.object(worker_module, "requests") as req, \
                patch.object(worker_module, "JOB_UNREACHABLE_GRACE_SECONDS", -1), \
                patch.object(WorkerService, "send_magic_packet"):
            req.RequestException = requests.RequestException
            req.get.side_effect = requests.ConnectionError("weg")
            data = WorkerService().wait_for_job("j1", 60)
        self.assertEqual(data["outcome"], "UNREACHABLE")
        self.assertIn("nicht erreichbar", data["error"])

    def test_deadline_without_result_is_timeout(self):
        with patch.object(worker_module, "requests") as req, \
                patch.object(worker_module, "JOB_RESULT_GRACE_SECONDS", -1):
            req.RequestException = requests.RequestException
            req.get.return_value = _resp(200, {"state": "RUNNING"})
            data = WorkerService().wait_for_job("j1", 0)
        self.assertEqual(data["outcome"], "TIMEOUT")

    def test_progress_error_does_not_stop_the_wait(self):
        def boom(view):
            raise RuntimeError("Anzeige kaputt")

        with patch.object(worker_module, "requests") as req:
            req.RequestException = requests.RequestException
            req.get.side_effect = [_resp(200, {"state": "RUNNING"}), _resp(200, {"state": "DONE", "success": True})]
            data = WorkerService().wait_for_job("j1", 60, on_progress=boom)
        self.assertTrue(data["success"])


class RunLifecycleTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="P", repo_path="/home/runner/tw")
        self.task = Task.objects.create(title="Eins", project=self.project)

    def _run(self, **extra):
        return AgentExecutionRun.objects.create(
            title="Lauf", status="PENDING", model_name="worker-claude-cli", skill_used="none", summary="",
            task=self.task, **extra,
        )

    def _ctx(self, **extra):
        return {"task_id": str(self.task.id), "cli": "claude", "timeout_sec": 900, "post_process": None,
                "actor": "morgan", "repo_override": "/home/runner/tw", "implementation": False,
                "write_run": True, **extra}

    def _finish(self, run, res, wt, **ctx):
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status", return_value=wt):
            ai_router._finish_worker_run(run.id, res, self._ctx(**ctx))
        run.refresh_from_db()
        return run

    def test_worker_usage_in_run_and_task_details(self):
        usage = dict(input_tokens=12, output_tokens=3, cache_read_tokens=20, cache_write_tokens=0, total_tokens=35)
        data = {"success": True, "output": "Fertig", "model": "opus", "duration_ms": 738, "usage": usage}
        run = self._finish(self._run(), WorkerService.job_result(data, "claude"), {"exists": True, "has_changes": True})
        self.assertEqual(run.total_tokens, 35)
        self.assertEqual(run.model_name, "opus")
        for field, value in usage.items():
            self.assertEqual(getattr(run, field), value)
        self.assertEqual(run.duration_ms, 738)
        detail = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
        task = self.client.get(f"/api/v1/tasks/{self.task.id}").json()
        for result in (detail, task["last_run_usage"]):
            self.assertEqual(result["usage"], usage)
            self.assertEqual(result["model"], "opus")
            self.assertEqual(result["duration_ms"], 738)

    def test_worker_usage_missing_null_partial_and_zero(self):
        fields = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")
        for data in ({}, {"model": None, "duration_ms": None, "usage": None},
                     {"duration_ms": 0, "usage": {"input_tokens": 0, "output_tokens": None, "total_tokens": 0}}):
            with self.subTest(data=data):
                reply = WorkerService.job_result({"success": True, "output": "Fertig", **data}, "claude")
                run = self._finish(self._run(), reply, {"exists": True, "has_changes": True})
                detail = self.client.get(f"/api/v1/ai/runs/{run.id}").json()
                self.assertIsNone(detail["model"])
                self.assertEqual(run.duration_ms, data.get("duration_ms"))
                self.assertEqual(detail["duration_ms"], run.duration_ms)
                for field in fields:
                    self.assertEqual(getattr(run, field), (data.get("usage") or {}).get(field))
                    self.assertEqual(detail["usage"][field], getattr(run, field))
                self.assertEqual(detail["total_tokens"], run.total_tokens)

    def test_timeout_with_changes_ends_as_warning(self):
        run = self._finish(
            self._run(phase="LAEUFT"),
            {"success": False, "output": "", "error": "Zeitlimit", "cli_outcome": "ZEITLIMIT", "exit_code": None,
             "changed_files_count": 4, "duration_ms": 900000},
            {"exists": True, "has_changes": True},
        )
        self.assertEqual(run.status, "WARNING")
        self.assertEqual(run.phase, "")
        self.assertEqual(run.cli_outcome, "ZEITLIMIT")
        self.assertTrue(run.worktree_has_changes)
        self.assertEqual(run.changed_files_count, 4)
        self.assertIn("Ergebnis vorhanden", run.summary)
        self.assertEqual([s["type"] for s in run.steps], ["ERROR", "WARNING"])

    def test_completion_runs_only_in_the_existing_worktree_with_changes(self):
        repo = self.project.repo_path
        path = "/home/runner/.threadweaver-worktrees/tw-tw-1"
        for status in (
            {"supported": True, "exists": True, "has_changes": True, "worktree_path": path},
            {"supported": True, "exists": True, "has_changes": False, "worktree_path": path},
            {"supported": True, "exists": False},
        ):
            with self.subTest(status=status), patch.object(ai_router, "_ensure_task_ready_for_ai_implementation"), patch.object(
                ai_router.TaskWorktreeService, "get_worktree_status", return_value=status,
            ) as get_status, patch.object(ai_router.TaskWorktreeService, "prepare_worktree") as prepare, patch.object(
                WorkerService, "execute_cli", return_value={"success": True, "output": "Tests 12 passed"},
            ) as execute:
                run = self._run()
                ai_router._run_worker_async(
                    run.id, self.task.id, "claude", "Abschlusslauf", 1200, False, True, True, repo, repo, "",
                    require_existing_worktree=True,
                )
                prepare.assert_not_called()
                get_status.assert_called_with(self.task, repo_path_override=repo)
                run.refresh_from_db()
                if status.get("has_changes"):
                    self.assertEqual(execute.call_args.kwargs["cwd"], path)
                    self.assertEqual(run.status, "SUCCESS")
                else:
                    execute.assert_not_called()
                    self.assertEqual(run.status, "FAILED")

    def test_check_task_in_the_repo_needs_the_commit_it_read(self):
        repo = self.project.repo_path
        Task.objects.filter(pk=self.task.pk).update(task_kind="PRUEFUNG")
        for use_repo, commit, status in ((True, "a" * 40, "SUCCESS"), (True, "", "FAILED"), (False, "", "SUCCESS")):
            answer = {"success": True, "output": "Alles geprüft.", "check_commit": commit}
            with self.subTest(use_repo=use_repo, commit=commit), patch.object(
                ai_router, "_ensure_task_ready_for_ai_implementation",
            ), patch.object(WorkerService, "execute_cli", return_value=answer):
                run = self._run()
                ai_router._run_worker_async(
                    run.id, self.task.id, "claude", "Prüfung", 1200, False, use_repo, False, repo if use_repo else None, repo, "",
                )
                run.refresh_from_db()
                self.assertEqual(run.status, status, run.summary)

    def test_quota_error_ends_as_pause_and_keeps_the_task(self):
        self.task.status = "IN_PROGRESS"
        self.task.save()
        run = self._finish(
            self._run(phase="LAEUFT"),
            {"success": False, "output": "error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 59h36m59s.", "error": None, "cli_outcome": "FEHLER", "exit_code": 1, "duration_ms": 900},
            {"exists": True, "has_changes": False},
        )
        self.assertEqual(run.status, "WARNING")
        self.assertEqual(run.cli_outcome, "KONTINGENT")
        self.assertTrue(run.summary.startswith("Kontingentpause."))
        self.assertIn("WARNING", [s["type"] for s in run.steps])
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "IN_PROGRESS")

    @override_settings(TIME_ZONE="Europe/Vienna")
    def test_codex_stderr_reset_is_anchored_to_the_worker_job(self):
        started = datetime(2026, 12, 12, 10, 7, tzinfo=dt_timezone.utc)
        reply = WorkerService.job_result({
            "outcome": "ERROR", "started_at": started.timestamp(), "duration_ms": 1000, "exit_code": 1,
            "output": "Teilbericht",
            "stderr": "You’ve hit your usage limit. Try again at Dec 13th, 2026 2:30 PM.",
        }, "codex")
        # Der Abschluss wird wegen eines Backend-Neustarts erst nach dem Reset abgeholt.
        with patch.object(timezone, "now", return_value=started + timedelta(days=2)):
            run = self._finish(self._run(), reply, {"exists": True, "has_changes": True}, cli="codex")
        self.assertEqual((run.status, run.cli_outcome), ("WARNING", "KONTINGENT"))
        self.assertEqual(run.resume_context["quota_reset_at"], "2026-12-13T13:30:00+00:00")
        self.assertTrue(run.worktree_has_changes)

    def test_clean_run_records_test_evidence(self):
        run = self._finish(
            self._run(),
            {"success": True, "output": "Ran 12 tests in 1.0s\n\nOK\n", "cli_outcome": "OK", "exit_code": 0,
             "changed_files_count": 1, "duration_ms": 5000, "model": "worker-claude-cli"},
            {"exists": True, "has_changes": True},
        )
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(run.cli_exit_code, 0)
        self.assertEqual(run.test_evidence, "Ran 12 tests in 1.0s OK")

    def test_parallel_abort_overrides_green_summary(self):
        result = WorkerService.job_result({
            "success": True, "output": "TW_TESTS: 1 passed", "outcome": "OK", "exit_code": 0,
            "parallel_test_failed": True, "changed_files_count": 1,
        }, "codex")
        run = self._finish(self._run(), result, {"exists": True, "has_changes": True}, cli="codex")
        self.assertTrue(is_failed_test_evidence(run.test_evidence))
        self.assertIn("TW_TESTS: 1 passed", run.summary)

    def test_proven_sandbox_skips_are_stored(self):
        data = {"success": True, "output": "TW_TESTS: 1 passed, 1 skipped", "outcome": "OK", "exit_code": 0, "changed_files_count": 1}
        for name, extra, before, expected, count in (
            ("Beleg", {"sandbox_skipped": ["a.B.test_a"]}, {}, ["a.B.test_a"], 1),
            ("Worker ohne Beleg", {}, {}, None, 0),
            ("alter Beleg gilt nicht weiter", {}, {"sandbox_skipped": ["a.B.test_a"]}, [], 0),
        ):
            with self.subTest(name):
                result = WorkerService.job_result({**data, **extra}, "codex")
                run = self._finish(self._run(resume_context=before), result, {"exists": True, "has_changes": True}, cli="codex")
                self.assertEqual(run.resume_context.get("sandbox_skipped"), expected)
                self.assertEqual(AgentExecutionRunOut.resolve_sandbox_skipped_count(run), count)

    def test_tw_228_summary_records_test_evidence(self):
        reported_result = "python manage.py test → Ran 1040 tests … OK"
        run = self._finish(
            self._run(),
            {"success": True, "output": reported_result, "cli_outcome": "OK", "exit_code": 0},
            {"exists": True, "has_changes": True},
        )
        self.assertEqual(run.summary, reported_result)
        self.assertEqual(run.test_evidence, "Ran 1040 tests … OK")

    def test_run_without_changes_ends_as_warning(self):
        run = self._finish(
            self._run(),
            {"success": True, "output": "Erledigt.", "cli_outcome": "OK", "exit_code": 0, "duration_ms": 5000},
            {"exists": True, "has_changes": False},
        )
        self.assertEqual(run.status, "WARNING")
        self.assertFalse(run.worktree_has_changes)

    def test_read_only_run_does_not_ask_for_the_worktree(self):
        with patch.object(ai_router.TaskWorktreeService, "get_worktree_status") as wt:
            run = self._run()
            ai_router._finish_worker_run(
                run.id, {"success": True, "output": "Analyse", "cli_outcome": "OK"}, self._ctx(write_run=False)
            )
        wt.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.assertIsNone(run.worktree_has_changes)

    def test_actor_is_written_to_the_prompt_log_of_the_run(self):
        log = PromptLog.objects.create(task=self.task, user_prompt="p", response_text="")
        other = PromptLog.objects.create(task=self.task, user_prompt="anderer", response_text="")
        run = self._run()
        ai_router._finish_worker_run(
            run.id, {"success": True, "output": "x", "cli_outcome": "OK"},
            self._ctx(write_run=False, prompt_log_id=str(log.id)),
        )
        log.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(log.triggered_by, "morgan")
        self.assertEqual(other.triggered_by, "")

    def test_new_run_starts_in_phase_waiting(self):
        with patch("apps.ai_assistant.router.run_in_background"):
            run = ai_router.start_background_cli_run(
                task=self.task, cli="claude", prompt="p", timeout_sec=60, auto_wake=False,
                use_repo_context=False, use_isolated_worktree=False, cwd=None, repo_override=None,
                actor="morgan", title="Lauf",
            )
        self.assertEqual(AgentExecutionRun.objects.get(id=run.id).phase, "WARTET")


class ResumeTests(TestCase):
    def _run(self, heartbeat_age=None, **extra):
        now = timezone.now()
        fields = {"title": "Lauf", "status": "PENDING", "model_name": "m", "skill_used": "none", "summary": "",
                  "started_at": now - timedelta(minutes=40), "worker_job_id": "job1",
                  "resume_context": {"cli": "claude", "timeout_sec": 3600, "write_run": False}, **extra}
        if heartbeat_age is not None:
            fields["poll_heartbeat_at"] = now - timedelta(seconds=heartbeat_age)
        return AgentExecutionRun.objects.create(**fields)

    def test_orphaned_job_run_is_resumed_once(self):
        run = self._run(heartbeat_age=300)
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.assertEqual(ai_router.resume_orphaned_job_runs(), 1)
            self.assertEqual(ai_router.resume_orphaned_job_runs(), 0)  # Lebenszeichen ist frisch: schon übernommen
        bg.assert_called_once_with(ai_router._resume_run_async, run.id)

    def test_run_that_is_being_polled_is_left_alone(self):
        self._run(heartbeat_age=10)
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.assertEqual(ai_router.resume_orphaned_job_runs(), 0)
        bg.assert_not_called()

    def test_run_without_worker_job_is_not_resumed(self):
        self._run(heartbeat_age=300, worker_job_id="")
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            self.assertEqual(ai_router.resume_orphaned_job_runs(), 0)
        bg.assert_not_called()

    def test_long_running_polled_run_is_not_stale(self):
        # 40 Minuten Laufzeit sind in Ordnung, solange der Worker-Job abgefragt wird
        run = self._run(heartbeat_age=10)
        with patch("apps.ai_assistant.router.run_in_background"):
            ai_router.reconcile_stale_pending_runs()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")

    def test_reconcile_resumes_instead_of_marking_stale(self):
        run = self._run(heartbeat_age=300)
        with patch("apps.ai_assistant.router.run_in_background") as bg:
            ai_router.reconcile_stale_pending_runs()
        run.refresh_from_db()
        self.assertEqual(run.status, "PENDING")
        bg.assert_called_once()

    def test_stale_run_without_job_gets_outcome(self):
        run = self._run(worker_job_id="")
        ai_router.reconcile_stale_pending_runs()
        run.refresh_from_db()
        self.assertEqual(run.status, "WARNING")
        self.assertEqual(run.phase, "")
        self.assertEqual(run.cli_outcome, "UNTERBROCHEN")

    def test_resume_fetches_the_result_and_finishes_the_run(self):
        log = PromptLog.objects.create(user_prompt="p", response_text="")
        run = self._run(
            heartbeat_age=300,
            resume_context={"cli": "claude", "timeout_sec": 3600, "write_run": False, "prompt_log_id": str(log.id)},
        )
        done = {"state": "DONE", "outcome": "OK", "success": True, "output": "nach Neustart fertig",
                "exit_code": 0, "duration_ms": 7000, "model": "worker-claude-cli"}
        with patch.object(WorkerService, "wait_for_job", return_value=done) as wait:
            ai_router._resume_run_async(run.id)
        self.assertEqual(wait.call_args.args[0], "job1")
        run.refresh_from_db()
        log.refresh_from_db()
        self.assertEqual(run.status, "SUCCESS")
        self.assertEqual(run.summary, "nach Neustart fertig")
        self.assertIn("RESUMED", [s["type"] for s in run.steps])
        self.assertEqual(log.response_text, "nach Neustart fertig")

    def test_resume_of_lost_job_fails_honestly(self):
        run = self._run(heartbeat_age=300)
        lost = {"state": "DONE", "outcome": "LOST", "success": False, "error": "Der Worker kennt diesen Lauf nicht mehr."}
        with patch.object(WorkerService, "wait_for_job", return_value=lost):
            ai_router._resume_run_async(run.id)
        run.refresh_from_db()
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.cli_outcome, "UNTERBROCHEN")
        self.assertIn("kennt diesen Lauf nicht mehr", run.summary)
