"""Auto-Suspend mit kontrollierter Last, simuliertem HTTP und ohne Systemzugriffe."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

from django.test import SimpleTestCase
from config.private_markers import private_only


WATCHDOG = Path(__file__).resolve().parents[3] / "scripts/imac-worker/auto-suspend-watchdog.sh"

STUBS = r"""
ss() { :; }
awk() { printf '0\n'; }
docker() { :; }
pgrep() {
    if [[ $1 == -af && $OLD_JOB == yes ]]; then
        printf '123 codex exec test\n'
    fi
}
logger() { printf '%s\n' "$*"; }
systemctl() { printf 'systemctl %s\n' "$*"; }
curl() {
    if [[ $* == *"$KIKOKON_WORKER_URL/status"* ]]; then
        printf 'Statusabfrage\n' >&2
        [[ $* != *"$KIKOKON_WORKER_TOKEN"* ]] || return 1
        read -r header
        [[ $header == "Authorization: Bearer $KIKOKON_WORKER_TOKEN" ]] || return 1
        printf '%s' "$RESPONSE"
        return "$HTTP_EXIT"
    fi
    [[ $* == *"$PI_HEALTH_URL"* ]] && printf 'Health-Check\n' >&3
}
"""


@private_only("scripts/imac-worker/auto-suspend-watchdog.sh")
class WorkerWatchdogTests(SimpleTestCase):
    def run_watchdog(self, response=None, *, old_job=False, http_exit=0, minutes=14, missing_token=False,
                     aged=False):
        source = WATCHDOG.read_text()
        self.assertIn('STATE_FILE="/run/imac_idle_minutes"', source)
        source = source.replace('STATE_FILE="/run/imac_idle_minutes"', 'STATE_FILE="$COUNTER"')
        preview = "if [ -x /usr/local/bin/imac-preview-stage.sh ]; then"
        self.assertIn(preview, source)
        source = source.replace(preview, "if false; then")
        token = secrets.token_hex(32)
        with tempfile.TemporaryDirectory() as directory:
            counter = Path(directory) / "idle"
            counter.write_text(str(minutes))
            if aged:
                os.utime(counter, (0, 0))
            marker = Path(directory) / "marker"
            env = {
                "PATH": os.environ["PATH"],
                "COUNTER": str(counter),
                "MARKER": str(marker),
                "OLD_JOB": "yes" if old_job else "no",
                "PI_HEALTH_URL": "https://health.example.org/health",
                "RESPONSE": json.dumps(response),
                "HTTP_EXIT": str(http_exit),
            }
            if response is not None:
                env.update(KIKOKON_WORKER_URL="https://worker.example.org", KIKOKON_WORKER_TOKEN=token)
            if missing_token:
                del env["KIKOKON_WORKER_TOKEN"]
            result = subprocess.run(
                ["bash", "-c", "exec 3>&2\n" + STUBS + source],
                env=env, capture_output=True, text=True, timeout=5, check=True,
            )
            self.assertNotIn(token, result.stdout + result.stderr)
            self.assertFalse(marker.exists())
            return int(counter.read_text()), result

    def test_invalid_counter_starts_at_zero_without_evaluating_shell_expressions(self):
        for value in ('a[$(touch "$MARKER")0]', "", "08", "IDLE_THRESHOLD=9999", "9999"):
            with self.subTest(value=value):
                count, result = self.run_watchdog(minutes=value, aged=True)
                self.assertEqual(count, 1)
                self.assertNotIn("systemctl suspend", result.stdout)

    def test_tick_immediately_after_wake_does_not_count_a_full_minute(self):
        count, result = self.run_watchdog(minutes=0)
        self.assertEqual(count, 0)
        self.assertNotIn("systemctl suspend", result.stdout)

    def test_running_job_resets_idle_time(self):
        count, result = self.run_watchdog({"is_awake": True, "active_jobs": 1})
        self.assertNotIn("systemctl suspend", result.stdout)
        self.assertEqual(count, 0)
        self.assertIn("Statusabfrage", result.stderr)

    def test_unreachable_worker_prevents_suspend_and_logs_error(self):
        count, result = self.run_watchdog({"is_awake": True, "active_jobs": 0}, http_exit=7)
        self.assertNotIn("systemctl suspend", result.stdout)
        self.assertIn("nicht erreichbar", result.stdout)
        self.assertEqual(count, 0)

    def test_running_job_resets_counter_before_threshold(self):
        count, result = self.run_watchdog({"is_awake": True, "active_jobs": 2}, minutes=4)
        self.assertEqual(count, 0)
        self.assertNotIn("systemctl suspend", result.stdout)

    def test_incomplete_configuration_prevents_suspend(self):
        count, result = self.run_watchdog({"is_awake": True, "active_jobs": 0}, missing_token=True)
        self.assertEqual(count, 0)
        self.assertNotIn("systemctl suspend", result.stdout)
        self.assertIn("Worker-Konfiguration", result.stdout)
        self.assertNotIn("Statusabfrage", result.stderr)

    def test_missing_or_invalid_job_count_prevents_suspend(self):
        for value in (None, False, -1, "0"):
            with self.subTest(value=value):
                status = {"is_awake": True}
                if value is not None:
                    status["active_jobs"] = value
                count, result = self.run_watchdog(status)
                self.assertNotIn("systemctl suspend", result.stdout)
                self.assertEqual(count, 0)

    def test_legacy_cli_resets_idle_time_without_new_worker(self):
        for status in (None, {"is_awake": True, "active_jobs": 0}):
            with self.subTest(status=status):
                count, result = self.run_watchdog(status, old_job=True)
                self.assertEqual(count, 0)
                self.assertNotIn("systemctl suspend", result.stdout)

    def test_idle_host_suspends_at_threshold_with_or_without_new_worker(self):
        for status in (None, {"is_awake": True, "active_jobs": 0}):
            with self.subTest(status=status):
                count, result = self.run_watchdog(status, minutes=13)
                self.assertEqual(count, 14)
                self.assertNotIn("systemctl suspend", result.stdout)
                count, result = self.run_watchdog(status)
                self.assertEqual(count, 0)
                self.assertIn("systemctl suspend", result.stdout)
                self.assertIn("Health-Check", result.stderr)
