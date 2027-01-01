"""TW-314 (D2): Tests für Gerätesimulator (.threadweaver/simulator/*.yml), Vorschau-Container & Home-Assistant-Demo."""
import importlib.util
import json
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock, skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant import pr_previews, verify_runs
from apps.ai_assistant.models_preview import PreviewSlot
from apps.ai_assistant.router import enrich_task_prompt
from apps.ai_assistant.sandbox_service import TaskWorktreeService
from apps.ai_assistant.skills_registry import BUILTIN_SKILLS
from apps.projects.models import Project, ProjectApplication
from apps.projects.models_applications import Application
from apps.tasks.models import Task
from config.test_sockets import sockets_available
from config.private_markers import private_only

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
SIM_MODULE_PATH = SCRIPTS / "tw_device_simulator.py"
SLOTS_MODULE_PATH = SCRIPTS / "imac_worker_preview_slots.py"
ROUTES_MODULE_PATH = SCRIPTS / "imac_worker_preview_routes.py"
DUMMY_CHECK = SCRIPTS / "tw-dummy-check"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DeviceSimulatorYamlAndServerTests(SimpleTestCase):
    def setUp(self):
        self.sim = _load("tw_device_simulator", SIM_MODULE_PATH)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sim_dir = self.root / ".threadweaver" / "simulator"
        self.sim_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stdlib_yaml_parser_handles_german_and_english_scenarios(self):
        (self.sim_dir / "normal.yml").write_text(
            """
# Normalbetrieb für Strom- und Stall-App
name: Normalbetrieb
description: Alles im grünen Bereich
messwerte:
  bezug_kw: 1.85
  innen_temp_c: 14.5
schaltzustaende:
  begrenzen_aktiv: false
  waermelampe: true
stoerungen: []
endpoints:
  "/strom/daten":
    statusOk: true
    bezugKw: 1.85
  "/stall/daten":
    oben:
      ampel: gruen
      satz: Alles in Ordnung.
actions:
  "POST /strom/push/begrenzen":
    toggle_switch: begrenzen_aktiv
    response:
      ok: true
""",
            encoding="utf-8",
        )
        (self.sim_dir / "stoerung.yml").write_text(
            """
id: stoerung
name: Sensor-Ausfall & Spitze
measurements:
  bezug_kw: 14.2
switches:
  begrenzen_aktiv: true
faults:
  - code: sensor_offline
    severity: warning
    message: Platine meldet sich seit 35 Minuten nicht
endpoints:
  "/strom/daten":
    statusOk: true
    bezugKw: 14.2
    gewarnt: true
""",
            encoding="utf-8",
        )

        # Force stdlib parser path explicitly as well as default loader
        with patch.object(self.sim, "yaml", None):
            scenarios, errors = self.sim.load_scenarios(self.root)
        self.assertEqual(errors, [])
        self.assertEqual([s["id"] for s in scenarios], ["normal", "stoerung"])
        self.assertEqual(scenarios[0]["measurements"]["bezug_kw"], 1.85)
        self.assertEqual(scenarios[0]["switches"]["waermelampe"], True)
        self.assertEqual(scenarios[0]["endpoints"]["/strom/daten"]["bezugKw"], 1.85)
        self.assertEqual(scenarios[1]["faults"][0]["code"], "sensor_offline")

    def test_duplicate_or_empty_scenarios_report_clear_errors(self):
        (self.sim_dir / "a.yml").write_text("id: dup\nname: Eins\nmeasurements:\n  x: 1\n", encoding="utf-8")
        (self.sim_dir / "b.yml").write_text("id: dup\nname: Zwei\nmeasurements:\n  x: 2\n", encoding="utf-8")
        (self.sim_dir / "empty.yml").write_text("name: Leer\n", encoding="utf-8")
        _, errors = self.sim.load_scenarios(self.root)
        self.assertTrue(any("Doppelte Szenario-ID" in e for e in errors))
        self.assertTrue(any("mindestens eines von" in e for e in errors))

    @skipUnless(sockets_available(), "Lokale TCP-Server in der Sandbox gesperrt")
    def test_simulator_http_server_switches_scenarios_and_handles_actions(self):
        (self.sim_dir / "normal.yml").write_text(
            """
name: Normalbetrieb
measurements:
  bezug_kw: 1.5
switches:
  begrenzen_aktiv: false
faults: []
endpoints:
  "/strom/daten":
    statusOk: true
    bezugKw: 1.5
actions:
  "POST /strom/push/begrenzen":
    toggle_switch: begrenzen_aktiv
    response:
      ok: true
""",
            encoding="utf-8",
        )
        (self.sim_dir / "stoerung.yml").write_text(
            """
name: Stromspitze
measurements:
  bezug_kw: 13.8
switches:
  begrenzen_aktiv: true
faults:
  - code: peak_alarm
    message: Leistungsspitze droht
endpoints:
  "/strom/daten":
    statusOk: true
    bezugKw: 13.8
""",
            encoding="utf-8",
        )
        scenarios, errors = self.sim.load_scenarios(self.root)
        self.assertEqual(errors, [])

        server = self.sim.create_server(scenarios, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def _req(path: str, payload=None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=data,
                    headers={"Content-Type": "application/json"} if data is not None else {},
                    method="POST" if data is not None else "GET",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            st, health = _req("/__tw/simulator/health")
            self.assertEqual((st, health["ok"], health["active_scenario"]), (200, True, "normal"))

            _, strom = _req("/strom/daten")
            self.assertEqual(strom["bezugKw"], 1.5)

            _, toggled = _req("/strom/push/begrenzen", {})
            self.assertTrue(toggled["ok"])
            self.assertTrue(toggled["switches"]["begrenzen_aktiv"])

            _, switched = _req("/__tw/simulator/scenario", {"scenario": "stoerung"})
            self.assertEqual(switched["active_scenario"], "stoerung")
            self.assertEqual(len(switched["faults"]), 1)

            _, strom_after = _req("/strom/daten")
            self.assertEqual(strom_after["bezugKw"], 13.8)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


@skipUnless(DUMMY_CHECK.exists(), "scripts/tw-dummy-check fehlt")
class DeviceSimDummyCheckTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args):
        return subprocess.run(
            [str(DUMMY_CHECK), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_device_sim_mode_validates_scenarios_and_story_markers(self):
        fe = self.root / "frontend" / "src"
        fe.mkdir(parents=True)
        (fe / "App.tsx").write_text('<div data-tw-story="TW-314">Strom</div>', encoding="utf-8")

        # Missing scenarios directory fails in DUMMY phase
        missing = self._run("--phase", "DUMMY", "--mode", "device-sim", "--story", "TW-314")
        self.assertEqual(missing.returncode, 1)
        self.assertIn(".threadweaver/simulator/*.yml", missing.stderr)

        # Valid scenario passes
        sim_dir = self.root / ".threadweaver" / "simulator"
        sim_dir.mkdir(parents=True)
        (sim_dir / "normal.yml").write_text("name: Normal\nmeasurements:\n  kw: 1.2\n", encoding="utf-8")
        ok = self._run("--phase", "DUMMY", "--mode", "device-sim", "--story", "TW-314")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("simulator_scenarios=1", ok.stdout)

        # UMSETZUNG fails while data-tw-story remains, passes once removed (even with scenarios kept)
        dirty_impl = self._run("--phase", "UMSETZUNG", "--mode", "device-sim", "--story", "TW-314")
        self.assertEqual(dirty_impl.returncode, 1)

        (fe / "App.tsx").write_text("<div>Strom Produktiv</div>", encoding="utf-8")
        clean_impl = self._run("--phase", "UMSETZUNG", "--mode", "device-sim", "--story", "TW-314")
        self.assertEqual(clean_impl.returncode, 0, clean_impl.stderr)


class DeviceSimSlotAndRouteTests(SimpleTestCase):
    def setUp(self):
        self.slots = _load("imac_worker_preview_slots", SLOTS_MODULE_PATH)
        self.routes = _load("imac_worker_preview_routes", ROUTES_MODULE_PATH)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.state_dir = self.root / "state"
        self.wt = self.root / "wt-strom"
        (self.wt / ".threadweaver" / "simulator").mkdir(parents=True)
        (self.wt / ".threadweaver" / "simulator" / "normal.yml").write_text(
            "name: Normal\nmeasurements:\n  bezug_kw: 2.1\nswitches:\n  begrenzen: false\nfaults: []\n",
            encoding="utf-8",
        )
        (self.wt / "seite.html").write_text("<html><body><h1>Strom</h1></body></html>", encoding="utf-8")
        self.running: set[str] = set()
        self.docker_cmds: list[list[str]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_run(self, cmd, timeout=30, env=None, cwd=None):
        if cmd[:2] == ["docker", "ps"]:
            return 0, "\n".join(sorted(self.running)), ""
        if cmd[:2] == ["docker", "run"]:
            self.docker_cmds.append(cmd)
            name = cmd[cmd.index("--name") + 1]
            self.running.add(name)
            return 0, "cid\n", ""
        if cmd[:3] == ["docker", "rm", "-f"]:
            for name in cmd[3:]:
                self.running.discard(name)
            return 0, "", ""
        if cmd and cmd[0] == "ss":
            return 0, "", ""
        return 0, "", ""

    @private_only("scripts/imac_worker_preview_slots.py", "scripts/imac_worker_preview_routes.py")
    def test_starts_simulator_container_and_frontend_nginx_and_stops_both(self):
        with (
            mock.patch.object(self.slots, "STATE_DIR", self.state_dir),
            mock.patch.object(self.slots, "_run", side_effect=self._fake_run),
            mock.patch.object(self.slots, "_wait_simulator_health", return_value=True),
            mock.patch.dict("os.environ", {"TW_PREVIEW_FEEDBACK_UPSTREAM": "http://central.test:8008"}),
        ):
            res = self.slots.start_preview(self.wt, "tw-314", "ai/tw-314", mode="device_sim")
            self.assertTrue(res["success"], res)
            self.assertEqual(res["mode"], "device_sim")
            self.assertEqual(res["simulator_kind"], "container")
            self.assertEqual(res["simulator_scenarios"], ["normal"])
            self.assertEqual(res["sim_port"], 3201)
            self.assertIn("tw-preview-sim-tw-314", self.running)
            self.assertIn("tw-preview-static-tw-314", self.running)

            conf = (self.state_dir / "nginx-tw-314.conf").read_text(encoding="utf-8")
            self.assertIn("location = /__tw/simulator.js", conf)
            self.assertIn("location /__tw/simulator/", conf)
            self.assertIn("location = /strom/daten", conf)
            self.assertIn("location = /stall/daten", conf)
            # Nur eine sub_filter-Direktive für Simulator + Feedback zusammen
            self.assertEqual(conf.count("sub_filter '</body>'"), 1)
            self.assertIn("/__tw/simulator.js", conf)
            self.assertIn("/__tw/feedback.js", conf)

            # Stoppt der Simulator-Container, erkennt _sync_and_prune den Slot als tot
            self.running.discard("tw-preview-sim-tw-314")
            st = self.slots.get_preview_status("tw-314")
            self.assertFalse(st["running"])
            self.assertFalse(self.running)

    @private_only("scripts/imac_worker_preview_slots.py", "scripts/imac_worker_preview_routes.py")
    def test_home_assistant_demo_instance_replaces_simulator_container(self):
        with (
            mock.patch.object(self.slots, "STATE_DIR", self.state_dir),
            mock.patch.object(self.slots, "_run", side_effect=self._fake_run),
            mock.patch.dict("os.environ", {"TW_HA_DEMO_TOKEN": "demo-tok-only-env", "TW_PREVIEW_FEEDBACK_UPSTREAM": ""}),
        ):
            res = self.slots.start_preview(
                self.wt, "tw-314-ha", "ai/tw-314",
                mode="device_sim", ha_demo_url="http://192.0.2.221:8123",
            )
            self.assertTrue(res["success"], res)
            self.assertEqual(res["simulator_kind"], "home_assistant")
            self.assertEqual(res["simulator_url"], "http://192.0.2.221:8123")
            self.assertIsNone(res["sim_port"])
            self.assertNotIn("tw-preview-sim-tw-314-ha", self.running)
            self.assertIn("tw-preview-static-tw-314-ha", self.running)

            conf = (self.state_dir / "nginx-tw-314-ha.conf").read_text(encoding="utf-8")
            self.assertIn("proxy_pass http://192.0.2.221:8123/api/;", conf)
            self.assertIn("Authorization \"Bearer demo-tok-only-env\"", conf)

            self.slots.stop_preview("tw-314-ha")
            self.assertFalse(self.running)

    @private_only("scripts/imac_worker_preview_slots.py", "scripts/imac_worker_preview_routes.py")
    def test_pr_preview_start_route_forwards_device_sim_mode(self):
        fake_repo = self.root / "repo"
        fake_repo.mkdir()
        with (
            mock.patch.object(self.routes, "ALLOWED_REPO_ROOTS", [self.root]),
            mock.patch.object(self.routes._preview_slots, "start_preview", return_value={"success": True, "running": True}) as sp,
        ):
            status, _ = self.routes.dispatch(
                "/worktree/preview/pr-start",
                {
                    "slug": "pr-" + "a" * 32,
                    "repo_path": str(fake_repo),
                    "pr_number": 7,
                    "commit_sha": "b" * 40,
                    "start_before": 9999999999,
                    "dummy_profile": "DEVICE_SIM",
                    "ha_demo_url": "http://192.0.2.221:8123",
                },
            )
        self.assertEqual(status, 200)
        self.assertEqual(sp.call_args.kwargs["mode"], "device_sim")
        self.assertEqual(sp.call_args.kwargs["ha_demo_url"], "http://192.0.2.221:8123")


@override_settings(FORGEJO_BASE_URL="http://forgejo.test", DEPLOY_ALLOWED_HOSTS=["192.0.2.221", "worker.test"])
class DeviceSimBackendIntegrationTests(TestCase):
    client_class = ApiReader

    def test_skill_prompt_verify_and_ha_url_ssrf_guard(self):
        skills = {s["id"]: s for s in self.client.get("/api/v1/ai/skills").json()}
        self.assertIn("dummy-device-sim", skills)
        self.assertIn(".kikokon/simulator/*.yml", skills["dummy-device-sim"]["instruction"])

        from config import write_protection

        admin_token = write_protection.create_token("Sim-Admin", created_by="admin", role="ADMIN")["token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        # SSRF-Schutz auf Application.simulator_ha_url
        bad_resp = self.client.post(
            "/api/v1/projects/applications/",
            {"name": "HA-Evil", "dummy_profile": "DEVICE_SIM", "simulator_ha_url": "http://169.254.169.254/latest"},
            content_type="application/json",
            headers=admin_headers,
        )
        self.assertEqual(bad_resp.status_code, 400)

        ok_resp = self.client.post(
            "/api/v1/projects/applications/",
            {"name": "Strom-App", "dummy_profile": "DEVICE_SIM", "git_url": "http://forgejo.test/team/strom.git"},
            content_type="application/json",
            headers=admin_headers,
        )
        self.assertEqual(ok_resp.status_code, 201)
        app = Application.objects.get(pk=ok_resp.json()["id"])

        project = Project.objects.create(name="Strom-Projekt", verify_commands="npm test")
        ProjectApplication.objects.create(project=project, application=app, is_primary=True)
        task = Task.objects.create(
            project=project,
            application=app,
            task_number=314,
            title="Stromspitzen-Vorschau",
            category="HOME_ASSISTANT",
            ui_phase=Task.UiPhase.DUMMY,
        )

        prompt = enrich_task_prompt(task, "Auftrag", "none", in_worktree=True)
        self.assertIn(BUILTIN_SKILLS["dummy-device-sim"]["instruction"], prompt)
        self.assertIn(".kikokon/simulator/*.yml", prompt)
        self.assertIn("Home Assistant", prompt)
        self.assertEqual(
            verify_runs.commands_for(task),
            ["npm test", f"{verify_runs.DUMMY_CHECK_BIN} --phase DUMMY --mode device-sim --story TW-314"],
        )

        # UMSETZUNG schaltet von dummy-device-sim auf TDD um
        task.ui_phase = Task.UiPhase.UMSETZUNG
        task.save(update_fields=["ui_phase"])
        impl_prompt = enrich_task_prompt(task, "Umsetzen", "dummy-device-sim", in_worktree=True)
        self.assertNotIn("SKILL: KLICK-DUMMY GERÄTESIMULATION", impl_prompt)
        self.assertIn(BUILTIN_SKILLS["test-driven-development"]["instruction"], impl_prompt)
        self.assertIn("--mode device-sim", impl_prompt)

        # Mit konfigurierter HA-Testinstanz prüft verify_runs --mode web
        app.simulator_ha_url = "http://192.0.2.221:8123"
        app.save(update_fields=["simulator_ha_url"])
        self.assertEqual(
            verify_runs.commands_for(task),
            ["npm test", f"{verify_runs.DUMMY_CHECK_BIN} --phase UMSETZUNG --mode web --story TW-314"],
        )
        self.assertEqual(TaskWorktreeService._resolve_preview_mode(task, "auto"), "auto")
        task.ui_phase = Task.UiPhase.DUMMY
        self.assertEqual(TaskWorktreeService._resolve_preview_mode(task, "auto"), "device_sim")

    def test_pr_previews_handles_device_sim_tasks(self):
        app = Application.objects.create(
            name="Stall-App",
            dummy_profile="DEVICE_SIM",
            simulator_ha_url="http://192.0.2.221:8123",
            git_url="http://forgejo.test/team/stall.git",
            repo_path="/home/runner/repos/stall",
        )
        task = Task.objects.create(
            title="Stall-Karten", application=app, ui_phase=Task.UiPhase.DUMMY, status="REVIEW", forgejo_pr_number=19,
        )
        pr = {"number": 19, "state": "open", "merged": False, "head_sha": "c" * 40, "base_ref": "dummy"}
        with (
            patch("apps.git_server.forgejo.pulls.get_pr", return_value=pr),
            patch.object(pr_previews, "run_in_background", side_effect=lambda fn, pk: fn(pk)),
            patch.object(
                pr_previews, "_worker",
                return_value={"success": True, "running": True, "slug": "", "commit_sha": "c" * 40},
            ) as worker,
        ):
            def _dynamic(action, payload, **kwargs):
                return {"success": True, "running": True, "slug": payload["slug"], "commit_sha": payload["commit_sha"]}

            worker.side_effect = _dynamic
            pr_previews.tick()

        slot = PreviewSlot.objects.get(task=task)
        self.assertEqual(slot.status, "ready")
        start_payload = worker.call_args.args[1]
        self.assertEqual(start_payload["dummy_profile"], "DEVICE_SIM")
        self.assertEqual(start_payload["ha_demo_url"], "http://192.0.2.221:8123")
