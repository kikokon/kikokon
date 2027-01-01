"""TW-177 PR 2: APEX-Aufträge an den Worker (asynchron) und die SQLcl-Routen des Workers."""
import base64
import importlib.util
import shutil
import io
import os
import subprocess
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.projects import apex, secret_box, services_apex
from apps.projects.models import Project, ProjectStage
from apps.projects.models_apex import ApexJob
from apps.projects.tests_apex_stage import KEY, make_wallet
from config.private_markers import private_only

SHA = "a" * 40
SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


class FakeWorker:
    base_url = "http://192.0.2.183:8099"

    def get_status(self, timeout=1.0):
        return {"is_awake": True, "capabilities": ["apex"]}

    def wake(self, **kwargs):  # pragma: no cover - nicht gebraucht
        return {"is_awake": True}


def _response(data, status=200):
    resp = MagicMock(status_code=status)
    resp.json.return_value = data
    return resp


@override_settings(
    INSTANCE_MODE="raspberry-pi",
    KIKOKON_API_TOKEN="",
    DEPLOY_ALLOWED_HOSTS=["192.0.2.183", "watchtower"],
    WORKER_HOST="192.0.2.183",
)
class ApexJobTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        env = patch.dict(os.environ, {secret_box.KEY_ENV: KEY})
        env.start()
        self.addCleanup(env.stop)
        self.project = Project.objects.create(name="Demo-verzeichnis", git_url="http://192.0.2.221:3030/team/kiv.git",
                                              repo_path="/home/runner/repos/kiv")
        self.stage = ProjectStage.objects.create(
            project=self.project, name="apextest", stage_type="staging", deploy_kind="apex",
            apex_db_user="ADMIN", apex_app_id=100, apex_workspace="TW_TEST", apex_parsing_schema="TW_TEST",
        )
        apex.store_credentials(self.stage, db_password="Sehr-Geheim-1", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        self.started = []
        patcher = patch.object(services_apex, "run_in_background", lambda fn, *args: self.started.append(args))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_ping_runs_in_background_and_stores_result_without_secrets(self):
        res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/ping", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual(res.json()["status"], "RUNNING")
        job_id, params = self.started[0]
        with patch.object(services_apex.requests, "post", return_value=_response(
            {"success": True, "message": "Verbunden: DB 23.26, APEX 26.2.1", "db_version": "23.26", "output": "ok"},
        )) as post:
            job = services_apex.run_job(job_id, params, worker=FakeWorker())
        self.assertEqual((job.status, job.message), ("DONE", "Verbunden: DB 23.26, APEX 26.2.1"))
        url, sent = post.call_args.args[0], post.call_args.kwargs["json"]
        self.assertTrue(url.endswith("/apex/ping"))
        self.assertEqual(sent["connection"]["db_password"], "Sehr-Geheim-1")
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(base64.b64decode(sent["connection"]["wallet_zip_b64"]))))
        stored = ApexJob.objects.get(id=job_id)
        self.assertNotIn("Geheim", str(stored.result) + stored.output + stored.message)
        status = self.client.get(f"/api/v1/apex/stages/{self.stage.id}").json()
        self.assertEqual(status["jobs"]["ping"]["status"], "DONE")

    def test_only_one_job_per_stage_and_missing_settings(self):
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{self.stage.id}/ping", content_type="application/json").status_code, 202)
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{self.stage.id}/ping", content_type="application/json").status_code, 409)
        other = ProjectStage.objects.create(project=self.project, name="leer", deploy_kind="apex")
        res = self.client.post(f"/api/v1/apex/stages/{other.id}/ping", content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("DB-Passwort", res.json()["detail"])
        docker = ProjectStage.objects.create(project=self.project, name="docker")
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{docker.id}/ping", content_type="application/json").status_code, 400)

    def test_import_validates_first_and_stops_on_errors(self):
        job = services_apex.start(self.stage, "IMPORT", commit=SHA)
        with patch.object(services_apex.requests, "post", return_value=_response(
            {"success": False, "message": "apex validate meldet Fehler.", "output": "ERROR page 3"},
        )) as post:
            job = services_apex.run_job(job.id, {}, worker=FakeWorker())
        self.assertEqual(job.status, "FAILED")
        self.assertIn("Vor dem Einspielen", job.message)
        self.assertEqual(post.call_count, 1)
        self.assertTrue(post.call_args.args[0].endswith("/apex/validate"))
        self.assertNotIn("connection", post.call_args.kwargs["json"])

    def test_import_success_marks_stage(self):
        job = services_apex.start(self.stage, "IMPORT", commit=SHA)
        replies = [_response({"success": True, "message": "ok"}),
                   _response({"success": True, "message": "Eingespielt: 01_datenmodell.sql.", "applied": ["01_datenmodell.sql"]}),
                   _response({"success": True, "message": "eingespielt", "app_version": "", "commit": SHA})]
        with patch.object(services_apex.requests, "post", side_effect=replies) as post:
            job = services_apex.run_job(job.id, {}, worker=FakeWorker())
        self.assertEqual(job.status, "DONE")
        routes = [c.args[0].rsplit("/apex/", 1)[1] for c in post.call_args_list]
        self.assertEqual(routes, ["validate", "dbscripts", "import"])
        db_payload = post.call_args_list[1].kwargs["json"]
        self.assertEqual((db_payload["commit"], db_payload["parsing_schema"], db_payload["db_dir"]), (SHA, "TW_TEST", "db"))
        self.assertEqual(job.result["dbscripts_applied"], ["01_datenmodell.sql"])
        sent = post.call_args.kwargs["json"]
        self.assertEqual((sent["commit"], sent["app_id"], sent["workspace"], sent["source_dir"]), (SHA, 100, "TW_TEST", "apex"))
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.deployed_image, f"apex:{SHA[:12]}")

    def test_failed_db_script_stops_before_the_app_import(self):
        job = services_apex.start(self.stage, "IMPORT", commit=SHA)
        replies = [_response({"success": True}),
                   _response({"success": False, "message": "01_datenmodell.sql fehlgeschlagen (Exit 1)", "failed": "01_datenmodell.sql",
                              "output": "ORA-00955"})]
        with patch.object(services_apex.requests, "post", side_effect=replies) as post:
            job = services_apex.run_job(job.id, {}, worker=FakeWorker())
        self.assertEqual(post.call_count, 2)
        self.assertEqual(job.status, "FAILED")
        self.assertIn("DB-Skripte", job.message)
        self.assertIn("ORA-00955", job.output)

    def test_db_scripts_button_only_on_test_stages(self):
        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/dbscripts", data="{}", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual((res.json()["kind"], res.json()["commit_sha"]), ("DBSCRIPTS", SHA))
        prod = ProjectStage.objects.create(project=self.project, name="apexprod", stage_type="production", role="PROD",
                                           deploy_kind="apex", apex_parsing_schema="TW_PROD")
        res = self.client.post(f"/api/v1/apex/stages/{prod.id}/dbscripts", data="{}", content_type="application/json")
        self.assertEqual(res.status_code, 400)

    def test_prepare_schema_job(self):
        res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/prepare-schema", content_type="application/json")
        self.assertEqual(res.status_code, 202, res.content)
        job_id, params = self.started[-1]
        with patch.object(services_apex.requests, "post", return_value=_response({"success": True, "message": "Schema vorbereitet"})) as post:
            job = services_apex.run_job(job_id, params, worker=FakeWorker())
        self.assertEqual(job.status, "DONE")
        sent = post.call_args.kwargs["json"]
        self.assertTrue(post.call_args.args[0].endswith("/apex/prepare-schema"))
        self.assertEqual((sent["workspace"], sent["parsing_schema"]), ("TW_TEST", "TW_TEST"))
        leer = ProjectStage.objects.create(project=self.project, name="ohne-schema", deploy_kind="apex")
        self.assertEqual(self.client.post(f"/api/v1/apex/stages/{leer.id}/prepare-schema", content_type="application/json").status_code, 400)

    def test_inactive_stage_blocks_writing_apex_endpoints_and_direct_calls_but_allows_readonly(self):
        from apps.projects.models import ProjectRelease, ReleaseStageDeployment

        prod = ProjectStage.objects.create(
            project=self.project, name="apexprod", stage_type="production", role="PROD", deploy_kind="apex",
            apex_db_user="ADMIN", apex_app_id=101, apex_workspace="TW_PROD", apex_parsing_schema="TW_PROD",
        )
        apex.store_credentials(prod, db_password="Sehr-Geheim-2", wallet_bytes=make_wallet(), wallet_filename="w.zip")
        rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Release 1", status="READY")
        jobs_before = ApexJob.objects.count()

        with patch.object(services_apex, "green_main_commit", side_effect=AssertionError("darf main nicht abfragen")):
            for stage in (self.stage, prod):
                ProjectStage.objects.filter(pk=stage.pk).update(is_active=False)
                stage.refresh_from_db()
                with self.subTest(role=stage.role):
                    res = self.client.post(f"/api/v1/apex/stages/{stage.id}/dbscripts", data="{}", content_type="application/json")
                    self.assertEqual(res.status_code, 409, res.content[:300])
                    self.assertIn("inaktiv", res.json()["detail"])

                    res = self.client.post(f"/api/v1/apex/stages/{stage.id}/prepare-schema", content_type="application/json")
                    self.assertEqual(res.status_code, 409, res.content[:300])
                    self.assertIn("inaktiv", res.json()["detail"])

                    for kind, kwargs in (("IMPORT", {"commit": SHA}), ("DBSCRIPTS", {"commit": SHA}), ("PREPARE", {})):
                        with self.assertRaises(services_apex.ApexJobError) as ctx:
                            services_apex.start(stage, kind, **kwargs)
                        self.assertEqual(ctx.exception.status, 409)
                        self.assertIn("inaktiv", str(ctx.exception))

                    with self.assertRaises(services_apex.ApexJobError) as ctx:
                        services_apex.start_db_scripts(stage)
                    self.assertEqual(ctx.exception.status, 409)
                    self.assertIn("inaktiv", str(ctx.exception))

                    test_deploy = services_apex.start_test_deploy(stage)
                    self.assertFalse(test_deploy["success"])
                    self.assertIn("inaktiv", test_deploy["message"])

                    rel_deploy = services_apex.release_deploy(rel, stage)
                    self.assertFalse(rel_deploy["success"])
                    self.assertEqual(rel_deploy["outcome"], "FAILED")
                    self.assertIn("inaktiv", rel_deploy["message"])

        self.assertEqual(ApexJob.objects.count(), jobs_before)
        self.assertFalse(ReleaseStageDeployment.objects.exists())
        self.assertEqual(self.started, [])

        # Nur-lesende APEX-Prüfungen bleiben auch bei inaktiver Stage möglich
        ping_res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/ping", content_type="application/json")
        self.assertEqual(ping_res.status_code, 202, ping_res.content[:300])
        job_id, params = self.started.pop()
        with patch.object(services_apex.requests, "post", return_value=_response({"success": True, "message": "Verbunden"})):
            job = services_apex.run_job(job_id, params, worker=FakeWorker())
        self.assertEqual(job.status, "DONE")

        val_res = self.client.post(
            f"/api/v1/apex/stages/{self.stage.id}/validate",
            data=f'{{"commit": "{SHA}"}}',
            content_type="application/json",
        )
        self.assertEqual(val_res.status_code, 202, val_res.content[:300])
        job_id, params = self.started.pop()
        with patch.object(services_apex.requests, "post", return_value=_response({"success": True, "message": "ok"})):
            job = services_apex.run_job(job_id, params, worker=FakeWorker())
        self.assertEqual(job.status, "DONE")

        exp_res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/export", content_type="application/json")
        self.assertEqual(exp_res.status_code, 202, exp_res.content[:300])

    def test_deactivation_before_writing_apex_job_execution_aborts_cleanly(self):
        from apps.projects.models import ProjectRelease, ReleaseStageDeployment

        rel = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Release 1", status="READY")
        for kind in ("IMPORT", "DBSCRIPTS", "PREPARE"):
            ProjectStage.objects.filter(pk=self.stage.pk).update(is_active=True)
            self.stage.refresh_from_db()
            with self.subTest(kind=kind):
                if kind == "IMPORT":
                    with patch.object(services_apex, "green_main_commit", return_value=SHA):
                        out = services_apex.release_deploy(rel, self.stage)
                    self.assertTrue(out["success"], out)
                elif kind == "DBSCRIPTS":
                    res = self.client.post(
                        f"/api/v1/apex/stages/{self.stage.id}/dbscripts",
                        data=f'{{"commit": "{SHA}"}}',
                        content_type="application/json",
                    )
                    self.assertEqual(res.status_code, 202, res.content[:300])
                else:
                    res = self.client.post(f"/api/v1/apex/stages/{self.stage.id}/prepare-schema", content_type="application/json")
                    self.assertEqual(res.status_code, 202, res.content[:300])

                job_id, params = self.started.pop()
                ProjectStage.objects.filter(pk=self.stage.pk).update(is_active=False)
                with patch.object(services_apex.requests, "post") as post, \
                     patch.object(services_apex, "report_failure_to_tasks") as report:
                    job = services_apex.run_job(job_id, params, worker=FakeWorker())
                self.assertEqual(job.status, "FAILED")
                self.assertIn("inaktiv", job.message)
                post.assert_not_called()
                report.assert_not_called()

        self.assertFalse(ReleaseStageDeployment.objects.exists())
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.deployed_image, "")

    def test_apex_projects_get_the_apexlang_skill_in_every_prompt(self):
        from apps.ai_assistant.skills_registry import build_augmented_system_prompt

        prompt = build_augmented_system_prompt("Basis", project=self.project, skill_id="test-driven-development")
        self.assertIn("APEXLANG", prompt)
        self.assertIn("tw-apexlang-meta", prompt)
        other = Project.objects.create(name="Ohne APEX")
        self.assertNotIn("tw-apexlang-meta", build_augmented_system_prompt("Basis", project=other, skill_id="none"))
        # gewählter Skill apexlang erscheint nur einmal
        self.assertEqual(build_augmented_system_prompt("B", project=self.project, skill_id="apexlang").count("tw-apexlang-meta types"), 1)

    def test_stale_running_jobs_expire(self):
        job = ApexJob.objects.create(stage=self.stage, kind="PING")
        ApexJob.objects.filter(id=job.id).update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(services_apex.expire_stale(), 1)
        self.assertEqual(ApexJob.objects.get(id=job.id).status, "FAILED")

    def test_stage_deploy_button_imports_green_main(self):
        from apps.projects.services_release_deploy import execute_stage_deploy

        with patch.object(services_apex, "green_main_commit", return_value=SHA):
            out = execute_stage_deploy(self.stage)
        self.assertTrue(out.success, out.message)
        self.assertEqual(ApexJob.objects.get().kind, "IMPORT")
        self.stage.role = "PROD"
        self.assertFalse(services_apex.start_test_deploy(self.stage)["success"])

    def test_red_main_is_not_deployed(self):
        with override_settings(FORGEJO_API_TOKEN="t", FORGEJO_BASE_URL="http://192.0.2.221:3030"):
            with patch.object(services_apex.requests, "get", side_effect=[
                _response({"commit": {"id": SHA}}), _response({"state": "failure", "statuses": [{"status": "failure"}]}),
            ]):
                res = services_apex.start_test_deploy(self.stage)
        self.assertFalse(res["success"])
        self.assertIn("rot", res["message"])
        self.assertFalse(ApexJob.objects.exists())

    def test_verify_runs_add_apex_validate(self):
        from apps.ai_assistant.verify_runs import APEX_VALIDATE_BIN, commands_for

        from apps.tasks.models import Task

        task = Task(project=self.project)
        self.project.verify_commands = "npm test"
        self.assertEqual(commands_for(task), ["npm test", f"{APEX_VALIDATE_BIN} apex"])
        self.stage.deploy_kind = "docker"
        self.stage.save()
        self.assertEqual(commands_for(task), ["npm test"])


def _load_worker_module():
    spec = importlib.util.spec_from_file_location("imac_worker_apex_routes_test", SCRIPTS / "imac_worker_apex_routes.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WorkerApexRoutesTests(SimpleTestCase):
    def setUp(self):
        import tempfile

        self.mod = _load_worker_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mod.WORK_ROOT = Path(self.tmp.name) / "work"
        sql = Path(self.tmp.name) / "tw-sql"
        sql.write_text("#!/bin/sh\n")
        sql.chmod(0o755)
        self.mod.SQL_BIN = str(sql)
        self.conn = {"tns_alias": "apextest_low", "db_user": "ADMIN", "db_password": "Pw-Geheim-1",
                     "wallet_zip_b64": base64.b64encode(make_wallet()).decode()}

    def test_preview_delete_checks_ownership_in_workspace_before_removing_app(self):
        body = {"connection": self.conn, "app_id": 9100, "workspace": "TW_TEST", "preview_key": "b" * 32}
        with patch.object(self.mod, "_run_sql", return_value=(0, "TW_PREVIEW_DELETED\n")) as sql:
            response = self.mod.HANDLERS["/apex/preview/delete"](body)[1]
        script = sql.call_args.args[0]
        self.assertTrue(response["success"])
        self.assertIn("apex_instance_admin.remove_application(9100)", script)
        self.assertIn("TWPR-" + "B" * 32, script)
        self.assertLess(script.index("raise_application_error"), script.index("remove_application"))

    def test_build_options_are_selected_by_stage_without_changing_other_options(self):
        lines = "\n".join(self.mod._build_option_lines(
            9100, "TW_TEST", {"dummy_mode": "list", "dummy_task_numbers": [12, 42]},
        ))
        self.assertIn("apex_util.set_workspace(p_workspace => 'TW_TEST')", lines)
        self.assertIn("apex_application_admin.set_build_option_status", lines)
        self.assertIn("in ('12', '42')", lines)
        self.assertIn("EXCLUDE", lines)

    def test_apex_feedback_option_is_only_included_for_previews(self):
        for mode, status in (("all", "INCLUDE"), ("list", "EXCLUDE"), ("off", "EXCLUDE")):
            with self.subTest(mode=mode):
                sql = "\n".join(self.mod._build_option_lines(9100, "TW_TEST", {"dummy_mode": mode}))
                self.assertIn("when opt.is_preview = 1 then '" + status + "'", sql)
                self.assertIn("tw_preview", sql)

    @skipUnless(shutil.which("git"), "git fehlt")
    def test_preview_import_uses_its_own_alias_and_validates_the_same_worktree(self):
        repo, sha = self._git_repo({"apex/application.apx": "app X (\n)\n"})
        with patch.object(self.mod, "_worktree", self._fake_worktree(repo)), patch.object(
            self.mod, "_run_sql", side_effect=[(0, ""), (0, "TW_APEX_IMPORT_DONE\n")],
        ) as sql:
            status, body = self.mod.HANDLERS["/apex/preview/import"]({
                "connection": self.conn, "repo_path": str(repo), "commit": sha, "pr_number": 12, "app_id": 9100,
                "workspace": "TW_TEST", "parsing_schema": "TW_TEST", "preview_key": "b" * 32, "dummy_mode": "off",
            })
        self.assertEqual(status, 200)
        self.assertTrue(body["success"], body)
        validate, deploy = (call.args[0] for call in sql.call_args_list)
        self.assertIn("apex validate -input", validate)
        alias = f"TWPR-{'B' * 32}-{sha.upper()}"
        self.assertIn(f" -id 9100 -workspace TW_TEST -schema TW_TEST -alias {alias}", deploy)
        self.assertIn(f"installed_alias <> '{alias}'", deploy)
        self.assertIn("when opt.is_preview = 1 then 'INCLUDE'", deploy)
        self.assertIn("when false then 'INCLUDE' else 'EXCLUDE'", deploy)
        self.assertIn("set_auto_install_sup_obj(false)", deploy)
        self.assertLess(deploy.index("raise_application_error"), deploy.index("apex import"))

    def test_tail_does_not_cut_mid_word(self):
        """TW-228: Git-Fehlermeldungen beginnen nach dem Kürzen mit „…“ und einer ganzen Zeile."""
        out = "\n".join(f"remote: Status: Fehler in Zeile {i} beim Push" for i in range(40))
        cut = self.mod._tail(out, 300)
        self.assertLessEqual(len(cut), 300)
        self.assertTrue(cut.startswith("…\nremote: Status: "), cut[:30])
        self.assertEqual(self.mod._tail(" kurz ", 300), "kurz")
        long_line = " ".join(f"wort{i:03d}" for i in range(100))
        cut = self.mod._tail(long_line, 50)
        self.assertLessEqual(len(cut), 50)
        self.assertTrue(cut.startswith("… wort"), cut)

    def test_ping_feeds_password_via_stdin_scrubs_output_and_removes_wallet(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"], seen["input"], seen["env"] = cmd, kwargs["input"], kwargs["env"]
            wallet = Path(kwargs["cwd"]) / "wallet.zip"
            seen["wallet_mode"] = oct(wallet.stat().st_mode & 0o777)
            seen["dir_mode"] = oct(Path(kwargs["cwd"]).stat().st_mode & 0o777)
            return subprocess.CompletedProcess(cmd, 0, "TW_DB_VERSION=23.26.0\nTW_APEX_VERSION=26.2.1\nconnect Pw-Geheim-1\n", "")

        with patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            status, body = self.mod.apex_ping({"connection": self.conn})
        self.assertEqual(status, 200)
        self.assertTrue(body["success"])
        self.assertEqual((body["db_version"], body["apex_version"]), ("23.26.0", "26.2.1"))
        self.assertNotIn("Pw-Geheim-1", " ".join(seen["cmd"]))
        self.assertIn('connect ADMIN/"Pw-Geheim-1"@apextest_low', seen["input"])
        self.assertNotIn("Pw-Geheim-1", body["output"])
        self.assertEqual((seen["wallet_mode"], seen["dir_mode"]), ("0o600", "0o700"))
        self.assertEqual(list((Path(self.tmp.name) / "work").iterdir()), [])
        self.assertTrue(seen["env"]["HOME"].startswith(str(Path(self.tmp.name) / "work")))

    def test_rejects_bad_input(self):
        for conn in (
            {**self.conn, "db_password": 'a"b'},
            {**self.conn, "tns_alias": "x; rm -rf"},
            {**self.conn, "db_user": "admin/x"},
            {**self.conn, "wallet_zip_b64": "%%%"},
        ):
            status, body = self.mod.apex_ping({"connection": conn})
            self.assertEqual(status, 400, conn)
            self.assertFalse(body["success"])
        status, _ = self.mod.apex_import({"connection": self.conn, "repo_path": "/etc", "commit": SHA, "app_id": 100})
        self.assertEqual(status, 400)
        status, _ = self.mod.apex_import({"connection": self.conn, "repo_path": "/etc", "commit": SHA, "app_id": 100,
                                          "source_dir": "../x"})
        self.assertEqual(status, 400)

    def _git_repo(self, files):
        repo = Path(self.tmp.name) / "repos" / "kiv"
        repo.mkdir(parents=True)
        run = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
        run("init", "-q", "-b", "main")
        for name, content in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(content)
        run("add", "-A")
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
        self.mod.ALLOWED_REPO_ROOTS = (Path(self.tmp.name).resolve() / "repos",)
        return repo, sha

    @skipUnless(shutil.which("git"), "git fehlt")
    def test_db_scripts_runs_only_new_numbered_scripts_and_records_them(self):
        repo, sha = self._git_repo({"db/01_modell.sql": "create table a(x number);\n", "db/02_daten.sql": "insert into a values (1);\n",
                                    "db/02_excel_zu_sql.py": "print(1)\n", "README.md": "x"})
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(kwargs["input"])
            if "TW_APPLIED" in kwargs["input"]:
                return subprocess.CompletedProcess(cmd, 0, f"TW_APPLIED=01_modell.sql:{self.sum01}\n", "")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        import hashlib
        self.sum01 = hashlib.sha256(b"create table a(x number);\n").hexdigest()
        with patch.object(self.mod, "_worktree", self._fake_worktree(repo)), patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            status, body = self.mod.apex_dbscripts({"connection": self.conn, "repo_path": str(repo), "commit": sha, "parsing_schema": "TW_TEST"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["success"], body)
        self.assertEqual((body["applied"], body["skipped"]), (["02_daten.sql"], ["01_modell.sql"]))
        self.assertIn("alter session set current_schema = TW_TEST;", calls[1])
        self.assertIn("02_daten.sql", calls[1])
        self.assertIn("insert into TW_TEST.TW_SCHEMA_SCRIPTS", calls[1])
        self.assertNotIn("excel", " ".join(calls))

    @skipUnless(shutil.which("git"), "git fehlt")
    def test_db_scripts_refuses_changed_applied_scripts(self):
        repo, sha = self._git_repo({"db/01_modell.sql": "create table a(x number, y number);\n"})

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, "TW_APPLIED=01_modell.sql:" + "0" * 64 + "\n", "")

        with patch.object(self.mod, "_worktree", self._fake_worktree(repo)), patch.object(self.mod.subprocess, "run", side_effect=fake_run) as run:
            status, body = self.mod.apex_dbscripts({"connection": self.conn, "repo_path": str(repo), "commit": sha, "parsing_schema": "TW_TEST"})
        self.assertFalse(body["success"])
        self.assertIn("01_modell.sql", body["message"])
        self.assertEqual(run.call_count, 1)

    def _fake_worktree(self, repo):
        from contextlib import contextmanager

        @contextmanager
        def fake(_repo, _ref, _work, branch="", *, pr_number=0):
            yield repo
        return fake

    @skipUnless(shutil.which("git"), "git fehlt")
    def test_import_passes_workspace_and_schema_of_the_stage(self):
        repo, sha = self._git_repo({"apex/application.apx": "app X (\n)\n"})
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["input"] = kwargs["input"]
            return subprocess.CompletedProcess(cmd, 0, "TW_APP_VERSION=1.0\n", "")

        with patch.object(self.mod, "_worktree", self._fake_worktree(repo)), patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            status, body = self.mod.apex_import({"connection": self.conn, "repo_path": str(repo), "commit": sha, "app_id": 100,
                                                 "workspace": "TW_PROD", "parsing_schema": "TW_PROD"})
        self.assertTrue(body["success"], body)
        self.assertIn(" -id 100 -workspace TW_PROD -schema TW_PROD", seen["input"])

    def test_prepare_schema_assigns_workspace_and_quota(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["input"] = kwargs["input"]
            return subprocess.CompletedProcess(cmd, 0, "TW_STEP=Quota unlimited auf DATA\n", "")

        with patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            status, body = self.mod.apex_prepare_schema({"connection": self.conn, "workspace": "TW_TEST", "parsing_schema": "TW_TEST"})
        self.assertTrue(body["success"], body)
        self.assertIn("alter user TW_TEST quota unlimited on ' || l_ts", seen["input"])
        self.assertIn("property_name = 'DEFAULT_PERMANENT_TABLESPACE'", seen["input"])
        self.assertIn("dbms_assert.simple_sql_name(l_ts)", seen["input"])
        self.assertIn("apex_instance_admin.add_schema(p_workspace => 'TW_TEST', p_schema => 'TW_TEST')", seen["input"])
        self.assertEqual(self.mod.apex_prepare_schema({"connection": self.conn, "workspace": "x;y", "parsing_schema": "A"})[0], 400)

    def test_smoke_page_checks_find_runtime_errors(self):
        spec = importlib.util.spec_from_file_location("imac_worker_apex_smoke_test", SCRIPTS / "imac_worker_apex_smoke.py")
        smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smoke)
        self.assertEqual(smoke._check_page("home", 200, "<html>ok</html>"), [])
        kinds = lambda page: {f["kind"] for f in smoke._check_page("p", 200, page)}
        self.assertIn("ora", kinds("ora_sqlerrm: ORA-00942: Tabelle oder View ist nicht vorhanden"))
        self.assertIn("ora", kinds("PLS-00204: Funktion oder Pseudo-Spalte 'EXISTS'"))
        self.assertIn("report", kinds("<span>Keine Spalten zur Anzeige ausgewählt.</span>"))
        da = '[{"bindEventType":"apexafterclosedialog","actionList":[{"eventResult":true,"executeOnPageInit":true,"settings":{"javascriptCode":function(){ location.reload(); }}}]}]'
        self.assertIn("reload", kinds(da))
        self.assertNotIn("reload", kinds(da.replace("executeOnPageInit\":true", "executeOnPageInit\":false")))
        self.assertEqual(smoke._check_page("p", 404, "")[0]["kind"], "http")
        with self.assertRaises(smoke.SmokeError):
            smoke.Session("http://unsicher/ords/r/a/b/")

    def test_version_lines_set_and_read_back(self):
        lines = "\n".join(self.mod._version_lines(100, "TW_TEST", "1.2.0"))
        self.assertIn("set_application_version(p_application_id => 100, p_version => '1.2.0')", lines)
        self.assertIn("TW_APP_VERSION=", lines)
        self.assertIn("apex_util.set_workspace(p_workspace => 'TW_TEST')", lines)

    @private_only("scripts/imac_worker_preview_routes.py")
    def test_preview_routes_register_apex_handlers(self):
        spec = importlib.util.spec_from_file_location("imac_worker_preview_routes_apex", SCRIPTS / "imac_worker_preview_routes.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for route in ("/apex/ping", "/apex/validate", "/apex/import", "/apex/export", "/apex/tools"):
            self.assertIn(route, mod.HANDLERS)
        self.assertIn("sqlcl_installed", mod.status_extra())
