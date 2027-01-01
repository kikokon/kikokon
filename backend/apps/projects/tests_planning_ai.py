"""TW-122: KI-Dialog der Planungssitzung – Rückfragen, schema-geprüfter Vorschlag, die KI legt nichts an."""
import json
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from config.test_client import ApiReader
from django.utils import timezone

from apps.projects import services_planning_ai as ai
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_planning import ReleasePlanningSession
from apps.projects.services_planning import PlanningError, create_session
from apps.tasks.models import Task, TaskLink


def _block(proposal) -> str:
    return "Mein Vorschlag:\n\n```vorschlag\n" + json.dumps(proposal, ensure_ascii=False) + "\n```"


class PlanningProposalTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.project = Project.objects.create(name="ThreadWeaver")
        ProjectStage.objects.create(project=self.project, name="worker-teststage", stage_type="staging")
        self.api = Task.objects.create(project=self.project, title="Endpunkt", status="TODO")
        self.ui = Task.objects.create(project=self.project, title="Maske", status="TODO")
        self.docs = Task.objects.create(project=self.project, title="Doku", status="REFINEMENT")
        # Fixture: Die Maske wartet auf den Endpunkt
        TaskLink.objects.create(source_task=self.api, target_task=self.ui, link_type="BLOCKS")
        self.session = create_session(self.project, actor="morgan")
        self.url = f"/api/v1/projects/{self.project.id}/planning-sessions/{self.session.id}"

    def _release(self, order, keys, **extra):
        return {
            "version": f"1.{order}.0", "title": f"Release {order}", "order": order, "target_stage": "worker-teststage",
            "goal": "Ziel", "target_date": "2027-01-31", "target_date_kind": "soft", "constraints": "",
            "task_keys": keys, "rationale": "Gehört fachlich zusammen.", **extra,
        }

    def _proposal(self, *releases, **extra):
        return {"releases": list(releases), **extra}

    def _error(self, proposal) -> str:
        with self.assertRaises(PlanningError) as ctx:
            ai.validate_proposal(self.session, proposal)
        self.assertEqual(ctx.exception.status, 422)
        return str(ctx.exception)

    # -- Prüfung des Vorschlags --------------------------------------------------------------

    def test_valid_proposal_is_normalized(self):
        result = ai.validate_proposal(self.session, self._proposal(
            self._release(2, [self.ui.task_key.lower()]), self._release(1, [self.api.task_key]),
            unassigned=[{"task_key": self.docs.task_key, "reason": "Noch nicht geschärft"}], notes=" Hinweis ",
        ))
        self.assertEqual([r["order"] for r in result["releases"]], [1, 2])  # nach Reihenfolge sortiert
        self.assertEqual(result["releases"][1]["task_keys"], [self.ui.task_key])
        self.assertEqual(result["releases"][0]["target_date_kind"], "SOFT")
        self.assertEqual(result["releases"][0]["target_date"], "2027-01-31")
        self.assertIsNone(result["releases"][0]["existing_release_id"])
        self.assertEqual(result["unassigned"], [{"task_key": self.docs.task_key, "reason": "Noch nicht geschärft"}])
        self.assertEqual(result["notes"], "Hinweis")

    def test_tasks_left_out_by_the_ai_are_listed_as_unassigned(self):
        result = ai.validate_proposal(self.session, self._proposal(self._release(1, [self.api.task_key, self.ui.task_key])))
        self.assertEqual(result["unassigned"], [{"task_key": self.docs.task_key, "reason": ""}])

    def test_every_release_needs_a_rationale(self):
        for rationale in ("", "   ", None):
            with self.subTest(rationale=rationale):
                message = self._error(self._proposal(self._release(1, [self.api.task_key], rationale=rationale)))
                self.assertIn("rationale", message)
        release = self._release(1, [self.api.task_key])
        del release["rationale"]
        self.assertIn("rationale", self._error(self._proposal(release)))

    def test_dependencies_must_be_respected_in_the_order(self):
        message = self._error(self._proposal(self._release(1, [self.ui.task_key]), self._release(2, [self.api.task_key])))
        self.assertIn(f"{self.ui.task_key} wartet auf {self.api.task_key}", message)
        self.assertIn("früheren Release", message)
        # derselbe Release oder ein späterer ist in Ordnung
        ai.validate_proposal(self.session, self._proposal(self._release(1, [self.api.task_key, self.ui.task_key])))
        ai.validate_proposal(self.session, self._proposal(self._release(1, [self.api.task_key]), self._release(2, [self.ui.task_key])))

    def test_waiting_task_without_its_planned_predecessor_is_rejected(self):
        message = self._error(self._proposal(self._release(1, [self.ui.task_key])))
        self.assertIn("keinem Release zugeordnet", message)

    def test_unknown_duplicate_and_inconsistent_entries_are_rejected(self):
        foreign = Task.objects.create(project=Project.objects.create(name="Fremd"), title="Fremd")
        cases = {
            "gehört nicht zur Auswahl": self._proposal(self._release(1, [self.api.task_key, foreign.task_key])),
            "zwei Releases zugeordnet": self._proposal(
                self._release(1, [self.api.task_key]), self._release(2, [self.api.task_key, self.ui.task_key])
            ),
            "Reihenfolge 1 ist doppelt": self._proposal(
                self._release(1, [self.api.task_key]), self._release(1, [self.ui.task_key], version="9.9.9")
            ),
            "gibt es im Projekt nicht": self._proposal(self._release(1, [self.api.task_key], target_stage="mond")),
            "kein Task zugeordnet": self._proposal(self._release(1, [])),
            "Schema": {"releases": []},
            "Schema ": self._proposal(self._release(1, [self.api.task_key], target_date="bald")),
            "Schema  ": self._proposal(self._release(1, [self.api.task_key], target_date_kind="vielleicht")),
            "Schema   ": {"releases": "viele"},
        }
        for expected, proposal in cases.items():
            with self.subTest(expected=expected):
                self.assertIn(expected.strip(), self._error(proposal))

    def test_existing_planned_release_can_take_tasks_but_a_deployed_one_cannot(self):
        planned = ProjectRelease.objects.create(project=self.project, version="1.1.0", title="Geplant")
        result = ai.validate_proposal(self.session, self._proposal(self._release(1, [self.api.task_key])))
        self.assertEqual(result["releases"][0]["existing_release_id"], str(planned.id))
        ProjectRelease.objects.filter(pk=planned.pk).update(status="DEPLOYED_PROD")
        self.assertIn("bereits ausgerollt", self._error(self._proposal(self._release(1, [self.api.task_key]))))

    def test_invalid_json_block_is_a_clean_error_and_no_block_is_no_proposal(self):
        self.assertIsNone(ai.parse_proposal_block("Wann soll das fertig sein?"))
        with self.assertRaises(PlanningError) as ctx:
            ai.parse_proposal_block("```vorschlag\n{kaputt\n```")
        self.assertIn("kein gültiges JSON", str(ctx.exception))
        with self.assertRaises(PlanningError):
            ai.parse_proposal_block("```vorschlag\n[1, 2]\n```")

    # -- Runde mit der KI --------------------------------------------------------------------

    def _post(self, content="Bitte plane das."):
        return self.client.post(
            f"{self.url}/messages", data=json.dumps({"content": content}), content_type="application/json",
            headers={"X-KIKokon-User": "morgan"},
        )

    def test_prompt_carries_context_history_and_rules(self):
        self.session.messages = self.session.messages + [{"role": "USER", "content": "Termin ist der 31.1.", "author": "morgan", "at": ""}]
        prompt = ai.build_prompt(self.session)
        for expected in ("Endpunkt", "wartet auf", "Bisheriges Gespräch", "PO: Termin ist der 31.1."):
            self.assertIn(expected, prompt)
        for expected in ("Du legst nichts an", "```vorschlag", "```questions", "rationale"):
            self.assertIn(expected, ai.SYSTEM_PROMPT)

    @patch("apps.projects.planning_router.run_in_background")
    def test_message_is_accepted_and_answered_asynchronously(self, bg):
        res = self._post()
        self.assertEqual(res.status_code, 202, res.content)
        data = res.json()
        self.assertEqual(data["job"]["status"], "RUNNING")
        self.assertEqual(data["messages"][-1]["role"], "USER")
        bg.assert_called_once()
        self.assertEqual(bg.call_args[0][0], ai.run_job)
        self.assertEqual(self._post("noch eine").status_code, 409)  # eine Runde zur Zeit

        question = 'Wann muss das live sein?\n\n```questions\n[{"question": "Termin?", "options": ["Januar", "Egal"]}]\n```'
        with patch("apps.projects.services_planning_ai.call_model", return_value={"text": question, "model": "sonnet"}):
            ai.run_job(self.session.id, "morgan")
        data = self.client.get(self.url).json()
        self.assertEqual(data["job"]["status"], "DONE")
        self.assertEqual((data["messages"][-1]["role"], data["messages"][-1]["author"]), ("ASSISTANT", "sonnet"))
        self.assertEqual(data["proposal"], {})  # Rückfragen sind kein Vorschlag

    @patch("apps.projects.planning_router.run_in_background")
    def test_valid_proposal_is_stored_but_nothing_is_created(self, _bg):
        self._post()
        text = _block(self._proposal(self._release(1, [self.api.task_key]), self._release(2, [self.ui.task_key])))
        with patch("apps.projects.services_planning_ai.call_model", return_value={"text": text, "model": "sonnet"}):
            ai.run_job(self.session.id, "morgan")
        data = self.client.get(self.url).json()
        self.assertEqual(data["job"]["status"], "DONE")
        self.assertEqual([r["version"] for r in data["proposal"]["releases"]], ["1.1.0", "1.2.0"])
        self.assertEqual(data["proposal"]["source"], "KI")
        self.assertFalse(ProjectRelease.objects.exists())
        self.assertFalse(Task.objects.filter(release__isnull=False).exists())
        self.assertEqual(data["status"], "OPEN")

    @patch("apps.projects.planning_router.run_in_background")
    def test_invalid_ai_output_is_a_clean_error_and_keeps_the_last_proposal(self, _bg):
        good = ai.validate_proposal(self.session, self._proposal(self._release(1, [self.api.task_key, self.ui.task_key])))
        ReleasePlanningSession.objects.filter(pk=self.session.pk).update(proposal=good)
        self._post("Zieh die Maske vor.")
        bad = _block(self._proposal(self._release(1, [self.ui.task_key]), self._release(2, [self.api.task_key])))
        with patch("apps.projects.services_planning_ai.call_model", return_value={"text": bad, "model": "sonnet"}):
            ai.run_job(self.session.id, "morgan")
        data = self.client.get(self.url).json()
        self.assertEqual(data["job"]["status"], "FAILED")
        self.assertIn("nicht stimmig", data["job"]["error"])
        self.assertEqual(data["proposal"], good)  # der alte Vorschlag bleibt
        self.assertEqual([m["role"] for m in data["messages"][-2:]], ["ASSISTANT", "SYSTEM"])
        self.assertIn("nicht übernommen", data["messages"][-1]["content"])
        self.assertFalse(ProjectRelease.objects.exists())
        self.assertEqual(self._post("Dann korrigiere das.").status_code, 202)  # danach geht es weiter

    @patch("apps.projects.planning_router.run_in_background")
    def test_model_failure_and_stale_job_do_not_block_the_session(self, _bg):
        self._post()
        with patch("apps.projects.services_planning_ai.call_model", side_effect=PlanningError("Die KI hat nicht geantwortet.", 502)):
            ai.run_job(self.session.id, "morgan")
        self.assertEqual(self.client.get(self.url).json()["job"]["error"], "Die KI hat nicht geantwortet.")
        self._post("nochmal")
        stale = {"status": "RUNNING", "started_at": (timezone.now() - timedelta(minutes=20)).isoformat()}
        ReleasePlanningSession.objects.filter(pk=self.session.pk).update(job=stale)
        self.assertEqual(self.client.get(self.url).json()["job"]["status"], "FAILED")
        self.assertEqual(self._post("und nochmal").status_code, 202)

    @patch("apps.projects.planning_router.run_in_background")
    def test_closed_session_takes_no_messages(self, bg):
        self.client.post(f"{self.url}/cancel", content_type="application/json")
        self.assertEqual(self._post().status_code, 409)
        bg.assert_not_called()

    def test_model_call_uses_the_analysis_route_read_only(self):
        with patch("apps.ai_assistant.worker_service.WorkerService.execute_cli") as execute:
            execute.return_value = {"success": True, "output": "Antwort", "model": "claude-sonnet"}
            self.assertEqual(ai.call_model("Kontext"), {"text": "Antwort", "model": "claude-sonnet"})
            kwargs = execute.call_args.kwargs
            self.assertEqual(kwargs["purpose"], "ANALYSIS")
            self.assertIsNone(kwargs["task"])
            self.assertNotIn("cwd", kwargs)  # kein Repository, kein Worktree
            self.assertTrue(kwargs["prompt"].startswith(ai.SYSTEM_PROMPT))
            execute.return_value = {"success": False, "error": "CLI nicht angemeldet"}
            with self.assertRaises(PlanningError) as ctx:
                ai.call_model("Kontext")
            self.assertIn("CLI nicht angemeldet", str(ctx.exception))
