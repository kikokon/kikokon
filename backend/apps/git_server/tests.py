"""TW-657: Auswahl des Git-Servers. Ein Fehler sperrt nur die Git-Funktionen, nie den Start."""
import json
import secrets
from pathlib import Path
from unittest.mock import patch

from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.ai_assistant.router import publish_task_worktree
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.ai_assistant.worker_service import WorkerRepoError, WorkerService
from apps.cicd.services_forgejo import process_forgejo_webhook
from apps.collaboration.models import Comment
from apps.git_server.config import git_server_config
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_applications import Application
from apps.projects.services_apex import ApexJobError, start_export
from apps.projects.services_forgejo import sync_project_with_forgejo
from apps.projects.services_release_merge import merge_release
from apps.tasks import partner_sync
from apps.tasks.models import Task
from apps.tasks.services_forgejo import ForgejoSyncError, merge_pr, parse_forgejo_repo, sync_task_to_forgejo

REPO_ROOT = Path(__file__).resolve().parents[3]
TOKEN = secrets.token_hex(16)
FORGEJO = {"FORGEJO_BASE_URL": "https://git.example.org", "FORGEJO_API_TOKEN": TOKEN}
NO_GITHUB = {"GITHUB_API_BASE_URL": "", "GITHUB_API_TOKEN": ""}
GITHUB = {"GITHUB_API_BASE_URL": "https://api.git.example.org", "GITHUB_API_TOKEN": TOKEN}
REPO_URL = "https://git.example.org/team/app.git"


def configured(server, **values):
    return override_settings(**{"GIT_SERVER": server, **FORGEJO, **NO_GITHUB, **values})


class GitServerConfigTests(SimpleTestCase):
    def test_unset_server_means_forgejo(self):
        for value in ("", "  ", "forgejo", " Forgejo "):
            with self.subTest(value=value), configured(value):
                config = git_server_config()
                self.assertEqual((config.server, config.error), ("forgejo", ""))

    def test_configuration_errors_name_the_reason(self):
        cases = {
            "unbekannter Wert": (configured(TOKEN), "GIT_SERVER"),
            "github ohne Adresse": (configured("github", **{**GITHUB, "GITHUB_API_BASE_URL": ""}), "GITHUB_API_BASE_URL"),
            "github ohne Token": (configured("github", **{**GITHUB, "GITHUB_API_TOKEN": " "}), "GITHUB_API_TOKEN"),
            "forgejo ohne Adresse": (configured("forgejo", FORGEJO_BASE_URL=""), "FORGEJO_BASE_URL"),
            "forgejo ohne Token": (configured("forgejo", FORGEJO_API_TOKEN=""), "FORGEJO_API_TOKEN"),
        }
        for name, (settings, reason) in cases.items():
            with self.subTest(case=name), settings:
                error = git_server_config().error
                self.assertIn(reason, error)
                self.assertNotIn(TOKEN, error)

    def test_templates_contain_the_setting(self):
        self.assertIn("\nGIT_SERVER=forgejo\n", (REPO_ROOT / "deploy/compose.env.example").read_text(encoding="utf-8"))
        self.assertIn("\nGIT_SERVER: forgejo\n", (REPO_ROOT / "deploy/config.example.yaml").read_text(encoding="utf-8"))
        for path in ("docker-compose.portainer.yml", "docker/docker-compose.yml"):
            compose = (REPO_ROOT / path).read_text(encoding="utf-8")
            for key in ("GIT_SERVER", "GITHUB_API_BASE_URL", "GITHUB_API_TOKEN"):
                with self.subTest(path=path, key=key):
                    self.assertIn(f"- {key}=${{{key}:-}}\n", compose)


class GitFunctionsTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Testprojekt", git_url=REPO_URL)
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0")
        self.task = Task.objects.create(
            project=self.project, title="Test", release=self.release, forgejo_pr_number=7,
        )

    def broken(self):
        return (
            ("unbekannt", configured("gitlab"), "GIT_SERVER"),
            ("github", configured("github"), "GITHUB_API_BASE_URL"),
            ("github ohne Forgejo", configured("github", FORGEJO_API_TOKEN="", **GITHUB), "bisher nur Repos"),
        )

    def assert_no_request(self, action, reason):
        with patch("requests.sessions.Session.request") as request:
            with self.assertRaises(ForgejoSyncError) as caught:
                action()
        request.assert_not_called()
        self.assertIn(reason, str(caught.exception))

    def test_sync_and_merge_refuse_with_reason_and_without_request(self):
        actions = {
            "Task": lambda: sync_task_to_forgejo(self.task),
            "Projekt": lambda: sync_project_with_forgejo(self.project),
            "Merge": lambda: merge_pr(self.task, "a" * 40),
            "Repo": lambda: parse_forgejo_repo(REPO_URL),
        }
        for case, settings, reason in self.broken():
            for name, action in actions.items():
                with self.subTest(case=case, action=name), settings:
                    self.assert_no_request(action, reason)

    def test_release_merge_reports_the_reason(self):
        for case, settings, reason in self.broken()[:2]:
            with self.subTest(case=case), settings, patch("requests.sessions.Session.request") as request:
                result = merge_release(self.release)
                request.assert_not_called()
                self.assertEqual(result["merged"], [])
                self.assertIn(reason, result["skipped"][0]["message"])

    def test_existing_forgejo_setup_still_works(self):
        with configured(""):
            self.assertEqual(parse_forgejo_repo(REPO_URL), ("https://git.example.org", "team", "app"))
        with configured("", FORGEJO_API_TOKEN=""):
            self.assertEqual(parse_forgejo_repo(REPO_URL)[1:], ("team", "app"))
            self.assert_no_request(lambda: sync_task_to_forgejo(self.task), "FORGEJO_API_TOKEN")

    def test_publish_refuses_before_the_worker_pushes(self):
        for case, settings, reason in self.broken():
            with self.subTest(case=case), settings, patch.object(TaskWorktreeService, "publish_branch") as push:
                result = publish_task_worktree(self.task)
                push.assert_not_called()
                self.assertEqual((result["success"], result["pushed"]), (False, False))
                self.assertIn(reason, result["message"])

    def test_publish_without_git_server_still_reaches_the_worker(self):
        failed = {"success": False, "message": "Worker-Antwort"}
        with configured("", FORGEJO_API_TOKEN=""), patch.object(
            TaskWorktreeService, "publish_branch", return_value=failed,
        ) as push:
            self.assertEqual(publish_task_worktree(self.task)["message"], "Worker-Antwort")
        push.assert_called_once()

    def test_branch_sync_is_refused_and_keeps_the_approval(self):
        Project.objects.filter(pk=self.project.pk).update(repo_path="/srv/repos/app")
        Task.objects.filter(pk=self.task.pk).update(status="IN_PROGRESS")
        for case, settings, reason in self.broken():
            with (
                self.subTest(case=case), settings,
                patch.object(TaskWorktreeService, "get_worktree_status") as status,
                patch("apps.ai_assistant.router.start_background_cli_run") as start,
            ):
                res = Client().post(
                    f"/api/v1/ai/worker/worktree/{self.task.pk}/sync", content_type="application/json",
                    headers={"X-User-Role": "ADMIN"},
                )
                self.assertEqual(res.status_code, 409, res.content)
                self.assertIn(reason, res.json()["detail"])
                status.assert_not_called()
                start.assert_not_called()

    def test_automation_halts_before_the_branch_sync(self):
        run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="SYNC", context={"force_sync": True})
        status = {"exists": True, "has_changes": True, "branch": "ai/test", "base_branch": "main", "behind": 1}
        with (
            configured("gitlab"), patch.object(TaskWorktreeService, "get_worktree_status", return_value=status),
            patch("apps.ai_assistant.router.start_sync_run") as start,
        ):
            automation._step_sync(run, self.task)
        start.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.state, "HALTED")
        self.assertIn("GIT_SERVER", run.halt_reason)

    def test_ci_wait_names_a_wrong_setting_at_once(self):
        for settings, state in ((configured("gitlab"), "HALTED"), (configured("", FORGEJO_API_TOKEN=""), "ACTIVE")):
            run = AutomationRun.objects.create(task=self.task, state="ACTIVE", step="CI_WAIT")
            with self.subTest(state=state), settings:
                automation._step_ci_wait(run, self.task)
                run.refresh_from_db()
                self.assertEqual(run.state, state)
            run.delete()

    def test_squash_is_refused_before_the_worker_rewrites_the_branch(self):
        request = {"expected_head": "a" * 40}
        for case, settings, reason in self.broken():
            run = AutomationRun.objects.create(
                task=self.task, state="ACTIVE", step="PUBLISH", context={"squash_request": request},
            )
            with self.subTest(case=case), settings, patch.object(TaskWorktreeService, "squash_branch") as squash:
                automation._step_publish(run, self.task)
                squash.assert_not_called()
                run.refresh_from_db()
                self.assertEqual(run.state, "HALTED")
                self.assertIn(reason, run.halt_reason)
                # Nach der Korrektur holt „Fortsetzen“ das Zusammenfassen nach
                self.assertEqual(run.halt_code, "SQUASH_FAILED")
                self.assertIn("resume", run.halt_actions)
                self.assertEqual(run.context["squash_request"], request)
            run.delete()

    def test_partner_sync_is_refused_with_a_comment(self):
        Project.objects.filter(pk=self.project.pk).update(repo_path="/srv/repos/app")
        partner = Task.objects.create(project=self.project, title="Partner")
        partner.refresh_from_db()
        with configured("gitlab"), patch.object(TaskWorktreeService, "get_worktree_status") as status:
            self.assertFalse(partner_sync.sync_partner(partner, self.task))
        status.assert_not_called()
        self.assertIn("GIT_SERVER", Comment.objects.get(task=partner).content)

    def test_apex_export_is_refused_before_a_job_exists(self):
        stage = ProjectStage.objects.create(project=self.project, name="Test", deploy_kind="apex", role="TEST")
        for case, settings, reason in self.broken():
            with self.subTest(case=case), settings, patch("apps.projects.services_apex.start") as start:
                with self.assertRaises(ApexJobError) as caught:
                    start_export(stage)
                start.assert_not_called()
                self.assertIn(reason, str(caught.exception))
        with configured("", FORGEJO_API_TOKEN=""), patch("apps.projects.services_apex.start") as start:
            start_export(stage)
        start.assert_called_once()

    def test_origin_is_not_confirmed_with_a_wrong_setting(self):
        with configured("forgejo", FORGEJO_API_TOKEN=""), patch.object(WorkerService, "post_json") as post:
            with self.assertRaises(WorkerRepoError) as caught:
                WorkerService().confirm_repo_origin(REPO_URL, "/srv/repos/app", 5)
        post.assert_not_called()
        self.assertIn("FORGEJO_API_TOKEN", str(caught.exception))

    def test_clone_is_refused_without_a_worker_request(self):
        with configured("gitlab"), patch.object(WorkerService, "_request") as request:
            result = WorkerService().ensure_repo(REPO_URL, "/srv/repos/app")
        request.assert_not_called()
        self.assertFalse(result["success"])
        self.assertIn("GIT_SERVER", result["message"])

    def test_merge_event_names_the_setting(self):
        payload = {
            "action": "closed", "repository": {"html_url": REPO_URL},
            "pull_request": {"number": 7, "merged": True, "title": "Test", "body": str(self.task.pk)},
        }
        with configured("gitlab"):
            result = process_forgejo_webhook("pull_request", payload)
        self.assertFalse(result["handled"])
        self.assertIn("GIT_SERVER", result["reason"])

    def test_health_stays_ok(self):
        for case, settings, _reason in self.broken():
            with self.subTest(case=case), settings:
                self.assertEqual(Client().get("/api/v1/health").status_code, 200)


class ConnectRepoTests(TestCase):
    """Ein Repo verbinden heißt: git_url an Projekt oder Anwendung neu setzen oder ändern."""

    def send(self, method, path, **data):
        with patch("requests.sessions.Session.request") as request:
            res = getattr(Client(), method)(f"/api/v1{path}", data=json.dumps(data), content_type="application/json",
                                            headers={"X-User-Role": "ADMIN"})
        request.assert_not_called()
        return res

    def assert_refused(self, res, reason):
        self.assertEqual(res.status_code, 409, res.content)
        self.assertIn(reason, res.json()["detail"])
        self.assertNotIn(TOKEN, res.content.decode())

    def test_new_repo_is_refused_and_nothing_is_saved(self):
        for path, model in (("/projects/", Project), ("/projects/applications/", Application)):
            with self.subTest(path=path), configured("github"):
                before = model.objects.count()
                self.assert_refused(self.send("post", path, name="Neu", git_url=REPO_URL), "GITHUB_API_BASE_URL")
                self.assertEqual(model.objects.count(), before)

    def test_changed_repo_is_refused_but_other_fields_stay_editable(self):
        items = (
            ("projects", Project.objects.create(name="Alt", git_url=REPO_URL)),
            ("projects/applications", Application.objects.create(name="Alt", git_url=REPO_URL)),
        )
        for path, item in items:
            with self.subTest(path=path), configured("gitlab"):
                url = f"/{path}/{item.pk}"
                self.assert_refused(self.send("put", url, name="Alt", git_url="https://git.example.org/team/neu.git"), "GIT_SERVER")
                item.refresh_from_db()
                self.assertEqual(item.git_url, REPO_URL)
                self.assertEqual(self.send("put", url, name="Neuer Name", git_url=REPO_URL).status_code, 200)
                self.assertEqual(self.send("put", url, name="Neuer Name", git_url="").status_code, 200)

    def test_explicit_forgejo_without_token_is_refused(self):
        with configured("forgejo", FORGEJO_API_TOKEN=""):
            self.assert_refused(self.send("post", "/projects/", name="Neu", git_url=REPO_URL), "FORGEJO_API_TOKEN")

    def test_installation_without_git_server_can_still_create_projects(self):
        """Ohne GIT_SERVER ändert ein Update nichts, auch wenn Forgejo noch nicht eingerichtet ist."""
        with configured("", FORGEJO_BASE_URL="", FORGEJO_API_TOKEN=""):
            self.assertEqual(self.send("post", "/projects/", name="Neu", git_url=REPO_URL).status_code, 200)


class CheckStateTests(SimpleTestCase):
    def test_missing_status_list_is_no_build_evidence(self):
        from apps.git_server import GitServerError
        from apps.git_server.forgejo import pulls

        with patch.object(pulls, "_repo_request") as request:
            request.return_value.status_code = 200
            request.return_value.json.return_value = {}
            with self.assertRaises(GitServerError):
                pulls.is_build_running("https://example.org/team/app", "a" * 40)

    def test_empty_state_has_no_waiting_jobs(self):
        from apps.git_server.forgejo import pulls

        self.assertEqual(pulls.get_ci_state(None, "")["waiting_jobs"], [])

    def test_push_jobs(self):
        from apps.git_server.forgejo import pulls

        with patch.object(pulls, "_api_parts", return_value=("api", "", "", "", {})), patch.object(
            pulls, "forgejo_request"
        ) as request:
            request.return_value.status_code = 200
            request.return_value.json.return_value = {"statuses": [{"context": "po-test", "status": "pending"}]}
            ci = pulls.get_ci_state(None, "a" * 40, exclude_pull_request=True)
            self.assertEqual(ci["jobs"], ["po-test"])
            self.assertEqual(ci["pending_jobs"], ci["jobs"])
            self.assertIn("waiting_jobs", ci)
            request.return_value.status_code = 403
            self.assertEqual(pulls.get_ci_state(None, "a" * 40, exclude_pull_request=True)["http_status"], 403)

    def test_gate_without_checks_is_unverifiable(self):
        from apps.ai_assistant import release_automation as release

        gate = {"merge_commit": "a" * 40, "target_branch": "main", "repo": "team/app"}
        with patch.object(release, "_gate_builds", return_value=[]), patch.object(
            release, "check_state", return_value={"state": "unknown", "unsupported": True}
        ) as check:
            self.assertEqual(release._evaluate_gate(None, gate)[0], "UNVERIFIABLE")
            check.assert_called_once_with(None, gate["merge_commit"], exclude_pull_request=True)

    def test_gate_names_server_on_push_error(self):
        from apps.ai_assistant import release_automation as release
        from apps.git_server import GitServerError

        gate = {"merge_commit": "a" * 40, "target_branch": "main", "repo": "team/app"}
        with patch.object(release, "git_server") as server, patch.object(release, "server_name", return_value="po-test"):
            server.return_value.get_push_jobs.side_effect = GitServerError("Fehler")
            state, reason, _ = release._judge_merge_commit(None, gate, {"state": "success"}, [])
            self.assertEqual(state, "WAIT")
            self.assertIn("po-test", reason)
