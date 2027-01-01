"""Kontingent der KI-Konten im Backend (TW-745)."""
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from secrets import token_urlsafe
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils import timezone
from requests.exceptions import ConnectionError as RequestsConnectionError

from apps.system_settings.models import SystemSettings
from config.test_client import ApiReader

from . import worker_quota
from .models import AgentExecutionRun, Worker
from .router import _finish_worker_run
from .tests_worker_client import response
from .worker_service import WorkerService

URL = "/api/v1/ai/worker/quota"
OVERVIEW = "/api/v1/automation/overview"
HEADER = "X-KIKokon-Codex-Quota-Interval"


@override_settings(WORKER_ALLOWED_URLS=["https://example.org", "https://other.example.org"])
class WorkerQuotaTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.enterContext(patch("apps.ai_assistant.router.close_old_connections"))
        self.enterContext(patch("apps.ai_assistant.automation.resume_orphaned_automation_runs"))
        self.requests = self.enterContext(patch("requests.get"))
        self.now = int(timezone.now().timestamp())
        self.worker = Worker.objects.create(name="A", address="https://example.org", position=1)
        self.settings_row = SystemSettings.get_solo()
        self.settings_row.ai_worker_profiles = [
            {"id": f"worker-{cli}", "name": cli, "adapter": cli, "kind": "CLI", "enabled": True}
            for cli in ("codex", "claude", "agy")
        ]
        self.settings_row.ai_worker_routes = {"IMPLEMENTATION": "worker-codex"}
        self.settings_row.save()

    def window(self, minutes=300, **changes):
        return {"window_minutes": minutes, "status": "ok", "used_percent": 16, "resets_at": self.now + 3600,
                "reported_at": self.now - 180, **changes}

    def report(self, *quota, worker=None, **data):
        self.requests.return_value = response(200, capabilities=["jobs"], **({"quota": list(quota)} if quota else {}), **data)
        result = WorkerService(worker or self.worker).get_status()
        self.worker.refresh_from_db()
        return result

    def quota(self, profile="worker-codex", **filters):
        answer = self.client.get(URL, {"profile_id": profile, **filters}, role="DEVELOPER")
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()

    def card(self):
        answer = self.client.get(OVERVIEW, role="DEVELOPER")
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()["workers"][0]

    def test_codex_windows_reach_overview_and_profile(self):
        weekly = self.window(10080, resets_at=self.now + 6 * 86400)
        self.report({"cli": "codex", "windows": [self.window(status="exhausted", used_percent=100), weekly]})
        self.requests.reset_mock()
        rows = self.card()["quota"]
        self.assertEqual([(row["cli"], row["window_minutes"], row["status"], row["used_percent"]) for row in rows],
                         [("codex", 300, "exhausted", 100), ("codex", 10080, "ok", 16)])
        self.assertEqual(datetime.fromisoformat(rows[0]["reported_at"]).timestamp(), self.now - 180)
        self.assertEqual(datetime.fromisoformat(rows[0]["resets_at"]).timestamp(), self.now + 3600)
        self.assertTrue(rows[0]["label"])
        for profile in ("worker-codex", ""):
            self.assertEqual(self.quota(profile), [{**row, "worker_name": "A"} for row in rows])
        self.assertEqual((self.quota("worker-claude"), self.quota("fehlt")), ([], []))
        self.requests.assert_not_called()  # Anzeige nur aus der Datenbank

    def test_same_account_appears_once_per_worker(self):
        other = Worker.objects.create(name="B", address="https://other.example.org", position=2)
        for worker in (self.worker, other):
            self.report({"cli": "codex", "windows": [self.window()]}, worker=worker)
        self.assertEqual([row["worker_name"] for row in self.quota()], ["A", "B"])

    def test_quota_needs_a_login(self):
        answer = Client().get(URL, {"profile_id": "worker-codex"})
        self.assertEqual(answer.status_code, 401)

    def test_profile_is_resolved_for_the_given_purpose(self):
        self.settings_row.ai_worker_profiles[0]["purposes"] = ["ANALYSIS"]
        self.settings_row.ai_worker_routes = {"ANALYSIS": "worker-codex"}
        self.settings_row.save()
        self.report({"cli": "codex", "windows": [self.window()]})
        self.assertEqual(self.quota(), [])
        for profile in ("worker-codex", ""):
            self.assertEqual(len(self.quota(profile, purpose="ANALYSIS")), 1)

    def test_claude_reports_are_merged_per_window(self):
        week = self.window(10080, status="exhausted", used_percent=None, resets_at=self.now + 86400)
        old = self.window(status="exhausted", used_percent=None, reported_at=self.now - 600)
        new = self.window(used_percent=None)
        self.report({"cli": "claude", "windows": [week, old]})
        self.report({"cli": "claude", "windows": [new]})  # Etwa nach einem Neustart des Workers
        self.assertEqual(self.worker.quota, {"claude": [new, week]})
        self.report({"cli": "claude", "windows": [old]})
        self.assertEqual(self.worker.quota, {"claude": [new, week]})
        self.report({"cli": "claude", "windows": []})
        self.assertEqual(self.worker.quota, {})

    def test_codex_report_replaces_all_windows(self):
        self.report({"cli": "codex", "windows": [self.window(), self.window(10080)]})
        self.report({"cli": "codex", "windows": [self.window(10080)]})
        self.assertEqual(self.worker.quota, {"codex": [self.window(10080)]})

    def test_late_codex_answer_does_not_replace_a_newer_one(self):
        newer = self.window(used_percent=80, reported_at=self.now - 10)
        self.report({"cli": "codex", "windows": [newer]})
        self.report({"cli": "codex", "windows": [self.window(used_percent=20)]})
        self.assertEqual(self.worker.quota, {"codex": [newer]})

    def test_claude_without_subscription_has_no_quota(self):
        """Ein API-Schlüssel meldet kein Kontingent, auch nicht den Rest des vorigen Kontos."""
        quota = {"cli": "claude", "windows": [self.window(status="exhausted", used_percent=None)]}
        for auth, info, kept in ((True, "claude.ai", True), (False, "wird geprüft", True), (True, "api_key", False),
                                 (False, "none", False), (False, "", False), (True, "third_party", False)):
            with self.subTest(info):
                Worker.objects.update(quota={})
                self.report(quota, claude_installed=True, claude_authenticated=True, claude_auth_info="oauth_token")
                self.assertEqual(len(self.quota("worker-claude")), 1)
                self.report(claude_installed=True, claude_authenticated=auth, claude_auth_info=info)
                self.assertEqual(bool(self.worker.quota), kept)
                self.report(quota, claude_installed=True, claude_authenticated=auth, claude_auth_info=info)
                self.assertEqual(bool(self.worker.quota), kept)

    def test_store_writes_before_it_reads(self):
        """SQLite wechselt nicht von einer Lese- zur Schreibsperre, sonst ginge eine Meldung verloren."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as captured:
            worker_quota.store(self.worker.pk, {"agy": []})
        statements = [row["sql"] for row in captured if not row["sql"].startswith(("SAVEPOINT", "RELEASE"))]
        self.assertTrue(statements[0].startswith("UPDATE"), statements)

    def test_agy_pause_is_never_given_to_a_guessed_worker(self):
        reset = timezone.now() + timedelta(hours=1)
        worker_quota.note_agy_run(None, "KONTINGENT", reset)
        self.assertEqual(len(self.quota("worker-agy")), 1)  # nur ein Worker, also eindeutig
        Worker.objects.create(name="B", address="https://other.example.org", position=2)
        worker_quota.note_agy_run(None, "OK", None)
        self.assertEqual(len(self.quota("worker-agy")), 1)
        Worker.objects.update(quota={})
        worker_quota.note_agy_run(None, "KONTINGENT", reset)
        self.assertEqual(self.quota("worker-agy"), [])

    def test_switched_off_worker_is_not_asked_after_a_run(self):
        self.worker.operating_state = Worker.OperatingState.OFF
        self.worker.save()
        WorkerService(self.worker).refresh_quota()
        self.requests.assert_not_called()

    def test_finished_run_reads_the_quota_of_its_worker(self):
        Worker.objects.create(name="B", address="https://other.example.org", position=0)
        with patch("apps.ai_assistant.router.run_in_background") as background:
            self.finish("worker-agy", "Fertig.", success=True)
            background.assert_not_called()
            self.finish("worker-codex", "Fertig.", success=True)
        refresh, worker_id = background.call_args.args
        self.assertEqual(worker_id, self.worker.pk)
        Worker.objects.filter(pk=self.worker.pk).update(reachable=True, busy_until_next_status=True)
        self.enterContext(patch("apps.ai_assistant.router.time.sleep"))
        wake = self.enterContext(patch.object(WorkerService, "wake"))
        self.requests.return_value = response(200, capabilities=[], quota=[{"cli": "codex", "windows": [self.window()]}])
        refresh(worker_id)
        self.assertEqual(self.requests.call_args.args[0], "https://example.org/status")
        self.requests.side_effect = RequestsConnectionError("offline")
        refresh(worker_id)
        refresh(0)
        self.assertEqual(self.requests.call_count, 2)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.quota, {"codex": [self.window()]})
        self.assertTrue(self.worker.reachable and self.worker.busy_until_next_status)
        wake.assert_not_called()

    def test_claude_without_percentage(self):
        self.report({"cli": "claude", "windows": [self.window(status="exhausted", used_percent=None)]})
        row, = self.quota("worker-claude")
        self.assertEqual((row["status"], row["used_percent"]), ("exhausted", None))

    def finish(self, cli, output, *, success=False, at=None):
        run = AgentExecutionRun.objects.create(status="PENDING", worker=self.worker)
        with patch("apps.ai_assistant.router.timezone.now", return_value=at or timezone.now()):
            _finish_worker_run(run.pk, {
                "success": success, "cli_outcome": "OK" if success else "FEHLER", "exit_code": 0 if success else 1,
                "output": output,
            }, {"cli": cli})
        self.worker.refresh_from_db()

    def test_agy_only_from_a_recognised_pause(self):
        exhausted = "You've hit your 5-hour limit · resets in 2h 30m"
        self.finish("worker-codex", exhausted)
        self.assertEqual(self.worker.quota, {})
        self.finish("worker-agy", exhausted)
        row, = self.quota("worker-agy")
        self.assertEqual((row["status"], row["used_percent"], row["window_minutes"]), ("exhausted", None, None))
        left = datetime.fromisoformat(row["resets_at"]) - timezone.now()
        self.assertAlmostEqual(left.total_seconds(), 9000, delta=60)
        self.report({"cli": "codex", "windows": [self.window()]})
        self.assertEqual(len(self.quota("worker-agy")), 1)
        self.finish("worker-agy", "Fertig, alles umgesetzt.", success=True)
        self.assertEqual(self.quota("worker-agy"), [])
        self.assertEqual(len(self.quota()), 1)

    def test_value_ends_with_its_reset(self):
        self.report({"cli": "codex", "windows": [
            self.window(status="exhausted", used_percent=100, resets_at=self.now + 60), self.window(10080),
        ]})
        later = datetime.fromtimestamp(self.now + 60, dt_timezone.utc)
        rows = worker_quota.rows(self.worker, now=later - timedelta(seconds=1))
        self.assertEqual([row["window_minutes"] for row in rows], [300, 10080])
        self.assertEqual([row["window_minutes"] for row in worker_quota.rows(self.worker, now=later)], [10080])

    def test_nothing_reported_shows_nothing(self):
        self.assertEqual((self.card()["quota"], self.quota()), ([], []))
        self.report({"cli": "codex", "windows": [self.window()]})
        self.report({"cli": "claude", "windows": []})  # Nichts Neues zu Codex
        self.assertEqual(len(self.quota()), 1)
        self.report({"cli": "codex", "windows": []})
        self.assertEqual((self.card()["quota"], self.quota()), ([], []))

    def test_implausible_values_are_dropped(self):
        good = self.window(10080)
        for changes in (
            {"used_percent": 101}, {"used_percent": -1}, {"used_percent": True}, {"used_percent": "16"}, {"used_percent": 1.5},
            {"status": "neu"}, {"status": []}, {"window_minutes": 0}, {"window_minutes": "300"}, {"window_minutes": True},
            {"window_minutes": 10**9}, {"resets_at": None}, {"resets_at": self.now - 200}, {"resets_at": self.now + 7 * 3600},
            {"resets_at": 10**30}, {"reported_at": self.now + 900}, {"reported_at": self.now - 40 * 86400}, {"reported_at": None},
        ):
            with self.subTest(changes):
                self.report({"cli": "codex", "windows": [self.window(**changes), good]})
                self.assertEqual(self.worker.quota, {"codex": [good]})
        before = self.worker.quota
        for quota in ("x", [None], [{"cli": []}], [{"cli": "neu", "windows": []}], [{"cli": "codex"}], {"cli": "codex"}):
            with self.subTest(quota):
                self.requests.return_value = response(200, capabilities=[], quota=quota)
                self.assertTrue(WorkerService(self.worker).get_status()["is_awake"])
                self.worker.refresh_from_db()
                self.assertEqual(self.worker.quota, before)

    def test_account_data_is_neither_stored_nor_logged_nor_returned(self):
        secrets = {"accountId": "konto-geheim", "email": "po-test@example.org", "planType": "plus", "credits": {"balance": "7"}}
        with self.assertNoLogs(level="DEBUG"):
            status = self.report({"cli": "codex", "windows": [{**self.window(), **secrets}], **secrets})
        self.assertEqual(self.worker.quota, {"codex": [self.window()]})
        texts = [str(status), json.dumps(self.worker.quota), json.dumps(self.quota()), json.dumps(self.card())]
        for text in texts:
            for secret in ("konto-geheim", "po-test", "planType", "credits"):
                self.assertNotIn(secret, text)

    def test_interval_goes_to_the_worker(self):
        self.report()
        self.assertEqual(self.requests.call_args.kwargs["headers"][HEADER], "10")
        SystemSettings.objects.update(codex_quota_interval_minutes=0)
        self.report()
        self.assertEqual(self.requests.call_args.kwargs["headers"][HEADER], "0")

    def test_interval_is_a_validated_setting(self):
        for value, status in ((0, 200), (1440, 200), (1441, 422), (-1, 422)):
            with self.subTest(value):
                answer = self.client.put(
                    "/api/v1/settings/", json.dumps({"codex_quota_interval_minutes": value}),
                    content_type="application/json", HTTP_X_KIKOKON_ROLE="ADMIN",
                )
                self.assertEqual(answer.status_code, status, answer.content)
        self.assertEqual(SystemSettings.get_solo().codex_quota_interval_minutes, 1440)

    def test_worker_without_report_works_unchanged(self):
        self.report({"cli": "codex", "windows": [self.window()]})
        with patch.object(worker_quota, "store") as store:
            status = self.report(agent_version="alt")
        store.assert_not_called()
        self.assertEqual((status["is_awake"], self.worker.reachable, self.worker.capabilities), (True, True, ["jobs"]))
        self.assertEqual(self.worker.quota, {"codex": [self.window()]})

    def test_overview_needs_no_query_per_worker(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            with CaptureQueriesContext(connection) as captured:
                self.card()
            return len(captured)

        self.card()
        before = queries()
        self.report({"cli": "codex", "windows": [self.window()]})
        self.assertEqual(queries(), before)

    def test_new_address_forgets_the_quota(self):
        self.report({"cli": "codex", "windows": [self.window()]})
        token = token_urlsafe()
        with override_settings(KIKOKON_API_TOKEN=token, KIKOKON_API_TOKEN_ROLE="ADMIN", KIKOKON_API_TOKEN_USER="role-test"):
            answer = self.client.patch(
                f"/api/v1/workers/{self.worker.pk}", json.dumps({"address": "https://other.example.org"}),
                content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}",
            )
        self.assertEqual(answer.status_code, 200, answer.content)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.quota, {})
