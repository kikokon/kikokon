"""Phase 4.3: Ziel-Struktur am Konzept – Ableitung, Bestätigung, Task-Prompt."""
import copy
import json
from unittest.mock import patch

from django.test import TestCase
from django.test.client import Client

from apps.ai_assistant import concept_service as svc
from apps.ai_assistant.target_structure import SECTION_MARKER, add_target_structure, build_target_structure_section
from apps.projects.models import Project, ProjectThread
from apps.projects.tests_concepts import PLAN
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

STRUCTURE = "- Backend: `backend/apps/roles/`\n- Katalog nutzt `apps.projects.models_applications`, nichts kopieren"


def plan_with_structure(text=STRUCTURE):
    plan = copy.deepcopy(PLAN)
    plan["target_structure_markdown"] = text
    return plan


class TargetStructureTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.project = Project.objects.create(name="ThreadWeaver", repo_path="/home/runner/tw")
        cfg = SystemSettings.get_solo()
        cfg.litellm_base_url = "http://gateway:4000/v1"
        cfg.save()

    def _send(self, method, url, body=None):
        return getattr(self.client, method)(url, data=json.dumps(body or {}), content_type="application/json")

    def _concept(self):
        with patch.dict("os.environ", {"LITELLM_BASE_URL": "http://gateway:4000/v1", "LITELLM_API_KEY": "central-key"}):
            r = self._send("post", "/api/v1/concepts/", {
                "project_id": str(self.project.id), "title": "Rollen & Katalog", "ai_provider": "litellm", "ai_model": "claude-sonnet",
            })
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]

    def test_plan_prompt_asks_for_the_target_structure(self):
        self.assertIn("target_structure_markdown", svc.PLAN_SYSTEM_PROMPT)
        svc.PLAN_SYSTEM_PROMPT.format(skills="a", categories="b")  # Platzhalter bleiben gültig

    def test_draft_keeps_the_structure_and_old_drafts_stay_valid(self):
        self.assertEqual(svc.normalize_plan(plan_with_structure())["target_structure_markdown"], STRUCTURE)
        self.assertEqual(svc.normalize_plan(copy.deepcopy(PLAN))["target_structure_markdown"], "")
        self.assertEqual(len(svc.normalize_plan(plan_with_structure("x" * 9000))["target_structure_markdown"]), 6000)

    def test_structure_counts_only_after_the_po_applied_the_plan(self):
        cid = self._concept()
        r = self._send("put", f"/api/v1/concepts/{cid}/plan-draft", {"draft": plan_with_structure()})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["plan_draft"]["draft"]["target_structure_markdown"], STRUCTURE)
        self.assertEqual(r.json()["target_structure"], "")  # noch Entwurf, nicht bestätigt
        r = self._send("post", f"/api/v1/concepts/{cid}/apply-plan")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["concept"]["target_structure"], STRUCTURE)

    def test_every_task_of_the_concept_gets_the_structure_in_its_prompt(self):
        cid = self._concept()
        self._send("put", f"/api/v1/concepts/{cid}/plan-draft", {"draft": plan_with_structure()})
        self._send("post", f"/api/v1/concepts/{cid}/apply-plan")
        tasks = list(Task.objects.filter(thread__source_concept_id=cid))
        self.assertEqual(len(tasks), 3)
        for task in tasks:
            prompt = add_target_structure("Auftrag", task)
            self.assertIn(SECTION_MARKER, prompt)
            self.assertIn("backend/apps/roles/", prompt)
            self.assertIn("Rollen & Katalog", prompt)
            self.assertEqual(add_target_structure(prompt, task), prompt)

    def test_later_change_reaches_the_tasks_and_empty_removes_the_section(self):
        cid = self._concept()
        self._send("put", f"/api/v1/concepts/{cid}/plan-draft", {"draft": plan_with_structure()})
        self._send("post", f"/api/v1/concepts/{cid}/apply-plan")
        task = Task.objects.filter(thread__source_concept_id=cid).first()
        r = self._send("put", f"/api/v1/concepts/{cid}/target-structure", {"target_structure": "  Alles nach `backend/apps/katalog/`  "})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["target_structure"], "Alles nach `backend/apps/katalog/`")
        task = Task.objects.get(id=task.id)
        self.assertIn("backend/apps/katalog/", build_target_structure_section(task))
        self.assertNotIn("backend/apps/roles/", build_target_structure_section(task))
        self._send("put", f"/api/v1/concepts/{cid}/target-structure", {"target_structure": ""})
        self.assertEqual(add_target_structure("Auftrag", Task.objects.get(id=task.id)), "Auftrag")

    def test_too_long_structure_is_rejected(self):
        cid = self._concept()
        r = self._send("put", f"/api/v1/concepts/{cid}/target-structure", {"target_structure": "x" * 6001})
        self.assertEqual(r.status_code, 422)

    def test_plan_without_structure_keeps_an_existing_one(self):
        cid = self._concept()
        self._send("put", f"/api/v1/concepts/{cid}/target-structure", {"target_structure": "Von Hand gesetzt"})
        self._send("put", f"/api/v1/concepts/{cid}/plan-draft", {"draft": copy.deepcopy(PLAN)})
        r = self._send("post", f"/api/v1/concepts/{cid}/apply-plan")
        self.assertEqual(r.json()["concept"]["target_structure"], "Von Hand gesetzt")

    def test_tasks_outside_a_concept_get_nothing(self):
        thread = ProjectThread.objects.create(project=self.project, title="Frei")
        in_thread = Task.objects.create(title="T", project=self.project, thread=thread)
        loose = Task.objects.create(title="L", project=self.project)
        self.assertEqual(add_target_structure("Auftrag", in_thread), "Auftrag")
        self.assertEqual(add_target_structure("Auftrag", loose), "Auftrag")
        self.assertEqual(add_target_structure("Auftrag", None), "Auftrag")

    @patch("apps.ai_assistant.router._ensure_task_ready_for_ai_implementation")
    @patch("apps.ai_assistant.router.start_background_cli_run")
    def test_worker_execute_sends_the_structure_to_the_cli(self, start_run, _ready):
        start_run.side_effect = RuntimeError("stop")
        cid = self._concept()
        self._send("put", f"/api/v1/concepts/{cid}/plan-draft", {"draft": plan_with_structure()})
        self._send("post", f"/api/v1/concepts/{cid}/apply-plan")
        task = Task.objects.filter(thread__source_concept_id=cid).first()
        task.status = "IN_PROGRESS"
        task.save(update_fields=["status"])
        with self.assertRaises(RuntimeError):
            self._send("post", "/api/v1/ai/worker/execute", {
                "cli": "agy", "prompt": "Setze um", "task_id": str(task.id),
                "use_repo_context": True, "use_isolated_worktree": True, "async_mode": True,
            })
        prompt = start_run.call_args.kwargs["prompt"]
        self.assertIn(SECTION_MARKER, prompt)
        self.assertIn("backend/apps/roles/", prompt)
