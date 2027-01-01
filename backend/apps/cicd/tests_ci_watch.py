"""TW-809: Zeitlimits der Workflows, Anzeige bei fehlendem Runner und bei gescheiterter Teststage."""
import subprocess
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import yaml
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant import automation, release_automation
from apps.ai_assistant.models import AutomationRun
from apps.cicd.failure_reports import store_failure_report
from apps.cicd.models import BuildRun, CiFailureReport
from apps.projects.models import Application, Project, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from apps.tasks.services_forgejo import get_ci_state, runner_wait_note, trigger_workflow_dispatch
from config.private_markers import private_only
from config.test_client import ApiReader

ROOT = Path(__file__).resolve().parents[3]
CI = ".forgejo/workflows/ci-cd.yml"
FORGEJO = "http://forgejo.test"
SHA, MAIN = "a" * 40, "b" * 40
STAGE = "CI / Test-Stage auf dem Worker-Host aktualisieren (push)"
IMAGE = "CI / Build Multi-Arch Images & Push to Forgejo (push)"


def workflow_files():
    files = [p for folder in (".forgejo", ".github") for p in sorted((ROOT / folder / "workflows").glob("*.y*ml"))]
    return files + sorted((ROOT / "docs/vorlagen").rglob("*.yml"))


def workflow_jobs():
    for path in workflow_files():
        for job_id, job in (yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}).items():
            yield f"{path.relative_to(ROOT).as_posix()}: {job_id}", job


def status(context, state="pending", description="Waiting to run", minutes=0):
    at = (timezone.now() - timedelta(minutes=minutes)).isoformat()
    return {"context": context, "status": state, "description": description, "created_at": at, "updated_at": at,
            "target_url": "/team/tw/actions/runs/7/jobs/0"}


class WorkflowTimeoutTests(SimpleTestCase):
    def test_every_job_has_a_time_limit(self):
        jobs = dict(workflow_jobs())
        self.assertTrue(jobs)
        missing = [
            name for name, job in jobs.items()
            if "uses" not in job and not (type(job.get("timeout-minutes")) is int and 1 <= job["timeout-minutes"] <= 120)
        ]
        self.assertEqual(missing, [])

    def test_failure_steps_still_run_after_a_hanging_step(self):
        """Läuft das Zeitlimit des Jobs ab, startet der Runner keinen weiteren Schritt, auch keinen mit failure().

        Nur ein Zeitlimit am Schritt selbst lässt die Meldung und das Aufräumen danach noch laufen.
        """
        checked = 0
        for name, job in workflow_jobs():
            if not name.startswith(".forgejo/"):
                continue
            steps = job["steps"]
            late = [i for i, step in enumerate(steps) if step.get("if") in ("failure()", "always()")]
            if not late:
                continue
            with self.subTest(name):
                before = steps[:late[0]]
                self.assertEqual([s.get("name") or s["uses"] for s in before if "timeout-minutes" not in s], [])
                self.assertLessEqual(sum(step["timeout-minutes"] for step in before) + 5, job["timeout-minutes"])
                checked += 1
        if (ROOT / CI).exists():
            self.assertGreaterEqual(checked, 8)

    def test_slow_cache_does_not_fail_the_job(self):
        """Mit Zeitlimit bricht ein stockender Cache den Schritt ab. Der Job muss dann ohne Cache weiterlaufen."""
        steps = [(name, step) for name, job in workflow_jobs() for step in job.get("steps", [])
                 if step.get("uses", "").startswith("actions/cache@") and "timeout-minutes" in step]
        self.assertEqual([(n, s.get("name")) for n, s in steps if s.get("continue-on-error") is not True], [])

    @private_only(CI)
    def test_failed_stage_update_turns_the_job_red(self):
        jobs = yaml.safe_load((ROOT / CI).read_text(encoding="utf-8"))["jobs"]
        self.assertNotIn("continue-on-error", jobs["rollout-staging"])
        rollout, ready, report = jobs["rollout-staging"]["steps"][-3:]
        self.assertIn("imac-preview-stage.sh staging-up", rollout["run"])
        self.assertIn("imac-preview-stage.sh staging-ready", ready["run"])
        for step in (rollout, ready):
            self.assertNotIn("||", step["run"])
            self.assertNotIn("continue-on-error", step)
            self.assertIn(". scripts/ci_log.sh", step["run"])
        # Die Meldung nennt nur diesen Job. ci_notify_build.mjs würde den gelungenen Image-Bau auf rot setzen.
        self.assertEqual((report["if"], report["continue-on-error"]), ("failure()", True))
        self.assertIn(f'ci_report_failure.py --job "{release_automation.STAGE_JOB}"', report["run"])
        self.assertIn("WEBHOOK_SECRET", report["env"])
        self.assertNotIn("ci_notify_build", str(jobs["rollout-staging"]))
        # Der Name verbindet Workflow, Anzeige und Release-Lauf
        self.assertEqual(jobs["rollout-staging"]["name"], release_automation.STAGE_JOB)
        self.assertEqual(jobs["notify-failure"]["name"], release_automation.FAILURE_JOB)


@private_only("scripts/imac-preview-stage.sh")
class StageReadyTests(SimpleTestCase):
    """Nach dem Start müssen Backend und Frontend antworten, sonst scheitert der Schritt."""

    STUB = """
    tries=0
    sleep() { :; }
    docker() {
        case "$1 $2" in
            "exec tw-staging-backend") tries=$((tries + 1)); [ "$tries" -ge "$backend_after" ] ;;
            "exec tw-staging-frontend") [ "$frontend" = ok ] ;;
            "inspect "*) echo "restarting, Neustarts: 3" ;;
            *) return 1 ;;
        esac
    }
    source scripts/imac-preview-stage.sh
    """

    def _ready(self, backend_after=1, frontend="ok", seconds="1"):
        return subprocess.run(
            ["bash", "-c", f"backend_after=$1; frontend=$2; set -- staging-ready $3\n{self.STUB}", "bash",
             str(backend_after), frontend, seconds],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60,
        )

    def test_both_services_must_answer(self):
        result = self._ready(backend_after=3, seconds="30")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Backend und Frontend antworten", result.stdout)

    def test_silent_service_fails_after_the_limit(self):
        for name, state in {"Backend": {"backend_after": 10**9}, "Frontend": {"frontend": "aus"}}.items():
            with self.subTest(name):
                result = self._ready(**state)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"{name} der Teststage antwortet nicht", result.stderr)
                self.assertIn("Neustarts: 3", result.stderr)

    def test_limit_must_be_a_number(self):
        self.assertEqual(self._ready(seconds="x").returncode, 2)


NO_JSON = object()
# Antworten, aus denen sich nichts ablesen lässt: HTTP-Fehler, Abbruch, kein JSON, null, falsche Form
UNREADABLE = {"HTTP 403": 403, "HTTP 500": 500, "Abbruch": requests.ConnectionError("x"), "kein JSON": NO_JSON,
              "null": None, "Text": "x", "leeres Objekt": {}}


class ForgejoMixin:
    def setUp(self):
        self.answers = {}  # feste Antwort je Abfrage: branch, status, status:<sha>, runs, open_runs, runner_jobs, tasks
        cache.clear()
        self.addCleanup(cache.clear)
        self.statuses, self.runs, self.jobs, self.tasks = {}, [], [], []
        for target in ("apps.cicd.services.requests.get", "apps.tasks.services_forgejo.requests.get"):
            patcher = patch(target, side_effect=self._get)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _kind(self, url, params):
        for end, kind in (("/branches/main", "branch"), ("/actions/tasks", "tasks"), ("/actions/runners/jobs", "runner_jobs")):
            if url.endswith(end):
                return kind
        if url.endswith("/actions/runs"):
            return "open_runs" if "status" in (params or {}) else "runs"
        sha = url.split("/")[-2]
        return f"status:{sha}" if f"status:{sha}" in self.answers else "status" if url.endswith("/status") else ""

    def _get(self, url, **kwargs):
        kind = self._kind(url, kwargs.get("params"))
        if kind in self.answers:
            answer = self.answers[kind]
            if isinstance(answer, Exception):
                raise answer
            if type(answer) is int:
                return Mock(status_code=answer, text="")
            if answer is NO_JSON:
                return Mock(status_code=200, json=Mock(side_effect=ValueError("x")))
            return Mock(status_code=200, json=Mock(return_value=answer))
        if url.endswith("/branches/main"):
            data = {"commit": {"id": MAIN}}
        elif url.endswith("/status"):
            data = self.statuses.get(url.split("/")[-2], [])
            if not isinstance(data, dict):  # wie Forgejo: der schlechteste Einzelstatus, ohne Prüfung leer
                states = [s["status"] for s in data]
                worst = next((s for s in ("failure", "pending", "success") if s in states), "")
                data = {"state": worst, "total_count": len(data), "statuses": data or None}
        elif url.endswith("/actions/tasks"):
            if self.tasks is None:
                return Mock(status_code=500)
            page = kwargs["params"]["page"]
            data = {"total_count": len(self.tasks), "workflow_runs": self.tasks[(page - 1) * 50:page * 50]}
        elif url.endswith("/actions/runs"):
            data = {"total_count": len(self.runs), "workflow_runs": self.runs}
        elif url.endswith("/actions/runners/jobs"):
            if self.jobs is None:
                return Mock(status_code=403)
            data = self.jobs if isinstance(self.jobs, dict) else self.jobs or None
        elif url.endswith("/pulls/12"):
            data = {"number": 12, "html_url": f"{FORGEJO}/team/tw/pulls/12", "state": "open", "merged": False,
                    "mergeable": True, "head": {"ref": "ai/tw-1", "sha": SHA}, "base": {"ref": "main"}}
        else:
            return Mock(status_code=404)
        return Mock(status_code=200, json=Mock(return_value=data))

    def _forgejo_run(self, run_id, sha, event, state, workflow="ci-cd.yml"):
        return {"id": run_id, "index_in_repo": run_id - 30, "commit_sha": sha, "workflow_id": workflow, "event": event, "status": state,
                "title": "CI", "created": timezone.now().isoformat(), "updated": timezone.now().isoformat(),
                "html_url": f"{FORGEJO}/team/tw/actions/runs/{run_id - 30}"}

    def _job(self, job_id, name, state="waiting"):
        return {"id": job_id, "handle": f"h{job_id}", "name": name, "status": state, "runs_on": ["ubuntu-latest"]}


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class RunnerWaitTests(ForgejoMixin, TestCase):
    client_class = ApiReader

    def setUp(self):
        super().setUp()
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw", git_url=f"{FORGEJO}/team/tw.git")
        self.task = Task.objects.create(title="T", project=self.project, status="REVIEW", forgejo_pr_number=12)

    def _run(self):
        return AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT", triggered_by="po-test")

    def _advance(self, run):
        outcome = automation.advance(run.id)
        run.refresh_from_db()
        return outcome, automation.serialize(run)["ci_waiting"]

    def test_automation_run_names_the_job_after_the_configured_time(self):
        run = self._run()
        self.statuses[SHA] = [status("CI / Backend (pull_request)", minutes=14), status("CI / Lint (pull_request)")]
        self.assertEqual(self._advance(run), (automation.WAIT, ""))
        self.statuses[SHA][0] = status("CI / Backend (pull_request)", minutes=16)
        outcome, note = self._advance(run)
        self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))
        self.assertIn("„Backend“", note)
        self.assertNotIn("Lint", note)
        self._advance(run)
        self.assertEqual([h["note"] for h in run.history].count(note), 1)
        # Der Runner ist wach: Der Hinweis verschwindet, der Lauf wartet weiter auf das Ergebnis
        self.statuses[SHA][0] = status("CI / Backend (pull_request)", description="Has started running", minutes=16)
        self.assertEqual(self._advance(run), (automation.WAIT, ""))

    def test_wait_time_is_configurable(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"ci_runner_wait_minutes": 40})
        run = self._run()
        self.statuses[SHA] = [status("CI / Backend (pull_request)", minutes=30)]
        self.assertEqual(self._advance(run)[1], "")
        self.statuses[SHA] = [status("CI / Backend (pull_request)", minutes=41)]
        self.assertIn("Backend", self._advance(run)[1])

    def test_halt_after_the_ci_limit_names_the_missing_runner(self):
        run = self._run()
        run.context = {"ci_wait_started_at": (timezone.now() - timedelta(hours=2)).isoformat()}
        run.save()
        self.statuses[SHA] = [status("CI / Backend (pull_request)", minutes=120)]
        self._advance(run)
        self.assertEqual((run.state, run.halt_code), ("HALTED", "CI_TIMEOUT"))
        self.assertIn("„Backend“", run.halt_reason)

    def _restarted(self):
        """Lauf nach „CI neu starten“. Forgejo schreibt für solche Läufe keinen Commit-Status."""
        run = self._run()
        run.context = {"ci_dispatch": {
            "sha": SHA, "dispatched_at": timezone.now().isoformat(), "run_id": 40, "run_url": "", "known_run_ids": [],
        }}
        run.save()
        self.runs = [self._forgejo_run(40, SHA, "workflow_dispatch", "running")]
        self.jobs = [self._job(401, "Backend", "running"), self._job(402, "Frontend")]
        return run

    def _later(self, run, minutes=16):
        later = timezone.now() + timedelta(minutes=minutes)
        with patch("django.utils.timezone.now", return_value=later):
            return self._advance(run)

    def test_restarted_ci_names_a_waiting_job_while_another_one_runs(self):
        run = self._restarted()
        self.assertEqual(self._advance(run), (automation.WAIT, ""))
        self.assertEqual(self._later(run, 14), (automation.WAIT, ""))
        outcome, note = self._later(run)
        self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))
        self.assertIn("„Frontend“", note)
        self.assertNotIn("Backend", note)
        # Zugeteilt: Der Hinweis verschwindet
        cache.clear()
        self.jobs[1]["status"] = "running"
        self.assertEqual(self._later(run), (automation.WAIT, ""))

    def test_restarted_ci_does_not_claim_jobs_of_other_runs(self):
        run = self._restarted()
        self.jobs = [self._job(401, "Backend", "running"), self._job(390, "Rust")]
        self.runs.append(self._forgejo_run(39, MAIN, "push", "waiting"))
        self.statuses[MAIN] = [{**status("Kern-Worker / Rust (push)"), "target_url": "/team/tw/actions/runs/9/jobs/0"}]
        self._advance(run)
        self.assertEqual(self._later(run), (automation.WAIT, ""))
        cache.clear()
        self.jobs.append(self._job(402, "Rust"))  # gleicher Name, einer davon gehört zum neu gestarteten Lauf
        self._advance(run)
        self.assertEqual(self._later(run)[1].count("„Rust“"), 1)

    def test_unclear_owner_gives_a_general_note_and_keeps_the_ci_state(self):
        """Ein zweiter Neustart hat keinen Commit-Status, und ab sechs weiteren Läufen wird nicht mehr abgeglichen."""
        for others in ([self._forgejo_run(41, MAIN, "workflow_dispatch", "waiting")],
                       [self._forgejo_run(n, MAIN, "push", "waiting") for n in range(50, 56)]):
            with self.subTest(len(others)):
                cache.clear()
                run = self._restarted()
                self.runs += others
                self.assertEqual(self._advance(run), (automation.WAIT, ""))
                outcome, note = self._later(run)
                self.assertEqual((outcome, run.state), (automation.WAIT, "ACTIVE"))
                self.assertIn("vielleicht aus einem anderen Lauf: „Frontend“", note)
                AutomationRun.objects.all().delete()

    def test_never_started_restart_counts_from_its_creation(self):
        run = self._restarted()
        early = (timezone.now() - timedelta(minutes=20)).isoformat()
        self.runs[0].update(status="waiting", created=early, started="1970-01-01T01:00:00+01:00")
        self.jobs = [self._job(402, "Frontend")]
        self.assertIn("„Frontend“", self._advance(run)[1])

    def test_foreign_workflow_never_turns_the_restarted_ci_green(self):
        run = self._restarted()
        own = self._forgejo_run(40, SHA, "workflow_dispatch", "running")
        foreign = self._forgejo_run(41, SHA, "workflow_dispatch", "success", workflow="login-tests.yml")
        for name, run_id, runs, state, found in (
            ("ohne Lauf-ID", None, [foreign, own], "pending", 40),
            ("eigener Lauf rot", None, [foreign, {**own, "status": "failure"}], "failure", 40),
            ("früher falsch zugeordnet", 41, [foreign, own], "pending", 40),
            ("eigener Lauf fehlt", None, [foreign], "pending", None),
            ("Workflow unbekannt", 41, [{**foreign, "workflow_id": ""}], "pending", 41),
        ):
            with self.subTest(name):
                self.runs = runs
                dispatch = {**run.context["ci_dispatch"], "workflow": "ci-cd.yml", "run_id": run_id}
                ci = get_ci_state(self.task, SHA, dispatch=dispatch)
                self.assertEqual((ci["state"], ci["run_id"]), (state, found))

    def test_green_restart_does_not_hide_other_workflows_of_the_commit(self):
        """„CI neu starten“ startet nur ci-cd.yml. Rote oder laufende Prüfungen anderer Workflows zählen weiter."""
        run = self._restarted()
        self.runs = [
            self._forgejo_run(40, SHA, "workflow_dispatch", "success"),
            self._forgejo_run(37, SHA, "pull_request", "failure"),
            self._forgejo_run(38, SHA, "pull_request", "failure", workflow="worker-tests.yml"),
        ]
        old = {**status("CI / Backend (pull_request)", "failure", ""), "target_url": "/team/tw/actions/runs/7/jobs/0"}
        rust = {**status("Kern-Worker / Rust (pull_request)"), "target_url": "/team/tw/actions/runs/8/jobs/0"}
        for state in ("failure", "pending", "success"):
            with self.subTest(state):
                self.runs[2]["status"] = {"pending": "running"}.get(state, state)
                self.statuses[SHA] = [old, {**rust, "status": state}]
                ci = get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])
                self.assertEqual(ci["state"], state)
                self.assertEqual(ci["failed_jobs"], ["Kern-Worker / Rust (pull_request)"] if state == "failure" else [])

    def test_missing_or_contradictory_status_list_never_turns_a_restart_green(self):
        run = self._restarted()
        self.runs = [self._forgejo_run(40, SHA, "workflow_dispatch", "success"),
                     self._forgejo_run(37, SHA, "pull_request", "failure")]
        replaced = {**status("CI / Backend (pull_request)", "failure", ""), "target_url": "/team/tw/actions/runs/7/jobs/0"}
        for name, answer, expected in (
            ("Liste fehlt", {"state": "failure"}, "unknown"),
            ("Liste fehlt ohne Gesamtstatus", {}, "unknown"),
            ("keine Liste", {"state": "success", "statuses": {}}, "unknown"),
            ("ungültiger Eintrag", {"state": "success", "statuses": ["x"]}, "unknown"),
            ("rot ohne Einzelprüfung", {"state": "failure", "statuses": None}, "unknown"),
            ("rot, Einzelprüfungen grün", {"state": "error", "statuses": [status("A / B (push)", "success", "")]}, "unknown"),
            ("rot durch den ersetzten Lauf", {"state": "failure", "statuses": [replaced]}, "success"),
            ("keine Prüfungen", {"state": "", "statuses": None}, "success"),
        ):
            with self.subTest(name):
                self.statuses[SHA] = answer
                self.assertEqual(get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])["state"], expected)

    def test_table_commit_status_after_a_green_restart(self):
        """Grün nur, wenn Gesamtstatus und Einzelprüfungen lesbar sind und zusammenpassen."""
        run = self._restarted()
        self.runs = [self._forgejo_run(40, SHA, "workflow_dispatch", "success")]

        def answer(state, *entries, **extra):
            return {"state": state, "statuses": [status(f"W / {i} (push)", s, "") for i, s in enumerate(entries)], **extra}

        table = {name: (value, "unknown") for name, value in UNREADABLE.items()}
        table.update({
            "keine Prüfungen (null)": ({"state": "", "statuses": None}, "success"),
            "keine Prüfungen (leer)": (answer(""), "success"),
            "grün": (answer("success", "success", "success"), "success"),
            "offen": (answer("pending", "success", "pending"), "pending"),
            "rot": (answer("failure", "success", "failure", "pending"), "failure"),
            "Fehler": (answer("failure", "error"), "failure"),
            "Gesamtstatus fehlt": ({"statuses": None}, "unknown"),
            "Gesamtstatus null": ({"state": None, "statuses": []}, "unknown"),
            "Gesamtstatus unbekannt": (answer("neu", "success"), "unknown"),
            "Gesamtstatus leer trotz Prüfung": (answer("", "success"), "unknown"),
            "offen ohne Liste": ({"state": "pending", "statuses": None}, "unknown"),
            "grün ohne Liste": ({"state": "success", "statuses": None}, "unknown"),
            "offen, Einzelprüfungen grün": (answer("pending", "success"), "unknown"),
            "rot, Einzelprüfung offen": (answer("failure", "pending"), "unknown"),
            "grün, Einzelprüfung offen": (answer("success", "pending"), "unknown"),
            "Einzelstatus fehlt": ({"state": "success", "statuses": [{"context": "W / 1 (push)"}]}, "unknown"),
            "Anzahl passt nicht": (answer("success", "success", total_count=2), "unknown"),
            "volle Seite": (answer("success", *["success"] * 50), "unknown"),
        })
        for name, (value, expected) in table.items():
            with self.subTest(name):
                self.answers = {"status": value}
                self.assertEqual(get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])["state"], expected)

    def test_table_run_list_against_commit_status(self):
        """Grün nur, wenn Laufliste und Commit-Status zusammen keinen roten oder offenen Lauf übrig lassen."""
        run = self._restarted()
        own = self._forgejo_run(40, SHA, "workflow_dispatch", "success")

        def foreign(state, run_id=38, event="pull_request", workflow="worker-tests.yml"):
            return self._forgejo_run(run_id, SHA, event, state, workflow=workflow)

        def entry(state, number=8, name="Kern-Worker / Rust (pull_request)"):
            return {**status(name, state, ""), "target_url": f"/team/tw/actions/runs/{number}/jobs/0"}

        table = {}
        for red in ("failure", "cancelled", "running", "waiting", "blocked", "", None, "neu"):
            table[f"Lauf {red}, kein Status"] = ([foreign(red)], [], "unknown")
            table[f"Lauf {red}, Status grün"] = ([foreign(red)], [entry("success")], "unknown")
            table[f"manuell {red}, dann übersprungen"] = (
                [foreign("skipped", 39, "workflow_dispatch"), foreign(red, 38, "workflow_dispatch")], [], "unknown")
        for state in ("cancelled", "failure", "neu"):
            table[f"{state} trotz grüner Conclusion"] = ([{**foreign(state), "conclusion": "success"}], [], "unknown")
        table["übersprungener Push mit Status"] = (
            [foreign("skipped", 39, "push"), foreign("failure")], [entry("success", 9)], "unknown")
        table["unbekannte Workflows"] = ([foreign("success", 39, workflow=""), foreign("failure", workflow="")], [], "unknown")
        table.update({
            "rot und rot": ([foreign("failure")], [entry("failure")], "failure"),
            "offen und offen": ([foreign("running")], [entry("pending")], "pending"),
            "grün und rot": ([foreign("success")], [entry("failure")], "failure"),
            "grün und offen": ([foreign("success")], [entry("pending")], "pending"),
            "grün und grün": ([foreign("success")], [entry("success")], "success"),
            "grün, kein Status": ([foreign("success")], [], "success"),
            "übersprungen": ([foreign("skipped")], [entry("success")], "success"),
            "kein fremder Lauf": ([], [], "success"),
            "roter Lauf inzwischen grün": ([foreign("success", 39), foreign("failure")], [entry("success", 9)], "success"),
            "grüner Lauf inzwischen rot": ([foreign("failure", 39), foreign("success")], [entry("success")], "unknown"),
            "rot bei anderem Auslöser": ([foreign("success", 39, "push"), foreign("failure")], [], "unknown"),
            "rot, vom späteren Push abgelöst": ([foreign("success", 39, "push"), foreign("failure")],
                                                [entry("success", 9, "Kern-Worker / Rust (push)")], "success"),
            "Workflow unbekannt": ([foreign("failure", workflow="")], [], "unknown"),
            "derselbe Workflow vorher rot": ([foreign("failure", workflow="ci-cd.yml")], [entry("failure")], "success"),
            "derselbe Workflow danach rot": ([foreign("failure", 41, workflow="ci-cd.yml")], [entry("failure", 11)], "failure"),
            "derselbe Workflow danach rot, kein Status": ([foreign("failure", 41, workflow="ci-cd.yml")], [], "unknown"),
            "derselbe Workflow danach offen": ([foreign("running", 41, workflow="ci-cd.yml")], [], "unknown"),
        })
        dispatch = {**run.context["ci_dispatch"], "run_id": 40}
        for name, (others, statuses, expected) in table.items():
            with self.subTest(name):
                self.runs = sorted([own, *others], key=lambda r: -r["id"])
                self.statuses[SHA] = statuses
                self.assertEqual(get_ci_state(self.task, SHA, dispatch=dispatch)["state"], expected)

    def test_manual_run_waiting_after_green_restart(self):
        run = self._restarted()
        self.runs[0]["status"] = "success"
        self.jobs = []
        self.runs.append({**self._forgejo_run(38, SHA, "workflow_dispatch", "waiting", "worker-tests.yml"),
                          "name": "Rust", "started": "1970-01-01T00:00:00Z"})
        self.assertEqual(get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])["state"], "unknown")
        outcome, note = self._later(run)
        self.assertEqual(outcome, automation.WAIT)
        self.assertIn("„Rust“", note)

    def test_red_manual_run_on_second_page(self):
        run = self._restarted()
        runs = [self._forgejo_run(i, SHA, "workflow_dispatch", "success") for i in range(90, 40, -1)]
        runs.append(self._forgejo_run(39, SHA, "workflow_dispatch", "failure", "worker-tests.yml"))
        dispatch = {**run.context["ci_dispatch"], "run_id": 90}
        self.answers = {"runs": {"total_count": len(runs), "workflow_runs": runs[:50]}}
        self.assertEqual(get_ci_state(self.task, SHA, dispatch=dispatch)["state"], "unknown")

    def test_table_run_start_against_job_list(self):
        """Ab wann ein Job wartet: ohne begonnenen Lauf ab dessen Erstellung, sonst ab der ersten Beobachtung."""
        run = self._restarted()
        early = (timezone.now() - timedelta(minutes=25)).isoformat()
        zero = "1970-01-01T01:00:00+01:00"
        for state, started, due in (("waiting", None, True), ("waiting", "", True), ("waiting", "x", True), ("waiting", zero, True),
                                    ("waiting", early, False), ("running", None, False), ("running", early, False)):
            for name, jobs in (("Job", [self._job(402, "Frontend")]), ("leer", [])):
                with self.subTest(state=state, started=started, jobs=name):
                    cache.clear()
                    self.runs[0].update(status=state, created=early, started=started, updated=timezone.now().isoformat())
                    self.jobs = jobs
                    ci = get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])
                    self.assertEqual(bool(runner_wait_note(ci["waiting_jobs"])), due)

    def test_table_run_list_of_a_restart(self):
        run = self._restarted()
        table = {name: (value, "unknown") for name, value in UNREADABLE.items()}
        table.update({"Liste null": ({"workflow_runs": None}, "unknown"), "leer": ({"workflow_runs": []}, "pending"),
                      "ungültiger Eintrag": ({"workflow_runs": ["x"]}, "unknown")})
        own = self._forgejo_run(40, SHA, "workflow_dispatch", "success")
        table["Anzahl falsch"] = ({"workflow_runs": [own], "total_count": 2}, "unknown")
        table["unlesbarer weiterer Lauf"] = ({"workflow_runs": [own, None]}, "unknown")
        for bad_id in (None, 40):
            red = {**own, "status": "failure", "id": bad_id}
            table[f"Reihenfolge unklar bei ID {bad_id}"] = ([own, red], "unknown")
        green = self._forgejo_run(39, SHA, "workflow_dispatch", "success", "worker-tests.yml")
        for bad_id in (None, 39):
            red = {**green, "status": "failure", "id": bad_id}
            table[f"anderer Workflow mit ID {bad_id}"] = ([own, green, red], "unknown")
        table["volle Seite ohne Anzahl"] = ([self._forgejo_run(i, SHA, "workflow_dispatch", "success")
                                             for i in range(40, 90)], "unknown")
        for state, expected in (("success", "success"), ("failure", "failure"), ("cancelled", "failure"), ("skipped", "failure"),
                                ("waiting", "pending"), ("running", "pending"), ("blocked", "pending"), ("", "pending"),
                                (None, "pending"), ("neu", "pending")):
            table[f"Lauf {state}"] = ({"workflow_runs": [self._forgejo_run(40, SHA, "workflow_dispatch", state)]}, expected)
        for name, (value, expected) in table.items():
            with self.subTest(name):
                cache.clear()
                self.answers = {"runs": value}
                self.assertEqual(get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])["state"], expected)

    def test_table_job_list_of_a_waiting_restart(self):
        """Wartet der ganze Lauf, erscheint der Hinweis bei jeder Antwort der Jobliste."""
        run = self._restarted()
        early = (timezone.now() - timedelta(minutes=20)).isoformat()
        self.runs[0].update(status="waiting", created=early, updated=early, started="1970-01-01T01:00:00+01:00")
        waiting = [self._job(402, "Frontend")]
        lauf, job, unclear = "Wartet auf einen Runner: „CI-Lauf“", "Wartet auf einen Runner: „Frontend“", "vielleicht aus einem anderen Lauf"
        table = {name: ({"runner_jobs": value}, lauf) for name, value in UNREADABLE.items()}
        table.update({
            "leer": ({"runner_jobs": []}, lauf),
            "ungültiger Eintrag": ({"runner_jobs": ["x"]}, lauf),
            "nur laufende": ({"runner_jobs": [self._job(9, "Rust", "running")]}, lauf),
            "wartend": ({"runner_jobs": waiting}, job),
            "offene Läufe null": ({"runner_jobs": waiting, "open_runs": {"workflow_runs": None}}, unclear),
            "offene Läufe leer": ({"runner_jobs": waiting, "open_runs": {"workflow_runs": []}}, unclear),
            "offene Läufe ungültig": ({"runner_jobs": waiting, "open_runs": {"workflow_runs": ["x"]}}, lauf),
            "offene Läufe HTTP 500": ({"runner_jobs": waiting, "open_runs": 500}, lauf),
        })

        def note():
            ci = get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])
            self.assertEqual(ci["state"], "pending")
            return runner_wait_note(ci["waiting_jobs"])

        for name, (answers, expected) in table.items():
            with self.subTest(name):
                cache.clear()
                self.answers = answers
                # Ohne klare Zuordnung zählt erst die eigene Beobachtung, vorher steht kein Hinweis da
                if expected == unclear:
                    self.assertEqual(note(), "")
                    with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(minutes=16)):
                        self.assertIn(unclear, note())
                else:
                    self.assertIn(expected, note())
        # Ein Teil ist schon gelaufen: seit wann der Rest wartet, zeigt höchstens die letzte Änderung des Laufs
        cache.clear()
        self.answers = {"runner_jobs": 403}
        self.runs[0].update(started=early, updated=timezone.now().isoformat())
        self.assertEqual(note(), "")
        self.runs[0].update(updated=early)
        self.assertIn(lauf, note())

    def test_table_commit_status_of_other_open_runs(self):
        """Lässt sich ein anderer offener Lauf nicht abgleichen, bleibt offen, wem die Jobs gehören."""
        run = self._restarted()
        self.jobs = [self._job(402, "Frontend")]
        self.runs.append(self._forgejo_run(39, MAIN, "push", "waiting"))
        table = dict(UNREADABLE)
        table.update({"Liste null": {"state": "", "statuses": None}, "leer": {"state": "", "statuses": []},
                      "offen ohne Liste": {"state": "pending", "statuses": None}, "ungültiger Eintrag": {"statuses": ["x"]}})
        for name, value in table.items():
            with self.subTest(name):
                cache.clear()
                self.answers = {f"status:{MAIN}": value}
                ci = get_ci_state(self.task, SHA, dispatch=run.context["ci_dispatch"])
                self.assertEqual([j["unclear"] for j in ci["waiting_jobs"]], [True])

    def test_table_answer_to_the_restart(self):
        table = {name: value for name, value in UNREADABLE.items() if type(value) is not int and not isinstance(value, Exception)}
        table.update({"Liste": [], "ID ungültig": {"id": "40", "run_number": "x"}, "ID null": {"id": None, "run_number": None}})
        for name, value in table.items():
            with self.subTest(name):
                body = Mock(side_effect=ValueError("x")) if value is NO_JSON else Mock(return_value=value)
                with patch("apps.tasks.services_forgejo.requests.post", return_value=Mock(status_code=201, json=body)):
                    out = trigger_workflow_dispatch(self.task, "ai/tw-1", head_sha=SHA)
                self.assertEqual((out["run_id"], out["run_url"]), (None, ""))

    def test_incomplete_run_list_leaves_the_owner_of_waiting_jobs_open(self):
        for name, runs in (("Liste fehlt", None), ("eigener Lauf fehlt", [])):
            with self.subTest(name):
                cache.clear()
                run = self._restarted()
                self.jobs = [self._job(402, "Frontend")]
                own, get = self.runs, self._get

                def answer(url, runs=runs, own=own, get=get, **kwargs):
                    if url.endswith("/actions/runs") and "status" in kwargs["params"]:
                        return Mock(status_code=200, json=Mock(return_value={"workflow_runs": runs}))
                    return get(url, **kwargs)

                with patch("apps.tasks.services_forgejo.requests.get", side_effect=answer):
                    self._advance(run)
                    self.assertIn("vielleicht aus einem anderen Lauf: „Frontend“", self._later(run)[1])
                AutomationRun.objects.all().delete()

    def test_restart_uses_the_run_id_from_the_answer(self):
        answer = Mock(status_code=201, json=Mock(return_value={"id": 40, "run_number": 10, "jobs": ["Backend"]}))
        with patch("apps.tasks.services_forgejo.requests.post", return_value=answer) as post:
            out = trigger_workflow_dispatch(self.task, "ai/tw-1", head_sha=SHA)
        self.assertEqual(post.call_args.kwargs["json"], {"ref": "ai/tw-1", "return_run_info": True})
        self.assertEqual((out["run_id"], out["run_url"]), (40, f"{FORGEJO}/team/tw/actions/runs/10"))

    def test_restarted_ci_without_job_list_still_reports_a_fully_waiting_run(self):
        run = self._restarted()
        self.jobs = None
        self._advance(run)
        self.assertEqual(self._later(run), (automation.WAIT, ""))
        cache.clear()
        self.runs[0]["status"] = "waiting"
        self.assertIn("Wartet auf einen Runner", self._later(run)[1])

    def test_release_gate_names_the_missing_runner_and_stays_closed(self):
        gate = {"merge_commit": SHA, "target_branch": "main", "repo": "team/tw", "project_id": str(self.project.pk)}
        self.statuses[SHA] = [status(IMAGE, minutes=20)]
        state, reason, _ = release_automation._evaluate_gate(self.task, dict(gate))
        self.assertEqual(state, "WAIT")
        self.assertIn("„Build Multi-Arch Images & Push to Forgejo“", reason)
        # Mit fertigem Image, aber wartender Prüfung eines anderen Workflows
        BuildRun.objects.create(project=self.project, commit_sha=SHA, branch="main", status="SUCCESS")
        self.statuses[SHA] = [status(IMAGE, "success", "Successful in 3m"), status("Kern-Worker / Rust (push)", minutes=20)]
        state, reason, _ = release_automation._evaluate_gate(self.task, dict(gate))
        self.assertEqual(state, "WAIT")
        self.assertIn("Runner: „Rust“", reason)

    def test_default_is_delivered_to_the_settings_page(self):
        settings = SystemSettings.get_solo()
        self.assertEqual(settings.ci_runner_wait_minutes, 15)
        self.assertEqual(self.client.get("/api/v1/settings/", role="ADMIN").json()["ci_runner_wait_minutes"], 15)


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class StagePanelTests(ForgejoMixin, TestCase):
    client_class = ApiReader

    def setUp(self):
        super().setUp()
        self.app = Application.objects.create(name="Portal", git_url=f"{FORGEJO}/team/tw.git")
        self.project = Project.objects.create(name="Portal")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)
        BuildRun.objects.create(application=self.app, commit_sha=SHA, branch="main", status="SUCCESS")

    def _load(self):
        cache.clear()
        response = self.client.get(f"/api/v1/cicd/staging-version?project_id={self.project.id}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_failed_stage_update_is_shown_until_a_restart_is_green(self):
        self.statuses[SHA] = [status(STAGE, "failure", "Failing after 20s", minutes=5)]
        data = self._load()
        self.assertTrue(data["stage_update_failed"])
        self.assertEqual(data["stage_update_url"], f"{FORGEJO}/team/tw/actions/runs/7/jobs/0")
        self.statuses[SHA].append(status(STAGE, "success", "Successful in 20s"))
        data = self._load()
        self.assertEqual((data["stage_update_failed"], data["stage_update_url"]), (False, ""))

    def test_reported_failure_of_a_restarted_run_is_shown_without_touching_the_build(self):
        """Für Läufe per „CI neu starten“ gibt es keinen Commit-Status, nur die Meldung des Jobs."""
        run_url = f"{FORGEJO}/team/tw/actions/runs/9"
        BuildRun.objects.update(run_url=run_url)
        self.statuses[SHA] = [status(STAGE, "success", "Successful in 20s", minutes=60)]
        store_failure_report(repository="team/tw", commit_sha=SHA, job=release_automation.STAGE_JOB, log="x", run_url=run_url)
        data = self._load()
        self.assertEqual((data["stage_update_failed"], data["stage_update_url"]), (True, run_url))
        self.assertEqual(BuildRun.objects.get().status, "SUCCESS")
        # Ein neuer Image-Bau allein belegt nichts, erst der gelungene Rollout löst die Meldung ab
        BuildRun.objects.update(run_url=f"{FORGEJO}/team/tw/actions/runs/10")
        self.assertTrue(self._load()["stage_update_failed"])
        self._rollouts(self._stage_task(minutes=-1))
        self.assertFalse(self._load()["stage_update_failed"])

    def _stage_task(self, minutes=0, **extra):
        at = (timezone.now() - timedelta(minutes=minutes)).isoformat()
        return {"id": 900, "name": release_automation.STAGE_JOB, "head_sha": SHA, "head_branch": "main", "status": "success",
                "event": "workflow_dispatch", "workflow_id": "ci-cd.yml", "run_number": 10, "created_at": at,
                "run_started_at": at, "updated_at": at, **extra}

    def _rollouts(self, *tasks):
        """Jobs samt ihren abgeschlossenen Läufen, wie Forgejo sie liefert: neueste zuerst."""
        self.tasks = list(tasks)
        self.runs = [
            {**self._forgejo_run(30 + t["run_number"], t["head_sha"], t["event"], "success", t["workflow_id"]),
             "created": t["created_at"], "started": t["created_at"], "stopped": t["updated_at"]} for t in tasks
        ]

    def test_successful_restart_clears_the_red_status_of_the_push(self):
        self.statuses[SHA] = [status(STAGE, "failure", "Failing after 20s", minutes=30)]
        for name, task in {
            "nur Image-Bau": self._stage_task(name="Build Multi-Arch Images & Push to Forgejo"),
            "anderer Commit": self._stage_task(head_sha=MAIN),
            "gescheitert": self._stage_task(status="failure"),
            "übersprungen": self._stage_task(status="skipped"),
            "läuft noch": self._stage_task(status="running"),
            "ohne Beginn": self._stage_task(run_started_at=None),
            "fremder Workflow": self._stage_task(workflow_id="other.yml"),
            "vor dem Fehler": self._stage_task(minutes=40),
        }.items():
            with self.subTest(name):
                self._rollouts(task)
                self.assertTrue(self._load()["stage_update_failed"])
        self._rollouts(self._stage_task(minutes=5))
        data = self._load()
        self.assertEqual((data["stage_update_failed"], data["stage_update_url"]), (False, ""))
        self.tasks = None  # Jobs nicht abrufbar: der Erfolg ist nicht belegt
        self.assertTrue(self._load()["stage_update_failed"])

    def test_failed_restart_without_status_and_report_is_shown(self):
        """Scheitert schon der Checkout, gibt es weder Commit-Status noch Fehlerbericht."""
        for red in ("failure", "cancelled"):
            with self.subTest(red):
                self._rollouts(self._stage_task(minutes=5, status=red))
                data = self._load()
                self.assertEqual((data["stage_update_failed"], data["stage_update_url"]),
                                 (True, f"{FORGEJO}/team/tw/actions/runs/10"))
        # Der grüne Status des früheren Push-Laufs ändert daran nichts, ein späterer Neustart schon
        self.statuses[SHA] = [status(STAGE, "success", "Successful in 20s", minutes=60)]
        self.assertTrue(self._load()["stage_update_failed"])
        self._rollouts(self._stage_task(minutes=2, run_number=11), self._stage_task(minutes=5, status="failure"))
        self.assertFalse(self._load()["stage_update_failed"])

    def test_successful_restart_stays_known_after_many_other_jobs(self):
        self.statuses[SHA] = [status(STAGE, "failure", "Failing after 20s", minutes=5000)]
        self._rollouts(self._stage_task(minutes=4000))
        newer = [self._stage_task(minutes=n, name="Rust", head_sha=MAIN, run_number=5000 - n) for n in range(1, 1900)]
        older = [self._stage_task(minutes=n, name="Rust", head_sha=MAIN, run_number=9) for n in range(4001, 4300)]
        self.tasks = [*newer, *self.tasks, *older]
        self.assertFalse(self._load()["stage_update_failed"])
        self.tasks = [*newer, *older]  # Der Lauf enthielt keinen Rollout
        self.assertTrue(self._load()["stage_update_failed"])

    def test_table_stored_failure_survives_every_unusable_answer(self):
        """Ein gespeicherter Rollout-Fehler verschwindet nur durch einen belegten späteren Erfolg."""
        run_url = f"{FORGEJO}/team/tw/actions/runs/9"
        store_failure_report(repository="team/tw", commit_sha=SHA, job=release_automation.STAGE_JOB, log="x", run_url=run_url)
        self._rollouts(self._stage_task(minutes=-1))
        self.assertFalse(self._load()["stage_update_failed"])
        for kind, extra in {
            "runs": {"Liste null": {"workflow_runs": None}, "leer": {"workflow_runs": []}, "Eintrag": {"workflow_runs": ["x"]}},
            "tasks": {"Liste null": {"workflow_runs": None}, "leer": {"workflow_runs": []}, "Eintrag": {"workflow_runs": ["x"]},
                      "ohne Zeit": {"workflow_runs": [self._stage_task(minutes=-1, created_at=None)]}},
        }.items():
            for name, value in {**UNREADABLE, **extra}.items():
                with self.subTest(kind=kind, answer=name):
                    self.answers = {kind: value}
                    self.assertEqual(self._load()["stage_update_url"], run_url)
        # main-Stand und CI-Status belegen den Erfolg nicht, sie dürfen ihn aber auch nicht verdecken
        for kind, extra in {"branch": {"ohne Commit": {"commit": None}, "kurz": {"commit": {"id": "abc"}}},
                            "status": {"offen ohne Liste": {"state": "pending", "statuses": None}}}.items():
            for name, value in {**UNREADABLE, **extra}.items():
                with self.subTest(kind=kind, answer=name):
                    self.answers = {kind: value}
                    self.assertFalse(self._load()["stage_update_failed"])
                    self.answers = {kind: value, "tasks": 500}
                    self.assertEqual(self._load()["stage_update_url"], run_url)

    def test_unreachable_forgejo_shows_the_report_after_few_requests(self):
        run_url = f"{FORGEJO}/team/tw/actions/runs/9"
        store_failure_report(repository="team/tw", commit_sha=SHA, job=release_automation.STAGE_JOB, log="x", run_url=run_url)
        down = requests.ConnectionError("x")
        self.answers = {kind: down for kind in ("branch", "status", "runs", "open_runs", "runner_jobs", "tasks")}
        with patch.object(self, "_get", wraps=self._get) as get, \
                patch("apps.cicd.services.requests.get", get), patch("apps.tasks.services_forgejo.requests.get", get):
            self.assertEqual(self._load()["stage_update_url"], run_url)
        self.assertLessEqual(get.call_count, 2)

    def test_table_latest_evidence_of_the_rollout_wins(self):
        """Je zwei Quellen mit rotem und grünem Ergebnis in beiden Reihenfolgen. Der Bericht kennt nur Rot."""
        run_url = f"{FORGEJO}/team/tw/actions/runs/9"

        def report(ok, minutes):
            store_failure_report(repository="team/tw", commit_sha=SHA, job=release_automation.STAGE_JOB, log="x", run_url=run_url)
            CiFailureReport.objects.update(reported_at=timezone.now() - timedelta(minutes=minutes))

        def commit_status(ok, minutes):
            self.statuses[SHA] = [status(STAGE, "success" if ok else "failure", "", minutes=minutes)]

        def job(ok, minutes):
            self._rollouts(self._stage_task(minutes=minutes, status="success" if ok else "failure"))

        def older_job(ok, minutes):
            first, runs = self.tasks, self.runs
            self._rollouts(self._stage_task(minutes=minutes, run_number=11, status="success" if ok else "failure"))
            both = sorted(zip(self.tasks + first, self.runs + runs), key=lambda p: p[0]["created_at"], reverse=True)
            self.tasks, self.runs = [p[0] for p in both], [p[1] for p in both]

        sources = {"Status/Job": (commit_status, job), "Status/Bericht": (commit_status, report),
                   "Job/Bericht": (job, report), "Job/Job": (job, older_job)}
        for name, (one, two) in sources.items():
            for first_ok in (True, False):
                for second_ok in (True, False) if two is not report else (False,):
                    for first_min, second_min in ((10, 30), (30, 10)):
                        with self.subTest(name, first=(first_ok, first_min), second=(second_ok, second_min)):
                            CiFailureReport.objects.all().delete()
                            self.statuses, self.runs, self.tasks = {}, [], []
                            one(first_ok, first_min)
                            two(second_ok, second_min)
                            latest_ok = first_ok if first_min < second_min else second_ok
                            data = self._load()
                            self.assertEqual(data["stage_update_failed"], not latest_ok)
                            self.assertEqual(bool(data["stage_update_url"]), not latest_ok)

    def test_rollout_counts_from_its_end(self):
        """Der rote Job lief noch, als der grüne Status des früheren Laufs eintraf."""
        self.statuses[SHA] = [status(STAGE, "success", "", minutes=10)]
        end = (timezone.now() - timedelta(minutes=5)).isoformat()
        self._rollouts(self._stage_task(minutes=12, status="failure", updated_at=end))
        self.assertTrue(self._load()["stage_update_failed"])
        # Spätere Änderungen am Job, etwa das Löschen alter Logs, zählen nicht über das Ende des Laufs hinaus
        self.runs[0]["stopped"] = (timezone.now() - timedelta(minutes=11)).isoformat()
        self.assertFalse(self._load()["stage_update_failed"])

    def test_table_rollout_job_without_any_other_evidence(self):
        for state, failed in (("failure", True), ("cancelled", True), ("success", False), ("running", False),
                              ("waiting", False), ("skipped", False), ("", False), (None, False)):
            with self.subTest(state):
                self._rollouts(self._stage_task(minutes=5, status=state))
                self.assertEqual(self._load()["stage_update_failed"], failed)

    def test_table_waiting_restart_of_main(self):
        early = (timezone.now() - timedelta(minutes=20)).isoformat()
        self.runs = [{**self._forgejo_run(40, MAIN, "workflow_dispatch", "waiting"), "created": early, "started": None}]
        for name, value in {**UNREADABLE, "leer": [], "nur laufende": [self._job(9, "Rust", "running")]}.items():
            with self.subTest(name):
                self.answers = {"runner_jobs": value}
                self.assertIn("Wartet auf einen Runner: „CI-Lauf“", self._load()["runner_waiting"])

    def test_stored_report_is_shown_without_a_usable_ci_status(self):
        run_url = f"{FORGEJO}/team/tw/actions/runs/9"
        store_failure_report(repository="team/tw", commit_sha=SHA, job=release_automation.STAGE_JOB, log="x", run_url=run_url)
        self.statuses[SHA] = self.statuses[MAIN] = {"state": "failure"}
        self.assertEqual(self._load()["stage_update_url"], run_url)

    def test_waiting_runner_is_shown_before_the_first_image(self):
        BuildRun.objects.all().delete()
        self.statuses[MAIN] = [status(IMAGE, minutes=20)]
        data = self._load()
        self.assertIn("„Build Multi-Arch Images & Push to Forgejo“", data["runner_waiting"])
        self.assertEqual((data["staging_commit_sha"], data["build_state"], data["stage_update_failed"]), ("", "", False))

    def test_restarted_main_build_without_runner_is_shown(self):
        early = (timezone.now() - timedelta(minutes=20)).isoformat()
        self.runs = [{**self._forgejo_run(40, MAIN, "workflow_dispatch", "waiting"), "created": early,
                      "started": "1970-01-01T01:00:00+01:00"}]
        self.jobs = [self._job(401, "Backend")]
        self.assertIn("„Backend“", self._load()["runner_waiting"])
        for jobs in (None, {}):  # Jobliste nicht abrufbar oder ungültig: der Lauf selbst wartet
            self.jobs = jobs
            self.assertIn("Wartet auf einen Runner: „CI", self._load()["runner_waiting"])
        self.runs[0]["status"] = "running"
        self.assertEqual(self._load()["runner_waiting"], "")

    def test_waiting_jobs_of_main_and_of_the_stage_are_shown(self):
        self.assertEqual(self._load()["runner_waiting"], "")
        self.statuses[MAIN] = [status(IMAGE, minutes=20), status("CI / Pull (pull_request)", minutes=20)]
        self.statuses[SHA] = [status(STAGE, minutes=20)]
        note = self._load()["runner_waiting"]
        self.assertIn("„Build Multi-Arch Images & Push to Forgejo“", note)
        self.assertIn("„Test-Stage auf dem Worker-Host aktualisieren“", note)
        self.assertNotIn("Pull“", note)
