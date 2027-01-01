"""Nummern eines anderen Repos dürfen nach einem Wechsel des Git-Servers nichts mehr bewirken."""
import re
import secrets
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.collaboration.models import Comment
from apps.git_server import GitServerError, git_server
from apps.git_server.forgejo.projects import sync_project_with_forgejo
from apps.git_server.forgejo.webhooks import process_forgejo_webhook
from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

BASE = "https://git.example.org"
OTHER = "https://code.example.net"
SHA = "a" * 40


def answer(data, status=200):
    return MagicMock(status_code=status, text="", json=MagicMock(return_value=data))


@override_settings(GIT_SERVER="", FORGEJO_BASE_URL=BASE, FORGEJO_API_TOKEN=secrets.token_hex(16))
class ForeignNumberCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def task(self, source, base=BASE, **values):
        project = Project.objects.create(name="Pruefprojekt", git_url=f"{base}/team/app")
        return Task.objects.create(**{
            "project": project, "title": "Pruefung", "status": "REVIEW", "forgejo_pr_number": 5,
            "forgejo_pr_url": source and f"{source}/pulls/5", "forgejo_issue_number": 9,
            "forgejo_issue_url": source and f"{source}/issues/9", **values,
        })

    def pull(self, body="", web=BASE, **head):
        return {
            "number": 5, "html_url": f"{web}/team/app/pulls/5", "state": "closed", "merged": True, "body": body,
            "merge_commit_sha": "c" * 40, "head": {"ref": "x", "sha": SHA, **head}, "base": {"ref": "main"}, "title": "Fremd",
        }

    def server(self, *, web=BASE, issue_body="", repo_status=200):
        """Antworten eines Forgejo, das seine Webadressen mit `web` bildet."""
        issue = {"number": 9, "title": "Issue", "body": issue_body, "state": "open", "html_url": f"{web}/team/app/issues/9"}

        def get(url, **kwargs):
            if url.endswith("/repos/team/app"):
                return answer({"html_url": f"{web}/team/app"}, repo_status)
            if url.endswith("/issues/9"):
                return answer(issue)
            return answer([issue] if url.endswith("/issues") else [])

        return patch("requests.get", side_effect=get)

    def event(self, pull=None, repo=f"{BASE}/team/app", **issue):
        with self.server():
            return self.send(pull, repo, **issue)

    def send(self, pull, repo, **issue):
        payload = {"repository": {"html_url": repo}} if repo else {}
        if pull:
            return process_forgejo_webhook("pull_request", {**payload, "action": "opened", "pull_request": pull})
        return process_forgejo_webhook("issues", {**payload, "action": "closed", "issue": {"number": 9, "title": "Issue", **issue}})


class ForeignNumberTests(ForeignNumberCase):
    # Pull-Request am Task

    def test_foreign_pull_is_not_taken_over(self):
        from apps.ai_assistant.release_automation import _merged_in_forgejo

        # Auch ein anderer Server mit demselben Besitzer und Namen ist ein anderes Repo.
        for source in (f"{OTHER}/team/anderes", f"{OTHER}/team/app", f"{BASE}/team/app-alt"):
            with self.subTest(source=source):
                task = self.task(source)
                with patch("requests.get", return_value=answer(self.pull())), self.assertLogs("apps.tasks.services_forgejo", "WARNING"):
                    with self.assertRaisesMessage(GitServerError, "lässt sich dem Task nicht zuordnen") as caught:
                        git_server().get_pull(task)
                    self.assertFalse(_merged_in_forgejo(task))
                # Der genannte Ausweg: die Task-ID in der Beschreibung des Pull-Requests.
                self.assertIn(str(task.id), str(caught.exception))
                task.refresh_from_db()
                self.assertFalse(task.forgejo_pr_merged)

    def test_own_pull_is_found_without_another_request(self):
        web = "https://forge.example.com/git"
        for name, source, pull in (
            ("eingestelltes Repo", f"{BASE}/team/app", lambda task: self.pull()),
            ("Schreibweise", f"{BASE}/Team/App", lambda task: self.pull()),
            ("Altbestand ohne Adresse", "", lambda task: self.pull()),
            ("Webadresse weicht von der API ab", f"{web}/team/app", lambda task: self.pull(web=web)),
            ("neue Adresse, Task-ID", f"{OTHER}/team/app", lambda task: self.pull(f"ID `{task.id}`")),
            ("neuer Name, Task-ID", f"{BASE}/team/alter-name", lambda task: self.pull(str(task.id))),
            ("neuer Name, Branch", f"{BASE}/team/alter-name", lambda task: self.pull(ref=f"ai/tw-{task.task_number}")),
            # Nach dem Löschen des Branches nennt Forgejo ihn nur noch als `label`.
            ("neuer Name, Branch gelöscht", f"{BASE}/team/alter-name",
             lambda task: self.pull(ref="refs/pull/5/head", label=f"ai/tw-{task.task_number}")),
        ):
            with self.subTest(name):
                task = self.task(source)
                with patch("requests.get", return_value=answer(pull(task))) as get:
                    self.assertTrue(git_server().get_pull(task)["merged"])
                self.assertEqual(get.call_count, 1)

    def test_similar_branch_or_fork_is_no_proof(self):
        for name, head in (
            ("ähnlicher Branch", lambda task: {"ref": f"ai/tw-{task.task_number}0"}),
            ("Fork", lambda task: {"ref": f"ai/tw-{task.task_number}", "repo": {"full_name": "fremd/app", "fork": True}}),
        ):
            with self.subTest(name):
                task = self.task(f"{BASE}/team/alter-name")
                pull = self.pull(**head(task))
                pull["base"]["repo"] = {"full_name": "team/app"}
                with patch("requests.get", return_value=answer(pull)), self.assertRaises(GitServerError):
                    git_server().get_pull(task)

    # Issue am Task

    def close(self, task, **server):
        with self.server(**server) as get, patch("requests.patch", return_value=answer({})) as change:
            git_server().close_task_issue(task)
        return change.called, get.call_count

    def test_only_own_issues_are_closed(self):
        for source, body, closed in (
            (f"{BASE}/team/app", False, True), ("", False, True),
            (f"{BASE}/team/alter-name", True, True), (f"{OTHER}/team/app", False, False), (f"{BASE}/team/app-alt", False, False),
        ):
            with self.subTest(source=source, body=body):
                cache.clear()
                task = self.task(source)
                self.assertEqual(self.close(task, issue_body=str(task.id) if body else "")[0], closed)

    def test_own_issue_needs_no_query(self):
        self.assertEqual(self.close(self.task(f"{BASE}/team/app")), (True, 0))

    def test_skipped_issue_is_logged(self):
        with self.assertLogs("apps.tasks.services_forgejo", "WARNING") as logs:
            self.close(self.task(f"{OTHER}/team/app"))
        self.assertIn("#9", logs.output[0])

    def test_imported_issue_is_closed_when_the_web_address_differs(self):
        web = "https://forge.example.com/git"
        self.assertEqual(self.close(self.task(f"{web}/team/app"), web=web), (True, 1))
        # Die Webadresse des Repos ist zwischengespeichert.
        self.assertEqual(self.close(self.task(f"{web}/team/app"), web=web), (True, 0))

    def test_failed_repo_query_leaves_the_proof_in_the_issue(self):
        task = self.task(f"{OTHER}/team/app")
        self.assertTrue(self.close(task, repo_status=500, issue_body=str(task.id))[0])
        self.assertFalse(self.close(self.task(f"{OTHER}/team/app"), repo_status=500)[0])

    @override_settings(FORGEJO_BASE_URL=f"{BASE}/git")
    def test_installation_below_a_path(self):
        base = f"{BASE}/git"
        self.assertEqual(self.close(self.task(f"{base}/team/app", base), web=base), (True, 0))
        self.assertFalse(self.close(self.task(f"{BASE}/team/app", base), web=base)[0])
        with patch("requests.get", return_value=answer(self.pull(web=base))):
            self.assertTrue(git_server().get_pull(self.task(f"{base}/team/app", base))["merged"])
            with self.assertRaises(GitServerError):
                git_server().get_pull(self.task(f"{OTHER}/git/team/app", base))

    # Abgleich des Projekts

    def sync(self, task, **server):
        with self.server(**server), patch("requests.patch", return_value=answer({})) as change, \
                patch("requests.post", return_value=answer({"id": 42}, 201)):
            result = sync_project_with_forgejo(task.project)
        return result, [c.kwargs["json"] for c in change.call_args_list if c.args[0].endswith("/issues/9")]

    def test_sync_counts_only_closed_issues_and_reports_the_others(self):
        task = self.task(f"{OTHER}/team/app", status="DONE")
        result, changes = self.sync(task)
        self.assertEqual((result["issues_closed"], changes), (0, []))
        warning = next(w for w in result["warnings"] if "nicht zuordnen" in w)
        self.assertIn(f"#9 ({task.id})", warning)

        task = self.task(f"{BASE}/team/app", status="DONE")
        result, changes = self.sync(task)
        self.assertEqual((result["issues_closed"], changes, result["warnings"]), (1, [{"state": "closed"}], []))

    def test_issue_with_a_number_of_another_server_is_reported(self):
        for source, body, reported in (
            (f"{OTHER}/team/app", False, True), (f"{OTHER}/team/app", True, False), (f"{BASE}/team/app", False, False),
            (f"{BASE}/team/alter-name", False, False), ("", False, False),
        ):
            with self.subTest(source=source, body=body):
                cache.clear()
                task = self.task(source)
                result, _ = self.sync(task, issue_body=str(task.id) if body else "")
                self.assertEqual(result["issues_imported"], 0)
                self.assertEqual(any("nicht importiert: #9." in w for w in result["warnings"]), reported)

    def test_milestone_is_set_only_on_own_issues(self):
        web = "https://forge.example.com"
        for source, address, body, own in (
            (f"{BASE}/team/app", BASE, False, True), ("", BASE, False, True), (f"{web}/team/app", web, False, True),
            (f"{BASE}/team/alter-name", BASE, True, True), (f"{OTHER}/team/app", BASE, False, False),
        ):
            with self.subTest(source=source):
                cache.clear()
                task = self.task(source)
                task.release = ProjectRelease.objects.create(project=task.project, version="1.0.0", title="Eins")
                task.save()
                result, changes = self.sync(task, web=address, issue_body=str(task.id) if body else "")
                self.assertEqual(changes, [{"milestone": 42}] if own else [])
                self.assertEqual(result["milestones_synced"], 1)
                self.assertEqual(any(f"#9 ({task.id})" in w for w in result["warnings"]), not own)

    # Webhook

    def test_event_without_repository_changes_nothing(self):
        task = self.task(f"{BASE}/team/app")
        result = process_forgejo_webhook("pull_request", {"action": "closed", "pull_request": self.pull(str(task.id))})
        task.refresh_from_db()
        self.assertEqual((result["handled"], task.forgejo_pr_merged), (False, False))

    def test_issue_reference_counts_only_in_the_repo_of_the_issue(self):
        pull = {**self.pull("Fixes #9"), "state": "open", "merged": False}
        for source, handled in ((f"{BASE}/team/app", True), ("", True), (f"{OTHER}/team/app", False), (f"{BASE}/team/app-alt", False)):
            with self.subTest(source=source):
                Task.objects.all().delete()
                task = self.task(source, forgejo_pr_number=None, forgejo_pr_url="", status="IN_PROGRESS")
                self.assertEqual(self.event(pull)["handled"], handled)
                task.refresh_from_db()
                self.assertEqual(task.forgejo_pr_url, pull["html_url"] if handled else "")
                self.assertEqual(self.event()["handled"], handled)
                self.assertEqual(Comment.objects.filter(task=task, content__contains="Issue #9").exists(), handled)

    def test_foreign_pull_address_is_not_replaced(self):
        saved = f"{OTHER}/team/app/pulls/5"
        task = self.task(f"{BASE}/team/app", forgejo_pr_url=saved)
        pull = {**self.pull("Fixes #9"), "state": "open", "merged": False}
        self.assertFalse(self.event(pull)["handled"])
        task.refresh_from_db()
        self.assertEqual(task.forgejo_pr_url, saved)
        self.assertTrue(self.event({**pull, "body": str(task.id)})["handled"])
        task.refresh_from_db()
        self.assertEqual(task.forgejo_pr_url, pull["html_url"])

    def test_issue_event_without_repository_needs_the_task_id(self):
        task = self.task("")
        self.assertFalse(self.event(repo="")["handled"])
        self.assertFalse(Comment.objects.filter(task=task).exists())
        self.assertTrue(self.event(repo="", body=str(task.id))["handled"])


class RenamedRepoTests(ForeignNumberCase):
    """Gespeicherte Adressen nach einer Umbenennung: Nur die Weiterleitung von Forgejo belegt, dass es dasselbe Repo ist."""

    WEB = "https://forge.example.com/git"
    # Fall: (gespeicherte Adresse des Repos, Webadresse von Forgejo, Weiterleitungen, eigenes Repo)
    CASES = {
        "gleiches Repo": (f"{BASE}/team/app", BASE, {}, True),
        "umbenannt": (f"{BASE}/team/alt", BASE, {"team/alt": "team/app"}, True),
        "umbenannt, andere Schreibweise": (f"{BASE}/Team/Alt", BASE, {"team/alt": "Team/App"}, True),
        "Repo und Besitzer umbenannt": (f"{BASE}/frueher/alt", BASE, {"frueher/alt": "team/alt", "team/alt": "team/app"}, True),
        "anderer Besitzer": (f"{BASE}/gruppe/app", BASE, {"gruppe/app": "team/app"}, True),
        "Webadresse weicht ab": (f"{WEB}/team/app", WEB, {}, True),
        "Webadresse weicht ab, umbenannt": (f"{WEB}/team/alt", WEB, {"team/alt": "team/app"}, True),
        "anderes Repo": (f"{BASE}/team/anderes", BASE, {}, False),
        "anderes Repo, umbenannt": (f"{BASE}/team/anderes", BASE, {"team/anderes": "team/drittes"}, False),
        "altes Repo gibt es nicht mehr": (f"{BASE}/team/alt", BASE, {}, False),
        "Weiterleitung im Kreis": (f"{BASE}/team/alt", BASE, {"team/alt": "team/b", "team/b": "team/alt"}, False),
        "Weiterleitung zu einem anderen Server": (f"{BASE}/team/alt", BASE, {"team/alt": f"{OTHER}/api/v1/repos/team/app"}, False),
        "anderer Server": (f"{OTHER}/team/app", BASE, {}, False),
        "anderer Server, hier umbenannt": (f"{OTHER}/team/alt", BASE, {"team/alt": "team/app"}, False),
        "unbekannte Webadresse": (f"{WEB}/team/alt", BASE, {"team/alt": "team/app"}, False),
    }

    def forgejo(self, web, moved, status=200):
        def get(url, **kwargs):
            assert url.startswith(f"{BASE}/api/v1/repos/"), url
            name, _, rest = re.fullmatch(r"([^/]+/[^/]+)(/(.*))?", url.removeprefix(f"{BASE}/api/v1/repos/")).groups()
            if target := moved.get(name.lower()):
                response = answer({}, 301)
                response.headers = {"Location": target if "://" in target else f"/api/v1/repos/{target}"}
                return response
            if name.lower() == "team/anderes":
                return answer({"html_url": f"{web}/team/anderes"})
            if name.lower() != "team/app":
                return answer({}, 404 if status == 200 else status)
            return answer({
                None: {"html_url": f"{web}/team/app"}, "pulls/5": self.pull(web=web),
                "issues/9": {"number": 9, "title": "Issue", "body": "", "state": "open", "html_url": f"{web}/team/app/issues/9"},
            }[rest])

        return patch("requests.get", side_effect=get)

    def check_cases(self, check):
        for server in ("", "forgejo"):
            for name, (source, web, moved, own) in self.CASES.items():
                cache.clear()
                Task.objects.all().delete()
                with self.subTest(name, server=server), override_settings(GIT_SERVER=server), self.forgejo(web, moved):
                    check(source, web, own)

    def test_issue_is_closed_only_in_the_own_repo(self):
        def check(source, web, own):
            with patch("requests.patch", return_value=answer({})) as change:
                git_server().close_task_issue(self.task(source))
            self.assertEqual(change.called, own)

        self.check_cases(check)

    def test_pull_is_read_only_from_the_own_repo(self):
        def check(source, web, own):
            task = self.task(source)
            if own:
                self.assertTrue(git_server().get_pull(task)["merged"])
            else:
                with self.assertRaisesMessage(GitServerError, f"Task-ID {task.id} in seine Beschreibung eintragen"):
                    git_server().get_pull(task)

        self.check_cases(check)

    def test_issue_event_counts_only_in_the_own_repo(self):
        def check(source, web, own):
            task = self.task(source)
            self.assertEqual(self.send(None, f"{web}/team/app")["handled"], own)
            self.assertEqual(Comment.objects.filter(task=task).exists(), own)

        self.check_cases(check)

    def test_pull_event_counts_only_in_the_own_repo(self):
        def check(source, web, own):
            if web != BASE:
                return  # Solche Ereignisse zu Pull-Requests nimmt KIKokon nicht an.
            # Der Task ist über sein Issue schon zugeordnet, es geht um die Adresse des Pull-Requests.
            task = self.task(source, forgejo_issue_url=f"{BASE}/team/app/issues/9")
            pull = {**self.pull("Fixes #9"), "state": "open", "merged": False}
            self.assertEqual(self.send(pull, f"{BASE}/team/app")["handled"], own)
            task.refresh_from_db()
            self.assertEqual(task.forgejo_pr_url, pull["html_url"] if own else f"{source}/pulls/5")

        self.check_cases(check)

    def test_event_of_another_repo_does_not_reach_the_renamed_one(self):
        task = self.task(f"{BASE}/team/alt")
        with self.forgejo(BASE, {"team/alt": "team/app"}) as get:
            for repo in (f"{BASE}/team/anderes", f"{OTHER}/team/app"):
                self.assertFalse(self.send(None, repo)["handled"])
        self.assertFalse(Comment.objects.filter(task=task).exists())
        self.assertLessEqual(get.call_count, 1)

    def test_answer_is_kept_for_a_while(self):
        task = self.task(f"{BASE}/team/alt")
        with self.forgejo(BASE, {"team/alt": "team/app"}) as get:
            git_server().get_pull(task)
            first = get.call_count
            git_server().get_pull(task)
        self.assertEqual(get.call_count, first + 1)

    def test_failed_query_names_the_reason_and_is_not_kept(self):
        task = self.task(f"{BASE}/team/alt")
        with self.forgejo(BASE, {}, status=502), self.assertRaisesMessage(GitServerError, "HTTP 502"):
            git_server().get_pull(task)
        with self.forgejo(BASE, {"team/alt": "team/app"}):
            self.assertTrue(git_server().get_pull(task)["merged"])


class MilestoneTests(ForeignNumberCase):
    """Nach GitHub und zurück steht am Release eine GitHub-Nummer. Als Forgejo-ID gehört sie zu einem fremden Milestone."""

    def sync(self, milestones, stored=4, *, version="1.0.0", draft="", failing=None, page_size=50):
        """Rückgabe: (gespeicherte ID, geänderte Milestones, angelegte Titel, Milestone am Issue)."""
        task = self.task(f"{BASE}/team/app")
        release = ProjectRelease.objects.create(
            project=task.project, version=version, draft_version=draft, title="Eins", status="DEPLOYED_PROD", forgejo_milestone_id=stored,
        )
        Task.objects.filter(pk=task.pk).update(release=release)
        api = f"{BASE}/api/v1/repos/team/app/milestones"
        entries = [{"id": key, "title": title} for key, title in milestones.items()]

        def get(url, params=None, **kwargs):
            if failing is not None and url.split("?")[0] == f"{api}{failing}":
                return answer({}, 502)
            if url.startswith(f"{api}/"):
                found = next((entry for entry in entries if url == f"{api}/{entry['id']}"), None)
                return answer(found or {}, 200 if found else 404)
            start = ((params or {}).get("page", 1) - 1) * page_size
            return answer(entries[start:start + page_size])

        with patch("requests.get", side_effect=get), patch("requests.patch", return_value=answer({})) as change, \
                patch("requests.post", return_value=answer({"id": 42}, 201)) as create:
            self.changed = lambda: [
                (int(c.args[0].rsplit("/", 1)[1]), c.kwargs["json"]) for c in change.call_args_list if c.args[0].startswith(api)
            ]
            self.created = lambda: [c.kwargs["json"]["title"] for c in create.call_args_list]
            git_server().sync_milestone(release, close_if_prod=True)
        release.refresh_from_db()
        on_issue, = [c.kwargs["json"]["milestone"] for c in change.call_args_list if c.args[0].endswith("/issues/9")]
        self.assertEqual(on_issue, release.forgejo_milestone_id)
        return release.forgejo_milestone_id

    def test_only_the_milestone_of_the_release_is_used_and_closed(self):
        closed = {"state": "closed"}
        for name, milestones, options, used, changed, created in (
            ("eigener", {4: "1.0.0"}, {}, 4, [(4, closed)], []),
            ("fremder, eigener vorhanden", {4: "fremd", 7: "1.0.0"}, {}, 7, [(7, closed)], []),
            ("fremder, eigener fehlt", {4: "fremd"}, {}, 42, [(42, closed)], ["1.0.0"]),
            ("gibt es nicht, eigener vorhanden", {7: "1.0.0"}, {}, 7, [(7, closed)], []),
            ("gibt es nicht, eigener fehlt", {}, {}, 42, [(42, closed)], ["1.0.0"]),
            ("noch keine Nummer", {7: "1.0.0"}, {"stored": None}, 7, [(7, closed)], []),
            ("Entwurf mit neuer Version", {4: "DRAFT-1"}, {"draft": "DRAFT-1"}, 4, [(4, {"title": "1.0.0"}), (4, closed)], []),
            ("Entwurf, Version schon vergeben", {4: "DRAFT-1", 7: "1.0.0"}, {"draft": "DRAFT-1"}, 7, [(7, closed)], []),
            ("Entwurf, Nummer fremd", {4: "fremd"}, {"draft": "DRAFT-1"}, 42, [(42, closed)], ["1.0.0"]),
            ("Release umbenannt", {4: "1.0.0"}, {"version": "1.1.0"}, 42, [(42, closed)], ["1.1.0"]),
            ("kurze Seite", {4: "fremd", 7: "1.0.0"}, {"page_size": 1}, 7, [(7, closed)], []),
            ("auf der zweiten Seite", {**{100 + n: f"0.{n}" for n in range(50)}, 7: "1.0.0"}, {}, 7, [(7, closed)], []),
        ):
            with self.subTest(name):
                self.assertEqual(self.sync(milestones, **options), used)
                self.assertEqual((self.changed(), self.created()), (changed, created))

    def test_failed_query_neither_creates_nor_changes_a_milestone(self):
        for failing in ("/4", ""):
            with self.subTest(failing=failing), self.assertRaisesMessage(GitServerError, "HTTP 502"):
                self.sync({4: "fremd"}, failing=failing)
