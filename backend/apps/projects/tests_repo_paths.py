"""TW-889: Repo-Pfad aus der Repo-Wurzel des Workers, verständliche Meldung bei unpassenden Pfaden."""
import os
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from apps.ai_assistant.models_workers import Worker
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.ai_assistant.worker_service import WorkerRepoError
from apps.projects.models import Application, ImplementationTemplate, Project
from apps.projects.repo_paths import resolve_repo_path
from apps.tasks.models import Task
from config import write_protection

GIT_URL = "https://git.example.org/team/Beispiel.git"


class RepoPathTests(TestCase):
    def setUp(self):
        Worker.objects.all().delete()
        token = write_protection.create_token("Test", created_by="po-test", role="ADMIN")["token"]
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("WORKER_REPOS_BASE_DIR", None)
        names = ("container", "erster", "zweiter")
        addresses = [f"http://{name}.example.org:8099" for name in names]
        self.enterContext(override_settings(WORKER_ALLOWED_URLS=addresses, FORGEJO_BASE_URL="https://git.example.org"))

    def worker(self, name="Container", root="/work/repos", position=1):
        return Worker.objects.create(name=name, address=f"http://{name.lower()}.example.org:8099", repo_root=root, position=position)

    def create(self, **data):
        return self.client.post("/api/v1/projects/", {"name": "Beispiel", "git_url": GIT_URL, **data}, "application/json")

    def update(self, project, **data):
        return self.client.put(f"/api/v1/projects/{project.id}", {"name": project.name, **data}, "application/json")

    def assertRefused(self, response, text):
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["code"], "repo_path_invalid")
        self.assertIn(text, response.json()["detail"])

    def test_empty_path_of_a_new_project_uses_the_root_of_the_worker(self):
        self.worker()
        self.assertEqual(self.create().json()["repo_path"], "/work/repos/beispiel")

    def test_without_an_assigned_worker_the_variable_counts_as_before(self):
        self.worker()
        os.environ["WORKER_REPOS_BASE_DIR"] = "/srv/klone/"
        self.assertEqual(self.create().json()["repo_path"], "/srv/klone/beispiel")

    def test_without_any_worker_the_old_default_stays(self):
        self.assertEqual(self.create().json()["repo_path"], "/home/runner/repos/beispiel")

    def test_assigned_worker_counts_more_than_the_variable(self):
        self.worker("Erster", "/home/runner/repos", 1)
        second = self.worker("Zweiter", "/work/repos", 2)
        project = Project.objects.create(name="Alt")
        second.projects.add(project)
        os.environ["WORKER_REPOS_BASE_DIR"] = "/srv/klone"
        self.assertEqual(self.update(project, git_url=GIT_URL).json()["repo_path"], "/work/repos/Beispiel")
        # Nur der erste Worker nutzt einen eigenen Pfad. Auf allen anderen hätte er keine Wirkung.
        self.assertRefused(self.update(project, repo_path="/work/repos/eigener"), "/work/repos/Beispiel")

    def test_saved_path_is_the_one_every_run_uses(self):
        first = self.worker("Erster", "/work/repos", 1)
        second = self.worker("Zweiter", "/srv/klone", 2)
        for worker, path in ((first, ""), (first, "/work/repos/eigener"), (second, "")):
            with self.subTest(worker=worker.name, path=path):
                project = Project.objects.create(name="Neu")
                worker.projects.add(project)
                saved = self.update(project, git_url=GIT_URL, repo_path=path).json()["repo_path"]
                task = Task.objects.create(title="Umsetzung", project=Project.objects.get(pk=project.pk))
                done = Mock(status_code=200, json=Mock(return_value={"supported": True, "exists": True, "worktree_path": "/x"}))
                with patch("apps.ai_assistant.sandbox_service.requests.post", return_value=done) as post:
                    TaskWorktreeService(worker=worker).prepare_worktree(task)
                self.assertEqual(post.call_args.kwargs["json"]["repo_path"], saved)
                self.assertTrue(saved.startswith(worker.repo_root), saved)

    def test_derived_path_is_checked_as_well(self):
        os.environ["WORKER_REPOS_BASE_DIR"] = "klone"
        self.assertRefused(self.create(), "absoluter Pfad")
        os.environ["WORKER_REPOS_BASE_DIR"] = "/srv/klone"
        self.assertEqual(self.create(git_url="https://git.example.org/team/...git").json()["repo_path"], "/srv/klone/beispiel")

    def test_unreadable_git_address_is_named(self):
        self.worker()
        for path in ("", "relativ"):
            with self.subTest(path):
                self.assertRefused(self.create(git_url="https://[ungueltig/team/repo.git", repo_path=path), "Git-Adresse")

    def test_folder_name_matches_the_repo_name(self):
        """Ein Punkt am Anfang bleibt, sonst teilen sich zwei Repos einen Ordner. Angaben hinter dem Pfad zählen nicht."""
        self.worker("Erster", "/work/repos", 1)
        second = self.worker("Zweiter", "/srv/klone", 2)
        for address, name in ((".github.git", ".github"), ("github.git", "github"), ("Beispiel.git?ref=main", "Beispiel"), ("Beispiel.git/", "Beispiel")):
            with self.subTest(address):
                url = f"https://git.example.org/team/{address}"
                self.assertEqual(resolve_repo_path("P", url, ""), f"/work/repos/{name.lower()}")
                project = Project.objects.create(name="P")
                second.projects.add(project)
                self.assertEqual(resolve_repo_path("P", url, "", projects=[project]), f"/srv/klone/{name}")

    def test_without_an_assigned_worker_both_roots_are_accepted(self):
        self.worker()
        os.environ["WORKER_REPOS_BASE_DIR"] = "/srv/klone"
        for number, path in enumerate(("/srv/klone/eigener", "/work/repos/eigener")):
            self.assertEqual(self.create(name=f"P{number}", repo_path=path).json()["repo_path"], path)
        self.assertRefused(self.create(name="P3", repo_path="/home/runner/repos/x"), "/srv/klone")

    def test_unfit_path_of_an_existing_project_is_named_instead_of_a_server_error(self):
        self.worker()
        project = Project.objects.create(name="Alt", git_url=GIT_URL, repo_path="relativ")
        task = Task.objects.create(title="Umsetzung", project=project)
        response = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/verify", {}, "application/json")
        self.assertLess(response.status_code, 500, response.content)
        response = self.client.get(f"/api/v1/ai/worker/worktree/{task.id}")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("Pfad", response.json()["detail"])

    def test_unfit_path_is_refused(self):
        self.worker()
        for path in ("repos/beispiel", "C:\\repos\\beispiel", "/work/repos/../geheim"):
            with self.subTest(path):
                self.assertRefused(self.create(repo_path=path), "absoluter Pfad")
        for path in ("/home/runner/repos/beispiel", "/work/repos"):
            with self.subTest(path):
                self.assertRefused(self.create(repo_path=path), "/work/repos")
        self.assertFalse(Project.objects.filter(name="Beispiel").exists())
        self.assertEqual(self.create(repo_path="/work/repos/eigener").json()["repo_path"], "/work/repos/eigener")

    def test_existing_project_keeps_its_unfit_path(self):
        self.worker()
        project = Project.objects.create(name="Alt", git_url=GIT_URL, repo_path="/srv/alt/beispiel")
        response = self.update(project, git_url=GIT_URL, repo_path="/srv/alt/beispiel", description="neu")
        self.assertEqual((response.status_code, response.json()["repo_path"]), (200, "/srv/alt/beispiel"))
        self.assertRefused(self.update(project, repo_path="anders"), "absoluter Pfad")

    def test_applications_and_templates_follow_the_same_rule(self):
        self.worker()
        for url, model in (("/api/v1/projects/applications/", Application), ("/api/v1/projects/implementation-templates/", ImplementationTemplate)):
            with self.subTest(url):
                data = {"name": "Teil", "git_url": GIT_URL}
                self.assertRefused(self.client.post(url, {**data, "repo_path": "relativ"}, "application/json"), "absoluter Pfad")
                self.assertEqual(self.client.post(url, data, "application/json").json()["repo_path"], "/work/repos/beispiel")
                item = model.objects.get(name="Teil")
                self.assertRefused(self.client.put(f"{url}{item.id}", {"repo_path": "relativ"}, "application/json"), "absoluter Pfad")
                model.objects.filter(pk=item.pk).update(repo_path="/srv/alt/teil")
                kept = self.client.put(f"{url}{item.id}", {"description": "neu"}, "application/json")
                self.assertEqual((kept.status_code, kept.json()["repo_path"]), (200, "/srv/alt/teil"))

    def test_repo_error_reaches_the_user_as_a_message(self):
        with patch("apps.projects.router.resolve_repo_path", side_effect=WorkerRepoError("Der Repo-Pfad liegt außerhalb der Repo-Wurzel.")):
            response = self.create()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "Der Repo-Pfad liegt außerhalb der Repo-Wurzel.")
