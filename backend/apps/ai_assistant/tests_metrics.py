"""Messwerte zu Automatikläufen, Rückfragen, Zwischenfällen und Folgetasks für Prometheus."""
import ast
import json
import re
import secrets
from datetime import timedelta
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.ai_assistant.followups import FOLLOWUP_TAG
from apps.ai_assistant.models import AgentExecutionRun, AgentQuestion, AutomationRun, Worker, WorkerQueueEntry
from apps.ai_assistant.models_workers import WorkerCounters
from apps.ai_assistant.worker_repair import probe_job, requeue
from apps.ai_assistant.worker_service import WorkerService
from apps.projects.models import Project
from apps.tasks.models import Task

URL = "/api/v1/metrics"
TOKEN = "messwerte" * 4
INCIDENT = {"source": "report", "what": "GEHEIMER-VORFALL", "command": "rm x"}


@override_settings(KIKOKON_METRICS_TOKEN=TOKEN)
class MetricsTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="GEHEIMES-PROJEKT")
        self.now = timezone.now()

    def _task(self, title="GEHEIMER-TITEL", **kwargs):
        return Task.objects.create(title=title, project=self.project, **kwargs)

    def _aged(self, obj, **age):
        type(obj).objects.filter(pk=obj.pk).update(created_at=self.now - timedelta(**age))
        return obj

    def _run(self, **kwargs):
        return AgentExecutionRun.objects.create(task=None, **kwargs)

    def _get(self, token=TOKEN):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        return self.client.get(URL, **headers)

    def _values(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        return {
            m[1]: float(m[2])
            for m in re.finditer(r"^(kikokon_\S+) (\S+)$", response.content.decode(), re.M)
        }

    def test_incidents_are_counted_per_window_and_until_acknowledged(self):
        self._run(incidents=[INCIDENT, INCIDENT])
        self._aged(self._run(incidents=[INCIDENT], incidents_acknowledged_at=self.now), days=3)
        self._aged(self._run(incidents=[INCIDENT]), days=40)
        self._run()
        values = self._values()
        self.assertEqual(values['kikokon_incidents{window="24h"}'], 2)
        self.assertEqual(values['kikokon_incidents{window="7d"}'], 3)
        self.assertEqual(values['kikokon_incidents{window="30d"}'], 3)
        # Auch ein alter, nie bestätigter Zwischenfall bleibt offen
        self.assertEqual(values["kikokon_incidents_unacknowledged"], 3)

    def test_only_tasks_created_by_ai_runs_count(self):
        self._task(tags=[FOLLOWUP_TAG])
        self._aged(self._task(tags=["x", FOLLOWUP_TAG], status="DONE"), days=5)
        self._task(tags=[f"kein-{FOLLOWUP_TAG}"])
        self._task()
        values = self._values()
        self.assertEqual(values['kikokon_followup_tasks_created{window="24h"}'], 1)
        self.assertEqual(values['kikokon_followup_tasks_created{window="7d"}'], 2)
        self.assertEqual(values["kikokon_followup_tasks_open"], 1)

    def test_questions_with_age_of_the_oldest_open_one(self):
        task = self._task()
        self._aged(AgentQuestion.objects.create(task=task, question="GEHEIME-FRAGE"), hours=2)
        self._aged(AgentQuestion.objects.create(task=task, question="?", status="ANSWERED"), days=2)
        values = self._values()
        self.assertEqual(values['kikokon_questions_asked{window="24h"}'], 1)
        self.assertEqual(values['kikokon_questions_asked{window="7d"}'], 2)
        self.assertEqual(values["kikokon_questions_open"], 1)
        self.assertAlmostEqual(values["kikokon_question_oldest_open_age_seconds"], 7200, delta=60)

    def test_automation_runs_and_reason_of_each_halt(self):
        AutomationRun.objects.create(task=self._task(), state="ACTIVE")
        AutomationRun.objects.create(task=self._task(), state="HALTED", halt_code="QUESTION")
        AutomationRun.objects.create(task=self._task(), state="HALTED", halt_code="QUESTION")
        AutomationRun.objects.create(task=self._task(), state="HALTED", halt_code="QUOTA")
        AutomationRun.objects.create(task=self._task(), state="DONE", halt_code="CI_FAILED")
        values = self._values()
        self.assertEqual(values['kikokon_automation_runs{state="active"}'], 1)
        self.assertEqual(values['kikokon_automation_runs{state="halted"}'], 3)
        self.assertEqual(values['kikokon_automation_halted{reason="QUESTION"}'], 2)
        self.assertEqual(values['kikokon_automation_halted{reason="QUOTA"}'], 1)
        self.assertNotIn('kikokon_automation_halted{reason="CI_FAILED"}', values)

    def test_agent_runs_by_result(self):
        self._run(status="SUCCESS")
        self._run(status="FAILED")
        self._aged(self._run(status="FAILED"), days=2)
        self._run(status="PENDING")
        values = self._values()
        self.assertEqual(values['kikokon_agent_runs{status="success",window="24h"}'], 1)
        self.assertEqual(values['kikokon_agent_runs{status="failed",window="24h"}'], 1)
        self.assertEqual(values['kikokon_agent_runs{status="failed",window="7d"}'], 2)
        self.assertEqual(values['kikokon_agent_runs{status="cancelled",window="7d"}'], 0)
        self.assertEqual(values["kikokon_agent_runs_open"], 1)

    def test_empty_database_reports_zero_instead_of_missing_values(self):
        values = self._values()
        self.assertEqual(values["kikokon_questions_open"], 0)
        self.assertEqual(values["kikokon_question_oldest_open_age_seconds"], 0)
        self.assertEqual(values['kikokon_incidents{window="30d"}'], 0)
        self.assertEqual(values['kikokon_automation_runs{state="halted"}'], 0)

    def test_contains_numbers_only_and_no_content(self):
        task = self._task(tags=[FOLLOWUP_TAG])
        self._run(title="GEHEIMER-LAUF", incidents=[INCIDENT])
        AgentQuestion.objects.create(task=task, question="GEHEIME-FRAGE")
        AutomationRun.objects.create(task=task, state="HALTED", halt_code="QUESTION", halt_reason="GEHEIMER-GRUND")
        response = self._get()
        self.assertEqual(response["Content-Type"], "text/plain; version=0.0.4; charset=utf-8")
        self.assertNotIn("GEHEIM", response.content.decode().upper())

    def test_query_count_does_not_grow_with_data(self):
        with self.assertNumQueries(7):
            self._get()
        for _ in range(5):
            self._run(incidents=[INCIDENT])
            self._task(tags=[FOLLOWUP_TAG])
            worker = Worker.objects.create(name=secrets.token_hex(8), address="https://example.org")
            WorkerQueueEntry.objects.create(run=self._run(status="PENDING"), worker=worker)
        with self.assertNumQueries(7):
            self._get()


@override_settings(WORKER_ALLOWED_URLS=["https://example.org"])
class WorkerMetricsTests(TestCase):
    def setUp(self):
        self.token = secrets.token_urlsafe()
        self.enterContext(override_settings(KIKOKON_METRICS_TOKEN=self.token))
        self.worker = Worker.objects.create(name="A", address="https://example.org", reachable=True, max_parallel=3)
        self.other = Worker.objects.create(name="B", address="https://example.org", reachable=False)

    def output(self):
        response = self.client.get(URL, HTTP_AUTHORIZATION=f"Bearer {self.token}")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_worker_load_and_waiting_jobs(self):
        now = timezone.now()
        AgentExecutionRun.objects.create(status="PENDING", worker=self.worker, started_at=now)
        AgentExecutionRun.objects.create(status="SUCCESS", worker=self.worker, started_at=now)
        for worker, seconds in [(self.worker, 60), (self.worker, 30), (None, 90)]:
            run = AgentExecutionRun.objects.create(status="PENDING")
            entry = WorkerQueueEntry.objects.create(run=run, worker=worker, worker_bound=bool(worker))
            WorkerQueueEntry.objects.filter(pk=entry.pk).update(arrived_at=now - timedelta(seconds=seconds))
        with patch("apps.ai_assistant.metrics.timezone.now", return_value=now):
            lines = self.output().splitlines()
        for name, values in [
            ("worker_up", (1, 0)),
            ("worker_jobs_running", (1, 0)),
            ("worker_jobs_max", (3, 1)),
            ("worker_queue_length", (2, 0)),
            ("worker_queue_oldest_age_seconds", (60, 0)),
        ]:
            for worker, value in zip(("A", "B"), values):
                self.assertIn(f'kikokon_{name}{{worker="{worker}"}} {value}', lines)
        for sample in ("kikokon_queue_length 3", "kikokon_queue_oldest_age_seconds 90"):
            name = sample.split()[0]
            self.assertEqual([line for line in lines if line.startswith(name)], [sample])

    def test_unchecked_worker_has_no_up_sample(self):
        Worker.objects.create(name="C", address="https://example.org")
        lines = self.output().splitlines()
        self.assertFalse(any(line.startswith('kikokon_worker_up{worker="C"}') for line in lines))
        self.assertIn('kikokon_worker_jobs_max{worker="C"} 1', lines)
        for metric in (
            "jobs_running", "queue_length", "queue_oldest_age_seconds",
            "wake_attempts_total", "http_409_total", "repairs_total",
        ):
            self.assertIn(f'kikokon_worker_{metric}{{worker="C"}} 0', lines)

    def test_workers_follow_their_configured_order(self):
        Worker.objects.filter(pk=self.worker.pk).update(position=20)
        Worker.objects.filter(pk=self.other.pk).update(position=10)
        self.assertEqual(re.findall(r'kikokon_worker_jobs_max{worker="(.)"}', self.output()), ["B", "A"])

    def test_only_escaped_name_and_no_credentials(self):
        self.worker.name = 'A"\\\nB'
        token = secrets.token_urlsafe()
        with patch("apps.projects.secret_box._load_keys", return_value=[secrets.token_bytes(32)]):
            self.worker.set_token(token)
            self.worker.save()
        output = self.output()
        self.assertNotIn(self.worker.address, output)
        self.assertNotIn(token, output)
        self.assertNotIn(self.worker.token_enc, output)
        self.assertIn(r'kikokon_worker_up{worker="A\"\\\nB"} 1', output.splitlines())

    def test_events_increment_only_the_affected_worker(self):
        client = WorkerService(self.worker)
        with patch.object(client, "get_status", return_value={"is_awake": False}), \
                patch.object(client, "send_magic_packet"), \
                patch("apps.ai_assistant.worker_service.is_wol_enabled", return_value=True):
            client.wol_enabled = True
            client.wake(wait_for_online=False)
        with patch("requests.post", return_value=Mock(status_code=409, json=Mock(return_value={}))):
            client.start_job({"job_id": "job-test"})
            client.start_job({"job_id": "job-test"})
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker)
        WorkerQueueEntry.objects.create(run=run, worker=self.worker, state="ASSIGNED", start_parameters_enc="test")
        for _ in range(2):
            requeue(WorkerQueueEntry.objects.filter(state="ASSIGNED"), timezone.now())
        lines = self.output().splitlines()
        for event, value in [("wake_attempts", 1), ("http_409", 2), ("repairs", 1)]:
            name = f"kikokon_worker_{event}_total"
            self.assertIn(f"# TYPE {name} counter", lines)
            self.assertIn(f'{name}{{worker="A"}} {value}', lines)
            self.assertIn(f'{name}{{worker="B"}} 0', lines)

    def test_repeated_status_checks_count_only_one_recovery(self):
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker, worker_job_id="job-test")
        with patch.object(WorkerService, "get_job", side_effect=[
            (200, {"state": "RUNNING"}), (200, {"state": "RUNNING"}), (404, {}),
        ]):
            for _ in range(3):
                probe_job(run, resume=True)
                run.refresh_from_db()
        lines = self.output().splitlines()
        self.assertIn('kikokon_worker_repairs_total{worker="A"} 2', lines)
        help_text = next(line for line in lines if line.startswith("# HELP kikokon_worker_repairs_total "))
        self.assertIn("freigegeben", help_text)

    def test_counter_updates_existing_row_without_reading(self):
        WorkerCounters.objects.create(worker=self.worker, repairs=1)
        with CaptureQueriesContext(connection) as queries:
            WorkerCounters.increment(self.worker.pk, "repairs")
        self.assertEqual([query["sql"].split()[0] for query in queries], ["UPDATE"])
        self.assertEqual(WorkerCounters.objects.get(worker=self.worker).repairs, 2)

    def test_counter_retries_update_after_concurrent_creation(self):
        counters = WorkerCounters.objects.create(worker=self.worker, repairs=1)
        rows = WorkerCounters.objects.filter(worker=self.worker)
        # Die erste Erhöhung sieht die konkurrierend angelegte Zeile noch nicht.
        with patch.object(WorkerCounters.objects, "filter", return_value=rows), \
                patch.object(rows, "update", wraps=rows.update, side_effect=[0, DEFAULT]) as update:
            WorkerCounters.increment(self.worker.pk, "repairs")
        self.assertEqual(update.call_count, 2)
        counters.refresh_from_db()
        self.assertEqual(counters.repairs, 2)

    def test_counter_error_preserves_requeue_and_event(self):
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker)
        entry = WorkerQueueEntry.objects.create(
            run=run, worker=self.worker, state="ASSIGNED", start_parameters_enc="test",
        )
        with transaction.atomic(), patch.object(WorkerCounters, "increment", side_effect=DatabaseError):
            requeue(WorkerQueueEntry.objects.filter(pk=entry.pk), timezone.now())
        entry.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(entry.state, WorkerQueueEntry.State.WAITING)
        self.assertEqual(run.steps[-1]["code"], "WORKER_REPAIR")
        self.assertEqual(run.steps[-1]["title"], "Wieder eingereiht")

    def test_wake_during_job_is_counted_once(self):
        client = WorkerService(self.worker)
        responses = [ValueError, ValueError, ValueError, (200, {"state": "DONE"})]
        with patch.object(client, "get_job", side_effect=responses), \
                patch.object(client, "send_magic_packet") as send, \
                patch("apps.ai_assistant.worker_service.time.monotonic", side_effect=[0, 1, 32, 33]), \
                patch("apps.ai_assistant.worker_service.time.sleep"):
            client.wait_for_job("job-test", 90)
        send.assert_called_once_with()
        self.assertIn('kikokon_worker_wake_attempts_total{worker="A"} 1', self.output().splitlines())


class MetricsAccessTests(TestCase):
    def _status(self, **headers):
        return self.client.get(URL, **headers).status_code

    @override_settings(KIKOKON_METRICS_TOKEN="")
    def test_disabled_without_configured_token(self):
        self.assertEqual(self._status(), 401)
        self.assertEqual(self._status(HTTP_AUTHORIZATION="Bearer "), 401)

    @override_settings(KIKOKON_METRICS_TOKEN=TOKEN)
    def test_requires_exactly_this_token(self):
        self.assertEqual(self._status(), 401)
        self.assertEqual(self._status(HTTP_AUTHORIZATION="Bearer falsch"), 401)
        self.assertEqual(self._status(HTTP_AUTHORIZATION="Bearer fälsch"), 401)
        self.assertEqual(self._status(HTTP_AUTHORIZATION=f"Bearer {TOKEN}"), 200)

    @override_settings(KIKOKON_METRICS_TOKEN=TOKEN, KIKOKON_API_TOKEN="a" * 40)
    def test_metrics_token_opens_nothing_else(self):
        response = self.client.get("/api/v1/tasks", HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self._status(HTTP_AUTHORIZATION="Bearer " + "a" * 40), 401)


class MetricsDashboardTests(SimpleTestCase):
    def _dashboard(self):
        path = Path(settings.BASE_DIR).parent / "deploy" / "waechter" / "grafana" / "kikokon-ki-laeufe.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_worker_panel_repeats_for_each_worker_and_shows_all_worker_metrics(self):
        from apps.ai_assistant.metrics import METRICS

        dashboard = self._dashboard()
        variable = next(item for item in dashboard["templating"]["list"] if item["name"] == "worker")
        self.assertEqual(variable["query"], "label_values(kikokon_worker_jobs_max, worker)")
        self.assertTrue(variable["includeAll"])
        panel = next(panel for panel in dashboard["panels"] if panel.get("repeat") == "worker")
        self.assertIn("$worker", panel["title"])
        expected = {name for name in METRICS if name.startswith("kikokon_worker_")}
        self.assertEqual(
            {target["expr"] for target in panel["targets"]},
            {name + '{worker="$worker"}' for name in expected},
        )

    def test_every_halt_code_has_a_german_label(self):
        source = Path(settings.BASE_DIR) / "apps" / "ai_assistant" / "automation.py"
        codes = {
            constant.value
            for call in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
            if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "_halt"
            for constant in ast.walk(call.args[1])
            if isinstance(constant, ast.Constant) and re.fullmatch(r"[A-Z_]{4,}", str(constant.value))
        }
        self.assertIn("NO_TEST_EVIDENCE", codes)
        labelled = [
            {override["matcher"]["options"] for override in panel["fieldConfig"]["overrides"]}
            for panel in self._dashboard()["panels"]
            if any("kikokon_automation_halted" in target["expr"] for target in panel["targets"])
        ]
        self.assertEqual(len(labelled), 2)
        for labels in labelled:
            self.assertEqual(codes - labels, set())

    def test_dashboard_uses_only_existing_metrics(self):
        from apps.ai_assistant.metrics import METRICS

        dashboard = self._dashboard()
        used = {
            name
            for panel in dashboard["panels"]
            for target in panel["targets"]
            for name in re.findall(r"kikokon_[a-z0-9_]+", target["expr"])
        }
        self.assertTrue(used)
        self.assertLessEqual(used, set(METRICS))
