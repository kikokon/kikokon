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
PUBLIC_EXPORT = FORGEJO_CI.with_name("public-export.yml")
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

    def test_git_trusts_the_checkout_before_anything_uses_it(self):
        """Im Container gehört der Checkout einem anderen Benutzer. Git verweigert ihn ohne diese Freigabe."""
        steps = self.workflow["jobs"]["backend-tests"]["steps"]
        self.assertTrue(steps[0]["uses"].startswith("actions/checkout@"))
        self.assertEqual(steps[1]["run"], 'git config --global --add safe.directory "$GITHUB_WORKSPACE"')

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

    def test_all_run_steps_use_bash_shell_and_have_valid_bash_syntax(self):
        """TW-564 (B2): Container-Jobs nutzen sonst sh/dash und brechen an `set -o pipefail` ab."""
        workflow_shell = self.workflow.get("defaults", {}).get("run", {}).get("shell")
        checked = 0
        for job_name, job in self.workflow["jobs"].items():
            job_shell = job.get("defaults", {}).get("run", {}).get("shell") or workflow_shell
            for step in job["steps"]:
                script = step.get("run")
                if not script:
                    continue
                checked += 1
                effective_shell = step.get("shell") or job_shell
                self.assertEqual(
                    effective_shell,
                    "bash",
                    f"{job_name} / {step.get('name', '?')}: shell muss bash sein (war {effective_shell!r})",
                )
                syntax = subprocess.run(["bash", "-n"], input=str(script), capture_output=True, text=True)
                self.assertEqual(syntax.returncode, 0, f"{job_name}: {syntax.stderr}")
        self.assertGreaterEqual(checked, 4)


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

    @private_only(".forgejo/workflows/public-export.yml")
    def test_public_export_skips_forks(self):
        job = yaml.safe_load(PUBLIC_EXPORT.read_text(encoding="utf-8"))["jobs"]["public-export"]
        self.assertEqual(job.get("if"), f"${{{{ !github.event.pull_request || {FORK_GUARD} }}}}")

    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_images_need_a_build_runner_and_the_test_stage_the_worker_host(self):
        """Images baut jeder Runner mit image-build, die Teststage startet nur der Worker-Host."""
        jobs = yaml.safe_load(FORGEJO_CI.read_text(encoding="utf-8"))["jobs"]
        bound = {name for name, job in jobs.items() if job["runs-on"] == "image-build"}
        self.assertEqual(bound, {"build-hotfix", "build-and-push"})
        rollout = {name for name, job in jobs.items() if "imac-images" in job["runs-on"]}
        self.assertEqual(rollout, {"rollout-staging"})
        self.assertEqual(rollout, {name for name, job in jobs.items() if "imac-preview-stage.sh" in str(job["steps"])})
        self.assertEqual(jobs["rollout-staging"]["needs"], "build-and-push")
        self.assertEqual(jobs["rollout-staging"]["if"], jobs["build-and-push"]["if"])
        for name in jobs.keys() - bound - rollout:
            self.assertEqual(jobs[name]["runs-on"], "ubuntu-latest", name)
            self.assertIn("container", jobs[name], name)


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
        ".github/pull_request_template.md", ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml", ".github/ISSUE_TEMPLATE/config.yml",
        "docs/mitentwickeln/beitraege-uebernehmen.md", "docs/mitentwickeln/tasks-von-hand.md",
        "CODE_OF_CONDUCT.md", "CHANGELOG.md", "backend/VERSION",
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
            for target in ("CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md", "CHANGELOG.md",
                           ".github/ISSUE_TEMPLATE/",
                           ".github/pull_request_template.md", ".github/CODEOWNERS",
                           "docs/mitentwickeln/tasks-von-hand.md", "docs/mitentwickeln/beitraege-uebernehmen.md"):
                self.assertIn(f"]({target})", readme, f"{name}: {target}")
            self.assertIn(support, readme, name)
            self.assertNotRegex(readme.lower(), r"steuerlich|absetzbar|tax[- ]deductible")
        contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        for needle in ("Signed-off-by:", "developercertificate.org", "EUPL 1.2", "npm run verify",
                       "manage.py test", "git fetch github pull/<N>/head:pr-<N>", "Merge-Commit",
                       "# Contributing to KIKokon", "docs/mitentwickeln/tasks-von-hand.md"):
            self.assertIn(needle, contributing)
        self.assertRegex((REPO_ROOT / ".github/CODEOWNERS").read_text(), r"(?m)^\*\s+@\S+")
        template = (REPO_ROOT / ".github/pull_request_template.md").read_text(encoding="utf-8")
        self.assertIn("Signed-off-by", template)
        self.assertTrue(re.search(r"## Purpose[\s\S]*## Tests[\s\S]*## Checklist", template))


class CommunityFilesTests(SimpleTestCase):
    """TW-503: Community-Dateien englisch zuerst, Links funktionieren, Version an einer Stelle."""

    DISCUSSIONS = "https://github.com/kikokon/kikokon/discussions"

    def _read(self, name):
        return (REPO_ROOT / name).read_text(encoding="utf-8")

    def test_english_comes_first_with_german_below(self):
        for name, english, german in (
            ("CONTRIBUTING.md", "# Contributing to KIKokon", "# Mitwirken an KIKokon"),
            ("SECURITY.md", "# Security policy for KIKokon", "# Sicherheitsrichtlinie für KIKokon"),
            ("CODE_OF_CONDUCT.md", "# Contributor Covenant Code of Conduct", "## Verhaltenskodex (Deutsch)"),
        ):
            text = self._read(name)
            self.assertTrue(text.startswith(english), name)
            self.assertGreater(text.index(german), text.index(english), name)

    def test_code_of_conduct_is_covenant_2_1_with_confidential_github_reporting(self):
        text = self._read("CODE_OF_CONDUCT.md")
        self.assertIn("version 2.1", text)
        self.assertIn("contributor-covenant.org/version/2/1/code_of_conduct.html", text)
        self.assertIn("confidentially\nvia GitHub", text)
        self.assertIn("(SECURITY.md)", text)
        self.assertNotIn("[INSERT", text)
        # Keine Mail-Adresse im Meldeweg (Platzhalter wie example.org ausgenommen)
        self.assertEqual(re.findall(r"[\w.+-]+@(?!example\.org)[\w-]+\.[\w.]+", text), [])

    def test_contributing_and_security_link_code_of_conduct_and_discussions(self):
        for name in ("CONTRIBUTING.md", "SECURITY.md"):
            text = self._read(name)
            self.assertIn("](CODE_OF_CONDUCT.md)", text, name)
            self.assertIn(f"]({self.DISCUSSIONS})", text, name)

    def test_issue_templates_are_english_with_labels_and_discussions_link(self):
        folder = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
        self.assertFalse((folder / "fehler.yml").exists())
        self.assertFalse((folder / "wunsch.yml").exists())
        bug = yaml.safe_load((folder / "bug_report.yml").read_text(encoding="utf-8"))
        feature = yaml.safe_load((folder / "feature_request.yml").read_text(encoding="utf-8"))
        self.assertEqual((bug["name"], bug["labels"]), ("Bug report", ["bug"]))
        self.assertEqual((feature["name"], feature["labels"]), ("Feature request", ["enhancement"]))
        for template in (bug, feature):
            intro = template["body"][0]["attributes"]["value"]
            self.assertIn("German are welcome", intro)
        config = yaml.safe_load((folder / "config.yml").read_text(encoding="utf-8"))
        self.assertIs(config["blank_issues_enabled"], False)
        urls = {link["url"] for link in config["contact_links"]}
        self.assertIn(self.DISCUSSIONS, urls)
        self.assertIn("https://github.com/kikokon/kikokon/security/policy", urls)

    def test_changelog_follows_keep_a_changelog_with_first_release(self):
        text = self._read("CHANGELOG.md")
        self.assertIn("keepachangelog.com", text)
        self.assertRegex(text, r"(?m)^## \[Unreleased\]$")
        self.assertRegex(text, r"(?m)^## \[0\.1\.0\] - \d{4}-\d{2}-\d{2}$")
        # Die Stände 0.1.0 und 0.2.0 gibt es im neu angelegten öffentlichen Repository nicht mehr (TW-738).
        self.assertNotRegex(text, r"kikokon/kikokon/(?:compare|releases/tag)/v0\.[12]\.0")

    def test_relative_links_in_community_files_resolve(self):
        files = ("README.md", "README.de.md", "CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md",
                 "CHANGELOG.md")
        for name in files:
            for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", self._read(name)):
                if re.match(r"^[a-z]+:", target):
                    continue
                self.assertTrue((REPO_ROOT / target).exists(), f"{name}: {target}")

    def test_version_is_defined_once_and_used_by_ui_and_images(self):
        from config.version import APP_VERSION, VERSION_FILE, read_app_version
        import json

        self.assertEqual(VERSION_FILE, REPO_ROOT / "backend" / "VERSION")
        self.assertEqual(APP_VERSION, "1.2.1")
        package = json.loads(self._read("frontend/package.json"))
        lock = json.loads(self._read("frontend/package-lock.json"))
        self.assertEqual(package["version"], APP_VERSION)
        self.assertEqual(lock["version"], APP_VERSION)
        self.assertEqual(lock["packages"][""]["version"], APP_VERSION)
        self.assertIn("../backend/VERSION", self._read("frontend/vite.config.ts"))
        self.assertIn("COPY backend/VERSION /backend/VERSION", self._read("docker/frontend.Dockerfile"))
        workflow = self._read(".github/workflows/release-images.yml")
        self.assertIn("< backend/VERSION", workflow)
        self.assertIn('[ "$version" != "$app_version" ]', workflow)
        self.assertIn("org.opencontainers.image.version=${{ env.APP_VERSION }}", workflow)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_app_version(Path(tmp) / "missing"), "0.0.0")
            broken = Path(tmp) / "VERSION"
            broken.write_text("eins\n", encoding="utf-8")
            self.assertEqual(read_app_version(broken), "0.0.0")
