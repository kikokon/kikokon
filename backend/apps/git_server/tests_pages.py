"""TW-777: Handbuch-PR, PR-Vorschauen, Repo-Name des Workers und Release-Seiten mit GitHub."""
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from ninja.errors import HttpError

from apps.ai_assistant import pr_previews, worker_bindings
from apps.ai_assistant.models_workers import Worker
from apps.ai_assistant.worker_service import WorkerRepoError, WorkerService, missing_repo_message, worker_repo_path
from apps.git_server import git_server, github
from apps.git_server.tests_github import REPO, answer
from apps.git_server.tests_github_release import UnlockedCase, branch
from apps.git_server.tests_github_work import MERGED, OTHER, PULLS, SHA, issue, pull
from apps.projects import handbook_pr, services_apex, services_apex_preview
from apps.projects.models import ProjectRelease
from apps.projects.models_applications import Application
from apps.tasks.models import Task
from apps.tasks.overlap import drop_contained_overlaps

PAGES = "/repos/team/app/releases"
OUTSIDE = "https://git.example.org/team/app.git"


class ReleasePageTests(UnlockedCase):
    def payload(self, **values):
        return {
            "tag_name": "1.0.0", "name": "1.0.0 – Erstes", "body": "### Erstes\n\n- Knopf", "draft": False,
            "prerelease": True, **values,
        }

    def setUp(self):
        super().setUp()
        self.release.prod_commit_sha = SHA
        self.release.save()

    def test_missing_page_is_created_on_the_prod_commit(self):
        server = self.on({f"GET {PAGES}/tags/1.0.0": answer(404), f"POST {PAGES}": answer(201, {"id": 5})})
        self.assertEqual(git_server().sync_release(self.release), 5)
        self.assertEqual(server.sent("POST"), [self.payload(target_commitish=SHA)])

    def test_without_known_commit_only_an_existing_tag_gets_a_page(self):
        tag = "/repos/team/app/git/ref/tags/1.0.0"
        for commit in ("", "kurz"):
            self.release.prod_commit_sha = commit
            for given, result, sent in ((answer(404), None, []), (answer(200, {}), 5, [self.payload()])):
                server = self.on({f"GET {PAGES}/tags/1.0.0": answer(404), f"GET {tag}": given, f"POST {PAGES}": answer(201, {"id": 5})})
                with self.subTest(commit=commit, status=given.status_code):
                    self.assertEqual(git_server().sync_release(self.release), result)
                    self.assertEqual(server.sent("POST"), sent)

    def test_tag_cannot_leave_the_path(self):
        self.release.git_tag = "../../issues/5"
        server = self.on({})
        self.error(git_server().sync_release, self.release)
        self.assertEqual(server.names(), [])

    def test_existing_page_is_updated_and_not_created_again(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(
            status="DEPLOYED_PROD", git_tag="v1.0.0", release_notes_user="Neu: Knopf",
        )
        self.release.refresh_from_db()
        server = self.on({f"GET {PAGES}/tags/v1.0.0": answer(200, {"id": 5}), f"PATCH {PAGES}/5": answer(200, {"id": 5})})
        self.assertEqual(git_server().sync_release(self.release), 5)
        self.assertEqual(server.sent("PATCH"), [self.payload(tag_name="v1.0.0", body="Neu: Knopf", prerelease=False)])
        self.assertEqual(server.sent("POST"), [])

    def test_unclear_answers_never_create_a_second_page(self):
        for given in (answer(502), answer(403), answer(200, {}), answer(200, [])):
            server = self.on({f"GET {PAGES}/tags/1.0.0": given})
            with self.subTest(status=given.status_code):
                self.error(git_server().sync_release, self.release)
                self.assertEqual(server.names(), [f"GET {PAGES}/tags/1.0.0"])

    def test_refused_page_and_answer_without_number(self):
        for given, reason in ((answer(422, {"message": "Rohtext"}), "Tag"), (answer(201, {}), "Ungültige Antwort")):
            self.on({f"GET {PAGES}/tags/1.0.0": answer(404), f"POST {PAGES}": given})
            with self.subTest(reason=reason):
                self.assertIn(reason, self.error(git_server().sync_release, self.release))

    def test_special_characters_in_the_tag_stay_in_the_path(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(git_tag="v1?x=#1")
        self.release.refresh_from_db()
        server = self.on({f"GET {PAGES}/tags/v1%3Fx%3D%231": answer(404), f"POST {PAGES}": answer(201, {"id": 5})})
        self.assertEqual(git_server().sync_release(self.release), 5)
        self.assertEqual(server.sent("POST")[0]["tag_name"], "v1?x=#1")

    def test_without_tag_and_version_nothing_is_sent(self):
        self.release.version = self.release.git_tag = " "
        server = self.on({})
        self.assertIsNone(git_server().sync_release(self.release))
        self.assertEqual(server.names(), [])


    def test_project_sync_creates_no_pages_and_tags(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_PROD", git_tag="v1.0.0", prod_commit_sha=SHA)
        server = self.on({"GET /repos/team/app/issues": answer(200, []), "POST /repos/team/app/issues": answer(201, issue(3))})
        with patch.object(github.GitHubServer, "sync_milestone"):
            git_server().sync_project(self.project)
        self.assertFalse([name for name in server.names() if "/releases" in name or "/git/" in name])


class HandbookTests(UnlockedCase):
    def propose(self, git_url=f"{REPO}.git"):
        self.project.git_url, self.project.repo_path = git_url, "repos/app"
        self.project.save()
        with (
            patch.object(handbook_pr, "WorkerService") as worker, patch.object(handbook_pr, "validate_deploy_url"),
            patch.object(handbook_pr, "_export", return_value={"files": {}, "previous": []}),
            patch.object(handbook_pr, "_worker_call", side_effect=[{"base_sha": SHA, "readme": ""}, {"pushed": True}]) as calls,
        ):
            worker.return_value.ensure_awake.return_value = {"success": True}
            self.calls = calls
            return handbook_pr.propose_handbook(self.project)

    def test_pull_request_is_opened_on_github(self):
        server = self.on({f"POST {PULLS}": answer(201, pull(9))})
        result = self.propose()
        self.assertEqual(result["url"], f"{REPO}/pull/9")
        self.assertEqual(server.sent("POST"), [{"head": result["branch"], "base": "main", "title": "Handbuch aktualisieren", "body": ""}])

    def test_failed_pull_request_names_the_pushed_branch(self):
        for given in (answer(422, {"message": "Rohtext"}), answer(502), answer(201, {"number": None}), answer(201, {"number": 0})):
            self.on({f"POST {PULLS}": given})
            with self.subTest(status=given.status_code), self.assertRaises(HttpError) as caught:
                self.propose()
            self.assertEqual(caught.exception.status_code, 502)
            self.assertRegex(str(caught.exception), "GitHub hat den Pull-Request für docs/handbuch-.* nicht bestätigt")

    def test_foreign_repo_and_missing_token_stop_before_the_worker(self):
        self.on({})
        with self.assertRaises(HttpError) as caught:
            self.propose(OUTSIDE)
        self.assertEqual(caught.exception.status_code, 409)
        self.calls.assert_not_called()
        with override_settings(GITHUB_API_TOKEN=""), self.assertRaises(HttpError) as caught:
            self.propose()
        self.assertEqual(caught.exception.status_code, 409)
        self.calls.assert_not_called()


class PreviewTests(UnlockedCase):
    def web_task(self, git_url=f"{REPO}.git"):
        app = Application.objects.create(name="Web", dummy_profile="WEB_MOCK", git_url=git_url, repo_path="/srv/repos/app")
        return Task.objects.create(
            title="Vorschau", application=app, ui_phase=Task.UiPhase.DUMMY, status="REVIEW", forgejo_pr_number=7,
            forgejo_pr_url=f"{REPO}/pull/7",
        )

    def test_preview_belongs_to_the_github_repo(self):
        self.on({})
        self.assertEqual(pr_previews._identity(self.web_task()), ("team/app", "/srv/repos/app"))
        self.assertEqual(services_apex_preview._repo_key(self.task), "team/app")

    def test_repo_of_another_server_gets_no_preview(self):
        self.on({})
        task = self.web_task(OUTSIDE)
        self.assertIsNone(pr_previews._identity(task))
        with self.assertRaises(services_apex.ApexJobError) as caught:
            services_apex_preview._repo_key(task)
        self.assertEqual(caught.exception.status, 400)

    def test_preview_is_built_from_the_github_pull_request(self):
        task = self.web_task()
        self.on({f"GET {PULLS}/7": answer(200, pull())})
        started = {"success": True, "url": "http://worker.example.org/x", "status": "building"}
        with patch.object(pr_previews, "run_in_background", side_effect=lambda fn, pk: fn(pk)), \
                patch.object(pr_previews, "_worker", return_value=started) as worker:
            pr_previews.tick()
        slot = pr_previews.PreviewSlot.objects.get()
        self.assertEqual((slot.task, slot.repo, slot.commit_sha), (task, "team/app", SHA))
        worker.assert_called()

    def test_unreachable_server_is_asked_again_later(self):
        self.web_task()
        self.on({f"GET {PULLS}/7": answer(503)})
        with patch.object(pr_previews, "run_in_background", side_effect=lambda fn, pk: fn(pk)), \
                patch.object(pr_previews, "_worker") as worker, self.assertNoLogs(pr_previews.logger):
            pr_previews.tick()
        slot = pr_previews.PreviewSlot.objects.get()
        self.assertEqual((slot.status, slot.commit_sha), ("queued", ""))
        worker.assert_not_called()


@override_settings(WORKER_ALLOWED_URLS=["http://erster.example.org:8765", "http://zweiter.example.org:8765"])
class WorkerRepoTests(UnlockedCase):
    def setUp(self):
        super().setUp()
        Worker.objects.create(name="Erster", address="http://erster.example.org:8765", position=0)
        self.worker = Worker.objects.create(
            name="Zweiter", address="http://zweiter.example.org:8765", position=1, repo_root="/srv/repos",
        )

    def test_repo_name_comes_from_the_github_address(self):
        self.assertEqual(worker_repo_path(self.worker, self.task), "/srv/repos/app")
        self.assertEqual(
            missing_repo_message(self.worker, self.task, "/srv/repos/x", "Repository unter /srv/repos/x noch nicht geklont."),
            "Repo app fehlt auf Worker Zweiter",
        )

    def test_foreign_address_is_rejected_without_naming_it(self):
        self.project.git_url = OUTSIDE
        self.project.save()
        self.task.refresh_from_db()
        self.assertEqual(
            missing_repo_message(self.worker, self.task, "/srv/repos/x", "Repository unter /srv/repos/x noch nicht geklont."),
            "Repo x fehlt auf Worker Zweiter",
        )
        with self.assertRaisesRegex(WorkerRepoError, "Repo-Name ist ungültig") as caught:
            worker_repo_path(self.worker, self.task)
        self.assertNotIn("example.org", str(caught.exception))

    def test_clone_address_names_exactly_one_repo(self):
        from apps.ai_assistant.worker_service import validate_clone_url

        self.assertEqual(validate_clone_url(f"{REPO}.git"), "app")
        for url in (OUTSIDE, f"{REPO}/tree/main", f"{REPO}?x=1", f"{REPO}#x", f" {REPO}", REPO.replace("://", "://po@"), "", "https://["):
            with self.subTest(url=url), self.assertRaisesRegex(WorkerRepoError, "Git-Adresse") as caught:
                validate_clone_url(url)
            self.assertNotIn("example", str(caught.exception))

    def test_nothing_is_cloned_while_github_is_limited(self):
        client = WorkerService(self.worker)
        with patch("apps.git_server.config.GITHUB_LIMITED", "Noch gesperrt."), patch.object(client, "_request") as request:
            with self.assertRaisesRegex(WorkerRepoError, "Noch gesperrt"):
                client.setup_project_repo(self.project)
        request.assert_not_called()

    def test_cleanup_needs_the_head_from_the_git_server(self):
        self.linked(forgejo_pr_merged=True)
        target = worker_bindings.Target("/srv/repos/app", "tw-1")
        self.on({f"GET {PULLS}/7": [self.merged_pull(), answer(404)], "GET /repos/team/app/branches/ai/tw-1": branch(OTHER, "ai/tw-1")})
        self.assertEqual(worker_bindings._published_head(self.task, target, target.branch), SHA)
        self.assertEqual(worker_bindings._published_head(self.task, target, target.branch), "")
        self.assertEqual(worker_bindings._published_head(self.task, target, "ai/anders"), OTHER)

    def test_contained_merge_commit_is_proven_with_github(self):
        self.linked()
        other = Task.objects.create(project=self.project, title="Anderer", forgejo_pr_number=8, forgejo_pr_url=f"{REPO}/pull/8")
        overlaps = [{"task_id": str(other.pk), "task_key": other.task_key}]
        merged = answer(200, pull(8, state="closed", merged_at="2026-12-30T11:00:00Z", merge_commit_sha=MERGED))
        compared = f"GET /repos/team/app/compare/{SHA}...{MERGED}"
        for given, rest, reason in ((answer(200, {"status": "behind"}), 0, ""), (answer(200, {"status": "diverged"}), 1, ""),
                                    (answer(503), 1, "HTTP 503")):
            with self.subTest(rest=rest, reason=reason):
                cache.clear()
                self.on({f"GET {PULLS}/7": answer(200, pull()), f"GET {PULLS}/8": merged, compared: given})
                left = drop_contained_overlaps(self.task, overlaps)
                self.assertEqual(len(left), rest)
                if reason:
                    self.assertIn(reason, left[0]["check_error"])

    def test_clone_address_must_belong_to_the_git_server(self):
        client = WorkerService()
        with patch.object(client, "post_json", return_value=(200, {"success": True})) as call:
            client.confirm_repo_origin(f"{REPO}.git", "/srv/repos/app", 5)
            call.assert_called_once()
            with self.assertRaisesRegex(WorkerRepoError, "eingestellten Git-Server"):
                client.confirm_repo_origin(OUTSIDE, "/srv/repos/app", 5)
            call.assert_called_once()
