"""Tests für Überschneidungsprüfung Stufe 3 (Release-Reihenfolge & bereits nach main gemergte Tasks)."""
from datetime import date, timedelta
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from config.test_client import ApiReader
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.projects.models import Project, ProjectRelease
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task, TaskLink

FORGEJO = "http://forgejo.test"
HEAD_SHA = "a" * 40
NO_WORKTREE = {"supported": True, "exists": False, "changed_files": []}


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    r.text = json.dumps(data or {})
    return r


def _surface(files, analyzed_at=None):
    data = {"status": "DONE", "files": list(files), "symbols": []}
    if analyzed_at is not None:
        data["analyzed_at"] = analyzed_at.isoformat() if hasattr(analyzed_at, "isoformat") else str(analyzed_at)
    return data


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
@patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.get_worktree_status", return_value=NO_WORKTREE)
class Stage3MergeOrderTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.client.defaults["HTTP_X_KIKOKON_ROLE"] = "PRODUCT_OWNER"
        self.project = Project.objects.create(
            name="ThreadWeaver",
            repo_path="/home/runner/repos/ai-taskmanager",
            git_url=f"{FORGEJO}/team/ai-taskmanager.git",
        )

    def _prepare_pr(self, task: Task, pr_num: int = 42) -> None:
        task.forgejo_pr_number = pr_num
        task.forgejo_pr_url = f"{FORGEJO}/pulls/{pr_num}"
        task.forgejo_pr_approval = {
            "repo": f"{FORGEJO}/api/v1/repos/team/ai-taskmanager", "number": pr_num, "head_sha": HEAD_SHA, "base": "main",
        }
        task.status = "APPROVED"
        task.save()

    def _mock_open_green_pr(self, req_mock, pr_num: int = 42):
        pr = {
            "number": pr_num,
            "html_url": f"{FORGEJO}/pulls/{pr_num}",
            "state": "open",
            "merged": False,
            "mergeable": True,
            "head": {"sha": HEAD_SHA},
            "base": {"ref": "main"},
        }
        ci = {"state": "success", "statuses": [{"context": "ci", "status": "success"}]}
        req_mock.get.side_effect = [_resp(200, pr), _resp(200, ci)]
        req_mock.post.return_value = _resp(200, {})

    def test_release_order_field_persists_and_sorts_before_target_date(self, _wt):
        r_late_date_early_order = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps(
                {
                    "version": "v1.2.0",
                    "title": "Vorgezogenes Paket",
                    "order": 1,
                    "target_date": "2026-12-25",
                }
            ),
            content_type="application/json",
        ).json()
        self.assertEqual(r_late_date_early_order["order"], 1)

        r_early_date_late_order = self.client.post(
            f"/api/v1/projects/{self.project.id}/releases/",
            data=json.dumps(
                {
                    "version": "v1.3.0",
                    "title": "Folgepaket",
                    "order": 2,
                    "target_date": "2026-12-10",
                }
            ),
            content_type="application/json",
        ).json()
        self.assertEqual(r_early_date_late_order["order"], 2)

        listed = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
        self.assertEqual([r["version"] for r in listed], ["v1.2.0", "v1.3.0"])

        upd = self.client.put(
            f"/api/v1/projects/{self.project.id}/releases/{r_early_date_late_order['id']}",
            data=json.dumps({"order": 0}),
            content_type="application/json",
        ).json()
        self.assertEqual(upd["order"], 0)
        listed_after = self.client.get(f"/api/v1/projects/{self.project.id}/releases/").json()
        self.assertEqual([r["version"] for r in listed_after], ["v1.3.0", "v1.2.0"])

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_earlier_open_release_blocks_merge_until_deployed(self, req, _discard, _wt):
        rel_1 = ProjectRelease.objects.create(
            project=self.project,
            version="v1.1.0",
            title="Release 1",
            order=1,
            target_date=date(2026, 12, 10),
            status="READY",
        )
        rel_2 = ProjectRelease.objects.create(
            project=self.project,
            version="v1.2.0",
            title="Release 2",
            order=2,
            target_date=date(2026, 12, 20),
            status="PLANNED",
        )
        t1 = Task.objects.create(title="Basis-Feature", project=self.project, release=rel_1, status="IN_PROGRESS")
        t2 = Task.objects.create(title="Späteres Feature", project=self.project, release=rel_2, status="REVIEW")
        self._prepare_pr(t2, pr_num=50)

        check = self.client.get(f"/api/v1/ai/worker/worktree/{t2.id}/pr/merge-check").json()
        self.assertFalse(check["ok_to_merge"])
        self.assertFalse(check["requires_override"])
        self.assertFalse(check["allow_override"])
        self.assertEqual(
            check["hard_block_reason"], "Nur das aktive Release v1.1.0 kann zum Merge freigegeben werden."
        )
        self.assertEqual(check["earlier_open_releases"][0]["version"], "v1.1.0")
        self.assertEqual(check["earlier_open_releases"][0]["tasks_open"], 1)

        # Ein späteres Release wird mit 409 abgewiesen
        pr = {"number": 50, "html_url": f"{FORGEJO}/pulls/50", "state": "open", "merged": False, "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.return_value = _resp(200, pr)
        res_blocked = self.client.post(f"/api/v1/ai/worker/worktree/{t2.id}/pr/merge", content_type="application/json")
        self.assertEqual(res_blocked.status_code, 409)
        self.assertIn("v1.1.0", res_blocked.json()["detail"])
        req.post.assert_not_called()

        # Tasks des ersten Releases selbst dürfen regulär gemergt werden
        self._prepare_pr(t1, pr_num=51)
        check_t1 = self.client.get(f"/api/v1/ai/worker/worktree/{t1.id}/pr/merge-check").json()
        self.assertTrue(check_t1["ok_to_merge"])

        # Sobald Release 1 auf Prod ausgeliefert ist, darf t2 ohne Override gemergt werden
        rel_1.status = "DEPLOYED_PROD"
        rel_1.save(update_fields=["status"])
        check_after = self.client.get(f"/api/v1/ai/worker/worktree/{t2.id}/pr/merge-check").json()
        self.assertTrue(check_after["ok_to_merge"])
        self.assertIsNone(check_after["hard_block_reason"])

        self._mock_open_green_pr(req, pr_num=50)
        res_ok = self.client.post(f"/api/v1/ai/worker/worktree/{t2.id}/pr/merge", content_type="application/json")
        self.assertEqual(res_ok.status_code, 200, res_ok.content)

    def test_done_task_without_pr_is_no_merged_overlap(self, _wt):
        """Spikes/Klärungen ohne Code (erledigt, aber nie ein PR) landen nicht in main – kein Fehlalarm."""
        t0 = timezone.now() - timedelta(hours=2)
        task_b = Task.objects.create(
            title="Umsetzung",
            project=self.project,
            status="TODO",
            touch_surface=_surface(["backend/apps/projects/models.py"], analyzed_at=t0),
        )
        Task.objects.filter(id=task_b.id).update(created_at=t0)
        Task.objects.create(
            title="Spike ohne Code",
            project=self.project,
            status="DONE",
            completed_at=timezone.now() - timedelta(minutes=5),
            touch_surface=_surface(["backend/apps/projects/models.py"]),
        )
        merged_pr = Task.objects.create(
            title="Erledigt mit PR (außerhalb gemergt)",
            project=self.project,
            status="DONE",
            forgejo_pr_number=77,
            completed_at=timezone.now() - timedelta(minutes=5),
            touch_surface=_surface(["backend/apps/projects/models.py"]),
        )
        ov_state = self.client.get(f"/api/v1/tasks/{task_b.id}/overlap").json()
        self.assertEqual([o["task_key"] for o in ov_state["merged_overlaps"]], [merged_pr.task_key])

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_merged_overlap_warns_in_overlap_and_blocks_merge_until_synced(self, req, _discard, _wt):
        t0 = timezone.now() - timedelta(hours=2)
        task_b = Task.objects.create(
            title="Zweiter Task an gleicher Datei",
            project=self.project,
            status="TODO",
            touch_surface=_surface(["backend/apps/tasks/router.py"], analyzed_at=t0),
        )
        Task.objects.filter(id=task_b.id).update(created_at=t0)
        task_b.refresh_from_db()

        task_a = Task.objects.create(
            title="Erster Task bereits gemergt",
            project=self.project,
            status="CLOSED",
            forgejo_pr_merged=True,
            completed_at=timezone.now() - timedelta(minutes=20),
            touch_surface=_surface(["backend/apps/tasks/router.py", "backend/apps/tasks/schemas.py"]),
        )

        # 1) In der Überschneidungsansicht sichtbar, blockiert aber nicht den Start eines frischen Tasks
        ov_state = self.client.get(f"/api/v1/tasks/{task_b.id}/overlap").json()
        self.assertTrue(ov_state["can_start"])
        self.assertEqual(len(ov_state["merged_overlaps"]), 1)
        self.assertEqual(ov_state["merged_overlaps"][0]["task_key"], task_a.task_key)
        self.assertEqual(ov_state["merged_overlaps"][0]["files"], ["backend/apps/tasks/router.py"])

        # 2) Vor PR-Merge warnt Stufe 3 und verlangt Abgleich oder bewusste PO-Freigabe
        self._prepare_pr(task_b, pr_num=60)
        m_check = self.client.get(f"/api/v1/ai/worker/worktree/{task_b.id}/pr/merge-check").json()
        self.assertFalse(m_check["ok_to_merge"])
        self.assertEqual(m_check["merged_overlaps"][0]["task_key"], task_a.task_key)

        pr = {"number": 60, "html_url": f"{FORGEJO}/pulls/60", "state": "open", "merged": False, "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.return_value = _resp(200, pr)
        res_409 = self.client.post(f"/api/v1/ai/worker/worktree/{task_b.id}/pr/merge", content_type="application/json")
        self.assertEqual(res_409.status_code, 409)
        self.assertIn(task_a.task_key, res_409.json()["detail"])

        # 3) Nach Abgleich mit main + erneutem „Freigeben“ (behind == 0) ist synced_main_at aktuell -> grünes Licht
        with patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.publish_branch") as pub_mock:
            pub_mock.return_value = {
                "success": True,
                "pushed": True,
                "branch": f"ai/tw-{task_b.task_number}",
                "base_branch": "main",
                "behind": 0,
                "head_sha": HEAD_SHA,
                "changed_files": ["backend/apps/tasks/router.py"],
            }
            req.get.return_value = _resp(
                200,
                [{**pr, "head": {"ref": f"ai/tw-{task_b.task_number}", "sha": HEAD_SHA}}],
            )
            app_res = self.client.post(
                f"/api/v1/ai/worker/worktree/{task_b.id}/approve",
                data="{}",
                content_type="application/json",
            )
            self.assertEqual(app_res.status_code, 200)
            self.assertTrue(app_res.json()["success"])

        m_check_synced = self.client.get(f"/api/v1/ai/worker/worktree/{task_b.id}/pr/merge-check").json()
        self.assertTrue(m_check_synced["ok_to_merge"])
        self.assertEqual(m_check_synced["merged_overlaps"], [])

    @patch("apps.ai_assistant.sandbox_service.TaskWorktreeService.discard_worktree")
    @patch("apps.tasks.services_forgejo.requests")
    def test_po_override_validates_reason_logs_audit_comment_and_respects_settings(self, req, _discard, _wt):
        rel_1 = ProjectRelease.objects.create(project=self.project, version="v2.0.0", title="R1", order=1, status="DEPLOYED_PROD")
        rel_2 = ProjectRelease.objects.create(project=self.project, version="v2.1.0", title="R2", order=2, status="PLANNED")
        Task.objects.create(title="R1 Task", project=self.project, release=rel_1, status="TODO")
        hotfix = Task.objects.create(title="Wichtiger Fix", project=self.project, release=rel_2, status="APPROVED")
        blocker = Task.objects.create(title="Noch offener Blocker", project=self.project, status="IN_PROGRESS")
        TaskLink.objects.create(source_task=blocker, target_task=hotfix, link_type="BLOCKS")
        self._prepare_pr(hotfix, pr_num=77)

        pr = {"number": 77, "html_url": f"{FORGEJO}/pulls/77", "state": "open", "merged": False, "mergeable": True, "base": {"ref": "main"}, "head": {"sha": HEAD_SHA}}
        req.get.return_value = _resp(200, pr)

        check = self.client.get(f"/api/v1/ai/worker/worktree/{hotfix.id}/pr/merge-check").json()
        self.assertFalse(check["ok_to_merge"])
        self.assertTrue(check["requires_override"])
        self.assertTrue(check["allow_override"])
        self.assertIsNone(check["hard_block_reason"])

        # Zu kurze Begründung -> 400
        short_res = self.client.post(
            f"/api/v1/ai/worker/worktree/{hotfix.id}/pr/merge",
            data=json.dumps({"override_stage3": True, "override_reason": "zu kurz"}),
            content_type="application/json",
        )
        self.assertEqual(short_res.status_code, 400)

        # Wenn Override in SystemSettings abgeschaltet ist -> 409
        cfg = SystemSettings.get_solo()
        cfg.release_order_allow_override = False
        cfg.save()
        denied_res = self.client.post(
            f"/api/v1/ai/worker/worktree/{hotfix.id}/pr/merge",
            data=json.dumps({"override_stage3": True, "override_reason": "Dringender Produktions-Hotfix ohne Risiko"}),
            content_type="application/json",
        )
        self.assertEqual(denied_res.status_code, 409)

        # Override wieder aktivieren -> 200 + Protokoll + Kommentar
        cfg.release_order_allow_override = True
        cfg.save()
        self._mock_open_green_pr(req, pr_num=77)
        ok_res = self.client.post(
            f"/api/v1/ai/worker/worktree/{hotfix.id}/pr/merge",
            data=json.dumps({"override_stage3": True, "override_reason": "Dringender Produktions-Hotfix ohne Risiko"}),
            content_type="application/json",
            HTTP_X_KIKOKON_USER="Morgan",
        )
        self.assertEqual(ok_res.status_code, 200, ok_res.content)
        hotfix.refresh_from_db()
        self.assertEqual(hotfix.status, "REVIEW")
        self.assertEqual(hotfix.overlap_decision["last_merge_override"]["action"], "MERGE_OVERRIDE")
        self.assertEqual(hotfix.overlap_decision["last_merge_override"]["by"], "Morgan")
        self.assertEqual(hotfix.overlap_decision["last_merge_override"]["earlier_releases"], [])
        self.assertTrue(
            Comment.objects.filter(
                task=hotfix,
                author_name="Morgan",
                content__contains="Dringender Produktions-Hotfix ohne Risiko",
            ).exists()
        )

    def test_disabling_stage3_keeps_the_active_release_gate(self, _wt):
        rel_1 = ProjectRelease.objects.create(project=self.project, version="v3.0.0", title="R1", order=1, status="PLANNED")
        rel_2 = ProjectRelease.objects.create(project=self.project, version="v3.1.0", title="R2", order=2, status="PLANNED")
        t2 = Task.objects.create(title="T2", project=self.project, release=rel_2, status="APPROVED")
        self._prepare_pr(t2, pr_num=88)

        cfg = SystemSettings.get_solo()
        cfg.release_order_check_enabled = False
        cfg.save()

        check = self.client.get(f"/api/v1/ai/worker/worktree/{t2.id}/pr/merge-check").json()
        self.assertFalse(check["enabled"])
        self.assertFalse(check["ok_to_merge"])
        self.assertFalse(check["requires_override"])
        self.assertFalse(check["allow_override"])
        self.assertIn(rel_1.version, check["hard_block_reason"])
        self.assertEqual(check["reasons"], [])
