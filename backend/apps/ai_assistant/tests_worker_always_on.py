"""TW-762: Dauerhaft laufende Worker regelmäßig abfragen, nie wecken und jeden Ausfall melden."""
import secrets
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import yaml
from django.conf import settings
from django.db import InterfaceError, OperationalError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.doctor import health
from apps.projects import secret_box
from apps.projects.models import Project
from apps.tasks.models import Task

from . import router, worker_queue, worker_repair
from .models import AgentExecutionRun, Worker, WorkerQueueEntry
from .models_workers import TaskWorkerBinding, WorkerCounters
from .worker_service import WorkerService

ADDRESS_A = "https://a.example.org"
ADDRESS_B = "https://b.example.org"
MAC = "02:00:00:00:00:01"


def status_reply(capabilities=("jobs", "sleep"), **fields):
    return Mock(status_code=200, json=Mock(return_value={
        "is_awake": True, "host": "", "mac": "", "capabilities": list(capabilities), **fields,
    }))


class AlwaysOnMigrationTests(TransactionTestCase):
    def test_existing_workers_stay_off_and_old_version_can_still_insert(self):
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(
            MigrationExecutor(connection).loader.graph.leaf_nodes(),
        ))

        def migrate(name):
            executor = MigrationExecutor(connection)
            executor.migrate([("ai_assistant", name)])
            return executor.loader.project_state([("ai_assistant", name)]).apps.get_model("ai_assistant", "Worker")

        old = migrate("0039_worker_repo_setup")
        first = old.objects.create(name="A", address=ADDRESS_A)
        current = migrate("0040_worker_always_on")
        self.assertFalse(current.objects.get(pk=first.pk).always_on)
        # Rücksprung: Die alte Version kennt die Spalte nicht, die Datenbank füllt sie.
        second = old.objects.create(name="B", address=ADDRESS_B)
        self.assertFalse(current.objects.get(pk=second.pk).always_on)


class AlwaysOnSetup:
    def setUp(self):
        self.enterContext(override_settings(WORKER_ALLOWED_URLS=[ADDRESS_A, ADDRESS_B]))
        self.enterContext(patch.object(router, "close_old_connections"))
        self.enterContext(patch.object(worker_repair, "_open_polls", set()))
        self.background = self.enterContext(patch.object(
            router, "run_in_background", side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
        ))
        self.magic = self.enterContext(patch.object(WorkerService, "send_magic_packet"))
        self.get = self.enterContext(patch("requests.get", side_effect=requests.ConnectionError()))
        self.permanent = Worker.objects.create(
            name="Dauerhaft", address=ADDRESS_A, position=1, always_on=True, reachable=True, wol_mac=MAC,
            capabilities=["jobs"],
        )
        self.sleeper = Worker.objects.create(
            name="Schlafend", address=ADDRESS_B, position=2, reachable=False, wol_mac=MAC, capabilities=["jobs"],
        )

    def polled(self):
        return [call.args[0] for call in self.get.call_args_list]

    def state(self, worker):
        worker.refresh_from_db()
        return worker.reachable


class AlwaysOnTestCase(AlwaysOnSetup, TestCase):
    pass


class AlwaysOnHealthTests(AlwaysOnSetup, TransactionTestCase):
    """Unter PostgreSQL liest die Health-Prüfung in eigenem Thread mit eigener Verbindung nur abgeschlossene Daten."""

    def test_slow_worker_is_reachable_on_every_path(self):
        def answer_after_three_seconds(url, *, timeout, **kwargs):
            if timeout < 3:
                raise requests.Timeout()
            return status_reply()

        self.get.side_effect = answer_after_three_seconds
        client = WorkerService(self.permanent)
        for name, check in (
            ("Takt", worker_queue.tick),
            ("Start", client.ensure_awake),
            ("Kurze Abfrage", lambda: client.get_status(timeout=0.5)),
            ("Health", lambda: self.assertIs(health.worker_online(), True)),
        ):
            with self.subTest(name=name):
                check()
                self.assertIs(self.state(self.permanent), True)
        self.assertTrue(client.ensure_awake()["agent_reachable"])
        # Andere Worker behalten ihre kurze Grenze.
        self.assertFalse(WorkerService(self.sleeper).get_status()["is_awake"])

    def test_health_uses_the_polled_state_without_own_request(self):
        for reachable in (True, False, None):
            Worker.objects.filter(pk=self.permanent.pk).update(reachable=reachable)
            self.assertIs(health.worker_online(), reachable)
        self.get.assert_not_called()


class AlwaysOnPollTests(AlwaysOnTestCase):
    def metrics(self):
        token = secrets.token_urlsafe()
        with override_settings(KIKOKON_METRICS_TOKEN=token):
            response = self.client.get("/api/v1/metrics", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_polls_without_waiting_work_and_leaves_sleeping_worker_alone(self):
        self.assertFalse(WorkerQueueEntry.objects.exists())
        worker_queue.tick()
        self.assertEqual(self.polled(), [f"{ADDRESS_A}/status"])
        self.assertIs(self.state(self.permanent), False)
        self.get.side_effect = [status_reply()]
        worker_queue.tick()
        self.assertIs(self.state(self.permanent), True)
        self.magic.assert_not_called()

    def test_only_the_outage_of_the_always_on_worker_is_reported(self):
        worker_queue.tick()
        output = self.metrics()
        lines = output.splitlines()
        for name, up, always_on in (("Dauerhaft", 0, 1), ("Schlafend", 0, 0)):
            self.assertIn(f'kikokon_worker_up{{worker="{name}"}} {up}', lines)
            self.assertIn(f'kikokon_worker_always_on{{worker="{name}"}} {always_on}', lines)
        self.assertNotIn("example.org", output)

    def test_without_switch_the_tick_does_nothing_as_before(self):
        Worker.objects.update(always_on=False)
        worker_queue.tick()
        self.background.assert_not_called()
        self.get.assert_not_called()

    def test_frozen_worker_neither_blocks_others_nor_piles_up(self):
        Worker.objects.filter(pk=self.sleeper.pk).update(always_on=True)
        self.get.side_effect = lambda url, **kwargs: status_reply()

        def freeze(fn, worker):
            if worker.pk != self.permanent.pk:
                fn(worker)

        self.background.side_effect = freeze
        worker_queue.tick()
        self.assertIs(self.state(self.sleeper), True)
        self.assertIs(self.state(self.permanent), True)
        worker_queue.tick()
        # Die alte Abfrage hängt noch: keine zweite, aber der Worker gilt als nicht erreichbar.
        self.assertIs(self.state(self.permanent), False)
        started = [call.args[1].pk for call in self.background.call_args_list]
        self.assertEqual(started, [self.permanent.pk, self.sleeper.pk, self.sleeper.pk])

    def test_failed_start_or_poll_does_not_stop_the_queue(self):
        with patch.object(worker_repair, "poll_always_on", side_effect=RuntimeError), \
                patch.object(worker_repair, "refresh_waiters") as refresh:
            WorkerQueueEntry.objects.create(run=AgentExecutionRun.objects.create(status="PENDING"))
            with self.assertLogs("apps.ai_assistant.worker_queue", "ERROR"):
                worker_queue.tick()
        refresh.assert_called_once_with()
        self.background.side_effect = RuntimeError
        with self.assertLogs("apps.ai_assistant.worker_repair", "WARNING"):
            worker_repair.poll_always_on()
        self.assertEqual(worker_repair._open_polls, set())

    def test_unusable_configuration_counts_as_outage(self):
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]), \
                self.assertLogs("apps.ai_assistant.worker_repair", "WARNING") as logs:
            worker_queue.tick()
        self.assertIs(self.state(self.permanent), False)
        self.assertNotIn("example.org", "".join(logs.output))
        Worker.objects.filter(pk=self.permanent.pk).update(reachable=True)
        with patch.object(WorkerService, "auth_headers", side_effect=secret_box.SecretDecryptError), \
                self.assertLogs("apps.ai_assistant.worker_repair", "WARNING"):
            worker_queue.tick()
        self.assertIs(self.state(self.permanent), False)

    def test_database_error_is_no_worker_outage(self):
        for error in (OperationalError, InterfaceError):
            with self.subTest(error=error.__name__), \
                    patch.object(WorkerService, "auth_headers", side_effect=error("geheim.example.org")), \
                    self.assertLogs("apps.ai_assistant.worker_repair", "WARNING") as logs:
                worker_queue.tick()
            self.assertIs(self.state(self.permanent), True)
            self.assertIn(error.__name__, "".join(logs.output))
            self.assertNotIn("geheim", "".join(logs.output))
            self.assertEqual(worker_repair._open_polls, set())

    def test_disabled_cli_workers_are_neither_polled_nor_reported(self):
        Worker.objects.update(reachable=False)
        with patch("apps.ai_assistant.worker_repair.is_cli_worker_enabled", return_value=False), \
                patch("apps.ai_assistant.metrics.is_cli_worker_enabled", return_value=False):
            worker_queue.tick()
            lines = self.metrics().splitlines()
        self.get.assert_not_called()
        self.assertIn('kikokon_worker_always_on{worker="Dauerhaft"} 0', lines)

    def test_waiting_run_uses_the_polled_status_without_second_request(self):
        run = AgentExecutionRun.objects.create(status="PENDING")
        WorkerQueueEntry.objects.create(
            run=run, worker=self.permanent, worker_bound=True, start_parameters_enc="test",
        )
        self.background.side_effect = None  # Die Abfrage ist gestartet und noch offen.
        Worker.objects.filter(pk=self.permanent.pk).update(reachable=False)
        worker_queue.tick()
        self.get.assert_not_called()
        run.refresh_from_db()
        self.assertIn("Dauerhaft ist nicht erreichbar.", [step["detail"] for step in run.steps])
        self.magic.assert_not_called()


class AlwaysOnNeverWokenTests(AlwaysOnTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("apps.ai_assistant.worker_service.is_wol_enabled", return_value=True))

    def test_every_wake_path_skips_the_always_on_worker(self):
        client = WorkerService(self.permanent)
        self.assertFalse(client.can_wake())
        self.assertTrue(WorkerService(self.sleeper).can_wake())
        for result in (client.wake(), client.ensure_awake()):
            self.assertFalse(result["is_awake"])
            self.assertIn("nicht erreichbar", result["message"])
        with patch.object(client, "get_job", side_effect=[ValueError, ValueError, (200, {"state": "DONE"})]), \
                patch("apps.ai_assistant.worker_service.time.monotonic", side_effect=[0, 1, 32]), \
                patch("apps.ai_assistant.worker_service.time.sleep"):
            client.wait_for_job("job-test", 90)
        self.magic.assert_not_called()
        self.assertFalse(WorkerCounters.objects.exists())

    def test_wake_reports_a_reachable_worker_as_running(self):
        self.get.side_effect = [status_reply()]
        self.assertTrue(WorkerService(self.permanent).wake()["success"])

    def test_messages_do_not_call_the_worker_sleeping(self):
        client = WorkerService(self.permanent)
        self.assertIs(client.get_status()["always_on"], True)
        self.assertIs(WorkerService(self.sleeper).get_status()["always_on"], False)
        for text in (
            client.list_models("claude", refresh=True)["error"],
            client.render_design_html(html="<p>Test</p>", auto_wake=False)["error"],
        ):
            self.assertIn("nicht erreichbar", text)
            self.assertNotIn("schläft", text)


@override_settings(WORKER_ALLOWED_URLS=[ADDRESS_A])
class MagicPacketTests(TestCase):
    def test_no_packet_is_sent_to_an_always_on_worker(self):
        worker = Worker.objects.create(name="Dauerhaft", address=ADDRESS_A, always_on=True, wol_mac=MAC)
        with patch("apps.ai_assistant.worker_service.is_wol_enabled", return_value=True), \
                patch("apps.ai_assistant.worker_service.socket.socket") as sock:
            with self.assertRaisesMessage(ValueError, "läuft dauerhaft"):
                WorkerService(worker).send_magic_packet()
        sock.assert_not_called()


class AlwaysOnEndpointTests(AlwaysOnTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("apps.ai_assistant.worker_service.is_wol_enabled", return_value=True))
        self.post = self.enterContext(patch("requests.post", return_value=Mock(
            status_code=200, json=Mock(return_value={}),
        )))
        token = secrets.token_urlsafe()
        self.enterContext(override_settings(
            KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="role-test",
        ))
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_sleep_reaches_the_sleeping_worker_in_either_order(self):
        self.get.side_effect = lambda url, **kwargs: status_reply()
        for position in (1, 3):
            with self.subTest(position=position):
                self.post.reset_mock()
                Worker.objects.filter(pk=self.permanent.pk).update(position=position)
                response = self.client.post(
                    "/api/v1/ai/worker/sleep", content_type="application/json", **self.headers,
                )
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(response.json()["success"])
                self.assertEqual([call.args[0] for call in self.post.call_args_list], [f"{ADDRESS_B}/sleep"])
                # Der Status gehört zum Worker der Kopfzeile, also zum ersten in der Reihenfolge.
                self.assertIs(response.json()["status"]["always_on"], position == 1)
                self.assertIs(response.json()["status"]["is_awake"], position == 1)

    def test_wake_only_concerns_the_first_worker(self):
        response = self.client.post("/api/v1/ai/worker/wake", content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 409)
        self.magic.assert_not_called()
        Worker.objects.filter(pk=self.permanent.pk).update(position=3)
        response = self.client.post(
            "/api/v1/ai/worker/wake?wait_for_online=false", content_type="application/json", **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.magic.assert_called_once_with()

    def test_wake_and_sleep_are_refused(self):
        # Der zweite Worker kann nachweislich nicht schlafen.
        Worker.objects.filter(pk=self.sleeper.pk).update(status_checked_at=timezone.now())
        for action in ("wake", "sleep"):
            with self.subTest(action=action):
                response = self.client.post(
                    f"/api/v1/ai/worker/{action}", content_type="application/json", **self.headers,
                )
                self.assertEqual(response.status_code, 409)
                self.assertIn("läuft dauerhaft", response.json()["detail"])
        self.magic.assert_not_called()
        self.post.assert_not_called()

    def test_sleep_never_falls_back_to_an_always_on_worker(self):
        # Nur der dauerhaft laufende Worker meldet die Fähigkeit.
        self.get.side_effect = lambda url, **kwargs: status_reply(["sleep"] if ADDRESS_A in url else ["jobs"])
        Worker.objects.filter(pk=self.permanent.pk).update(position=3)
        response = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["success"])
        self.assertFalse(WorkerService(self.permanent).sleep()["success"])
        self.post.assert_not_called()

    def test_status_reports_the_switch(self):
        for worker, expected in ((self.permanent, True), (self.sleeper, False)):
            response = self.client.get(f"/api/v1/ai/worker/status?worker_id={worker.pk}", **self.headers)
            self.assertIs(response.json()["always_on"], expected)
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            response = self.client.get("/api/v1/ai/worker/status", **self.headers)
        self.assertIs(response.json()["always_on"], True)

    def test_header_status_comes_from_the_poll_without_own_request(self):
        for reachable, awake, detail in (
            (True, True, "Worker-Agent aktiv"),
            (False, False, "Worker nicht erreichbar."),
            (None, False, "Worker noch nicht geprüft."),
        ):
            with self.subTest(reachable=reachable):
                Worker.objects.filter(pk=self.permanent.pk).update(reachable=reachable)
                data = self.client.get("/api/v1/ai/worker/status", **self.headers).json()
                self.assertIs(data["is_awake"], awake)
                self.assertIs(data["agent_reachable"], awake)
                self.assertIs(data["not_checked"], reachable is None)
                self.assertTrue(data["status_detail"].startswith(detail), data["status_detail"])
                self.assertEqual(data["capabilities"], ["jobs"])
                # Nicht gespeicherte Werte sind unbekannt und keine erfundenen Standardwerte.
                for key in ("cpu_temp_c", "idle_minutes", "claude_installed", "claude_authenticated", "codex_installed"):
                    self.assertIsNone(data[key], key)
                self.assertEqual(data["agent_version"], "")
        self.get.assert_not_called()

    def test_header_status_of_other_workers_is_still_requested(self):
        self.get.side_effect = [status_reply()]
        data = self.client.get(f"/api/v1/ai/worker/status?worker_id={self.sleeper.pk}", **self.headers).json()
        self.assertEqual(self.polled(), [f"{ADDRESS_B}/status"])
        self.assertEqual(self.get.call_args.kwargs["timeout"], 1.2)
        self.assertIs(data["is_awake"], True)
        self.assertIs(data["not_checked"], False)
        self.assertIsNone(data["claude_installed"])  # nicht gemeldet
        self.assertEqual(data["cpu_temp_c"], 0.0)

    def test_unreported_programs_are_unknown(self):
        programs = ("agy", "claude", "codex", "gemini", "opencode")
        unknown = [f"{name}_installed" for name in programs] + ["claude_authenticated", "gemini_authenticated"]

        def ask(query=""):
            return self.client.get(f"/api/v1/ai/worker/status{query}", **self.headers).json()

        with self.subTest("schlafender Worker"):
            self.get.side_effect = requests.ConnectionError
            data = ask(f"?worker_id={self.sleeper.pk}")
            self.assertIs(data["is_awake"], False)
            self.assertEqual({key: data[key] for key in unknown}, dict.fromkeys(unknown))
        with self.subTest("erreichbarer Worker"):
            self.get.side_effect = [status_reply(claude_installed=True, codex_installed=False, agy_installed=True)]
            data = ask(f"?worker_id={self.sleeper.pk}")
            self.assertEqual((data["claude_installed"], data["codex_installed"], data["agy_installed"]), (True, False, True))
            self.assertIsNone(data["gemini_installed"])
        with self.subTest("ohne Worker"), patch.dict("os.environ", {"WORKER_HOST": ""}):
            Worker.objects.all().delete()
            self.get.side_effect = requests.ConnectionError
            data = ask()
            self.assertIs(data["is_awake"], False)
            self.assertEqual({key: data[key] for key in unknown}, dict.fromkeys(unknown))

    def test_sleep_answer_uses_the_polled_state_of_the_first_worker(self):
        self.get.side_effect = lambda url, **kwargs: status_reply()
        response = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json", **self.headers)
        self.assertIs(response.json()["status"]["is_awake"], True)
        self.assertNotIn(f"{ADDRESS_A}/status", self.polled())

    def test_mention_list_uses_the_polled_state(self):
        profiles = [{"id": "codex", "name": "Codex CLI", "adapter": "codex", "mention_handle": "codex"}]
        with patch("apps.collaboration.services.configured_cli_mention_profiles", return_value=profiles), \
                patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=False), \
                patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
                patch("apps.ai_assistant.services.OllamaService.check_connection", return_value={}):
            for reachable, suffix in ((True, "Worker"), (False, "nicht erreichbar"), (None, "noch nicht geprüft")):
                Worker.objects.filter(pk=self.permanent.pk).update(reachable=reachable)
                agents = self.client.get("/api/v1/collaboration/mention-agents", **self.headers).json()
                self.assertEqual([agent["label"] for agent in agents], [f"Codex CLI ({suffix})"])
            self.get.assert_not_called()
            Worker.objects.filter(pk=self.permanent.pk).update(always_on=False)
            agents = self.client.get("/api/v1/collaboration/mention-agents", **self.headers).json()
            self.assertEqual([agent["label"] for agent in agents], ["Codex CLI (Auto-Wake)"])
            self.assertEqual(self.get.call_args.kwargs["timeout"], 0.5)

    def test_views_do_not_contact_a_worker_that_the_poll_could_not_reach(self):
        project = Project.objects.create(name="Test", repo_path="/srv/repos/test")
        task = Task.objects.create(title="Test", project=project, refined_at_commit="a" * 40)
        for reachable, text in ((False, "nicht erreichbar"), (None, "noch nicht geprüft")):
            Worker.objects.filter(pk=self.permanent.pk).update(reachable=reachable)
            for url, key in (
                (f"/api/v1/ai/worker/repo-health?project_id={project.pk}", "message"),
                ("/api/v1/ai/worker/models?cli=claude", "error"),
                (f"/api/v1/tasks/{task.pk}/freshness", "message"),
                (f"/api/v1/ai/worker/worktree/{task.pk}", "message"),
            ):
                with self.subTest(url=url, reachable=reachable):
                    response = self.client.get(url, **self.headers)
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertIn(text, response.json()[key])
        self.get.assert_not_called()
        self.post.assert_not_called()
        # Ausdrücklich ausgelöst: Hier zählt die echte Antwort.
        self.client.get("/api/v1/ai/worker/models?cli=claude&refresh=true", **self.headers)
        self.assertEqual(self.polled(), [f"{ADDRESS_A}/status"])

    def test_worktree_view_answers_when_the_worker_address_is_no_longer_allowed(self):
        project = Project.objects.create(name="Test", repo_path="/srv/repos/test")
        task = Task.objects.create(title="Test", project=project, refined_at_commit="a" * 40)
        TaskWorkerBinding.objects.create(task=task, worker=self.permanent)
        with override_settings(WORKER_ALLOWED_URLS=[ADDRESS_B]):
            response = self.client.get(f"/api/v1/ai/worker/worktree/{task.pk}", **self.headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIs(response.json()["supported"], False)
        self.assertIn("nicht freigegeben", response.json()["message"])
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_admin_can_switch_and_sees_reachability(self):
        url = f"/api/v1/workers/{self.sleeper.pk}"
        response = self.client.patch(
            url, {"always_on": True}, content_type="application/json", **self.headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIs(response.json()["always_on"], True)
        self.assertIs(response.json()["reachable"], False)
        self.assertEqual(response.json()["wol_mac"], MAC)
        created = self.client.post(
            "/api/v1/workers", {"name": "Neu", "address": ADDRESS_A}, content_type="application/json", **self.headers,
        )
        self.assertIs(created.json()["always_on"], False)


class AlwaysOnRuleTests(SimpleTestCase):
    def test_alarm_uses_exactly_the_exported_metrics(self):
        from .metrics import METRICS

        path = Path(settings.BASE_DIR).parent / "deploy/waechter/prometheus/rules/kikokon.rules.yml"
        groups = yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]
        rules = {rule["alert"]: rule for group in groups for rule in group["rules"] if "alert" in rule}
        self.assertEqual(
            rules["KIKokonDauerhafterWorkerAusgefallen"]["expr"],
            "kikokon_worker_up == 0 and kikokon_worker_always_on == 1",
        )
        self.assertLessEqual({"kikokon_worker_up", "kikokon_worker_always_on"}, set(METRICS))
        self.assertIn("KIKokonWorkerNichtErreichbar", rules)
