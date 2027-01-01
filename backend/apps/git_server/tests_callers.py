"""TW-669: Aufrufer arbeiten über `git_server()` und wissen nicht, welcher Server dahinter steht."""
import ast
import inspect
import json
import secrets
from pathlib import Path
from unittest.mock import patch

from django.test import Client, SimpleTestCase, TestCase, override_settings
from ninja.errors import HttpError

from apps.git_server import GitServerConflict, GitServerError
from apps.git_server.errors import InvalidIssueTaskKind
from apps.projects.models import Project, ProjectRelease
from apps.projects.models_applications import Application
from apps.projects.services_release_gate import _pr_state
from apps.projects.services_release_merge import merge_release
from apps.tasks import pr_approval
from apps.tasks.models import Task

SHA = "a" * 40
FORGEJO = {
    "GIT_SERVER": "forgejo", "FORGEJO_BASE_URL": "https://git.example.org", "FORGEJO_API_TOKEN": secrets.token_hex(16),
}


class FakeServer:
    """Test-Adapter ohne Netz und ohne Bezug zu Forgejo."""

    def __init__(self):
        self.merged, self.ci, self.error = [], "success", None
        self.pull = {
            "number": 7, "url": "https://code.example.net/pull/7", "state": "open", "merged": False, "mergeable": True,
            "head_sha": SHA, "base_ref": "main", "head_ref": "ai/test",
        }

    def repo_id(self, task):
        return "code.example.net/team/app"

    def get_pull(self, task, *, number=None):
        if self.error:
            raise self.error
        return self.pull

    def find_pull(self, task, target_branch):
        return self.pull

    def get_check_state(self, task, sha, **options):
        return {"state": self.ci, "description": ""}

    def merge_pull(self, task, head_sha):
        if isinstance(self.error, GitServerConflict):
            raise self.error
        self.merged.append(head_sha)

    def sync_task(self, task):
        if self.error:
            raise self.error
        task.forgejo_issue_number = 3
        return task

    def sync_project(self, project):
        raise self.error

    def can_restart_checks(self, git_url):
        return git_url == "https://code.example.net/team/app"


class CallerTests(TestCase):
    def setUp(self):
        self.server = FakeServer()
        # Kein Forgejo eingestellt: Jeder direkte Weg dorthin würde scheitern.
        settings = override_settings(GIT_SERVER="", FORGEJO_BASE_URL="", FORGEJO_API_TOKEN="")
        settings.enable()
        self.addCleanup(settings.disable)
        for target in ("apps.projects.services_release_merge", "apps.projects.services_release_gate", "apps.tasks.router",
                       "apps.projects.router", "apps.cicd.router", "apps.tasks.pr_approval"):
            patcher = patch(f"{target}.git_server", return_value=self.server)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.project = Project.objects.create(name="Testprojekt", git_url="https://code.example.net/team/app")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Test", status="PLANNED")
        self.task = Task.objects.create(
            project=self.project, release=self.release, title="Test", status="REVIEW", forgejo_pr_number=7,
            forgejo_pr_url=self.server.pull["url"],
        )

    def approve(self):
        pr_approval.record_linked_pr_approval(self.task, self.server.pull, "po-test")
        self.task.refresh_from_db()

    def test_merge_sets_the_mark_and_keeps_the_status(self):
        self.approve()
        self.assertEqual(self.task.forgejo_pr_approval["repo"], "code.example.net/team/app")
        result = merge_release(self.release)
        self.assertEqual((len(result["merged"]), result["skipped"]), (1, []))
        self.assertEqual(self.server.merged, [SHA])
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_pr_merged, self.task.status), (True, "REVIEW"))

    def test_approval_after_a_sync_is_marked(self):
        """`after_sync` hält fest, dass die Freigabe erst nach dem Abgleich und seinen Prüfungen kam."""
        Task.objects.filter(pk=self.task.pk).update(sync_ci_required=True)
        self.task.refresh_from_db()
        self.server.ci = "failure"
        with self.assertRaises(HttpError):
            self.approve()
        self.server.ci = "success"
        self.approve()
        self.assertTrue(self.task.forgejo_pr_approval["after_sync"])
        self.assertFalse(self.task.sync_ci_required)
        self.server.pull["head_sha"] = "b" * 40
        self.approve()
        self.assertTrue(self.task.forgejo_pr_approval["after_sync"])

    def test_approval_changed_meanwhile_is_not_overwritten(self):
        other = {"repo": "code.example.net/team/app", "number": 7, "head_sha": "c" * 40, "base": "main"}
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_approval=other)
        with self.assertRaises(HttpError) as raised:
            self.approve()
        self.assertEqual(raised.exception.status_code, 409)
        self.task.refresh_from_db()
        self.assertEqual(self.task.forgejo_pr_approval, other)

    def test_error_while_approving_is_explained(self):
        from apps.tasks.router import LinkedPrApprovalIn, approve_linked_task_pr

        request = type("Request", (), {"tw_role": "ADMIN", "tw_username": "po-test", "headers": {}, "method": "POST"})()
        payload = LinkedPrApprovalIn(release_id=self.release.pk, pr_number=7, head_sha=SHA, base="main")
        self.server.error = GitServerError("nicht erreichbar")
        with self.assertRaises(HttpError) as raised:
            inspect.unwrap(approve_linked_task_pr)(request, self.task.pk, payload)
        self.assertEqual((raised.exception.status_code, raised.exception.message), (400, "nicht erreichbar"))

    def test_merge_needs_approval_and_green_checks(self):
        self.assertEqual(merge_release(self.release)["skipped"][0]["reason"], "approval_required")
        self.approve()
        self.server.ci = "pending"
        self.assertEqual(merge_release(self.release)["skipped"][0]["reason"], "ci_pending")
        self.assertEqual(self.server.merged, [])

    def test_errors_of_any_server_are_reported(self):
        self.server.error = GitServerError("nicht erreichbar")
        skipped = merge_release(self.release)["skipped"][0]
        self.assertEqual((skipped["reason"], skipped["message"]), ("forgejo_error", "nicht erreichbar"))
        self.assertEqual(_pr_state(self.task, self.release), {"state": "unknown", "message": "nicht erreichbar"})

    def test_conflict_of_any_server_is_reported(self):
        self.approve()
        with patch.object(self.server, "merge_pull", side_effect=GitServerConflict("Stand geändert.")):
            skipped = merge_release(self.release)["skipped"][0]
        self.assertEqual(skipped["reason"], "conflict")

    def test_gate_shows_and_links_pull_requests(self):
        self.assertEqual(_pr_state(self.task, self.release)["state"], "needs_approval")
        self.approve()
        self.assertEqual(_pr_state(self.task, self.release)["state"], "approved")
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_number=None, forgejo_pr_approval={})
        self.task.refresh_from_db()
        self.assertEqual(_pr_state(self.task, self.release)["state"], "needs_approval")
        self.assertEqual(self.task.forgejo_pr_number, 7)

    def test_sync_endpoints(self):
        from apps.projects.router import sync_project_forgejo_endpoint
        from apps.tasks.router import sync_task_forgejo_endpoint

        request = type("Request", (), {"tw_role": "ADMIN", "tw_username": "po-test", "headers": {}, "method": "POST"})()
        task, project = inspect.unwrap(sync_task_forgejo_endpoint), inspect.unwrap(sync_project_forgejo_endpoint)
        self.assertEqual(task(request, self.task.pk).forgejo_issue_number, 3)
        for error, call, target, status in (
            (GitServerError("nicht erreichbar"), task, self.task, 400), (GitServerError("nicht erreichbar"), project, self.project, 400),
            (InvalidIssueTaskKind("Art ungültig"), project, self.project, 422),
        ):
            self.server.error = error
            with self.subTest(status=status), self.assertRaises(HttpError) as raised:
                call(request, target.pk)
            self.assertEqual((raised.exception.status_code, raised.exception.message), (status, str(error)))

    def test_restart_button_asks_the_server(self):
        from apps.cicd import router

        self.assertTrue(router._can_dispatch_repo("https://code.example.net/team/app"))
        self.assertFalse(router._can_dispatch_repo("https://code.example.net/team/anders"))
        self.assertFalse(router._can_dispatch_repo(""))
        with patch.object(router, "git_server", side_effect=GitServerError("falsch eingestellt")):
            self.assertFalse(router._can_dispatch_repo("https://code.example.net/team/app"))


class ForgejoRestartTests(SimpleTestCase):
    def test_token_and_matching_address_are_needed(self):
        from apps.cicd.router import _can_dispatch_repo

        url = "https://git.example.org/team/app.git"
        for server in ("forgejo", ""):
            with self.subTest(server=server), override_settings(**{**FORGEJO, "GIT_SERVER": server}):
                self.assertTrue(_can_dispatch_repo(url))
                self.assertFalse(_can_dispatch_repo("https://fremd.example.org/team/app.git"))
                with override_settings(FORGEJO_API_TOKEN=" "):
                    self.assertFalse(_can_dispatch_repo(url))


class RepoAddressTests(TestCase):
    """Eine git_url, die nicht zum eingestellten Server passt, wird beim Anlegen und Bearbeiten abgelehnt."""

    GOOD = "https://git.example.org/team/app.git"
    WRONG = ("https://fremd.example.org/team/app.git", "https://git.example.org/nur-besitzer", "git@git.example.org:team/app.git",
             "https://po:geheim-x@git.example.org/team/app.git")
    KINDS = (("/projects/", Project), ("/projects/applications/", Application))

    def send(self, method, path, **data):
        with patch("requests.sessions.Session.request") as request:
            res = getattr(Client(), method)(f"/api/v1{path}", data=json.dumps(data), content_type="application/json",
                                            headers={"X-User-Role": "ADMIN"})
        request.assert_not_called()
        return res

    def assert_refused(self, res):
        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn("passt nicht zum eingestellten Git-Server", res.json()["detail"])
        self.assertNotIn("geheim-x", res.content.decode())

    def test_wrong_address_is_refused_when_creating_and_editing(self):
        for path, model in self.KINDS:
            item = model.objects.create(name="Alt", git_url=self.GOOD)
            for url in self.WRONG:
                with self.subTest(path=path, url=url), override_settings(**FORGEJO):
                    before = model.objects.count()
                    self.assert_refused(self.send("post", path, name="Neu", git_url=url))
                    self.assertEqual(model.objects.count(), before)
                    self.assert_refused(self.send("put", f"{path}{item.pk}", name="Alt", git_url=url))
                    item.refresh_from_db()
                    self.assertEqual(item.git_url, self.GOOD)

    def test_matching_and_unchanged_address_is_accepted(self):
        for path, model in self.KINDS:
            old = model.objects.create(name="Alt", git_url=self.WRONG[0])
            with self.subTest(path=path), override_settings(**FORGEJO):
                self.assertIn(self.send("post", path, name="Neu", git_url=self.GOOD).status_code, (200, 201))
                # Eine alte, unpassende Adresse hält andere Änderungen nicht auf.
                self.assertEqual(self.send("put", f"{path}{old.pk}", name="Neuer Name", git_url=self.WRONG[0]).status_code, 200)

    def test_without_the_setting_everything_stays_as_before(self):
        with override_settings(**{**FORGEJO, "GIT_SERVER": ""}):
            self.assertEqual(self.send("post", "/projects/", name="Neu", git_url=self.WRONG[0]).status_code, 200)


class NoDirectForgejoTests(SimpleTestCase):
    FILES = ("projects/services_release_merge.py", "projects/services_release_gate.py", "cicd/router.py", "tasks/router.py",
             "tasks/pr_approval.py", "projects/router.py", "projects/applications_router.py", "ai_assistant/automation.py",
             "ai_assistant/router.py", "ai_assistant/release_automation.py", "ai_assistant/situation_service.py",
             "ai_assistant/worker_repair.py", "cicd/failure_reports.py", "cicd/services_stage_version.py",
             "projects/services_release_staging.py", "projects/services_hotfix.py", "projects/services_backmerge.py",
             "projects/services_release_urgent.py", "tasks/overlap.py", "tasks/partner_sync.py",
             "ai_assistant/worker_service.py", "ai_assistant/worker_bindings.py", "ai_assistant/workers_router.py",
             "ai_assistant/repo_context.py", "ai_assistant/sandbox_service.py", "projects/review_gate.py",
             "projects/services_apex_preview.py", "ai_assistant/pr_previews.py")

    def test_converted_callers_do_not_know_forgejo_details(self):
        for name in self.FILES:
            source = (Path(__file__).resolve().parents[1] / name).read_text(encoding="utf-8")
            for word in ("parse_forgejo_repo", "FORGEJO_API_TOKEN", "FORGEJO_BASE_URL", "/api/v1/repos", "ForgejoSyncError",
                         "ForgejoMergeConflict", "forgejo_request", "credentialed_request"):
                with self.subTest(file=name, word=word):
                    self.assertNotIn(word, source)

    def test_no_other_module_knows_the_forgejo_api(self):
        """Findet auch neue Dateien, die in FILES noch fehlen."""
        apps = Path(__file__).resolve().parents[1]
        for path in sorted(apps.rglob("*.py")):
            name = path.relative_to(apps).as_posix()
            if name.startswith("git_server/") or "/migrations/" in name or path.name.startswith("test"):
                continue
            source = path.read_text(encoding="utf-8")
            for word in ("parse_forgejo_repo", "require_forgejo_token", "/api/v1/repos", "ForgejoSyncError",
                         "ForgejoMergeConflict", "forgejo_request"):
                with self.subTest(file=name, word=word):
                    self.assertNotIn(word, source)

    def test_pull_functions_come_from_the_adapter(self):
        """Neutral sind nur die Freigabe am Task, die gemeinsame Sperre und das Schließen des Issues."""
        neutral = {"serialize_pr_operations", "ISSUE_CLOSING_STATUSES", "close_task_issue_after_commit"}
        for name in (*self.FILES, "cicd/services.py", "projects/services_release_deploy.py"):
            tree = ast.parse((Path(__file__).resolve().parents[1] / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in ("apps.tasks.services_forgejo", "apps.git_server.forgejo.pulls"):
                    with self.subTest(file=name):
                        self.assertLessEqual({alias.name for alias in node.names}, neutral)
                if isinstance(node, ast.ImportFrom) and node.module == "apps.tasks":
                    self.assertNotIn("services_forgejo", {alias.name for alias in node.names}, name)
