"""Phase 6.4: gemergt, auf Test bestätigt und auf Prod bestätigt getrennt – aus Nachweisen, nicht aus dem Task-Status."""
from django.test import TestCase
from config.test_client import ApiReader

from apps.ai_assistant import automation
from apps.ai_assistant.models import AutomationRun
from apps.projects.models import Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.tasks.delivery import delivery_state
from apps.tasks.models import Task

Status = ReleaseStageDeployment.Status


class DeliveryStateTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/tw")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.5.0", title="Winter")
        self.test = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")
        self.task = Task.objects.create(project=self.project, release=self.release, title="Export", status="IN_PROGRESS")

    def _deploy(self, stage, status, **extra):
        return ReleaseStageDeployment.objects.create(
            release=self.release, stage=stage, stage_role=stage.role, status=status, **extra
        )

    def _states(self, task=None):
        data = delivery_state(Task.objects.select_related("release").get(pk=(task or self.task).pk))
        return data["merged"]["state"], data["test"]["state"], data["prod"]["state"]

    def test_three_states_move_independently(self):
        self.assertEqual(self._states(), ("NONE", "NONE", "NONE"))
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_number=12)
        self.assertEqual(self._states(), ("PENDING", "NONE", "NONE"))
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")
        self.assertEqual(self._states(), ("CONFIRMED", "NONE", "NONE"))
        self._deploy(self.test, Status.CONFIRMED)
        self.assertEqual(self._states(), ("CONFIRMED", "CONFIRMED", "NONE"))
        self._deploy(self.prod, Status.PENDING)
        self.assertEqual(self._states(), ("CONFIRMED", "CONFIRMED", "PENDING"))
        self._deploy(self.prod, Status.CONFIRMED)
        data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
        self.assertEqual(data["prod"]["state"], "CONFIRMED")
        self.assertEqual((data["prod"]["stage"], data["test"]["stage"]), ("raspberry-pi", "worker-teststage"))
        self.assertEqual(data["note"], "")

    def test_closed_task_is_no_evidence_for_prod_or_for_the_merge(self):
        Task.objects.filter(pk=self.task.pk).update(status="CLOSED")
        data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
        self.assertEqual((data["merged"]["state"], data["prod"]["state"]), ("UNVERIFIED", "NONE"))
        self.assertIn("kein Nachweis, dass er auf Prod läuft", data["note"])
        self.assertIn("keinen gemergten Pull-Request erfasst", data["merged"]["detail"])

    def test_release_marked_deployed_without_evidence_is_not_confirmed(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_PROD")
        data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
        self.assertEqual(data["prod"]["state"], "NONE")
        self.assertIn("ohne Deployment-Nachweis", data["prod"]["detail"])

    def test_rollout_without_digest_evidence_is_shown_as_unverified(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True)
        self._deploy(self.test, Status.UNVERIFIED, deployed_image="hotfix-1.4.1-abc")
        self._deploy(self.prod, Status.UNVERIFIED, deployed_image="hotfix-1.4.1-abc")
        data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
        self.assertEqual((data["test"]["state"], data["prod"]["state"]), ("UNVERIFIED", "UNVERIFIED"))
        self.assertIn("nicht bestätigt", data["prod"]["label"])

    def test_confirmed_evidence_wins_over_later_unverified_attempts(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True)
        self._deploy(self.test, Status.CONFIRMED)
        self._deploy(self.test, Status.UNVERIFIED)
        self.assertEqual(self._states()[1], "CONFIRMED")

    def test_unmerged_task_in_deployed_release_is_none_not_deployed(self):
        other = Task.objects.create(
            project=self.project, release=self.release, title="Anderer Task", status="REVIEW",
            forgejo_pr_merged=True,
        )
        # Sowohl mit covered_task_ids als auch bei Altdaten (ohne covered_task_ids):
        # Ein ungemergter Task kann im ausgerollten Stand nicht enthalten sein.
        for covered in ([str(other.pk)], None):
            ReleaseStageDeployment.objects.all().delete()
            self._deploy(self.test, Status.UNVERIFIED, deployed_image="staging@abc", covered_task_ids=covered)
            self._deploy(self.prod, Status.CONFIRMED, deployed_image="prod@sha256:" + "a" * 64, covered_task_ids=covered)
            data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
            self.assertEqual(data["merged"]["state"], "NONE")
            self.assertEqual(data["test"]["state"], "NONE")
            self.assertIn("nicht dabei (noch nicht gemergt)", data["test"]["label"])
            self.assertEqual(data["prod"]["state"], "NONE")
            self.assertIn("nicht dabei (noch nicht gemergt)", data["prod"]["label"])

    def test_task_merged_after_deploy_is_stale(self):
        earlier = Task.objects.create(
            project=self.project, release=self.release, title="Früher gemergt", status="REVIEW",
            forgejo_pr_merged=True,
        )
        self._deploy(self.test, Status.UNVERIFIED, deployed_image="staging@abc", covered_task_ids=[str(earlier.pk)])
        self._deploy(self.prod, Status.CONFIRMED, covered_task_ids=[str(earlier.pk)])
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")

        data = delivery_state(Task.objects.select_related("release").get(pk=self.task.pk))
        self.assertEqual(data["merged"]["state"], "CONFIRMED")
        self.assertEqual(data["test"]["state"], "STALE")
        self.assertIn("nach dem letzten Deploy gemergt – erneut ausrollen", data["test"]["label"])
        self.assertEqual(data["test"]["stage"], "worker-teststage")
        self.assertEqual(data["prod"]["state"], "STALE")
        self.assertIn("nach dem letzten Deploy gemergt – erneut ausrollen", data["prod"]["label"])

        # Der enthaltene Task bleibt wie bisher UNVERIFIED / CONFIRMED.
        earlier_data = delivery_state(Task.objects.select_related("release").get(pk=earlier.pk))
        self.assertEqual((earlier_data["test"]["state"], earlier_data["prod"]["state"]), ("UNVERIFIED", "CONFIRMED"))

    def test_empty_covered_task_ids_marks_later_merged_task_stale_unlike_legacy_none(self):
        self._deploy(self.test, Status.UNVERIFIED, covered_task_ids=[])
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")
        self.assertEqual(self._states()[1], "STALE")

    def test_newer_deploy_with_covered_ids_supersedes_legacy_deploy_for_uncovered_task(self):
        earlier = Task.objects.create(
            project=self.project, release=self.release, title="Früher", status="REVIEW", forgejo_pr_merged=True,
        )
        self._deploy(self.test, Status.UNVERIFIED, covered_task_ids=None)
        self._deploy(self.test, Status.UNVERIFIED, covered_task_ids=[str(earlier.pk)])
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")
        self.assertEqual(self._states()[1], "STALE")
        self.assertEqual(self._states(earlier)[1], "UNVERIFIED")

    def test_task_in_covered_task_ids_gets_confirmed_and_unverified_as_before(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")
        self._deploy(self.test, Status.UNVERIFIED, covered_task_ids=[str(self.task.pk)])
        self.assertEqual(self._states()[1], "UNVERIFIED")
        self._deploy(self.test, Status.CONFIRMED, covered_task_ids=[str(self.task.pk)])
        self.assertEqual(self._states()[1], "CONFIRMED")

    def test_legacy_deployment_without_covered_task_ids_keeps_previous_behavior_for_merged_task(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, status="REVIEW")
        self._deploy(self.test, Status.UNVERIFIED)
        self._deploy(self.prod, Status.CONFIRMED)
        self.assertEqual(self._states(), ("CONFIRMED", "UNVERIFIED", "CONFIRMED"))

    def test_migration_0057_is_classified_as_additive(self):
        from pathlib import Path

        from apps.projects.services_rollback import classify_migration

        path = (
            Path(__file__).resolve().parents[1]
            / "projects/migrations/0057_release_deployment_covered_task_ids.py"
        )
        result = classify_migration(str(path), path.read_text(encoding="utf-8"))
        self.assertEqual(result["level"], "ADDITIVE", result)

    def test_task_without_release_has_no_stage_state(self):
        loose = Task.objects.create(project=self.project, title="Ohne Release", forgejo_pr_merged=True)
        data = delivery_state(loose)
        self.assertEqual((data["merged"]["state"], data["test"]["state"], data["prod"]["state"]), ("CONFIRMED", "NONE", "NONE"))
        self.assertIn("kein Release", data["prod"]["label"])

    def test_endpoint_and_automation_run_carry_the_delivery(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_merged=True, forgejo_pr_number=12)
        res = self.client.get(f"/api/v1/tasks/{self.task.id}/delivery")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["merged"]["label"], "gemergt")
        self.assertEqual(res.json()["release_version"], "1.5.0")
        run = AutomationRun.objects.create(task=self.task, state="DONE", step="MERGE")
        shown = automation.serialize(AutomationRun.objects.select_related("task").get(pk=run.pk))
        self.assertEqual(
            (shown["delivery"]["merged"]["state"], shown["delivery"]["test"]["state"], shown["delivery"]["prod"]["state"]),
            ("CONFIRMED", "NONE", "NONE"),
        )
        api = self.client.get(f"/api/v1/automation/tasks/{self.task.id}").json()["run"]
        self.assertEqual(api["delivery"]["prod"]["state"], "NONE")
