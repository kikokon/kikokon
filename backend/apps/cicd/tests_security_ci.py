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
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import hashlib
import importlib.util
import io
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
from config.check_mode import needs_real_npm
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


def _main_captured(mod, argv) -> tuple[int, str, str]:
    """Startet das Skript und faengt seine Ausgabe ein.

    Erfundene Funde und ``::warning::``-Zeilen aus Tests duerfen nicht im CI-Protokoll landen: Dort
    sehen sie wie echte Meldungen aus.
    """
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = mod.main(argv)
    return rc, out.getvalue(), err.getvalue()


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
        self.assertIn("python:3.12-slim", dockerfile)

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
        notify_step = next(s for s in steps if "ci_notify_build.mjs" in str(s.get("run", "")))
        env = notify_step.get("env") or {}
        self.assertEqual(env.get("WEBHOOK_SECRET"), "${{ secrets.WEBHOOK_SECRET }}")
        self.assertIn("${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}", str(env.get("RUN_URL", "")))

        self.assertEqual(notify_step["run"], "node scripts/ci_notify_build.mjs failure")
        run_script = (REPO_ROOT / "scripts/ci_notify_build.mjs").read_text()
        self.assertIn("X-Webhook-Secret", run_script)
        self.assertNotIn("${{ secrets.WEBHOOK_SECRET }}", run_script)
        self.assertIn("FAILURE", run_script)
        self.assertIn("failed_job", run_script)
        self.assertIn("run_url", run_script)

        res = subprocess.run(["node", "--check", str(REPO_ROOT / "scripts/ci_notify_build.mjs")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_build_notifications_pass_context_values_via_env(self):
        """TW-484: Forgejo-Kontextwerte dürfen nicht als Shell-Code interpoliert werden."""
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))["jobs"]
        for job_name in ("build-hotfix", "notify-staging", "notify-failure"):
            with self.subTest(job=job_name):
                step = next(s for s in jobs[job_name]["steps"] if "ci_notify_build.mjs" in s.get("run", ""))
                self.assertNotIn("${{", step["run"])
                self.assertEqual(step["env"]["COMMIT_SHA"], "${{ github.sha }}")
                self.assertEqual(step["env"]["BRANCH_NAME"], "${{ github.ref_name }}")
                self.assertIn("JSON.stringify(buildPayload(kind))", (REPO_ROOT / "scripts/ci_notify_build.mjs").read_text())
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

        secret = os.urandom(16).hex()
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
                ("notify-staging", "Staging", "staging"),
            ):
                with self.subTest(job=job_name):
                    step = next(s for s in jobs[job_name]["steps"] if "ci_notify_build.mjs" in s.get("run", ""))
                    # Der Fetch-Mock greift nur bei Node.js; keinen anderen HTTP-Client ausführen.
                    self.assertEqual(step["run"], "node scripts/ci_notify_build.mjs " + kind.lower())
                    registry_prefix = step["env"]["IMAGE_PREFIX"] + "/"
                    result = subprocess.run(
                        ["bash", "-e"], input=step["run"], cwd=REPO_ROOT,
                        env={
                            **os.environ,
                            "NODE_OPTIONS": "--require=" + str(Path(directory, "mock-fetch.cjs")),
                            "KIKOKON_API_URL": "https://example.org/api/v1",
                            "IMAGE_PREFIX": step["env"]["IMAGE_PREFIX"],
                            "COMMIT_SHA": commit,
                            "BRANCH_NAME": branch,
                            "HOTFIX_TAG": tag,
                            "RUN_URL": run_url,
                            "WEBHOOK_SECRET": secret,
                        },
                        capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    request = json.loads(result.stdout)
                    self.assertTrue(request["url"].endswith("/api/v1/cicd/webhook"), request["url"])
                    self.assertEqual(request["method"], "POST")
                    self.assertEqual(request["headers"], {
                        "Content-Type": "application/json", "X-Webhook-Secret": secret,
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
                        "image_tag": f"{registry_prefix}kikokon-backend:{image_tag}",
                    }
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

    def _run_on(self, root: Path, system: str, machine: str, *, checksum_ok=True, missing=(), works=True):
        """Startet das Skript ohne Cache mit vorgetaeuschtem System. Der Download liefert ein Stub-Archiv."""
        repo = root / "repo"
        repo.mkdir()
        base_sha, head_sha = self._init_probe_repo(repo)
        payload = root / "payload"
        payload.mkdir()
        stub = payload / "gitleaks"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            + ("" if works else "exit 126\n")
            + "[ \"$1\" = version ] && { echo 8.30.1; exit 0; }\n"
            'for arg in "$@"; do case "$arg" in --report-path=*) echo "[]" > "${arg#--report-path=}" ;; esac; done\n',
            encoding="utf-8", newline="\n",
        )
        stub.chmod(0o755)
        archive = root / "archive.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            bundle.add(stub, "gitleaks")
        tools = root / "tools"
        tools.mkdir()
        for name in ("bash", "cat", "chmod", "cp", "dirname", "env", "git", "mkdir", "mktemp", "mv", "python3", "rm", "tar",
                     "tr", "gzip"):
            (tools / name).symlink_to(shutil.which(name))

        def tool(name, body):
            if name not in missing:
                path = tools / name
                path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8", newline="\n")
                path.chmod(0o755)

        tool("uname", f'[ "$1" = -s ] && echo {system} || echo {machine}\n')
        tool("curl", f'echo "$*" >> "{root}/curl.log"\nwhile [ "$1" != -o ]; do shift; done\ncp "{archive}" "$2"\n')
        # Die geprüfte Summe landet im Protokoll. So ist belegt, welche zum System gehört.
        check = f'cat >> "{root}/sums.log"\nexit {0 if checksum_ok else 1}\n'
        tool("sha256sum", check)
        tool("shasum", check)
        return subprocess.run(
            [shutil.which("bash"), str(SECRET_SCAN_SCRIPT), "--repo", str(repo), "--range", f"{base_sha}..{head_sha}",
             "--cache-dir", str(root / "cache")],
            capture_output=True, text=True, env={**os.environ, "PATH": str(tools)},
        )

    def test_archive_and_checksum_match_system_and_architecture(self):
        """Archiv und Pruefsumme laut gitleaks_8.30.1_checksums.txt des Herstellers."""
        cases = (
            ("Linux", "x86_64", "linux_x64", "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb", "shasum"),
            ("Linux", "aarch64", "linux_arm64", "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080", "shasum"),
            ("Darwin", "x86_64", "darwin_x64", "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709", "sha256sum"),
            ("Darwin", "arm64", "darwin_arm64", "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5", "sha256sum"),
        )
        for system, machine, suffix, checksum, missing in cases:
            with self.subTest(system=system, machine=machine), tempfile.TemporaryDirectory() as tmp:
                result = self._run_on(Path(tmp), system, machine, missing=(missing,))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"/v8.30.1/gitleaks_8.30.1_{suffix}.tar.gz", (Path(tmp) / "curl.log").read_text())
                self.assertTrue((Path(tmp) / "sums.log").read_text().startswith(checksum + "  "))

    def test_unknown_system_or_architecture_is_refused_before_the_download(self):
        for system, machine in (("FreeBSD", "x86_64"), ("MINGW64_NT-10.0", "x86_64"), ("Darwin", "ppc"), ("Linux", "riscv64")):
            with self.subTest(system=system, machine=machine), tempfile.TemporaryDirectory() as tmp:
                result = self._run_on(Path(tmp), system, machine)
                self.assertEqual(result.returncode, 2)
                self.assertIn("Nicht unterstuetzt", result.stderr)
                self.assertFalse((Path(tmp) / "curl.log").exists())

    def test_nothing_is_installed_or_reported_clean_without_a_working_verified_scanner(self):
        for options, message in (
            ({"checksum_ok": False}, "Pruefsumme"),
            ({"missing": ("sha256sum", "shasum")}, "sha256sum"),
            ({"missing": ("curl",)}, "curl"),
            ({"works": False}, "startet nicht"),
        ):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                result = self._run_on(Path(tmp), "Darwin", "arm64", **options)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertFalse((Path(tmp) / "cache" / "v8.30.1" / "gitleaks").exists())

    def test_old_bash_is_refused(self):
        """macOS liefert Bash 3.2. BASH_VERSINFO ist schreibgeschuetzt, deshalb laeuft eine Kopie mit anderem Namen."""
        content = SECRET_SCAN_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("BASH_VERSINFO", content)
        for version, accepted in (("3 2", False), ("4 3", False), ("4 4", True), ("5 2", True)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "scan.sh"
                copy.write_text(
                    content.replace("set -euo pipefail\n", f"set -euo pipefail\nFAKE=({version})\n", 1)
                    .replace("BASH_VERSINFO", "FAKE"), encoding="utf-8", newline="\n",
                )
                result = subprocess.run(["bash", str(copy), "--help"], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0 if accepted else 2, result.stderr)
                self.assertEqual("Bash 4.4" in result.stderr, not accepted)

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
            # TW-514: Die Regel steht mit in der Fundzeile, damit KIKokon sie aus dem Job-Log lesen kann
            self.assertIn(f'{"b" * 40} "config.env":3 "test-rule"', result.stderr)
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


@private_only("scripts/public-private-patterns.txt")
class PublicExportVendorNameScanTests(SimpleTestCase):
    """TW-508: Produkt- und Herstellernamen konkreter Ticketsysteme bleiben privat."""

    def _scan(self, content: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            export = Path(tmp) / "export"
            export.mkdir()
            (export / "README.md").write_text(content, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(PUBLIC_SCAN_SCRIPT), str(export), "--patterns",
                 str(REPO_ROOT / "scripts" / "public-private-patterns.txt")],
                capture_output=True, text=True,
            )

    def test_scan_reports_ticket_vendor_names_as_whole_words(self):
        # Die Begriffe stehen rückwärts im Test, damit diese Datei selbst exportierbar bleibt.
        for word in ("xileh"[::-1], "cmb"[::-1], "XILEH-cmb"[::-1], "/webhook/" + "xileh"[::-1]):
            with self.subTest(word=word):
                result = self._scan(f"Anbindung an {word} per Webhook\n")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('"README.md":1', result.stderr)

    def test_scan_ignores_word_parts_like_hashes(self):
        result = self._scan("integrity sha512-a1" + "cmb"[::-1] + "9f/" + "xileh"[::-1] + "2a\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scan_reports_user_folders_in_plain_text_and_in_patterns(self):
        # TW-738: zusammengesetzt, damit diese Datei selbst exportierbar bleibt.
        folder = "Us" + "ers"
        for text in (f"C:\\{folder}\\erika\\repo", f"c:/{folder}/erika/repo", f"C:\\\\{folder}\\\\erika",
                     f"/{folder}[/\\\\]erika/i", f'r"{folder}[/\\\\]erika"',
                     f"C:\\{folder}\\name.beispiel", f"C:\\{folder}\\user-xy", f"/c/{folder}/erika", f"/mnt/c/{folder}/erika",
                     f"C--{folder}-erika-repo"):
            with self.subTest(text=text):
                result = self._scan(f"Pfad {text}\n")
                self.assertEqual(result.returncode, 1, result.stdout)

    def test_scan_allows_example_user_folders_and_neutral_patterns(self):
        folder = "Us" + "ers"
        for text in (f"C:\\{folder}\\name\\repo", f"C:/{folder}/Public/x", f"C:\\{folder}\\username", f"C:\\{folder}\\...", f"/{folder}/erika",
                     "/api/v1/users/erika", "users[0].name",
                     rf"/\b[a-z]:[/\\]+{folder}[/\\]+\w/i", r"%LOCALAPPDATA%\Programs\Python"):
            with self.subTest(text=text):
                result = self._scan(f"Pfad {text}\n")
                self.assertEqual(result.returncode, 0, result.stderr)


def _export_fixture(root: Path, roadmap_date: str = ""):
    """Minimales Repository mit Exportskript, Scan und Lizenzdateien; gibt (repo, scripts, patterns, git) zurück."""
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
        "# private\nscripts/public-exclude.txt\nscripts/public-private-patterns.txt\nscripts/public-binaries.txt\nprivate-dir\n",
        encoding="utf-8",
    )
    patterns = scripts / "public-private-patterns.txt"
    patterns.write_text("test-private-reference\n", encoding="utf-8")
    (scripts / "public-binaries.txt").write_text("# keine\n", encoding="utf-8")
    (repo / "private-dir").mkdir()
    (repo / "private-dir" / "data.txt").write_text("test-private-reference", encoding="utf-8")
    (repo / "public.txt").write_text("example.org\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "user.email", "test@example.org")
    git("config", "user.name", "Test")
    # TW-510: Roadmap mit Stand-Datum (Standard: Commit-Datum, also aktuell)
    roadmap_date = roadmap_date or date.today().isoformat()
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "roadmap.md").write_text(f"# Roadmap\n\n**Last updated:** {roadmap_date}\n", encoding="utf-8")
    (repo / "docs" / "roadmap.de.md").write_text(f"# Roadmap\n\n**Stand:** {roadmap_date}\n", encoding="utf-8")
    return repo, scripts, patterns, git


@skipUnless(PUBLIC_SCAN_SCRIPT.exists() and PUBLIC_EXPORT_SCRIPT.exists(), "Export-Skripte nicht vorhanden")
class PublicExportScanTests(SimpleTestCase):
    @needs_real_npm
    def test_export_excludes_private_patterns_and_untracked_files_then_scans_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, patterns, git = _export_fixture(root)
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

    @needs_real_npm
    def test_export_stops_on_binary_without_or_with_outdated_approval(self):
        """TW-733: Was der Textscan nicht lesen kann, braucht eine Freigabe mit Pfad und Pruefsumme."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, _patterns, git = _export_fixture(root)
            approvals = scripts / "public-binaries.txt"
            image = repo / "docs" / "bild.png"
            image.write_bytes(b"\x89PNG\r\n\x1a\n\0erstes")
            git("add", ".")
            git("commit", "-m", "neues Bild")

            def export(name):
                return subprocess.run(
                    ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(root / name)],
                    capture_output=True, text=True,
                )

            missing = export("ohne")
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            self.assertEqual(missing.returncode, 1, missing.stderr)
            self.assertIn('Binaerdatei ohne Freigabe: "docs/bild.png"', missing.stderr)
            self.assertIn(f"{digest}  docs/bild.png", missing.stderr)
            self.assertIn("scripts/public-exclude.txt", missing.stderr)
            self.assertFalse((root / "ohne.tar.gz").exists())

            approvals.write_text(f"# geprueft\n{digest}  docs/bild.png\n", encoding="utf-8")
            git("commit", "-am", "Freigabe")
            approved = export("mit")
            self.assertEqual(approved.returncode, 0, approved.stderr)
            self.assertFalse((root / "mit" / "scripts" / "public-binaries.txt").exists())

            image.write_bytes(image.read_bytes() + b"anders")
            git("commit", "-am", "Bild geaendert")
            changed = export("geaendert")
            self.assertEqual(changed.returncode, 1)
            self.assertIn('Binaerdatei seit der Freigabe geaendert: "docs/bild.png"', changed.stderr)

            git("rm", "-q", "scripts/public-binaries.txt")
            git("commit", "-m", "Liste fehlt")
            no_list = export("ohne-liste")
            self.assertEqual(no_list.returncode, 1)
            self.assertIn("scripts/public-binaries.txt fehlt", no_list.stderr)

    @needs_real_npm
    def test_export_with_tests_keeps_generated_files_out_of_tree_and_archive(self):
        """TW-734: Django legt beim Start Schluessel und Protokolle an; sie duerfen nicht im Export landen."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, _patterns, git = _export_fixture(root)
            (repo / "backend" / "manage.py").write_text(
                "from pathlib import Path\nPath('data').mkdir(exist_ok=True)\n"
                "Path('data/.django_secret_key').write_text('test')\n",
                encoding="utf-8",
            )
            git("add", ".")
            git("commit", "-m", "Stand")
            tools = root / "werkzeuge"
            tools.mkdir()
            real_npm = shutil.which("npm")
            (tools / "npm").write_text(
                f'#!/bin/sh\ncase "$1" in ci|run) mkdir -p dist; exit 0;; esac\nexec "{real_npm}" "$@"\n', encoding="utf-8"
            )
            (tools / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
            for tool in tools.iterdir():
                tool.chmod(0o755)
            result = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), "--run-tests", str(root / "ziel")],
                capture_output=True, text=True, env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with tarfile.open(root / "ziel.tar.gz") as archive:
                names = archive.getnames()
            self.assertIn("./backend/manage.py", names)
            self.assertFalse([name for name in names if "data" in Path(name).parts or "dist" in Path(name).parts])
            self.assertFalse((root / "ziel" / "backend" / "data").exists())
            self.assertFalse((root / "ziel" / "frontend" / "dist").exists())

    def test_binary_check_recognises_formats_and_embedded_images(self):
        payload = "QUJD" * 60
        cases = {
            "handbuch.pdf": (b"%PDF-1.4 nur ASCII", True),
            "ohne-endung": (b"abc\0def", True),
            "latin1.txt": ("Gr\u00fc\u00dfe".encode("latin-1"), True),
            "logo.svg": (f'<image href="data:image/png;base64,{payload}"/>'.encode(), True),
            "anleitung.md": (f"![x](data:image/jpeg;base64,{payload})".encode(), True),
            "daten.json": (f'{{"bild": "data:image/png;base64,{payload}"}}'.encode(), True),
            "bild.ts": (f"export const b = 'data:image/png;base64,{payload}'".encode(), True),
            "werte.yaml": (f"bild: data:;base64,{payload}".encode(), True),
            "text.txt": (f"data:text/plain;base64,{payload}".encode(), True),
            "svg-in.md": (f"![x](data:image/svg+xml;base64,{payload})".encode(), True),
            "fortsetzung.css": (("url(data:font/woff2;base64," + "\\\n".join(["QUJDREVG"] * 40) + ")").encode(), True),
            "entitaet.html": (("<img src='data:image/png;base64," + "&#10;".join(["QUJDREVG"] * 40) + "'>").encode(), True),
            "ohne-kennung.txt": (b"QUJDREVGR0hJ" * 30, True),
            "umbrochen.txt": (b"QUJDREVGR0hJSktMTU5P" * 3 + b"\n" + (b"QUJDREVGR0hJSktMTU5P" * 3 + b"\n") * 5, True),
            "notizbuch.ipynb": (b'{"image/png": "' + (b"QUJDREVGR0hJSktMTU5P" * 3 + b"\\n") * 6 + b'"}', True),
            "maskiert.json": (b'{"bild": "' + b"QUJDREVG\\/0hJ" * 30 + b'"}', True),
            "leerzeilen.txt": ((b"QUJDREVGR0hJSktMTU5P" * 3 + b"\r\n\r\n") * 6, True),
            "nur-cr.txt": ((b"QUJDREVGR0hJSktMTU5P" * 3 + b"\r") * 6, True),
            "kommentar.js": ((b"// " + b"QUJDREVGR0hJSktMTU5P" * 3 + b"\n") * 6, True),
            "zitat.md": ((b"> " + b"QUJDREVGR0hJSktMTU5P" * 3 + b"\n") * 6, True),
            "bytes.py": ((b'    b"' + b"QUJDREVGR0hJSktMTU5P" * 3 + b'"\n') * 6, True),
            "vier-zeilen.txt": ((b"QUJDREVGR0hJSktMTU5P" * 3 + b"\n") * 4 + b"Text\n", False),
            "hex.rtf": (b"{\\pict 89504e470d0a1a0a" + b"0123456789abcdef" * 20 + b"}", True),
            "kleines-symbol.css": (b"url(data:image/gif;base64,R0lGODlhAQABAAAAACw=)", False),
            "package-lock.json": (("".join(f'"integrity": "sha512-{"Ab1+" * 21}Ab=="\n' for _ in range(9))).encode(), False),
            "requirements.lock": (("    --hash=sha256:" + "0123456789abcdef" * 4 + " \\\n").encode() * 9, False),
            "trennlinie.md": (b"-" * 400 + b"\n" + b"=" * 400, False),
            "zeichnung.svg": (b"<svg><path d='M0 0'/></svg>", False),
            "text.md": ("Gr\u00fc\u00dfe".encode(), False),
        }
        for name, (content, blocked) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                tree = root / "tree"
                tree.mkdir()
                (tree / name).write_bytes(content)
                (root / "muster.txt").write_text("test-private-reference\n", encoding="utf-8")
                (root / "leer.txt").write_text("", encoding="utf-8")
                command = [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(tree), "--patterns", str(root / "muster.txt"),
                    "--binaries", str(root / "leer.txt"),
                ]
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, int(blocked), result.stderr)
                (root / "leer.txt").write_text("kaputte Zeile\n", encoding="utf-8")
                self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)

    def test_binary_check_stays_fast_on_long_separator_lines(self):
        """Lange Zeilen aus "+" oder "/" liessen die Suche nach umbrochenen Bloecken frueher haengen."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tree = root / "tree"
            tree.mkdir()
            for name, sign in {"plus.txt": b"+", "schraegstrich.txt": b"/", "gemischt.txt": b"+/"}.items():
                (tree / name).write_bytes((sign * 200 + b"\n") * 4 + b"Text!\n")
            (root / "muster.txt").write_text("test-private-reference\n", encoding="utf-8")
            (root / "leer.txt").write_text("", encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(tree), "--patterns", str(root / "muster.txt"),
                    "--binaries", str(root / "leer.txt"),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_scan_changed_type_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _, patterns, git = _export_fixture(Path(tmp))
            path = repo / "link.txt"
            path.write_text("public.txt", encoding="utf-8")
            git("add", ".")
            # Symlink nur im Index anlegen, auch ohne Symlink-Recht.
            blob = subprocess.check_output(
                ["git", "-C", str(repo), "hash-object", "-w", path.name], text=True,
            ).strip()
            git("update-index", "--cacheinfo", f"120000,{blob},{path.name}")
            git("commit", "-m", "basis")
            path.write_text("test-private-reference\n", encoding="utf-8")
            git("update-index", "--force-remove", path.name)
            git("add", path.name)
            (repo / "private-dir" / "data.txt").unlink()
            git("mv", "public.txt", "renamed.txt")
            cmd = [sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo), "--patterns", str(patterns), "--changed", "HEAD"]
            hit = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(hit.returncode, 1, hit.stderr)
            self.assertIn('Privater Bezug: "link.txt":1', hit.stderr)

            path.write_text("example.org\n", encoding="utf-8")
            clean = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertIn("2 Dateien geprueft", clean.stdout)

    def test_public_scan_changed_file_to_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _, patterns, git = _export_fixture(Path(tmp))
            git("config", "core.symlinks", "true")
            git("add", ".")
            git("commit", "-m", "basis")
            path = repo / "public.txt"
            path.unlink()
            try:
                path.symlink_to("README.md")
            except OSError as exc:
                self.skipTest(f"Symlink nicht möglich: {exc}")
            result = subprocess.run(
                [sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo), "--patterns", str(patterns), "--changed", "HEAD"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("Export-Scan fehlgeschlagen", result.stderr)

    def test_public_scan_changed_and_files_from_respect_excludes(self):
        """TW-590: ci_public_scan.py prüft gezielt geänderte Dateien mit derselben Ausschlussliste."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, patterns, git = _export_fixture(root)
            exclude = scripts / "public-exclude.txt"
            # Unveränderte Datei mit Treffer darf bei Prüfung geänderter Dateien nicht stören
            (repo / "legacy.txt").write_text("test-private-reference\n", encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "basis")
            git("branch", "basis")

            # Änderung nur in ausgeschlossener Datei -> 0 zu prüfende Dateien = bestanden
            (repo / "private-dir" / "data.txt").write_text("test-private-reference\nneu\n", encoding="utf-8")
            (repo / "docs" / "ui-audit").mkdir(parents=True, exist_ok=True)
            (repo / "docs" / "ui-audit" / "note.txt").write_text("test-private-reference\n", encoding="utf-8")
            clean = subprocess.run(
                [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo),
                    "--patterns", str(patterns), "--exclude", str(exclude), "--changed", "basis",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertIn("0 Dateien geprueft", clean.stdout)

            # Neue, nicht ausgeschlossene Testdatei mit gesperrtem Wort -> Fund mit Datei:Zeile, ohne Muster/Text
            (repo / "tests_new.py").write_text("user = 'po-test'\nbad = 'TEST-PRIVATE-REFERENCE'\n", encoding="utf-8")
            hit = subprocess.run(
                [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo),
                    "--patterns", str(patterns), "--exclude", str(exclude), "--changed", "basis",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(hit.returncode, 1)
            self.assertIn('Privater Bezug: "tests_new.py":2', hit.stderr)
            self.assertNotIn("legacy.txt", hit.stderr)
            self.assertNotIn("private-dir", hit.stderr)
            self.assertNotIn("TEST-PRIVATE-REFERENCE", hit.stderr)
            self.assertNotIn("test-private-reference", hit.stderr)

            # Gleiche Prüfung über --files-from + --null (Worker-Aufruf)
            listing = root / "files.nul"
            listing.write_text("tests_new.py\0private-dir/data.txt\0", encoding="utf-8")
            from_list = subprocess.run(
                [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo),
                    "--patterns", str(patterns), "--exclude", str(exclude),
                    "--files-from", str(listing), "--null",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(from_list.returncode, 1)
            self.assertIn('Privater Bezug: "tests_new.py":2', from_list.stderr)
            self.assertNotIn("private-dir", from_list.stderr)

            # Pfadausbruch wird abgelehnt
            escape = subprocess.run(
                [
                    sys.executable, str(PUBLIC_SCAN_SCRIPT), str(repo),
                    "--patterns", str(patterns), "--file", "../escape.txt",
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(escape.returncode, 2)

    @needs_real_npm
    def test_export_always_excludes_ui_audit_screenshots(self):
        """TW-512: docs/ui-audit/ fehlt im Export, auch ohne Eintrag in der Ausschlussliste.

        Der Text-Scan erkennt Inhalte in Bildern nicht, deshalb schließt das Exportskript den Ordner fest aus.
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, _patterns, git = _export_fixture(root)
            audit = repo / "docs" / "ui-audit"
            (audit / "screenshots").mkdir(parents=True)
            (audit / "BERICHT.md").write_text("# UI-Prüfung\n", encoding="utf-8")
            (audit / "screenshots" / "tasks-375.jpg").write_bytes(b"\xff\xd8bild")
            (repo / "docs" / "ui-audit-hinweis.md").write_text("bleibt öffentlich\n", encoding="utf-8")
            git("add", ".")
            git("commit", "-m", "ui audit")
            export = root / "export"
            result = subprocess.run(
                ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), "--no-archive", str(export)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((export / "docs" / "ui-audit").exists())
            self.assertTrue((export / "docs" / "ui-audit-hinweis.md").is_file())
            self.assertTrue((export / "public.txt").is_file())
        exclusions = (REPO_ROOT / "scripts" / "public-exclude.txt")
        if exclusions.exists():
            self.assertIn("docs/ui-audit", exclusions.read_text(encoding="utf-8").splitlines())

    @needs_real_npm
    def test_export_checks_roadmap_age(self):
        """TW-510: Veraltete Roadmap bricht den Export ab; mit Schalter nur Warnung."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, _patterns, git = _export_fixture(root, roadmap_date="2026-11-01")

            def commit(message, when):
                env = {**os.environ, "GIT_AUTHOR_DATE": f"{when}T12:00:00", "GIT_COMMITTER_DATE": f"{when}T12:00:00"}
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(repo), "commit", "-qm", message], check=True, capture_output=True, env=env)

            def export(name, *args):
                return subprocess.run(
                    ["bash", str(scripts / PUBLIC_EXPORT_SCRIPT.name), "--no-archive", *args, str(root / name)],
                    capture_output=True, text=True,
                )

            commit("roadmap", "2026-11-05")
            fresh = export("fresh")
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            self.assertIn("Roadmap-Stand 2026-11-01", fresh.stdout)

            # Release-Tag nach dem Stand-Datum: Roadmap gilt als veraltet
            (repo / "public.txt").write_text("example.org\nmehr\n", encoding="utf-8")
            commit("release", "2026-11-20")
            subprocess.run(["git", "-C", str(repo), "tag", "v1.0.0"], check=True, capture_output=True)
            (repo / "public.txt").write_text("example.org\nnoch mehr\n", encoding="utf-8")
            commit("after release", "2026-11-21")
            stale = export("stale")
            self.assertEqual(stale.returncode, 1)
            self.assertIn("Roadmap veraltet", stale.stderr)
            self.assertIn("v1.0.0", stale.stderr)
            self.assertIn("--roadmap-veraltet-ok", stale.stderr)
            self.assertFalse((root / "stale" / "public.txt").exists())
            # Andere Tags (z. B. Entwurfs-Releases) zählen nicht
            subprocess.run(["git", "-C", str(repo), "tag", "-d", "v1.0.0"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "tag", "DRAFT-9"], check=True, capture_output=True)
            self.assertEqual(export("draft-tag").returncode, 0)
            subprocess.run(["git", "-C", str(repo), "tag", "v1.0.0", "HEAD~1"], check=True, capture_output=True)

            allowed = export("allowed", "--roadmap-veraltet-ok")
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertIn("Warnung", allowed.stderr)
            self.assertIn("Roadmap veraltet", allowed.stderr)

            # Aktualisiertes Stand-Datum beendet die Sperre
            (repo / "docs" / "roadmap.md").write_text("# Roadmap\n\n**Last updated:** 2026-11-21\n", encoding="utf-8")
            (repo / "docs" / "roadmap.de.md").write_text("# Roadmap\n\n**Stand:** 2026-11-21\n", encoding="utf-8")
            commit("roadmap update", "2026-11-22")
            self.assertEqual(export("updated").returncode, 0)

            # Älter als 60 Tage gegenüber dem Export-Stand
            (repo / "public.txt").write_text("example.org\nspäter\n", encoding="utf-8")
            commit("much later", "2027-01-25")
            old = export("old")
            self.assertEqual(old.returncode, 1)
            self.assertIn("älter als 60 Tage", old.stderr)

            # Unterschiedliche Stände der Sprachfassungen und fehlendes Datum
            (repo / "docs" / "roadmap.md").write_text("# Roadmap\n\n**Last updated:** 2027-01-25\n", encoding="utf-8")
            commit("only english", "2027-01-25")
            mismatch = export("mismatch")
            self.assertEqual(mismatch.returncode, 1)
            self.assertIn("roadmap.de.md", mismatch.stderr)
            (repo / "docs" / "roadmap.de.md").write_text("# Roadmap ohne Datum\n", encoding="utf-8")
            commit("no date", "2027-01-25")
            missing = export("missing")
            self.assertEqual(missing.returncode, 1)
            self.assertIn("Stand-Datum", missing.stderr)

    @needs_real_npm
    def test_export_preserves_git_executable_modes_in_tree_and_archive(self):
        """TW-564 (B2): Export übernimmt Modus 100755 aus Git in Exportbaum und Archiv, auch bei strenger umask."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, scripts, _patterns, git = _export_fixture(root)
            demo = scripts / "demo-check.sh"
            demo.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
            os.chmod(demo, 0o755)
            changing = scripts / "mode-change.sh"
            changing.write_text("#!/usr/bin/env bash\necho v1\n", encoding="utf-8")
            os.chmod(changing, 0o644)
            git("add", ".")
            git("commit", "-m", "v1 modes")

            os.chmod(changing, 0o755)
            git("add", "scripts/mode-change.sh")
            git("commit", "-m", "v2 mode 100755")
            # Simuliert eine Umgebung, in der git archive / tar ohne explizite Modusübernahme +x entfernt.
            git("config", "tar.umask", "0177")

            export_head = root / "export-head"
            result = subprocess.run(
                ["bash", "-c", 'umask 0077 && exec bash "$1" "$2"', "_", str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(export_head)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stat.S_IMODE((export_head / "scripts/demo-check.sh").stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((export_head / "scripts/mode-change.sh").stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((export_head / "public.txt").stat().st_mode), 0o644)

            with tarfile.open(root / "export-head.tar.gz") as bundle:
                modes = {m.name: m.mode & 0o777 for m in bundle.getmembers()}
            self.assertEqual(modes["./scripts/demo-check.sh"], 0o755)
            self.assertEqual(modes["./scripts/mode-change.sh"], 0o755)
            self.assertEqual(modes["./public.txt"], 0o644)

            # --ref HEAD~1 nutzt die Git-Modi des angegebenen Commits (dort war mode-change.sh noch 100644).
            export_prev = root / "export-prev"
            prev = subprocess.run(
                [
                    "bash", "-c", 'umask 0077 && exec bash "$1" --ref HEAD~1 "$2"', "_",
                    str(scripts / PUBLIC_EXPORT_SCRIPT.name), str(export_prev),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(prev.returncode, 0, prev.stderr)
            self.assertEqual(stat.S_IMODE((export_prev / "scripts/demo-check.sh").stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((export_prev / "scripts/mode-change.sh").stat().st_mode), 0o644)
            with tarfile.open(root / "export-prev.tar.gz") as bundle:
                prev_modes = {m.name: m.mode & 0o777 for m in bundle.getmembers()}
            self.assertEqual(prev_modes["./scripts/demo-check.sh"], 0o755)
            self.assertEqual(prev_modes["./scripts/mode-change.sh"], 0o644)

    def test_shebang_scripts_in_export_are_executable(self):
        """TW-564 (B2): Alle exportierten Skripte mit Shebang (#!) tragen Ausführungsrechte."""
        exclude_file = REPO_ROOT / "scripts" / "public-exclude.txt"
        excludes = ["docs/ui-audit"]
        if exclude_file.is_file():
            for raw in exclude_file.read_text(encoding="utf-8").splitlines():
                entry = raw.strip()
                if entry and not entry.startswith("#"):
                    excludes.append(entry.rstrip("/"))

        def is_excluded(rel: str) -> bool:
            return any(rel == ex or rel.startswith(f"{ex}/") for ex in excludes)

        if (REPO_ROOT / ".git").exists():
            raw = subprocess.check_output(["git", "-C", str(REPO_ROOT), "ls-files", "-z"])
            rel_paths = [p.decode("utf-8") for p in raw.split(b"\0") if p]
        else:
            rel_paths = []
            for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
                dirnames[:] = [d for d in dirnames if d not in {".git", "node_modules", "dist", "__pycache__", ".venv"}]
                for filename in filenames:
                    rel_paths.append(Path(dirpath, filename).relative_to(REPO_ROOT).as_posix())

        shebang_files = []
        not_executable = []
        for rel in sorted(rel_paths):
            if is_excluded(rel):
                continue
            path = REPO_ROOT / rel
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as fh:
                if fh.read(2) != b"#!":
                    continue
            shebang_files.append(rel)
            if not (stat.S_IMODE(path.stat().st_mode) & 0o100):
                not_executable.append(rel)

        self.assertIn("scripts/install-worker-python.sh", shebang_files)
        self.assertEqual(
            not_executable,
            [],
            f"Exportierte Skripte mit Shebang ohne Ausführungsrecht: {', '.join(not_executable)}",
        )

    @needs_real_npm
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

    @needs_real_npm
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
            rc, self.cli_out, self.cli_err = _main_captured(self.mod, [
                "--npm-audit", str(npm_path),
                "--pip-audit", str(pip_path),
                "--exceptions", str(exc_path),
                "--no-osv",
                "--today", today,
            ])
            return rc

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
        self.assertIn("- [npm] leaf-vuln (<2.0.0) [HIGH] GHSA-aaaa-bbbb-cccc", self.cli_err)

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
        self.assertIn("[AUSNAHME] [npm] leaf-vuln (HIGH, GHSA-aaaa-bbbb-cccc", self.cli_out)
        self.assertNotIn("leaf-vuln", self.cli_err)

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
        self.assertIn("- [npm] leaf-vuln", self.cli_err)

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
        self.assertIn("- [pip] My_Package (1.2.3) [HIGH] PYSEC-2026-42", self.cli_err)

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
        self.assertIn("[AUSNAHME] [pip] My_Package (HIGH, PYSEC-2026-42", self.cli_out)

        # Nach Ablaufdatum greift die Ausnahme nicht mehr: Abbruch (1)
        self.assertEqual(self._run_cli(_clean_npm_report(), pip_high, exc_by_cve, today="2027-01-01"), 1)
        self.assertIn("- [pip] My_Package", self.cli_err)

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

    def test_reviewed_license_counts_only_for_exact_package_without_own_license(self):
        reviewed = {"pkg:npm/alt@1.0.0": "MIT", "pkg:npm/copyleft@1.0.0": "MIT", "pkg:npm/weg@1.0.0": "GPL-3.0-only"}
        components = [
            dict(_component(name, version, own), purl=f"pkg:npm/{name}@{version}")
            for name, version, own in (
                ("alt", "1.0.0", None), ("alt", "1.0.1", None), ("fremd", "1.0.0", None),
                ("copyleft", "1.0.0", "GPL-3.0-only"), ("weg", "1.0.0", None),
            )
        ]
        with tempfile.TemporaryDirectory() as tmp:
            sbom = _write_json(Path(tmp) / "fe.cdx.json", _cdx(*components, dict(components[0], purl="pkg:pypi/alt@1.0.0")))
            summary = self.mod.summarize_sboms([sbom], allowed_licenses=self.ALLOWLIST, reviewed_licenses=reviewed)
        self.assertEqual(
            [(c["purl"], c["license"], c["license_issue"]) for c in summary.components],
            [("pkg:npm/alt@1.0.0", "MIT", False), ("pkg:npm/alt@1.0.1", "", True), ("pkg:npm/fremd@1.0.0", "", True),
             ("pkg:npm/copyleft@1.0.0", "GPL-3.0-only", True), ("pkg:npm/weg@1.0.0", "GPL-3.0-only", True),
             ("pkg:pypi/alt@1.0.0", "", True)],
        )
        self.assertEqual(summary.license_issues, 5)

    def test_reviewed_section_of_the_allowlist_is_checked(self):
        good = {"purl": "pkg:npm/alt@1.0.0", "license": "MIT", "decision": "docs/x.md"}
        with tempfile.TemporaryDirectory() as tmp:
            def load(*entries):
                return self.mod.load_reviewed_licenses(
                    _write_json(Path(tmp) / "liste.json", {"licenses": ["MIT"], "reviewed": list(entries)}))

            self.assertEqual(load(good), {"pkg:npm/alt@1.0.0": "MIT"})
            self.assertEqual(load(), {})
            for bad in ({**good, "purl": "pkg:npm/alt"}, {**good, "license": "GPL-3.0-only"}, {**good, "decision": " "}, "alt"):
                with self.subTest(bad), self.assertRaises(self.mod.AuditConfigError):
                    load(bad)

    def test_reviewed_packages_of_the_repo_have_a_documented_decision(self):
        reviewed = self.mod.load_reviewed_licenses(REPO_ROOT / ".forgejo" / "license-allowlist.json")
        self.assertEqual(reviewed, {"pkg:npm/fuzzy@0.1.3": "MIT", "pkg:npm/khroma@2.1.0": "MIT"})
        decisions = (REPO_ROOT / "scripts" / "third-party-license-decisions.md").read_text(encoding="utf-8")
        for purl, license_value in reviewed.items():
            name, version = purl.removeprefix("pkg:npm/").rsplit("@", 1)
            self.assertIn(f"| {name} {version} | Verwenden ({license_value})", decisions)

    def test_summary_lists_components_with_license_verdict(self):
        """TW-470: Die Komponentenliste geht mit Lizenzbewertung an KIKokon."""
        with tempfile.TemporaryDirectory() as tmp:
            scoped = dict(_component("node", "22.0.0", "MIT"), group="@types", purl="pkg:npm/%40types/node@22.0.0")
            sbom = _write_json(Path(tmp) / "fe.cdx.json", _cdx(scoped, _component("copyleft", "1.0.0", "GPL-3.0-only")))
            summary = self.mod.summarize_sboms([sbom], allowed_licenses=self.ALLOWLIST)
        self.assertEqual(summary.components, [
            {"name": "@types/node", "version": "22.0.0", "type": "library", "license": "MIT",
             "purl": "pkg:npm/%40types/node@22.0.0", "license_issue": False},
            {"name": "copyleft", "version": "1.0.0", "type": "library", "license": "GPL-3.0-only",
             "purl": "", "license_issue": True},
        ])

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
                rc, _, _ = _main_captured(self.mod, argv)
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
                rc, _, _ = _main_captured(self.mod, argv)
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


@skipUnless(AUDIT_SCRIPT.exists(), "scripts/ci_security_audit.py nicht vorhanden")
class ReportToKikokonTests(SimpleTestCase):
    """TW-504: Alle Funde melden, Ausnahmen als DISMISSED, Aufloesen nur auf Wunsch, Fehler sichtbar."""

    def setUp(self):
        self.mod = _load_audit_module()

    def _finding(self, pkg, severity, cve, *, eco="pip", patched=""):
        return self.mod.AuditFinding(
            ecosystem=eco, package=pkg, severity=severity, ids=(cve,),
            vulnerable_version="1.0.0", patched_version=patched, summary=f"{pkg} issue",
        )

    def _evaluation(self):
        pillow = self._finding("pillow", "MEDIUM", "CVE-2026-137940")
        low = self._finding("minor", "LOW", "GHSA-aaaa-bbbb-cccc", eco="npm", patched="1.0.1")
        high = self._finding("urllib3", "HIGH", "CVE-2026-4242", patched="2.2.2")
        excepted = self._finding("lodash", "CRITICAL", "GHSA-dddd-eeee-ffff", eco="npm")
        exc = self.mod.AuditException(
            id="GHSA-dddd-eeee-ffff", ecosystem="npm", reason="Nur Build-Zeit", ticket="TW-1",
        )
        return self.mod.evaluate_findings([pillow, low, high, high, excepted], [exc])

    def _report(self, evaluation, *, fail_urls=(), responses=None, resolve_missing=False):
        from unittest import mock

        sent: list[tuple[str, dict]] = []

        def fake_urlopen(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            sent.append((req.full_url, body))
            if req.full_url in fail_urls:
                raise self.mod.urllib.error.URLError("connection refused")
            resp = mock.MagicMock()
            payload = (responses or {}).get(body.get("package_name"), {"status": body.get("status", "OPEN")})
            resp.read.return_value = json.dumps(payload).encode("utf-8")
            return resp

        out = io.StringIO()
        with mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=fake_urlopen), redirect_stdout(out):
            failures = self.mod.report_to_kikokon(
                evaluation,
                sbom_summary=self.mod.SbomSummary(10, 0, [], []),
                webhook_secret="s3cret",
                commit_sha="abc",
                resolve_missing=resolve_missing,
            )
        return failures, sent, out.getvalue()

    def test_reports_all_levels_and_exceptions_as_dismissed(self):
        failures, sent, _ = self._report(self._evaluation())
        self.assertEqual(failures, 0)
        alerts = {b["package_name"]: b for url, b in sent if url == self.mod.ALERT_INGEST_API}
        self.assertEqual(set(alerts), {"pillow", "minor", "urllib3", "lodash"})  # urllib3 dedupliziert
        self.assertEqual(sum(1 for url, b in sent if b.get("package_name") == "urllib3"), 1)
        self.assertTrue(alerts["urllib3"]["auto_create_task"])
        self.assertFalse(alerts["pillow"]["auto_create_task"])
        self.assertEqual(alerts["pillow"]["patched_version"], "")
        self.assertEqual(alerts["pillow"]["status"], "OPEN")
        self.assertFalse(alerts["minor"]["auto_create_task"])
        self.assertEqual(alerts["lodash"]["status"], "DISMISSED")
        self.assertFalse(alerts["lodash"]["auto_create_task"])
        self.assertIn("Nur Build-Zeit", alerts["lodash"]["dismiss_reason"])
        self.assertTrue(all(b["source"] == "CI_AUDIT" for b in alerts.values()))
        self.assertFalse(any(url.endswith("/resolve-missing") for url, _ in sent))

    def test_sbom_counts_match_open_cve_entries(self):
        # Manuell ignorierter Eintrag (Antwort DISMISSED) zaehlt nicht als offen.
        _, sent, _ = self._report(self._evaluation(), responses={"minor": {"status": "DISMISSED"}})
        sbom = next(b for url, b in sent if url == self.mod.SBOM_API)
        self.assertEqual(
            (sbom["vuln_critical"], sbom["vuln_high"], sbom["vuln_medium"], sbom["vuln_low"]),
            (0, 1, 1, 0),
        )

    def test_sbom_report_sends_components_with_open_cves(self):
        """TW-470: Offene CVEs haengen an der passenden Komponente; ignorierte/ausgenommene nicht."""
        from unittest import mock

        sent: list[tuple[str, dict]] = []

        def fake_urlopen(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            sent.append((req.full_url, body))
            resp = mock.MagicMock()
            status = "DISMISSED" if body.get("package_name") == "minor" else body.get("status", "OPEN")
            resp.read.return_value = json.dumps({"status": status}).encode("utf-8")
            return resp

        components = [
            {"name": "urllib3", "version": "1.0.0", "type": "library", "license": "MIT", "purl": "", "license_issue": False},
            {"name": "lodash", "version": "1.0.0", "type": "library", "license": "MIT", "purl": "", "license_issue": False},
            {"name": "minor", "version": "1.0.0", "type": "library", "license": "MIT", "purl": "", "license_issue": False},
        ]
        summary = self.mod.SbomSummary(3, 0, [], [], components)
        with mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=fake_urlopen), redirect_stdout(io.StringIO()):
            self.mod.report_to_kikokon(self._evaluation(), sbom_summary=summary, webhook_secret="s", commit_sha="abc")
        sbom = next(b for url, b in sent if url == self.mod.SBOM_API)
        by_name = {c["name"]: c for c in sbom["components"]}
        self.assertEqual(by_name["urllib3"]["vulnerabilities"], [{"id": "CVE-2026-4242", "severity": "HIGH"}])
        self.assertEqual(by_name["lodash"]["vulnerabilities"], [])  # Ausnahme
        self.assertEqual(by_name["minor"]["vulnerabilities"], [])  # manuell ignoriert
        # pillow steht nicht in der SBOM: eigener Eintrag, damit kein offener Fund verloren geht
        self.assertEqual(by_name["pillow"]["vulnerabilities"], [{"id": "CVE-2026-137940", "severity": "MEDIUM"}])
        self.assertEqual(components[0].get("vulnerabilities"), None)  # Eingabe bleibt unveraendert

    def test_resolve_missing_sends_all_current_findings(self):
        _, sent, _ = self._report(self._evaluation(), resolve_missing=True)
        resolve = [b for url, b in sent if url == f"{self.mod.ALERTS_API}/resolve-missing"]
        self.assertEqual(len(resolve), 1)
        self.assertEqual(resolve[0]["source"], "CI_AUDIT")
        self.assertEqual(
            {k["package_name"] for k in resolve[0]["active"]},
            {"pillow", "minor", "urllib3", "lodash"},
        )

    def test_failed_posts_are_warnings_with_count_and_do_not_change_exit_code(self):
        failures, _, out = self._report(
            self._evaluation(), fail_urls={self.mod.ALERT_INGEST_API, self.mod.SBOM_API}, resolve_missing=True,
        )
        self.assertEqual(failures, 5)  # 4 CVE-Meldungen + SBOM
        self.assertIn("::warning::CVE-Meldung an KIKokon fehlgeschlagen (pillow", out)
        self.assertIn("::warning::5 Meldung(en) an KIKokon fehlgeschlagen", out)
        # Ausgang des Audits bleibt unberuehrt
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            argv = [
                "--npm-audit", str(_write_json(base / "npm.json", _clean_npm_report())),
                "--pip-audit", str(_write_json(base / "pip.json", _clean_pip_report())),
                "--exceptions", str(_write_json(base / "exc.json", {"exceptions": []})),
                "--no-osv", "--today", "2026-12-20", "--report", "--resolve-missing",
                "--license-allowlist", str(_write_json(base / "allow.json", {"licenses": ["MIT"]})),
                "--sbom-frontend", str(_write_json(base / "fe.cdx.json", _cdx(_component("a", "1.0.0", "MIT")))),
            ]
            with mock.patch.object(
                self.mod.urllib.request, "urlopen", side_effect=self.mod.urllib.error.URLError("down"),
            ):
                rc, out, _ = _main_captured(self.mod, argv)
        self.assertEqual(rc, 0)
        self.assertIn("::warning::Aufloesen nicht mehr auftretender CVE-Eintraege fehlgeschlagen", out)
        self.assertIn("::warning::SBOM-Kennzahlen an KIKokon fehlgeschlagen", out)
        self.assertIn("::warning::2 Meldung(en) an KIKokon fehlgeschlagen", out)
