"""TW-775: Release-Staging, Hotfix, Rückführung und Versionsstand mit GitHub. Jede andere Anfrage lässt den Test scheitern."""
from datetime import timedelta
from unittest.mock import patch

import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from apps.cicd.services_stage_version import stage_version
from apps.git_server import git_server
from apps.git_server.config import GITHUB_LIMITED
from apps.git_server.tests_github import API, REPO, answer, configured
from apps.git_server.tests_github_work import MERGED, OTHER, PULLS, SHA, GitHubCase, pull
from apps.projects import services_backmerge as backmerge
from apps.projects import services_hotfix as hotfix
from apps.projects.models import ProjectRelease
from apps.projects.services_release_staging import staging_build_check
from apps.tasks.models import Task

BRANCHES = "/repos/team/app/branches"
REFS = "/repos/team/app/git/refs"
HOTFIX = "hotfix/1.4.1"
IMAGES = {"backend": SHA, "frontend": SHA}


def compare(older, newer):
    return f"GET /repos/team/app/compare/{older}...{newer}"


def commits(*messages, total=None):
    return answer(200, {
        "total_commits": len(messages) if total is None else total,
        "commits": [{"sha": SHA, "commit": {"message": message}} for message in messages],
    })


def branch(sha, name=HOTFIX):
    return answer(200, {"name": name, "commit": {"sha": sha}})


class UnlockedCase(GitHubCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        change = patch("apps.git_server.config.GITHUB_LIMITED", "")  # die Sperre bis TW-672 prüft LockTests
        change.start()
        self.addCleanup(change.stop)

    def merged_pull(self, **values):
        return answer(200, pull(state="closed", merged_at="2026-12-30T11:00:00Z", merge_commit_sha=MERGED, **values))


class StagingTests(UnlockedCase):
    def test_merge_contained_in_the_running_images(self):
        self.linked(forgejo_pr_merged=True)
        server = self.on({f"GET {PULLS}/7": self.merged_pull(), compare(SHA, MERGED): commits()})
        self.assertEqual(staging_build_check(self.release, IMAGES), (None, [str(self.task.pk)]))
        self.assertEqual(server.names(), [f"GET {PULLS}/7", compare(SHA, MERGED)])

    def test_waits_for_the_build_when_the_merge_is_missing(self):
        self.linked(forgejo_pr_merged=True)
        self.on({f"GET {PULLS}/7": self.merged_pull(), compare(SHA, MERGED): commits("neu")})
        self.assertEqual(staging_build_check(self.release, IMAGES)[0][0], "WAITING_FOR_BUILD")

    def test_number_is_read_from_the_saved_address(self):
        self.linked(forgejo_pr_merged=True)
        Task.objects.filter(pk=self.task.pk).update(forgejo_pr_number=None)
        self.on({f"GET {PULLS}/7": self.merged_pull(), compare(SHA, MERGED): commits()})
        self.assertEqual(staging_build_check(self.release, IMAGES), (None, [str(self.task.pk)]))
        self.task.refresh_from_db()
        self.assertIsNone(self.task.forgejo_pr_number)

    def test_number_of_another_server_is_not_used(self):
        for number in (7, None):
            with self.subTest(number=number):
                self.linked(forgejo_pr_merged=True)
                Task.objects.filter(pk=self.task.pk).update(
                    forgejo_pr_number=number, forgejo_pr_url="https://git.example.org/team/app/pulls/7")
                server = self.on({})
                (state, reason), covered = staging_build_check(self.release, IMAGES)
                self.assertEqual((state, covered, server.calls), ("FAILED", [], []))
                self.assertIn("anderen Repo" if number else "PR-Nummer", reason)

    def test_unreachable_server_stops_the_step_with_a_reason(self):
        self.linked(forgejo_pr_merged=True)
        self.on({f"GET {PULLS}/7": requests.ConnectionError("geheim")})
        (state, reason), covered = staging_build_check(self.release, IMAGES)
        self.assertEqual((state, covered), ("FAILED", []))
        self.assertIn("GitHub ist nicht erreichbar", reason)
        self.assertNotIn("geheim", reason)


class HotfixTests(UnlockedCase):
    def setUp(self):
        super().setUp()
        self.prod = ProjectRelease.objects.create(
            project=self.project, version="1.4.0", title="Herbst", status="DEPLOYED_PROD",
            deployed_prod_at=timezone.now(), prod_commit_sha=SHA,
        )

    def failed(self, routes, status):
        server = self.on(routes)
        with self.assertRaises(hotfix.HotfixError) as caught:
            hotfix.create_hotfix_release(self.project)
        self.assertEqual(caught.exception.status, status)
        self.assertFalse(ProjectRelease.objects.filter(version="1.4.1").exists())
        return str(caught.exception), server

    def test_branch_starts_at_the_prod_commit(self):
        server = self.on({f"GET {BRANCHES}/{HOTFIX}": [answer(404), branch(SHA)], f"POST {REFS}": answer(201, {})})
        release = hotfix.create_hotfix_release(self.project)
        self.assertEqual((release.version, release.target_branch), ("1.4.1", HOTFIX))
        self.assertEqual(server.sent("POST"), [{"ref": f"refs/heads/{HOTFIX}", "sha": SHA}])

    def test_new_branch_is_read_again(self):
        reason, _ = self.failed({f"GET {BRANCHES}/{HOTFIX}": [answer(404), branch(OTHER)], f"POST {REFS}": answer(201, {})}, 409)
        self.assertIn("zeigt nicht auf den Prod-Commit", reason)

    def test_existing_branch_is_reused_only_at_the_prod_commit(self):
        reason, server = self.failed({f"GET {BRANCHES}/{HOTFIX}": branch(OTHER)}, 409)
        self.assertIn("zeigt nicht auf den Prod-Commit", reason)
        self.assertEqual(server.sent("POST"), [])
        self.on({f"GET {BRANCHES}/{HOTFIX}": branch(SHA)})
        self.assertEqual(hotfix.create_hotfix_release(self.project).version, "1.4.1")

    def test_failures_create_no_release_and_name_the_reason(self):
        path = f"GET {BRANCHES}/{HOTFIX}"
        for routes, reason in (
            ({path: requests.ConnectionError()}, "GitHub ist nicht erreichbar"),
            ({path: answer(503)}, "GitHub meldet HTTP 503"),
            ({path: answer(404), f"POST {REFS}": answer(422)}, "Der Branch wurde nicht angelegt"),
            ({path: answer(404), f"POST {REFS}": answer(403)}, "ohne Recht"),
        ):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.failed(routes, 502)[0])

    def test_wrong_settings_are_reported_without_a_request(self):
        with configured(GITHUB_API_TOKEN=""):
            reason, server = self.failed({}, 409)
        self.assertIn("GITHUB_API_TOKEN", reason)
        self.assertEqual(server.calls, [])

    def test_locked_until_the_check_state_can_be_read(self):
        with patch("apps.git_server.config.GITHUB_LIMITED", GITHUB_LIMITED):
            reason, server = self.failed({}, 409)
        self.assertEqual((reason, server.calls), (GITHUB_LIMITED, []))


class BackmergeTests(UnlockedCase):
    def setUp(self):
        super().setUp()
        self.rel = ProjectRelease.objects.create(
            project=self.project, version="1.4.1", title="Hotfix", release_kind="HOTFIX", target_branch=HOTFIX,
            status="DEPLOYED_PROD", deployed_prod_at=timezone.now(),
        )
        self.head = {"ref": HOTFIX, "sha": SHA, "repo": {"full_name": "team/app"}}

    def test_pull_is_created_once_and_never_merged(self):
        given = pull(9, head=self.head)
        server = self.on({f"GET {PULLS}": answer(200, []), f"POST {PULLS}": answer(201, given), f"GET {PULLS}/9": answer(200, given)})
        for _ in range(2):
            data = backmerge.ensure_backmerge(self.rel)
            self.assertEqual((data["state"], data["number"], data["url"]), ("OPEN", 9, f"{REPO}/pull/9"))
        created, = server.sent("POST")
        self.assertEqual((created["head"], created["base"]), (HOTFIX, "main"))
        self.assertEqual(server.sent("PUT"), [])

    def test_open_pull_is_taken_over(self):
        server = self.on({f"GET {PULLS}": answer(200, [pull(8), pull(9, head=self.head)])})
        self.assertEqual(backmerge.ensure_backmerge(self.rel)["number"], 9)
        self.assertEqual(server.sent("POST"), [])

    def test_merge_and_conflict_are_recognised(self):
        self.rel.backmerge = {"number": 9, "url": f"{REPO}/pull/9"}
        self.on({f"GET {PULLS}/9": [answer(200, pull(9, head=self.head, mergeable=False)), self.merged_pull(number=9, head=self.head)]})
        self.assertTrue(backmerge.ensure_backmerge(self.rel)["conflict"])
        self.assertEqual(backmerge.ensure_backmerge(self.rel)["state"], "MERGED")

    def test_a_number_from_elsewhere_does_not_release_prod(self):
        """Nach einem Wechsel des Git-Servers gehört die gespeicherte Nummer zu einem fremden Pull-Request."""
        self.rel.backmerge = {"number": 9, "url": "https://git.example.org/team/app/pulls/9"}
        self.on({f"GET {PULLS}/9": self.merged_pull(number=9), f"GET {PULLS}": answer(200, [pull(12, head=self.head)])})
        data = backmerge.ensure_backmerge(self.rel)
        self.assertEqual((data["state"], data["number"]), ("OPEN", 12))

    def test_number_stays_valid_after_the_repo_was_renamed(self):
        self.rel.backmerge = {"number": 9, "url": "https://example.org/team/alt/pull/9"}
        self.on({f"GET {PULLS}/9": self.merged_pull(number=9, head=self.head)})
        self.assertEqual(backmerge.ensure_backmerge(self.rel)["state"], "MERGED")

    def test_closed_pull_is_not_a_conflict(self):
        self.rel.backmerge = {"number": 9, "url": f"{REPO}/pull/9"}
        self.on({f"GET {PULLS}/9": answer(200, pull(9, head=self.head, state="closed", mergeable=False))})
        data = backmerge.ensure_backmerge(self.rel)
        self.assertFalse(data["conflict"])
        self.assertIn("geschlossen", data["message"])

    def test_unreachable_server_is_saved_as_the_reason(self):
        self.on({f"GET {PULLS}": requests.ConnectionError()})
        data = backmerge.ensure_backmerge(self.rel)
        self.assertEqual((data["state"], data["message"]), ("ERROR", "GitHub ist nicht erreichbar."))


class StageVersionTests(UnlockedCase):
    def setUp(self):
        super().setUp()
        ProjectRelease.objects.create(
            project=self.project, version="1.3.0", title="Prod", status="DEPLOYED_PROD", prod_commit_sha=OTHER,
            deployed_prod_at=timezone.now() - timedelta(days=1),
        )
        self.linked(forgejo_pr_merged=True)
        self.main = f"GET {BRANCHES}/main"

    def stage(self):
        return stage_version(self.project.releases, git_url=f"{REPO}.git", staging_sha=SHA)

    def test_version_changes_and_open_releases(self):
        server = self.on({
            self.main: branch(MERGED, "main"), compare(SHA, OTHER): commits(),
            compare(OTHER, SHA): commits("feat: a", "Merge pull request #7 from team/ai/tw-1\n\nKnopf", "Farbe (#8)"),
            compare(SHA, MERGED): commits("Merge pull request #11 from team/x"),
        })
        data = self.stage()
        self.assertEqual((data["base_version"], data["exact"], data["change_count"], data["change_unit"]), ("1.3.0", False, 2, "PR"))
        self.assertEqual([(r["version"], r["contained"]) for r in data["releases"]], [("1.0.0", 1)])
        self.assertEqual(data["build_state"], "")  # den laufenden Build zeigt GitHub erst mit TW-672
        before = len(server.calls)
        self.stage()
        self.assertEqual(len(server.calls), before)

    def test_own_merge_after_staging_is_not_counted_as_contained(self):
        """Der Titel, den KIKokon beim Merge selbst schreibt, nennt den Pull-Request."""
        self.approved()
        server = self.on({f"PUT {PULLS}/7/merge": answer(200, {"merged": True}), f"GET {PULLS}/7": answer(200, pull()),
                          "DELETE /repos/team/app/git/refs/heads/ai/tw-1": answer(204)})
        git_server().merge_pull(self.task, SHA)
        title = server.sent("PUT")[0]["commit_title"]
        self.on({self.main: branch(MERGED, "main"), compare(SHA, OTHER): commits(), compare(OTHER, SHA): commits("feat: a"),
                 compare(SHA, MERGED): commits(title)})
        self.assertEqual(self.stage()["releases"], [])

    def test_unreachable_server_leaves_fields_empty(self):
        self.on({self.main: requests.ConnectionError()})
        data = self.stage()
        self.assertEqual((data.get("base_version"), data["releases"]), (None, []))


class CompareTests(GitHubCase):
    def test_all_pages_are_read(self):
        path = compare(SHA, OTHER)
        server = self.on({path: [commits(*["a"] * 100, total=130), commits(*["b"] * 30, total=130)]})
        data = git_server().compare(REPO, SHA, OTHER)
        self.assertEqual((data["total"], len(data["messages"]), data["complete"]), (130, 130, True))
        self.assertEqual([params["page"] for _, _, params in server.calls], [1, 2])

    def test_long_history_is_cut_and_marked(self):
        server = self.on({compare(SHA, OTHER): commits(*["a"] * 100, total=5000)})
        data = git_server().compare(REPO, SHA, OTHER)
        self.assertEqual((data["total"], data["complete"], len(server.calls)), (5000, False, 10))

    def test_unusable_answers(self):
        for body in ({}, {"total_commits": True, "commits": []}, {"total_commits": -1, "commits": []}, {"total_commits": 1, "commits": None}):
            with self.subTest(body=body):
                self.on({compare(SHA, OTHER): answer(200, body)})
                self.assertIn("Commit-Vergleich", self.error(git_server().compare, REPO, SHA, OTHER))


@override_settings(GIT_SERVER="", FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN="t")
class ForgejoTests(SimpleTestCase):
    URL = "https://git.example.org/team/app.git"

    def test_incomplete_compare_is_marked(self):
        body = {"total_commits": 3, "commits": [{"commit": {"message": "a"}}]}
        with patch("requests.sessions.Session.request", return_value=answer(200, body)):
            self.assertEqual(git_server().compare(self.URL, SHA, OTHER), {"total": 3, "messages": ["a"], "complete": False})

    def test_pull_to_another_branch_is_not_found(self):
        body = [{"number": 4, "head": {"ref": HOTFIX}, "base": {"ref": "feature"}}, {"number": 5, "head": {"ref": HOTFIX}, "base": {"ref": "main"}}]
        with patch("requests.sessions.Session.request", return_value=answer(200, body)):
            self.assertEqual(git_server().find_repo_pull(self.URL, HOTFIX, "main")["number"], 5)

    def test_unreachable_forgejo_is_named(self):
        with patch("requests.sessions.Session.request", side_effect=requests.ConnectionError()) as request:
            for call in (lambda s, url: s.find_branch(url, "main"), lambda s, url: s.create_branch(url, "x", SHA),
                         lambda s, url: s.compare(url, SHA, OTHER), lambda s, url: s.is_build_running(url, SHA),
                         lambda s, url: s.find_repo_pull(url, "x", "main")):
                with self.assertRaisesRegex(ValueError, "Forgejo ist nicht erreichbar"):
                    call(git_server(), "https://git.example.org/team/app.git")
        self.assertEqual(request.call_count, 5)
        self.assertNotIn(API, str(request.call_args_list))
