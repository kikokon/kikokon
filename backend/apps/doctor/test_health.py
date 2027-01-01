from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import OperationalError
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.doctor import api_errors, health
from apps.projects.models import Project
from apps.tasks.models import Task
from config.middleware import ApiErrorLoggingMiddleware


class OperationsHealthTests(TestCase):
    url = "/api/v1/health/operations"

    def setUp(self):
        self.probe = self.enterContext(patch("apps.ai_assistant.worker_service.WorkerService.get_status"))

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_disabled_worker_and_no_running_job(self):
        with self.assertNumQueries(1):
            response = self.client.get(self.url)
        self.probe.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["worker_online"], "disabled")
        self.assertIsNone(response.json()["oldest_run_age_seconds"])

    @override_settings(CLI_WORKER_ENABLED=True, KIKOKON_PROFILE="organisation")
    def test_only_aggregates_and_oldest_started_run(self):
        now = timezone.now()
        secret = uuid4().hex
        person_id = str(uuid4())
        task = Task.objects.create(project=Project.objects.create(name="Test"), title="Auftrag intern")
        for age in (10, 90):
            AgentExecutionRun.objects.create(
                task=task, title=task.title, status="PENDING", started_at=now - timedelta(seconds=age),
                triggered_by="po-test", summary=person_id,
            )
        AgentExecutionRun.objects.create(status="PENDING")
        AgentExecutionRun.objects.create(status="SUCCESS", started_at=now - timedelta(hours=1))
        self.probe.return_value = {"is_awake": True, "agent_reachable": True, "token": secret, "name": "po-test"}
        with override_settings(KIKOKON_API_TOKEN=secret), patch("django.utils.timezone.now", return_value=now):
            with self.assertNumQueries(3):
                response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {
            "worker_online", "oldest_run_age_seconds", "api_error_rate", *health.WORKER_COUNTS,
        })
        self.assertIs(response.json()["worker_online"], True)
        self.assertEqual(response.json()["oldest_run_age_seconds"], 90)
        self.probe.assert_called_once_with(timeout=0.25)
        for private in (secret, person_id, "po-test", task.title, str(task.pk)):
            self.assertNotContains(response, private)

    @override_settings(CLI_WORKER_ENABLED=True)
    def test_failed_checks_preserve_http_200_and_other_values(self):
        self.probe.side_effect = TimeoutError(uuid4().hex)
        with patch("django.db.backends.utils.CursorWrapper.execute", side_effect=OperationalError(uuid4().hex)):
            response = self.client.get(self.url)
            self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["worker_online"])
        self.assertIsNone(response.json()["oldest_run_age_seconds"])
        self.assertIn("api_error_rate", response.json())

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_failed_rate_does_not_hide_worker_or_run(self):
        now = timezone.now()
        AgentExecutionRun.objects.create(status="PENDING", started_at=now - timedelta(seconds=15))
        with patch.object(api_errors, "rate", side_effect=ValueError(uuid4().hex)), patch(
            "django.utils.timezone.now", return_value=now
        ):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "worker_online": "disabled", "oldest_run_age_seconds": 15, "api_error_rate": None,
            **dict.fromkeys(health.WORKER_COUNTS, 0),
        })

    @override_settings(CLI_WORKER_ENABLED=True)
    def test_unreachable_agent_is_offline(self):
        self.probe.return_value = {"is_awake": True, "agent_reachable": False}
        self.assertIs(self.client.get(self.url).json()["worker_online"], False)

    @override_settings(CLI_WORKER_ENABLED=False)
    def test_error_rate_counts_only_api_server_errors_and_expires(self):
        factory = RequestFactory()
        with patch.object(api_errors, "counters", api_errors.new_counters()), patch.object(
            api_errors, "monotonic", return_value=1000
        ) as clock:
            for path, code in (
                ("/api/v1/tasks", 200),
                ("/api/v1/tasks", 400),
                ("/api/v1/tasks", 503),
                ("/other", 500),
                ("/api/v1/health", 200),
            ):
                middleware = ApiErrorLoggingMiddleware(lambda request: HttpResponse(status=code))
                middleware(factory.get(path))
            for _ in range(2):
                self.assertEqual(self.client.get(self.url).json()["api_error_rate"], 1 / 3)
            clock.return_value += 300
            self.assertIsNone(self.client.get(self.url).json()["api_error_rate"])
