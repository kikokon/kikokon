"""TW-857: Ein Worker mit falschem Token antwortet, führt aber nichts aus. Er gilt nirgends als nutzbar."""
import json
from io import StringIO
from secrets import token_bytes, token_urlsafe
from unittest.mock import Mock, patch

import requests
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.projects import secret_box
from apps.system_settings.models import SystemSettings

from . import automation_overview, worker_queue, worker_repair, worker_scaling
from .models import AgentExecutionRun, TaskWorkerBinding, Worker
from .tests_worker_operating_state import ADDRESS_A, ADDRESS_B, WAITING, StateSetup, status_reply
from .worker_selection import SpecialWorkerError, special_worker
from .worker_service import WorkerService

MISMATCH = "Token passt nicht"
# Vollständige Antworten je Fassung, jeweils mit gültigem Token.
FULL = {
    "Rust-Worker": {
        "is_awake": True, "host": "", "mac": "", "active_jobs": 0, "shutting_down": False, "agent_version": "0.1.0",
        "protocol_version": "1", "capabilities": ["jobs"], "opencode_installed": True, "claude_installed": False,
        "codex_installed": False, "agy_installed": False, "gemini_installed": False, "quota": [],
    },
    "Rust-Worker vor dem Kontingent": {
        "is_awake": True, "host": "", "mac": "", "agent_version": "0.1.0", "protocol_version": "1",
        "capabilities": ["jobs"], "claude_installed": False, "codex_installed": False,
    },
    "Python-Worker": {
        "is_awake": True, "host": "", "mac": "", "agent_version": "2026.12.23.1", "protocol_version": "1",
        "capabilities": ["jobs"], "claude_installed": True, "codex_installed": True, "quota": [],
    },
    "Python-Worker vor dem Kontingent": {
        "is_awake": True, "host": "", "mac": "", "agent_version": "2026.10.01.1", "capabilities": ["jobs"],
        "claude_installed": True,
    },
    "Python-Worker ohne Fähigkeiten": {"is_awake": True, "host": "", "mac": "", "claude_installed": True},
}
REJECTED = {
    "Rust-Worker": {"is_awake": True},
    "Python-Worker": {**FULL["Python-Worker"], "authorized": False},
}


def reply(payload):
    return Mock(status_code=200, json=Mock(side_effect=lambda: dict(payload)))


class MigrationTests(TransactionTestCase):
    def test_existing_workers_get_the_defaults_and_the_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def migrate(name):
            executor = MigrationExecutor(connection)
            executor.migrate([("ai_assistant", name)])
            return executor.loader.project_state([("ai_assistant", name)]).apps.get_model("ai_assistant", "Worker")

        old = migrate("0045_worker_quota")
        first = old.objects.create(name="A", address=ADDRESS_A, reachable=False)
        current = migrate("0046_worker_token_rejected")
        second = old.objects.create(name="B", address=ADDRESS_B, reachable=True)
        for pk, reachable in ((first.pk, False), (second.pk, True)):
            worker = current.objects.get(pk=pk)
            self.assertEqual((worker.token_rejected, worker.started_at, worker.reachable), (False, None, reachable))


class MismatchSetup(StateSetup):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(secret_box, "_load_keys", return_value=[token_bytes(32)]))
        self.enterContext(override_settings(CLI_WORKER_ENABLED=True, WOL_ENABLED=True))
        self.set_token(self.a)

    def set_token(self, worker):
        worker.set_token(token_urlsafe())
        worker.save(update_fields=["token_enc", "token_set_at"])

    def answer(self, payload):
        self.get.side_effect = None
        self.get.return_value = reply(payload)

    def reject(self, worker=None, payload=None):
        self.answer(payload or REJECTED["Rust-Worker"])
        status = WorkerService(worker or self.a).get_status()
        (worker or self.a).refresh_from_db()
        return status


class DetectionTests(MismatchSetup, TestCase):
    def test_wrong_token_is_not_usable_for_both_workers(self):
        for name, payload in REJECTED.items():
            with self.subTest(name):
                Worker.objects.update(reachable=True)
                status = self.reject(payload=payload)
                self.assertFalse(WorkerService.is_agent_reachable(status))
                self.assertFalse(status["is_awake"])
                self.assertIn(MISMATCH, status["status_detail"])
                self.assertIs(self.a.reachable, False)
                self.assertEqual(self.a.capabilities, ["jobs", "verify"], "Der letzte gültige Stand bleibt.")

    def test_full_answer_of_every_version_stays_usable(self):
        for name, payload in FULL.items():
            with self.subTest(name):
                self.answer(payload)
                status = WorkerService(self.a).get_status()
                self.assertTrue(WorkerService.is_agent_reachable(status))
                self.assertNotIn(MISMATCH, status["status_detail"])
                self.a.refresh_from_db()
                self.assertIs(self.a.reachable, True)

    def test_only_a_complete_answer_counts_with_a_token(self):
        """Alle Formen einer Antwort: nutzbar, abgelehnt oder Ausfall."""
        short, full = {"is_awake": True}, FULL["Python-Worker ohne Fähigkeiten"]
        usable, rejected, outage = (True, False), (False, True), (False, False)
        for name, code, payload, expected in (
            *((name, 200, payload, usable) for name, payload in FULL.items()),
            ("vollständig mit unbekanntem Zusatz", 200, {**full, "neu": 1}, usable),
            *((name, 200, payload, rejected) for name, payload in REJECTED.items()),
            ("kurz mit Zusatz", 200, {**short, "active_jobs": 0}, rejected),
            ("kurz mit Fassung", 200, {**short, "agent_version": "9", "protocol_version": "1"}, rejected),
            ("kurz mit Fähigkeiten", 200, {**short, "capabilities": ["jobs"]}, rejected),
            ("kurz mit authorized", 200, {**short, "authorized": False}, rejected),
            ("nur authorized", 200, {"authorized": False}, rejected),
            ("leer", 200, {}, outage),
            ("fremder Dienst", 200, {"status": "ok"}, outage),
            ("vollständig ohne is_awake", 200, {k: v for k, v in full.items() if k != "is_awake"}, outage),
            ("is_awake falsch", 200, {**full, "is_awake": False}, outage),
            ("Liste", 200, [], outage),
            ("null", 200, None, outage),
            ("kein JSON", 200, ValueError(), outage),
            ("HTTP 401", 401, {"success": False, "error": "Token"}, outage),
            ("HTTP 503", 503, full, outage),
        ):
            with self.subTest(name):
                Worker.objects.update(reachable=None, token_rejected=False)
                answer = {"side_effect": payload} if isinstance(payload, Exception) else {"return_value": payload}
                self.get.side_effect = None
                self.get.return_value = Mock(status_code=code, json=Mock(**answer))
                status = WorkerService(self.a).get_status()
                self.a.refresh_from_db()
                self.assertEqual(
                    (WorkerService.is_agent_reachable(status), bool(status.get("token_rejected"))), expected)
                self.assertEqual((self.a.reachable, self.a.token_rejected), expected)

    def test_without_stored_token_nothing_changes(self):
        Worker.objects.update(token_enc="", token_set_at=None)
        for name, payload in REJECTED.items():
            with self.subTest(name):
                self.answer(payload)
                self.assertTrue(WorkerService.is_agent_reachable(WorkerService(self.a).get_status()))

    def test_correct_token_and_plain_outage_clear_the_message(self):
        self.reject()
        self.answer(FULL["Rust-Worker"])
        WorkerService(self.a).get_status()
        self.a.refresh_from_db()
        self.assertFalse(self.a.token_rejected)
        self.reject()
        self.get.return_value = Mock(status_code=503, json=Mock(return_value={}))
        self.assertNotIn(MISMATCH, WorkerService(self.a).get_status()["status_detail"])
        self.a.refresh_from_db()
        self.assertFalse(self.a.token_rejected)

    def test_always_on_worker_shows_the_stored_reason(self):
        Worker.objects.filter(pk=self.a.pk).update(always_on=True)
        self.a.refresh_from_db()
        self.reject()
        status = WorkerService(self.a).display_status()
        self.assertFalse(status["is_awake"])
        self.assertIn(MISMATCH, status["status_detail"])


class LateAnswerTests(MismatchSetup, TestCase):
    """Zwischen Anfrage und Antwort ändert die Verwaltung das Token. Die Antwort gilt nur für das alte."""

    def answer_after(self, change, payload):
        def late(*_, **__):
            change()
            return reply(payload)

        self.get.side_effect = late
        status = WorkerService(Worker.objects.get(pk=self.a.pk)).get_status()
        self.a.refresh_from_db()
        return status

    def answer_in_turn(self, change, *payloads):
        """Nur während der ersten Abfrage ändert sich das Token. Jede weitere bekommt die nächste Antwort."""
        answers = iter(payloads)

        def late(*_, **__):
            payload = next(answers)
            if payload is payloads[0]:
                change()
            if payload is None:
                raise requests.Timeout
            return reply(payload)

        self.get.reset_mock()
        self.get.side_effect = late

    def correct(self):
        self.set_token(Worker.objects.get(pk=self.a.pk))
        Worker.objects.filter(pk=self.a.pk).update(token_rejected=False, reachable=None)

    def replace(self):
        self.set_token(Worker.objects.get(pk=self.a.pk))
        Worker.objects.filter(pk=self.a.pk).update(token_rejected=True, reachable=False)

    def test_outdated_answer_is_not_returned(self):
        """Ändert sich das Token bei jeder Abfrage, gilt der gespeicherte Stand."""
        for name, change, payload, rejected in (
            ("Erfolg", self.replace, FULL["Rust-Worker"], True),
            ("Erfolg vor der ersten Prüfung", self.correct, FULL["Rust-Worker"], False),
            ("Ablehnung", self.correct, REJECTED["Python-Worker"], False),
        ):
            with self.subTest(name):
                status = self.answer_after(change, payload)
                self.assertFalse(WorkerService.is_agent_reachable(status))
                self.assertIs(status["is_awake"], False)
                self.assertIs(status["token_rejected"], rejected)
                self.assertEqual(MISMATCH in status["status_detail"], rejected)
                self.assertNotIn("capabilities", status)

    def test_outdated_answer_is_asked_again_with_the_new_token(self):
        for name, change, payloads, expected in (
            ("Erfolg", self.replace, (FULL["Rust-Worker"], REJECTED["Rust-Worker"]), (False, True)),
            ("Ablehnung", self.correct, (REJECTED["Rust-Worker"], FULL["Rust-Worker"]), (True, False)),
            ("Ausfall", self.correct, (None, FULL["Rust-Worker"]), (True, False)),
        ):
            with self.subTest(name):
                self.answer_in_turn(change, *payloads)
                status = WorkerService(Worker.objects.get(pk=self.a.pk)).get_status()
                self.a.refresh_from_db()
                self.assertEqual((status["is_awake"], bool(status.get("token_rejected"))), expected)
                self.assertEqual((self.a.reachable, self.a.token_rejected), expected)
                sent = [call.kwargs["headers"]["Authorization"] for call in self.get.call_args_list]
                self.assertEqual((len(sent), len(set(sent))), (2, 2))
                self.assertEqual(sent[1], f"Bearer {self.a.get_token()}")

    def test_answer_from_a_replaced_address_is_not_returned(self):
        def move():
            Worker.objects.filter(pk=self.a.pk).update(address=ADDRESS_B)

        for name, payload in (("Erfolg", FULL["Rust-Worker"]), *REJECTED.items()):
            with self.subTest(name):
                Worker.objects.filter(pk=self.a.pk).update(address=ADDRESS_A)
                self.get.reset_mock()
                self.assertFalse(self.answer_after(move, payload)["is_awake"])
                self.assertEqual(self.get.call_count, 1)

    def test_health_and_doctor_do_not_count_an_outdated_answer(self):
        self.worker("B", ADDRESS_B)
        keys = ("configured", "reachable", "sleeping", "token_rejected")
        for change, payload, expected in (
            (self.replace, FULL["Rust-Worker"], [2, 1, 0, 1]), (self.correct, REJECTED["Rust-Worker"], [2, 1, 1, 0]),
        ):
            with self.subTest(expected):
                self.answer_after(change, payload)
                values = self.client.get("/api/v1/health/operations").json()
                self.assertIs(values["worker_online"], False)
                self.assertEqual([values[f"workers_{key}"] for key in keys], expected, values)
                out = StringIO()
                with self.assertRaises(SystemExit):
                    call_command("doctor_check_db", "--json", stdout=out)
                self.assertEqual(json.loads(out.getvalue()).get("worker_token_rejected", False), bool(expected[3]))

    def test_failed_poll_of_the_old_token_does_not_mark_the_new_one(self):
        old = Worker.objects.get(pk=self.a.pk)
        self.correct()
        worker_repair._mark_unreachable(old, "Test")
        self.a.refresh_from_db()
        self.assertIsNone(self.a.reachable)

    def test_late_rejection_does_not_block_the_corrected_token(self):
        for name, payload in REJECTED.items():
            with self.subTest(name):
                self.answer_after(self.correct, payload)
                self.assertEqual((self.a.token_rejected, self.a.reachable), (False, None))

    def test_late_success_does_not_open_a_wrong_token(self):
        self.answer_after(self.replace, FULL["Rust-Worker"])
        self.assertEqual((self.a.token_rejected, self.a.reachable), (True, False))

    def test_late_outage_does_not_hide_a_wrong_token(self):
        def late(*_, **__):
            self.replace()
            raise requests.Timeout

        self.get.side_effect = late
        WorkerService(self.a).get_status()
        self.a.refresh_from_db()
        self.assertTrue(self.a.token_rejected)


    def test_late_job_answer_does_not_open_a_wrong_token(self):
        run = AgentExecutionRun.objects.create(
            title="T", status="PENDING", worker=self.a, worker_job_id="job", started_at=timezone.now(),
        )

        for change, expected in ((self.replace, (True, False)), (self.correct, (False, None))):
            def late(*_, change=change, **__):
                change()
                return reply({"state": "RUNNING"})

            with self.subTest(expected):
                run.refresh_from_db()
                self.get.side_effect = late
                self.assertIsNotNone(worker_repair.probe_job(run))
                self.a.refresh_from_db()
                self.assertEqual((self.a.token_rejected, self.a.reachable), expected)


class CallTests(MismatchSetup, TestCase):
    def test_direct_call_names_the_reason_without_waking(self):
        self.answer(REJECTED["Rust-Worker"])
        for always_on in (False, True):
            with self.subTest(always_on=always_on), patch("requests.post") as post:
                Worker.objects.filter(pk=self.a.pk).update(always_on=always_on)
                result = WorkerService().execute_cli(cli="claude", prompt="Test")
                self.assertFalse(result["success"])
                self.assertIn(MISMATCH, result["error"])
                post.assert_not_called()
        self.magic.assert_not_called()

    def test_waking_and_special_calls_name_the_reason(self):
        Worker.objects.update(capabilities=["jobs", "preview", "sleep"])
        self.a.refresh_from_db()
        self.answer(REJECTED["Rust-Worker"])
        client = WorkerService(self.a)
        for result in (client.wake(), client.ensure_awake()):
            self.assertFalse(result["is_awake"])
            self.assertIn(MISMATCH, result["message"])
        with self.assertRaisesMessage(SpecialWorkerError, MISMATCH):
            special_worker("preview", bound=self.a)
        result = client.sleep()
        self.assertFalse(result["success"])
        self.assertIn(MISMATCH, result["message"])
        self.magic.assert_not_called()

    def test_waiting_run_names_the_reason_and_starts_after_the_correction(self):
        self.reject()
        run = self.enqueue()
        self.assertEqual(self.entry(run).state, WAITING)
        view, = automation_overview.queue_view()["waiting"]
        self.assertIn(MISMATCH, view["wait_reason"])
        self.answer(FULL["Python-Worker"])
        worker_queue.tick()
        run.refresh_from_db()
        self.assertEqual(run.worker_id, self.a.pk)

    def test_bound_run_names_the_reason(self):
        self.reject()
        run = self.enqueue(self.task(self.a), read_only_refinement=True)
        self.assertEqual(self.entry(run).state, WAITING)
        run.refresh_from_db()
        self.assertIn(MISMATCH, run.summary)

    def test_other_worker_takes_the_run(self):
        second = self.worker("B", ADDRESS_B)
        self.reject()
        self.assertEqual(self.entry(self.enqueue()).worker_id, second.pk)


class DisplayTests(MismatchSetup, TestCase):
    def test_overview_and_management_show_the_reason(self):
        self.reject()
        card, = automation_overview.queue_view()["workers"]
        self.assertFalse(card["reachable"])
        self.assertTrue(card["token_rejected"])
        with override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN"):
            headers = {"HTTP_AUTHORIZATION": "Bearer test-nur-lokal"}
            worker, = self.client.get("/api/v1/workers", **headers).json()
            self.assertTrue(worker["token_rejected"])
            saved = self.client.put(
                f"/api/v1/workers/{self.a.pk}/token", json.dumps({"token": token_urlsafe()}),
                content_type="application/json", **headers,
            ).json()
        self.assertFalse(saved["token_rejected"], "Nach dem Speichern zählt erst die nächste Abfrage.")
        self.assertIsNone(saved["reachable"])

    @override_settings(KIKOKON_API_TOKEN="test-nur-lokal", KIKOKON_API_TOKEN_ROLE="ADMIN")
    def test_every_change_of_token_or_address_forgets_the_old_answer(self):
        path, token = f"/api/v1/workers/{self.a.pk}", {"token": token_urlsafe()}
        for name, url, data, forgotten in (
            ("Token", f"{path}/token", token, True),
            ("Token mit Einstellungen", path, {"max_parallel": 2, **token}, True),
            ("Adresse", path, {"address": ADDRESS_B}, True),
            ("Adresse und Token", path, {"address": ADDRESS_A, **token}, True),
            ("andere Einstellung", path, {"max_parallel": 3}, False),
        ):
            for reachable, rejected in ((True, False), (False, True), (False, False)):
                with self.subTest(name, reachable=reachable, rejected=rejected):
                    Worker.objects.update(reachable=reachable, token_rejected=rejected)
                    if name == "Adresse":
                        Worker.objects.update(address=ADDRESS_A)
                    elif name == "Adresse und Token":
                        Worker.objects.update(address=ADDRESS_B)
                    response = (self.client.put if url.endswith("/token") else self.client.patch)(
                        url, json.dumps(data), content_type="application/json",
                        HTTP_AUTHORIZATION="Bearer test-nur-lokal",
                    )
                    self.assertEqual(response.status_code, 200, response.content)
                    self.a.refresh_from_db()
                    self.assertFalse(self.a.token_rejected)
                    self.assertIs(self.a.reachable, None if forgotten or rejected else reachable)

    def test_health_counts_the_worker_as_missing_not_as_sleeping(self):
        self.worker("B", ADDRESS_B)
        self.answer(REJECTED["Rust-Worker"])
        keys = ("configured", "reachable", "sleeping", "token_rejected")
        # Schon die erste Antwort zählt die eben gemessene Ablehnung, und die erste gültige nimmt sie zurück.
        for payload, online, expected in (
            (REJECTED["Rust-Worker"], False, [2, 1, 0, 1]), (FULL["Rust-Worker"], True, [2, 2, 0, 0]),
        ):
            self.answer(payload)
            values = self.client.get("/api/v1/health/operations").json()
            self.assertIs(values["worker_online"], online)
            self.assertEqual([values[f"workers_{key}"] for key in keys], expected, values)

    def test_doctor_reports_a_warning(self):
        self.answer(REJECTED["Rust-Worker"])
        out = StringIO()
        with self.assertRaises(SystemExit):
            call_command("doctor_check_db", "--json", stdout=out)
        report = json.loads(out.getvalue())
        point = next(item for item in report["punkte"] if item["id"] == "worker")
        # Ein älterer Doctor verwirft bei einem unbekannten Text den ganzen Bericht. Neue Felder überliest er.
        self.assertEqual(point, {
            "id": "worker", "stufe": "warnung", "meldung": "Worker-Agent antwortet nicht",
            "naechster_schritt": "Worker-Agent prüfen", "runbook": "backend",
        })
        self.assertIs(report["worker_token_rejected"], True)


class ScalingTests(MismatchSetup, TestCase):
    def test_worker_is_named_and_replaced_within_the_maximum(self):
        SystemSettings.get_solo()
        SystemSettings.objects.filter(pk=1).update(
            worker_scaling_enabled=True, worker_scaling_min=1, worker_scaling_max=1,
        )
        second = self.worker("B", ADDRESS_B)
        Worker.objects.filter(pk=second.pk).update(
            reachable=None, operating_state=Worker.OperatingState.OFF, state_automatic=True,
        )
        self.reject()
        self.enqueue()
        binding = TaskWorkerBinding.objects.create(task=self.task(), worker=self.a)
        worker_scaling.tick()
        warnings = " ".join(worker_scaling.overview()["warnings"])
        self.assertIn("A blockiert", warnings)
        self.assertIn("Token abgleichen", warnings)
        binding.delete()
        worker_scaling.tick()
        self.assertIn(f"A: {MISMATCH}", " ".join(worker_scaling.overview()["warnings"]))
        for _ in range(4):
            values = worker_scaling.current_values()
            self.assertLessEqual(sum(values.values()), 1, "Der alte Worker muss erst 0 melden.")
            Worker.objects.exclude(state_changed_at=None).update(
                state_changed_at=F("state_changed_at") - worker_scaling.RECHECK_AFTER,
            )
            worker_scaling.tick()
        self.assertEqual(values[worker_scaling.value_key(second.pk)], 1)
