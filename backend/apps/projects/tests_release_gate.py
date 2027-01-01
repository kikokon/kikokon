"""TW-120: Lage eines Releases vor Merge und Promote (PR-Stand, Merge-Freigabe, erlaubte Stages mit Grund)."""
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.services_release import build_user_release_notes_draft
from apps.tasks.models import Task

SHA = "a" * 40


def _pr(number, **fields):
    return {
        "number": number, "url": f"http://forgejo.test/pulls/{number}", "state": "open", "merged": False,
        "mergeable": True, "head_sha": SHA, "head_ref": "ai/x", "base_ref": "main", **fields,
    }


@override_settings(
    RELEASE_DEPLOY_TARGETS="{}", RELEASE_DEPLOY_TOKEN="", DEPLOY_ALLOWED_HOSTS=["deployer.test", "192.0.2.183"],
    TEST_DEPLOY_TRIGGER_URLS=[], WATCHTOWER_API_URL="", WATCHTOWER_API_TOKEN="",
    WORKER_HOST="192.0.2.183",
)
class ReleaseGateTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="TW", is_self=True)
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0", title="Erstes", order=1)
        self.test = ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.prod = ProjectStage.objects.create(project=self.project, name="raspberry-pi", stage_type="production")

    def _task(self, title, **fields):
        return Task.objects.create(project=self.project, release=self.release, title=title, **fields)

    def _gate(self, release=None, **prs):
        release = release or self.release

        def get_pr(task):
            from apps.tasks.services_forgejo import ForgejoSyncError

            value = prs.get(f"pr{task.forgejo_pr_number}")
            if value is None:
                raise ForgejoSyncError("Pull-Request nicht abrufbar (502)")
            return value

        approved = set(prs.get("approved", ()))
        with patch("apps.projects.services_release_gate.get_pr", side_effect=get_pr), patch(
            "apps.projects.services_release_gate.is_current_pr_approved",
            side_effect=lambda task, pr: pr["number"] in approved,
        ):
            res = self.client.get(f"/api/v1/projects/{self.project.id}/releases/{release.id}/gate")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _stage(self, gate, stage):
        return next(s for s in gate["stages"] if s["stage_id"] == str(stage.pk))

    def test_inactive_stages_are_visible_but_blocked_in_gate(self):
        for kind in ("docker", "container", "apex"):
            for stage in (self.test, self.prod):
                ProjectStage.objects.filter(pk=stage.pk).update(is_active=False, deploy_kind=kind)
            gate = self._gate()
            for stage in (self.test, self.prod):
                with self.subTest(kind=kind, stage=stage.name):
                    row = self._stage(gate, stage)
                    self.assertFalse(row["allowed"])
                    self.assertIn("inaktiv", row["reason"])

    def test_stage_of_other_application_is_blocked_in_gate(self):
        self.test.application = Application.objects.create(name="Other application")
        self.test.save(update_fields=["application"])
        row = self._stage(self._gate(), self.test)
        self.assertFalse(row["allowed"])
        self.assertIn("Ziel-Anwendung", row["reason"])

    def test_pr_state_per_task_and_merge_only_with_an_approved_open_pr(self):
        self._task("Ohne PR", status="IN_PROGRESS")
        self._task("Approbiert", status="APPROVED", forgejo_pr_number=11)
        self._task("Nicht freigegeben", status="APPROVED", forgejo_pr_number=12)
        self._task("Konflikt", status="APPROVED", forgejo_pr_number=13)
        self._task("Gemergt", status="REVIEW", forgejo_pr_number=14, forgejo_pr_merged=True)
        self._task("Forgejo weg", status="APPROVED", forgejo_pr_number=15)
        self._task("Geschlossen", status="APPROVED", forgejo_pr_number=16)
        gate = self._gate(
            pr11=_pr(11), pr12=_pr(12), pr13=_pr(13, mergeable=False), pr16=_pr(16, state="closed"), approved=[11, 13],
        )
        states = {t["title"]: t["pr_state"] for t in gate["tasks"]}
        self.assertEqual(states, {
            "Ohne PR": "none", "Approbiert": "approved", "Nicht freigegeben": "needs_approval",
            "Konflikt": "conflict", "Gemergt": "merged", "Forgejo weg": "unknown", "Geschlossen": "closed",
        })
        conflict = next(t for t in gate["tasks"] if t["title"] == "Konflikt")
        self.assertIn("abgleichen", conflict["message"])
        self.assertEqual(conflict["pr_state_label"], "Konflikt")
        self.assertTrue(gate["is_active"])
        self.assertTrue(gate["merge_allowed"])
        self.assertEqual(gate["mergeable_count"], 1)

    def test_merge_is_not_offered_without_an_approved_pull_request(self):
        self._task("Nicht freigegeben", status="APPROVED", forgejo_pr_number=12)
        gate = self._gate(pr12=_pr(12))
        self.assertTrue(gate["is_active"])
        self.assertFalse(gate["merge_allowed"])
        self.assertIn("Kein approbierter", gate["merge_block_reason"])

    def test_only_the_active_release_offers_the_merge(self):
        later = ProjectRelease.objects.create(project=self.project, version="2.0", title="Zweites", order=2)
        Task.objects.create(project=self.project, release=later, title="Später", status="APPROVED", forgejo_pr_number=21)
        gate = self._gate(later, pr21=_pr(21), approved=[21])
        self.assertFalse(gate["is_active"])
        self.assertFalse(gate["merge_allowed"])
        self.assertIn("1.0", gate["merge_block_reason"])
        self.assertEqual(gate["tasks"][0]["pr_state"], "approved")  # die Lage bleibt sichtbar

    def test_wrong_target_branch_counts_as_not_approved(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(target_branch="hotfix/1.0")
        self._task("Falsches Ziel", status="APPROVED", forgejo_pr_number=31)
        gate = self._gate(pr31=_pr(31), approved=[31])
        self.assertEqual(gate["tasks"][0]["pr_state"], "needs_approval")
        self.assertIn("hotfix/1.0", gate["tasks"][0]["message"])

    def test_prod_is_locked_with_the_reason_until_tasks_are_ready(self):
        self._task("Offen", status="IN_PROGRESS")
        prod = self._stage(self._gate(), self.prod)
        self.assertFalse(prod["allowed"])
        self.assertIn("noch nicht gemergt oder freigegeben", prod["reason"])

    def test_prod_without_deploy_target_offers_the_transitional_way_at_the_release(self):
        """TW-175: ohne Deploy-Ziel geht Prod über das Release (:staging), sobald main grün gebaut ist."""
        from apps.cicd.models import BuildRun

        self._task("Fertig", status="DONE")
        prod = self._stage(self._gate(), self.prod)
        self.assertFalse(prod["allowed"])
        self.assertIn("keinen grünen Build auf main", prod["reason"])
        BuildRun.objects.create(project=self.project, commit_sha="9" * 40, branch="main", status="SUCCESS", image_tag="r/backend:staging")
        prod = self._stage(self._gate(), self.prod)
        self.assertTrue(prod["allowed"], prod)
        self.assertIn("Übergangsweg ohne Digest-Nachweis", prod["note"])

    def test_prod_needs_a_confirmed_test_run_first(self):
        self._task("Fertig", status="DONE")
        targets = {
            str(stage.pk): {"role": stage.role, "url": f"https://deployer.test/{stage.pk}", "images": {"web": "team/web:staging"}}
            for stage in (self.test, self.prod)
        }
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets), RELEASE_DEPLOY_TOKEN="tok"):
            gate = self._gate()
            self.assertTrue(self._stage(gate, self.test)["allowed"])
            prod = self._stage(gate, self.prod)
            self.assertFalse(prod["allowed"])
            self.assertIn("noch nicht bestätigt auf einer Test-Stage", prod["reason"])
            ReleaseStageDeployment.objects.create(
                release=self.release, stage=self.test, stage_role="TEST",
                status=ReleaseStageDeployment.Status.CONFIRMED,
            )
            prod = self._stage(self._gate(), self.prod)
            self.assertTrue(prod["allowed"], prod)
            self.assertIn("Image-Stand", prod["note"])

    def test_test_stage_without_trigger_is_locked_with_the_reason(self):
        custom = ProjectStage.objects.create(project=self.project, name="Hotfix-Test", stage_type="custom")
        gate = self._gate()
        self.assertFalse(self._stage(gate, custom)["allowed"])
        self.assertIn("Kein Deploy-Trigger", self._stage(gate, custom)["reason"])
        own_test = self._stage(gate, self.test)  # eigene Test-Stage auf dem Worker
        self.assertTrue(own_test["allowed"], own_test)
        self.assertIn("ohne Digest-Nachweis", own_test["note"])
        self.assertTrue(own_test["can_mark_tasks_done"])
        self.assertEqual(own_test["mark_tasks_done_reason"], "")

    def test_can_mark_tasks_done_depends_on_stage_evidence(self):
        from apps.cicd.models import BuildRun

        webhook = ProjectStage.objects.create(
            project=self.project, name="Portainer-Test", stage_type="staging",
            portainer_webhook_url="https://deployer.test/webhook/test",
        )
        with override_settings(
            TEST_DEPLOY_TRIGGER_URLS=["https://deployer.test/webhook/test"],
            WATCHTOWER_API_TOKEN="tok",
        ):
            gate = self._gate()
        shared = self._stage(gate, self.test)
        self.assertTrue(shared["allowed"])
        self.assertTrue(shared["can_mark_tasks_done"])
        self.assertEqual(shared["mark_tasks_done_reason"], "")

        legacy = self._stage(gate, webhook)
        self.assertTrue(legacy["allowed"])
        self.assertFalse(legacy["can_mark_tasks_done"])
        self.assertIn("ohne Nachweis", legacy["mark_tasks_done_reason"])

        # Hotfix auf gemeinsamer Test-Stage ohne Digest-Deploy-Ziel: kein check_staging -> ausgegraut
        hotfix = ProjectRelease.objects.create(
            project=self.project, version="1.0.1", title="Hotfix", order=2,
            release_kind="HOTFIX", target_branch="hotfix/1.0.1",
        )
        BuildRun.objects.create(
            project=self.project, commit_sha=SHA, branch="hotfix/1.0.1", status="SUCCESS",
            image_tag="r/backend:hotfix-1.0.1",
        )
        hotfix_gate = self._gate(release=hotfix)
        hotfix_test = self._stage(hotfix_gate, self.test)
        self.assertTrue(hotfix_test["allowed"], hotfix_test)
        self.assertFalse(hotfix_test["can_mark_tasks_done"])
        self.assertIn("ohne Nachweis", hotfix_test["mark_tasks_done_reason"])

        # Mit konfiguriertem Digest-Deploy-Ziel ist es auch für Hotfix möglich
        targets = {
            str(self.test.pk): {"role": "TEST", "url": f"https://deployer.test/{self.test.pk}", "images": {"web": "team/web:staging"}},
        }
        with override_settings(RELEASE_DEPLOY_TARGETS=json.dumps(targets), RELEASE_DEPLOY_TOKEN="tok"):
            verified_test = self._stage(self._gate(release=hotfix), self.test)
            self.assertTrue(verified_test["allowed"])
            self.assertTrue(verified_test["can_mark_tasks_done"])
            self.assertEqual(verified_test["mark_tasks_done_reason"], "")

    def test_gate_reads_only(self):
        self._task("Approbiert", status="APPROVED", forgejo_pr_number=11)
        with patch("apps.tasks.services_forgejo.merge_pr") as merge, patch("apps.cicd.services.requests.post") as post:
            self._gate(pr11=_pr(11), approved=[11])
            merge.assert_not_called()
            post.assert_not_called()
        self.assertEqual(Task.objects.get(title="Approbiert").status, "APPROVED")
        self.assertFalse(ReleaseStageDeployment.objects.exists())

    def test_application_release_gate(self):
        app = Application.objects.create(name="App")
        release = ProjectRelease.objects.create(application=app, version="0.1", title="App-Release")
        stage = ProjectStage.objects.create(application=app, name="Prod", role="PROD", stage_type="production")
        res = self.client.get(f"/api/v1/projects/applications/{app.id}/releases/{release.id}/gate")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual([s["stage_id"] for s in data["stages"]], [str(stage.pk)])
        self.assertFalse(data["stages"][0]["allowed"])
        self.assertEqual(data["stages"][0]["note"], "")  # kein Übergangsweg für fremde Anwendungen

    def test_release_serialization_carries_the_pr_fields(self):
        """TW-144: Die PR-Felder standen am falschen Schema und fielen beim Serialisieren weg."""
        self._task("Mit PR", forgejo_pr_number=7, forgejo_pr_url="http://forgejo.test/pulls/7", forgejo_pr_merged=True)
        data = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
        task = data[0]["tasks"][0]
        self.assertEqual(
            (task["forgejo_pr_number"], task["forgejo_pr_url"], task["forgejo_pr_merged"]),
            (7, "http://forgejo.test/pulls/7", True),
        )

    def test_change_report_lists_only_the_tasks_of_the_release(self):
        self._task("Im Release", category="BUGFIX")
        Task.objects.create(project=self.project, title="Ohne Release", category="BUGFIX")
        other = ProjectRelease.objects.create(project=self.project, version="2.0", title="Zweites", order=2)
        Task.objects.create(project=self.project, release=other, title="Anderes Release", category="BUGFIX")
        notes = build_user_release_notes_draft(self.release)
        self.assertIn("Im Release", notes)
        self.assertNotIn("Ohne Release", notes)
        self.assertNotIn("Anderes Release", notes)
