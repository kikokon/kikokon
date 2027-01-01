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


# Ausschnitt eines großen Repos: viele Worker-Dateien, wenige zu Wächter, Doctor und Messwerten
LARGE_REPO = [
    "README.md", "CLAUDE.md",
    *[f"backend/apps/ai_assistant/{n}.py" for n in (
        "metrics", "tests_metrics", "worker_service", "worker_registry", "worker_routes", "repo_context", "router",
        "tests_worker_token_auth", "tests_worker_preview_routes", "tests_worker_public_scan", "tests_repo_context",
    )],
    *[f"worker/src/{n}.rs" for n in ("main", "agent", "http", "repo", "worktree", "providers", "jobs")],
    "worker/tests/test_worker.py", "worker/README.md", "worker/Cargo.toml",
    "contracts/worker/README.md", "contracts/worker/openapi.yaml", "contracts/worker/tests/test_contract.py",
    "contracts/doctor/README.md", "contracts/doctor/check-output.example.json", "contracts/doctor/metrics.md",
    "deploy/waechter/README.md", "deploy/waechter/Dockerfile", "deploy/waechter/alertmanager.example.yml",
    "deploy/waechter/docker-compose.example.yml", "deploy/waechter/docker-compose.monitoring.example.yml",
    "deploy/waechter/grafana/datasource.yml", "deploy/waechter/grafana/kikokon-waechter.json",
    "deploy/waechter/prometheus/kikokon.rules.test.yml", "deploy/waechter/prometheus/rules/kikokon.rules.yml",
    "deploy/waechter/prometheus/scrape.example.yml", "deploy/waechter/doctor.env.example",
    "deploy/waechter/waechter.env.example", "openshift/waechter.example.yaml", ".forgejo/workflows/waechter-image.yml",
    *[f"tools/kikokon-doctor/src/{n}.rs" for n in ("main", "checks", "config", "repair", "restore", "waechter")],
    "tools/kikokon-doctor/tests/cli.rs", "tools/kikokon-doctor/Cargo.toml",
    "docs/superpowers/plans/2026-12-25-kikokon-doctor.md",
    *[f"scripts/{n}" for n in (
        "imac_worker_preview_routes.py", "imac_worker_container_routes.py", "install-worker-agent.sh",
        "imac-worker/imac-worker-agent.py", "imac-worker/README.md",
    )],
    "frontend/src/pages/WorkerPage.tsx", "frontend/src/pages/WorkerPage.test.tsx",
]
WORKER_HISTORY = "\n\n".join(
    f"[KI]\nRunde {i}: Der Worker startet den Agent, die Preview-Routes und der Worktree laufen über worker_service, "
    "Provider und Jobs; das Repo liegt am iMac-Worker, der Router ruft die Container-Routes und Worker-Tests auf."
    for i in range(20)
)


@patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": True})
@patch("apps.ai_assistant.repo_context.requests.post")
class FileSelectionTests(SimpleTestCase):
    def _selected(self, post, focus, history=WORKER_HISTORY, files=LARGE_REPO):
        post.side_effect = [
            _resp({"success": True, "commit_sha": "abc123", "files": [{"path": p} for p in files]}),
            _resp({"files": []}),
        ]
        thread = SimpleNamespace(**{**THREAD.__dict__, "title": "Worker neu schreiben", "objective": "Worker", "description": ""})
        build_concept_repo_context(thread, f"{history}\n\n{focus}", focus=focus)
        return post.call_args_list[1].kwargs["json"]["paths"]

    def test_new_question_beats_long_history(self, post, _status):
        """Anlass: Nach langem Worker-Verlauf kannte die KI Wächter und Doctor nicht."""
        paths = self._selected(post, "Was machen Wächter und Doctor heute schon, und was davon landet in Prometheus?")
        for expected in ("deploy/waechter/README.md", "contracts/doctor/README.md", "backend/apps/ai_assistant/metrics.py"):
            self.assertIn(expected, paths)
        self.assertLessEqual(len(paths), 8)

    def test_named_services_come_first(self, post, _status):
        """Der Worker liest zusammen höchstens 32000 Byte: Die README der genannten Dienste muss vorn stehen."""
        paths = self._selected(post, "Wie prüft der Doctor des Wächters die Container?")
        self.assertEqual(set(paths[:2]), {"deploy/waechter/README.md", "contracts/doctor/README.md"})

    def test_named_file_and_folder_are_taken(self, post, _status):
        paths = self._selected(post, "Schau dir restore.rs und den Ordner deploy/waechter/grafana an.")
        self.assertEqual(paths[0], "tools/kikokon-doctor/src/restore.rs")
        self.assertTrue(any(p.startswith("deploy/waechter/grafana/") for p in paths[:3]), paths)

    def test_test_files_only_on_request(self, post, _status):
        without = self._selected(post, "Wie sieht der Worker aus?")
        self.assertFalse([p for p in without if "test" in p], without)
        post.reset_mock()
        with_tests = self._selected(post, "Welche Tests gibt es für den Worker?")
        self.assertTrue([p for p in with_tests if "test" in p], with_tests)

    def test_history_files_never_displace_hits_of_the_question(self, post, _status):
        paths = self._selected(post, "Kann der Wächter Alarme schicken?")
        self.assertTrue(all("waechter" in p for p in paths), paths)

    def test_database_word_does_not_push_out_the_named_service(self, post, _status):
        models = [f"backend/apps/app{i}/models.py" for i in range(12)]
        paths = self._selected(post, "Wie prüft der Doctor die Datenbank?", files=LARGE_REPO + models)
        self.assertGreaterEqual(len([p for p in paths if "doctor" in p]), 2, paths)
        self.assertGreaterEqual(len([p for p in paths if p in models]), 2, paths)

    def test_follow_up_without_names_uses_the_history(self, post, _status):
        paths = self._selected(post, "Ja, mach das so.")
        self.assertTrue([p for p in paths if "worker" in p], paths)
