"""TW-127: Rückführungs-PR nach main und Promote-Sperre, bis er gemergt ist."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.cicd.models import BuildRun
from apps.collaboration.models import Comment
from apps.projects import services_backmerge as backmerge
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release_deploy import transitional_prod_block_reason
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
API = f"{FORGEJO}/api/v1/repos/team/tw"
WORKER_HOST = "192.0.2.183"
HOTFIX_TAG = "hotfix-1.4.1-0123456789ab"


def _resp(status, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    r.text = json.dumps(data or {})
    return r


class FakePulls:
    """Die Pull-Requests des Repos, wie die Forgejo-API sie liefert."""

    def __init__(self):
        self.pulls = {}
        self.created = []
        self.merge_calls = []
        self.fail_create = None

    def get(self, url, **_kw):
        if url == f"{API}/pulls":
            return _resp(200, [p for p in self.pulls.values() if p["state"] == "open"])
        number = int(url.rsplit("/pulls/", 1)[1])
        return _resp(200, self.pulls[number]) if number in self.pulls else _resp(404)

    def post(self, url, json=None, **_kw):
        if url.endswith("/merge"):
            self.merge_calls.append(url)
            return _resp(200)
        assert url == f"{API}/pulls", url
        if self.fail_create:
            return _resp(self.fail_create, {"message": "kaputt"})
        number = 40 + len(self.pulls)
        self.created.append(json)
        self.pulls[number] = {
            "number": number, "html_url": f"{FORGEJO}/pulls/{number}", "state": "open", "merged": False,
            "mergeable": True, "head": {"ref": json["head"]}, "base": {"ref": json["base"]},
        }
        return _resp(201, self.pulls[number])


@override_settings(
    FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok", DEPLOY_ALLOWED_HOSTS=[WORKER_HOST],
    REGISTRY_BASE_URL=FORGEJO, REGISTRY_NAMESPACE="team", WORKER_HOST=WORKER_HOST,
    RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="",
)
class BackmergeTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True, git_url=f"{FORGEJO}/team/tw.git")
        self.prod_stage = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        self.test_stage = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX", target_branch="hotfix/1.4.1",
            status="DEPLOYED_PROD", deployed_prod_at=timezone.now(), order=1,
        )
        self.fix = Task.objects.create(project=self.project, release=self.hotfix, title="Fix", status="DONE")
        self.a = ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Winter", order=2)
        Task.objects.create(project=self.project, release=self.a, title="Fertig", status="DONE")
        self.forgejo = FakePulls()
        patcher = patch("apps.git_server.forgejo.pulls.requests")
        req = patcher.start()
        self.addCleanup(patcher.stop)
        req.RequestException = Exception
        req.get.side_effect = self.forgejo.get
        req.post.side_effect = self.forgejo.post

    def _gate_prod(self, release):
        gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{release.id}/gate").json()
        return next(s for s in gate["stages"] if s["stage_id"] == str(self.prod_stage.pk))

    def _stage_button(self):
        return self.client.post(f"/api/v1/projects/{self.project.id}/stages/{self.prod_stage.id}/deploy", content_type="application/json").json()

    def test_number_from_another_server_does_not_lift_the_prod_lock(self):
        self.forgejo.pulls[9] = {
            "number": 9, "html_url": f"{FORGEJO}/team/tw/pulls/9", "state": "closed", "merged": True, "mergeable": True,
            "head": {"ref": "feature"}, "base": {"ref": "main"},
        }
        self.hotfix.backmerge = {"number": 9, "url": "https://example.org/team/tw/pull/9", "state": "OPEN"}
        self.assertEqual(backmerge.ensure_backmerge(self.hotfix)["state"], "OPEN")
        self.assertEqual(len(self.forgejo.created), 1)

    def test_merged_pull_with_deleted_branch_is_recognised(self):
        self.forgejo.pulls[9] = {
            "number": 9, "html_url": f"{FORGEJO}/team/tw/pulls/9", "state": "closed", "merged": True, "mergeable": True,
            "head": {"ref": "refs/pull/9/head"}, "base": {"ref": "main"},
        }
        self.hotfix.backmerge = {"number": 9, "url": f"{FORGEJO}/team/tw/pulls/9", "state": "OPEN"}
        self.assertEqual(backmerge.ensure_backmerge(self.hotfix)["state"], "MERGED")

    def test_pull_moved_to_another_branch_does_not_lift_the_prod_lock(self):
        self.forgejo.pulls[9] = {
            "number": 9, "html_url": f"{FORGEJO}/team/tw/pulls/9", "state": "closed", "merged": True, "mergeable": True,
            "head": {"ref": "refs/pull/9/head"}, "base": {"ref": "feature"},
        }
        self.hotfix.backmerge = {"number": 9, "url": f"{FORGEJO}/team/tw/pulls/9", "state": "OPEN"}
        self.assertEqual(backmerge.ensure_backmerge(self.hotfix)["state"], "OPEN")

    def test_case_of_the_address_does_not_matter(self):
        self.forgejo.pulls[9] = {
            "number": 9, "html_url": f"{FORGEJO}/Team/TW/pulls/9", "state": "closed", "merged": True, "mergeable": True,
            "head": {"ref": "refs/pull/9/head"}, "base": {"ref": "main"},
        }
        self.hotfix.backmerge = {"number": 9, "url": f"{FORGEJO}/team/tw/pulls/9", "state": "OPEN"}
        self.assertEqual(backmerge.ensure_backmerge(self.hotfix)["state"], "MERGED")

    def test_saved_number_counts_only_for_the_own_pull(self):
        """Der Branch ist nach dem Merge gelöscht, es bleiben Adresse und Release-ID."""
        other = "https://code.example.net"
        ours = f"Release: {self.hotfix.pk}"
        for name, saved, body, head, state in (
            ("gleiches Repo", f"{FORGEJO}/team/tw", "", {}, "MERGED"),
            ("umbenannt", f"{FORGEJO}/team/alt", ours, {}, "MERGED"),
            ("anderer Besitzer", f"{FORGEJO}/gruppe/tw", ours, {}, "MERGED"),
            ("Webadresse geändert", "https://forge.example.com/team/tw", ours, {}, "MERGED"),
            ("mit dem Repo umgezogen", f"{other}/team/tw", ours, {}, "MERGED"),
            ("umbenannt, ohne Beleg", f"{FORGEJO}/team/alt", "", {}, "ERROR"),
            ("anderes Repo", f"{FORGEJO}/team/anderes", "", {}, "ERROR"),
            ("anderer Server, gleicher Pfad", f"{other}/team/tw", "", {}, "ERROR"),
            ("anderes Release", f"{other}/team/tw", f"Release: {self.a.pk}", {}, "ERROR"),
            ("Fork", f"{FORGEJO}/team/alt", ours, {"repo": {"full_name": "fremd/tw", "fork": True}}, "ERROR"),
        ):
            for server in ("", "forgejo"):
                self.forgejo.fail_create = 404  # Den Branch gibt es nicht mehr.
                self.forgejo.pulls[9] = {
                    "number": 9, "html_url": f"{FORGEJO}/team/tw/pulls/9", "state": "closed", "merged": True, "mergeable": True,
                    "head": {"ref": "refs/pull/9/head", **head}, "base": {"ref": "main", "repo": {"full_name": "team/tw"}}, "body": body,
                }
                self.hotfix.backmerge = {"number": 9, "url": f"{saved}/pulls/9", "state": "OPEN"}
                with self.subTest(name, server=server), override_settings(GIT_SERVER=server):
                    data = backmerge.ensure_backmerge(self.hotfix)
                    self.assertEqual(data["state"], state)
                    if state == "ERROR" and not head:
                        self.assertIn(f"„Release: {self.hotfix.pk}“ in seine Beschreibung eintragen", data["message"])
                        self.assertIn(data["message"], backmerge.prod_block_message(self.a))

    def test_pr_is_created_automatically_after_the_prod_deploy_and_never_merged(self):
        note = backmerge.after_hotfix_prod(self.hotfix)
        self.assertEqual(len(self.forgejo.created), 1)
        created = self.forgejo.created[0]
        self.assertEqual((created["head"], created["base"]), ("hotfix/1.4.1", "main"))
        self.assertIn("1.4.1", created["title"])
        self.hotfix.refresh_from_db()
        self.assertEqual((self.hotfix.backmerge["state"], self.hotfix.backmerge["number"]), ("OPEN", 40))
        self.assertIn("wartet auf den Merge durch einen Menschen", note)
        self.assertEqual(self.forgejo.merge_calls, [])
        # ein zweiter Aufruf legt keinen zweiten Pull-Request an
        backmerge.ensure_backmerge(self.hotfix)
        self.assertEqual(len(self.forgejo.created), 1)

    @patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
    @patch("apps.cicd.services.requests.post")
    def test_transitional_prod_deploy_of_a_hotfix_starts_the_backmerge(self, worker_post, _status):
        ProjectRelease.objects.filter(pk=self.hotfix.pk).update(status="PLANNED", deployed_prod_at=None)
        BuildRun.objects.create(
            project=self.project, commit_sha="a" * 40, branch="hotfix/1.4.1", status="SUCCESS", image_tag=f"reg/ai-taskmanager-backend:{HOTFIX_TAG}"
        )
        ReleaseStageDeployment.objects.create(
            release=self.hotfix, stage=self.test_stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image=HOTFIX_TAG,
        )
        worker_post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"success": True, "message": "ok"}))
        res = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/deploy",
            data=json.dumps({"stage_id": str(self.prod_stage.id)}), content_type="application/json",
        ).json()
        self.assertTrue(res["success"], res)
        self.assertIn("Rückführungs-PR #40", res["message"])
        self.assertEqual(len(self.forgejo.created), 1)
        self.assertEqual(self.forgejo.merge_calls, [])

    def test_prod_promote_of_a_main_release_is_locked_with_the_reason_until_the_pr_is_merged(self):
        self.assertNotIn("Rückführung", self._gate_prod(self.a)["reason"])  # ohne Rückführung: keine Sperre
        backmerge.after_hotfix_prod(self.hotfix)

        prod = self._gate_prod(self.a)
        self.assertFalse(prod["allowed"])
        self.assertIn("Rückführung des Hotfix 1.4.1 nach main ist noch offen (PR #40)", prod["reason"])
        deploy = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{self.a.id}/deploy",
            data=json.dumps({"stage_id": str(self.prod_stage.id)}), content_type="application/json",
        ).json()
        self.assertFalse(deploy["success"])
        self.assertIn("Rückführung des Hotfix 1.4.1", deploy["message"])
        # auch der Übergangsweg an der Stage (main) ist gesperrt
        with patch("apps.cicd.services.requests.post") as worker_post:
            button = self._stage_button()
            worker_post.assert_not_called()
        self.assertFalse(button["success"])
        self.assertIn("Rückführung des Hotfix 1.4.1", button["message"])

        # Aufhebung: Ein Mensch mergt den Pull-Request auf Forgejo
        self.forgejo.pulls[40].update(state="closed", merged=True)
        prod = self._gate_prod(self.a)
        self.assertNotIn("Rückführung", prod["reason"])
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.backmerge["state"], "MERGED")
        # Der Stage-Knopf verweist seit TW-175 aufs Release; dort ist der Weg jetzt frei
        self.assertIn("Prod geht über ein Release", self._stage_button()["message"])
        prod = self._gate_prod(self.a)
        self.assertNotIn("Rückführung", prod["reason"])
        self.assertIn("keinen grünen Build auf main", prod["reason"])  # die Sperre ist weg, es fehlt nur noch ein Build

    def test_conflict_sets_the_sync_hint_once(self):
        backmerge.after_hotfix_prod(self.hotfix)
        self.forgejo.pulls[40]["mergeable"] = False
        data = backmerge.ensure_backmerge(self.hotfix)
        self.assertTrue(data["conflict"])
        self.assertIn("mit main abgleichen", data["message"])
        backmerge.ensure_backmerge(self.hotfix)
        hints = Comment.objects.filter(task=self.fix, content__contains="Mit main abgleichen")
        self.assertEqual(hints.count(), 1)
        self.assertIn("Rückführungs-PR #40", hints.get().content)
        self.assertIn("Konflikt", self._gate_prod(self.a)["reason"])

    def test_failed_creation_keeps_the_lock_and_can_be_retried(self):
        self.forgejo.fail_create = 500
        note = backmerge.after_hotfix_prod(self.hotfix)
        self.assertIn("konnte nicht angelegt werden", note)
        self.hotfix.refresh_from_db()
        self.assertEqual(self.hotfix.backmerge["state"], "ERROR")
        self.assertIn("Rückführung des Hotfix 1.4.1", self._gate_prod(self.a)["reason"])
        self.forgejo.fail_create = None
        res = self.client.post(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/backmerge", content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()["backmerge"]["state"], res.json()["backmerge"]["number"]), ("OPEN", 40))

    def test_closed_unmerged_pr_still_locks(self):
        backmerge.after_hotfix_prod(self.hotfix)
        self.forgejo.pulls[40]["state"] = "closed"
        data = backmerge.ensure_backmerge(self.hotfix)
        self.assertEqual(data["state"], "OPEN")
        self.assertIn("geschlossen, aber nicht gemergt", data["message"])
        self.assertFalse(self._gate_prod(self.a)["allowed"])

    def test_hotfix_releases_and_old_hotfixes_without_backmerge_are_not_locked(self):
        self.assertIsNone(backmerge.prod_block_message(self.a))  # alter Hotfix ohne Rückführung sperrt nichts
        backmerge.after_hotfix_prod(self.hotfix)
        second = ProjectRelease.objects.create(
            project=self.project, version="1.4.2", title="Zweiter Hotfix", release_kind="HOTFIX", target_branch="hotfix/1.4.2",
        )
        self.assertIsNone(backmerge.prod_block_message(second))  # ein weiterer Hotfix darf immer raus
        self.assertIsNotNone(backmerge.prod_block_message(self.a))

    def test_hotfix_for_another_application_does_not_block_project_release_or_stage(self):
        app = Application.objects.create(name="ThreadWeaver")
        other = Application.objects.create(name="Andere Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=other)
        other_release = ProjectRelease.objects.create(
            project=self.project, application=other, version="2.0.0", title="Anderes Release",
        )
        self.hotfix.application = other
        for status, data in (("PLANNED", {}), ("DEPLOYED_PROD", {"state": "OPEN", "number": 40})):
            with self.subTest(status=status), patch.object(backmerge, "ensure_backmerge", return_value=data) as refresh:
                self.hotfix.status, self.hotfix.backmerge = status, data
                self.hotfix.save(update_fields=["application", "status", "backmerge"])
                self.assertIsNone(backmerge.prod_block_message(self.a))
                self.assertIn("keinen grünen Build auf main", self._gate_prod(self.a)["reason"])
                self.assertIn("Prod geht über ein Release", self._stage_button()["message"])
                refresh.assert_not_called()
                self.assertIn("Hotfix 1.4.1", backmerge.prod_block_message(other_release) or "")

    def test_legacy_hotfix_blocks_the_same_application_across_projects(self):
        app = Application.objects.create(name="ThreadWeaver")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        other_project = Project.objects.create(name="Weiteres Projekt")
        ProjectApplication.objects.create(project=other_project, application=app, is_primary=True)
        legacy = ProjectRelease.objects.create(project=other_project, version="2.0.0", title="Alt")
        direct = ProjectRelease.objects.create(application=app, version="2.1.0", title="Patch")
        stage = ProjectStage.objects.create(application=app, name="Prod", stage_type="production")
        self.hotfix.status = "PLANNED"
        self.hotfix.save(update_fields=["status"])
        for release in (legacy, direct):
            with self.subTest(release=release.version):
                self.assertIn("Hotfix 1.4.1", backmerge.prod_block_message(release) or "")
        self.assertIn("Hotfix 1.4.1", transitional_prod_block_reason(stage) or "")

        self.hotfix.status = "DEPLOYED_PROD"
        self.hotfix.save(update_fields=["status"])
        backmerge.after_hotfix_prod(self.hotfix)
        for release in (legacy, direct):
            with self.subTest(release=release.version):
                self.assertIn("Rückführung des Hotfix 1.4.1", backmerge.prod_block_message(release) or "")
        self.assertIn("Rückführung des Hotfix 1.4.1", transitional_prod_block_reason(stage) or "")
        self.forgejo.pulls[40].update(state="closed", merged=True)
        self.assertIsNone(backmerge.prod_block_message(direct))
        self.assertIsNone(transitional_prod_block_reason(stage))

    def test_application_hotfix_without_project_blocks_legacy_release_and_stage(self):
        app = Application.objects.create(name="ThreadWeaver", git_url=self.project.git_url)
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        self.hotfix.project = None
        self.hotfix.application = app
        self.hotfix.status = "PLANNED"
        self.hotfix.save(update_fields=["project", "application", "status"])
        self.assertIn("Hotfix 1.4.1", backmerge.prod_block_message(self.a) or "")
        self.assertIn("Hotfix 1.4.1", self._stage_button()["message"])
        self.hotfix.status = "DEPLOYED_PROD"
        self.hotfix.save(update_fields=["status"])
        backmerge.after_hotfix_prod(self.hotfix)
        self.assertIn("Rückführung des Hotfix 1.4.1", self._gate_prod(self.a)["reason"])
        self.assertIn("Rückführung des Hotfix 1.4.1", self._stage_button()["message"])

    def test_project_without_primary_application_only_checks_legacy_project_hotfixes(self):
        app = Application.objects.create(name="Andere Anwendung")
        ProjectApplication.objects.create(project=self.project, application=app)
        self.hotfix.application = app
        self.hotfix.status = "PLANNED"
        self.hotfix.save(update_fields=["application", "status"])
        self.assertIsNone(backmerge.prod_block_message(self.a))
        self.assertIn("Prod geht über ein Release", self._stage_button()["message"])

    def test_backmerge_only_exists_for_a_deployed_hotfix(self):
        res = self.client.post(f"/api/v1/projects/{self.project.id}/releases/{self.a.id}/backmerge", content_type="application/json")
        self.assertEqual(res.status_code, 409)
        ProjectRelease.objects.filter(pk=self.hotfix.pk).update(status="PLANNED")
        res = self.client.post(f"/api/v1/projects/{self.project.id}/releases/{self.hotfix.id}/backmerge", content_type="application/json")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(self.forgejo.created, [])
