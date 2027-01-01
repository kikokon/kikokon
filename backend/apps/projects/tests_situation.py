"""Lage-Thread: Lagebild im Prompt und Aktionsvorschläge, die nur per Klick ausgeführt werden."""
import json
from unittest.mock import patch

from django.test import TestCase
from config.actor import actor_name
from config.test_client import ApiReader

from apps.ai_assistant.situation_service import build_situation, parse_actions
from apps.projects.models import Project, ProjectThread, ThreadConversationMessage
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

NO_WORKER = {"supported": False, "message": "Worker schläft"}

ANSWER = """Lage: TW-1 ist fertig, TW-2 hängt hinter main.

```aktionen
[
  {"type": "set_status", "task": "TW-1", "status": "CLOSED", "reason": "in main"},
  {"type": "sync", "task": "TW-2", "reason": "hinter main"},
  {"type": "set_status", "task": "TW-2", "status": "IN_PROGRESS"},
  {"type": "merge", "task": "TW-2"},
  {"type": "create_task", "title": "Doku nachziehen", "description": "README", "task_kind": "PRUEFUNG"}
]
```"""


@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.repo_health", return_value=NO_WORKER)
class SituationTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver", repo_path="/home/runner/tw")
        self.t1 = Task.objects.create(title="Fertig", project=self.project, status="REVIEW")
        self.t2 = Task.objects.create(title="Hängt", project=self.project, status="IN_PROGRESS")
        self.thread = ProjectThread.objects.create(
            project=self.project, title="Lage", thread_kind="CONCEPT", situation_enabled=True
        )
        self.msg = ThreadConversationMessage.objects.create(thread=self.thread, role="ASSISTANT", content=ANSWER)

    def _act(self, index, msg=None, role="ARCHITECT"):
        return self.client.post(
            f"/api/v1/concepts/{self.thread.id}/actions",
            data=json.dumps({"message_id": str((msg or self.msg).id), "index": index}),
            content_type="application/json",
            HTTP_X_KIKOKON_USER="Morgan",
            HTTP_X_KIKOKON_ROLE=role,
        )

    def test_only_po_architect_admin_may_execute(self, _h):
        for role in ("DEVELOPER", "OPERATOR", "SECURITY"):
            r = self._act(0, role=role)
            self.assertEqual(r.status_code, 403, role)
            self.assertIn("PRODUCT_OWNER", r.json()["detail"])
            self.assertIn(role, r.json()["detail"])
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.status, "REVIEW")  # nichts ausgeführt
        for role in ("PRODUCT_OWNER", "ADMIN"):
            self.assertNotEqual(self._act(2, role=role).status_code, 403, role)

    def test_action_roles_configurable_and_admin_never_locked_out(self, _h):
        cfg = SystemSettings.get_solo()
        cfg.situation_action_roles = []  # leere Liste -> ADMIN darf trotzdem!
        cfg.save(update_fields=["situation_action_roles"])
        self.assertEqual(self._act(0, role="PRODUCT_OWNER").status_code, 403)
        self.assertEqual(self._act(0, role="ADMIN").status_code, 200)

        cfg.situation_action_roles = ["DEVELOPER"]
        cfg.save(update_fields=["situation_action_roles"])
        self.assertEqual(self._act(2, role="DEVELOPER").status_code, 200)

    def test_settings_validate_situation_action_roles_strictly(self, _h):
        ok = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"situation_action_roles": ["product_owner", "ARCHITECT", "ARCHITECT"]}),
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertEqual(ok.json()["situation_action_roles"], ["PRODUCT_OWNER", "ARCHITECT"])

        empty_ok = self.client.put(
            "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
            data=json.dumps({"situation_action_roles": []}),
            content_type="application/json",
        )
        self.assertEqual(empty_ok.status_code, 200)
        self.assertEqual(empty_ok.json()["situation_action_roles"], [])

        for bad_val in (["<script>"], ["ROLE_1"], ["ÄRZTIN"], ["MIT LEERZEICHEN"], [""]):
            bad = self.client.put(
                "/api/v1/settings/", headers={"X-KIKokon-Role": "ADMIN"},
                data=json.dumps({"situation_action_roles": bad_val}),
                content_type="application/json",
            )
            self.assertEqual(bad.status_code, 422, bad_val)

    def test_parse_keeps_only_allowed_actions(self, _h):
        actions = parse_actions(ANSWER)
        self.assertEqual([a["type"] for a in actions], ["set_status", "sync", "create_task"])
        self.assertEqual(parse_actions("kein Block"), [])
        self.assertEqual(parse_actions("```aktionen\nkaputt\n```"), [])

    def test_situation_lists_tasks_and_survives_sleeping_worker(self, _h):
        text = build_situation(self.project)
        self.assertIn(f"{self.t1.task_key} [REVIEW] Fertig", text)
        self.assertIn("Worker schläft", text)
        cfg = SystemSettings.get_solo()
        cfg.situation_max_chars = 2000
        cfg.save()
        Task.objects.bulk_create([Task(title="x" * 80, project=self.project) for _ in range(60)])
        self.assertIn("gekürzt", build_situation(self.project))

    def test_situation_builds_limited_to_target_application(self, _h):
        from apps.cicd.models import BuildRun

        other = Project.objects.create(name="Fremd", repo_path="/home/runner/fremd")
        BuildRun.objects.create(
            project=other, application=other.primary_application, commit_sha="f" * 40,
            commit_message="Fremder Build", status="SUCCESS",
        )
        BuildRun.objects.create(commit_sha="e" * 40, commit_message="Build ohne Ziel", status="SUCCESS")
        BuildRun.objects.create(
            project=self.project, application=self.project.primary_application, commit_sha="a" * 40,
            commit_message="Eigener Build", status="SUCCESS",
        )
        text = build_situation(self.project)
        self.assertIn("Eigener Build", text)
        self.assertNotIn("Fremder Build", text)
        self.assertNotIn("Build ohne Ziel", text)

    @patch.dict("os.environ", {"CI_COMMIT_SHA": "abcdef1234"})
    def test_running_commit_only_for_self_instance(self, _h):
        self.assertNotIn("läuft auf Commit abcdef1", build_situation(self.project))
        self.project.is_self = True
        self.project.save()
        self.assertIn("läuft auf Commit abcdef1", build_situation(self.project))

    def test_concept_out_shows_actions_only_when_enabled(self, _h):
        data = self.client.get(f"/api/v1/concepts/{self.thread.id}").json()
        self.assertTrue(data["situation_enabled"])
        self.assertEqual(len(data["messages"][0]["actions"]), 3)
        r = self.client.put(
            f"/api/v1/concepts/{self.thread.id}/situation", data=json.dumps({"enabled": False}), content_type="application/json"
        )
        self.assertEqual(r.json()["messages"][0]["actions"], [])
        self.assertEqual(self._act(0).status_code, 409)

    def test_execute_set_status_once_and_logs(self, _h):
        r = self._act(0)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["ok"])
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.status, "CLOSED")
        self.assertIsNotNone(self.t1.completed_at)
        self.assertEqual(self._act(0).status_code, 409)  # nicht doppelt
        log = ThreadConversationMessage.objects.filter(thread=self.thread, role="SYSTEM").get()
        self.assertIn("Morgan", log.content)

    def test_create_task_and_unknown_index(self, _h):
        r = self._act(2)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(Task.objects.get(project=self.project, title="Doku nachziehen", status="TODO").task_kind, "PRUEFUNG")
        self.assertEqual(self._act(7).status_code, 404)

    def test_unknown_task_kind_is_rejected(self, _h):
        self.msg.content = ANSWER.replace("PRUEFUNG", "UNBEKANNT")
        self.msg.save(update_fields=["content"])
        self.assertEqual(self._act(2).status_code, 422)
        self.assertFalse(Task.objects.filter(title="Doku nachziehen").exists())

    def test_failed_action_is_reported_and_retryable(self, _h):
        self.t2.is_paused = True
        self.t2.save()
        r = self._act(1)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["ok"])
        self.assertIn("pausiert", r.json()["message"])
        self.t2.is_paused = False
        self.t2.save()
        with patch("apps.ai_assistant.router.sync_task_worktree_with_main") as sync:
            r = self._act(1)
        self.assertTrue(r.json()["ok"], r.content)
        self.assertEqual(actor_name(sync.call_args[0][0]), "Morgan")

    @patch("apps.ai_assistant.router.run_in_background")
    @patch("apps.ai_assistant.router.TaskWorktreeService.get_worktree_status")
    def test_sync_action_reports_missing_release_as_conflict_and_logs_it(self, worktree, background, _h):
        response = self._act(1)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "release_required")
        self.msg.refresh_from_db()
        self.assertFalse(self.msg.executed_actions[0]["ok"])
        self.assertEqual(self.msg.executed_actions[0]["message"], response.json()["detail"])
        worktree.assert_not_called()
        background.assert_not_called()

    def test_foreign_message_rejected(self, _h):
        other = ProjectThread.objects.create(project=self.project, title="Anderer", thread_kind="CONCEPT")
        foreign = ThreadConversationMessage.objects.create(thread=other, role="ASSISTANT", content=ANSWER)
        self.assertEqual(self._act(0, foreign).status_code, 404)

    # Kein echter Repo-Kontext: sonst fragt der Test den Worker ab und weckt ihn notfalls (bis 18 s)
    @patch("apps.ai_assistant.repo_context.build_concept_repo_context", return_value="")
    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_turn_sends_situation_in_prompt(self, meta, _repo, _h):
        cfg = SystemSettings.get_solo()
        cfg.litellm_base_url = "http://gateway:4000/v1"
        cfg.save()
        self.thread.ai_provider, self.thread.ai_model = "litellm", "claude-sonnet"
        self.thread.save()
        meta.return_value = {"text": "ok", "model": "claude-sonnet", "requested_model": "claude-sonnet", "tokens": 1}
        with patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)), \
             patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "k"}):
            r = self.client.post(
                f"/api/v1/concepts/{self.thread.id}/messages", data=json.dumps({"text": "Wie ist die Lage?"}), content_type="application/json"
            )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn("LAGEBILD", str(meta.call_args))
        self.assertIn("```aktionen", str(meta.call_args))
