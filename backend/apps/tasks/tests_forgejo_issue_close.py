"""Ein erledigter Task schließt sein Issue in Forgejo: beim Projekt-Sync und beim Statuswechsel."""
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase, override_settings

from apps.cicd.services_forgejo import process_forgejo_webhook
from apps.collaboration.models import Comment
from apps.projects.models import Project
from apps.projects.services_forgejo import sync_project_with_forgejo
from apps.tasks import services_forgejo
from apps.tasks.models import Task

FORGEJO = "http://forgejo.test"
ISSUES = f"{FORGEJO}/api/v1/repos/team/tw/issues"


def _resp(status=200, data=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = data if data is not None else {}
    return r


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="tok")
class ForgejoIssueCloseTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="TW", git_url=f"{FORGEJO}/team/tw.git")
        self.n = 0

    def _task(self, status, issue=True):
        self.n += 1
        return Task.objects.create(
            title=f"Task {self.n}", project=self.project, status=status,
            forgejo_issue_number=(100 + self.n) if issue else None,
        )

    # -- Projekt-Sync -------------------------------------------------------------------------

    def _sync(self, open_numbers, patch_status=201):
        def fake_get(url, **kwargs):
            params = kwargs.get("params") or {}
            if url == ISSUES and params.get("state") == "open":
                rows = [{"number": n} for n in open_numbers] + [{"number": 999, "pull_request": {"merged": False}}]
                size = services_forgejo.ISSUE_PAGE_SIZE
                page = params.get("page", 1)
                return _resp(200, rows[(page - 1) * size: page * size])
            return _resp(200, [])

        with patch("requests.get", side_effect=fake_get) as get, patch(
            "requests.patch", return_value=_resp(patch_status)
        ) as patched, patch("requests.post", return_value=_resp(201, {})):
            result = sync_project_with_forgejo(self.project)
        closed = [c for c in patched.call_args_list if c.kwargs.get("json") == {"state": "closed"}]
        return result, closed, get

    def test_sync_closes_the_open_issues_of_finished_tasks_only(self):
        done, closed, wont = self._task("DONE"), self._task("CLOSED"), self._task("WONT_DO")
        todo, review = self._task("TODO"), self._task("REVIEW")
        already = self._task("CLOSED")  # in Forgejo schon zu
        open_numbers = [t.forgejo_issue_number for t in (done, closed, wont, todo, review)]

        result, calls, _ = self._sync(open_numbers)

        self.assertEqual(result["issues_closed"], 3)
        self.assertIn("3 Issues geschlossen", result["message"])
        self.assertEqual(
            sorted(c.args[0] for c in calls),
            sorted(f"{ISSUES}/{t.forgejo_issue_number}" for t in (done, closed, wont)),
        )
        self.assertNotIn(f"{ISSUES}/{already.forgejo_issue_number}", [c.args[0] for c in calls])
        self.assertEqual(calls[0].kwargs["headers"]["Authorization"], "token tok")
        for t in (done, closed, wont, todo, review):
            before = t.status
            t.refresh_from_db()
            self.assertEqual(t.status, before)  # der Sync ändert keinen Task-Status

    def test_second_sync_closes_nothing_again(self):
        task = self._task("CLOSED")
        result, calls, _ = self._sync([task.forgejo_issue_number])
        self.assertEqual((result["issues_closed"], len(calls)), (1, 1))
        result, calls, _ = self._sync([])
        self.assertEqual((result["issues_closed"], len(calls)), (0, 0))

    def test_open_issues_are_read_page_by_page(self):
        tasks = [self._task("CLOSED") for _ in range(3)]
        with patch.object(services_forgejo, "ISSUE_PAGE_SIZE", 2):
            result, calls, get = self._sync([t.forgejo_issue_number for t in tasks])
        self.assertEqual(result["issues_closed"], 3)
        pages = [c.kwargs["params"]["page"] for c in get.call_args_list if (c.kwargs.get("params") or {}).get("state") == "open"]
        self.assertEqual(pages, [1, 2, 3])  # drei Issues und ein Pull-Request: zwei volle Seiten, dann die leere

    def test_without_finished_tasks_forgejo_is_not_asked_for_open_issues(self):
        self._task("TODO")
        result, calls, get = self._sync([101])
        self.assertEqual((result["issues_closed"], calls), (0, []))
        self.assertFalse([c for c in get.call_args_list if (c.kwargs.get("params") or {}).get("state") == "open"])

    def test_failures_become_warnings_and_never_break_the_sync(self):
        task = self._task("CLOSED")
        result, _, _ = self._sync([task.forgejo_issue_number], patch_status=500)
        self.assertTrue(result["success"])
        self.assertEqual(result["issues_closed"], 0)
        self.assertTrue(any(f"#{task.forgejo_issue_number}" in w for w in result["warnings"]))

    # -- Import: alle Seiten ------------------------------------------------------------------

    def _import(self, issues, fail_page=None):
        from apps.projects import services_forgejo as project_sync

        def fake_get(url, **kwargs):
            params = kwargs.get("params") or {}
            if url == ISSUES and params.get("state") == "all":
                if params["page"] == fail_page:
                    return _resp(502)
                size = project_sync.ISSUE_IMPORT_PAGE_SIZE
                return _resp(200, issues[(params["page"] - 1) * size: params["page"] * size])
            return _resp(200, [])

        with patch.object(project_sync, "ISSUE_IMPORT_PAGE_SIZE", 2), patch(
            "requests.get", side_effect=fake_get
        ) as get, patch("requests.patch", return_value=_resp(201)), patch("requests.post", return_value=_resp(201, {})):
            result = sync_project_with_forgejo(self.project)
        pages = [c.kwargs["params"]["page"] for c in get.call_args_list if (c.kwargs.get("params") or {}).get("state") == "all"]
        return result, pages

    def test_import_task_kind(self):
        self._import([
            {"number": 301, "title": "Bestand", "state": "open", "task_kind": "PRUEFUNG"},
            {"number": 302, "title": "Inventar", "state": "open", "labels": [{"name": "PRUEFUNG"}]},
        ])
        self.assertEqual(Task.objects.get(forgejo_issue_number=301).task_kind, "PRUEFUNG")
        self.assertEqual(Task.objects.get(forgejo_issue_number=302).task_kind, "PRUEFUNG")

    def test_import_rejects_unknown_kind(self):
        issues = [{"number": 301, "title": "Bestand", "state": "open", "task_kind": "UNBEKANNT"}]
        with patch("apps.projects.services_forgejo._all_issues", return_value=(issues, "")), \
                patch("requests.get", return_value=_resp(200, [])), \
                patch("requests.post", return_value=_resp(201, {})):
            response = self.client.post(f"/api/v1/projects/{self.project.id}/sync-forgejo", content_type="application/json")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertFalse(Task.objects.exists())

    def test_import_reads_every_page_and_links_or_imports_issues_beyond_the_first(self):
        known = self._task("TODO")
        unlinked = self._task("TODO", issue=False)
        issues = [
            {"number": known.forgejo_issue_number, "title": "[TW] bekannt", "state": "open"},
            {"number": 900, "title": "PR", "state": "open", "pull_request": {"merged": False}},
            {"number": 301, "title": "Von Hand angelegt", "body": "Details", "state": "open", "html_url": "u301"},
            {"number": 302, "title": "[TW] verknüpfbar", "body": f"Task-ID: `{unlinked.id}`", "state": "open", "html_url": "u302"},
            {"number": 303, "title": "Altes erledigtes Issue", "state": "closed", "html_url": "u303"},
        ]
        with patch("apps.projects.services_forgejo.sync_task_to_forgejo"):
            result, pages = self._import(issues)
        self.assertEqual(pages, [1, 2, 3])
        self.assertEqual(result["issues_imported"], 2, list(Task.objects.values_list("title", "forgejo_issue_number")))
        self.assertEqual(Task.objects.get(forgejo_issue_number=301).status, "TODO")
        self.assertEqual(Task.objects.get(forgejo_issue_number=303).status, "REVIEW")
        unlinked.refresh_from_db()
        self.assertEqual((unlinked.forgejo_issue_number, unlinked.forgejo_issue_url), (302, "u302"))
        _, pages = self._import(issues)  # zweiter Lauf: nichts doppelt
        self.assertEqual(Task.objects.filter(project=self.project).count(), 4)

    def test_own_issues_of_deleted_tasks_are_not_imported_again(self):
        issues = [
            {"number": 22, "title": "[TW] Gelöschter Demo-Task", "body": "- **ThreadWeaver Task-ID:** `11111111-2222-3333-4444-555555555555`", "state": "open"},
            {"number": 23, "title": "[TW] Noch einer", "state": "open"},
            {"number": 24, "title": "Echtes Entwickler-Issue", "state": "open"},
        ]
        result, _ = self._import(issues)
        self.assertEqual(result["issues_imported"], 1)
        self.assertEqual(list(Task.objects.filter(project=self.project).values_list("forgejo_issue_number", flat=True)), [24])
        self.assertTrue(any("2 von KIKokon angelegte Issues" in w for w in result["warnings"]))

    def test_a_failing_page_keeps_what_was_read_and_is_reported(self):
        issues = [{"number": 401 + i, "title": f"Issue {i}", "state": "open"} for i in range(5)]
        result, pages = self._import(issues, fail_page=2)
        self.assertEqual(pages, [1, 2])
        self.assertTrue(result["success"])
        self.assertEqual(result["issues_imported"], 2)
        self.assertTrue(any("HTTP 502 (Seite 2)" in w for w in result["warnings"]))

    def test_import_stops_at_the_page_limit_and_says_so(self):
        from apps.projects import services_forgejo as project_sync

        issues = [{"number": 501 + i, "title": f"Issue {i}", "state": "open"} for i in range(8)]
        with patch.object(project_sync, "ISSUE_IMPORT_MAX_PAGES", 2):
            result, pages = self._import(issues)
        self.assertEqual(pages, [1, 2])
        self.assertEqual(result["issues_imported"], 4)
        self.assertTrue(any("nach 2 Seiten beendet" in w for w in result["warnings"]))

    # -- Statuswechsel ------------------------------------------------------------------------

    def test_status_change_to_finished_closes_the_issue_after_commit(self):
        task = Task.objects.get(pk=self._task("REVIEW").pk)
        with patch("apps.tasks.services_forgejo.close_task_issue_after_commit") as later:
            task.title = "nur Titel"
            task.save()
            later.assert_not_called()
            task.status = "CLOSED"
            task.save(update_fields=["title", "updated_at"])  # Status nicht gespeichert: kein Aufruf
            later.assert_not_called()
            task.save(update_fields=["status", "updated_at"])
            later.assert_called_once_with(task.pk)
            task.save()  # schon erledigt: kein zweiter Aufruf
            fresh = Task.objects.get(pk=task.pk)
            fresh.status = "DONE"
            fresh.save()  # von erledigt nach erledigt: kein Aufruf
            self.assertEqual(later.call_count, 1)
            fresh.status = "TODO"
            fresh.save()  # zurück nach offen: kein Wiederöffnen
            self.assertEqual(later.call_count, 1)

    def test_tasks_without_issue_or_without_token_cause_no_call(self):
        with patch("apps.tasks.services_forgejo.close_task_issue_after_commit") as later:
            task = self._task("REVIEW", issue=False)
            task.status = "CLOSED"
            task.save()
            later.assert_not_called()
        with override_settings(FORGEJO_API_TOKEN=""), patch("django.db.transaction.on_commit") as on_commit:
            services_forgejo.close_task_issue_after_commit(self._task("CLOSED").pk)
            on_commit.assert_not_called()

    def test_background_close_patches_the_issue_and_swallows_errors(self):
        task = self._task("REVIEW")
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            task.status = "CLOSED"
            task.save()
        self.assertEqual(len(callbacks), 1)
        with patch("requests.patch", return_value=_resp(201)) as patched:
            services_forgejo._close_issue_quietly(task.pk)
        self.assertEqual(patched.call_args.args[0], f"{ISSUES}/{task.forgejo_issue_number}")
        self.assertEqual(patched.call_args.kwargs["json"], {"state": "closed"})
        with patch("requests.patch", side_effect=requests.ConnectionError("aus")):
            services_forgejo._close_issue_quietly(task.pk)  # wirft nicht
        Task.objects.filter(pk=task.pk).update(status="TODO")
        with patch("requests.patch") as patched:
            services_forgejo._close_issue_quietly(task.pk)  # inzwischen wieder offen: nichts schließen
        patched.assert_not_called()

    # -- Webhook: keine Schleife, kein Echo ---------------------------------------------------

    def test_webhook_for_an_issue_closed_by_threadweaver_adds_no_comment_and_changes_nothing(self):
        finished, open_task = self._task("CLOSED"), self._task("TODO")
        with patch("requests.patch") as patched, patch("requests.post") as posted:
            for task in (finished, open_task):
                process_forgejo_webhook("issues", {"action": "closed", "issue": {"number": task.forgejo_issue_number, "title": "x", "body": str(task.id)}})
        patched.assert_not_called()
        posted.assert_not_called()
        self.assertFalse(Comment.objects.filter(task=finished).exists())
        self.assertTrue(Comment.objects.filter(task=open_task, content__contains="wurde geschlossen").exists())
        open_task.refresh_from_db()
        self.assertEqual(open_task.status, "TODO")  # von Forgejo aus ändert sich kein Status
