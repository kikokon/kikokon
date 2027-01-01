"""TW-125: Hotfix-Release vom Prod-Stand – Zweig über die Forgejo-API, Worker und PR auf dem Hotfix-Zweig."""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.cicd.models import BuildRun
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release_deploy import _record_confirmation
from apps.projects.services_release_merge import ensure_active_release
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
API = f"{FORGEJO}/api/v1/repos/team/tw"
PROD_SHA = "a" * 40
OTHER_SHA = "b" * 40


def _resp(status, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    r.text = json.dumps(data or {})
    return r


class FakeForgejo:
    """Merkt sich angelegte Zweige wie die Forgejo-API."""

    def __init__(self, branches=None, create_status=201):
        self.branches = dict(branches or {})
        self.create_status = create_status
        self.created = []

    def get(self, url, **_kw):
        name = url.rsplit("/branches/", 1)[1].replace("%2F", "/")
        if name not in self.branches:
            return _resp(404)
        return _resp(200, {"name": name, "commit": {"id": self.branches[name]}})

    def post(self, url, json=None, **_kw):
        assert url == f"{API}/branches", url
        self.created.append(json)
        if self.create_status in (200, 201):
            self.branches[json["new_branch_name"]] = json["old_ref_name"]
        return _resp(self.create_status, {})


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
class HotfixReleaseTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="TW", git_url=f"{FORGEJO}/team/tw.git", repo_path="/home/runner/tw")
        self.prod = ProjectRelease.objects.create(
            project=self.project, version="1.4.0", title="Herbst", status="DEPLOYED_PROD",
            deployed_prod_at=timezone.now(), prod_commit_sha=PROD_SHA,
        )
        self.next = ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Winter", order=1)
        self.url = f"/api/v1/projects/{self.project.id}/hotfix-release"

    def _create(self, forgejo=None, **body):
        forgejo = forgejo or FakeForgejo()
        with patch("apps.projects.services_hotfix.requests") as req:
            req.RequestException = Exception
            req.get.side_effect = forgejo.get
            req.post.side_effect = forgejo.post
            res = self.client.post(self.url, data=json.dumps(body), content_type="application/json")
        return res, forgejo

    def test_preview_names_base_version_branch_and_creates_nothing(self):
        data = self.client.get(self.url).json()
        self.assertEqual(
            (data["possible"], data["base_version"], data["version"], data["branch"], data["needs_commit"], data["prod_commit_sha"]),
            (True, "1.4.0", "1.4.1", "hotfix/1.4.1", False, PROD_SHA),
        )
        self.assertEqual(ProjectRelease.objects.count(), 2)
        ProjectRelease.objects.filter(pk=self.prod.pk).update(status="PLANNED")
        self.assertFalse(self.client.get(self.url).json()["possible"])

    def test_hotfix_branch_points_exactly_at_the_prod_commit_of_the_base_release(self):
        res, forgejo = self._create()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created, [{"new_branch_name": "hotfix/1.4.1", "old_ref_name": PROD_SHA}])
        data = res.json()
        self.assertEqual(
            (data["version"], data["release_kind"], data["target_branch"], data["base_release_id"], data["status"]),
            ("1.4.1", "HOTFIX", "hotfix/1.4.1", str(self.prod.id), "PLANNED"),
        )
        hotfix = ProjectRelease.objects.get(version="1.4.1")
        self.next.refresh_from_db()
        self.assertLess(hotfix.order, self.next.order)  # der Hotfix geht vor
        ensure_active_release(hotfix)

    def test_hotfix_uses_latest_prod_of_primary_application(self):
        app = Application.objects.create(name="Hauptanwendung")
        other_app = Application.objects.create(name="Weiteres Ziel")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other_app)
        related = Project.objects.create(name="Weiteres Hauptprojekt")
        ProjectApplication.objects.create(project=related, application=app, is_primary=True)
        base = ProjectRelease.objects.create(
            project=related, version="1.4.2", title="Neuer Prod-Stand", status="DEPLOYED_PROD",
            deployed_prod_at=self.prod.deployed_prod_at + timedelta(days=1), prod_commit_sha=OTHER_SHA,
        )
        ProjectRelease.objects.create(
            project=self.project, application=other_app, version="9.0.0", title="Fremder Prod-Stand",
            status="DEPLOYED_PROD", deployed_prod_at=base.deployed_prod_at + timedelta(days=1),
            prod_commit_sha="c" * 40,
        )
        preview = self.client.get(self.url).json()
        self.assertEqual(preview["base_release_id"], str(base.pk))
        self.assertEqual(preview["version"], "1.4.3")
        res, forgejo = self._create()
        self.assertEqual(res.status_code, 200, res.content)
        hotfix = ProjectRelease.objects.get(pk=res.json()["id"])
        self.assertEqual((hotfix.base_release_id, hotfix.application_id), (base.pk, app.pk))
        self.assertEqual(forgejo.created, [{"new_branch_name": "hotfix/1.4.3", "old_ref_name": OTHER_SHA}])

    def test_hotfix_moves_only_releases_in_the_primary_application_queue(self):
        app = Application.objects.create(name="Hauptanwendung")
        other_app = Application.objects.create(name="Weiteres Ziel")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other_app)
        related = Project.objects.create(name="Weiteres Hauptprojekt")
        ProjectApplication.objects.create(project=related, application=app, is_primary=True)
        self.next.order = 3
        self.next.save(update_fields=["order"])
        direct = ProjectRelease.objects.create(application=app, version="1.6.0", title="Patch", order=4)
        legacy = ProjectRelease.objects.create(project=related, version="1.7.0", title="Alt", order=5)
        foreign = ProjectRelease.objects.create(
            project=self.project, application=other_app, version="9.0.0", title="Fremd", order=1,
        )
        res, _ = self._create()
        self.assertEqual(res.status_code, 200, res.content)
        hotfix = ProjectRelease.objects.get(pk=res.json()["id"])
        for release in (self.next, direct, legacy, foreign):
            release.refresh_from_db()
        self.assertEqual((hotfix.order, self.next.order, direct.order, legacy.order, foreign.order), (3, 4, 5, 6, 1))
        ensure_active_release(hotfix)
        ensure_active_release(foreign)

    def test_project_without_primary_application_uses_only_project_releases_without_application(self):
        app = Application.objects.create(name="Weiteres Ziel")
        ProjectApplication.objects.create(project=self.project, application=app)
        foreign_prod = ProjectRelease.objects.create(
            project=self.project, application=app, version="9.0.0", title="Fremder Prod-Stand",
            status="DEPLOYED_PROD", deployed_prod_at=self.prod.deployed_prod_at + timedelta(days=1),
            prod_commit_sha=OTHER_SHA,
        )
        foreign = ProjectRelease.objects.create(
            project=self.project, application=app, version="9.1.0", title="Fremd", order=1,
        )
        self.assertEqual(self.client.get(self.url).json()["base_release_id"], str(self.prod.pk))
        res, _ = self._create()
        self.assertEqual(res.status_code, 200, res.content)
        hotfix = ProjectRelease.objects.get(pk=res.json()["id"])
        foreign.refresh_from_db()
        self.next.refresh_from_db()
        self.assertEqual((hotfix.application_id, hotfix.order, self.next.order, foreign.order), (None, 1, 2, 1))
        ProjectRelease.objects.filter(pk=self.prod.pk).update(status="PLANNED")
        self.assertFalse(self.client.get(self.url).json()["possible"])
        self.assertTrue(ProjectRelease.objects.filter(pk=foreign_prod.pk, status="DEPLOYED_PROD").exists())

    def test_version_conflicts_include_other_project_targets_and_legacy_application_releases(self):
        app = Application.objects.create(name="Hauptanwendung")
        other_app = Application.objects.create(name="Weiteres Ziel")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        related = Project.objects.create(name="Weiteres Hauptprojekt")
        ProjectApplication.objects.create(project=related, application=app, is_primary=True)
        ProjectRelease.objects.create(project=related, version="1.4.1", title="Alt")
        ProjectRelease.objects.create(project=self.project, application=other_app, version="1.4.2", title="Fremd")
        for version in ("1.4.1", "1.4.2"):
            with self.subTest(version=version):
                res, forgejo = self._create(version=version)
                self.assertEqual(res.status_code, 400, res.content)
                self.assertEqual(forgejo.created, [])

    def test_existing_branch_on_the_prod_commit_is_reused_and_a_wrong_one_is_refused(self):
        res, forgejo = self._create(FakeForgejo({"hotfix/1.4.1": PROD_SHA}))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created, [])
        ProjectRelease.objects.filter(version="1.4.1").delete()
        res, forgejo = self._create(FakeForgejo({"hotfix/1.4.1": OTHER_SHA}))
        self.assertEqual(res.status_code, 409)
        self.assertIn("zeigt nicht auf den Prod-Commit", res.json()["detail"])
        self.assertFalse(ProjectRelease.objects.filter(version="1.4.1").exists())

    def test_forgejo_failure_creates_no_release(self):
        res, _ = self._create(FakeForgejo(create_status=500))
        self.assertEqual(res.status_code, 502)
        self.assertEqual(ProjectRelease.objects.count(), 2)
        self.next.refresh_from_db()
        self.assertEqual(self.next.order, 1)

    def test_missing_prod_commit_is_asked_for_once_and_then_stored_on_the_base_release(self):
        ProjectRelease.objects.filter(pk=self.prod.pk).update(prod_commit_sha="")
        self.assertTrue(self.client.get(self.url).json()["needs_commit"])
        res, forgejo = self._create()
        self.assertEqual(res.status_code, 409)
        self.assertIn("kein Prod-Commit hinterlegt", res.json()["detail"])
        self.assertEqual(forgejo.created, [])
        self.assertEqual(self._create(prod_commit_sha="kurz")[0].status_code, 400)
        res, forgejo = self._create(prod_commit_sha=OTHER_SHA.upper())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(forgejo.created[0]["old_ref_name"], OTHER_SHA)
        self.prod.refresh_from_db()
        self.assertEqual(self.prod.prod_commit_sha, OTHER_SHA)

    def test_stored_prod_commit_wins_over_a_typed_one(self):
        res, forgejo = self._create(prod_commit_sha=OTHER_SHA)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(forgejo.created[0]["old_ref_name"], PROD_SHA)

    def test_version_rules(self):
        ProjectRelease.objects.create(project=self.project, version="1.4.1", title="Schon da")
        self.assertEqual(self._create()[0].status_code, 400)  # Version vergeben
        self.assertEqual(self._create(version="1.4.2")[0].status_code, 200)
        self.assertEqual(self._create(version="bald")[0].status_code, 400)
        ProjectRelease.objects.filter(pk=self.prod.pk).update(version="2026-KW49")
        ProjectRelease.objects.filter(version="1.4.2").delete()
        res, _ = self._create()
        self.assertEqual(res.status_code, 400)
        self.assertIn("Hotfix-Version angeben", res.json()["detail"])

    def test_worker_branches_off_the_hotfix_branch_and_the_pr_targets_it(self):
        self._create()
        hotfix = ProjectRelease.objects.get(version="1.4.1")
        task = Task.objects.create(project=self.project, release=hotfix, title="Fix", status="IN_PROGRESS")
        self.assertEqual(TaskWorktreeService.release_base_branch(task), "hotfix/1.4.1")
        with patch.object(TaskWorktreeService, "_call_remote_worktree", return_value={"supported": True}) as remote:
            TaskWorktreeService().prepare_worktree(task, repo_path_override="/home/runner/tw")
        self.assertEqual(remote.call_args[0][1]["base_branch"], "hotfix/1.4.1")  # nicht main

        branch = f"ai/tw-{task.task_number}"
        published = {"success": True, "pushed": True, "branch": branch, "base_branch": "hotfix/1.4.1", "head_sha": OTHER_SHA, "behind": 0}
        pr = {"number": 5, "html_url": f"{FORGEJO}/pulls/5", "state": "open", "base": {"ref": "hotfix/1.4.1"}, "head": {"ref": branch, "sha": OTHER_SHA}}
        with patch.object(TaskWorktreeService, "publish_branch", return_value=published), patch("apps.tasks.services_forgejo.requests") as req:
            req.get.return_value = _resp(200, [])
            req.post.return_value = _resp(201, pr)
            res = self.client.post(f"/api/v1/ai/worker/worktree/{task.id}/approve", data="{}", content_type="application/json").json()
        self.assertTrue(res["success"], res)
        self.assertEqual(req.post.call_args.kwargs["json"]["base"], "hotfix/1.4.1")  # PR-Basis ist der Hotfix-Zweig

    def test_prod_commit_can_be_entered_by_hand_on_an_old_release(self):
        url = f"/api/v1/projects/{self.project.id}/releases/{self.prod.id}"
        res = self.client.put(url, data=json.dumps({"prod_commit_sha": OTHER_SHA.upper()}), content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["prod_commit_sha"], OTHER_SHA)
        self.assertEqual(self.client.put(url, data=json.dumps({"prod_commit_sha": "abc"}), content_type="application/json").status_code, 422)

    def test_confirmed_prod_promote_stores_the_commit_of_the_last_green_build(self):
        BuildRun.objects.create(project=self.project, commit_sha=OTHER_SHA, branch="main", status="SUCCESS")
        stage = ProjectStage.objects.create(project=self.project, name="Prod", stage_type="production")
        deployment = ReleaseStageDeployment.objects.create(
            release=self.next, stage=stage, stage_role="PROD", status=ReleaseStageDeployment.Status.PENDING,
            image_refs={"web": "registry.test/web@sha256:" + "c" * 64}, deploy_url="https://deployer.test/x",
        )
        self.assertTrue(_record_confirmation(self.next, stage, deployment))
        self.next.refresh_from_db()
        self.assertEqual((self.next.status, self.next.prod_commit_sha), ("DEPLOYED_PROD", OTHER_SHA))
