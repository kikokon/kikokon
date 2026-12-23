"""Tests für [TW-488] Beitragsregeln und sichere CI für Fremd-PRs.

Deckt ab:
- GitHub-Workflow `.github/workflows/pr-check.yml`: nur `pull_request`, nur GitHub-gehostete Runner,
  nur Leserechte, keine Secrets, Actions per Commit-SHA, DCO-Job.
- Forgejo-Workflow: PR-Jobs laufen nie für Forks.
- DCO-Prüfskript `scripts/ci_dco_check.py` an einem echten Git-Repository.
- Forgejo-Webhook ignoriert PRs aus Forks.
- Beitragsdateien liegen vor und sind im README verlinkt.
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from django.test import SimpleTestCase, TestCase
from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[3]
PR_CHECK = REPO_ROOT / ".github" / "workflows" / "pr-check.yml"
FORGEJO_CI = REPO_ROOT / ".forgejo" / "workflows" / "ci-cd.yml"
DCO_SCRIPT = REPO_ROOT / "scripts" / "ci_dco_check.py"
FORK_GUARD = "github.event.pull_request.head.repo.full_name == github.repository"


def _load_dco():
    spec = importlib.util.spec_from_file_location("ci_dco_check_test", DCO_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class GitHubPrWorkflowTests(SimpleTestCase):
    def setUp(self):
        self.text = PR_CHECK.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)

    def test_only_pull_request_trigger_with_read_permissions(self):
        self.assertEqual(set(self.workflow[True]), {"pull_request"})
        self.assertNotRegex(self.text, r"(?m)^\s*pull_request_target\s*:")
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for name, job in self.workflow["jobs"].items():
            self.assertNotIn("permissions", job, name)

    def test_no_secrets_and_only_github_hosted_runners(self):
        code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("secrets.", code)
        self.assertNotRegex(code.lower(), r"\b192\.168\.|self-hosted|imac|webhook|curl|wget")
        for name, job in self.workflow["jobs"].items():
            self.assertEqual(job["runs-on"], "ubuntu-latest", name)

    def test_actions_are_github_actions_pinned_by_sha_without_credentials(self):
        steps = [step for job in self.workflow["jobs"].values() for step in job["steps"]]
        uses = [step for step in steps if "uses" in step]
        self.assertTrue(uses)
        for step in uses:
            self.assertRegex(step["uses"], r"^actions/[a-z-]+@[0-9a-f]{40}$")
            self.assertIs(step.get("with", {}).get("persist-credentials"), False)

    def test_runs_dco_backend_and_frontend_checks(self):
        jobs = self.workflow["jobs"]
        dco_run = "\n".join(str(step.get("run", "")) for step in jobs["dco"]["steps"])
        self.assertIn("scripts/ci_dco_check.py", dco_run)
        self.assertEqual(jobs["dco"]["steps"][0]["with"]["fetch-depth"], 0)
        dco_env = jobs["dco"]["steps"][1]["env"]
        self.assertEqual(dco_env["BASE_SHA"], "${{ github.event.pull_request.base.sha }}")
        self.assertNotIn("${{", dco_run)  # Kontextwerte nur über env, nie direkt im Shell-Code
        backend = "\n".join(str(step.get("run", "")) for step in jobs["backend-tests"]["steps"])
        self.assertIn("manage.py check", backend)
        self.assertIn("manage.py test", backend)
        self.assertIn("--require-hashes", backend)
        frontend = "\n".join(str(step.get("run", "")) for step in jobs["frontend-tests"]["steps"])
        self.assertIn("npm run lint", frontend)
        self.assertIn("npm run verify", frontend)


class ForgejoForkGuardTests(SimpleTestCase):
    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_pull_request_jobs_skip_forks(self):
        workflow = yaml.safe_load(FORGEJO_CI.read_text(encoding="utf-8"))
        self.assertIn("pull_request", workflow[True])
        guarded = set()
        for name, job in workflow["jobs"].items():
            condition = str(job.get("if", ""))
            if FORK_GUARD in condition and "!github.event.pull_request ||" in condition:
                guarded.add(name)
                continue
            # Alle übrigen Jobs laufen nur für push/workflow_dispatch, also nie für Pull-Requests
            self.assertIn("github.event_name == 'push'", condition, name)
            self.assertNotIn("pull_request", condition, name)
            self.assertNotIn("!=", condition, name)
        self.assertEqual(guarded, {"backend-tests", "frontend-tests", "security-audit"})


class DcoCheckTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load_dco()
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Erika Muster")
        self._git("config", "user.email", "erika@example.org")
        self._commit("init")
        self.base = self._git("rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def _git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True, env=env
        ).stdout.strip()

    def _commit(self, message, *extra):
        Path(self.repo, "f.txt").write_text(message, encoding="utf-8")
        self._git("add", "f.txt")
        self._git("commit", "-m", message, *extra)

    def test_signed_commits_pass(self):
        self._commit("feat: eins", "-s")
        self._commit("fix: zwei\n\nSigned-off-by: Erika Muster <ERIKA@example.org>")
        self.assertEqual(self.mod.check(self.base, self._git("rev-parse", "HEAD"), cwd=self.repo), [])

    def test_missing_or_foreign_signoff_is_reported(self):
        self._commit("feat: ohne")
        self._commit("fix: fremd\n\nSigned-off-by: Max Muster <max@example.org>")
        self._commit("docs: ok", "-s")
        errors = self.mod.check(self.base, self._git("rev-parse", "HEAD"), cwd=self.repo)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("erika@example.org" in error for error in errors))
        self.assertIn("feat: ohne", errors[0] + errors[1])

    def test_merge_commits_are_exempt(self):
        self._git("switch", "-c", "feature")
        self._commit("feat: signiert", "-s")
        self._git("switch", "main")
        Path(self.repo, "g.txt").write_text("g", encoding="utf-8")
        self._git("add", "g.txt")
        self._git("commit", "-s", "-m", "chore: main")
        self._git("merge", "--no-ff", "--no-edit", "feature")
        self.assertEqual(self.mod.check(self.base, self._git("rev-parse", "HEAD"), cwd=self.repo), [])

    def test_cli_rejects_invalid_arguments_and_reports_annotations(self):
        self.assertEqual(self.mod.main(["main", "HEAD"]), 2)
        self._commit("feat: ohne")
        summary = Path(self.repo, "summary.md")
        result = subprocess.run(
            [sys.executable, str(DCO_SCRIPT), self.base, self._git("rev-parse", "HEAD")],
            cwd=self.repo, capture_output=True, text=True,
            env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("::error title=DCO-Sign-off fehlt::", result.stdout)
        self.assertIn("developercertificate.org", summary.read_text(encoding="utf-8"))


class ForkWebhookTests(TestCase):
    def test_fork_pull_request_does_not_touch_task(self):
        from apps.cicd.services_forgejo import process_forgejo_webhook
        from apps.tasks.models import Task

        task = Task.objects.create(title="Fremd", status="IN_PROGRESS", task_number=4880)
        pr = {
            "number": 7, "html_url": "https://git.example.org/team/app/pulls/7", "merged": True,
            "title": "Fix", "body": f"KIKokon Task-ID: {task.id}",
            "head": {"ref": "main", "repo": {"full_name": "fremd/app", "fork": True}},
            "base": {"ref": "main", "repo": {"full_name": "team/app"}},
        }
        for action in ("opened", "closed"):
            result = process_forgejo_webhook("pull_request", {"action": action, "pull_request": pr})
            self.assertFalse(result["handled"])
            self.assertIn("Fork", result["reason"])
        task.refresh_from_db()
        self.assertEqual(task.status, "IN_PROGRESS")
        self.assertFalse(task.forgejo_pr_merged)
        self.assertFalse(task.forgejo_pr_url)

    def test_branch_in_same_repository_is_still_processed(self):
        from apps.cicd.services_forgejo import process_forgejo_webhook
        from apps.tasks.models import Task

        task = Task.objects.create(title="Eigen", status="IN_PROGRESS", task_number=4881)
        pr = {
            "number": 8, "html_url": "https://git.example.org/team/app/pulls/8", "title": "x",
            "body": f"KIKokon Task-ID: {task.id}",
            "head": {"ref": "ai/tw-4881", "repo": {"full_name": "Team/App", "fork": False}},
            "base": {"ref": "main", "repo": {"full_name": "team/app"}},
        }
        result = process_forgejo_webhook("pull_request", {"action": "opened", "pull_request": pr})
        self.assertTrue(result["handled"], result)
        task.refresh_from_db()
        self.assertEqual(task.status, "REVIEW")


class ContributionFilesTests(SimpleTestCase):
    FILES = (
        "CONTRIBUTING.md", "SECURITY.md", ".github/CODEOWNERS", ".github/FUNDING.yml",
        ".github/pull_request_template.md", ".github/ISSUE_TEMPLATE/fehler.yml",
        ".github/ISSUE_TEMPLATE/wunsch.yml", ".github/ISSUE_TEMPLATE/config.yml",
        "docs/BEITRAEGE_UEBERNEHMEN.md", "docs/CONTRIBUTING-manuell.md",
    )

    def test_files_exist_and_yaml_is_valid(self):
        for name in self.FILES:
            path = REPO_ROOT / name
            self.assertTrue(path.is_file(), name)
            if path.suffix == ".yml":
                yaml.safe_load(path.read_text(encoding="utf-8"))

    def test_readme_links_and_contents(self):
        # TW-499: README.md ist englisch, README.de.md die deutsche Fassung; beide verlinken die Beitragsdateien.
        for name, support in (("README.md", "## Support KIKokon"), ("README.de.md", "## KIKokon unterstützen")):
            readme = (REPO_ROOT / name).read_text(encoding="utf-8")
            for target in ("CONTRIBUTING.md", "SECURITY.md", ".github/ISSUE_TEMPLATE/",
                           ".github/pull_request_template.md", ".github/CODEOWNERS",
                           "docs/CONTRIBUTING-manuell.md", "docs/BEITRAEGE_UEBERNEHMEN.md"):
                self.assertIn(f"]({target})", readme, f"{name}: {target}")
            self.assertIn(support, readme, name)
            self.assertNotRegex(readme.lower(), r"steuerlich|absetzbar|tax[- ]deductible")
        contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        for needle in ("Signed-off-by:", "developercertificate.org", "EUPL 1.2", "npm run verify",
                       "manage.py test", "git fetch github pull/<N>/head:pr-<N>", "Merge-Commit",
                       "# Contributing to KIKokon", "docs/CONTRIBUTING-manuell.md"):
            self.assertIn(needle, contributing)
        self.assertRegex((REPO_ROOT / ".github/CODEOWNERS").read_text(), r"(?m)^\*\s+@\S+")
        template = (REPO_ROOT / ".github/pull_request_template.md").read_text(encoding="utf-8")
        self.assertIn("Signed-off-by", template)
        self.assertTrue(re.search(r"## Zweck[\s\S]*## Tests[\s\S]*## Checkliste", template))
