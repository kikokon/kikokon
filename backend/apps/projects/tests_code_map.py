"""Tests für Floorplan-Code-Karte (Repo-Scan, Forgejo-Fallback, Live-Baustellen & Hotspots)."""
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects.code_map import classify_file_to_room
from apps.projects.models import Project
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import imac_worker_preview_routes as worker_routes  # noqa: E402
except ModuleNotFoundError:  # Worker-Routen fehlen im öffentlichen Export (TW-439)
    worker_routes = None

from config.private_markers import private_only  # noqa: E402

FORGEJO = "http://forgejo.test"


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    r.text = json.dumps(data or {})
    return r


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
class CodeMapTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(
            name="ThreadWeaver",
            repo_path="/home/runner/repos/ai-taskmanager",
            git_url=f"{FORGEJO}/team/ai-taskmanager.git",
        )

    def test_classify_file_to_room_covers_fullstack_and_generic_repos(self):
        self.assertEqual(
            classify_file_to_room("backend/apps/tasks/router.py")[2:],
            ("backend/apps/tasks", "App: tasks"),
        )
        self.assertEqual(
            classify_file_to_room("frontend/src/pages/CodeMapPage.tsx")[2:],
            ("frontend/src/pages", "Seiten (Pages)"),
        )
        self.assertEqual(
            classify_file_to_room("scripts/imac_worker_preview_routes.py")[0],
            "infra",
        )
        self.assertEqual(
            classify_file_to_room("esphome/livingroom/sensor.yaml")[2],
            "esphome/livingroom",
        )
        self.assertEqual(classify_file_to_room("CLAUDE.md")[0], "root")

    def test_fallback_without_scan_shows_task_surfaces_and_hotspots(self):
        t_active = Task.objects.create(
            title="Router erweitern",
            project=self.project,
            status="IN_PROGRESS",
            touch_surface={"status": "DONE", "files": ["backend/apps/tasks/router.py"], "symbols": []},
        )
        AgentExecutionRun.objects.create(
            task=t_active,
            title="KI-Umsetzung",
            model_name="claude",
            skill_used="tdd",
            status="PENDING",
        )
        Task.objects.create(
            title="Weiterer Task am selben Router",
            project=self.project,
            status="TODO",
            touch_surface={
                "status": "DONE",
                "files": ["backend/apps/tasks/router.py", "frontend/src/pages/TasksPage.tsx"],
                "symbols": [],
            },
        )

        res = self.client.get(f"/api/v1/projects/{self.project.id}/code-map")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["cache"]["has_scan"])
        self.assertEqual(data["cache"]["source"], "tasks_fallback")
        self.assertEqual(data["summary"]["active_tasks_count"], 1)
        self.assertEqual(data["summary"]["running_ai_count"], 1)
        self.assertEqual(data["summary"]["planned_tasks_count"], 1)
        self.assertEqual(data["summary"]["hotspot_rooms_count"], 1)
        self.assertEqual(data["summary"]["hotspot_files_count"], 1)

        backend_wing = next(w for w in data["wings"] if w["key"] == "backend")
        tasks_room = next(r for r in backend_wing["rooms"] if r["key"] == "backend/apps/tasks")
        self.assertEqual(tasks_room["heat"], "HOTSPOT")
        self.assertTrue(tasks_room["active_tasks"][0]["has_running_ai"])
        self.assertEqual(tasks_room["hotspot_files"][0]["path"], "backend/apps/tasks/router.py")

    @override_settings(WORKER_HOST="worker.test")
    @patch("requests.post")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_via_worker_caches_files_and_respects_max_files(self, get_status, req_post):
        cfg = SystemSettings.get_solo()
        cfg.code_map_max_files = 200
        cfg.save()

        get_status.return_value = {"is_awake": True}
        req_post.return_value = _resp(
            200,
            {
                "supported": True,
                "success": True,
                "base_branch": "main",
                "commit_sha": "1234567890abcdef",
                "total_tracked_files": 2,
                "truncated": False,
                "files": [
                    {"path": "backend/apps/projects/models.py", "size": 4200},
                    {"path": "frontend/src/App.tsx", "size": 2100},
                ],
                "message": "2 Dateien gelesen.",
            },
        )

        res = self.client.post(f"/api/v1/projects/{self.project.id}/code-map/scan", content_type="application/json")
        self.assertEqual(res.status_code, 200)
        sent_max = req_post.call_args.kwargs["json"]["max_files"]
        self.assertEqual(sent_max, 200)

        data = res.json()
        self.assertTrue(data["cache"]["has_scan"])
        self.assertEqual(data["cache"]["source"], "worker")
        self.assertEqual(data["cache"]["commit_sha"], "1234567890abcdef")
        self.assertEqual(data["summary"]["total_files"], 2)

        self.project.refresh_from_db()
        self.assertEqual(len(self.project.code_map_cache["files"]), 2)

    @override_settings(WORKER_HOST="worker.test")
    @patch("requests.post")
    @patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_via_worker_auto_wake_uses_ensure_awake(self, get_status, ensure_awake, req_post):
        from apps.projects.code_map import _scan_via_worker

        get_status.return_value = {"is_awake": False}
        ensure_awake.return_value = {"success": True, "is_awake": True, "agent_reachable": True}
        req_post.return_value = _resp(
            200,
            {
                "supported": True,
                "success": True,
                "base_branch": "main",
                "commit_sha": "abc123",
                "total_tracked_files": 1,
                "truncated": False,
                "files": [{"path": "backend/apps/projects/models.py", "size": 100}],
                "message": "1 Datei gelesen.",
            },
        )

        res = _scan_via_worker("/repo", max_files=50, auto_wake=True)

        ensure_awake.assert_called_once_with(max_wait_sec=35)
        self.assertTrue(res["success"])
        self.assertEqual(req_post.call_args.kwargs["json"], {"repo_path": "/repo", "max_files": 50})

    @patch("requests.post")
    @patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_via_worker_auto_wake_failure_reports_sleeping(self, get_status, ensure_awake, req_post):
        from apps.projects.code_map import _scan_via_worker

        get_status.return_value = {"is_awake": False}
        ensure_awake.return_value = {"success": False, "is_awake": False, "message": "WoL ohne Antwort."}

        res = _scan_via_worker("/repo", max_files=50, auto_wake=True)

        ensure_awake.assert_called_once_with(max_wait_sec=35)
        self.assertFalse(res["success"])
        self.assertTrue(res["worker_sleeping"])
        self.assertEqual(res["message"], "WoL ohne Antwort.")
        req_post.assert_not_called()

    @patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_via_worker_without_auto_wake_does_not_wake(self, get_status, ensure_awake):
        from apps.projects.code_map import _scan_via_worker

        get_status.return_value = {"is_awake": False}
        res = _scan_via_worker("/repo", max_files=50, auto_wake=False)

        ensure_awake.assert_not_called()
        self.assertTrue(res["worker_sleeping"])

    @patch("apps.ai_assistant.worker_service.WorkerService.ensure_awake")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_never_offers_to_wake_an_always_on_worker(self, get_status, ensure_awake):
        from apps.projects.code_map import _scan_via_worker

        get_status.return_value = {"is_awake": False, "always_on": True}
        for auto_wake in (False, True):
            res = _scan_via_worker("/repo", max_files=50, auto_wake=auto_wake)
            self.assertFalse(res["success"])
            self.assertFalse(res["worker_sleeping"])
            self.assertEqual(res["message"], "Worker nicht erreichbar.")
        ensure_awake.assert_not_called()

    @patch("requests.get")
    @patch("apps.ai_assistant.worker_service.WorkerService.get_status")
    def test_scan_falls_back_to_forgejo_when_worker_sleeps(self, get_status, req_get):
        get_status.return_value = {"is_awake": False}
        req_get.side_effect = [
            _resp(200, {"default_branch": "main"}),
            _resp(
                200,
                {
                    "sha": "fedcba987654",
                    "truncated": False,
                    "tree": [
                        {"path": "backend/apps/tasks/overlap.py", "type": "blob", "size": 8500},
                        {"path": "backend/apps/tasks", "type": "tree", "size": 0},
                        {"path": "docs/README.md", "type": "blob", "size": 900},
                    ],
                },
            ),
        ]

        res = self.client.post(f"/api/v1/projects/{self.project.id}/code-map/scan", content_type="application/json")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["scan_result"]["success"])
        self.assertTrue(data["scan_result"]["worker_sleeping"])
        self.assertEqual(data["cache"]["source"], "forgejo")
        self.assertEqual(data["summary"]["total_files"], 2)

    @private_only("scripts/imac_worker_preview_routes.py")
    @patch.object(worker_routes, "_git")
    @patch.object(worker_routes, "validate_repo_path")
    def test_worker_route_repo_file_tree_parses_git_ls_tree(self, val_path, git_mock):
        val_path.return_value = Path("/home/runner/repos/ai-taskmanager")
        ls_tree_out = "\n".join(
            [
                "100644 blob aaa111 1234\tbackend/manage.py",
                "100644 blob bbb222 5678\tfrontend/src/App.tsx",
            ]
        )
        git_mock.side_effect = [
            (0, "", ""),  # fetch
            (0, "origin/main\n", ""),  # symbolic-ref
            (0, "abcdef123456\n", ""),  # rev-parse
            (0, ls_tree_out, ""),  # ls-tree -r -l
        ]
        status, payload = worker_routes.dispatch(
            "/repo/file-tree",
            {"repo_path": "/home/runner/repos/ai-taskmanager", "max_files": 500},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["commit_sha"], "abcdef123456")
        self.assertEqual(payload["total_tracked_files"], 2)
        self.assertEqual(payload["files"][0], {"path": "backend/manage.py", "size": 1234})
