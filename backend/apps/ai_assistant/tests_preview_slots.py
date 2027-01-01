"""TW-303 (B1): Tests für Multi-Slot-Vorschau-Plätze, TTL, LRU-Verdrängung, Merge-Stopp und SystemSettings."""
import importlib.util
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase, TestCase

from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

SLOTS_MODULE_PATH = Path(__file__).resolve().parents[3] / "scripts" / "imac_worker_preview_slots.py"


def _load_slots():
    spec = importlib.util.spec_from_file_location("imac_worker_preview_slots", SLOTS_MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@skipUnless(SLOTS_MODULE_PATH.exists(), "scripts/imac_worker_preview_slots.py noch nicht vorhanden")
class PreviewSlotsManagerTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load_slots()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.state_dir = self.root / "state"
        self.wt_base = self.root / "worktrees"
        self.wt_base.mkdir()
        self.running_containers: set[str] = set()
        self.docker_cmds: list[list[str]] = []
        self.build_envs: list[dict[str, str]] = []
        self.ss_ports: set[int] = set()
        self.log_timestamps: dict[str, str] = {}

    def test_preview_feedback_nginx_is_opt_in_and_scoped(self):
        slug = "pr-" + "a" * 32
        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir):
            with mock.patch.dict("os.environ", {"TW_PREVIEW_FEEDBACK_UPSTREAM": ""}):
                self.assertNotIn("/__tw/feedback", self.mod._write_static_nginx_conf(slug, "*").read_text())
            with mock.patch.dict("os.environ", {"TW_PREVIEW_FEEDBACK_UPSTREAM": "http://central.test:8008"}):
                config = self.mod._write_static_nginx_conf(slug, "*").read_text()
        self.assertIn("location = /__tw/feedback {", config)
        self.assertIn("proxy_pass http://central.test:8008/api/v1/preview-shares/feedback;", config)
        self.assertIn("client_max_body_size 704k;", config)
        self.assertIn("location = /__tw/tw-stories.json {", config)
        self.assertIn("proxy_pass http://central.test:8008/api/v1/preview-shares/tw-stories.json;", config)
        self.assertIn("proxy_pass_request_headers off;", config)
        self.assertIn(f"proxy_set_header X-TW-Preview-Scope {slug};", config)

    def test_worker_preserves_shared_slot_until_release_or_expiry(self):
        slug = "pr-" + "a" * 32
        now = 200000.0
        slot = {"slug": slug, "mode": "static", "fe_container": "preview", "last_accessed_at": 1.0,
                "protected_until": now + 60}
        state = {"slots": {slug: slot}, "limits": {"static_ttl_hours": 48}}
        with (
            mock.patch.object(self.mod, "_running_containers", return_value={"preview"}),
            mock.patch.object(self.mod, "_has_established_connection", return_value=False),
            mock.patch.object(self.mod, "_latest_http_access_ts", return_value=0),
            mock.patch.object(self.mod, "_discard_slot"),
        ):
            self.assertEqual(self.mod._sync_and_prune(state, now), [])
            self.assertEqual(self.mod._evict_lru(state, "static", 1, "new", now), [])
            self.assertEqual(self.mod._sync_and_prune(state, now + 61), [slug])

    def tearDown(self):
        self.tmp.cleanup()

    def _make_wt(self, slug: str, *, with_backend: bool = False) -> Path:
        wt = self.wt_base / f"repo-{slug}"
        fe = wt / "frontend"
        fe.mkdir(parents=True)
        (fe / "package.json").write_text('{"name":"fe","scripts":{"build":"vite build"}}', encoding="utf-8")
        dist = fe / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html></html>", encoding="utf-8")
        if with_backend:
            (wt / "backend").mkdir()
            (wt / "docker").mkdir()
            (wt / "docker" / "nginx.conf").write_text("server { listen 80; }", encoding="utf-8")
        return wt

    def _fake_run(self, cmd, timeout=30, env=None, cwd=None):
        if cmd[:2] == ["docker", "ps"]:
            return 0, "\n".join(sorted(self.running_containers)), ""
        if cmd[:2] == ["docker", "run"]:
            self.docker_cmds.append(cmd)
            if "--name" in cmd:
                name = cmd[cmd.index("--name") + 1]
                self.running_containers.add(name)
            return 0, "cid\n", ""
        if cmd[:3] == ["docker", "rm", "-f"]:
            self.docker_cmds.append(cmd)
            for name in cmd[3:]:
                self.running_containers.discard(name)
            return 0, "", ""
        if cmd[:2] == ["docker", "logs"]:
            name = cmd[-1]
            return 0, self.log_timestamps.get(name, ""), ""
        if cmd[:2] == ["docker", "image"]:
            if "tw-preview-backend-base:latest" in cmd:
                return 0, "", ""
            return 1, "", ""
        if cmd and cmd[0] == "ss":
            for port in self.ss_ports:
                if f":{port}" in " ".join(cmd):
                    return 0, f"ESTAB 0 0 192.0.2.183:{port} 192.0.2.10:55555\n", ""
            return 0, "", ""
        return 0, "", ""

    def _fake_build(self, wt_path, fe_dir, slug, dummy_flags):
        self.build_envs.append({"TW_DUMMY_FLAGS": dummy_flags, "slug": slug})
        return True, ""

    def _patches(self, now_fn):
        return [
            mock.patch.object(self.mod, "STATE_DIR", self.state_dir),
            mock.patch.object(self.mod, "_run", side_effect=self._fake_run),
            mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build),
            mock.patch.object(self.mod, "_wait_backend_health", return_value=True),
            mock.patch.object(self.mod, "_now", side_effect=now_fn),
        ]

    def test_frontend_install_commands_disable_lifecycle_scripts(self):
        wt = self._make_wt("tw-450")
        with mock.patch.object(self.mod, "_run", return_value=(0, "", "")) as run:
            self.assertEqual(self.mod._build_frontend(wt, wt / "frontend", "tw-450", "*"), (True, ""))
        run.assert_called_once()
        cmd = run.call_args.args[0]
        script = cmd[-1]
        self.assertIn("npm ci --ignore-scripts", script)
        self.assertEqual(script.count("npm install --ignore-scripts"), 2)
        self.assertIn("npm run build", script)
        self.assertEqual(cmd[:2], ["docker", "run"])
        self.assertIn("--pull=missing", cmd)
        self.assertIn("--rm", cmd)
        self.assertIn("--cap-drop=ALL", cmd)
        self.assertIn("--security-opt=no-new-privileges", cmd)
        self.assertEqual(cmd[cmd.index("-u") + 1], f"{os.getuid()}:{os.getgid()}")
        self.assertEqual([cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-v"], [f"{wt / 'frontend'}:/w"])
        self.assertEqual([cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-e"], [
            "HOME=/tmp/tw-npm-home", "VITE_APP_COMMIT=preview-tw-450", "TW_DUMMY_FLAGS=*", "VITE_TW_DUMMY_FLAGS=*",
        ])
        self.assertEqual(cmd[-4:-1], ["node:22-bookworm", "sh", "-c"])
        self.assertEqual(run.call_args.kwargs, {"timeout": 600})

    def test_frontend_build_never_falls_back_to_host_on_docker_error(self):
        wt = self._make_wt("tw-481")
        for code, error in (
            (125, "image pull failed"), (127, "docker not found"),
            (124, "Timeout"), (1, "npm build failed"),
        ):
            with self.subTest(code=code), mock.patch.object(self.mod, "_run", return_value=(code, "", error)) as run:
                success, message = self.mod._build_frontend(wt, wt / "frontend", "tw-481", "*")
                self.assertFalse(success)
                self.assertIn(f"exit {code}", message)
                self.assertIn(error, message)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][:2], ["docker", "run"])

    def test_frontend_build_rejects_mount_outside_worktree(self):
        wt = self._make_wt("tw-481")
        outside = self._make_wt("outside") / "frontend"
        link = wt / "linked-frontend"
        link.symlink_to(outside, target_is_directory=True)
        with mock.patch.object(self.mod, "_run") as run:
            success, message = self.mod._build_frontend(wt, link, "tw-481", "*")
        self.assertFalse(success)
        self.assertIn("Ungültiger Frontend-Pfad", message)
        run.assert_not_called()

    def test_all_preview_modes_abort_when_frontend_image_cannot_be_pulled(self):
        def run(cmd, **kwargs):
            if cmd[:2] == ["docker", "run"] and "node:22-bookworm" in cmd:
                return 125, "", "image pull failed"
            return self._fake_run(cmd, **kwargs)

        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), mock.patch.object(self.mod, "_run", side_effect=run):
            for mode in ("static", "device_sim", "backend"):
                with self.subTest(mode=mode):
                    wt = self._make_wt(mode, with_backend=(mode == "backend"))
                    result = self.mod.start_preview(wt, mode, f"ai/{mode}", mode=mode, ha_demo_url="http://ha.test:8123")
                    self.assertFalse(result["success"], result)
                    self.assertFalse(result["running"])
                    self.assertIn("image pull failed", result["message"])
                    self.assertEqual(result["slots"], [])
        self.assertEqual(self.docker_cmds, [])

    def test_pr_slot_builds_a_detached_forgejo_head_and_cleans_up_its_checkout(self):
        repo = self._make_wt("source")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.test",
             "commit", "-qm", "PR stand"], check=True,
        )
        commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(repo), "update-ref", "refs/pull/42/head", commit], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(repo)], check=True)
        (repo / "frontend" / "dist" / "index.html").write_text("Lokale Änderung", encoding="utf-8")
        slug = "pr-" + "1" * 32

        def run(cmd, **kwargs):
            if cmd[0] == "git":
                return git(cmd, **kwargs)
            return self._fake_run(cmd, **kwargs)

        git = self.mod._run
        with (
            mock.patch.object(self.mod, "STATE_DIR", self.state_dir),
            mock.patch.object(self.mod, "_run", side_effect=run),
            mock.patch.object(self.mod, "_build_frontend", return_value=(True, "")) as build,
        ):
            result = self.mod.start_preview(
                repo, slug, commit, pr_repo=repo, pr_number=42, commit_sha=commit,
            )
            self.assertTrue(result["success"], result)
            self.assertEqual(self.mod.get_preview_status(slug)["commit_sha"], commit)
            checkout, frontend, _, flags = build.call_args.args
            self.assertEqual(flags, "*")
            self.assertEqual((frontend / "dist" / "index.html").read_text(), "<html></html>")
            self.mod.start_preview(repo, slug, commit, pr_repo=repo, pr_number=42, commit_sha=commit)
            build.assert_called_once()
            self.mod.stop_preview(slug)
            self.assertFalse(checkout.exists())
            self.assertFalse(self.mod.get_preview_status(slug)["running"])
            stale = self.mod.start_preview(
                repo, slug, "b" * 40, pr_repo=repo, pr_number=42, commit_sha="b" * 40,
            )
            self.assertFalse(stale["success"])
            late = self.mod.start_preview(
                repo, slug, commit, pr_repo=repo, pr_number=42, commit_sha=commit, start_before=0,
            )
            self.assertTrue(late["retryable"])
            build.assert_called_once()
            self.assertEqual((repo / "frontend" / "dist" / "index.html").read_text(), "Lokale Änderung")

    def test_six_static_slots_and_lru_eviction(self):
        t = [1000.0]
        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), \
             mock.patch.object(self.mod, "_run", side_effect=self._fake_run), \
             mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build), \
             mock.patch.object(self.mod, "_wait_backend_health", return_value=True), \
             mock.patch.object(self.mod, "_now", side_effect=lambda: t[0]):
            for idx in range(1, 7):
                t[0] += 10
                wt = self._make_wt(f"tw-{idx}")
                res = self.mod.start_preview(wt, f"tw-{idx}", f"ai/tw-{idx}", mode="static")
                self.assertTrue(res["success"], res)
                self.assertEqual(res["mode"], "static")
                self.assertEqual(res["fe_port"], 3100 + idx)
                self.assertEqual(self.build_envs[-1]["TW_DUMMY_FLAGS"], "*")

            # Refresh tw-1 via recent nginx access log so tw-2 becomes the longest unused!
            self.log_timestamps["tw-preview-static-tw-1"] = "1970-01-01T00:18:00Z 192.0.2.10 - - \"GET / HTTP/1.1\" 200"
            t[0] += 10
            wt7 = self._make_wt("tw-7")
            res7 = self.mod.start_preview(wt7, "tw-7", "ai/tw-7", mode="static")
            self.assertTrue(res7["success"], res7)
            self.assertEqual(res7["evicted_slugs"], ["tw-2"])
            self.assertEqual(res7["fe_port"], 3102)
            self.assertNotIn("tw-preview-static-tw-2", self.running_containers)
            self.assertIn("tw-preview-static-tw-1", self.running_containers)

    def test_single_backend_slot_evicts_previous_backend_without_touching_static(self):
        t = [1000.0]
        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), \
             mock.patch.object(self.mod, "_run", side_effect=self._fake_run), \
             mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build), \
             mock.patch.object(self.mod, "_wait_backend_health", return_value=True), \
             mock.patch.object(self.mod, "_now", side_effect=lambda: t[0]):
            wt_static = self._make_wt("tw-10")
            self.mod.start_preview(wt_static, "tw-10", "ai/tw-10", mode="static")
            wt_be1 = self._make_wt("tw-20", with_backend=True)
            res1 = self.mod.start_preview(wt_be1, "tw-20", "ai/tw-20", mode="backend")
            self.assertEqual((res1["mode"], res1["fe_port"], res1["be_port"]), ("backend", 3090, 8090))

            t[0] += 5
            wt_be2 = self._make_wt("tw-21", with_backend=True)
            res2 = self.mod.start_preview(wt_be2, "tw-21", "ai/tw-21", mode="backend")
            self.assertEqual(res2["evicted_slugs"], ["tw-20"])
            self.assertEqual((res2["fe_port"], res2["be_port"]), (3090, 8090))
            backend = next(cmd for cmd in self.docker_cmds if cmd[:2] == ["docker", "run"] and "tw-preview-be-tw-21" in cmd)
            self.assertIn("pip install -q --only-binary=:all: --require-hashes -r requirements.lock || exit 1", backend[-1])
            self.assertIn("pip install -q --only-binary=:all: -r requirements.txt", backend[-1])
            self.assertIn("exec gunicorn", backend[-1])
            self.assertIn("tw-preview-static-tw-10", self.running_containers)
            self.assertNotIn("tw-preview-fe-tw-20", self.running_containers)
            self.assertNotIn("tw-preview-be-tw-20", self.running_containers)

    def test_ttl_prunes_static_after_48h_and_backend_after_4h(self):
        t = [1_000_000.0]
        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), \
             mock.patch.object(self.mod, "_run", side_effect=self._fake_run), \
             mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build), \
             mock.patch.object(self.mod, "_wait_backend_health", return_value=True), \
             mock.patch.object(self.mod, "_now", side_effect=lambda: t[0]):
            self.mod.start_preview(self._make_wt("tw-s1"), "tw-s1", "ai/tw-s1", mode="static")
            self.mod.start_preview(self._make_wt("tw-b1", with_backend=True), "tw-b1", "ai/tw-b1", mode="backend")

            # After 5h: backend (4h) expired, static (48h) still alive
            t[0] += 5 * 3600
            st = self.mod.get_preview_status("tw-s1")
            self.assertTrue(st["running"])
            self.assertTrue(st["active_for_task"])
            self.assertNotIn("tw-preview-fe-tw-b1", self.running_containers)

            # After 49h total: static expired too
            t[0] += 44 * 3600
            st2 = self.mod.get_preview_status("tw-s1")
            self.assertFalse(st2["running"])
            self.assertNotIn("tw-preview-static-tw-s1", self.running_containers)

    def test_stop_targets_only_requested_slug_and_status_reports_capacity(self):
        t = [1000.0]
        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), \
             mock.patch.object(self.mod, "_run", side_effect=self._fake_run), \
             mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build), \
             mock.patch.object(self.mod, "_wait_backend_health", return_value=True), \
             mock.patch.object(self.mod, "_now", side_effect=lambda: t[0]):
            self.mod.start_preview(self._make_wt("tw-1"), "tw-1", "ai/tw-1", mode="static")
            self.mod.start_preview(self._make_wt("tw-2"), "tw-2", "ai/tw-2", mode="static")
            other = self.mod.get_preview_status("tw-999")
            self.assertFalse(other["active_for_task"])
            self.assertFalse(other["running"])
            self.assertEqual(other["capacity"]["static_used"], 2)
            self.assertEqual(other["capacity"]["static_max"], 6)

            stopped = self.mod.stop_preview("tw-1")
            self.assertTrue(stopped["success"])
            self.assertNotIn("tw-preview-static-tw-1", self.running_containers)
            self.assertIn("tw-preview-static-tw-2", self.running_containers)

    def test_angular_browser_dist_and_active_ss_connection_keeps_slot_alive(self):
        t = [1_000_000.0]
        wt = self.wt_base / "repo-tw-ng"
        fe = wt / "frontend"
        browser_dist = fe / "dist" / "frontend" / "browser"
        browser_dist.mkdir(parents=True)
        (fe / "package.json").write_text('{"name":"frontend"}', encoding="utf-8")
        (browser_dist / "index.html").write_text("<html>ng</html>", encoding="utf-8")

        with mock.patch.object(self.mod, "STATE_DIR", self.state_dir), \
             mock.patch.object(self.mod, "_run", side_effect=self._fake_run), \
             mock.patch.object(self.mod, "_build_frontend", side_effect=self._fake_build), \
             mock.patch.object(self.mod, "_now", side_effect=lambda: t[0]):
            res = self.mod.start_preview(wt, "tw-ng", "ai/tw-ng", mode="static")
            self.assertTrue(res["success"], res)
            self.assertIn(f"{browser_dist}:/usr/share/nginx/html:ro", self.docker_cmds[-1])

            # Simulate open browser TCP connection on port 3101 at t + 47h -> refreshes last_accessed_at
            self.ss_ports.add(3101)
            t[0] += 47 * 3600
            st = self.mod.get_preview_status("tw-ng")
            self.assertTrue(st["running"])
            self.ss_ports.discard(3101)

            # 2h later (49h after start, only 2h after last browser activity) -> STILL alive!
            t[0] += 2 * 3600
            st2 = self.mod.get_preview_status("tw-ng")
            self.assertTrue(st2["running"])

            # Delete worktree directory -> pruned on next status check
            import shutil
            shutil.rmtree(wt)
            st3 = self.mod.get_preview_status("tw-ng")
            self.assertFalse(st3["running"])
            self.assertNotIn("tw-preview-static-tw-ng", self.running_containers)


class BackendPreviewLimitsAndMergeStopTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW", repo_path="/home/runner/repos/ai-taskmanager")
        self.dummy_task = Task.objects.create(
            title="Dummy UI", project=self.project, ui_phase=Task.UiPhase.DUMMY, status="REVIEW"
        )

    def test_start_preview_sends_system_settings_limits_and_static_mode_for_dummy(self):
        cfg = SystemSettings.get_solo()
        cfg.preview_static_max_slots = 4
        cfg.preview_static_ttl_hours = 24
        cfg.preview_backend_max_slots = 2
        cfg.preview_backend_ttl_hours = 6
        cfg.save()

        with mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}), \
             mock.patch.object(TaskWorktreeService, "_call_remote_worktree", return_value={
                 "supported": True, "success": True, "running": True, "mode": "static",
                 "slug": f"tw-{self.dummy_task.task_number}", "branch": f"ai/tw-{self.dummy_task.task_number}",
                 "preview_url": "http://192.0.2.183:3101", "backend_url": "", "message": "ok",
             }) as remote:
            res = TaskWorktreeService().start_preview(self.dummy_task)

        self.assertTrue(res["success"])
        self.assertEqual(res["mode"], "static")
        payload = remote.call_args.args[1]
        self.assertEqual(payload["mode"], "static")
        self.assertEqual(payload["dummy_flags"], "*")
        self.assertEqual(payload["limits"], {
            "static_max_slots": 4,
            "static_ttl_hours": 24,
            "backend_max_slots": 2,
            "backend_ttl_hours": 6,
        })

    def test_merge_stops_running_preview(self):
        from apps.cicd.services_forgejo import mark_pr_merged

        task = Task.objects.create(
            title="Dummy PR", project=self.project, ui_phase=Task.UiPhase.DUMMY,
            status="APPROVED", forgejo_pr_number=55,
        )
        with mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}), \
             mock.patch.object(TaskWorktreeService, "stop_preview_by_slug", return_value={"success": True}) as stop_mock:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertTrue(mark_pr_merged(task, "http://forgejo/pulls/55"))
            import time
            for _ in range(40):
                if stop_mock.called:
                    break
                time.sleep(0.05)
            stop_mock.assert_called_once_with(f"tw-{task.task_number}", "/home/runner/repos/ai-taskmanager")

    def test_preview_api_forwards_explicit_backend_mode_and_capacity(self):
        with mock.patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True}), \
             mock.patch.object(TaskWorktreeService, "_call_remote_worktree", return_value={
                 "supported": True, "success": True, "running": True, "active_for_task": True,
                 "mode": "backend", "slug": f"tw-{self.dummy_task.task_number}",
                 "branch": f"ai/tw-{self.dummy_task.task_number}",
                 "preview_url": "http://192.0.2.183:3090", "backend_url": "http://192.0.2.183:8090",
                 "message": "ok",
                 "slots": [{
                     "slug": f"tw-{self.dummy_task.task_number}", "branch": f"ai/tw-{self.dummy_task.task_number}",
                     "mode": "backend", "fe_port": 3090, "be_port": 8090,
                     "preview_url": "http://192.0.2.183:3090", "backend_url": "http://192.0.2.183:8090",
                 }],
                 "capacity": {
                     "static_used": 0, "static_max": 6, "static_ttl_hours": 48,
                     "backend_used": 1, "backend_max": 1, "backend_ttl_hours": 4,
                 },
             }) as remote:
            resp = self.client.post(f"/api/v1/ai/worker/worktree/{self.dummy_task.id}/preview?mode=backend", content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["mode"], "backend")
        self.assertEqual(data["capacity"]["backend_used"], 1)
        self.assertEqual(remote.call_args.args[1]["mode"], "backend")
