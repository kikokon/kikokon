"""Phase 4.5: Ableitung härten – Skill-Regel, Ziel-Anwendung, Pfadprüfung, Release-Entwurf."""
import copy
import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.test.client import Client

from apps.ai_assistant import concept_service as svc
from apps.ai_assistant.plan_checks import applications_prompt, check_plan, mentioned_paths
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.projects.models_applications import Application, ProjectApplication
from apps.projects.tests_concepts import PLAN
from apps.tasks.models import Task

TW_FILES = ["backend/apps/tasks/router.py", "backend/apps/tasks/models.py", "frontend/src/App.tsx"]
INVENTORY_FILES = ["INVENTAR.md", "stacks/portainer/compose.yml"]


def _files(paths):
    return {"success": True, "files": [{"path": p, "size": 1} for p in paths]}


class MentionedPathsTests(TestCase):
    def test_finds_paths_and_skips_urls_and_plain_words(self):
        text = (
            "Ändere `backend/apps/tasks/router.py` und frontend/src/App.tsx. "
            "Siehe http://192.0.2.221:3030/team/repo/src/branch/main/README.md und v1.4.0, "
            "z. B. TDD/Refactoring; ./docs/PLAN.md, nicht ../geheim/x.py."
        )
        self.assertEqual(
            mentioned_paths(text),
            ["backend/apps/tasks/router.py", "frontend/src/App.tsx", "docs/PLAN.md"],
        )

    def test_same_path_counts_once(self):
        self.assertEqual(mentioned_paths("a/b.py und a/b.py"), ["a/b.py"])


class PlanCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        self.project = Project.objects.create(name="ThreadWeaver", git_url="http://forgejo.test/team/tw.git")
        self.tw = Application.objects.create(name="ThreadWeaver", git_url="http://forgejo.test/team/tw.git")
        self.inventory = Application.objects.create(name="infra-inventar", git_url="http://forgejo.test/team/infra-inventar.git")
        ProjectApplication.objects.create(project=self.project, application=self.tw, is_primary=True)
        ProjectApplication.objects.create(project=self.project, application=self.inventory)
        self.concept = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")
        scan = patch(
            "apps.projects.code_map._scan_via_git_server",
            side_effect=lambda url, max_files: _files(INVENTORY_FILES if "infra-inventar" in url else TW_FILES),
        )
        self.scan = scan.start()
        self.addCleanup(scan.stop)

    def _plan(self, **task_fields):
        plan = copy.deepcopy(PLAN)
        plan["threads"][0]["tasks"][0].update(task_fields)
        return svc.normalize_plan(plan)

    def test_prompt_lists_the_applications_of_the_project(self):
        text = applications_prompt(self.project)
        self.assertIn("ThreadWeaver (Hauptanwendung)", text)
        self.assertIn("infra-inventar", text)
        self.assertEqual(applications_prompt(Project.objects.create(name="Leer")), "")

    def test_unknown_application_is_flagged_without_any_network_call(self):
        check = check_plan(self.concept, self._plan(application="gibtsnicht"))
        self.assertEqual([w["kind"] for w in check["warnings"]], ["UNKNOWN_APPLICATION"])
        self.assertIn("infra-inventar", check["warnings"][0]["message"])
        self.assertFalse(check["paths_checked"])
        self.scan.assert_not_called()

    def test_existing_paths_in_the_target_repo_give_no_warning(self):
        plan = self._plan(description="Ändere backend/apps/tasks/router.py und tasks/models.py")
        check = check_plan(self.concept, plan, with_paths=True)
        self.assertEqual(check["warnings"], [])
        self.assertTrue(check["paths_checked"])

    def test_path_in_another_repo_of_the_project_is_flagged(self):
        """A5/A6: Der Task ist gegen das falsche Repo geplant."""
        check = check_plan(self.concept, self._plan(description="Trage den Dienst in INVENTAR.md unter stacks/portainer/compose.yml ein"), with_paths=True)
        self.assertEqual([(w["kind"], w["path"]) for w in check["warnings"]], [("OTHER_APPLICATION", "stacks/portainer/compose.yml")])
        self.assertIn("infra-inventar", check["warnings"][0]["message"])

    def test_same_path_is_fine_once_the_task_targets_that_application(self):
        plan = self._plan(description="Ändere stacks/portainer/compose.yml", application="infra-inventar")
        self.assertEqual(check_plan(self.concept, plan, with_paths=True)["warnings"], [])

    def test_path_in_no_repo_is_flagged_as_not_found(self):
        check = check_plan(self.concept, self._plan(acceptance_criteria=["Neu: backend/apps/roles/models.py"]), with_paths=True)
        self.assertEqual([(w["kind"], w["path"]) for w in check["warnings"]], [("NOT_FOUND", "backend/apps/roles/models.py")])

    def test_unreachable_repo_is_reported_as_unchecked_not_as_missing_files(self):
        self.scan.side_effect = lambda url, max_files: {"success": False, "message": "HTTP 502"}
        check = check_plan(self.concept, self._plan(description="Ändere backend/apps/tasks/router.py"), with_paths=True)
        self.assertEqual(check["warnings"], [])
        self.assertEqual(check["unchecked"], ["ThreadWeaver"])

    def test_code_map_of_the_project_is_used_before_asking_forgejo(self):
        self.project.code_map_cache = {"files": [{"path": "backend/apps/tasks/router.py", "size": 1}]}
        self.project.save()
        check = check_plan(self.concept, self._plan(description="Ändere backend/apps/tasks/router.py"), with_paths=True)
        self.assertEqual(check["warnings"], [])
        self.scan.assert_not_called()

    def test_saving_a_draft_stores_the_quick_check_only(self):
        svc.save_plan_draft(self.concept, self._plan(application="gibtsnicht", description="x/y.py"))
        check = self.concept.plan_draft["check"]
        self.assertFalse(check["paths_checked"])
        self.assertEqual(len(check["warnings"]), 1)
        self.scan.assert_not_called()

    def test_path_check_endpoint_runs_as_a_job_and_stores_the_result(self):
        svc.save_plan_draft(self.concept, self._plan(description="Neu: backend/apps/roles/models.py"))
        with patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)):
            res = Client().post(f"/api/v1/concepts/{self.concept.id}/check-plan", content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data["job"]["status"], "DONE")
        self.assertEqual(data["job"]["kind"], "check")
        self.assertTrue(data["plan_draft"]["check"]["paths_checked"])
        self.assertEqual(data["plan_draft"]["check"]["warnings"][0]["kind"], "NOT_FOUND")

    def test_path_check_needs_a_draft(self):
        self.assertEqual(Client().post(f"/api/v1/concepts/{self.concept.id}/check-plan", content_type="application/json").status_code, 400)

    def test_applied_plan_sets_the_target_application_per_task(self):
        svc.save_plan_draft(self.concept, self._plan(application="INFRA-Inventar"))
        svc.apply_plan(self.concept)
        apps = {t.plan_key: (t.application.name if t.application else None) for t in Task.objects.filter(project=self.project)}
        self.assertEqual(apps, {"A1": "infra-inventar", "A2": None, "B1": None})


class PlanSkillRuleTests(TestCase):
    def _skills(self, **fields):
        plan = copy.deepcopy(PLAN)
        plan["threads"][0]["tasks"][0].update(fields)
        return svc.normalize_plan(plan)["threads"][0]["tasks"][0]

    def test_implementation_task_never_keeps_a_planning_skill(self):
        """A1: Sonst hält der Skill-Schutz die Umsetzung beim Start an."""
        self.assertEqual(self._skills(required_skill="brainstorming-design")["required_skill"], "test-driven-development")
        self.assertEqual(self._skills(required_skill="grill-me")["required_skill"], "test-driven-development")

    def test_check_task_may_keep_a_planning_skill(self):
        task = self._skills(required_skill="brainstorming-design", kind="PRUEFUNG")
        self.assertEqual(task["required_skill"], "brainstorming-design")

    def test_implementation_skill_is_kept(self):
        self.assertEqual(self._skills(required_skill="systematic-debugging")["required_skill"], "systematic-debugging")


class PlanReleaseTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="P")
        self.concept = ProjectThread.objects.create(project=self.project, title="Konzept", thread_kind="CONCEPT")

    def _apply(self, release=None):
        plan = copy.deepcopy(PLAN)
        if release is not None:
            plan["release"] = release
        svc.save_plan_draft(self.concept, plan)
        svc.apply_plan(self.concept)
        self.concept.refresh_from_db()
        return list(Task.objects.filter(project=self.project))

    def test_prompt_asks_for_release_and_application(self):
        self.assertIn('"release"', svc.PLAN_SYSTEM_PROMPT)
        self.assertIn('"application"', svc.PLAN_SYSTEM_PROMPT)
        svc.PLAN_SYSTEM_PROMPT.format(skills="a", categories="b")

    def test_confirmed_release_is_created_and_every_task_is_assigned(self):
        """A27: Abgeleitete Tasks hingen ohne Release in der Luft."""
        tasks = self._apply({"title": "Rollen und Katalog", "goal": "Ansicht je Rolle", "version": "v1.5.0"})
        release = ProjectRelease.objects.get(project=self.project)
        self.assertEqual((release.version, release.title, release.goal, release.status), ("v1.5.0", "Rollen und Katalog", "Ansicht je Rolle", "PLANNED"))
        self.assertEqual({t.release_id for t in tasks}, {release.id})
        self.assertEqual(len(tasks), 3)
        self.assertEqual(self.concept.plan_draft["release_version"], "v1.5.0")

    def test_release_without_version_gets_the_next_draft_number(self):
        ProjectRelease.objects.create(project=self.project, version="DRAFT-2", title="Alt")
        self._apply({"title": "Neu"})
        self.assertTrue(ProjectRelease.objects.filter(project=self.project, version="DRAFT-3", title="Neu").exists())

    def test_existing_release_with_the_same_version_is_reused(self):
        existing = ProjectRelease.objects.create(project=self.project, version="v1.5.0", title="Schon da")
        tasks = self._apply({"title": "Egal", "version": "v1.5.0"})
        self.assertEqual(ProjectRelease.objects.filter(project=self.project).count(), 1)
        self.assertEqual({t.release_id for t in tasks}, {existing.id})

    def test_no_title_means_no_release(self):
        tasks = self._apply({"title": "", "version": "v9"})
        self.assertEqual(ProjectRelease.objects.count(), 0)
        self.assertEqual({t.release_id for t in tasks}, {None})
        self.assertEqual(self.concept.plan_draft["release_id"], "")

    def test_old_drafts_without_release_stay_valid(self):
        self.assertEqual(svc.normalize_plan(copy.deepcopy(PLAN))["release"], {"version": "", "title": "", "goal": ""})
        self.assertEqual({t.release_id for t in self._apply()}, {None})

    def test_draft_api_returns_release_and_check(self):
        plan = copy.deepcopy(PLAN)
        plan["release"] = {"title": "Rollen", "goal": "", "version": ""}
        res = Client().put(
            f"/api/v1/concepts/{self.concept.id}/plan-draft", data=json.dumps({"draft": plan}), content_type="application/json"
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["plan_draft"]["draft"]["release"]["title"], "Rollen")
        self.assertEqual(res.json()["plan_draft"]["check"]["warnings"], [])
