"""TW-177 PR 3: Release auf APEX-Stages mit Versions-Nachweis, Export als PR, Lebenszeichen."""
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.projects import apex, secret_box, services_apex
from apps.projects.models import Project, ProjectRelease, ProjectStage, ReleaseStageDeployment
from apps.projects.models_apex import ApexJob
from apps.projects.services_release_deploy import deploy_release
from apps.projects.tests_apex_jobs import FakeWorker, _response
from apps.projects.tests_apex_stage import KEY, make_wallet

SHA = "b" * 40


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
    WORKER_HOST="192.0.2.183",
)
class ApexReleaseTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        services_apex._keepalive_last["at"] = 0.0
        self.started = []
        bg = patch.object(services_apex, "run_in_background", lambda fn, *args: self.started.append(args))
        bg.start()
        self.addCleanup(bg.stop)
        self.project = Project.objects.create(name="Demo-verzeichnis", git_url="http://192.0.2.221:3030/team/kiv.git",
                                              repo_path="/home/runner/repos/kiv")
        common = dict(project=self.project, deploy_kind="apex", apex_db_user="ADMIN", apex_app_id=100, apex_workspace="TW")
        self.test = ProjectStage.objects.create(name="apextest", stage_type="staging", role="TEST", **common)
        self.prod = ProjectStage.objects.create(name="apexprod", stage_type="production", role="PROD", **common)
        for st in (self.test, self.prod):
            apex.store_credentials(st, db_password="Geheim-123", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Erste Version", status="READY")

    def _run(self, replies):
        job_id, params = self.started.pop()
        with patch.object(services_apex.requests, "post", side_effect=replies) as post:
            job = services_apex.run_job(job_id, params, worker=FakeWorker())
        return job, post

    def test_prod_needs_a_successful_test_import_first(self):
        out = deploy_release(self.rel, self.prod)
        self.assertFalse(out.success)
        self.assertIn("Teststage", out.message)
        self.assertFalse(ReleaseStageDeployment.objects.exists())

    def test_test_then_prod_same_commit_with_version_proof(self):
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            out = deploy_release(self.rel, self.test)
        self.assertTrue(out.success, out.message)
        self.assertEqual(out.outcome, "UNVERIFIED")
        job, post = self._run([_response({"success": True}),
                               _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA})])
        self.assertEqual(post.call_args.kwargs["json"]["version"], "1.0.0")
        dep = ReleaseStageDeployment.objects.get(stage=self.test)
        self.assertEqual(dep.status, "CONFIRMED")
        self.assertEqual(dep.image_refs, {"apex-commit": SHA, "apex-app-version": "1.0.0", "apex-app-id": "100"})
        # Die Release-Liste muss sich laden lassen (Refs sind {Name: Text})
        res = self.client.get(f"/api/v1/projects/{self.project.id}/releases/")
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.rel.refresh_from_db()
        self.assertEqual(self.rel.status, "DEPLOYED_TEST")

        # Prod nimmt genau den Commit, der auf Test lief – ohne erneut main zu fragen
        with patch.object(services_apex, "green_main_commit", side_effect=AssertionError("nicht main fragen")):
            out = deploy_release(self.rel, self.prod)
        self.assertTrue(out.success, out.message)
        job, post = self._run([_response({"success": True}),
                               _response({"success": True, "message": "eingespielt", "app_version": "0.9", "commit": SHA})])
        self.assertEqual(post.call_args.kwargs["json"]["commit"], SHA)
        dep = ReleaseStageDeployment.objects.get(stage=self.prod)
        self.assertEqual(dep.status, "UNVERIFIED")  # Version passt nicht -> nicht bestätigt
        self.assertIn("nicht bestätigt", job.message)
        self.rel.refresh_from_db()
        self.prod.refresh_from_db()
        self.assertEqual((self.rel.status, self.rel.prod_commit_sha, self.prod.current_release_version), ("DEPLOYED_PROD", SHA, "1.0.0"))

    def test_failed_import_leaves_no_pending_attempt(self):
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            deploy_release(self.rel, self.test)
        job, _ = self._run([_response({"success": True}), _response({"success": False, "message": "ORA-20001"})])
        self.assertEqual(job.status, "FAILED")
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        self.rel.refresh_from_db()
        self.assertEqual(self.rel.status, "READY")

    def test_export_creates_branch_job_and_pr(self):
        res = self.client.post(f"/api/v1/apex/stages/{self.test.id}/export", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{self.prod.id}/export", content_type="application/json").status_code, 400)
        job_id, params = self.started[-1]
        self.assertTrue(params["branch"].startswith("apex/export-apextest-"))
        with override_settings(FORGEJO_API_TOKEN="t", FORGEJO_BASE_URL="http://192.0.2.221:3030"):
            job, post = self._run([
                _response({"success": True, "changed": True, "branch": params["branch"], "commit": SHA, "files": ["apex/app.apx"]}),
                _response({"html_url": "http://192.0.2.221:3030/team/kiv/pulls/1", "number": 1}, 201),
            ])
        self.assertEqual(job.status, "DONE")
        self.assertEqual(job.result["pr_number"], 1)
        self.assertTrue(post.call_args_list[1].args[0].endswith("/repos/team/kiv/pulls"))
        self.assertIn("pulls/1", job.message)

    def test_keepalive_pings_idle_stages_only(self):
        ApexJob.objects.create(stage=self.prod, kind="PING", status="DONE", finished_at=timezone.now())
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_000_000), 1)
        self.assertEqual(ApexJob.objects.filter(stage=self.test, kind="PING").count(), 1)
        # Innerhalb von 10 Minuten keine neue Prüfung; danach kein erneuter Versuch binnen 6 Stunden
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_000_100), 0)
        ApexJob.objects.filter(stage=self.test).update(status="FAILED")
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_001_000), 0)
        ApexJob.objects.filter(stage=self.test).update(created_at=timezone.now() - timedelta(hours=7))
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_002_000), 1)

    def test_keepalive_rests_during_maintenance(self):
        from apps.ai_assistant import maintenance

        maintenance.begin("Update")
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_000_000), 0)
        maintenance.end()
        self.assertEqual(services_apex.keepalive_tick(now_ts=10_000_000), 2)

    def test_keepalive_can_be_switched_off(self):
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.apex_keepalive_days = 0
        cfg.save()
        self.assertEqual(services_apex.keepalive_tick(now_ts=20_000_000), 0)


    def test_release_gate_offers_apex_stages(self):
        from apps.projects.services_release_gate import release_gate

        gate = {g["name"]: g for g in release_gate(self.rel, [self.test, self.prod])["stages"]}
        self.assertTrue(gate["apextest"]["allowed"], gate["apextest"])
        self.assertTrue(gate["apextest"]["can_mark_tasks_done"])
        self.assertEqual(gate["apextest"]["mark_tasks_done_reason"], "")
        self.assertIn("DB-Skripte", gate["apextest"]["note"])
        self.assertFalse(gate["apexprod"]["allowed"])
        self.assertIn("Teststage", gate["apexprod"]["reason"])
        ApexJob.objects.create(stage=self.test, kind="IMPORT", status="DONE", commit_sha=SHA, release=self.rel,
                               finished_at=timezone.now())
        gate = {g["name"]: g for g in release_gate(self.rel, [self.test, self.prod])["stages"]}
        self.assertTrue(gate["apexprod"]["allowed"], gate["apexprod"])
        self.assertIn(SHA[:12], gate["apexprod"]["note"])

    def test_test_deploy_marks_approved_tasks_done_only_when_verified_and_requested(self):
        from apps.tasks.models import Task

        approved = Task.objects.create(project=self.project, release=self.rel, title="Freigegeben", status="APPROVED")
        # 1) Unbestätigte App-Version trotz mark_tasks_done=True -> bleibt APPROVED
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            out = deploy_release(self.rel, self.test, mark_tasks_done=True)
        self.assertTrue(out.success, out.message)
        self._run([_response({"success": True}),
                   _response({"success": True, "message": "eingespielt", "app_version": "0.9", "commit": SHA})])
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")

        # 2) Bestätigte App-Version mit mark_tasks_done=False -> bleibt APPROVED
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            deploy_release(self.rel, self.test, mark_tasks_done=False)
        self._run([_response({"success": True}),
                   _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA})])
        approved.refresh_from_db()
        self.assertEqual(approved.status, "APPROVED")

        # 3) Bestätigte App-Version mit mark_tasks_done=True -> wird DONE
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            deploy_release(self.rel, self.test, mark_tasks_done=True)
        job, _ = self._run([_response({"success": True}),
                            _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA})])
        approved.refresh_from_db()
        self.assertEqual(approved.status, "DONE")
        self.assertIn("1 Task auf DONE gesetzt", job.message)


    def test_release_list_tolerates_old_nested_refs(self):
        ReleaseStageDeployment.objects.create(release=self.rel, stage=self.test, stage_role="TEST",
                                              source_image_refs={"apex": {"commit": SHA}}, image_refs={"apex": {"commit": SHA}})
        res = self.client.get(f"/api/v1/projects/{self.project.id}/releases/")
        self.assertEqual(res.status_code, 200, res.content[:300])
        dep = res.json()[0]["stage_deployments"][0]
        self.assertIn(SHA, dep["source_image_refs"]["apex"])


    def _smoke_ready(self):
        self.test.target_url = "https://x-apextest.adb.eu-frankfurt-1.oraclecloudapps.com/ords/r/tw_test/kiv/"
        self.test.save()
        apex.store_credentials(self.test, test_user="TESTER", test_password="Test-Geheim-1")

    def test_smoke_runs_after_import_on_test_and_gates_prod(self):
        self._smoke_ready()
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            deploy_release(self.rel, self.test)
        self._run([_response({"success": True}),
                   _response({"success": True, "message": "eingespielt", "app_version": "1.0.0", "commit": SHA})])
        smoke = ApexJob.objects.get(kind="SMOKE")
        self.assertEqual((smoke.stage_id, smoke.commit_sha, smoke.status), (self.test.id, SHA, "RUNNING"))
        # Prod wartet auf einen grünen Smoke-Test
        out = deploy_release(self.rel, self.prod)
        self.assertFalse(out.success)
        self.assertIn("Smoke-Test", out.message)
        job, post = self._run([_response({"success": False, "message": "Smoke-Test: 1 Befund", "findings": [{"page": "home", "kind": "ora", "detail": "ORA-00942"}]})])
        sent = post.call_args.kwargs["json"]
        self.assertEqual((sent["username"], sent["password"]), ("TESTER", "Test-Geheim-1"))
        self.assertNotIn("Test-Geheim", str(job.result))
        self.assertIn("nicht grün", deploy_release(self.rel, self.prod).message)
        ApexJob.objects.filter(id=job.id).update(status="DONE")
        self.assertTrue(deploy_release(self.rel, self.prod).success)

    def test_smoke_needs_target_url_and_test_user(self):
        res = self.client.post(f"/api/v1/apex/stages/{self.test.id}/smoke", content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self._smoke_ready()
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{self.test.id}/smoke", content_type="application/json").status_code, 202)
        status = self.client.get(f"/api/v1/apex/stages/{self.test.id}").json()
        self.assertEqual((status["test_user"], status["test_password_set"], status["smoke_ready"]), ("TESTER", True, True))
        self.assertNotIn("Test-Geheim", str(status))


    def test_failed_smoke_is_reported_to_the_task_of_the_commit(self):
        from apps.collaboration.models import Comment
        from apps.tasks.models import Task

        task = Task.objects.create(title="T3 Übersicht", project=self.project)
        self._smoke_ready()
        job = services_apex.start(self.test, "SMOKE", commit=SHA)
        prs = [{"number": 7, "title": f"feat({task.task_key}): Seite 1", "merged": True, "merge_commit_sha": SHA, "head": {"sha": "c" * 40}},
               {"number": 8, "title": "feat(TW-99999): anderes", "merged": True, "merge_commit_sha": "d" * 40, "head": {"sha": "e" * 40}}]
        with override_settings(FORGEJO_API_TOKEN="t", FORGEJO_BASE_URL="http://192.0.2.221:3030"), \
             patch.object(services_apex.requests, "get", return_value=_response(prs)):
            self._run([_response({"success": False, "message": "Smoke-Test: 1 Befund",
                                  "findings": [{"page": "home", "kind": "ora", "detail": "ORA-00942: Tabelle fehlt"}]})])
            comment = Comment.objects.get(task=task)
            self.assertIn("ORA-00942", comment.content)
            self.assertIn("Smoke-Test", comment.content)
            # derselbe Auftrag meldet nicht doppelt
            services_apex.report_failure_to_tasks(ApexJob.objects.get(id=job.id))
        self.assertEqual(Comment.objects.filter(task=task).count(), 1)
        self.assertEqual(ApexJob.objects.get(id=job.id).result["reported_to"], [task.task_key])

    def test_apex_release_deploy_records_covered_task_ids_on_test_and_prod(self):
        from apps.tasks.models import Task

        merged = Task.objects.create(
            project=self.project, release=self.rel, title="Gemergt", status="APPROVED", forgejo_pr_merged=True,
        )
        unmerged = Task.objects.create(
            project=self.project, release=self.rel, title="Offen", status="IN_PROGRESS", forgejo_pr_merged=False,
        )
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            self.assertTrue(deploy_release(self.rel, self.test).success)
        self._run([_response({"success": True}),
                   _response({"success": True, "message": "ok", "app_version": "1.0.0", "commit": SHA})])
        test_dep = ReleaseStageDeployment.objects.get(stage=self.test)
        self.assertEqual(test_dep.covered_task_ids, [str(merged.pk)])

        Task.objects.filter(pk=unmerged.pk).update(forgejo_pr_merged=True, status="APPROVED")
        with patch.object(services_apex, "green_main_commit", side_effect=AssertionError("nicht main fragen")):
            self.assertTrue(deploy_release(self.rel, self.prod).success)
        self._run([_response({"success": True}),
                   _response({"success": True, "message": "ok", "app_version": "1.0.0", "commit": SHA})])
        prod_dep = ReleaseStageDeployment.objects.get(stage=self.prod)
        # Prod spielt genau den auf Test gelaufenen Commit ein – der später gemergte Task ist dort nicht enthalten
        self.assertEqual(prod_dep.covered_task_ids, [str(merged.pk)])
