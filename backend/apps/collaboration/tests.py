from django.test import TestCase
from django.contrib.auth.models import User
from apps.collaboration.models import Comment, Notification
from apps.collaboration.services import parse_mentions, post_comment


class CollaborationServiceTest(TestCase):
    def setUp(self):
        self.user1 = User.objects.create(username="morgan")
        self.user2 = User.objects.create(username="alex")

    def test_parse_mentions(self):
        text = "Hallo @alex und @morgan, bitte prüfen. @alex doppelt."
        mentions = parse_mentions(text)
        self.assertEqual(mentions, ["alex", "morgan"])

    def test_post_comment_creates_notification(self):
        comment, mentions = post_comment(
            content="Hey @alex, schau dir bitte diesen Task an!",
            author=self.user1,
            author_name="Morgan",
        )
        self.assertEqual(comment.author_name, "Morgan")
        self.assertIn("alex", mentions)

        # Überprüfe, dass Alex eine Notification erhalten hat
        noti = Notification.objects.filter(recipient=self.user2).first()
        self.assertIsNotNone(noti)
        self.assertIn("Erwähnung von @Morgan", noti.title)
        self.assertFalse(noti.is_read)

    def test_enabled_codex_profile_mention_starts_ai_response(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        profile = {
            "id": "worker-codex", "name": "Codex CLI", "kind": "CLI", "adapter": "codex",
            "enabled": True, "purposes": ["CUSTOM"],
        }
        with patch("apps.system_settings.models.SystemSettings.get_solo", return_value=SimpleNamespace(ai_worker_profiles=[profile])), \
             patch("apps.collaboration.services._spawn_ai_response_async") as spawn:
            comment, mentions = post_comment("@codex bitte prüfen", author=self.user1, author_name="Morgan")

        self.assertEqual(mentions, ["codex"])
        spawn.assert_called_once_with(comment.id, None, None, ["codex"])


class CollaborationApiEndpointsTests(TestCase):
    def test_users_comments_notifications_widgets_mockups(self):
        import json
        from apps.projects.models import Project
        from apps.tasks.models import Task
        from apps.collaboration.models import UserProfile

        UserProfile.objects.create(user=User.objects.create(username="anna"), display_name="Anna", role="DEVELOPER")
        proj = Project.objects.create(name="Collab Proj")
        task = Task.objects.create(title="Comment Target", project=proj)

        self.assertEqual(self.client.get("/api/v1/collaboration/users").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/collaboration/mention-agents").status_code, 200)

        # Comments & Notifications
        c_res = self.client.post(
            "/api/v1/collaboration/comments",
            data=json.dumps({"task_id": str(task.id), "author_name": "morgan", "content": "Bitte prüfen @anna"}),
            content_type="application/json",
        )
        self.assertEqual(c_res.status_code, 200)
        self.assertEqual(len(self.client.get(f"/api/v1/collaboration/comments?task_id={task.id}").json()), 1)

        notifs = self.client.get("/api/v1/collaboration/notifications?username=anna").json()
        self.assertGreaterEqual(len(notifs), 1)
        nid = notifs[0]["id"]
        self.assertEqual(self.client.post(f"/api/v1/collaboration/notifications/{nid}/read").status_code, 200)
        self.assertEqual(self.client.post("/api/v1/collaboration/notifications/read-all?username=anna").status_code, 200)

        # Widgets, Role Docs & Mockups
        w_res = self.client.post(
            "/api/v1/collaboration/widgets",
            data=json.dumps({"project_id": str(proj.id), "title": "Notiz", "content_markdown": "Hallo"}),
            content_type="application/json",
        )
        self.assertEqual(w_res.status_code, 201)
        self.assertEqual(self.client.get(f"/api/v1/collaboration/widgets?project_id={proj.id}").status_code, 200)

        rd_res = self.client.post(
            "/api/v1/collaboration/role-docs",
            data=json.dumps({"role_type": "DEVELOPER", "title": "Setup", "guidelines_markdown": "# Setup"}),
            content_type="application/json",
        )
        self.assertEqual(rd_res.status_code, 201)
        self.assertEqual(self.client.get("/api/v1/collaboration/role-docs").status_code, 200)

        m_res = self.client.post(
            "/api/v1/collaboration/mockups",
            data=json.dumps({
                "project_id": str(proj.id),
                "name": "Status API",
                "endpoint_path": "/demo/ping",
                "http_method": "GET",
                "sample_response": {"ok": True},
            }),
            content_type="application/json",
        )
        self.assertEqual(m_res.status_code, 201)
        self.assertEqual(self.client.get("/api/v1/collaboration/mockups").status_code, 200)
        sim = self.client.get("/api/v1/collaboration/mockups/simulate/demo/ping")
        self.assertEqual(sim.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/collaboration/mockups/simulate/unknown/path").status_code, 404)

    def test_mention_agents_include_enabled_custom_codex_profile(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        profiles = [{
            "id": "worker-codex", "name": "Codex CLI", "kind": "CLI", "adapter": "codex",
            "enabled": True, "purposes": ["CUSTOM"],
        }]
        with patch("apps.system_settings.models.SystemSettings.get_solo", return_value=SimpleNamespace(ai_worker_profiles=profiles)), \
             patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=False), \
             patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
             patch("apps.ai_assistant.worker_service.WorkerService.get_status", return_value={"is_awake": False}):
            agents = self.client.get("/api/v1/collaboration/mention-agents").json()

        self.assertIn({"handle": "codex", "label": "Codex CLI (Auto-Wake)", "icon": "pi pi-code"}, agents)


class TriggerAiResponseTests(TestCase):
    """Deckt die KI-Antwort-Pfade (Guard, LiteLLM, Gemini, Worker-CLI, Ollama, Fehler) ab."""

    def setUp(self):
        from apps.projects.models import Project
        from apps.tasks.models import Task

        self.project = Project.objects.create(name="AI Mention Proj")
        self.task = Task.objects.create(title="AI Mention Task", project=self.project, description="Beschreibung")
        self.user = User.objects.create(username="morgan")

    def _comment(self, content):
        return Comment.objects.create(task=self.task, author=self.user, author_name="morgan", content=content)

    def _last_ai_comment(self):
        # Nicht nach created_at sortieren: Zwei Antworten im selben Uhr-Takt (Windows: mehrere ms) hätten
        # dieselbe Zeit, und die Abfrage lieferte dann zufällig die ältere. Neu ist, was noch nicht gesehen wurde.
        seen = self.__dict__.setdefault("_seen_ai_comments", set())
        fresh = [c for c in Comment.objects.filter(task=self.task, is_ai_agent=True) if c.id not in seen]
        if not fresh:  # seit dem letzten Aufruf nichts Neues: noch einmal dieselbe Antwort
            return Comment.objects.filter(id=self.__dict__.get("_last_ai_id")).first()
        self.assertEqual(len(fresh), 1, "Höchstens eine neue KI-Antwort je Auslöser erwartet")
        seen.add(fresh[0].id)
        self._last_ai_id = fresh[0].id
        return fresh[0]

    def test_paused_task_creates_guard_comment(self):
        from apps.collaboration.services import trigger_ai_response

        self.task.is_paused = True
        trigger_ai_response(self._comment("@ollama hilf"), self.task, None, ["ollama"])
        self.assertEqual(self._last_ai_comment().author_name, "KIKokon Guard")

    def test_ollama_path_and_run_log(self):
        from unittest.mock import patch
        from apps.ai_assistant.models import AgentExecutionRun
        from apps.collaboration.services import trigger_ai_response

        self._comment("Vorheriger Kommentar")
        with patch("apps.ai_assistant.services.OllamaService.execute_prompt", return_value={"response": "Ollama sagt hallo"}):
            trigger_ai_response(self._comment("@ollama bitte grill die Akzeptanzkriterien"), self.task, None, ["ollama"])
        ai = self._last_ai_comment()
        self.assertEqual(ai.author_name, "Ollama Local AI")
        self.assertEqual(ai.content, "Ollama sagt hallo")
        self.assertTrue(AgentExecutionRun.objects.filter(task=self.task, status="SUCCESS").exists())

    def test_litellm_bedrock_and_azure_paths(self):
        from unittest.mock import patch
        from apps.collaboration.services import trigger_ai_response

        with patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=True), \
             patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion", return_value="LiteLLM Antwort"):
            trigger_ai_response(self._comment("@bedrock"), self.task, None, ["bedrock"])
            self.assertIn("Enterprise AI", self._last_ai_comment().author_name)
            trigger_ai_response(self._comment("@azure"), self.task, None, ["azure"])
            self.assertIn("Enterprise AI", self._last_ai_comment().author_name)

    def test_gemini_path(self):
        from unittest.mock import patch
        from apps.collaboration.services import trigger_ai_response

        with patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=True), \
             patch("apps.ai_assistant.gemini_service.GeminiAuditService.audit_changes",
                   return_value={"summary": "Alles gut", "verdict": "APPROVED", "risk_score": 1}):
            trigger_ai_response(self._comment("@gemini prüfen"), self.task, None, ["gemini"])
        ai = self._last_ai_comment()
        self.assertEqual(ai.author_name, "Google Gemini (AI Lead)")
        self.assertIn("Alles gut", ai.content)

    def test_claude_cli_path_and_honest_failure_without_dead_ollama(self):
        from unittest.mock import patch
        from apps.ai_assistant.models import AgentExecutionRun
        from apps.collaboration.services import trigger_ai_response

        with patch("apps.ai_assistant.worker_service.WorkerService.execute_cli",
                   return_value={"success": True, "output": "Claude Antwort"}):
            trigger_ai_response(self._comment("@claude"), self.task, None, ["claude"])
        self.assertEqual(self._last_ai_comment().author_name, "Claude Code (Worker, Pro-Abo)")

        with patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
             patch("apps.ai_assistant.worker_service.WorkerService.execute_cli",
                   return_value={"success": False, "error": "Timeout nach 240s"}), \
             patch("apps.ai_assistant.services.OllamaService.check_connection", return_value={"is_online": False}):
            trigger_ai_response(self._comment("@agy"), self.task, None, ["agy"])
        failed_reply = self._last_ai_comment()
        self.assertEqual(failed_reply.author_name, "Google Antigravity CLI (Worker)")
        self.assertIn("Timeout nach 240s", failed_reply.content)
        self.assertNotIn("SIMULIERTER FALLBACK", failed_reply.content)
        self.assertTrue(
            AgentExecutionRun.objects.filter(
                task=self.task,
                model_name="Google Antigravity CLI (Worker)",
                status="FAILED",
            ).exists()
        )

        # Generisches @ai fällt nur dann auf Ollama zurück, wenn Ollama wirklich online ist
        with patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
             patch("apps.ai_assistant.worker_service.WorkerService.execute_cli", return_value={"success": False}), \
             patch("apps.ai_assistant.services.OllamaService.check_connection", return_value={"is_online": True}), \
             patch("apps.ai_assistant.services.OllamaService.execute_prompt",
                   return_value={"response": "Fallback", "status_ok": True}):
            trigger_ai_response(self._comment("@ai"), self.task, None, ["ai"])
        self.assertTrue(
            Comment.objects.filter(task=self.task, author_name="Ollama Local AI (Fallback)", content="Fallback").exists()
        )

    def test_retry_ai_endpoint_retriggers_from_failed_reply_without_duplicate_user_comment(self):
        from unittest.mock import patch

        user_c = Comment.objects.create(
            task=self.task,
            author=self.user,
            author_name="morgan",
            is_ai_agent=False,
            content="@antigravity bitte beide Tasks anlegen",
            mentioned_usernames=["antigravity"],
        )
        failed_ai = Comment.objects.create(
            task=self.task,
            author=None,
            author_name="Antigravity CLI (Worker)",
            is_ai_agent=True,
            agent_name="Antigravity CLI (Worker)",
            content="⚠️ **Antigravity CLI (Worker) konnte nicht antworten:** Timeout",
        )
        before_user_count = Comment.objects.filter(task=self.task, is_ai_agent=False).count()

        with patch("apps.collaboration.services._spawn_ai_response_async") as spawn_mock:
            res = self.client.post(f"/api/v1/collaboration/comments/{failed_ai.id}/retry-ai")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["source_comment_id"], str(user_c.id))
        self.assertIn("antigravity", res.json()["mentions"])
        self.assertEqual(Comment.objects.filter(task=self.task, is_ai_agent=False).count(), before_user_count)
        spawn_mock.assert_called_once()

        plain_c = Comment.objects.create(
            task=self.task,
            author=self.user,
            author_name="morgan",
            is_ai_agent=False,
            content="Nur eine Notiz ohne Mention",
        )
        bad = self.client.post(f"/api/v1/collaboration/comments/{plain_c.id}/retry-ai")
        self.assertEqual(bad.status_code, 400)

    def test_codex_mention_routes_to_enabled_worker_profile(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from apps.collaboration.services import trigger_ai_response

        profile = {
            "id": "worker-codex", "name": "Codex CLI", "kind": "CLI", "adapter": "codex",
            "enabled": True, "purposes": ["CUSTOM"],
        }
        with patch("apps.system_settings.models.SystemSettings.get_solo", return_value=SimpleNamespace(ai_worker_profiles=[profile])), \
             patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=False), \
             patch("apps.ai_assistant.gemini_service.GeminiAuditService.is_configured", return_value=False), \
             patch("apps.ai_assistant.worker_service.WorkerService.execute_cli", return_value={"success": True, "output": "Codex Antwort"}) as execute_cli:
            trigger_ai_response(self._comment("@codex prüfe das"), self.task, None, ["codex"])

        execute_cli.assert_called_once()
        self.assertEqual(execute_cli.call_args.kwargs["cli"], "worker-codex")
        self.assertEqual(execute_cli.call_args.kwargs["purpose"], "CUSTOM")
        self.assertEqual(self._last_ai_comment().author_name, "Codex CLI (Worker, ChatGPT-Abo)")
        self.assertEqual(self._last_ai_comment().content, "Codex Antwort")

    def test_exception_path_logs_failed_run(self):
        from unittest.mock import patch
        from apps.ai_assistant.models import AgentExecutionRun
        from apps.collaboration.services import trigger_ai_response

        with patch("apps.ai_assistant.services.OllamaService.execute_prompt", side_effect=RuntimeError("kaputt")):
            trigger_ai_response(self._comment("@ollama"), self.task, None, ["ollama"])
        self.assertIn("kaputt", self._last_ai_comment().content)
        self.assertTrue(AgentExecutionRun.objects.filter(task=self.task, status="FAILED").exists())

    def test_post_comment_spawns_ai_worker(self):
        from unittest.mock import patch
        from apps.collaboration import services

        class _SyncThread:
            def __init__(self, target, daemon=True):
                self._target = target

            def start(self):
                self._target()

        with patch.object(services.threading, "Thread", _SyncThread), \
             patch.object(services, "close_old_connections"), \
             patch("apps.ai_assistant.services.OllamaService.execute_prompt", return_value={"response": "Async OK"}):
            services.post_comment(content="@ollama hilfe", task=self.task, author=self.user, author_name="morgan")
        self.assertEqual(self._last_ai_comment().content, "Async OK")


class MentionProfileChoiceTests(TestCase):
    """Mehrere Profile mit demselben Adapter: Die Wahl zur @Erwähnung muss eindeutig sein."""

    def _profile(self, pid, name, adapter="claude", purposes=("CUSTOM",), **extra):
        return {"id": pid, "name": name, "kind": "CLI", "target": "Worker", "adapter": adapter, "enabled": True,
                "purposes": list(purposes), **extra}

    def _settings(self, profiles, routes=None):
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.ai_worker_profiles = profiles
        cfg.ai_worker_routes = routes or {}
        cfg.save()

    def _choose(self, *mentions):
        from apps.collaboration.services import configured_cli_profile_for_mentions

        profile = configured_cli_profile_for_mentions(list(mentions))
        return profile["id"] if profile else None

    def test_exact_profile_name_wins_over_shared_adapter(self):
        self._settings(
            [
                self._profile("worker-agy", "Antigravity CLI", adapter="agy"),
                self._profile("worker-claude-sonnet", "Claude Sonnet", model="sonnet"),
                self._profile("worker-claude", "Claude Code CLI"),
            ],
            {"CUSTOM": "worker-claude-sonnet"},
        )
        self.assertEqual(self._choose("claude"), "worker-claude")
        self.assertEqual(self._choose("claude-sonnet"), "worker-claude-sonnet")
        self.assertEqual(self._choose("agy"), "worker-agy")
        self.assertEqual(self._choose("antigravity"), "worker-agy")

    def test_shared_adapter_falls_back_to_the_routed_profile(self):
        profiles = [
            self._profile("worker-claude-opus", "Claude Opus", model="opus"),
            self._profile("worker-claude-sonnet", "Claude Sonnet", model="sonnet"),
        ]
        self._settings(profiles, {"CUSTOM": "worker-claude-sonnet"})
        self.assertEqual(self._choose("claude"), "worker-claude-sonnet")
        self._settings(profiles, {"CUSTOM": "worker-agy"})  # Route zeigt woanders hin: erstes passendes Profil
        self.assertEqual(self._choose("claude"), "worker-claude-opus")

    def test_own_mention_handle_and_first_mention_decide(self):
        self._settings(
            [
                self._profile("worker-claude", "Claude Code CLI"),
                self._profile("worker-claude-opus", "Claude Opus", mention="opus"),
                self._profile("worker-agy", "Antigravity CLI", adapter="agy"),
            ]
        )
        self.assertEqual(self._choose("opus"), "worker-claude-opus")
        self.assertEqual(self._choose("agy", "claude"), "worker-agy")
        self.assertEqual(self._choose("morgan", "claude"), "worker-claude")
        self.assertIsNone(self._choose("morgan"))

    def test_disabled_or_unsuitable_profiles_never_answer(self):
        self._settings(
            [
                {**self._profile("worker-claude", "Claude Code CLI"), "enabled": False},
                self._profile("worker-claude-opus", "Claude Opus", purposes=("IMPLEMENTATION",)),
                self._profile("worker-agy", "Antigravity CLI", adapter="agy"),
            ]
        )
        self.assertIsNone(self._choose("claude"))
