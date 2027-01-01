"""TW-408: Prod-Promote – Option „Tasks im Release auf Geschlossen setzen“."""
import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.cicd.models import BuildRun
from apps.projects import apex, container, secret_box, services_apex, services_container
from apps.projects.models import (
    Application,
    Project,
    ProjectApplication,
    ProjectRelease,
    ProjectStage,
    ReleaseStageDeployment,
)
from apps.projects.models_apex import ApexJob
from apps.projects.services_release_deploy import deploy_release, reconcile_release_deployment
from apps.projects.tests_apex_jobs import FakeWorker, _response
from apps.projects.tests_apex_stage import KEY, make_wallet
from apps.projects.tests_container_stage import DB_PASSWORD, FakeHost, HOST_KEY, PRIVATE_KEY, REF1, REPO, SHA
from apps.projects.tests_release_promotion import mock_verified_release_targets
from apps.tasks.models import Task


@override_settings(
    FORGEJO_API_TOKEN="",
    DEPLOY_ALLOWED_HOSTS=["deployer.test", "watchtower", "registry.test"],
    RELEASE_DEPLOY_TOKEN="test-token",
)
class ProdCloseTasksDockerTests(TestCase):
    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(
            name="ThreadWeaver",
            is_self=True,
            git_url="http://forgejo.test/team/tw.git",
        )
        self.release = ProjectRelease.objects.create(
            project=self.project, version="2.0.0", title="Prod Release", status="READY",
        )
        self.test_stage = ProjectStage.objects.create(
            project=self.project, name="Test", stage_type="staging", role="TEST",
        )
        self.prod_stage = ProjectStage.objects.create(
            project=self.project, name="Prod", stage_type="production", role="PROD",
        )

    def _deploy_api(self, stage, *, release=None, owner_url=None, **payload):
        release = release or self.release
        url = owner_url or f"/api/v1/projects/{self.project.pk}"
        res = self.client.post(
            f"{url}/releases/{release.pk}/deploy",
            json.dumps({"stage_id": str(stage.pk), **payload}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_confirmed_prod_deploy_with_close_tasks_closes_eligible_and_reports_skipped(self):
        existing_done_at = timezone.now() - timedelta(days=2)
        t_approved_merged = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt Approved",
            status="APPROVED", forgejo_pr_number=10, forgejo_pr_merged=True, forgejo_issue_number=101,
        )
        t_done_merged = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt Done",
            status="DONE", completed_at=existing_done_at, forgejo_pr_number=11, forgejo_pr_merged=True,
        )
        t_done_no_ts = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt Done ohne Zeit",
            status="DONE", completed_at=None, forgejo_pr_number=12, forgejo_pr_merged=True,
        )
        t_check = Task.objects.create(
            project=self.project, release=self.release, title="Prüfaufgabe",
            status="APPROVED", task_kind="PRUEFUNG",
        )
        t_dummy = Task.objects.create(
            project=self.project, release=self.release, title="Dummy noch offen",
            status="APPROVED", ui_phase=Task.UiPhase.DUMMY, forgejo_pr_number=13, forgejo_pr_merged=True,
        )
        t_no_proof = Task.objects.create(
            project=self.project, release=self.release, title="Ohne Merge-Nachweis",
            status="APPROVED", forgejo_pr_merged=False,
        )
        t_already_closed = Task.objects.create(
            project=self.project, release=self.release, title="Schon zu",
            status="CLOSED", completed_at=existing_done_at, forgejo_pr_merged=True,
        )

        with mock_verified_release_targets(self.test_stage, self.prod_stage):
            self.assertTrue(self._deploy_api(self.test_stage)["success"])
            with patch("apps.tasks.services_forgejo.close_task_issue_after_commit") as close_issue:
                out = self._deploy_api(self.prod_stage, mark_tasks_done=True, close_tasks=True)

        self.assertTrue(out["success"], out["message"])
        for t in (t_approved_merged, t_done_merged, t_done_no_ts, t_check, t_dummy, t_no_proof, t_already_closed):
            t.refresh_from_db()

        self.assertEqual(t_approved_merged.status, "CLOSED")
        self.assertIsNotNone(t_approved_merged.completed_at)
        self.assertEqual(t_done_merged.status, "CLOSED")
        self.assertEqual(t_done_merged.completed_at, existing_done_at)
        self.assertEqual(t_done_no_ts.status, "CLOSED")
        self.assertIsNotNone(t_done_no_ts.completed_at)
        self.assertEqual(t_check.status, "CLOSED")
        self.assertIsNotNone(t_check.completed_at)
        self.assertEqual(t_already_closed.status, "CLOSED")

        # Nicht anfassen: Dummy & ohne Merge-Nachweis
        self.assertEqual(t_dummy.status, "APPROVED")
        self.assertEqual(t_no_proof.status, "APPROVED")

        # Meldung nennt geschlossene Anzahl und nicht geschlossene Tasks mit Grund
        self.assertIn("4 Tasks auf Geschlossen gesetzt", out["message"])
        self.assertIn("nicht geschlossen:", out["message"])
        self.assertIn(f"{t_dummy.task_key}, Dummy-Phase", out["message"])
        self.assertIn(f"{t_no_proof.task_key}, kein Merge-Nachweis", out["message"])
        self.assertNotIn(t_already_closed.task_key, out["message"])

        # Forgejo-Issue-Sync wurde für den gewechselten Task mit Issue-Nummer angestoßen
        close_issue.assert_called_once_with(t_approved_merged.pk)

    def test_confirmed_prod_deploy_without_close_tasks_keeps_existing_done_behavior(self):
        t_approved = Task.objects.create(
            project=self.project, release=self.release, title="Approved",
            status="APPROVED", forgejo_pr_number=20, forgejo_pr_merged=True,
        )
        t_done = Task.objects.create(
            project=self.project, release=self.release, title="Done",
            status="DONE", forgejo_pr_number=21, forgejo_pr_merged=True,
        )
        with mock_verified_release_targets(self.test_stage, self.prod_stage):
            self.assertTrue(self._deploy_api(self.test_stage)["success"])
            out = self._deploy_api(self.prod_stage, mark_tasks_done=True, close_tasks=False)

        self.assertTrue(out["success"], out["message"])
        t_approved.refresh_from_db()
        t_done.refresh_from_db()
        self.assertEqual(t_approved.status, "DONE")
        self.assertEqual(t_done.status, "DONE")
        self.assertNotIn("Geschlossen", out["message"])

    def test_failed_or_unverified_without_record_does_not_close_tasks(self):
        t_merged = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt",
            status="APPROVED", forgejo_pr_number=30, forgejo_pr_merged=True,
        )
        with mock_verified_release_targets(self.test_stage, self.prod_stage):
            self.assertTrue(self._deploy_api(self.test_stage)["success"])
            with patch("apps.projects.services_release_deploy._trigger_and_confirm", return_value=False):
                out = self._deploy_api(self.prod_stage, mark_tasks_done=True, close_tasks=True)

        self.assertFalse(out["success"])
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "APPROVED")

    def test_reconcile_skips_open_pr_and_wont_do_and_reports_them(self):
        t_merged = Task.objects.create(
            project=self.project, release=self.release, title="Gemergt",
            status="APPROVED", forgejo_pr_number=40, forgejo_pr_merged=True,
        )
        with mock_verified_release_targets(self.test_stage, self.prod_stage):
            self.assertTrue(self._deploy_api(self.test_stage)["success"])
            with patch("apps.projects.services_release_deploy._trigger_and_confirm", return_value=None):
                pending_out = self._deploy_api(self.prod_stage, close_tasks=True)
            self.assertFalse(pending_out["success"])
            t_merged.refresh_from_db()
            self.assertEqual(t_merged.status, "APPROVED")

            # Während der Deploy aussteht, kommen ein offener PR und ein WONT_DO-Task hinzu
            t_open_pr = Task.objects.create(
                project=self.project, release=self.release, title="Offener PR",
                status="APPROVED", forgejo_pr_number=41, forgejo_pr_merged=False,
            )
            t_wont_do = Task.objects.create(
                project=self.project, release=self.release, title="Verworfen",
                status="WONT_DO",
            )
            dep = ReleaseStageDeployment.objects.get(stage=self.prod_stage)
            self.assertTrue(dep.close_tasks)
            status_resp = _response({
                "deployment_id": str(dep.pk),
                "release_id": str(self.release.pk),
                "stage_id": str(self.prod_stage.pk),
                "role": "PROD",
                "status": "SUCCEEDED",
                "deployed_images": dep.image_refs,
            })
            notes = []
            with patch("apps.projects.services_release_deploy.requests.get", return_value=status_resp):
                st = reconcile_release_deployment(dep, notes=notes)

        self.assertEqual(st, ReleaseStageDeployment.Status.CONFIRMED)
        t_merged.refresh_from_db()
        t_open_pr.refresh_from_db()
        t_wont_do.refresh_from_db()
        self.assertEqual(t_merged.status, "CLOSED")
        self.assertEqual(t_open_pr.status, "APPROVED")
        self.assertEqual(t_wont_do.status, "WONT_DO")
        joined = " ".join(notes)
        self.assertIn(f"{t_open_pr.task_key}, offener PR #41", joined)
        self.assertIn(f"{t_wont_do.task_key}, WONT_DO", joined)

    def test_transitional_main_prod_closes_tasks_on_success_and_skips_on_failure(self):
        BuildRun.objects.create(project=self.project, branch="main", commit_sha=SHA, status="SUCCESS")
        t_merged = Task.objects.create(
            project=self.project, release=self.release, title="Main Gemergt",
            status="DONE", forgejo_pr_number=50, forgejo_pr_merged=True,
        )
        t_dummy = Task.objects.create(
            project=self.project, release=self.release, title="Dummy",
            status="APPROVED", ui_phase=Task.UiPhase.DUMMY, forgejo_pr_merged=True,
        )

        # Fehlschlag -> nichts schließen
        with patch("apps.cicd.services.promote_staging_on_worker", return_value={"success": False, "message": "Fehler"}):
            failed = self._deploy_api(self.prod_stage, close_tasks=True)
        self.assertFalse(failed["success"])
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "DONE")

        # Erfolg (Übergangsweg mit Vermerk) -> schließen + melden
        with patch("apps.cicd.services.promote_staging_on_worker", return_value={"success": True, "message": "Promotet."}):
            ok = self._deploy_api(self.prod_stage, close_tasks=True)
        self.assertTrue(ok["success"], ok["message"])
        self.assertEqual(ok["outcome"], "UNVERIFIED")
        t_merged.refresh_from_db()
        t_dummy.refresh_from_db()
        self.assertEqual(t_merged.status, "CLOSED")
        self.assertEqual(t_dummy.status, "APPROVED")
        self.assertIn("1 Task auf Geschlossen gesetzt", ok["message"])
        self.assertIn(f"{t_dummy.task_key}, Dummy-Phase", ok["message"])

    def test_transitional_hotfix_prod_closes_tasks(self):
        hotfix = ProjectRelease.objects.create(
            project=self.project, version="2.0.1", title="Hotfix", status="READY",
            release_kind="HOTFIX", target_branch="hotfix/2.0.1",
        )
        BuildRun.objects.create(
            project=self.project, branch="hotfix/2.0.1", commit_sha=SHA,
            status="SUCCESS", image_tag="registry/tw:hotfix-2.0.1",
        )
        ReleaseStageDeployment.objects.create(
            release=hotfix, stage=self.test_stage, stage_role="TEST",
            status=ReleaseStageDeployment.Status.UNVERIFIED, deployed_image="hotfix-2.0.1",
        )
        t_hotfix = Task.objects.create(
            project=self.project, release=hotfix, title="Hotfix-Task",
            status="APPROVED", forgejo_pr_number=55, forgejo_pr_merged=True,
        )
        with (
            patch("apps.cicd.services.promote_staging_on_worker", return_value={"success": True, "message": "Promotet."}),
            patch("apps.projects.services_release_deploy.run_hotfix_aftercare", return_value=""),
        ):
            out = deploy_release(hotfix, self.prod_stage, close_tasks=True)

        self.assertTrue(out.success, out.message)
        t_hotfix.refresh_from_db()
        self.assertEqual(t_hotfix.status, "CLOSED")
        self.assertIn("1 Task auf Geschlossen gesetzt", out.message)

    def test_application_release_deploy_route_forwards_close_tasks(self):
        app = Application.objects.create(name="PilotApp")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        rel = ProjectRelease.objects.create(project=self.project, application=app, version="3.0.0", title="App Rel")
        test_stage = ProjectStage.objects.create(project=self.project, application=app, name="AppTest", role="TEST")
        prod_stage = ProjectStage.objects.create(project=self.project, application=app, name="AppProd", role="PROD")
        t_merged = Task.objects.create(
            project=self.project, application=app, release=rel, title="App Task",
            status="APPROVED", forgejo_pr_number=60, forgejo_pr_merged=True,
        )
        with mock_verified_release_targets(test_stage, prod_stage):
            self.assertTrue(
                self._deploy_api(
                    test_stage, release=rel, owner_url=f"/api/v1/projects/applications/{app.pk}",
                )["success"]
            )
            out = self._deploy_api(
                prod_stage, release=rel, owner_url=f"/api/v1/projects/applications/{app.pk}", close_tasks=True,
            )
        self.assertTrue(out["success"], out["message"])
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "CLOSED")

    def test_test_stage_never_closes_tasks_even_when_close_tasks_true(self):
        t_merged = Task.objects.create(
            project=self.project, release=self.release, title="Test Task",
            status="APPROVED", forgejo_pr_number=70, forgejo_pr_merged=True,
        )
        with mock_verified_release_targets(self.test_stage):
            out = self._deploy_api(self.test_stage, mark_tasks_done=True, close_tasks=True)
        self.assertTrue(out["success"], out["message"])
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "DONE")


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    FORGEJO_API_TOKEN="",
    REGISTRY_BASE_URL="http://192.0.2.221:3030",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
)
class ProdCloseTasksContainerTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.started = []
        bg = patch.object(services_container, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.clock = [0.0]
        for name, fake in (("sleep", lambda s: self.clock.__setitem__(0, self.clock[0] + s)), ("monotonic", lambda: self.clock[0])):
            p = patch.object(services_container, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.host = FakeHost("docker")
        mr = patch.object(services_container, "make_runner", lambda target: self.host)
        mr.start()
        self.addCleanup(mr.stop)
        wp = patch.object(services_container, "_worker_post", return_value={"success": True, "message": "Smoke-Test grün"})
        wp.start()
        self.addCleanup(wp.stop)
        self.project = Project.objects.create(
            name="Jakarta", git_url="http://192.0.2.221:3030/team/jakarta-pilot.git",
        )
        self.test = ProjectStage.objects.create(
            project=self.project, name="ctest", stage_type="staging", role="TEST",
            deploy_kind="container", target_url="http://192.0.2.183:18080/",
        )
        self.prod = ProjectStage.objects.create(
            project=self.project, name="cprod", stage_type="production", role="PROD",
            deploy_kind="container", target_url="http://192.0.2.183:18081/",
        )
        for st, port in ((self.test, 18080), (self.prod, 18081)):
            container.update_config(st, {
                "runtime": "docker", "ssh_host": "192.0.2.183", "ssh_user": "runner",
                "ssh_host_key": HOST_KEY, "image_repository": "team/jakarta-pilot",
                "container_name": f"pilot-{st.role.lower()}", "network": "pilot-net",
                "host_port": port, "container_port": 8080, "health_path": "/health", "env_vars": {"APP_MODE": "test"},
                "db_jdbc_url": "jdbc:oracle:thin:@//oracle-test:1521/FREEPDB1", "db_user": "PILOT_APP",
                "smoke_routes": ["/"],
            })
            container.store_secrets(st, private_key=PRIVATE_KEY, db_password=DB_PASSWORD, secret_env={})
        self.rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Container Rel", status="READY")
        # Grüner Testlauf als Voraussetzung für Prod
        with (
            patch.object(services_container, "green_commit", return_value=SHA),
            patch.object(services_container, "resolve_image", return_value={"image": REF1, "source": f"{REPO}:sha-{SHA[:12]}"}),
        ):
            deploy_release(self.rel, self.test)
        job_id, = self.started.pop()
        services_container.run_job(job_id, worker=FakeWorker())

    def test_container_prod_closes_tasks_when_requested_and_not_on_failure(self):
        t_merged = Task.objects.create(
            project=self.project, release=self.rel, title="Container Gemergt",
            status="DONE", forgejo_pr_number=80, forgejo_pr_merged=True,
        )
        t_no_proof = Task.objects.create(
            project=self.project, release=self.rel, title="Container Ohne Nachweis",
            status="APPROVED", forgejo_pr_merged=False,
        )

        # 1) Fehlschlag trotz close_tasks=True -> nichts schließen
        self.host.health["/health"] = 500
        out = deploy_release(self.rel, self.prod, close_tasks=True)
        self.assertTrue(out.success, out.message)
        job_id, = self.started.pop()
        failed_job = services_container.run_job(job_id, worker=FakeWorker())
        self.assertEqual(failed_job.status, "FAILED")
        t_merged.refresh_from_db()
        t_no_proof.refresh_from_db()
        self.assertEqual(t_merged.status, "DONE")
        self.assertEqual(t_no_proof.status, "APPROVED")

        # 2) Erfolg mit close_tasks=True -> gemergt CLOSED, ohne Nachweis gemeldet
        self.host.health["/health"] = 200
        out = deploy_release(self.rel, self.prod, close_tasks=True)
        self.assertTrue(out.success, out.message)
        job_id, = self.started.pop()
        ok_job = services_container.run_job(job_id, worker=FakeWorker())
        self.assertEqual(ok_job.status, "DONE")
        t_merged.refresh_from_db()
        t_no_proof.refresh_from_db()
        self.assertEqual(t_merged.status, "CLOSED")
        self.assertEqual(t_no_proof.status, "APPROVED")
        self.assertIn("1 Task auf Geschlossen gesetzt", ok_job.message)
        self.assertIn(f"{t_no_proof.task_key}, kein Merge-Nachweis", ok_job.message)

    def test_container_prod_without_close_tasks_keeps_done_behavior(self):
        t_approved = Task.objects.create(
            project=self.project, release=self.rel, title="Container Approved",
            status="APPROVED", forgejo_pr_number=81, forgejo_pr_merged=True,
        )
        out = deploy_release(self.rel, self.prod, close_tasks=False)
        self.assertTrue(out.success, out.message)
        job_id, = self.started.pop()
        ok_job = services_container.run_job(job_id, worker=FakeWorker())
        self.assertEqual(ok_job.status, "DONE")
        t_approved.refresh_from_db()
        self.assertEqual(t_approved.status, "DONE")


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    FORGEJO_API_TOKEN="",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
    WORKER_HOST="192.0.2.183",
)
class ProdCloseTasksApexTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.started = []
        bg = patch.object(services_apex, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.project = Project.objects.create(
            name="KIV", git_url="http://192.0.2.221:3030/team/kiv.git", repo_path="/home/runner/repos/kiv",
        )
        common = dict(project=self.project, deploy_kind="apex", apex_db_user="ADMIN", apex_app_id=100, apex_workspace="TW")
        self.test = ProjectStage.objects.create(name="apextest", stage_type="staging", role="TEST", **common)
        self.prod = ProjectStage.objects.create(name="apexprod", stage_type="production", role="PROD", **common)
        for st in (self.test, self.prod):
            apex.store_credentials(st, db_password="Geheim-123", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="APEX Rel", status="READY")
        ApexJob.objects.create(
            stage=self.test, kind="IMPORT", status="DONE", commit_sha=SHA, release=self.rel, finished_at=timezone.now(),
        )

    def _run(self, replies):
        job_id, params = self.started.pop()
        with patch.object(services_apex.requests, "post", side_effect=replies):
            return services_apex.run_job(job_id, params, worker=FakeWorker())

    def test_apex_prod_closes_only_when_verified_and_close_tasks_true(self):
        t_merged = Task.objects.create(
            project=self.project, release=self.rel, title="APEX Gemergt",
            status="APPROVED", forgejo_pr_number=90, forgejo_pr_merged=True,
        )
        t_dummy = Task.objects.create(
            project=self.project, release=self.rel, title="APEX Dummy",
            status="APPROVED", ui_phase=Task.UiPhase.DUMMY, forgejo_pr_merged=True,
        )

        # 1) Fehlschlag -> bleibt APPROVED
        self.assertTrue(deploy_release(self.rel, self.prod, close_tasks=True).success)
        failed = self._run([_response({"success": True}), _response({"success": False, "message": "ORA-20001"})])
        self.assertEqual(failed.status, "FAILED")
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "APPROVED")

        # 2) Unbestätigte Version (UNVERIFIED) -> nicht schließen
        self.assertTrue(deploy_release(self.rel, self.prod, close_tasks=True).success)
        unverified = self._run([
            _response({"success": True}),
            _response({"success": True, "message": "eingespielt", "app_version": "0.9", "commit": SHA}),
        ])
        self.assertEqual(unverified.status, "DONE")
        t_merged.refresh_from_db()
        self.assertEqual(t_merged.status, "APPROVED")

        # 3) Bestätigte Version mit close_tasks=True -> gemergt CLOSED, Dummy gemeldet
        self.assertTrue(deploy_release(self.rel, self.prod, close_tasks=True).success)
        ok = self._run([
            _response({"success": True}),
            _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA}),
        ])
        self.assertEqual(ok.status, "DONE")
        t_merged.refresh_from_db()
        t_dummy.refresh_from_db()
        self.assertEqual(t_merged.status, "CLOSED")
        self.assertEqual(t_dummy.status, "APPROVED")
        self.assertIn("1 Task auf Geschlossen gesetzt", ok.message)
        self.assertIn(f"{t_dummy.task_key}, Dummy-Phase", ok.message)

    def test_apex_prod_without_close_tasks_keeps_done_behavior(self):
        t_approved = Task.objects.create(
            project=self.project, release=self.rel, title="APEX Approved",
            status="APPROVED", forgejo_pr_number=91, forgejo_pr_merged=True,
        )
        self.assertTrue(deploy_release(self.rel, self.prod, close_tasks=False).success)
        ok = self._run([
            _response({"success": True}),
            _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA}),
        ])
        self.assertEqual(ok.status, "DONE")
        t_approved.refresh_from_db()
        self.assertEqual(t_approved.status, "DONE")
