"""TW-668: Schnittstelle zum Git-Server mit Forgejo als erstem Adapter."""
import importlib
import inspect
import secrets
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from apps.git_server import GitServerConflict, GitServerError, GitServerUnsupported, git_server
from apps.git_server.base import GitServer
from apps.git_server.forgejo import ForgejoServer
from apps.projects.models import Project
from apps.tasks.models import Task

BASE = "https://git.example.org"
API = f"{BASE}/api/v1/repos/team/app"
TOKEN = secrets.token_hex(16)
SHA = "a" * 40


def configured(server="forgejo", **values):
    return override_settings(**{
        "GIT_SERVER": server, "FORGEJO_BASE_URL": BASE, "FORGEJO_API_TOKEN": TOKEN,
        "GITHUB_API_BASE_URL": "", "GITHUB_API_TOKEN": "", **values,
    })


def answer(status, body):
    return Mock(status_code=status, text="", headers={}, json=Mock(return_value=body))


def pull(**values):
    return {
        "number": 7, "html_url": f"{BASE}/team/app/pulls/7", "title": "Test", "state": "open", "merged": False,
        "mergeable": True, "head": {"sha": SHA, "ref": "ai/test"}, "base": {"ref": "main", "sha": "b" * 40}, **values,
    }


class SelectionTests(SimpleTestCase):
    def test_forgejo_is_selected(self):
        for server in ("forgejo", ""):
            with self.subTest(server=server), configured(server):
                self.assertIsInstance(git_server(), ForgejoServer)

    def test_configuration_error_names_the_reason(self):
        cases = {
            "unbekannt": (configured("gitlab"), "GIT_SERVER"),
            "github": (configured("github"), "GITHUB_API_BASE_URL"),
            "forgejo ohne Adresse": (configured(FORGEJO_BASE_URL=""), "FORGEJO_BASE_URL"),
        }
        for name, (settings, reason) in cases.items():
            with self.subTest(case=name), settings, self.assertRaisesRegex(GitServerError, reason):
                git_server()

    def test_clone_address_names_exactly_one_repo(self):
        with configured(FORGEJO_BASE_URL=f"{BASE}/git"):
            for url in (f"{BASE}/git/team/app.git", f"{BASE}/git/team/app"):
                self.assertEqual(git_server().clone_name(url), "app")
            for url in (f"{BASE}/team/app.git", f"{BASE}/git/x/team/app.git", f"{BASE}/git/team/app.git?", f"{BASE}/git/team/app.git/",
                        "https://po@git.example.org/git/team/app.git", "https://fremd.example.org/git/team/app.git", ""):
                with self.subTest(url=url), self.assertRaisesRegex(GitServerError, "Git-Adresse"):
                    git_server().clone_name(url)

    def test_missing_forgejo_token_is_named_before_anything_is_sent(self):
        """Lesen geht bei öffentlichen Repos auch ohne Token, siehe tests_files."""
        url = f"{BASE}/team/app.git"
        with configured(FORGEJO_API_TOKEN=""), patch("requests.sessions.Session.request") as request:
            for call in (
                lambda: git_server().get_repo_head(url, "main"), lambda: git_server().create_repo_pull(url, "a", "main", "x", ""),
                lambda: git_server().commit_files(url, "main", "a", "x", {"a.md": "x"}), lambda: git_server().changed_files(url, "a", "b"),
            ):
                with self.assertRaisesRegex(GitServerError, "FORGEJO_API_TOKEN"):
                    call()
        request.assert_not_called()

    def test_installation_without_the_setting_keeps_working(self):
        with configured("", FORGEJO_API_TOKEN=""):
            self.assertEqual(git_server().parse_repo(f"{BASE}/team/app.git"), (BASE, "team", "app"))

    def test_adapter_offers_the_whole_interface_with_equal_signatures(self):
        for name, method in inspect.getmembers(GitServer, inspect.isfunction):
            if name.startswith("_"):
                continue
            with self.subTest(method=name):
                self.assertIn(name, vars(ForgejoServer))
                self.assertEqual(
                    list(inspect.signature(vars(ForgejoServer)[name]).parameters.values()),
                    list(inspect.signature(method).parameters.values()),
                )

    def test_old_module_paths_are_the_same_modules(self):
        for old, new in (("tasks", "pulls"), ("projects", "projects"), ("cicd", "webhooks")):
            with self.subTest(module=old):
                self.assertIs(
                    importlib.import_module(f"apps.{old}.services_forgejo"),
                    importlib.import_module(f"apps.git_server.forgejo.{new}"),
                )

    def test_old_errors_are_git_server_errors(self):
        from apps.tasks.services_forgejo import ForgejoMergeConflict, ForgejoSyncError

        self.assertTrue(issubclass(ForgejoSyncError, GitServerError))
        self.assertTrue(issubclass(GitServerError, ValueError))
        self.assertTrue(issubclass(ForgejoMergeConflict, GitServerConflict))


class ForgejoDelegationTests(SimpleTestCase):
    """Jede Methode gibt alle Angaben unverändert an die passende Funktion weiter."""

    # Methode: (Modul, Funktion)
    TARGETS = {
        "parse_repo": ("pulls", "parse_forgejo_repo"),
        "repo_id": ("pulls", "repo_id"),
        "can_restart_checks": ("pulls", "can_dispatch_workflow"),
        "get_branch_head": ("pulls", "get_branch_head"),
        "get_repo_head": ("pulls", "get_repo_head"),
        "find_branch": ("pulls", "find_branch"),
        "create_branch": ("pulls", "create_branch"),
        "compare": ("pulls", "compare"),
        "commit_includes": ("pulls", "commit_includes"),
        "is_ancestor": ("pulls", "commit_is_ancestor"),
        "read_file": ("files", "read_file"),
        "list_files": ("files", "list_files"),
        "changed_files": ("files", "changed_files"),
        "commit_files": ("files", "commit_files"),
        "get_pull_files": ("files", "get_pull_files"),
        "recent_closed_pulls": ("files", "recent_closed_pulls"),
        "get_repo_check_state": ("files", "get_repo_check_state"),
        "get_repo_pull": ("pulls", "get_repo_pull"),
        "find_repo_pull": ("pulls", "find_repo_pull"),
        "create_repo_pull": ("pulls", "create_repo_pull"),
        "stage_update": ("stage", "stage_update"),
        "actions_disabled": ("pulls", "actions_disabled"),
        "is_build_running": ("pulls", "is_build_running"),
        "publish_pull": ("pulls", "create_or_update_pr"),
        "get_pull": ("pulls", "get_pr"),
        "get_settled_pull": ("pulls", "get_pr_settled"),
        "find_pull": ("pulls", "find_pr_for_task"),
        "merge_pull": ("pulls", "merge_pr"),
        "get_check_state": ("pulls", "get_ci_state"),
        "get_push_jobs": ("pulls", "get_push_jobs"),
        "restart_checks": ("pulls", "dispatch_repo_workflow"),
        "get_job_log": ("pulls", "fetch_ci_job_log"),
        "sync_task": ("pulls", "sync_task_to_forgejo"),
        "close_task_issue": ("pulls", "close_task_issue"),
        "sync_project": ("projects", "sync_project_with_forgejo"),
        "sync_milestone": ("projects", "sync_release_milestone_to_forgejo"),
        "sync_release": ("projects", "sync_release_to_forgejo_releases"),
        "process_webhook": ("webhooks", "process_forgejo_webhook"),
    }

    def test_every_method_is_covered(self):
        methods = {name for name, _ in inspect.getmembers(GitServer, inspect.isfunction) if not name.startswith("_")}
        self.assertEqual(methods - {"create_repo", "check_repo", "clone_name"}, set(self.TARGETS))

    def test_arguments_and_result_are_passed_on(self):
        for name, (module, function) in self.TARGETS.items():
            path = f"apps.git_server.forgejo.{module}.{function}"
            method = getattr(ForgejoServer(), name)
            values = {key: object() for key in inspect.signature(method).parameters}
            args = [values[key] for key, parameter in inspect.signature(method).parameters.items()
                    if parameter.kind is not parameter.KEYWORD_ONLY]
            options = {key: values[key] for key, parameter in inspect.signature(method).parameters.items()
                       if parameter.kind is parameter.KEYWORD_ONLY}
            with self.subTest(method=name), patch(path, autospec=True) as target:
                result = method(*args, **options)
                target.assert_called_once()
                passed = inspect.signature(target).bind(*target.call_args.args, **target.call_args.kwargs).arguments
                self.assertEqual(passed, values)
                if name not in ("merge_pull", "close_task_issue"):
                    self.assertIs(result, target.return_value)


class ForgejoRequestTests(TestCase):
    def setUp(self):
        settings = configured()
        settings.enable()
        self.addCleanup(settings.disable)
        self.project = Project.objects.create(name="Testprojekt", git_url=f"{BASE}/team/app.git")
        self.task = Task.objects.create(project=self.project, title="Test", forgejo_pr_number=7)

    def requests_of(self, action, *answers):
        """Alle Anfragen als (Methode, Adresse, JSON). Ziel und Anmeldung werden bei jeder geprüft."""
        with patch("requests.sessions.Session.request", side_effect=answers) as request:
            result = action()
        calls = []
        for call in request.call_args_list:
            method, url = call.kwargs.get("method") or call.args[0], call.kwargs.get("url") or call.args[1]
            self.assertTrue(url.startswith(f"{BASE}/api/v1/"), url)
            self.assertEqual(call.kwargs["headers"]["Authorization"], f"token {TOKEN}")
            self.assertFalse(call.kwargs.get("allow_redirects"))
            calls.append((method.upper(), url, call.kwargs.get("json")))
        return result, calls

    def test_pull_request_is_read(self):
        result, calls = self.requests_of(lambda: git_server().get_pull(self.task), answer(200, pull()))
        self.assertEqual(calls, [("GET", f"{API}/pulls/7", None)])
        self.assertEqual((result["number"], result["head_sha"], result["merged"]), (7, SHA, False))

    def test_merge_sends_the_approved_commit(self):
        _, calls = self.requests_of(lambda: git_server().merge_pull(self.task, SHA), answer(200, {}))
        method, url, body = calls[0]
        self.assertEqual((method, url), ("POST", f"{API}/pulls/7/merge"))
        self.assertEqual((body["Do"], body["head_commit_id"], body["delete_branch_after_merge"]), ("merge", SHA, True))

    def test_merge_conflict_is_a_neutral_conflict(self):
        with self.assertRaises(GitServerConflict):
            self.requests_of(lambda: git_server().merge_pull(self.task, SHA), answer(409, {}))

    def test_task_becomes_an_issue(self):
        created = {"number": 3, "html_url": f"{BASE}/team/app/issues/3"}
        _, calls = self.requests_of(lambda: git_server().sync_task(self.task), answer(201, created))
        self.assertEqual(calls[-1][:2], ("POST", f"{API}/issues"))
        self.task.refresh_from_db()
        self.assertEqual(self.task.forgejo_issue_number, 3)

    def test_branch_head_is_read(self):
        result, calls = self.requests_of(
            lambda: git_server().get_branch_head(self.task, "main"), answer(200, {"name": "main", "commit": {"id": SHA}}),
        )
        self.assertEqual((result, calls), (SHA, [("GET", f"{API}/branches/main", None)]))

    def test_checks_can_be_restarted(self):
        result, calls = self.requests_of(
            lambda: git_server().restart_checks(self.project.git_url, "main"), answer(204, None),
        )
        self.assertEqual(calls, [("POST", f"{API}/actions/workflows/ci-cd.yml/dispatches", {"ref": "main", "return_run_info": True})])
        self.assertEqual(result["branch"], "main")

    def test_foreign_host_is_refused_without_a_request(self):
        self.project.git_url = "https://fremd.example.org/team/app.git"
        self.project.save(update_fields=["git_url"])
        self.task.refresh_from_db()
        with patch("requests.sessions.Session.request") as request, self.assertRaises(GitServerError):
            git_server().get_pull(self.task)
        request.assert_not_called()

    def test_creating_a_repository_is_not_available_yet(self):
        with patch("requests.sessions.Session.request") as request:
            with self.assertRaisesRegex(GitServerUnsupported, "von Hand"):
                git_server().create_repo("team", "neu")
        request.assert_not_called()

    def test_webhook_event_is_passed_on(self):
        payload = {
            "action": "closed", "repository": {"html_url": f"{BASE}/team/app"},
            "pull_request": {"number": 99, "merged": False, "title": "x", "body": ""},
        }
        from apps.cicd.services_forgejo import process_forgejo_webhook

        self.assertEqual(
            git_server().process_webhook("pull_request", payload), process_forgejo_webhook("pull_request", payload),
        )
