"""Tests fuer [TW-397] CI: Secret-Scan und Audit mit Abbruch.

Deckt ab:
- Forgejo-Workflow (.forgejo/workflows/ci-cd.yml): validiertes YAML, security-audit laeuft auch
  auf Pull-Requests mit fetch-depth: 0, ruft ci_secret_scan.sh und ci_security_audit.py auf und
  blockiert build-and-push sowie build-hotfix.
- Secret-Scan-Skript (scripts/ci_secret_scan.sh): gueltige Bash-Syntax, gepinnte gitleaks-Version
  mit SHA-256-Pruefsumme und --redact, Bereichsaufloesung fuer PR/Push/Probe-Branch sowie Abbruch
  bei Funden.
- Audit-Auswertung (scripts/ci_security_audit.py) und Ausnahmedatei (.forgejo/audit-exceptions.json):
  Abbruch bei HIGH/CRITICAL ohne Ausnahme (npm & pip-audit), Freigabe mit gueltiger begruendeter
  Ausnahme (inkl. Aliase und transitiver npm-Funde), Ablehnung abgelaufener/ungueltiger Ausnahmen
  und Fail-Closed bei defekten Audit-Berichten.
"""
from datetime import date
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from unittest import skipUnless

from django.test import SimpleTestCase
import yaml
from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPO_ROOT / ".forgejo" / "workflows" / "ci-cd.yml"
EXCEPTIONS_PATH = REPO_ROOT / ".forgejo" / "audit-exceptions.json"
SECRET_SCAN_SCRIPT = REPO_ROOT / "scripts" / "ci_secret_scan.sh"
SECRET_REPORT_SCRIPT = REPO_ROOT / "scripts" / "ci_secret_report.py"
PUBLIC_SCAN_SCRIPT = REPO_ROOT / "scripts" / "ci_public_scan.py"
PUBLIC_EXPORT_SCRIPT = REPO_ROOT / "scripts" / "export-public.sh"
LICENSE_SCRIPT = REPO_ROOT / "scripts" / "generate_third_party_licenses.py"
AUDIT_SCRIPT = REPO_ROOT / "scripts" / "ci_security_audit.py"


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("ci_security_audit_test", AUDIT_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _clean_npm_report() -> dict:
    return {"auditReportVersion": 2, "vulnerabilities": {}, "metadata": {"vulnerabilities": {"total": 0}}}


def _clean_pip_report() -> dict:
    return {"dependencies": [{"name": "django", "version": "5.2.20", "vulns": []}], "fixes": []}


@skipUnless(
    WORKFLOW_PATH.exists() and EXCEPTIONS_PATH.exists() and SECRET_SCAN_SCRIPT.exists() and AUDIT_SCRIPT.exists(),
    "CI-Dateien/Skripte nicht im Arbeitsverzeichnis vorhanden",
)
class ForgejoSecurityWorkflowTests(SimpleTestCase):
    """Prueft Aufbau und Verbindlichkeit des Forgejo-Workflows und der Ausnahmedatei."""

    def test_workflow_yaml_and_security_audit_job_configuration(self):
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        jobs = workflow["jobs"]

        sec_job = jobs["security-audit"]
        job_if = str(sec_job.get("if", ""))
        self.assertNotIn("github.event_name != 'pull_request'", job_if)

        steps = sec_job["steps"]
        checkout = steps[0]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertEqual(checkout.get("with", {}).get("fetch-depth"), 0)

        run_blocks = "\n".join(str(s.get("run", "")) for s in steps)
        self.assertIn("bash scripts/ci_secret_scan.sh", run_blocks)
        self.assertIn("scripts/ci_security_audit.py", run_blocks)
        self.assertIn(".forgejo/audit-exceptions.json", run_blocks)
        self.assertNotIn("npm audit --json > /tmp/npm-audit.json || true", run_blocks)
        self.assertNotIn("pip-audit -r requirements.txt -f json > /tmp/pip-audit.json || true", run_blocks)

        self.assertIn("security-audit", jobs["build-and-push"]["needs"])
        self.assertIn("security-audit", jobs["build-hotfix"]["needs"])

    def test_backend_and_security_audit_jobs_use_python_312_with_pip_cache(self):
        """TW-404: backend-tests und security-audit nutzen Python 3.12 wie Prod statt Debian 3.11."""
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        dockerfile = (REPO_ROOT / "docker" / "backend.Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", dockerfile)

        for job_name, venv_path in (("backend-tests", "/tmp/venv"), ("security-audit", "/tmp/audit-venv")):
            with self.subTest(job=job_name):
                steps = jobs[job_name]["steps"]
                run_blocks = "\n".join(str(s.get("run", "")) for s in steps)
                cache_paths = "\n".join(
                    str(s.get("with", {}).get("path", ""))
                    for s in steps
                    if s.get("uses", "").startswith("actions/cache@")
                )
                self.assertIn("~/.cache/pip", cache_paths)
                self.assertIn("~/.cache/tw-python", cache_paths)
                self.assertIn("scripts/install-worker-python.sh", run_blocks)
                self.assertIn(f'-m venv {venv_path}', run_blocks)
                self.assertIn(f"{venv_path}/bin/python --version", run_blocks)
                self.assertIn(r"^Python\ 3\.12\.", run_blocks)
                self.assertNotIn("apt-get install", run_blocks)

                for step in steps:
                    if step.get("run"):
                        res = subprocess.run(
                            ["bash", "-n"],
                            input=str(step["run"]),
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(res.returncode, 0, f"{job_name}/{step.get('name')}: {res.stderr}")

    def test_repo_exceptions_file_is_valid(self):
        mod = _load_audit_module()
        active, expired = mod.load_exceptions(EXCEPTIONS_PATH)
        self.assertIsInstance(active, list)
        self.assertIsInstance(expired, list)

    def test_build_and_push_prevents_image_build_on_workflow_dispatch_non_main(self):
        """TW-402: workflow_dispatch auf PR-Branches darf kein Image bauen und kein :staging setzen."""
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        build_if = str(jobs["build-and-push"].get("if", ""))

        # Nur refs/heads/main darf build-and-push ausführen (push und workflow_dispatch auf main, nie Nicht-main)
        self.assertIn("github.ref == 'refs/heads/main'", build_if)
        self.assertIn("github.event_name == 'push'", build_if)
        self.assertIn("github.event_name == 'workflow_dispatch'", build_if)
        self.assertNotIn("github.event_name != 'pull_request'", build_if)

        # main-head läuft nur bei push auf main, damit workflow_dispatch auf main ihn überspringt
        main_head_if = str(jobs["main-head"].get("if", ""))
        self.assertIn("github.event_name == 'push'", main_head_if)
        self.assertIn("github.ref == 'refs/heads/main'", main_head_if)

    def test_notify_failure_job_reports_main_failures_to_cicd_webhook_with_secret_env(self):
        """TW-402: main-Fehler (push und workflow_dispatch) werden mit Job und Lauf-Link an /api/v1/cicd/webhook gemeldet."""
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        self.assertIn("notify-failure", jobs)
        fail_job = jobs["notify-failure"]

        fail_if = str(fail_job.get("if", ""))
        self.assertIn("failure()", fail_if)
        self.assertIn("github.event_name == 'push'", fail_if)
        self.assertIn("github.event_name == 'workflow_dispatch'", fail_if)
        self.assertIn("github.ref == 'refs/heads/main'", fail_if)

        needs = set(fail_job.get("needs") or [])
        for req_job in ("main-head", "backend-tests", "frontend-tests", "security-audit", "build-and-push"):
            self.assertIn(req_job, needs)

        steps = fail_job.get("steps") or []
        notify_step = next(s for s in steps if "/api/v1/cicd/webhook" in str(s.get("run", "")))
        env = notify_step.get("env") or {}
        self.assertEqual(env.get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
        self.assertIn("${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}", str(env.get("RUN_URL", "")))

        run_script = str(notify_step["run"])
        self.assertIn("X-Webhook-Secret", run_script)
        self.assertNotIn("${{ secrets.WEBHOOK_SECRET }}", run_script)
        self.assertIn("FAILURE", run_script)
        self.assertIn("failed_job", run_script)
        self.assertIn("run_url", run_script)

        res = subprocess.run(["bash", "-n"], input=run_script, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_build_notifications_pass_context_values_via_env(self):
        """TW-484: Forgejo-Kontextwerte dürfen nicht als Shell-Code interpoliert werden."""
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))["jobs"]
        for job_name in ("build-hotfix", "build-and-push", "notify-failure"):
            with self.subTest(job=job_name):
                step = next(s for s in jobs[job_name]["steps"] if "/api/v1/cicd/webhook" in s.get("run", ""))
                self.assertNotIn("${{", step["run"])
                self.assertEqual(step["env"]["COMMIT_SHA"], "${{ github.sha }}")
                self.assertEqual(step["env"]["BRANCH_NAME"], "${{ github.ref_name }}")
                self.assertIn("JSON.stringify(payload)", step["run"])
                if job_name == "build-hotfix":
                    self.assertEqual(step["env"]["HOTFIX_TAG"], "${{ env.HOTFIX_TAG }}")
                else:
                    self.assertEqual(
                        step["env"]["RUN_URL"],
                        "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}",
                    )

    @skipUnless(shutil.which("node"), "Node.js nicht verfügbar")
    def test_success_webhooks_serialize_branch_names_with_shell_and_json_metacharacters(self):
        """TW-484: Ein gültiger Hotfix-Branch mit Shell-Sonderzeichen bleibt unverändert im JSON."""
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))["jobs"]
        branch = "hotfix/1.2.3-'\";$(printf${IFS}INJECTED);`printf${IFS}INJECTED`-ä"
        subprocess.run(["git", "check-ref-format", "--branch", branch], check=True, capture_output=True)
        commit = "a" * 40
        tag = "hotfix-1.2.3-aaaaaaaaaaaa"
        run_url = "https://forgejo.example.org/owner/repo/actions/runs/42"

        with tempfile.TemporaryDirectory() as directory:
            # Den Workflow-Schritt tatsächlich ausführen, aber den HTTP-Aufruf lokal abfangen.
            Path(directory, "mock-fetch.cjs").write_text(
                "globalThis.fetch = async (url, options) => {\n"
                "  console.log(JSON.stringify({ url, ...options }));\n"
                "  return { ok: true };\n"
                "};\n",
                encoding="utf-8",
            )
            for job_name, kind, image_tag in (
                ("build-hotfix", "Hotfix", tag),
                ("build-and-push", "Staging", "staging"),
            ):
                with self.subTest(job=job_name):
                    step = next(s for s in jobs[job_name]["steps"] if "/api/v1/cicd/webhook" in s.get("run", ""))
                    # Der Fetch-Mock greift nur bei Node.js; keinen anderen HTTP-Client ausführen.
                    self.assertTrue(step["run"].startswith("node --input-type=module <<'JS'\n"))
                    # Registry-Präfix aus dem Workflow selbst lesen: Er ist Betriebskonfiguration
                    # der privaten Pipeline, geprüft wird hier nur die Serialisierung (TW-439).
                    prefix_match = re.search(r"image_tag: [`']([^`'$]*)ai-taskmanager-backend:", step["run"])
                    self.assertIsNotNone(prefix_match, step["run"])
                    registry_prefix = prefix_match.group(1)
                    result = subprocess.run(
                        ["bash", "-e"], input=step["run"], cwd=directory,
                        env={
                            **os.environ,
                            "NODE_OPTIONS": "--require=./mock-fetch.cjs",
                            "COMMIT_SHA": commit,
                            "BRANCH_NAME": branch,
                            "HOTFIX_TAG": tag,
                            "RUN_URL": run_url,
                            "WEBHOOK_SECRET": "dummy-secret",
                        },
                        capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    request = json.loads(result.stdout)
                    self.assertTrue(request["url"].endswith("/api/v1/cicd/webhook"), request["url"])
                    self.assertEqual(request["method"], "POST")
                    self.assertEqual(request["headers"], {
                        "Content-Type": "application/json", "X-Webhook-Secret": "dummy-secret",
                    })
                    self.assertEqual(request["redirect"], "error")
                    expected = {
                        "commit_sha": commit,
                        "commit_message": f"Forgejo Worker-Build ({kind})",
                        "self_build": True,
                        "branch": branch,
                        "workflow_name": f"Forgejo Actions ({kind})",
                        "status": "SUCCESS",
                        "deployed_to_pi": False,
                        "image_tag": f"{registry_prefix}ai-taskmanager-backend:{image_tag}",
                    }
                    if job_name == "build-and-push":
                        expected["run_url"] = run_url
                    self.assertEqual(json.loads(request["body"]), expected)


@skipUnless(SECRET_SCAN_SCRIPT.exists(), "scripts/ci_secret_scan.sh nicht vorhanden")
class SecretScanScriptTests(SimpleTestCase):
    """Prueft scripts/ci_secret_scan.sh (Syntax, Pinning, Bereichsaufloesung, Abbruch)."""

    def test_bash_syntax_and_pinned_gitleaks_binary_with_checksum_and_redact(self):
        res = subprocess.run(["bash", "-n", str(SECRET_SCAN_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        content = SECRET_SCAN_SCRIPT.read_text(encoding="utf-8")
        self.assertRegex(content, r'GITLEAKS_VERSION="[0-9]+\.[0-9]+\.[0-9]+"')
        self.assertIn("GITLEAKS_SHA256_X64=", content)
        self.assertIn("GITLEAKS_SHA256_ARM64=", content)
        self.assertIn("sha256sum -c", content)
        self.assertIn("--redact", content)

    def _init_probe_repo(self, root: Path) -> tuple[str, str]:
        run = lambda *cmd: subprocess.run(cmd, cwd=root, check=True, capture_output=True, text=True)
        run("git", "init", "-b", "main")
        run("git", "config", "user.email", "test@example.com")
        run("git", "config", "user.name", "Test")
        (root / "README.md").write_text("base\n", encoding="utf-8")
        run("git", "add", "README.md")
        run("git", "commit", "-m", "base commit")
        base_sha = run("git", "rev-parse", "HEAD").stdout.strip()
        # Simuliere origin/main fuer neue Probe-Branches
        run("git", "update-ref", "refs/remotes/origin/main", base_sha)

        run("git", "checkout", "-b", "probe/secret-test")
        (root / "probe.txt").write_text("change on probe branch\n", encoding="utf-8")
        run("git", "add", "probe.txt")
        run("git", "commit", "-m", "probe commit")
        head_sha = run("git", "rev-parse", "HEAD").stdout.strip()
        return base_sha, head_sha

    def test_range_resolution_for_pr_push_and_new_probe_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            base_sha, head_sha = self._init_probe_repo(repo)

            # Pull-Request: BASE_SHA..HEAD_SHA
            pr_env = {**os.environ, "EVENT_NAME": "pull_request", "BASE_SHA": base_sha, "HEAD_SHA": head_sha}
            pr_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--print-range-only"],
                env=pr_env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(pr_res.stdout.strip(), f"{base_sha}..{head_sha}")

            # Normaler Push: BEFORE_SHA..COMMIT_SHA
            push_env = {**os.environ, "EVENT_NAME": "push", "BEFORE_SHA": base_sha, "COMMIT_SHA": head_sha}
            push_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--print-range-only"],
                env=push_env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(push_res.stdout.strip(), f"{base_sha}..{head_sha}")

            # Neuer Probe-Branch (BEFORE_SHA = 0000...): Merge-Base gegen origin/main
            new_branch_env = {
                **os.environ,
                "EVENT_NAME": "push",
                "BEFORE_SHA": "0" * 40,
                "COMMIT_SHA": head_sha,
                "REF_NAME": "probe/secret-test",
            }
            nb_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--print-range-only"],
                env=new_branch_env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(nb_res.stdout.strip(), f"{base_sha}..HEAD")

    def test_script_fails_when_gitleaks_detects_secret_and_passes_when_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            base_sha, head_sha = self._init_probe_repo(repo)

            # Stub-gitleaks: prueft ob der Commit-Diff das Muster FAKE_LEAK_TOKEN enthaelt
            stub = tmp_path / "fake-gitleaks"
            stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "LOG_OPTS=''\n"
                "REPORT=''\n"
                "REPO_DIR='.'\n"
                "for arg in \"$@\"; do\n"
                "  case \"$arg\" in\n"
                "    --log-opts=*) LOG_OPTS=\"${arg#--log-opts=}\" ;;\n"
                "    --report-path=*) REPORT=\"${arg#--report-path=}\" ;;\n"
                "    *) REPO_DIR=\"$arg\" ;;\n"
                "  esac\n"
                "done\n"
                "DIFF=\"$(git -C \"$REPO_DIR\" log -p $LOG_OPTS)\"\n"
                "case \"$DIFF\" in\n"
                "  *FAKE_LEAK_TOKEN*)\n"
                "    SHA=$(git -C \"$REPO_DIR\" rev-list $LOG_OPTS -- leak.env)\n"
                "    printf '[{\"Commit\":\"%s\",\"File\":\"leak.env\",\"StartLine\":1,\"RuleID\":\"test-rule\",\"Secret\":\"FAKE_LEAK_TOKEN\"}]' \"$SHA\" > \"$REPORT\"\n"
                "    echo 'Finding: FAKE_LEAK_TOKEN' >&2\n"
                "    exit 3\n"
                "    ;;\n"
                "esac\n"
                "echo '[]' > \"$REPORT\"\n"
                "exit 0\n",
                encoding="utf-8",
            )
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

            # 1) Sauberer Commit -> Exit 0
            clean_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--range", f"{base_sha}..{head_sha}", "--gitleaks-bin", str(stub)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(clean_res.returncode, 0, clean_res.stderr)

            # 2) Eingecheckter Test-Schluessel im Probe-Branch -> Exit 1
            (repo / "leak.env").write_text("API_KEY=FAKE_LEAK_TOKEN_999\n", encoding="utf-8")
            subprocess.run(["git", "add", "leak.env"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add test key"], cwd=repo, check=True, capture_output=True)
            leak_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

            fail_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--range", f"{base_sha}..{leak_sha}", "--gitleaks-bin", str(stub)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(fail_res.returncode, 1)
            self.assertIn("Secret-Scan", fail_res.stderr)
            self.assertIn(f'{leak_sha} "leak.env":1', fail_res.stderr)
            self.assertNotIn("FAKE_LEAK_TOKEN", fail_res.stdout + fail_res.stderr)

            # Der Fund bleibt im Vollscan sichtbar, auch wenn HEAD auf main steht.
            subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
            (repo / ".forgejo").mkdir()
            _write_json(repo / ".forgejo" / "secret-scan-exceptions.json", {"exceptions": []})
            history_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--all-history", "--gitleaks-bin", str(stub)],
                capture_output=True, text=True,
            )
            self.assertEqual(history_res.returncode, 1)
            self.assertIn(f'{leak_sha} "leak.env":1', history_res.stderr)
            self.assertNotIn("FAKE_LEAK_TOKEN", history_res.stdout + history_res.stderr)
            _write_json(repo / ".forgejo" / "secret-scan-exceptions.json", {"exceptions": [{
                "fingerprint": f"{leak_sha}:leak.env:test-rule:1",
                "reason": "Test: Schluessel rotiert",
            }]})
            history_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--all-history", "--gitleaks-bin", str(stub)],
                capture_output=True, text=True,
            )
            self.assertEqual(history_res.returncode, 0)
            # Der normale Scan darf dieselbe Ausnahme nicht anwenden.
            diff_res = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--range", f"{base_sha}..{leak_sha}",
                 "--gitleaks-bin", str(stub)],
                capture_output=True, text=True,
            )
            self.assertEqual(diff_res.returncode, 1)

    def test_all_history_includes_other_branches_and_merge_diffs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_probe_repo(repo)
            result = subprocess.run(
                ["bash", str(SECRET_SCAN_SCRIPT), "--repo", tmp, "--all-history", "--print-range-only"],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(result.stdout.strip(), "--all --full-history -m")


@skipUnless(SECRET_REPORT_SCRIPT.exists(), "Secret-Bericht nicht vorhanden")
class SecretHistoryReportTests(SimpleTestCase):
    def test_only_exact_historical_fingerprint_with_reason_is_exempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            commit = "a" * 40
            finding = {
                "Commit": commit, "File": "config.env", "StartLine": 3,
                "RuleID": "test-rule", "Secret": "NO_LOG_TEST_VALUE",
            }
            report = _write_json(root / "report.json", [finding])
            exceptions = _write_json(root / "exceptions.json", {"exceptions": [{
                "fingerprint": f"{commit}:config.env:test-rule:3",
                "reason": "Test: Schluessel rotiert",
            }]})
            cmd = ["python3", str(SECRET_REPORT_SCRIPT), str(report), "3", "--exceptions", str(exceptions)]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)

            # Dieselbe Regel und Datei in einem neuen Commit bleiben ein Fund.
            _write_json(report, [finding, {**finding, "Commit": "b" * 40}])
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'{"b" * 40} "config.env":3', result.stderr)
            self.assertNotIn(commit, result.stderr)
            self.assertNotIn("NO_LOG_TEST_VALUE", result.stdout + result.stderr)

            _write_json(exceptions, {"exceptions": [{
                "fingerprint": f"{commit}:config.env:test-rule:3", "reason": "",
            }]})
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

    def test_missing_or_inconsistent_report_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            cmd = ["python3", str(SECRET_REPORT_SCRIPT), str(path), "3"]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
            _write_json(path, [])
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)


@skipUnless(PUBLIC_SCAN_SCRIPT.exists() and PUBLIC_EXPORT_SCRIPT.exists(), "Export-Skripte nicht vorhanden")
class PublicExportScanTests(SimpleTestCase):
    def test_export_excludes_private_patterns_and_untracked_files_then_scans_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            scripts = repo / "scripts"
            scripts.mkdir(parents=True)
            (scripts / PUBLIC_EXPORT_SCRIPT.name).write_bytes(PUBLIC_EXPORT_SCRIPT.read_bytes())
            (scripts / PUBLIC_SCAN_SCRIPT.name).write_bytes(PUBLIC_SCAN_SCRIPT.read_bytes())
            for path in (
                "LICENSE",
                "SECURITY.md",
                "NOTICE",
                "README.md",
                "README.de.md",
                "TRADEMARKS.md",
                "scripts/generate_third_party_licenses.py",
                "scripts/third-party-backend.cdx.json",
                "scripts/third-party-license-decisions.md",
                "backend/requirements.lock",
                "backend/requirements-organisation.lock",
                "frontend/package.json",
                "frontend/package-lock.json",
                "frontend/public/third-party-font-licenses.md",
            ):
                destination = repo / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO_ROOT / path, destination)
            (scripts / "public-exclude.txt").write_text(
                "# private\nscripts/public-exclude.txt\nscripts/public-private-patterns.txt\nprivate-dir\n",
                encoding="utf-8",
            )
            patterns = scripts / "public-private-patterns.txt"
            patterns.write_text("test-private-reference\n", encoding="utf-8")
            (repo / "private-dir").mkdir()
            (repo / "private-dir" / "data.txt").write_text("test-private-reference", encoding="utf-8")
            (repo / "public.txt").write_text("example.org\n", encoding="utf-8")

            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            git("init", "-b", "main")
            git("config", "user.email", "test@example.org")
            git("config", "user.name", "Test")
            git("add", ".")
            git("commit", "-m", "export fixture")
            (repo / "untracked.txt").write_text("test-private-reference", encoding="utf-8")
            export = root / "export"
            roadmap_file = root / "ROADMAP.md"
            roadmap_file.write_text("# Roadmap\n", encoding="utf-8")
            missing = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(root / "no-roadmap")],
                capture_output=True, text=True, env={**os.environ, "ROADMAP_FILE": str(root / "fehlt.md")},
            )
            self.assertEqual(missing.returncode, 2)
            self.assertIn("ROADMAP_FILE nicht gefunden", missing.stderr)
            git("remote", "add", "origin", "https://forgejo.example.org/team/repo.git")
            refs_before = subprocess.run(["git", "-C", str(repo), "show-ref"], capture_output=True, text=True).stdout
            exported = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(export)], capture_output=True, text=True,
                env={**os.environ, "ROADMAP_FILE": str(roadmap_file)},
            )
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertIn("Export-Scan bestanden", exported.stdout)
            self.assertIn("Es wurde nichts gepusht", exported.stdout)
            # Archiv fuer den ersten Commit, ohne Git-Daten und ausgeschlossene Pfade.
            archive = root / "export.tar.gz"
            with tarfile.open(archive) as bundle:
                names = set(bundle.getnames())
                self.assertTrue(all(member.uid == 0 and member.gid == 0 for member in bundle.getmembers()))
            self.assertIn("./public.txt", names)
            self.assertIn("./ROADMAP.md", names)
            self.assertIn("./THIRD_PARTY_LICENSES.md", names)
            self.assertFalse(any(name.startswith(("./.git", "./private-dir")) for name in names))
            self.assertNotIn("./scripts/public-private-patterns.txt", names)
            # Das Skript veraendert weder Remotes noch Refs und pusht nicht.
            self.assertEqual(
                subprocess.run(["git", "-C", str(repo), "show-ref"], capture_output=True, text=True).stdout,
                refs_before,
            )
            self.assertEqual(
                subprocess.run(["git", "-C", str(repo), "remote"], capture_output=True, text=True).stdout,
                "origin\n",
            )
            script_text = PUBLIC_EXPORT_SCRIPT.read_text(encoding="utf-8")
            self.assertNotRegex(script_text, r"git\b[^\n]*\b(push|remote|clone|fetch)\b")
            self.assertNotRegex(script_text, r"\b(gh|tea|curl|wget)\s")
            # Ein vorhandenes Archiv wird nicht ueberschrieben.
            again = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), "--archive", str(archive), str(root / "again")],
                capture_output=True, text=True,
            )
            self.assertEqual(again.returncode, 2)
            self.assertIn("Archiv existiert bereits", again.stderr)
            self.assertEqual((export / "ROADMAP.md").read_text(encoding="utf-8"), "# Roadmap\n")
            self.assertFalse((export / ".git").exists())
            self.assertFalse((export / "scripts" / "public-exclude.txt").exists())
            self.assertFalse((export / "scripts" / patterns.name).exists())
            self.assertFalse((export / "private-dir").exists())
            self.assertFalse((export / "untracked.txt").exists())
            for path in ("LICENSE", "SECURITY.md", "NOTICE", "README.md", "README.de.md", "TRADEMARKS.md"):
                self.assertEqual((export / path).read_bytes(), (REPO_ROOT / path).read_bytes())
            readme = (export / "README.md").read_text(encoding="utf-8")
            for path in ("LICENSE", "SECURITY.md", "NOTICE"):
                self.assertIn(f"({path})", readme)
            self.assertEqual((export / "THIRD_PARTY_LICENSES.md").read_bytes(),
                             (REPO_ROOT / "THIRD_PARTY_LICENSES.md").read_bytes())
            self.assertTrue((export / "frontend/public/third-party-font-licenses.md").is_file())
            self.assertFalse(list(export.rglob("ojdbc*.jar")))
            cmd = ["python3", str(PUBLIC_SCAN_SCRIPT), str(export), "--patterns", str(patterns)]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            (export / "public.txt").write_text("okay\nTEST-PRIVATE-REFERENCE\n", encoding="utf-8")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('"public.txt":2', result.stderr)
            self.assertNotIn("TEST-PRIVATE-REFERENCE", result.stderr)
            (export / "public.txt").write_text("example.org\n", encoding="utf-8")
            private_name = export / "test-private-reference.bin"
            private_name.write_bytes(b"\x00TEST-PRIVATE-REFERENCE\x00")
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Privater Bezug im Pfad", result.stderr)
            private_name.unlink()
            patterns.write_text("[", encoding="utf-8")
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

            # Private Bezuege im eingecheckten Stand brechen den Export ab, ohne Archiv.
            git("checkout", "--", "scripts/public-private-patterns.txt")
            (repo / "public.txt").write_text("test-private-reference\n", encoding="utf-8")
            git("commit", "-am", "private reference")
            leaked = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(root / "leaked")],
                capture_output=True, text=True,
            )
            self.assertEqual(leaked.returncode, 1)
            self.assertIn('"public.txt":1', leaked.stderr)
            self.assertIn("Export abgebrochen", leaked.stderr)
            self.assertFalse((root / "leaked.tar.gz").exists())
            # Ein aelterer Stand laesst sich gezielt per --ref exportieren.
            clean = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), "--ref", "HEAD~1", "--no-archive",
                 str(root / "clean")],
                capture_output=True, text=True,
            )
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertFalse((root / "clean.tar.gz").exists())
            git("checkout", "-q", "HEAD~1", "--", "public.txt")
            git("commit", "-qm", "revert private reference")

            (repo / "ojdbc11.jar").write_bytes(b"driver")
            git("add", "ojdbc11.jar")
            git("commit", "-m", "unexpected driver")
            result = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(root / "bad-export")],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Oracle-JDBC-Binary", result.stderr)
            self.assertFalse((root / "bad-export" / "ojdbc11.jar").exists())

    def test_license_generation_rejects_incomplete_sbom(self):
        with tempfile.TemporaryDirectory() as tmp:
            sbom = Path(tmp) / "backend.cdx.json"
            _write_json(sbom, {"bomFormat": "CycloneDX", "components": []})
            result = subprocess.run(
                [sys.executable, str(LICENSE_SCRIPT), "--sbom-backend", str(sbom), "--check"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SBOM und Lockfile weichen ab", result.stderr)

    def test_license_generation_enriches_backend_sbom_without_licenses(self):
        with tempfile.TemporaryDirectory() as tmp:
            sbom = Path(tmp) / "backend.cdx.json"
            document = json.loads((REPO_ROOT / "scripts/third-party-backend.cdx.json").read_text())
            for component in document["components"]:
                component.pop("licenses")
            _write_json(sbom, document)
            result = subprocess.run(
                [sys.executable, str(LICENSE_SCRIPT), "--sbom-backend", str(sbom), "--check"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_private_scan_workflows_and_exclusion_list(self):
        workflows = REPO_ROOT / ".forgejo/workflows"
        exclude_path = REPO_ROOT / "scripts/public-exclude.txt"
        if not (workflows / "public-export.yml").exists() and not exclude_path.exists():
            self.skipTest("Private Export-CI ist im öffentlichen Export nicht enthalten.")
        exclusions = exclude_path.read_text().splitlines()
        self.assertIn("scripts/public-private-patterns.txt", exclusions)
        self.assertIn(".forgejo/secret-scan-exceptions.json", exclusions)
        self.assertIn("scripts/public-exclude.txt", exclusions)
        export = yaml.safe_load((workflows / "public-export.yml").read_text())
        # Seit TW-439 automatisch bei Push und Pull-Request auf main und hotfix/**.
        triggers = export[True]
        self.assertEqual(set(triggers), {"push", "pull_request", "workflow_dispatch"})
        for event in ("push", "pull_request"):
            with self.subTest(event=event):
                self.assertEqual(triggers[event]["branches"], ["main", "hotfix/**"])
        steps = export["jobs"]["public-export"]["steps"]
        self.assertIn("bash scripts/export-public.sh", steps[-1]["run"])
        self.assertIn("python3 scripts/ci_public_scan.py", steps[-1]["run"])
        history = yaml.safe_load((workflows / "secret-history.yml").read_text())
        self.assertEqual(history[True]["schedule"], [{"cron": "0 3 * * 1"}])
        steps = history["jobs"]["secret-history"]["steps"]
        self.assertEqual(steps[0]["with"]["fetch-depth"], 0)
        self.assertIn("refs/heads/*", steps[1]["run"])
        self.assertIn("--all-history", steps[-1]["run"])


@skipUnless(AUDIT_SCRIPT.exists(), "scripts/ci_security_audit.py nicht vorhanden")
class SecurityAuditPolicyTests(SimpleTestCase):
    """Prueft Abbruch- und Ausnahmelogik fuer pip-audit und npm audit."""

    def setUp(self):
        self.mod = _load_audit_module()

    def _run_cli(self, npm_payload, pip_payload, exceptions_payload, *, today="2026-12-20") -> int:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            npm_path = _write_json(base / "npm.json", npm_payload)
            pip_path = _write_json(base / "pip.json", pip_payload)
            exc_path = _write_json(base / "exceptions.json", exceptions_payload)
            return self.mod.main([
                "--npm-audit", str(npm_path),
                "--pip-audit", str(pip_path),
                "--exceptions", str(exc_path),
                "--no-osv",
                "--today", today,
            ])

    def test_clean_audits_pass(self):
        rc = self._run_cli(_clean_npm_report(), _clean_pip_report(), {"exceptions": []})
        self.assertEqual(rc, 0)

    def test_low_and_moderate_findings_do_not_fail(self):
        npm_low = {
            "auditReportVersion": 2,
            "vulnerabilities": {
                "minor-pkg": {
                    "name": "minor-pkg",
                    "severity": "moderate",
                    "range": "<1.0.1",
                    "via": [
                        {
                            "source": 1001,
                            "name": "minor-pkg",
                            "title": "Moderate issue",
                            "url": "https://github.com/advisories/GHSA-1111-2222-3333",
                            "severity": "moderate",
                            "range": "<1.0.1",
                        }
                    ],
                }
            },
        }
        pip_low = {
            "dependencies": [
                {
                    "name": "some-py-pkg",
                    "version": "1.0.0",
                    "vulns": [{"id": "PYSEC-2026-1", "severity": "LOW", "fix_versions": ["1.0.1"], "aliases": []}],
                }
            ]
        }
        rc = self._run_cli(npm_low, pip_low, {"exceptions": []})
        self.assertEqual(rc, 0)

    def test_high_npm_finding_fails_without_exception_and_passes_with_exception_even_transitively(self):
        npm_high = {
            "auditReportVersion": 2,
            "vulnerabilities": {
                "leaf-vuln": {
                    "name": "leaf-vuln",
                    "severity": "high",
                    "range": "<2.0.0",
                    "via": [
                        {
                            "source": 2002,
                            "name": "leaf-vuln",
                            "dependency": "leaf-vuln",
                            "title": "High ReDoS",
                            "url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
                            "severity": "high",
                            "range": "<2.0.0",
                        }
                    ],
                },
                "parent-wrapper": {
                    "name": "parent-wrapper",
                    "severity": "high",
                    "via": ["leaf-vuln"],
                },
            },
        }
        # Ohne Ausnahme: Abbruch (1)
        self.assertEqual(self._run_cli(npm_high, _clean_pip_report(), {"exceptions": []}), 1)

        # Mit gueltiger, begruendeter Ausnahme: Freigabe (0), inkl. transitivem Wrapper
        valid_exc = {
            "exceptions": [
                {
                    "id": "GHSA-aaaa-bbbb-cccc",
                    "ecosystem": "npm",
                    "package": "leaf-vuln",
                    "reason": "Nur im Build-Tool betroffen, kein Produktivcode, Upgrade wartet auf Upstream",
                    "expires": "2027-01-31",
                }
            ]
        }
        self.assertEqual(self._run_cli(npm_high, _clean_pip_report(), valid_exc), 0)

        # Mit falschem Oekosystem (pip statt npm): weiterhin Abbruch (1)
        wrong_eco = {
            "exceptions": [
                {
                    "id": "GHSA-aaaa-bbbb-cccc",
                    "ecosystem": "pip",
                    "reason": "Falsches Oekosystem",
                }
            ]
        }
        self.assertEqual(self._run_cli(npm_high, _clean_pip_report(), wrong_eco), 1)

    def test_high_pip_finding_fails_without_exception_and_matches_cve_alias_and_pep503_name(self):
        pip_high = {
            "dependencies": [
                {
                    "name": "My_Package",
                    "version": "1.2.3",
                    "vulns": [
                        {
                            "id": "PYSEC-2026-42",
                            "aliases": ["CVE-2026-99999", "GHSA-xxxx-yyyy-zzzz"],
                            "fix_versions": ["1.2.4"],
                            "description": "High severity issue",
                        },
                        # Duplikat wie bei pip-audit ueblich wird dedupliziert
                        {
                            "id": "PYSEC-2026-42",
                            "aliases": ["CVE-2026-99999", "GHSA-xxxx-yyyy-zzzz"],
                            "fix_versions": ["1.2.4"],
                            "description": "High severity issue",
                        },
                    ],
                }
            ]
        }
        # Ohne Ausnahme (pip-audit ohne Severity-Feld zaehlt fail-safe als HIGH): Abbruch (1)
        self.assertEqual(self._run_cli(_clean_npm_report(), pip_high, {"exceptions": []}), 1)

        # Mit CVE-Alias und PEP-503-Paketnamen (my-package statt My_Package): Freigabe (0)
        exc_by_cve = {
            "exceptions": [
                {
                    "id": "CVE-2026-99999",
                    "ecosystem": "pip",
                    "package": "my-package",
                    "reason": "Betroffener Codepfad wird nicht verwendet",
                    "expires": "2026-12-31",
                }
            ]
        }
        self.assertEqual(self._run_cli(_clean_npm_report(), pip_high, exc_by_cve, today="2026-12-20"), 0)

        # Nach Ablaufdatum greift die Ausnahme nicht mehr: Abbruch (1)
        self.assertEqual(self._run_cli(_clean_npm_report(), pip_high, exc_by_cve, today="2027-01-01"), 1)

    def test_invalid_exceptions_or_broken_audit_json_fail_closed(self):
        # Ausnahme ohne Begruendung -> Exit 2
        no_reason = {"exceptions": [{"id": "CVE-2026-1", "ecosystem": "pip", "reason": "   "}]}
        self.assertEqual(self._run_cli(_clean_npm_report(), _clean_pip_report(), no_reason), 2)

        # npm audit meldet Netzwerk-/Registry-Fehler statt Report -> Exit 2
        npm_error = {"error": {"code": "ENOTFOUND", "summary": "registry unreachable"}}
        self.assertEqual(self._run_cli(npm_error, _clean_pip_report(), {"exceptions": []}), 2)

        # Ungueltiges pip-audit-Format -> Exit 2
        self.assertEqual(self._run_cli(_clean_npm_report(), {"unexpected": True}, {"exceptions": []}), 2)


def _cdx(*components: dict) -> dict:
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "components": list(components)}


def _component(name: str, version: str, license_value: str | None = None, *, expression: bool = False) -> dict:
    component = {"type": "library", "name": name, "version": version}
    if license_value is not None:
        entry = {"expression": license_value} if expression else {"license": {"id": license_value}}
        component["licenses"] = [entry]
    return component


@skipUnless(AUDIT_SCRIPT.exists(), "scripts/ci_security_audit.py nicht vorhanden")
class SbomHonestyTests(SimpleTestCase):
    """TW-465: Komponenten- und Lizenzzahlen nur aus echten SBOM-Angaben."""

    ALLOWLIST = frozenset({"MIT", "Apache-2.0", "BSD-3-Clause", "EPL-2.0"})

    def setUp(self):
        self.mod = _load_audit_module()

    def test_repo_allowlist_file_is_valid(self):
        allowed = self.mod.load_license_allowlist(REPO_ROOT / ".forgejo" / "license-allowlist.json")
        self.assertIn("MIT", allowed)
        self.assertNotIn("GPL-3.0-only", allowed)

    def test_unknown_or_unlisted_license_increases_license_issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            sbom = _write_json(Path(tmp) / "fe.cdx.json", _cdx(
                _component("ok", "1.0.0", "MIT"),
                _component("either", "1.0.0", "EPL-2.0 OR GPL-3.0-or-later", expression=True),
                _component("noinfo", "1.0.0"),
                _component("noassert", "1.0.0", "NOASSERTION"),
                _component("copyleft", "1.0.0", "GPL-3.0-only"),
                _component("both", "1.0.0", "(MIT AND GPL-2.0-only)", expression=True),
            ))
            summary = self.mod.summarize_sboms([sbom], allowed_licenses=self.ALLOWLIST)
        self.assertEqual(summary.components_total, 6)
        self.assertEqual(summary.license_issues, 4)
        self.assertEqual(
            sorted(name for name, _ in summary.license_findings),
            ["both", "copyleft", "noassert", "noinfo"],
        )

    def test_backend_licenses_come_only_from_reviewed_sbom_with_same_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = _write_json(Path(tmp) / "be.cdx.json", _cdx(
                _component("Django", "5.2.20"), _component("requests", "2.0.0"),
            ))
            reviewed = _write_json(Path(tmp) / "reviewed.cdx.json", _cdx(
                _component("django", "5.2.20", "BSD-3-Clause"), _component("requests", "9.9.9", "Apache-2.0"),
            ))
            summary = self.mod.summarize_sboms(
                [backend], allowed_licenses=self.ALLOWLIST, reviewed_sbom=reviewed,
            )
        self.assertEqual(summary.components_total, 2)
        self.assertEqual([name for name, _ in summary.license_findings], ["requests"])

    def test_missing_or_broken_sbom_reports_unknown_instead_of_estimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = _write_json(Path(tmp) / "fe.cdx.json", _cdx(_component("ok", "1.0.0", "MIT")))
            broken = Path(tmp) / "broken.cdx.json"
            broken.write_text("{kein json", encoding="utf-8")
            for paths in ([], [good, Path(tmp) / "fehlt.cdx.json"], [good, broken]):
                with self.subTest(paths=[p.name for p in paths]):
                    summary = self.mod.summarize_sboms(paths, allowed_licenses=self.ALLOWLIST)
                    self.assertIsNone(summary.components_total)
                    self.assertIsNone(summary.license_issues)
                    self.assertTrue(summary.errors or not paths)

    def test_report_without_sbom_sends_null_counts_and_fails(self):
        from unittest import mock

        sent: list[dict] = []

        def fake_urlopen(req, timeout=0):
            sent.append({"url": req.full_url, "body": json.loads(req.data.decode("utf-8"))})
            return mock.MagicMock()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            argv = [
                "--npm-audit", str(_write_json(base / "npm.json", _clean_npm_report())),
                "--pip-audit", str(_write_json(base / "pip.json", _clean_pip_report())),
                "--exceptions", str(_write_json(base / "exc.json", {"exceptions": []})),
                "--no-osv", "--today", "2026-12-20", "--report",
                "--sbom-frontend", str(base / "fehlt-fe.cdx.json"),
                "--sbom-backend", str(base / "fehlt-be.cdx.json"),
            ]
            with mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=fake_urlopen):
                rc = self.mod.main(argv)
        self.assertEqual(rc, 2)
        sbom_posts = [s["body"] for s in sent if s["url"] == self.mod.SBOM_API]
        self.assertEqual(len(sbom_posts), 1)
        self.assertIsNone(sbom_posts[0]["components_total"])
        self.assertIsNone(sbom_posts[0]["license_issues"])

    def test_report_with_sboms_sends_real_counts(self):
        from unittest import mock

        sent: list[dict] = []
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allow = _write_json(base / "allow.json", {"licenses": ["MIT"]})
            argv = [
                "--npm-audit", str(_write_json(base / "npm.json", _clean_npm_report())),
                "--pip-audit", str(_write_json(base / "pip.json", _clean_pip_report())),
                "--exceptions", str(_write_json(base / "exc.json", {"exceptions": []})),
                "--no-osv", "--today", "2026-12-20", "--report",
                "--license-allowlist", str(allow),
                "--sbom-frontend", str(_write_json(base / "fe.cdx.json", _cdx(
                    _component("a", "1.0.0", "MIT"), _component("b", "1.0.0", "ISC"),
                ))),
                "--sbom-backend", str(_write_json(base / "be.cdx.json", _cdx(_component("c", "1.0.0")))),
            ]
            with mock.patch.object(
                self.mod.urllib.request, "urlopen",
                side_effect=lambda req, timeout=0: sent.append(json.loads(req.data.decode("utf-8"))) or mock.MagicMock(),
            ):
                rc = self.mod.main(argv)
        self.assertEqual(rc, 0)
        self.assertEqual(sent[-1]["components_total"], 3)
        self.assertEqual(sent[-1]["license_issues"], 2)

    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_workflow_sbom_generation_is_not_swallowed(self):
        run = next(
            step["run"]
            for step in yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))["jobs"]["security-audit"]["steps"]
            if "cyclonedx" in (step.get("run") or "")
        )
        sbom_lines = [line for line in run.splitlines() if "cyclonedx-npm" in line or "cyclonedx-py" in line]
        self.assertEqual(len(sbom_lines), 2)
        for line in sbom_lines:
            self.assertNotIn("|| true", line)
        self.assertFalse(any("requirements.txt" in line for line in sbom_lines))
        self.assertIn("--license-allowlist", run)
