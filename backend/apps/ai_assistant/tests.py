from unittest.mock import patch, MagicMock
from django.test import TestCase, Client, override_settings
from config.test_client import ApiReader
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task
from apps.ai_assistant.services import OllamaService
from apps.ai_assistant.gemini_service import GeminiAuditService
from apps.ai_assistant.claude_service import ClaudeAuditService


class KillSwitchAndGuardTest(TestCase):
    """Tests für K6 & W5: Einheitlicher Not-Aus (Task, Thread, Projekt) & Human-Challenge ohne KeyError."""

    def setUp(self):
        self.project = Project.objects.create(name="Test Projekt", allocated_budget_sp=40)
        self.thread = ProjectThread.objects.create(
            project=self.project,
            title="Test Thread",
            phase="IN_DEVELOPMENT",
        )
        self.task = Task.objects.create(
            project=self.project,
            thread=self.thread,
            title="Test Task",
            category="BACKEND_SERVICE",
            story_points=5,
        )
        self.ollama = OllamaService()

    def test_paused_task_does_not_raise_keyerror_in_generate_yaml(self):
        self.task.is_paused = True
        self.task.save()
        res = self.ollama.generate_yaml_snippet(
            prompt_instruction="Erstelle YAML",
            snippet_type="HA_AUTOMATION",
            task=self.task,
        )
        self.assertIn("NOT-AUS AKTIV", res["raw_response"])
        self.assertEqual(res["duration_ms"], 0)

    def test_human_reserved_task_blocks_ai_generation(self):
        self.task.is_for_developer = True
        self.task.save()
        res = self.ollama.generate_yaml_snippet(
            prompt_instruction="Erstelle YAML",
            snippet_type="HA_AUTOMATION",
            task=self.task,
        )
        self.assertIn("HUMAN-CHALLENGE", res["raw_response"])

    def test_paused_thread_blocks_ai_generation(self):
        self.thread.is_paused = True
        self.thread.save()
        res = self.ollama.generate_yaml_snippet(
            prompt_instruction="Erstelle YAML",
            snippet_type="HA_AUTOMATION",
            task=self.task,
        )
        self.assertIn("NOT-AUS AKTIV", res["raw_response"])

    def test_paused_project_blocks_ai_generation(self):
        self.project.is_paused = True
        self.project.save()
        res = self.ollama.generate_yaml_snippet(
            prompt_instruction="Erstelle YAML",
            snippet_type="HA_AUTOMATION",
            task=self.task,
        )
        self.assertIn("NOT-AUS AKTIV", res["raw_response"])


class GeminiAndClaudeAuditServiceTest(TestCase):
    """Tests für K5 & W3: Gemini Header-Auth, PromptLog-Speicherung und Fail-Closed Audit."""

    def setUp(self):
        self.project = Project.objects.create(name="Audit Projekt")
        self.task = Task.objects.create(project=self.project, title="Audit Task", category="BACKEND_SERVICE")

    @patch("apps.ai_assistant.gemini_service.requests.post")
    def test_gemini_audit_uses_header_and_logs_without_typeerror(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": "VERDICT: APPROVED\nRISK_SCORE: 1\nSUMMARY: Saubere OpenAPI Spezifikation.\n- Keine Mängel"
                            }
                        ]
                    }
                }
            ]
        }
        mock_post.return_value = mock_resp

        gemini = GeminiAuditService(api_key="test-gemini-key")
        res = gemini.audit_changes(
            target_name="Gemeindeliste API",
            code_content="openapi: 3.0.0",
            context_description="Test",
            task=self.task,
        )

        self.assertTrue(res["configured"])
        self.assertEqual(res["verdict"], "APPROVED")
        self.assertEqual(res["risk_score"], 1)
        # Verify key is sent via x-goog-api-key header, NOT in URL query
        called_url = mock_post.call_args[0][0]
        called_headers = mock_post.call_args[1]["headers"]
        self.assertNotIn("test-gemini-key", called_url)
        self.assertEqual(called_headers.get("x-goog-api-key"), "test-gemini-key")

    def test_unconfigured_claude_audit_is_fail_closed_warning(self):
        claude = ClaudeAuditService(api_key="")
        res = claude.audit_changes(target_name="Test", code_content="alias: test")
        self.assertFalse(res["configured"])
        self.assertEqual(res["verdict"], "WARNING")


class GovernanceStateMachineAndAcceptanceTest(TestCase):
    """Tests für W1, W2 & K2: Vier-Augen-Prinzip, Phasen-Gates und ehrliches Abnahmeprotokoll."""

    def setUp(self):
        self.client = Client()
        self.project = Project.objects.create(name="Land Musterland OGD", allocated_budget_sp=50)
        self.thread = ProjectThread.objects.create(
            project=self.project,
            title="F-21 Gemeindeliste",
            phase="IN_DEVELOPMENT",
        )
        self.task = Task.objects.create(
            project=self.project,
            thread=self.thread,
            title="OpenAPI Schema",
            status="DONE",
            category="BACKEND_SERVICE",
            story_points=3,
        )

    def test_cannot_bypass_gates_via_update_thread(self):
        resp = self.client.put(
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}",
            data='{"title": "F-21", "phase": "COMPLETED"}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_code_review_requires_architecture_approval_first(self):
        resp = self.client.post(
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-code?username=IngSteiner", content_type="application/json"
        )
        self.assertEqual(resp.status_code, 400)

    def test_four_eyes_principle_enforced_between_arch_and_code_review(self):
        # 1. Architekt gibt frei
        resp1 = self.client.post(
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-architecture?username=DrLeitner",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="DrLeitner",
            HTTP_X_KIKOKON_ROLE="ARCHITECT",
        )
        self.assertEqual(resp1.status_code, 200)

        # 2. Gleiche Person versucht Code-Review -> Muss mit 400 abgelehnt werden!
        resp2 = self.client.post(
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-code?username=DrLeitner",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="DrLeitner",
            HTTP_X_KIKOKON_ROLE="DEVELOPER",
        )
        self.assertEqual(resp2.status_code, 400)

        # 3. Andere Person (Vier-Augen) gibt Code-Review frei -> 200 OK
        resp3 = self.client.post(
            f"/api/v1/projects/{self.project.id}/threads/{self.thread.id}/approve-code?username=IngSteiner",
            content_type="application/json",
            HTTP_X_KIKOKON_USER="IngSteiner",
            HTTP_X_KIKOKON_ROLE="DEVELOPER",
        )
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(resp3.json()["phase"], "DOCS_READY")

    def test_acceptance_protocol_rejected_when_gates_missing(self):
        # Task ist DONE, aber Architektur- und Code-Freigabe fehlen
        resp = self.client.post(
            f"/api/v1/compliance/threads/{self.thread.id}/acceptance-protocol?tester_name=Morgan", content_type="application/json"
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "REJECTED")
        self.assertIn("ABNAHME VERWEIGERT", data["markdown_content"])


class WorkerServiceTest(TestCase):
    """Tests für den Worker (CLI & Wake-on-LAN) (Claude Pro & Gemini CLI + S3 Sleep)."""

    def setUp(self):
        self.client = ApiReader()
        self.project = Project.objects.create(name="Worker Projekt")
        self.task = Task.objects.create(project=self.project, title="Worker Task", category="BACKEND_SERVICE")

    @override_settings(WORKER_HOST="192.0.2.183")
    @patch("apps.ai_assistant.worker_service.requests.get")
    def test_worker_status_endpoint_when_awake(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "is_awake": True,
            "host": "192.0.2.183",
            "mac": "00:00:5e:00:53:01",
            "cpu_temp_c": 27.5,
            "idle_minutes": 3,
            "idle_threshold_minutes": 15,
            "claude_installed": True,
            "claude_version": "2.1.197 (Claude Code)",
            "claude_authenticated": True,
            "claude_auth_info": "Claude Pro",
            "gemini_installed": True,
            "gemini_version": "0.68.0",
            "gemini_authenticated": True,
            "gemini_auth_info": "Google OAuth",
        }
        mock_get.return_value = mock_resp

        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["is_awake"])
        self.assertEqual(data["cpu_temp_c"], 27.5)
        self.assertTrue(data["claude_authenticated"])
        self.assertTrue(data["gemini_authenticated"])

    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_incompatible_protocol_blocks_execution_before_start(self, post):
        from apps.ai_assistant.worker_service import WorkerService

        with patch.object(WorkerService, "get_status", return_value={"is_awake": True, "protocol_version": "2"}):
            result = WorkerService().execute_cli(cli="agy", prompt="Sag OK", task=self.task)
        self.assertFalse(result["success"])
        self.assertIn("Worker und Backend haben unterschiedliche Stände", result["error"])
        post.assert_not_called()

    def test_paused_task_blocks_worker_cli_execution(self):
        from apps.ai_assistant.worker_service import WorkerService
        self.task.is_paused = True
        self.task.save()
        worker = WorkerService()
        res = worker.execute_cli(cli="claude", prompt="Hallo", task=self.task)
        self.assertFalse(res["success"])
        self.assertIn("NOT-AUS AKTIV", res["output"])



class TaskWorktreeServiceTests(TestCase):
    def _init_temp_repo(self, base_dir: str) -> str:
        import subprocess
        from pathlib import Path

        repo = Path(base_dir) / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@threadweaver.local"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "ThreadWeaver Test"], cwd=str(repo), check=True, capture_output=True)
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
        return str(repo)

    def test_worktree_prepare_diff_and_approve_merge(self):
        import tempfile
        from pathlib import Path
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = self._init_temp_repo(tmpdir)
            project = Project.objects.create(name="WT Proj", repo_path=repo_path)
            task = Task.objects.create(title="Feature X", project=project, task_number=77)

            svc = TaskWorktreeService()
            prep = svc.prepare_worktree(task)
            self.assertTrue(prep["supported"])
            self.assertTrue(prep["exists"])
            wt_path = Path(prep["worktree_path"])
            self.assertTrue(wt_path.exists())

            # Write change inside isolated worktree; main repo must remain untouched
            (wt_path / "feature.txt").write_text("hello protected\n", encoding="utf-8")
            self.assertFalse((Path(repo_path) / "feature.txt").exists())

            status = svc.get_worktree_status(task)
            self.assertTrue(status["has_changes"])
            self.assertIn("feature.txt", status["changed_files"])

            merged = svc.approve_and_merge(task)
            self.assertTrue(merged["success"], merged)
            self.assertTrue((Path(repo_path) / "feature.txt").exists())
            self.assertFalse(wt_path.exists())

    def test_worktree_discard_leaves_main_untouched(self):
        import tempfile
        from pathlib import Path
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = self._init_temp_repo(tmpdir)
            project = Project.objects.create(name="WT Discard", repo_path=repo_path)
            task = Task.objects.create(title="Feature Y", project=project, task_number=78)

            svc = TaskWorktreeService()
            prep = svc.prepare_worktree(task)
            wt_path = Path(prep["worktree_path"])
            (wt_path / "discard_me.txt").write_text("nope\n", encoding="utf-8")

            res = svc.discard_worktree(task)
            self.assertTrue(res["success"])
            self.assertFalse(wt_path.exists())
            self.assertFalse((Path(repo_path) / "discard_me.txt").exists())

    @patch("apps.ai_assistant.sandbox_service.requests.post")
    def test_remote_worker_worktree_delegation(self, mock_post):
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.sandbox_service import TaskWorktreeService

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "supported": True,
            "exists": True,
            "branch": "ai/tw-99",
            "base_branch": "main",
            "worktree_path": "/home/runner/.threadweaver-worktrees/repo-tw-99",
            "has_changes": False,
            "changed_files": [],
            "diff_stat": "",
            "diff": "",
            "diff_truncated": False,
            "message": "Remote Worktree aktiv",
        }
        mock_post.return_value = mock_resp

        project = Project.objects.create(name="Remote Repo", repo_path="/home/runner/repos/demo-nonexistent-local")
        task = Task.objects.create(title="Remote Feature", project=project, task_number=99)

        res = TaskWorktreeService().prepare_worktree(task)
        self.assertTrue(res["supported"])
        self.assertEqual(res["branch"], "ai/tw-99")
        self.assertEqual(mock_post.call_count, 1)
        self.assertIn("/worktree/prepare", mock_post.call_args[0][0])


class SkillGuardApiTests(TestCase):
    client_class = ApiReader

    def test_skills_endpoint_includes_phase_and_default(self):
        resp = self.client.get("/api/v1/ai/skills")
        self.assertEqual(resp.status_code, 200)
        skills = {s["id"]: s for s in resp.json()}
        self.assertEqual(skills["grill-me"]["phase"], "REFINEMENT")
        self.assertEqual(skills["brainstorming-design"]["phase"], "REFINEMENT")
        self.assertEqual(skills["test-driven-development"]["phase"], "IMPLEMENTATION")
        self.assertTrue(skills["test-driven-development"]["is_implementation_default"])

    @patch("apps.ai_assistant.worker_service.WorkerService.execute_cli")
    def test_worker_execute_blocks_refinement_skill_without_override_and_persists_skill(self, mock_exec):
        import json
        from apps.tasks.models import Task

        release = ProjectRelease.objects.create(title="Release", version="1")
        task = Task.objects.create(title="Kanban Inbox", required_skill="grill-me", status="IN_PROGRESS", release=release)

        # 1. Blocked if refinement skill is sent without allow_refinement_skill
        resp_blocked = self.client.post(
            "/api/v1/ai/worker/execute",
            data=json.dumps({"cli": "claude", "prompt": "Start", "task_id": str(task.id), "agent_skill": "grill-me"}),
            content_type="application/json",
        )
        self.assertEqual(resp_blocked.status_code, 200)
        body = resp_blocked.json()
        self.assertFalse(body["success"])
        self.assertIn("Skill-Schutz", body["skill_guard_warning"])
        mock_exec.assert_not_called()

        # 2. Switching to implementation skill persists it on task and forwards instruction
        mock_exec.return_value = {
            "success": True,
            "cli": "claude",
            "model": "worker-claude-cli",
            "output": "OK",
            "duration_ms": 120,
        }
        resp_ok = self.client.post(
            "/api/v1/ai/worker/execute",
            data=json.dumps({
                "cli": "claude",
                "prompt": "Setze Inbox um",
                "task_id": str(task.id),
                "agent_skill": "test-driven-development",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(resp_ok.json()["success"])
        task.refresh_from_db()
        self.assertEqual(task.required_skill, "test-driven-development")
        self.assertIn("SKILL: TEST-DRIVEN DEVELOPMENT", mock_exec.call_args.kwargs["prompt"])


class WorkerHostReachabilityTests(TestCase):
    client_class = ApiReader

    @override_settings(WORKER_HOST="192.0.2.183")
    @patch("apps.ai_assistant.worker_service.WorkerService._probe_host_reachable", return_value=True)
    @patch("apps.ai_assistant.worker_service.requests.get", side_effect=OSError("Connection refused"))
    def test_status_reports_host_awake_when_agent_port_down(self, _mock_get, _mock_probe):
        resp = self.client.get("/api/v1/ai/worker/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["is_awake"])
        self.assertTrue(data["host_reachable"])
        self.assertFalse(data["agent_reachable"])
        self.assertIn("Port", data["status_detail"])


class AiAssistantExtendedApiTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.models import PromptLog, AgentExecutionRun

        self.project = Project.objects.create(
            name="AI Test Proj",
            git_url="http://192.0.2.221:3030/team/ai-test.git",
        )
        self.task = Task.objects.create(
            title="Implement Test Feature",
            project=self.project,
            release=ProjectRelease.objects.create(project=self.project, title="Release", version="1"),
            task_number=99,
            status="IN_PROGRESS",
        )
        self.prompt_log = PromptLog.objects.create(
            task=self.task,
            model_name="gemini-2.5-flash",
            prompt_purpose="CODE_REVIEW",
            user_prompt="Prüfe den Diff",
            response_text="Alles OK",
            tokens_used=2000,
            duration_ms=1500,
            triggered_by="morgan",
        )
        self.run = AgentExecutionRun.objects.create(
            task=self.task,
            title="Worker-CLI (agy): Implement Test Feature",
            model_name="antigravity-cli (Worker)",
            skill_used="test-driven-development",
            status="SUCCESS",
            summary="Erledigt",
            total_tokens=1000,
            total_duration_ms=3000,
            triggered_by="morgan",
            steps=[{"step_index": 1, "type": "COMPLETED", "title": "Fertig"}],
        )

    def test_prompts_search_sort_project_filter_and_detail(self):
        resp = self.client.get(
            f"/api/v1/ai/prompts/search?project_id={self.project.id}&q=Diff&sort_by=duration_ms&sort_order=asc",
            role="ADMIN",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["model_name"], "gemini-2.5-flash")

        list_resp = self.client.get(f"/api/v1/ai/prompts?project_id={self.project.id}", role="ADMIN")
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(len(list_resp.json()), 1)

        detail_resp = self.client.get(f"/api/v1/ai/prompts/{self.prompt_log.id}", role="ADMIN")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.json()["response_text"], "Alles OK")

    def test_unknown_run_tokens_make_only_affected_sums_unknown(self):
        self.run.total_tokens = None
        self.run.save()
        usage = self.client.get(f"/api/v1/ai/projects/{self.project.id}/usage").json()
        self.assertIsNone(usage["total_tokens"])
        self.assertIsNone(usage["estimated_cost_eur"])
        self.assertIsNone(usage["by_person"][0]["tokens"])
        self.assertEqual({row["tokens"] for row in usage["by_model"]}, {None, 2000})
        self.assertEqual({row["tokens"] for row in usage["by_purpose"]}, {None, 2000})

    def test_execution_runs_and_project_usage(self):
        runs_resp = self.client.get(f"/api/v1/ai/runs?project_id={self.project.id}")
        self.assertEqual(runs_resp.status_code, 200)
        self.assertEqual(len(runs_resp.json()), 1)

        run_detail = self.client.get(f"/api/v1/ai/runs/{self.run.id}")
        self.assertEqual(run_detail.status_code, 200)
        self.assertEqual(run_detail.json()["status"], "SUCCESS")

        usage_resp = self.client.get(f"/api/v1/ai/projects/{self.project.id}/usage")
        self.assertEqual(usage_resp.status_code, 200)
        usage = usage_resp.json()
        self.assertEqual(usage["total_prompts"], 1)
        self.assertEqual(usage["total_runs"], 1)
        self.assertEqual(usage["total_tokens"], 3000)
        self.assertEqual(usage["by_person"][0]["person"], "morgan")
        self.assertGreater(usage["estimated_cost_eur"], 0)

    def test_async_mode_and_duplicate_pending_guard(self):
        import json
        from apps.ai_assistant.models import AgentExecutionRun

        with patch("apps.ai_assistant.router.threading.Thread") as mock_thread:
            # Der Thread startet erst nach dem Commit (TW-149); der Test läuft selbst in einer Transaktion
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(
                    "/api/v1/ai/worker/execute",
                    data=json.dumps({
                        "cli": "agy",
                        "prompt": "Implementiere Feature",
                        "task_id": str(self.task.id),
                        "agent_skill": "test-driven-development",
                        "async_mode": True,
                    }),
                    content_type="application/json",
                    HTTP_X_KIKOKON_USER="morgan",
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body["success"])
            self.assertEqual(body["status"], "PENDING")
            self.assertIsNotNone(body["run_id"])
            mock_thread.return_value.start.assert_called_once()

            # Second attempt while PENDING must be blocked
            dup = self.client.post(
                "/api/v1/ai/worker/execute",
                data=json.dumps({
                    "cli": "agy",
                    "prompt": "Doppelstart",
                    "task_id": str(self.task.id),
                    "agent_skill": "test-driven-development",
                    "async_mode": True,
                }),
                content_type="application/json",
            )
            self.assertEqual(dup.status_code, 200)
            self.assertFalse(dup.json()["success"])
            self.assertIn("läuft bereits", dup.json()["error"])
            AgentExecutionRun.objects.filter(status="PENDING").delete()

    @patch("apps.ai_assistant.worker_service.requests.post")
    @override_settings(FORGEJO_BASE_URL="http://git.example.org")
    def test_worker_ensure_repo_helper(self, mock_post):
        from apps.ai_assistant.worker_service import WorkerService

        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {"success": True, "cloned": True}

        res = WorkerService().ensure_repo("http://git.example.org/team/repo.git", "/srv/repos/repo")
        self.assertTrue(res["success"])
        self.assertTrue(res["cloned"])

        empty_res = WorkerService().ensure_repo("", "")
        self.assertFalse(empty_res["success"])

    @patch("apps.ai_assistant.worker_service.requests.post")
    @override_settings(FORGEJO_BASE_URL="http://git.example.org")
    def test_ensure_repo_passes_on_the_reason_of_the_worker_without_credentials(self, mock_post):
        from apps.ai_assistant.worker_service import WorkerService

        from secrets import token_hex

        secret = token_hex(16)
        url = "http://git.example.org/team/app.git"
        bad_url = f"http://po-test:{secret}@git.example.org/team/app.git"
        mock_post.return_value.status_code = 400
        mock_post.return_value.json.return_value = {"success": False, "message": f"git clone fehlgeschlagen: {bad_url}"}
        res = WorkerService().ensure_repo(url, "/srv/repos/app")
        self.assertFalse(res["success"])
        self.assertTrue(res["reachable"])
        self.assertIn("git clone fehlgeschlagen", res["message"])
        self.assertNotIn("nicht erreichbar", res["message"])
        self.assertNotIn(secret, res["message"])

        mock_post.return_value.status_code = 502
        mock_post.return_value.json.side_effect = ValueError("kein JSON")
        self.assertIn("HTTP 502", WorkerService().ensure_repo(url, "/srv/repos/app")["message"])

        mock_post.side_effect = OSError(f"Zeitüberschreitung {url}")
        res = WorkerService().ensure_repo(url, "/srv/repos/app")
        self.assertFalse(res["reachable"])
        self.assertIn("nicht erreichbar", res["message"])
        self.assertNotIn(secret, res["message"])

    @patch("apps.ai_assistant.worker_service.requests.post")
    def test_worker_execute_cli_mocked_success_and_error(self, mock_post):
        from apps.ai_assistant.worker_service import WorkerService

        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {
            "success": True,
            "cli": "agy",
            "model": "antigravity-cli (Worker)",
            "output": "OK",
            "duration_ms": 500,
        }
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}):
            res = WorkerService().execute_cli(cli="agy", prompt="Sag OK", task=self.task)
            self.assertTrue(res["success"])
            self.assertEqual(res["output"], "OK")

    def test_skills_and_ollama_status_endpoints(self):
        import json
        skills = self.client.get("/api/v1/ai/skills")
        self.assertEqual(skills.status_code, 200)
        self.assertGreater(len(skills.json()), 0)

        with patch("apps.ai_assistant.services.requests.get", side_effect=OSError("offline")):
            st = self.client.get("/api/v1/ai/status")
            self.assertEqual(st.status_code, 200)
            self.assertFalse(st.json()["is_online"])

        mock_status = {
            "is_awake": False, "host": "192.0.2.183", "mac": "00:00:5e:00:53:01",
            "cpu_temp_c": 0.0, "idle_minutes": 0, "idle_threshold_minutes": 15,
            "claude_installed": True, "claude_version": "2.1", "claude_authenticated": True, "claude_auth_info": "",
            "gemini_installed": True, "gemini_version": "0.68", "gemini_authenticated": True, "gemini_auth_info": "",
        }
        with patch("apps.ai_assistant.worker_service.WorkerService.sleep", return_value={"success": True, "is_awake": False, "message": "Sleep", "status": mock_status}):
            sl = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json")
            self.assertEqual(sl.status_code, 200)
            self.assertTrue(sl.json()["success"])

        with patch("apps.ai_assistant.worker_service.WorkerService.wake", return_value={"success": True, "is_awake": True, "message": "Awake", "status": {**mock_status, "is_awake": True}}):
            wk = self.client.post("/api/v1/ai/worker/wake", content_type="application/json")
            self.assertEqual(wk.status_code, 200)
            self.assertTrue(wk.json()["success"])

        from apps.ai_assistant.router import cleanup_old_prompt_logs
        cleanup = cleanup_old_prompt_logs(None)
        self.assertGreaterEqual(cleanup.deleted_count, 0)

        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value={"supported": False, "exists": False, "message": "none"}):
            wt = self.client.get(f"/api/v1/ai/worker/worktree/{self.task.id}")
            self.assertEqual(wt.status_code, 200)

        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch", return_value={"success": True, "pushed": True, "branch": "ai/tw-1", "base_branch": "main"}), patch(
            "apps.tasks.services_forgejo.create_or_update_pr", return_value={"number": 3, "url": "http://f/pulls/3", "created": True}
        ):
            app_wt = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/approve", data="{}", content_type="application/json")
            self.assertEqual(app_wt.status_code, 200)
            self.assertTrue(app_wt.json()["success"])

        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree", return_value={"success": True, "message": "discarded"}):
            dis_wt = self.client.post(f"/api/v1/ai/worker/worktree/{self.task.id}/discard", content_type="application/json")
            self.assertEqual(dis_wt.status_code, 200)
            self.assertTrue(dis_wt.json()["success"])

        with patch("apps.ai_assistant.worker_service.WorkerService.execute_cli", return_value={"success": True, "cli": "agy", "model": "agy", "output": "Antwort", "duration_ms": 100}):
            hc = self.client.post(
                "/api/v1/ai/help-chat",
                data=json.dumps({"message": "Wie geht das?", "cli": "agy"}),
                content_type="application/json",
            )
            self.assertEqual(hc.status_code, 200)
            self.assertIn("reply", hc.json())

        from apps.ai_assistant.services import OllamaService
        with patch("apps.ai_assistant.services.requests.post") as mock_post:
            mock_post.return_value.status_code = 200
            mock_post.return_value.raise_for_status.return_value = None
            mock_post.return_value.json.return_value = {"response": "Generierter Code", "eval_count": 42}
            res_llm = OllamaService().execute_prompt(user_prompt="Erstelle YAML", task=self.task, purpose="YAML_GEN")
            self.assertTrue(res_llm["status_ok"])

            ex = self.client.post(
                "/api/v1/ai/execute",
                data=json.dumps({"user_prompt": "Erkläre Code", "task_id": str(self.task.id), "purpose": "CUSTOM"}),
                content_type="application/json",
            )
            self.assertEqual(ex.status_code, 200)
            self.assertTrue(ex.json()["status_ok"])

        from apps.ai_assistant.sandbox_service import TaskWorktreeService
        remote_task = self.task
        self.project.repo_path = "/home/runner/repos/nonexistent-remote-repo"
        self.project.save()
        with patch.object(TaskWorktreeService, "_call_remote_worktree", return_value={"supported": True, "exists": True, "worktree_path": "/home/runner/repos/.threadweaver-worktrees/r-tw-99", "branch": "ai/tw-99", "base_branch": "main", "has_changes": False, "changed_files": [], "diff_stat": "", "diff": "", "diff_truncated": False, "message": "remote ok"}):
            wt_prep = TaskWorktreeService().prepare_worktree(remote_task)
            self.assertTrue(wt_prep["supported"])
            wt_st = TaskWorktreeService().get_worktree_status(remote_task)
            self.assertTrue(wt_st["exists"])
            wt_ap = TaskWorktreeService().approve_and_merge(remote_task)
            self.assertTrue(wt_ap["supported"])
            wt_ds = TaskWorktreeService().discard_worktree(remote_task)
            self.assertTrue(wt_ds["supported"])

        from apps.ai_assistant.litellm_service import LiteLLMService
        with patch("apps.ai_assistant.litellm_service.requests.post") as mock_llm:
            mock_llm.return_value.status_code = 200
            mock_llm.return_value.raise_for_status.return_value = None
            mock_llm.return_value.json.return_value = {
                "choices": [{"message": {"content": "LiteLLM OK"}}],
                "usage": {"total_tokens": 50},
            }
            lres = LiteLLMService(user_token="test-key").chat_completion(messages=[{"role": "user", "content": "Hi"}])
            self.assertEqual(lres, "LiteLLM OK")

        with patch.dict("os.environ", {"AI_PROVIDER": "claude"}, clear=False), \
             patch("apps.ai_assistant.router.run_in_background", side_effect=lambda fn, *args: fn(*args)), \
             patch("apps.ai_assistant.router.close_old_connections"), \
             patch("apps.ai_assistant.router._preparation_heartbeat"), \
             patch("apps.ai_assistant.claude_service.ClaudeAuditService.is_configured", return_value=True), \
             patch("apps.ai_assistant.claude_service.ClaudeAuditService.audit_changes", return_value={"configured": True, "auditor": "claude", "verdict": "APPROVED", "risk_score": 1, "summary": "OK", "findings": [], "raw_response": "OK"}):
            aud = self.client.post(
                "/api/v1/ai/claude-audit",
                data=json.dumps({"target_name": "router.py", "code_content": "print(1)", "task_id": str(self.task.id)}),
                content_type="application/json",
            )
            self.assertEqual(aud.status_code, 200)
            done = self.client.get(f"/api/v1/ai/claude-audit/{aud.json()['run_id']}")
            self.assertEqual(done.json()["verdict"], "APPROVED")


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
@patch.dict("os.environ", {"LITELLM_BASE_URL": "https://llm.example.org/v1", "LITELLM_API_KEY": "test-key"})
class LiteLLMHelpChatTests(TestCase):
    @patch("apps.ai_assistant.litellm_service.requests.post")
    def test_help_chat_returns_gateway_reply_and_model(self, post):
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.litellm_default_model = "help-model"
        cfg.save()
        post.return_value.json.return_value = {
            "choices": [{"message": {"content": "Hier findest du deine Tasks."}}],
            "model": "actual-help-model",
            "usage": {"total_tokens": 30},
        }

        response = self.client.post("/api/v1/ai/help-chat", {
            "message": "Wo sind meine Tasks?",
            "username": "test-user",
            "model_target": "litellm",
            "current_route": "/tasks",
            "history": [{"role": "assistant", "text": "Wie kann ich helfen?"}],
        }, content_type="application/json")

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["reply"], "Hier findest du deine Tasks.")
        self.assertEqual(response.json()["model"], "actual-help-model")
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "https://llm.example.org/v1/chat/completions")
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "help-model")
        self.assertEqual(payload["user"], "test-user")
        self.assertEqual(payload["metadata"], {"purpose": "HELP_CHAT"})
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(payload["messages"][1]["role"], "user")
        content = payload["messages"][1]["content"]
        self.assertIn("/tasks", content)
        self.assertIn("Wie kann ich helfen?", content)
        self.assertIn("Wo sind meine Tasks?", content)
        self.assertFalse(post.call_args.kwargs["allow_redirects"])

    @override_settings(LITELLM_ALLOWED_URLS=["https://backup.example.org/v1"])
    @patch("apps.ai_assistant.litellm_service.requests.post")
    def test_help_chat_reports_unapproved_destination_without_request(self, post):
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        for url in ("https://backup.example.org/v1", "https://unapproved.example.org/v1"):
            with self.subTest(url=url):
                cfg.litellm_base_url = url
                cfg.approved_credential_targets = {}
                cfg.save()
                response = self.client.post("/api/v1/ai/help-chat", {
                    "message": "Hilfe", "model_target": "litellm",
                }, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["reply"], "LiteLLM-Zieladresse ist nicht freigegeben oder bestätigt.")
                post.assert_not_called()

    @patch("apps.ai_assistant.litellm_service.requests.post")
    def test_help_chat_reports_gateway_failure(self, post):
        from requests.exceptions import ConnectionError

        post.side_effect = ConnectionError("offline")
        response = self.client.post("/api/v1/ai/help-chat", {
            "message": "Hilfe", "model_target": "litellm",
        }, content_type="application/json")

        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("LiteLLM-Gateway ist nicht erreichbar", response.json()["reply"])
        post.assert_called_once()


class StaleRunReconciliationAndLockTests(TestCase):
    client_class = ApiReader

    def test_active_run_lock_stale_reconcile_and_manual_resolve(self):
        import json
        from datetime import timedelta
        from django.utils import timezone
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.models import AgentExecutionRun

        proj = Project.objects.create(name="Run Lock Proj")
        task = Task.objects.create(title="Run Lock Task", project=proj, status="IN_PROGRESS")

        active_run = AgentExecutionRun.objects.create(
            task=task,
            title="Active Run",
            model_name="worker-claude-cli",
            skill_used="test-driven-development",
            status="PENDING",
            summary="Läuft",
        )

        # Task exposes has_active_ai_run = True
        detail = self.client.get(f"/api/v1/tasks/{task.id}")
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json()["has_active_ai_run"])

        # Manual resolve sets status=SUCCESS and clears has_active_ai_run
        bad_res = self.client.post(
            f"/api/v1/ai/runs/{active_run.id}/resolve",
            data=json.dumps({"status": "INVALID"}),
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(bad_res.status_code, 400)

        ok_res = self.client.post(
            f"/api/v1/ai/runs/{active_run.id}/resolve",
            data=json.dumps({"status": "SUCCESS", "summary": "Worktree fertiggestellt"}),
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER",
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertEqual(ok_res.json()["status"], "SUCCESS")

        detail2 = self.client.get(f"/api/v1/tasks/{task.id}")
        self.assertFalse(detail2.json()["has_active_ai_run"])

        # Stale PENDING run (> 25 min) is automatically reconciled to WARNING
        stale_run = AgentExecutionRun.objects.create(
            task=task,
            title="Stale Run",
            model_name="worker-claude-cli",
            skill_used="none",
            status="PENDING",
            summary="Alt",
        )
        AgentExecutionRun.objects.filter(id=stale_run.id).update(
            created_at=timezone.now() - timedelta(minutes=30)
        )
        runs_resp = self.client.get(f"/api/v1/ai/runs?task_id={task.id}")
        self.assertEqual(runs_resp.status_code, 200)
        stale_run.refresh_from_db()
        self.assertEqual(stale_run.status, "WARNING")


class TaskHasAiResultFlagTests(TestCase):
    client_class = ApiReader

    """has_ai_result: Task hatte bereits einen abgeschlossenen KI-Lauf (Knopf wird zu „KI-Nachbesserung“)."""

    def _flag_from_list(self, task):
        res = self.client.get("/api/v1/tasks")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        items = data["items"] if isinstance(data, dict) else data
        return next(t for t in items if t["id"] == str(task.id))["has_ai_result"]

    def test_flag_only_set_for_finished_successful_runs(self):
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.ai_assistant.models import AgentExecutionRun

        proj = Project.objects.create(name="Nachbesserung Proj")
        task = Task.objects.create(title="Nachbesserung Task", project=proj, status="IN_PROGRESS")

        self.assertFalse(self.client.get(f"/api/v1/tasks/{task.id}").json()["has_ai_result"])
        self.assertFalse(self._flag_from_list(task))

        AgentExecutionRun.objects.create(task=task, title="Fehlversuch", status="FAILED")
        self.assertFalse(self.client.get(f"/api/v1/tasks/{task.id}").json()["has_ai_result"])
        self.assertFalse(self._flag_from_list(task))

        AgentExecutionRun.objects.create(task=task, title="Umsetzung", status="WARNING")
        self.assertTrue(self.client.get(f"/api/v1/tasks/{task.id}").json()["has_ai_result"])
        self.assertTrue(self._flag_from_list(task))


class PromptLogFullPromptTests(TestCase):
    """TW-98: Prompts dürfen in der Historie nicht abgeschnitten gespeichert werden."""

    LONG = "Zeile mit Anweisung. " * 400  # ~8400 Zeichen

    def test_worker_stores_full_prompt_and_response(self):
        from apps.ai_assistant.worker_service import WorkerService
        from apps.ai_assistant.models import PromptLog

        resp = MagicMock()
        resp.json.return_value = {"success": True, "output": self.LONG, "duration_ms": 5, "model": "worker-claude-cli"}
        svc = WorkerService()
        with patch.object(WorkerService, "get_status", return_value={"is_awake": True}), \
             patch("apps.ai_assistant.worker_service.requests.post", return_value=resp):
            svc.execute_cli(cli="claude", prompt=self.LONG, purpose="CUSTOM")

        from apps.ai_assistant.worker_service import with_worker_shell_rule

        log = PromptLog.objects.latest("created_at")
        # Gespeichert wird der tatsächlich gesendete Prompt (inkl. Shell-Regel aus TW-506), ungekürzt.
        self.assertEqual(log.user_prompt, with_worker_shell_rule(self.LONG))
        self.assertEqual(len(log.response_text), len(self.LONG))

    def test_claude_audit_stores_full_user_prompt(self):
        from apps.ai_assistant.models import PromptLog

        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"content": [{"text": "VERDICT: APPROVED\nRISK_SCORE: 1"}]}
        resp.elapsed.total_seconds.return_value = 0.1
        with patch("apps.ai_assistant.claude_service.requests.post", return_value=resp):
            ClaudeAuditService(api_key="test-key").audit_changes("komponente", self.LONG)

        log = PromptLog.objects.latest("created_at")
        self.assertTrue(self.LONG in log.user_prompt, f"Prompt gekürzt auf {len(log.user_prompt)} Zeichen")


class PromptCleanupEndpointRoutingTests(TestCase):
    client_class = ApiReader

    """TW-400: POST /api/v1/ai/prompts/cleanup darf nicht von /prompts/{prompt_id} verschattet werden."""

    def test_prompt_cleanup_and_detail_routes_both_resolve(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.ai_assistant.models import PromptLog
        from apps.system_settings.models import SystemSettings

        settings_obj = SystemSettings.get_solo()
        settings_obj.prompt_retention_days = 30
        settings_obj.save(update_fields=["prompt_retention_days"])

        old_log = PromptLog.objects.create(
            user_prompt="alt",
            response_text="alt-antwort",
            model_name="test-model",
            prompt_purpose="CUSTOM",
        )
        PromptLog.objects.filter(id=old_log.id).update(created_at=timezone.now() - timedelta(days=45))
        fresh_log = PromptLog.objects.create(
            user_prompt="neu",
            response_text="neu-antwort",
            model_name="test-model",
            prompt_purpose="CUSTOM",
        )

        cleanup_res = self.client.post(
            "/api/v1/ai/prompts/cleanup",
            data="{}",
            content_type="application/json",
            HTTP_X_KIKOKON_ROLE="ADMIN",
        )
        self.assertEqual(cleanup_res.status_code, 200, cleanup_res.content)
        body = cleanup_res.json()
        self.assertEqual(body["deleted_count"], 1)
        self.assertEqual(body["retention_days"], 30)
        self.assertFalse(PromptLog.objects.filter(id=old_log.id).exists())
        self.assertTrue(PromptLog.objects.filter(id=fresh_log.id).exists())

        detail_res = self.client.get(f"/api/v1/ai/prompts/{fresh_log.id}", role="ADMIN")
        self.assertEqual(detail_res.status_code, 200, detail_res.content)
        self.assertEqual(detail_res.json()["id"], str(fresh_log.id))
