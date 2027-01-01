"""TW-776: Dateien lesen und schreiben mit Forgejo und GitHub. Jede andere Anfrage lässt den Test scheitern."""
import base64
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, TestCase, override_settings

from apps.ai_assistant import design_template_context, inventory_context
from apps.ai_assistant.dummy_context import _fetch_dummy_pr_files
from apps.git_server import GitServerError, git_server
from apps.git_server.tests_github import API, FORGEJO_TOKEN, REPO, TOKEN, answer, configured
from apps.git_server.tests_github_release import UnlockedCase
from apps.git_server.tests_github_work import MERGED, OTHER, PULLS, SHA, GitHub, pull
from apps.projects import code_map, roadmap, roadmap_draft, services_apex, services_rollback

FORGEJO_REPO = "https://git.example.org/team/app.git"
HUB, LAB = "/repos/team/app", "/api/v1/repos/team/app"
SECRET = "geheimer Inhalt"


def forgejo():
    return override_settings(GIT_SERVER="", FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN=FORGEJO_TOKEN)


def text(content, kind="application/vnd.github.raw+json; charset=utf-8", status=200):
    data = content.encode()
    response = answer(status, None, **{"Content-Type": kind})
    response.encoding, response.text = "utf-8", content
    response.iter_content = Mock(side_effect=lambda chunk_size: iter([data[i:i + 4] for i in range(0, len(data), 4)]))
    return response


def blob(path, sha=SHA, size=3):
    return {"path": path, "type": "blob", "size": size, "sha": sha}


def tree(*entries, truncated=False, **values):
    return answer(200, {"sha": OTHER, "tree": [*entries, {"path": "docs", "type": "tree"}], "truncated": truncated, **values})


def head(sha=SHA):
    response = answer(200)
    response.text = sha
    return response


class Server(GitHub):
    """Wie `GitHub`, aber auch für Forgejo. Das Token des einen Servers geht nie an den anderen."""

    def __call__(self, method, url, **options):
        if url.startswith(API):
            return super().__call__(method, url, **options)
        assert url.startswith("https://git.example.org/"), url
        assert options["headers"].get("Authorization") in (None, f"token {FORGEJO_TOKEN}")
        assert TOKEN not in str(options)
        self.headers = options["headers"]
        key = f"{method.upper()} {url.removeprefix('https://git.example.org')}"
        self.calls.append((key, options.get("json"), options.get("params")))
        given = self.routes[key]
        return given.pop(0) if len(given) > 1 else given[0]


class Case(SimpleTestCase):
    def on(self, routes):
        server = Server(routes)
        change = patch("requests.sessions.Session.request", side_effect=server)
        change.start()
        self.addCleanup(change.stop)
        return server


class ReadFileTests(Case):
    SERVERS = (("GitHub", configured, REPO, f"GET {HUB}/contents/"), ("Forgejo", forgejo, FORGEJO_REPO, f"GET {LAB}/raw/"))

    def test_text_and_special_characters_in_the_path(self):
        for name, settings, url, route in self.SERVERS:
            with self.subTest(name), settings():
                server = self.on({f"{route}docs/Gr%C3%B6%C3%9Fe%20%23%3F%25.md": text("Größe")})
                self.assertEqual(git_server().read_file(url, "docs/Größe #?%.md", "main", max_bytes=100), "Größe")
                self.assertEqual(server.calls[0][2], {"ref": "main"})

    def test_missing_file(self):
        for name, settings, url, route in self.SERVERS:
            with self.subTest(name), settings():
                self.on({f"{route}weg.md": text(SECRET, status=404)})
                with self.assertRaisesRegex(GitServerError, "nicht (gefunden|lesbar)") as raised:
                    git_server().read_file(url, "weg.md", max_bytes=100)
                self.assert_harmless(raised.exception)

    def test_large_file_stops_the_download(self):
        for name, settings, url, route in self.SERVERS:
            with self.subTest(name), settings():
                response = text(SECRET * 9)
                self.on({f"{route}a.md": response})
                with self.assertRaisesRegex(GitServerError, "Größengrenze von 10 Bytes") as raised:
                    git_server().read_file(url, "a.md", max_bytes=10)
                self.assert_harmless(raised.exception)
                response.close.assert_called()

    def test_path_outside_the_repo_is_never_requested(self):
        for name, settings, url, _ in self.SERVERS:
            with settings():
                server = self.on({})
                for path in ("../x", "a/../../x", "/etc/x", "a//b", "./a", "a\\..\\b", "a\nb", ""):
                    with self.subTest(name, path=path), self.assertRaisesRegex(GitServerError, "nicht erlaubt"):
                        git_server().read_file(url, path, max_bytes=100)
                self.assertEqual(server.calls, [])

    def test_other_server_is_never_requested(self):
        for name, settings, _, _ in self.SERVERS:
            with settings():
                server = self.on({})
                for url in ("https://evil.example.com/team/app", f"https://po:{TOKEN}@example.org/team/app", ""):
                    for call in (lambda: git_server().read_file(url, "a.md", max_bytes=9), lambda: git_server().list_files(url)):
                        with self.subTest(name, url=url), self.assertRaises(GitServerError) as raised:
                            call()
                        self.assert_harmless(raised.exception)
                self.assertEqual(server.calls, [])

    @configured()
    def test_folder_is_not_a_file(self):
        self.on({f"GET {HUB}/contents/docs": text(SECRET, "application/json; charset=utf-8")})
        with self.assertRaisesRegex(GitServerError, "keine Datei"):
            git_server().read_file(REPO, "docs", max_bytes=100)

    def test_public_forgejo_repo_is_readable_without_token(self):
        for setting in ("", "forgejo"):
            server = self.on({f"GET {LAB}/raw/a.md": text("x")})
            with self.subTest(setting=setting), override_settings(
                GIT_SERVER=setting, FORGEJO_BASE_URL="https://git.example.org", FORGEJO_API_TOKEN="",
            ):
                self.assertEqual(git_server().read_file(FORGEJO_REPO, "a.md", max_bytes=9), "x")
                self.assertNotIn("Authorization", server.headers)

    @configured()
    def test_refused_answer_is_closed(self):
        for status in (401, 403, 404, 503):
            given = answer(status)
            self.on({f"GET {HUB}/contents/a.md": given})
            with self.subTest(status=status), self.assertRaises(GitServerError):
                git_server().read_file(REPO, "a.md", max_bytes=9)
            given.close.assert_called()

    def assert_harmless(self, error):
        for value in (SECRET, TOKEN, FORGEJO_TOKEN):
            self.assertNotIn(value, str(error))


class ListFilesTests(Case):
    @configured()
    def test_github_uses_the_default_branch(self):
        self.on({
            f"GET {HUB}": answer(200, {"default_branch": "develop"}), f"GET {HUB}/commits/develop": head(),
            f"GET {HUB}/git/trees/{SHA}": tree(blob("a.py")),
        })
        self.assertEqual(git_server().list_files(REPO), {
            "ref": "develop", "sha": SHA, "files": [{"path": "a.py", "size": 3}], "truncated": False,
        })

    @configured()
    def test_github_marks_a_shortened_list(self):
        for limit, values in ((1, {}), (5, {"truncated": True})):
            with self.subTest(limit=limit):
                self.on({f"GET {HUB}/git/trees/{SHA}": tree(blob("a"), blob("b"), **values)})
                self.assertTrue(git_server().list_files(REPO, SHA, limit=limit)["truncated"])

    @forgejo()
    def test_forgejo_reads_all_pages(self):
        server = self.on({f"GET {LAB}/git/trees/main": [tree(blob("a"), truncated=True), tree(blob("b"))]})
        found = git_server().list_files(FORGEJO_REPO, "main")
        self.assertEqual(([item["path"] for item in found["files"]], found["truncated"]), (["a", "b"], False))
        self.assertEqual([call[2]["page"] for call in server.calls], [1, 2])

    @forgejo()
    def test_forgejo_marks_a_shortened_list(self):
        self.on({f"GET {LAB}/git/trees/main": tree(blob("a"), truncated=True)})
        self.assertTrue(git_server().list_files(FORGEJO_REPO, "main", limit=2)["truncated"])


    @forgejo()
    def test_forgejo_starts_no_further_page_after_the_time_budget(self):
        server = self.on({f"GET {LAB}/git/trees/main": tree(blob("a"), truncated=True)})
        with patch("apps.git_server.forgejo.files.time.monotonic", side_effect=[0, 10, 61]):
            result = git_server().list_files(FORGEJO_REPO, "main", limit=5000)
        self.assertEqual((len(server.calls), result["truncated"]), (2, True))

    def test_branch_names_stay_inside_the_path(self):
        name, sent = "a/../b?x#y", []

        def record(method, url, **options):
            sent.append(url)
            return answer(404)

        with patch("requests.sessions.Session.request", side_effect=record):
            for settings, repo in ((forgejo(), FORGEJO_REPO), (configured(), REPO)):
                with settings, self.assertRaises(GitServerError):
                    git_server().list_files(repo, name, limit=5)
            with configured(), self.assertRaises(GitServerError):
                git_server().list_files(REPO, "b?x#y", limit=5)
        self.assertEqual(sent, [
            "https://git.example.org/api/v1/repos/team/app/git/trees/a%2F..%2Fb%3Fx%23y", f"{API}{HUB}/commits/b%3Fx%23y",
        ])

    @configured()
    def test_missing_mark_for_completeness_counts_as_shortened(self):
        given = tree(blob("a"))
        del given.json.return_value["truncated"]
        self.on({f"GET {HUB}/git/trees/{SHA}": given})
        self.assertTrue(git_server().list_files(REPO, SHA)["truncated"])


class ChangeTests(Case):
    @configured()
    def test_github_compares_whole_file_lists(self):
        self.on({
            f"GET {HUB}/git/trees/{SHA}": tree(blob("gleich"), blob("alt"), blob("weg")),
            f"GET {HUB}/git/trees/{OTHER}": tree(blob("gleich"), blob("alt", MERGED), blob("neu")),
        })
        self.assertEqual({item["path"]: item["status"] for item in git_server().changed_files(REPO, SHA, OTHER)},
                         {"alt": "modified", "weg": "removed", "neu": "added"})

    @configured()
    def test_github_never_compares_a_shortened_list(self):
        self.on({f"GET {HUB}/git/trees/{SHA}": tree(), f"GET {HUB}/git/trees/{OTHER}": tree(truncated=True)})
        with self.assertRaisesRegex(GitServerError, "zu viele Dateien"):
            git_server().changed_files(REPO, SHA, OTHER)

    @configured()
    def test_github_commit_keeps_all_other_files(self):
        server = self.on({
            f"GET {HUB}/branches/main": answer(200, {"name": "main", "commit": {"sha": SHA}}),
            f"GET {HUB}/git/commits/{SHA}": answer(200, {"tree": {"sha": OTHER}}),
            f"GET {HUB}/git/trees/{SHA}": tree({**blob("start.sh"), "mode": "100755"}, {**blob("link"), "mode": "120000"}),
            f"POST {HUB}/git/trees": answer(201, {"sha": "t"}), f"POST {HUB}/git/commits": answer(201, {"sha": MERGED}),
            f"POST {HUB}/git/refs": answer(201, {}),
        })
        git_server().commit_files(REPO, "main", "entwurf", "docs: x", {"docs/a.md": "ä", "start.sh": "b", "link": "c"})
        tree_body, commit, ref = server.sent("POST")
        self.assertEqual((tree_body["base_tree"], tree_body["tree"][0]["content"]), (OTHER, "ä"))
        self.assertEqual([item["mode"] for item in tree_body["tree"]], ["100644", "100755", "100644"])
        self.assertEqual((commit["parents"], commit["tree"]), ([SHA], "t"))
        self.assertEqual(ref, {"ref": "refs/heads/entwurf", "sha": MERGED})

    @configured()
    def test_github_commit_rejects_paths_outside_the_repo(self):
        server = self.on({f"GET {HUB}/branches/main": answer(200, {"name": "main", "commit": {"sha": SHA}})})
        with self.assertRaises(GitServerError):
            git_server().commit_files(REPO, "main", "entwurf", "docs: x", {"../a.md": "ä"})
        self.assertEqual(server.sent("POST"), [])

    @forgejo()
    def test_forgejo_commit_stops_when_a_file_is_unreadable(self):
        server = self.on({f"GET {LAB}/contents/a.md": answer(503)})
        with self.assertRaisesRegex(GitServerError, "503"):
            git_server().commit_files(FORGEJO_REPO, "main", "entwurf", "docs: x", {"a.md": "ä"})
        self.assertEqual(server.sent("POST"), [])

    @forgejo()
    def test_forgejo_comparison_without_file_list_is_an_error(self):
        self.on({f"GET {LAB}/compare/{SHA}...{OTHER}": [answer(200, {"commits": []}), answer(200, {"files": []})]})
        with self.assertRaisesRegex(GitServerError, "keine Dateiliste"):
            git_server().changed_files(FORGEJO_REPO, SHA, OTHER)
        self.assertEqual(git_server().changed_files(FORGEJO_REPO, SHA, OTHER), [])

    @forgejo()
    def test_forgejo_commit_updates_only_known_files(self):
        server = self.on({
            f"GET {LAB}/contents/a.md": answer(200, {"sha": "alt"}), f"GET {LAB}/contents/b.md": answer(404),
            f"POST {LAB}/contents": answer(201, {}),
        })
        git_server().commit_files(FORGEJO_REPO, "main", "entwurf", "docs: x", {"a.md": "ä", "b.md": "b"})
        body = server.sent("POST")[0]
        self.assertEqual([(f["operation"], f.get("sha")) for f in body["files"]], [("update", "alt"), ("create", None)])
        self.assertEqual(base64.b64decode(body["files"][0]["content"]).decode(), "ä")

    @forgejo()
    def test_forgejo_check_state_of_a_commit(self):
        for body, state in (
            ({"state": "", "statuses": []}, "none"), ({"state": "success", "statuses": [{}]}, "success"),
            ({"state": "error", "statuses": [{}]}, "failure"), ({"state": "warning", "statuses": [{}]}, "pending"),
        ):
            with self.subTest(state=state):
                self.on({f"GET {LAB}/commits/{SHA}/status": answer(200, body)})
                self.assertEqual(git_server().get_repo_check_state(FORGEJO_REPO, SHA), state)


class CallerTests(UnlockedCase):
    """Die Funktionen erhalten ihre Dateien auch mit GitHub."""

    def files(self, *paths, ref="main"):
        return {
            f"GET {HUB}": answer(200, {"default_branch": "main"}), f"GET {HUB}/commits/{ref}": head(),
            f"GET {HUB}/git/trees/{SHA}": tree(*(blob(path) for path in paths)),
        }

    def test_code_map(self):
        self.on(self.files("backend/a.py"))
        result = code_map._scan_via_git_server(REPO, max_files=50)
        self.assertEqual((result["source"], result["base_branch"], result["commit_sha"]), ("github", "main", SHA))
        self.assertEqual(result["files"], [{"path": "backend/a.py", "size": 3}])
        self.assertIn("GitHub", result["message"])

    def test_code_map_names_the_reason(self):
        self.on({f"GET {HUB}": answer(404)})
        self.assertIn("nicht gefunden", code_map._scan_via_git_server(REPO, max_files=50)["message"])

    def test_design_template(self):
        self.on({**self.files("docs/README.md", "src/x.md"), f"GET {HUB}/contents/docs/README.md": text("Regeln")})
        self.assertEqual(design_template_context._read_repo_files(REPO, "docs", SHA), ([("docs/README.md", "Regeln", False)], ""))

    def test_design_template_names_the_reason_when_nothing_is_readable(self):
        self.on({**self.files("docs/README.md"), f"GET {HUB}/contents/docs/README.md": answer(503)})
        self.assertIn("503", design_template_context._read_repo_files(REPO, "docs", SHA)[1])

    def test_inventory(self):
        self.on({**self.files("INVENTAR.md"), f"GET {HUB}/contents/INVENTAR.md": text("Geräte")})
        self.assertEqual(inventory_context.fetch_raw(REPO, "INVENTAR.md"), "Geräte")
        self.assertEqual(inventory_context.repo_tree(REPO), ("main", ["INVENTAR.md"]))

    def test_files_of_the_dummy_pull(self):
        self.on({f"GET {PULLS}/7/files": answer(200, [{"filename": "a.ts", "status": "added", "patch": SECRET}])})
        self.assertEqual(_fetch_dummy_pr_files(self.task, 7), ["a.ts (added)"])

    def test_migrations_before_a_rollback(self):
        path = "backend/apps/x/migrations/0002_y.py"
        self.on({
            f"GET {HUB}/git/trees/{SHA}": tree(), f"GET {HUB}/git/trees/{OTHER}": tree(blob(path), blob("a.py")),
            f"GET {HUB}/contents/{path}": [text("migrations.RemoveField("), answer(503)],
        })
        for _ in range(2):
            found = services_rollback._migrations_between(self.project, SHA, OTHER)
            self.assertEqual([(item["path"], item["level"]) for item in found], [(path, "WARN")])
        self.assertIn("nicht lesbar", found[0]["notes"][0])

    def test_changed_migration_is_read_from_the_newer_state(self):
        path = "backend/apps/x/migrations/0002_y.py"
        server = self.on({
            f"GET {HUB}/git/trees/{SHA}": tree(blob(path)), f"GET {HUB}/git/trees/{OTHER}": tree(blob(path, MERGED)),
            f"GET {HUB}/contents/{path}": text("migrations.RemoveField("),
        })
        self.assertEqual([item["path"] for item in services_rollback._migrations_between(self.project, SHA, OTHER)], [path])
        self.assertEqual(server.calls[-1][2], {"ref": OTHER})

    def test_rollback_check_ends_when_the_server_stops_answering(self):
        paths = [f"backend/apps/x/migrations/000{number}_y.py" for number in (2, 3)]
        routes = {f"GET {HUB}/git/trees/{SHA}": tree(), f"GET {HUB}/git/trees/{OTHER}": tree(*(blob(path) for path in paths))}
        broken = text("x")
        broken.iter_content = Mock(side_effect=requests.ConnectionError("weg"))
        for given in (requests.ReadTimeout("weg"), broken):
            server = self.on({**routes, f"GET {HUB}/contents/{paths[0]}": given})
            with self.assertRaisesRegex(services_rollback.RollbackError, "ließen sich nicht lesen") as raised:
                services_rollback._migrations_between(self.project, SHA, OTHER)
            self.assertEqual((raised.exception.status, len(server.calls)), (502, 3))

    def test_rollback_check_has_a_time_budget(self):
        path = "backend/apps/x/migrations/0002_y.py"
        self.on({f"GET {HUB}/git/trees/{SHA}": tree(), f"GET {HUB}/git/trees/{OTHER}": tree(blob(path))})
        with patch.object(services_rollback.time, "monotonic", side_effect=[0, 61]), \
                self.assertRaisesRegex(services_rollback.RollbackError, "dauert zu lange"):
            services_rollback._migrations_between(self.project, SHA, OTHER)

    def test_apex_export_keeps_the_pull_request_or_the_reason(self):
        for given, key, value in ((answer(201, pull(9)), "pr_url", f"{REPO}/pull/9"), (answer(503), "pr_error", "GitHub meldet HTTP 503.")):
            self.on({f"POST {PULLS}": given})
            job = Mock(result={"branch": "apex/export", "files": []}, message="Fertig.")
            with self.subTest(key=key), patch.object(services_apex, "repo_of", return_value=(REPO, "")):
                services_apex.create_export_pr(job)
                self.assertEqual(job.result[key], value)
                self.assertIn(value, job.message)
                job.save.assert_called_once()

    def test_rollback_stops_when_the_states_cannot_be_compared(self):
        self.on({f"GET {HUB}/git/trees/{SHA}": answer(503)})
        with self.assertRaisesRegex(services_rollback.RollbackError, "ließen sich nicht vergleichen"):
            services_rollback._migrations_between(self.project, SHA, OTHER)

    def test_apex_deploy_waits_for_a_readable_check_state(self):
        """Bis TW-672 liefert GitHub keinen Prüfstatus. Ein ungeprüfter Stand wird nicht eingespielt."""
        self.on({f"GET {HUB}/branches/main": answer(200, {"name": "main", "commit": {"sha": SHA}})})
        with patch.object(services_apex, "repo_of", return_value=(REPO, "")), self.assertRaises(services_apex.ApexJobError):
            services_apex.green_main_commit(Mock())

    def test_apex_finds_the_task_of_a_merge(self):
        merged = pull(state="closed", merged_at="2026-12-30T11:00:00Z", merge_commit_sha=MERGED, title=f"[{self.task.task_key}] x")
        self.on({f"GET {PULLS}": answer(200, [merged])})
        with patch.object(services_apex, "repo_of", return_value=(REPO, "")):
            self.assertEqual(services_apex.tasks_for_commit(Mock(), MERGED), [self.task])
            self.assertEqual(services_apex.tasks_for_commit(Mock(), OTHER), [])
            self.on({f"GET {PULLS}": answer(200, [{**merged, "merged_at": None}])})
            self.assertEqual(services_apex.tasks_for_commit(Mock(), SHA), [])

    def test_apex_deploys_only_a_state_without_red_checks(self):
        main = answer(200, {"name": "main", "commit": {"id": SHA}})
        with forgejo(), patch.object(services_apex, "repo_of", return_value=(FORGEJO_REPO, "")):
            for body, reason in (
                ({"statuses": []}, ""), ({"state": "success", "statuses": [{}]}, ""),
                ({"state": "failure", "statuses": [{}]}, "ist rot"), ({"state": "pending", "statuses": [{}]}, "noch nicht fertig"),
            ):
                with self.subTest(reason=reason or "grün"), patch("requests.sessions.Session.request", side_effect=[main, answer(200, body)]):
                    if reason:
                        with self.assertRaisesRegex(services_apex.ApexJobError, reason):
                            services_apex.green_main_commit(Mock())
                    else:
                        self.assertEqual(services_apex.green_main_commit(Mock()), SHA)

    def test_roadmap_draft_needs_a_repo_of_this_server(self):
        self.on({})
        with patch.object(roadmap_draft, "resolve_repo", return_value=(FORGEJO_REPO, "")):
            with self.assertRaises(roadmap.RoadmapError) as raised:
                roadmap_draft._repo_url(self.project)
        self.assertEqual(raised.exception.status, 409)


class RoadmapHostTests(TestCase):
    def test_own_github_host_is_internal(self):
        for url, hosts in (("https://api.team.example.org", {"api.team.example.org", "team.example.org"}), ("", set())):
            with self.subTest(url=url), override_settings(GITHUB_API_BASE_URL=url):
                self.assertEqual(set(roadmap._own_github_hosts()), hosts)
