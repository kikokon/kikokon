"""TW-671: Branches, Pull-Requests, Issues und Merge mit GitHub. Beantwortet wird nur, was erwartet ist."""
from datetime import date
from unittest.mock import patch

import requests
from django.test import TestCase

from apps.ai_assistant import maintenance
from apps.git_server import GitServerConflict, GitServerError, git_server, github  # noqa: F401 – vor den Patches laden
from apps.git_server.errors import InvalidIssueTaskKind
from apps.git_server.tests_github import API, FORGEJO_TOKEN, REPO, TOKEN, WEB, answer, configured
from apps.projects.models import Project, ProjectRelease
from apps.projects.services_release_merge import merge_release
from apps.tasks import pr_approval
from apps.tasks.models import Task

SHA, OTHER, MERGED = "a" * 40, "b" * 40, "c" * 40
BRANCH = "ai/tw-1"
PULLS = "/repos/team/app/pulls"
ISSUES = "/repos/team/app/issues"
MILESTONES = "/repos/team/app/milestones"


def pull(number=7, **values):
    repo = {"full_name": "team/app"}
    return {
        "number": number, "html_url": f"{REPO}/pull/{number}", "state": "open", "merged_at": None, "mergeable": True,
        "merge_commit_sha": OTHER, "title": "Test", "updated_at": "2026-12-30T10:00:00Z",
        "head": {"ref": BRANCH, "sha": SHA, "repo": repo}, "base": {"ref": "main", "repo": repo}, **values,
    }


def issue(number, **values):
    return {"number": number, "html_url": f"{REPO}/issues/{number}", "title": "Fehler", "body": "Text", "state": "open", **values}


def milestone(number, title="1.0.0"):
    return {"id": 900 + number, "number": number, "title": title}


class GitHub:
    """Nachgebauter Server: feste Antworten je Methode und Pfad, die letzte gilt weiter."""

    def __init__(self, routes):
        self.routes = {key: list(value) if isinstance(value, list) else [value] for key, value in routes.items()}
        self.calls = []

    def __call__(self, method, url, **options):
        assert url.startswith(f"{API}/"), url
        assert options["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert FORGEJO_TOKEN not in str(options)
        key = f"{method.upper()} {url.removeprefix(API)}"
        self.calls.append((key, options.get("json"), options.get("params")))
        given = self.routes[key]
        result = given.pop(0) if len(given) > 1 else given[0]
        if isinstance(result, Exception):
            raise result
        return result

    def sent(self, start):
        return [body for key, body, _ in self.calls if key.startswith(start)]

    def names(self):
        return [key for key, _, _ in self.calls]


class GitHubCase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Test", git_url=f"{REPO}.git")
        self.release = ProjectRelease.objects.create(project=self.project, version="1.0.0", title="Erstes", status="PLANNED")
        self.task = Task.objects.create(project=self.project, release=self.release, title="Knopf", status="REVIEW")
        for change in (configured(), patch("time.sleep")):
            change.__enter__()
            self.addCleanup(change.__exit__, None, None, None)

    def on(self, routes):
        server = GitHub(routes)
        change = patch("requests.sessions.Session.request", side_effect=server)
        change.start()
        self.addCleanup(change.stop)
        return server

    def linked(self, **values):
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_number=7, forgejo_pr_url=f"{REPO}/pull/7", **values)
        self.task.refresh_from_db()

    def approved(self, base="main"):
        self.linked(forgejo_pr_approval={"repo": "x", "number": 7, "head_sha": SHA, "base": base})

    def issue_number(self, task, number):
        Task.objects.filter(pk=task.pk).update(forgejo_issue_number=number, forgejo_issue_url=f"{REPO}/issues/{number}")
        task.refresh_from_db()

    def error(self, call, *args, kind=GitServerError):
        with self.assertRaises(kind) as caught:
            call(*args)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn("Rohtext", str(caught.exception))
        return str(caught.exception)


class GitHubBranchTests(GitHubCase):
    def test_branch_head(self):
        self.on({f"GET /repos/team/app/branches/{BRANCH}": [
            answer(200, {"name": BRANCH, "commit": {"sha": SHA}}), answer(200, {"name": "anders", "commit": {"sha": SHA}}),
            answer(200, {"name": BRANCH, "commit": {"sha": "kurz"}}), answer(200, {"name": BRANCH, "commit": None}), answer(404),
        ]})
        self.assertEqual(git_server().get_branch_head(self.task, BRANCH), SHA)
        for _ in range(3):
            self.assertIn("keinen gültigen Stand", self.error(git_server().get_branch_head, self.task, BRANCH))
        self.assertIn("Branch", self.error(git_server().get_branch_head, self.task, BRANCH))

    def test_commit_is_included_when_nothing_is_missing(self):
        server = self.on({f"GET /repos/team/app/compare/{SHA}...{OTHER}": [
            answer(200, {"total_commits": 0}), answer(200, {"total_commits": 2}), answer(200, {}), answer(404),
        ]})
        includes = git_server().commit_includes
        self.assertTrue(includes(self.task, SHA, SHA))
        self.assertEqual(server.calls, [])
        self.assertTrue(includes(self.task, SHA, OTHER))
        self.assertFalse(includes(self.task, SHA, OTHER))
        for _ in range(2):
            self.error(includes, self.task, SHA, OTHER)
        self.assertIn("Ungültiger Commit", self.error(includes, self.task, "main", OTHER))

    def test_ancestor_needs_a_shared_history(self):
        path = f"GET /repos/team/app/compare/{OTHER}...{SHA}"
        for given, expected in (("behind", True), ("identical", True), ("ahead", False), ("diverged", False)):
            with self.subTest(given):
                server = self.on({path: answer(200, {"status": given, "total_commits": 0})})
                self.assertIs(git_server().is_ancestor(self.task, SHA, OTHER, next_timeout=lambda: (3, 7)), expected)
                self.assertEqual(len(server.calls), 1)
        for given in (answer(404), answer(200, {"total_commits": 0})):  # 404: keine gemeinsame Historie
            self.on({path: given})
            self.error(lambda: git_server().is_ancestor(self.task, SHA, OTHER, next_timeout=lambda: 5))
        self.assertIn("Ungültiger Commit", self.error(lambda: git_server().is_ancestor(self.task, "main", OTHER, next_timeout=lambda: 5)))


class GitHubPullTests(GitHubCase):
    def test_new_pull_is_created_and_linked(self):
        server = self.on({f"GET {PULLS}": answer(200, []), f"POST {PULLS}": answer(201, pull())})
        result = git_server().publish_pull(self.task, BRANCH, "main", SHA)
        self.assertEqual((result["number"], result["created"]), (7, True))
        self.assertEqual(server.calls[0][2], {"state": "open", "head": f"team:{BRANCH}", "base": "main", "per_page": 100})
        body = server.sent("POST")[0]
        self.assertEqual((body["head"], body["base"]), (BRANCH, "main"))
        self.assertIn("Knopf", body["title"])
        self.assertIn(str(self.task.pk), body["body"])
        self.assertIn("KIKokon oder GitHub", body["body"])
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_pr_number, self.task.forgejo_pr_url), (7, f"{REPO}/pull/7"))
        self.assertEqual(self.task.forgejo_pr_approval,
                         {"repo": f"{API}/repos/team/app", "number": 7, "head_sha": SHA, "base": "main"})

    def test_existing_pull_is_reused_even_if_the_push_shows_up_late(self):
        old = pull(head={**pull()["head"], "sha": OTHER})
        server = self.on({f"GET {PULLS}": answer(200, [old]), f"GET {PULLS}/7": [answer(200, old), answer(200, pull())]})
        result = git_server().publish_pull(self.task, BRANCH, "main", SHA)
        self.assertEqual((result["number"], result.get("created")), (7, None))
        self.assertEqual(server.sent("POST"), [])

    def test_only_the_pull_of_this_branch_and_target_is_reused(self):
        """Ein Fork desselben Besitzers oder eine unerwartete Liste darf keinen fremden PR verknüpfen."""
        head, base = pull()["head"], pull()["base"]
        for wrong in ({"head": {**head, "repo": {"full_name": "team/kopie"}}}, {"head": {**head, "ref": "anders"}},
                      {"base": {**base, "ref": "dev"}}):
            server = self.on({f"GET {PULLS}": answer(200, [pull(5, **wrong)]), f"POST {PULLS}": answer(422)})
            self.error(git_server().publish_pull, self.task, BRANCH, "main", SHA)
            self.assertEqual(len(server.sent("POST")), 1)

    def test_pull_with_another_target_is_not_linked(self):
        self.on({f"GET {PULLS}": answer(200, []), f"POST {PULLS}": answer(201, pull(base={**pull()["base"], "ref": "dev"}))})
        self.assertIn("nicht dem gepushten Stand", self.error(git_server().publish_pull, self.task, BRANCH, "main", SHA))

    def test_other_state_than_pushed_is_not_linked(self):
        old = pull(head={**pull()["head"], "sha": OTHER})
        self.on({f"GET {PULLS}": answer(200, [old]), f"GET {PULLS}/7": answer(200, old)})
        self.assertIn("nicht dem gepushten Stand", self.error(git_server().publish_pull, self.task, BRANCH, "main", SHA))
        self.assertIn("gültigen SHA", self.error(git_server().publish_pull, self.task, BRANCH, "main", "main"))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.forgejo_pr_number)

    def test_refused_pull_is_explained(self):
        server = self.on({f"GET {PULLS}": answer(200, []), f"POST {PULLS}": [answer(422), answer(403)]})
        self.assertIn("nicht angelegt", self.error(git_server().publish_pull, self.task, BRANCH, "main", SHA))
        self.assertIn("ohne Recht", self.error(git_server().publish_pull, self.task, BRANCH, "main", SHA))
        self.assertEqual(len(server.sent("POST")), 2)

    def test_state_of_a_pull(self):
        self.linked()
        self.on({f"GET {PULLS}/7": [
            answer(200, pull()), answer(200, pull(state="closed", merged_at="2026-12-30T11:00:00Z", merge_commit_sha=MERGED)),
            answer(200, pull(number=8)), answer(404),
        ]})
        self.assertEqual(git_server().get_pull(self.task), {
            "number": 7, "url": f"{REPO}/pull/7", "state": "open", "merged": False, "merged_at": "", "merge_commit_sha": "",
            "mergeable": True, "head_ref": BRANCH, "head_sha": SHA, "base_ref": "main", "title": "Test",
            "updated_at": "2026-12-30T10:00:00Z",
        })
        merged = git_server().get_pull(self.task)
        self.assertEqual((merged["merged"], merged["merge_commit_sha"], merged["merged_at"]), (True, MERGED, "2026-12-30T11:00:00Z"))
        self.assertIn("anderen Pull-Request", self.error(git_server().get_pull, self.task))
        self.assertIn("nicht gefunden", self.error(git_server().get_pull, self.task))

    def test_task_without_pull(self):
        self.on({})
        self.assertIn("noch keinen Pull-Request", self.error(git_server().get_pull, self.task))

    def test_pull_from_a_fork_is_never_used(self):
        """Ihr Branch liegt in einem fremden Repo. Ein gleichnamiger eigener Branch hat nichts damit zu tun."""
        self.linked()
        for repo in ({"full_name": "fremd/app"}, None):
            fork = pull(title=self.task.task_key, head={**pull()["head"], "repo": repo})
            self.on({f"GET {PULLS}": answer(200, [fork]), f"GET {PULLS}/7": answer(200, fork)})
            self.assertIn("anderen Repo", self.error(git_server().get_pull, self.task))
            self.assertIn("anderen Repo", self.error(git_server().merge_pull, self.task, SHA))
            self.assertIsNone(git_server().find_pull(self.task, "main"))

    def test_waits_until_mergeability_is_known(self):
        self.linked()
        server = self.on({f"GET {PULLS}/7": [answer(200, pull(mergeable=None)), answer(200, pull(mergeable=None)), answer(200, pull())]})
        self.assertIs(git_server().get_settled_pull(self.task)["mergeable"], True)
        self.assertEqual(len(server.calls), 3)
        server = self.on({f"GET {PULLS}/7": answer(200, pull(mergeable=False))})
        self.assertIs(git_server().get_settled_pull(self.task)["mergeable"], False)
        self.assertEqual(len(server.calls), 1)
        server = self.on({f"GET {PULLS}/7": answer(200, pull(mergeable=None))})
        self.assertIsNone(git_server().get_settled_pull(self.task, 0)["mergeable"])
        self.assertEqual(len(server.calls), 1)

    def test_manual_pull_is_found_by_the_task_key(self):
        key = self.task.task_key
        self.assertTrue(key)
        self.on({f"GET {PULLS}": answer(200, [
            pull(1, title=f"{key}0 anderer Task"), pull(2, title=f"{key} falsches Ziel", base={**pull()["base"], "ref": "dev"}),
            pull(3, title=f"{key} verworfen", state="closed"), pull(4, title=f"fix: {key}", state="closed", merged_at="2026-12-30T11:00:00Z"),
        ])})
        found = git_server().find_pull(self.task, "main")
        self.assertEqual((found["number"], found["merged"]), (4, True))
        self.assertIsNone(git_server().find_pull(self.task, ""))


class GitHubMergeTests(GitHubCase):
    REF = f"DELETE /repos/team/app/git/refs/heads/{BRANCH}"
    MERGE = f"PUT {PULLS}/7/merge"

    def test_changed_target_is_not_merged(self):
        """GitHub vergleicht beim Merge nur den Stand, nicht den Zielbranch."""
        moved = pull(base={"ref": "release/1.0", "repo": {"full_name": "team/app"}})
        self.approved()
        server = self.on({f"GET {PULLS}/7": answer(200, moved)})
        self.assertIn("Zielbranch", self.error(git_server().merge_pull, self.task, SHA, kind=GitServerConflict))
        self.linked(forgejo_pr_approval={})  # ohne Freigabe ist auch kein Ziel freigegeben
        self.error(git_server().merge_pull, self.task, SHA, kind=GitServerConflict)
        self.assertEqual(server.sent("PUT"), [])

    def test_target_changed_during_a_release_merge(self):
        moved = pull(base={"ref": "anders", "repo": {"full_name": "team/app"}})
        self.linked()
        server = self.on({f"GET {PULLS}/7": [answer(200, pull()), answer(200, pull()), answer(200, moved)]})
        pr_approval.record_linked_pr_approval(self.task, git_server().get_pull(self.task), "po-test")
        with patch("apps.git_server.github.GitHubServer.get_check_state", create=True,
                   return_value={"state": "success", "description": ""}):
            result = merge_release(self.release)
        self.assertEqual((result["merged"], result["skipped"][0]["reason"]), ([], "conflict"))
        self.assertEqual(server.sent("PUT"), [])

    def test_merge_takes_exactly_the_approved_state(self):
        self.approved()
        server = self.on({f"GET {PULLS}/7": answer(200, pull()), self.MERGE: answer(200, {"merged": True}), self.REF: answer(204)})
        git_server().merge_pull(self.task, SHA)
        body = server.sent("PUT")[0]
        self.assertEqual((body["sha"], body["merge_method"]), (SHA, "merge"))
        self.assertIn("Knopf", body["commit_title"])
        self.assertEqual(server.names()[-1], self.REF)

    def test_merge_rests_during_maintenance(self):
        self.approved()
        server = self.on({f"GET {PULLS}/7": answer(200, pull()), self.MERGE: answer(200, {"merged": True}), self.REF: answer(204)})
        maintenance.begin("Test", actor="po-test")
        with self.assertRaises(maintenance.MaintenanceActive):
            git_server().merge_pull(self.task, SHA)
        self.assertEqual(server.names(), [])

    def test_merge_counts_even_if_the_branch_cannot_be_deleted(self):
        self.approved()
        for given in (answer(422), answer(403), requests.Timeout()):
            self.on({f"GET {PULLS}/7": answer(200, pull()), self.MERGE: answer(200, {"merged": True}), self.REF: given})
            git_server().merge_pull(self.task, SHA)

    def test_refused_merge_is_explained(self):
        self.approved()
        for given, kind, text in (
            (answer(405), GitServerConflict, "Schutzregel"), (answer(409), GitServerConflict, "geändert"),
            (answer(422), GitServerConflict, "geändert"), (answer(403), GitServerError, "ohne Recht"),
            (answer(200, {"merged": False}), GitServerError, "nicht bestätigt"), (answer(200, {}), GitServerError, "nicht bestätigt"), (requests.Timeout(), GitServerError, "nicht erreichbar"),
        ):
            with self.subTest(text=text):
                server = self.on({f"GET {PULLS}/7": answer(200, pull()), self.MERGE: given})
                self.assertIn(text, self.error(git_server().merge_pull, self.task, SHA, kind=kind))
                self.assertFalse(any(name.startswith("DELETE") for name in server.names()))

    def test_release_merge_sets_the_mark_and_keeps_the_status(self):
        self.linked()
        self.on({f"GET {PULLS}/7": answer(200, pull()), self.MERGE: answer(200, {"merged": True}), self.REF: answer(204)})
        pr_approval.record_linked_pr_approval(self.task, git_server().get_pull(self.task), "po-test")
        with patch("apps.git_server.github.GitHubServer.get_check_state", create=True,
                   return_value={"state": "success", "description": ""}):
            result = merge_release(self.release)
        self.assertEqual((len(result["merged"]), result["skipped"]), (1, []))
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_pr_merged, self.task.status), (True, "REVIEW"))

    def test_without_check_state_nothing_is_merged(self):
        self.linked()
        server = self.on({f"GET {PULLS}/7": answer(200, pull())})
        pr_approval.record_linked_pr_approval(self.task, git_server().get_pull(self.task), "po-test")
        result = merge_release(self.release)
        self.assertEqual(result["merged"], [])
        self.assertIn("bisher nur Repos", result["skipped"][0]["message"])
        self.assertEqual(server.sent("PUT"), [])


class GitHubIssueTests(GitHubCase):
    def test_issue_is_created_once(self):
        server = self.on({f"POST {ISSUES}": answer(201, issue(3))})
        for _ in range(2):
            git_server().sync_task(self.task)
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_issue_number, self.task.forgejo_issue_url), (3, f"{REPO}/issues/3"))
        self.assertEqual(len(server.calls), 1)
        body = server.sent("POST")[0]
        self.assertEqual(body["title"], "[TW] Knopf")
        self.assertIn(str(self.task.pk), body["body"])
        self.assertIn("1.0.0", body["body"])

    def test_refusals_are_explained(self):
        for given, text in ((answer(410), "Issues sind in diesem Repo abgeschaltet"), (answer(403), "ohne Recht"),
                            (answer(201, {}), "Ungültige Antwort")):
            self.on({f"POST {ISSUES}": given})
            self.assertIn(text, self.error(git_server().sync_task, self.task))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.forgejo_issue_number)

    def test_finished_task_closes_its_issue(self):
        server = self.on({f"PATCH {ISSUES}/3": answer(200, issue(3))})
        git_server().close_task_issue(self.task)
        self.assertEqual(server.calls, [])
        self.issue_number(self.task, 3)
        git_server().close_task_issue(self.task)
        self.assertEqual(server.sent("PATCH"), [{"state": "closed"}])

    def test_changing_the_status_closes_the_issue(self):
        change = configured(FORGEJO_API_TOKEN="")
        change.__enter__()
        self.addCleanup(change.__exit__, None, None, None)
        self.issue_number(self.task, 3)
        server = self.on({f"PATCH {ISSUES}/3": answer(200, issue(3))})
        from apps.tasks import services_forgejo

        with patch("threading.Thread") as thread, patch("django.db.close_old_connections"):
            with self.captureOnCommitCallbacks(execute=True):
                services_forgejo.close_task_issue_after_commit(self.task.pk)
            thread.assert_called_once()
            Task.objects.filter(pk=self.task.pk).update(status="DONE")
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertEqual(server.sent("PATCH"), [{"state": "closed"}])

    def sync(self, *pages, **routes):
        self.release.delete()
        server = self.on({f"GET {ISSUES}": [answer(200, list(page)) for page in pages], f"POST {ISSUES}": answer(201, issue(50)), **routes})
        return git_server().sync_project(self.project), server

    def test_project_sync_creates_links_and_imports(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        lost = Task.objects.create(project=self.project, title="Verknüpfung fehlt", forgejo_issue_number=99)
        done = Task.objects.create(project=self.project, title="Fertig", status="DONE", forgejo_issue_number=2,
                                   forgejo_issue_url=f"{REPO}/issues/2")
        new = Task.objects.create(project=self.project, title="Neu")
        Task.objects.filter(pk=lost.pk).update(forgejo_issue_number=None)
        with patch("apps.git_server.github.GitHubServer.sync_task") as create:
            result, server = self.sync([
                issue(1), issue(2), issue(4, title="Von außen", state="closed"), issue(5, body=f"Task `{lost.pk}`"),
                issue(6, pull_request={"url": "x"}), issue(8, title="[TW] gelöscht"),
                issue(9, title="Prüfen", labels=[{"name": "PRUEFUNG"}]),
            ], **{f"PATCH {ISSUES}/2": answer(200, issue(2))})
        self.assertEqual({call.args[0].pk for call in create.call_args_list}, {lost.pk, new.pk})
        self.assertEqual((result["issues_created"], result["issues_imported"], result["issues_closed"], result["wiki_pages_synced"]),
                         (2, 2, 1, 0))
        self.assertIn("1 von KIKokon angelegte Issues", " ".join(result["warnings"]))
        lost.refresh_from_db()
        self.assertEqual(lost.forgejo_issue_number, 5)
        found = {t.forgejo_issue_number: (t.title, t.status, t.task_kind) for t in self.project.tasks.filter(forgejo_issue_number__in=(4, 6, 9))}
        self.assertEqual(found, {4: ("Von außen", "REVIEW", "UMSETZUNG"), 9: ("Prüfen", "TODO", "PRUEFUNG")})
        self.assertEqual([k for k in server.names() if k.startswith("PATCH")], [f"PATCH {ISSUES}/2"])
        self.assertEqual(done.forgejo_issue_number, 2)

    def test_project_sync_reads_all_pages(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        result, server = self.sync([issue(n) for n in range(1, 101)], [issue(101)])
        self.assertEqual(result["issues_imported"], 100)
        self.assertEqual([params["page"] for key, _, params in server.calls], [1, 2])
        self.assertEqual(server.calls[0][2], {"state": "all", "per_page": 100, "page": 1})

    def test_unknown_task_kind_is_named(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        with self.assertRaises(InvalidIssueTaskKind) as caught:
            self.sync([issue(4, task_kind="QUATSCH")])
        self.assertIn("#4", str(caught.exception))

    def test_unreadable_issues_stop_the_sync_with_a_message(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        self.on({f"GET {ISSUES}": answer(410)})
        self.assertIn("abgeschaltet", self.error(git_server().sync_project, self.project))


    def test_more_issues_than_the_limit_are_reported_and_the_rest_still_works(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        with patch("apps.git_server.github.MAX_PAGES", 1):
            result, _ = self.sync([issue(n) for n in range(1, 101)])
        self.assertEqual(result["issues_imported"], 99)
        self.assertIn("nicht berücksichtigt", result["warnings"][0])

    def test_numbers_from_another_repo_are_never_touched(self):
        """Nach einem Wechsel des Git-Servers gehören die alten Nummern zu fremden Issues und Pull-Requests."""
        old = "https://git.example.org/team/app"
        Task.objects.filter(pk=self.task.pk).update(
            forgejo_issue_number=3, forgejo_issue_url=f"{old}/issues/3", forgejo_pr_number=7, forgejo_pr_url=f"{old}/pulls/7", status="DONE",
        )
        self.task.refresh_from_db()
        server = self.on({f"GET {ISSUES}": answer(200, [issue(3)]), f"GET {MILESTONES}": answer(200, [milestone(4)])})
        git_server().close_task_issue(self.task)
        self.assertIn("anderen Repo", self.error(git_server().get_pull, self.task))
        self.assertEqual(server.calls, [])
        self.assertEqual(git_server().sync_project(self.project)["issues_closed"], 0)
        self.assertFalse(any(name.startswith("PATCH") for name in server.names()))

    def test_links_survive_a_renamed_repo(self):
        """GitHub behält die Nummern. Die Task-ID im Issue belegt, dass es dasselbe ist."""
        old = f"{WEB}/team/alt"
        Task.objects.filter(pk=self.task.pk).update(
            status="DONE", forgejo_issue_number=3, forgejo_issue_url=f"{old}/issues/3", forgejo_pr_number=7, forgejo_pr_url=f"{old}/pull/7",
        )
        result, _ = self.sync([issue(3, body=f"Task-ID: `{self.task.id}`")], **{f"PATCH {ISSUES}/3": answer(200, issue(3))})
        self.task.refresh_from_db()
        self.assertEqual((self.task.forgejo_issue_url, self.task.forgejo_pr_url), (f"{REPO}/issues/3", f"{REPO}/pull/7"))
        self.assertEqual((result["issues_closed"], result["warnings"]), (1, []))

    def test_unproven_links_are_reported(self):
        Task.objects.filter(pk=self.task.pk).update(
            status="DONE", forgejo_issue_number=3, forgejo_issue_url="https://git.example.org/team/app/issues/3",
        )
        result, server = self.sync([issue(3)])
        self.assertEqual((result["issues_closed"], server.sent("PATCH")), (0, []))
        self.assertIn("#3", result["warnings"][0])
        self.assertIn("nicht sicher zuordnen", result["warnings"][0])

    def test_issue_of_an_application_with_its_own_repo_stays_open(self):
        from apps.projects.models_applications import Application

        app = Application.objects.create(name="Andere", git_url=f"{WEB}/team/andere")
        self.project.applications.add(app)
        Task.objects.filter(pk=self.task.pk).update(
            application=app, status="DONE", forgejo_issue_number=3, forgejo_issue_url=f"{WEB}/team/andere/issues/3",
        )
        result, server = self.sync([issue(3)])
        self.assertEqual((result["issues_closed"], server.sent("PATCH")), (0, []))


class GitHubMilestoneTests(GitHubCase):
    def test_milestone_is_created_and_gets_its_issues(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(target_date=date(2027, 1, 15))
        self.release.refresh_from_db()
        self.issue_number(self.task, 3)
        server = self.on({f"GET {MILESTONES}": answer(200, [{"id": 900, "number": 1, "title": "0.9.0"}]),
                          f"POST {MILESTONES}": answer(201, {"id": 901, "number": 2}), f"PATCH {ISSUES}/3": answer(200, issue(3))})
        self.assertEqual(git_server().sync_milestone(self.release), 2)
        self.release.refresh_from_db()
        self.assertEqual(self.release.forgejo_milestone_id, 2)
        self.assertEqual(server.sent("POST"), [{"title": "1.0.0", "description": "Erstes", "due_on": "2027-01-15T23:59:59Z"}])
        self.assertEqual(server.sent(f"PATCH {ISSUES}"), [{"milestone": 2}])

    def test_existing_milestone_is_reused_and_closed_after_prod(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_PROD")
        self.release.refresh_from_db()
        server = self.on({f"GET {MILESTONES}": answer(200, [{"id": 900, "number": 4, "title": "1.0.0"}]),
                          f"PATCH {MILESTONES}/4": answer(200, {})})
        self.assertEqual(git_server().sync_milestone(self.release, close_if_prod=True), 4)
        self.assertEqual(server.sent("PATCH"), [{"state": "closed"}])

    def test_deleted_issue_does_not_stop_the_rest(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(status="DEPLOYED_PROD")
        self.release.refresh_from_db()
        self.issue_number(self.task, 3)
        self.issue_number(Task.objects.create(project=self.project, release=self.release, title="Zweiter"), 5)
        server = self.on({f"GET {MILESTONES}": answer(200, [milestone(4)]), f"PATCH {ISSUES}/5": answer(410),
                          f"PATCH {ISSUES}/3": answer(404), f"PATCH {MILESTONES}/4": answer(200, {})})
        message = self.error(lambda: git_server().sync_milestone(self.release, close_if_prod=True))
        self.assertIn("#5", message)
        self.assertIn("#3", message)
        self.assertEqual(server.names()[-1], f"PATCH {MILESTONES}/4")

    def test_stored_number_counts_only_with_the_right_title(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(forgejo_milestone_id=9)
        for given, number, listed in ((answer(200, milestone(9)), 9, 0), (answer(200, milestone(9, "fremd")), 4, 1), (answer(404), 4, 1)):
            self.release.refresh_from_db()
            server = self.on({f"GET {MILESTONES}/9": given, f"GET {MILESTONES}": answer(200, [milestone(4)])})
            with self.subTest(number=number):
                self.assertEqual(git_server().sync_milestone(self.release), number)
                self.assertEqual(server.names().count(f"GET {MILESTONES}"), listed)
            ProjectRelease.objects.filter(pk=self.release.pk).update(forgejo_milestone_id=9)

    def test_milestone_id_from_forgejo_never_closes_a_foreign_milestone(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(forgejo_milestone_id=9, status="DEPLOYED_PROD")
        self.release.refresh_from_db()
        server = self.on({f"GET {MILESTONES}/9": answer(200, milestone(9, "fremd")), f"GET {MILESTONES}": answer(200, [milestone(4)]),
                          f"PATCH {MILESTONES}/4": answer(200, {})})
        self.assertEqual(git_server().sync_milestone(self.release, close_if_prod=True), 4)
        self.assertEqual([name for name in server.names() if name.startswith("PATCH")], [f"PATCH {MILESTONES}/4"])

    def test_milestone_of_a_draft_gets_the_assigned_version(self):
        ProjectRelease.objects.filter(pk=self.release.pk).update(forgejo_milestone_id=9, draft_version="DRAFT-1")
        self.release.refresh_from_db()
        draft = milestone(9, "DRAFT-1")
        # Auch wenn die Abfrage der gespeicherten Nummer scheitert, entsteht kein zweiter Milestone.
        for given in (answer(200, draft), answer(502)):
            server = self.on({f"GET {MILESTONES}/9": given, f"GET {MILESTONES}": answer(200, [draft]), f"PATCH {MILESTONES}/9": answer(200, {})})
            with self.subTest(status=given.status_code):
                self.assertEqual(git_server().sync_milestone(self.release), 9)
                self.assertEqual(server.sent("PATCH"), [{"title": "1.0.0"}])

    def test_existing_milestone_with_the_new_version_wins(self):
        """GitHub lehnt doppelte Titel ab, das Umbenennen würde sonst bei jedem Abgleich scheitern."""
        ProjectRelease.objects.filter(pk=self.release.pk).update(forgejo_milestone_id=9, draft_version="DRAFT-1")
        self.release.refresh_from_db()
        draft = milestone(9, "DRAFT-1")
        server = self.on({f"GET {MILESTONES}/9": answer(200, draft), f"GET {MILESTONES}": answer(200, [draft, milestone(4)]),
                          f"PATCH {MILESTONES}/9": answer(422)})
        self.assertEqual(git_server().sync_milestone(self.release), 4)
        self.assertEqual(server.sent("PATCH"), [])

    def test_project_sync_reports_failed_milestones(self):
        Task.objects.filter(pk=self.task.pk).update(forgejo_issue_number=1)
        self.on({f"GET {ISSUES}": answer(200, []), f"GET {MILESTONES}": answer(403)})
        result = git_server().sync_project(self.project)
        self.assertEqual(result["milestones_synced"], 0)
        self.assertIn("ohne Recht", result["warnings"][0])
