from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.ai_assistant.repo_context import build_concept_repo_context


def _resp(data, status=200):
    r = MagicMock(status_code=status)
    r.json.return_value = data
    r.raise_for_status.return_value = None
    return r


THREAD = SimpleNamespace(
    project=SimpleNamespace(repo_path="/home/runner/repos/geraetesteuerung"),
    title="Stromspitzen monitoren",
    objective="Viertelstunden-Spitze beim Netzbezug",
    description="Solar API, Alarm aufs Handy",
    documentation_markdown="",
)

FILES = [
    "README.md",
    "custom_components/solar_api/sensor.py",
    "custom_components/alarm/notify.py",
    "frontend/src/pages/SettingsPage.tsx",
    "frontend/package-lock.json",
    "backend/apps/tasks/migrations/0001_initial.py",
    "node_modules/x/index.js",
]


@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
class RepoContextTests(SimpleTestCase):
    @patch("apps.ai_assistant.repo_context.requests.post")
    def test_whole_repo_is_ranked_not_only_frontend(self, post, _status):
        post.side_effect = [
            _resp({"success": True, "commit_sha": "abc123", "files": [{"path": p} for p in FILES]}),
            _resp({"files": [{"path": "custom_components/solar_api/sensor.py", "content": "P_Grid = 1"}]}),
        ]
        text = build_concept_repo_context(THREAD, "Wie lesen wir die Solar API?")
        self.assertIn("custom_components/solar_api/sensor.py", text)
        self.assertIn("P_Grid = 1", text)
        self.assertNotIn("package-lock.json", text)
        self.assertNotIn("node_modules", text)
        self.assertNotIn("migrations/0001", text)
        read_paths = post.call_args_list[1].kwargs["json"]["paths"]
        self.assertEqual(read_paths[0], "custom_components/solar_api/sensor.py")
        self.assertIn("README.md", read_paths)

    @patch("apps.ai_assistant.repo_context.requests.post")
    def test_missing_repo_is_named(self, post, _status):
        post.return_value = _resp({"success": False, "message": "repo_path ungültig oder kein Git-Repository"})
        text = build_concept_repo_context(THREAD, "x")
        self.assertIn("fehlt auf dem Worker", text)
        self.assertIn("/home/runner/repos/geraetesteuerung", text)
        self.assertIn("kein Git-Repository", text)

    @patch("apps.ai_assistant.worker_service.WorkerService.ensure_repo", return_value={"success": True})
    @patch("apps.ai_assistant.repo_context.requests.post")
    def test_missing_clone_is_created_once_and_read(self, post, ensure, _status):
        thread = SimpleNamespace(**{**THREAD.__dict__, "project": SimpleNamespace(
            repo_path="/home/runner/repos/geraetesteuerung",
            git_url="http://192.0.2.221:3030/team/geraetesteuerung.git",
        )})
        post.side_effect = [
            _resp({"success": False, "message": "repo_path ungültig"}),
            _resp({"success": True, "commit_sha": "abc", "files": [{"path": "README.md"}]}),
            _resp({"files": [{"path": "README.md", "content": "Gerätesteuerung"}]}),
        ]
        text = build_concept_repo_context(thread, "x")
        ensure.assert_called_once()
        self.assertIn("Gerätesteuerung", text)
