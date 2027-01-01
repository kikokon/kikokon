import json
from unittest.mock import MagicMock, patch

from django.test import TestCase
from config.test_client import ApiReader
from django.test.client import Client

from apps.ai_assistant import concept_service as svc
from apps.projects.models import Project, ProjectThread, ThreadConversationMessage
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink

PLAN = {
    "summary_markdown": "Erst Rollen, dann Katalog.",
    "threads": [
        {
            "key": "A",
            "title": "Rollenprofile",
            "objective": "Ansicht je Rolle",
            "priority": "HIGH",
            "depends_on": [],
            "tasks": [
                {"key": "A1", "title": "Modell", "acceptance_criteria": ["Migration additiv"], "required_skill": "test-driven-development", "category": "BACKEND_SERVICE", "story_points": 3},
                {"key": "A2", "title": "API", "depends_on": ["A1"], "required_skill": "erfunden", "category": "GIBTSNICHT"},
            ],
        },
        {
            "key": "B",
            "title": "Anwendungskatalog",
            "depends_on": ["A"],
            "tasks": [{"key": "B1", "title": "Modelle", "depends_on": ["A2"]}],
        },
    ],
}


def gateway_reply(text, model="anthropic.claude-sonnet-4-5-20250929-v1:0"):
    return {"text": text, "model": model, "requested_model": "claude-sonnet", "tokens": 42}


class ConceptApiTests(TestCase):
    def setUp(self):
        self.client = ApiReader(HTTP_X_KIKOKON_ROLE="PRODUCT_OWNER")
        self.project = Project.objects.create(name="ThreadWeaver", repo_path="/home/runner/tw")
        cfg = SystemSettings.get_solo()
        cfg.litellm_base_url = "http://gateway:4000/v1"
        cfg.save()
        # Hintergrund-Runden laufen im Test synchron, damit Ergebnis und Status direkt prüfbar sind.
        bg = patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a))
        self.background = bg.start()
        self.addCleanup(bg.stop)
        # Repo-Kontext ist standardmäßig an: im Test nie den Worker wecken oder ansprechen
        rc = patch("apps.ai_assistant.repo_context.build_concept_repo_context", return_value="=== REPO-KONTEXT ===\nTESTREPO")
        self.repo_context = rc.start()
        self.addCleanup(rc.stop)

    def _post(self, url, body=None, **headers):
        return self.client.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)

    def _put(self, url, body):
        return self.client.put(url, data=json.dumps(body), content_type="application/json")

    def _create(self, provider="litellm", model="claude-sonnet"):
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post("/api/v1/concepts/", {
                "project_id": str(self.project.id),
                "title": "Rollen & Katalog",
                "objective": "Brainstorming",
                "ai_provider": provider,
                "ai_model": model,
            })
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    # --- Anlegen -----------------------------------------------------------

    def test_create_concept_thread(self):
        data = self._create()
        th = ProjectThread.objects.get(id=data["id"])
        self.assertEqual(th.thread_kind, "CONCEPT")
        self.assertEqual(th.ai_model, "claude-sonnet")
        self.assertEqual(data["messages"], [])
        listed = self.client.get(f"/api/v1/concepts/?project_id={self.project.id}").json()
        self.assertEqual([c["id"] for c in listed], [data["id"]])

    def test_litellm_without_token_rejected(self):
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": ""}):
            r = self._post("/api/v1/concepts/", {"project_id": str(self.project.id), "title": "X", "ai_provider": "litellm"})
        self.assertEqual(r.status_code, 400)

    def test_feature_thread_not_reachable_as_concept(self):
        th = ProjectThread.objects.create(project=self.project, title="Normal")
        self.assertEqual(self.client.get(f"/api/v1/concepts/{th.id}").status_code, 404)

    # --- Gespräch ----------------------------------------------------------

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_turn_saves_both_messages_and_pins_model(self, meta):
        meta.return_value = gateway_reply("Was ist das Ziel?")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Lass uns starten"}, HTTP_X_KIKOKON_USER="Morgan")
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual([m["role"] for m in data["messages"]], ["USER", "ASSISTANT"])
        self.assertEqual(data["messages"][0]["author_name"], "Morgan")
        self.assertEqual(data["ai_model_resolved"], "anthropic.claude-sonnet-4-5-20250929-v1:0")
        self.assertEqual(meta.call_args.kwargs["model"], "claude-sonnet")
        self.assertEqual(meta.call_args.kwargs["user_id"], "Morgan")

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_user_token_header_reaches_gateway(self, meta):
        meta.return_value = gateway_reply("ok")
        cid = self._create()["id"]
        with patch("apps.ai_assistant.litellm_service.LiteLLMService.__init__", return_value=None) as init, \
             patch("apps.ai_assistant.litellm_service.LiteLLMService.is_configured", return_value=True):
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"}, HTTP_X_KIKOKON_AI_TOKEN="user-tok")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(init.call_args.kwargs["user_token"], "user-tok")

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_model_drift_rejected_and_nothing_saved(self, meta):
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            meta.return_value = gateway_reply("Runde 1")
            self._post(f"/api/v1/concepts/{cid}/messages", {"text": "eins"})
            meta.return_value = gateway_reply("Runde 2", model="gpt-4o")
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "zwei"})
        self.assertEqual(r.status_code, 200)
        job = r.json()["job"]
        self.assertEqual((job["status"], job["error_code"], job["input"]), ("FAILED", 409, "zwei"))
        self.assertIn("Modellwechsel erkannt", job["error"])
        self.assertEqual(ThreadConversationMessage.objects.filter(thread_id=cid).count(), 2)

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_turn_runs_in_background_and_returns_immediately(self, meta):
        self.background.side_effect = None  # Hintergrund nicht ausführen: Runde bleibt "läuft"
        cid = self._create()["id"]
        r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["job"]["status"], r.json()["job"]["input"]), ("RUNNING", "Hallo"))
        self.assertEqual(r.json()["messages"], [])
        self.background.assert_called_once()
        meta.assert_not_called()
        # Zweite Runde, solange die erste läuft -> 409
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/messages", {"text": "noch was"}).status_code, 409)
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/derive-plan", {}).status_code, 409)

    def test_stale_running_job_does_not_block(self):
        from datetime import timedelta

        from django.utils import timezone

        self.background.side_effect = None
        cid = self._create()["id"]
        old = (timezone.now() - timedelta(minutes=30)).isoformat()
        ProjectThread.objects.filter(id=cid).update(concept_job={"status": "RUNNING", "kind": "message", "input": "x", "started_at": old})
        self.assertEqual(self.client.get(f"/api/v1/concepts/{cid}").json()["job"]["status"], "FAILED")
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/messages", {"text": "neu"}).status_code, 200)

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_successful_turn_marks_job_done(self, meta):
        meta.return_value = gateway_reply("ok")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(r.json()["job"]["status"], "DONE")

    def test_long_concept_document_is_not_cut_at_16k(self):
        th = ProjectThread.objects.get(id=self._create()["id"])
        th.documentation_markdown = "A" * 34000 + "ENDE-TEIL-C"
        self.assertIn("ENDE-TEIL-C", svc.build_system_prompt(th))
        cfg = SystemSettings.get_solo()
        cfg.concept_doc_max_chars = 10000
        cfg.save()
        prompt = svc.build_system_prompt(th)
        self.assertNotIn("ENDE-TEIL-C", prompt)
        self.assertIn("nach 10000 Zeichen gekürzt", prompt)

    def test_archive_hides_and_restore_shows(self):
        cid = self._create()["id"]
        r = self._post(f"/api/v1/concepts/{cid}/archive", {"archived": True})
        self.assertTrue(r.json()["archived"])
        listed = self.client.get(f"/api/v1/concepts/?project_id={self.project.id}").json()
        self.assertEqual(listed, [])
        with_archived = self.client.get(f"/api/v1/concepts/?project_id={self.project.id}&include_archived=true").json()
        self.assertEqual([c["id"] for c in with_archived], [cid])
        self.assertFalse(self._post(f"/api/v1/concepts/{cid}/archive", {"archived": False}).json()["archived"])

    def test_delete_removes_concept_but_keeps_derived_threads(self):
        cid = self._create()["id"]
        concept = ProjectThread.objects.get(id=cid)
        ThreadConversationMessage.objects.create(thread=concept, role="USER", content="x")
        derived = ProjectThread.objects.create(project=self.project, title="Abgeleitet", source_concept=concept)
        r = self.client.delete(f"/api/v1/concepts/{cid}")
        self.assertEqual(r.json(), {"success": True, "derived_threads_kept": 1})
        self.assertFalse(ProjectThread.objects.filter(id=cid).exists())
        self.assertFalse(ThreadConversationMessage.objects.filter(thread_id=cid).exists())
        derived.refresh_from_db()
        self.assertIsNone(derived.source_concept_id)

    def test_delete_blocked_while_round_running(self):
        self.background.side_effect = None
        cid = self._create()["id"]
        self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(self.client.delete(f"/api/v1/concepts/{cid}").status_code, 409)
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/archive", {"archived": True}).status_code, 409)

    def test_feature_thread_cannot_be_deleted_via_concepts(self):
        th = ProjectThread.objects.create(project=self.project, title="Feature")
        self.assertEqual(self.client.delete(f"/api/v1/concepts/{th.id}").status_code, 404)
        self.assertTrue(ProjectThread.objects.filter(id=th.id).exists())

    def test_provider_prefix_is_not_drift(self):
        self.assertTrue(svc.same_model("bedrock/anthropic.claude-x", "anthropic.claude-x"))
        self.assertFalse(svc.same_model("claude-sonnet-4-5", "claude-opus-4-5"))

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_paused_thread_blocks_turn(self, meta):
        cid = self._create()["id"]
        ProjectThread.objects.filter(id=cid).update(is_paused=True)
        r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(r.status_code, 423)
        meta.assert_not_called()

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_gateway_error_returns_502(self, meta):
        meta.side_effect = RuntimeError("LiteLLM Gateway error: down")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(r.json()["job"]["error_code"], 502)
        self.assertEqual(ThreadConversationMessage.objects.filter(thread_id=cid).count(), 0)

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_long_history_is_summarized_and_recent_kept_verbatim(self, meta):
        cfg = SystemSettings.get_solo()
        cfg.concept_summary_trigger_chars = 2000
        cfg.concept_recent_messages = 2
        cfg.save()
        cid = self._create()["id"]
        th = ProjectThread.objects.get(id=cid)
        for i in range(6):
            ThreadConversationMessage.objects.create(thread=th, role="USER" if i % 2 == 0 else "ASSISTANT", content=f"Runde{i} " + "x" * 500)
        meta.side_effect = [gateway_reply("## Ziel\nZUSAMMENFASSUNG"), gateway_reply("Antwort")]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "weiter"})
        self.assertEqual(r.status_code, 200, r.content)
        th.refresh_from_db()
        self.assertIn("ZUSAMMENFASSUNG", th.conversation_summary)
        self.assertEqual(th.conversation.filter(summarized=True).count(), 4)
        turn_prompt = meta.call_args_list[1].kwargs["messages"][1]["content"]
        self.assertIn("ZUSAMMENFASSUNG", turn_prompt)
        self.assertIn("Runde4", turn_prompt)
        self.assertIn("Runde5", turn_prompt)
        self.assertNotIn("Runde0", turn_prompt)

    @patch("apps.ai_assistant.worker_service.WorkerService.execute_cli")
    def test_worker_provider_uses_cli_with_repo(self, execute_cli):
        execute_cli.return_value = {"success": True, "output": "Antwort", "model": "worker-claude-cli", "duration_ms": 5}
        cid = self._create(provider="worker-claude", model="")["id"]
        r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo", "use_repo_context": True})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(execute_cli.call_args.kwargs["cli"], "claude")
        self.assertEqual(execute_cli.call_args.kwargs["cwd"], "/home/runner/tw")
        self.assertEqual(r.json()["ai_model_resolved"], "worker-claude-cli")

    @patch("apps.ai_assistant.worker_service.WorkerService.execute_cli")
    def test_repo_context_is_default_and_remembered(self, execute_cli):
        execute_cli.return_value = {"success": True, "output": "Antwort", "model": "worker-claude-cli", "duration_ms": 5}
        cid = self._create(provider="worker-claude", model="")["id"]
        self.assertTrue(self.client.get(f"/api/v1/concepts/{cid}").json()["use_repo_context"])
        self._post(f"/api/v1/concepts/{cid}/messages", {"text": "Hallo"})
        self.assertEqual(execute_cli.call_args.kwargs["cwd"], "/home/runner/tw")
        self.assertIn("TESTREPO", execute_cli.call_args.kwargs["prompt"])
        # abwählen wird gemerkt, auch für die nächste Runde ohne Angabe
        r = self._post(f"/api/v1/concepts/{cid}/messages", {"text": "ohne", "use_repo_context": False})
        self.assertFalse(r.json()["use_repo_context"])
        self._post(f"/api/v1/concepts/{cid}/messages", {"text": "weiter"})
        self.assertIsNone(execute_cli.call_args.kwargs["cwd"])

    @patch("apps.ai_assistant.worker_service.WorkerService.execute_cli")
    def test_derive_plan_reads_repo(self, execute_cli):
        execute_cli.return_value = {
            "success": True,
            "output": "```plan\n" + json.dumps(PLAN) + "\n```",
            "model": "worker-claude-cli",
            "duration_ms": 5,
        }
        cid = self._create(provider="worker-claude", model="")["id"]
        r = self._post(f"/api/v1/concepts/{cid}/derive-plan", {})
        self.assertEqual(r.json()["job"]["status"], "DONE", r.content)
        self.assertEqual(execute_cli.call_args.kwargs["cwd"], "/home/runner/tw")
        self.assertIn("TESTREPO", execute_cli.call_args.kwargs["prompt"])

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_switch_model_resets_pin_and_logs(self, meta):
        meta.return_value = gateway_reply("eins")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            self._post(f"/api/v1/concepts/{cid}/messages", {"text": "eins"})
        r = self._post(f"/api/v1/concepts/{cid}/switch-model", {"ai_provider": "litellm", "ai_model": "gpt-4o", "reason": "Vergleich"})
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data["ai_model_resolved"], "")
        self.assertEqual(data["messages"][-1]["role"], "SYSTEM")
        self.assertIn("Vergleich", data["messages"][-1]["content"])

    def test_update_document(self):
        cid = self._create()["id"]
        r = self._put(f"/api/v1/concepts/{cid}/document", {"documentation_markdown": "# Konzept"})
        self.assertEqual(r.json()["documentation_markdown"], "# Konzept")

    # --- Plan --------------------------------------------------------------

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_derive_plan_parses_and_normalizes(self, meta):
        meta.return_value = gateway_reply("Hier der Plan:\n```plan\n" + json.dumps(PLAN) + "\n```")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/derive-plan", {"instructions": "max. 2 Threads"})
        self.assertEqual(r.status_code, 200, r.content)
        draft = r.json()["plan_draft"]["draft"]
        self.assertEqual([t["key"] for t in draft["threads"]], ["A", "B"])
        a2 = draft["threads"][0]["tasks"][1]
        self.assertEqual(a2["required_skill"], "none")
        self.assertEqual(a2["category"], "GENERAL")
        self.assertIn("max. 2 Threads", meta.call_args.kwargs["messages"][1]["content"])

    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_derive_without_block_is_400(self, meta):
        meta.return_value = gateway_reply("Leider kein Plan")
        cid = self._create()["id"]
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._post(f"/api/v1/concepts/{cid}/derive-plan", {})
        self.assertEqual((r.json()["job"]["status"], r.json()["job"]["error_code"]), ("FAILED", 400))

    def test_cycle_and_unknown_dependency_rejected(self):
        cid = self._create()["id"]
        cyclic = json.loads(json.dumps(PLAN))
        cyclic["threads"][0]["tasks"][0]["depends_on"] = ["A2"]
        r = self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": cyclic})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Zyklische", r.json()["detail"])
        unknown = json.loads(json.dumps(PLAN))
        unknown["threads"][1]["depends_on"] = ["Z"]
        r = self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": unknown})
        self.assertEqual(r.status_code, 400)
        self.assertIn("„Z“", r.json()["detail"])

    def test_plan_task_kind(self):
        cid = self._create()["id"]
        draft = {"threads": [{"title": "Analyse", "tasks": [{"title": "Bestand", "kind": "UNBEKANNT"}]}]}
        url = f"/api/v1/concepts/{cid}/plan-draft"
        self.assertEqual(self._put(url, {"draft": draft}).status_code, 422)
        draft["threads"][0]["tasks"][0]["kind"] = "PRUEFUNG"
        self.assertEqual(self._put(url, {"draft": draft}).status_code, 200)
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/apply-plan").status_code, 200)
        self.assertEqual(Task.objects.get(title="Bestand").task_kind, "PRUEFUNG")

    def test_apply_plan_creates_ordered_threads_tasks_and_links(self):
        existing = ProjectThread.objects.create(project=self.project, title="Alt", position=4)
        cid = self._create()["id"]
        self.assertEqual(self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": PLAN}).status_code, 200)
        r = self._post(f"/api/v1/concepts/{cid}/apply-plan", HTTP_X_KIKOKON_USER="Morgan")
        self.assertEqual(r.status_code, 200, r.content)
        created = r.json()["created_threads"]
        self.assertEqual([c["position"] for c in created], [5, 6])
        a = ProjectThread.objects.get(id=created[0]["id"])
        b = ProjectThread.objects.get(id=created[1]["id"])
        self.assertEqual(a.source_concept_id, ProjectThread.objects.get(id=cid).id)
        self.assertEqual(list(b.blocked_by.all()), [a])
        a_tasks = list(Task.objects.filter(thread=a).order_by("position"))
        self.assertEqual([(t.title, t.position) for t in a_tasks], [("Modell", 1), ("API", 2)])
        self.assertIn("Migration additiv", a_tasks[0].description)
        self.assertTrue(TaskLink.objects.filter(source_task=a_tasks[0], target_task=a_tasks[1], link_type="BLOCKS").exists())
        b1 = Task.objects.get(thread=b)
        self.assertTrue(TaskLink.objects.filter(source_task=a_tasks[1], target_task=b1, link_type="BLOCKS").exists())
        concept = r.json()["concept"]
        self.assertTrue(concept["plan_applied"])
        self.assertIn("## Umsetzungsplan", concept["documentation_markdown"])
        self.assertEqual(existing.position, 4)
        # zweites Mal → 409, nichts doppelt
        again = self._post(f"/api/v1/concepts/{cid}/apply-plan")
        self.assertEqual(again.status_code, 409)
        self.assertEqual(ProjectThread.objects.filter(source_concept_id=cid).count(), 2)

    def test_apply_plan_sets_concept_tag_and_order(self):
        from apps.ai_assistant.concept_service import plan_order

        # B1 kommt in der Plan-Liste nach A2; ein Task von B, der zuerst steht, muss trotzdem nach A kommen
        plan = json.loads(json.dumps(PLAN))
        plan["threads"].insert(0, plan["threads"].pop(1))
        self.assertEqual(plan_order(plan), {"A1": 1, "A2": 2, "B1": 3})
        cid = self._create()["id"]
        key = ProjectThread.objects.get(id=cid).thread_key.lower().replace("-", "")
        self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": PLAN})
        r = self._post(f"/api/v1/concepts/{cid}/apply-plan")
        self.assertEqual(r.status_code, 200, r.content)
        tasks = {t.plan_key: t for t in Task.objects.filter(thread__source_concept_id=cid)}
        self.assertEqual({k: t.plan_step for k, t in tasks.items()}, {"A1": 1, "A2": 2, "B1": 3})
        self.assertIn(f"konzept-{key}", tasks["A1"].tags)
        self.assertIn(f"konzept-{key}", ProjectThread.objects.get(id=r.json()["created_threads"][0]["id"]).tags)
        concept = r.json()["concept"]
        self.assertIn("### Umsetzungsreihenfolge", concept["documentation_markdown"])
        rows = concept["plan_tasks"]
        self.assertEqual([x["plan_key"] for x in rows], ["A1", "A2", "B1"])
        self.assertEqual(rows[0]["waiting_for"], [])
        self.assertEqual(rows[1]["waiting_for"], [tasks["A1"].task_key])
        # Tag-Filter der Task-Liste findet alle Tasks des Konzepts
        listed = self.client.get("/api/v1/tasks").json()
        self.assertEqual(sum(1 for t in listed if f"konzept-{key}" in t["tags"]), 3)
        self.assertEqual({t["plan_key"] for t in listed if t["plan_key"]}, {"A1", "A2", "B1"})

    def test_backfill_migration_for_applied_plan(self):
        import importlib

        from django.apps import apps as global_apps

        backfill = importlib.import_module("apps.tasks.migrations.0021_backfill_concept_plan_order").backfill
        cid = self._create()["id"]
        self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": PLAN})
        self._post(f"/api/v1/concepts/{cid}/apply-plan")
        Task.objects.filter(thread__source_concept_id=cid).update(plan_key="", plan_step=None, tags=["aus-konzept"])
        backfill(global_apps, None)
        backfill(global_apps, None)  # idempotent
        tasks = {t.plan_key: t for t in Task.objects.filter(thread__source_concept_id=cid)}
        self.assertEqual({k: t.plan_step for k, t in tasks.items()}, {"A1": 1, "A2": 2, "B1": 3})
        key = ProjectThread.objects.get(id=cid).thread_key.lower().replace("-", "")
        self.assertEqual(tasks["B1"].tags, ["aus-konzept", f"konzept-{key}"])

    def test_apply_is_atomic(self):
        cid = self._create()["id"]
        self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": PLAN})
        with patch("apps.tasks.models.TaskLink.objects.get_or_create", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                svc.apply_plan(ProjectThread.objects.get(id=cid))
        self.assertEqual(ProjectThread.objects.filter(source_concept_id=cid).count(), 0)
        self.assertEqual(Task.objects.count(), 0)
        self.assertFalse(ProjectThread.objects.get(id=cid).plan_draft.get("applied"))


class ConceptReleaseOrderTests(TestCase):
    """TW-338: Planübernahme in Release-Reihenfolge (neues oder vorhandenes Release)."""

    setUp = ConceptApiTests.setUp
    _post = ConceptApiTests._post
    _put = ConceptApiTests._put
    _create = ConceptApiTests._create

    def _plan(self, release):
        # B steht in der Liste zuerst, hängt aber von A ab → Anlage-Reihenfolge ≠ Plan-Reihenfolge
        plan = json.loads(json.dumps(PLAN))
        plan["threads"].insert(0, plan["threads"].pop(1))
        plan["release"] = release
        return plan

    def _apply(self, release):
        cid = self._create()["id"]
        r = self._put(f"/api/v1/concepts/{cid}/plan-draft", {"draft": self._plan(release)})
        self.assertEqual(r.status_code, 200, r.content)
        return cid, self._post(f"/api/v1/concepts/{cid}/apply-plan")

    def test_new_release_positions_tasks_in_plan_order(self):
        cid, r = self._apply({"version": "v2.0.0", "title": "Rollen", "goal": ""})
        self.assertEqual(r.status_code, 200, r.content)
        tasks = {t.plan_key: t for t in Task.objects.filter(thread__source_concept_id=cid)}
        self.assertEqual({k: t.release_position for k, t in tasks.items()}, {"A1": 1, "A2": 2, "B1": 3})
        self.assertEqual({t.release.version for t in tasks.values()}, {"v2.0.0"})
        # keine manuellen Plankennungen in Titel oder Beschreibung
        for key, t in tasks.items():
            self.assertNotIn(key, t.title)
            self.assertNotIn(f"{key} ", t.description)

    def test_existing_release_appends_in_plan_order(self):
        from apps.projects.models import ProjectRelease

        rel = ProjectRelease.objects.create(project=self.project, version="v1.9.0", title="Vorhanden")
        old = [Task.objects.create(title=f"Alt {i}", project=self.project, release=rel) for i in range(2)]
        self.assertEqual([t.release_position for t in old], [1, 2])
        cid, r = self._apply({"release_id": str(rel.id), "version": "", "title": "", "goal": ""})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["concept"]["plan_draft"]["release_id"], str(rel.id))
        tasks = {t.plan_key: t for t in Task.objects.filter(thread__source_concept_id=cid)}
        self.assertEqual({k: (t.release_id, t.release_position) for k, t in tasks.items()},
                         {"A1": (rel.id, 3), "A2": (rel.id, 4), "B1": (rel.id, 5)})
        self.assertEqual(ProjectRelease.objects.filter(project=self.project).count(), 1)
        # Abhängigkeiten vollständig übernommen
        self.assertTrue(TaskLink.objects.filter(source_task=tasks["A1"], target_task=tasks["A2"], link_type="BLOCKS").exists())
        self.assertTrue(TaskLink.objects.filter(source_task=tasks["A2"], target_task=tasks["B1"], link_type="BLOCKS").exists())
        self.assertEqual(list(tasks["B1"].thread.blocked_by.all()), [tasks["A1"].thread])
        # wiederholte Übernahme: 409, keine doppelten Tasks oder Positionen
        self.assertEqual(self._post(f"/api/v1/concepts/{cid}/apply-plan").status_code, 409)
        positions = list(Task.objects.filter(release=rel).values_list("release_position", flat=True))
        self.assertEqual(sorted(positions), [1, 2, 3, 4, 5])

    def test_unsuitable_release_rejected_without_changes(self):
        from apps.projects.models import ProjectRelease

        other = Project.objects.create(name="Fremd")
        foreign = ProjectRelease.objects.create(project=other, version="v1", title="Fremd")
        shipped = ProjectRelease.objects.create(project=self.project, version="v1", title="Live", status="DEPLOYED_PROD")
        for rel in (foreign, shipped):
            cid, r = self._apply({"release_id": str(rel.id), "version": "", "title": "", "goal": ""})
            self.assertEqual(r.status_code, 400, r.content)
            self.assertEqual(Task.objects.filter(thread__source_concept_id=cid).count(), 0)
            self.assertFalse(ProjectThread.objects.get(id=cid).plan_draft.get("applied"))


class OrderingTests(TestCase):
    def setUp(self):
        self.client = ApiReader()
        self.project = Project.objects.create(name="P")

    def _put(self, url, body):
        return self.client.put(url, data=json.dumps(body), content_type="application/json")

    def test_order_without_positions_unchanged(self):
        t1 = ProjectThread.objects.create(project=self.project, title="eins")
        t2 = ProjectThread.objects.create(project=self.project, title="zwei")
        ProjectThread.objects.filter(id=t1.id).update(title="eins!")  # updated_at bleibt; Reihenfolge nach -updated_at
        ids = [t["id"] for t in self.client.get(f"/api/v1/projects/{self.project.id}/threads/").json()]
        expected = [str(t.id) for t in ProjectThread.objects.filter(project=self.project).order_by("-updated_at")]
        self.assertEqual(ids, expected)
        self.assertEqual(set(ids), {str(t1.id), str(t2.id)})

    def test_threads_order_and_foreign_ids(self):
        t1 = ProjectThread.objects.create(project=self.project, title="eins")
        t2 = ProjectThread.objects.create(project=self.project, title="zwei")
        r = self._put(f"/api/v1/projects/{self.project.id}/threads-order", {"ids": [str(t2.id), str(t1.id)]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([t["title"] for t in r.json()], ["zwei", "eins"])
        other = ProjectThread.objects.create(project=Project.objects.create(name="Q"), title="fremd")
        r = self._put(f"/api/v1/projects/{self.project.id}/threads-order", {"ids": [str(other.id)]})
        self.assertEqual(r.status_code, 400)

    def test_tasks_order_and_next_task_skips_blocked(self):
        th = ProjectThread.objects.create(project=self.project, title="T")
        a = Task.objects.create(project=self.project, thread=th, title="A")
        b = Task.objects.create(project=self.project, thread=th, title="B")
        c = Task.objects.create(project=self.project, thread=th, title="C")
        r = self._put(f"/api/v1/projects/{self.project.id}/threads/{th.id}/tasks-order", {"ids": [str(b.id), str(a.id), str(c.id)]})
        self.assertEqual(r.status_code, 200)
        TaskLink.objects.create(source_task=c, target_task=b, link_type="BLOCKS")
        nxt = self.client.get(f"/api/v1/projects/{self.project.id}/threads/{th.id}/next-task").json()
        self.assertEqual(nxt["title"], "A")
        self.assertEqual(nxt["blocked_task_ids"], [str(b.id)])
        Task.objects.filter(id=c.id).update(status="DONE")
        nxt = self.client.get(f"/api/v1/projects/{self.project.id}/threads/{th.id}/next-task").json()
        self.assertEqual(nxt["title"], "B")
        foreign = Task.objects.create(project=self.project, title="ohne Thread")
        r = self._put(f"/api/v1/projects/{self.project.id}/threads/{th.id}/tasks-order", {"ids": [str(foreign.id)]})
        self.assertEqual(r.status_code, 400)


class ConceptUsageTests(TestCase):
    @patch("apps.ai_assistant.litellm_service.LiteLLMService.chat_completion_meta")
    def test_concept_calls_count_in_project_usage(self, meta):
        meta.return_value = gateway_reply("Antwort")
        project = Project.objects.create(name="P")
        cfg = SystemSettings.get_solo()
        cfg.litellm_base_url = "http://gateway:4000/v1"
        cfg.save()
        th = ProjectThread.objects.create(project=project, title="K", thread_kind="CONCEPT", ai_provider="litellm", ai_model="m")
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "k"}):
            svc.run_turn(th, "Hallo", actor="Morgan")
        usage = ApiReader().get(f"/api/v1/ai/projects/{project.id}/usage").json()
        self.assertEqual(usage["total_prompts"], 1)
        self.assertEqual(usage["by_person"][0]["person"], "Morgan")


class ConceptPromptHistoryTests(TestCase):
    def test_concept_logs_visible_with_project_filter(self):
        from apps.ai_assistant.models import PromptLog

        project = Project.objects.create(name="P")
        other = Project.objects.create(name="Q")
        th = ProjectThread.objects.create(project=project, title="Rollen", thread_kind="CONCEPT")
        PromptLog.objects.create(thread=th, model_name="m", prompt_purpose="CONCEPT", user_prompt="u", response_text="r")
        c = ApiReader()
        search = c.get(f"/api/v1/ai/prompts/search?project_id={project.id}", role="ADMIN").json()
        self.assertEqual(search["total"], 1)
        self.assertEqual(search["items"][0]["thread_title"], "Rollen")
        listed = c.get(f"/api/v1/ai/prompts?project_id={project.id}", role="ADMIN").json()
        self.assertEqual([(x["prompt_purpose"], x["thread_title"]) for x in listed], [("CONCEPT", "Rollen")])
        self.assertEqual(c.get(f"/api/v1/ai/prompts/search?project_id={other.id}", role="ADMIN").json()["total"], 0)


class ImportedDocTests(TestCase):
    def test_apply_replaces_existing_plan_section(self):
        project = Project.objects.create(name="P")
        th = ProjectThread.objects.create(
            project=project, title="K", thread_kind="CONCEPT",
            documentation_markdown="# Konzept\n\n## Umsetzungsplan\n\nalt\n\n## Offen\n\nx",
        )
        svc.save_plan_draft(th, PLAN)
        svc.apply_plan(th)
        th.refresh_from_db()
        self.assertEqual(th.documentation_markdown.count("## Umsetzungsplan"), 1)
        self.assertNotIn("alt", th.documentation_markdown)
        self.assertIn("## Offen", th.documentation_markdown)


class NeutralDefaultsPromptTests(TestCase):
    def test_planning_prompts_state_neutral_defaults_rule(self):
        for prompt in (svc.CONCEPT_SYSTEM_PROMPT, svc.PLAN_SYSTEM_PROMPT):
            self.assertIn("Neutrale Standardwerte", prompt)
            self.assertIn("Konfiguration oder Startdaten", prompt)
        formatted = svc.PLAN_SYSTEM_PROMPT.format(skills="a", categories="b")
        self.assertIn("Neutrale Standardwerte", formatted)
