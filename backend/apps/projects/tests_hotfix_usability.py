"""TW-174: Bedienung des Hotfix-Wegs – Befunde aus dem Probelauf 1.0.1."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.cicd.models import BuildRun
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.tasks.models import Task
from apps.tasks.services_forgejo import find_pr_for_task

TAG = "hotfix-1.4.1-0123456789ab"


def _resp(status, data):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data
    r.text = json.dumps(data)
    return r


def _pr(number, title, base, state="open", merged=False):
    return {"number": number, "title": title, "state": state, "merged": merged, "html_url": f"http://forgejo.test/pulls/{number}",
            "head": {"ref": "feat/x", "sha": "a" * 40}, "base": {"ref": base}, "mergeable": True}


@override_settings(FORGEJO_BASE_URL="http://forgejo.test", FORGEJO_API_TOKEN="tok")
class ManualPrTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", git_url="http://forgejo.test/team/tw.git", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX", target_branch="hotfix/1.4.1", order=1,
        )
        self.task = Task.objects.create(project=self.project, release=self.release, title="Zoom", status="REVIEW")

    def _prs(self, *prs):
        return patch("apps.tasks.services_forgejo.requests.get", return_value=_resp(200, list(prs)))

    def test_finds_the_pr_naming_the_task_on_the_right_target(self):
        key = self.task.task_key
        prs = [
            _pr(1, f"feat({key}): Zoom", "main"),  # falsches Ziel
            _pr(2, f"feat({key}0): Anderer Task", "hotfix/1.4.1"),  # TW-1710 ist nicht TW-171
            _pr(3, f"feat({key}): Zoom (Hotfix)", "hotfix/1.4.1", state="closed", merged=True),
        ]
        with self._prs(*prs):
            self.assertEqual(find_pr_for_task(self.task, "hotfix/1.4.1")["number"], 3)
        with self._prs(_pr(4, f"feat({key}): verworfen", "hotfix/1.4.1", state="closed")):
            self.assertIsNone(find_pr_for_task(self.task, "hotfix/1.4.1"))

    def test_gate_links_a_merged_manual_pr_and_counts_the_task_as_merged(self):
        with self._prs(_pr(273, f"feat({self.task.task_key}): Zoom", "hotfix/1.4.1", state="closed", merged=True)):
            gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/gate").json()
        row = gate["tasks"][0]
        self.assertEqual((row["pr_number"], row["pr_state"]), (273, "merged"))
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_pr_number, self.task.forgejo_pr_merged), (273, True))

    def test_gate_records_a_later_merge_of_a_linked_pr(self):
        """Verknüpft, solange er offen war, und danach ohne Webhook gemergt: Das Gate vermerkt den Merge am Task."""
        from apps.projects.services_release_deploy import _prod_block_message

        self.task.status = "APPROVED"
        self.task.forgejo_pr_number, self.task.forgejo_pr_url = 289, "http://forgejo.test/pulls/289"
        self.task.save()
        self.assertIn(self.task.task_key, _prod_block_message(self.release) or "")
        with patch("apps.tasks.services_forgejo.requests.get", return_value=_resp(
            200, _pr(289, f"feat({self.task.task_key}): Zoom", "hotfix/1.4.1", state="closed", merged=True),
        )):
            gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/gate").json()
        self.assertEqual(gate["tasks"][0]["pr_state"], "merged")
        self.task.refresh_from_db()
        # Wie beim Merge-Webhook: gemergt vermerkt, zurück in die Abnahme (REVIEW); nach der Abnahme ist das Gate frei
        self.assertEqual((self.task.forgejo_pr_merged, self.task.status), (True, "REVIEW"))
        Task.objects.filter(pk=self.task.pk).update(status="APPROVED")
        self.assertNotIn(self.task.task_key, _prod_block_message(self.release) or "")

    def test_without_a_matching_pr_the_hint_stays(self):
        with self._prs(_pr(9, "feat(TW-9): etwas anderes", "hotfix/1.4.1")):
            gate = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/gate").json()
        self.assertEqual(gate["tasks"][0]["pr_state"], "none")
        self.assertIn("Freigeben", gate["tasks"][0]["message"])


class RecordedRolloutDateTests(TestCase):
    def test_recording_a_release_as_deployed_by_hand_sets_the_date(self):
        project = Project.objects.create(name="TW")
        rel = ProjectRelease.objects.create(project=project, version="DRAFT-2", title="Winter")
        res = self.client.put(
            f"/api/v1/projects/{project.id}/releases/{rel.id}",
            data=json.dumps({"status": "DEPLOYED_PROD", "prod_commit_sha": "c" * 40}), content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        rel.refresh_from_db()
        self.assertIsNotNone(rel.deployed_prod_at)
        first = rel.deployed_prod_at
        self.client.put(f"/api/v1/projects/{project.id}/releases/{rel.id}", data=json.dumps({"title": "Winter 2"}), content_type="application/json")
        rel.refresh_from_db()
        self.assertEqual(rel.deployed_prod_at, first)


@override_settings(
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183"], RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030", REGISTRY_NAMESPACE="team", WORKER_HOST="192.0.2.183",
)
@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
@patch("apps.cicd.services.requests.post")
class RolloutOutcomeTests(TestCase):
    """Der Übergangsweg meldet einen gelungenen Rollout als ⚠ (ohne Nachweis), nicht als ❌."""

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(name="ThreadWeaver", is_self=True)
        self.stage = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Winter", order=1)

    def _deploy(self):
        res = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/{self.release.id}/deploy",
            data=json.dumps({"stage_id": str(self.stage.id)}), content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_successful_transitional_rollout_is_unverified_not_failed(self, post, _status):
        post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"success": True, "message": "Staging aktualisiert"}))
        data = self._deploy()
        self.assertEqual(data["outcome"], "UNVERIFIED")
        self.assertIn("Ausgerollt ohne Digest-Nachweis", data["message"])

    def test_failed_rollout_is_failed(self, post, _status):
        post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"success": False, "message": "docker pull kaputt"}))
        data = self._deploy()
        self.assertEqual((data["success"], data["outcome"]), (False, "FAILED"))
        self.assertIn("docker pull kaputt", data["message"])
        self.assertIn("fehlgeschlagen", data["message"])
