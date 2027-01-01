"""TW-670: GitHub als Git-Server. Anmeldung, erlaubte Ziele und Repo verbinden."""
import json
import secrets
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.git_server import GitServerError, GitServerUnsupported, git_server
from apps.git_server.config import git_server_config
from apps.projects.models import Project
from apps.projects.models_applications import Application
from apps.tasks.models import Task

API = "https://api.example.org"
WEB = "https://example.org"
REPO = f"{WEB}/team/app"
TOKEN = secrets.token_hex(16)
FORGEJO_TOKEN = secrets.token_hex(16)


def configured(**values):
    return override_settings(**{
        "GIT_SERVER": "github", "GITHUB_API_BASE_URL": API, "GITHUB_API_TOKEN": TOKEN,
        "FORGEJO_BASE_URL": "https://git.example.org", "FORGEJO_API_TOKEN": FORGEJO_TOKEN, **values,
    })


def answer(status=200, body=None, **headers):
    return Mock(status_code=status, text=f"Rohtext {TOKEN}", headers=headers, json=Mock(return_value=body))


def repo(**values):
    return answer(200, {"full_name": "team/app", "archived": False, "permissions": {"push": True}, **values})


def on_network(*answers):
    return patch("requests.sessions.Session.request", side_effect=answers)


class GitHubSettingTests(SimpleTestCase):
    def test_wrong_address_is_a_configuration_error(self):
        for url in ("http://api.example.org", "api.example.org", "https://", f"https://po:{TOKEN}@api.example.org",
                    "https://api.example.org/?x=1", "https://api.example.org:99999", f"{API}?", f"{API}#",
                    "https://api.example .org", "https://api.example.org\\x"):
            with self.subTest(url=url), configured(GITHUB_API_BASE_URL=url):
                error = git_server_config().error
                self.assertIn("keine gültige https-Adresse", error)
                self.assertNotIn(TOKEN, error)

    def test_repos_can_be_connected_but_other_functions_stay_locked(self):
        """Bis TW-672 fehlt der Prüfstatus. Ohne Sperre bliebe ein Lauf nach dem Pull-Request hängen."""
        with configured():
            config = git_server_config()
            self.assertEqual(config.error, "")
            self.assertIn("bisher nur Repos verbinden", config.blocking_error)
            with self.assertRaisesRegex(GitServerUnsupported, "GitHub"):
                git_server().get_check_state(None, "a" * 40)

    def test_code_names_no_host(self):
        for path in Path(__file__).parent.rglob("*.py"):
            self.assertNotIn("github" + ".com", path.read_text(encoding="utf-8").lower(), path.name)

    def test_unknown_names_and_restart_are_not_offered(self):
        with configured():
            self.assertFalse(git_server().can_restart_checks(REPO))
            with self.assertRaises(AttributeError):
                git_server().gibt_es_nicht

    def test_unusable_token_is_explained_without_a_request(self):
        for token in ("abc\u2019def", "abc\ndef", "abc def"):
            with self.subTest(token=token), configured(GITHUB_API_TOKEN=token), on_network() as request:
                with self.assertRaisesRegex(GitServerError, "GITHUB_API_TOKEN enthält ungültige Zeichen"):
                    git_server().check_repo(REPO)
                request.assert_not_called()

    def test_creating_a_repository_is_not_supported(self):
        with configured(), on_network() as request, self.assertRaisesRegex(GitServerUnsupported, "nicht unterstützt"):
            git_server().create_repo("team", "neu")
        request.assert_not_called()


class GitHubAddressTests(SimpleTestCase):
    def test_web_address_follows_from_the_api_address(self):
        for api, web in (
            (API, WEB), ("https://api.team.example.org/", "https://team.example.org"),
            ("https://code.example.org/api/v3", "https://code.example.org"),
            ("https://code.example.org:8443/api/v3", "https://code.example.org:8443"),
            ("https://api.code.example.org/api/v3", "https://api.code.example.org"), ("https://API.Example.org", WEB),
        ):
            with self.subTest(api=api), configured(GITHUB_API_BASE_URL=api):
                for suffix in ("", "/", ".git"):
                    self.assertEqual(git_server().parse_repo(f"{web}/team/app{suffix}"), (web, "team", "app"))

    def test_host_is_compared_regardless_of_case(self):
        with configured():
            self.assertEqual(git_server().parse_repo("https://Example.ORG/team/app"), (WEB, "team", "app"))

    def test_hosts_allowed_elsewhere_are_refused_too(self):
        with configured(DEPLOY_ALLOWED_HOSTS=["deploy.example.org"]), on_network() as request:
            with self.assertRaises(GitServerError):
                git_server().check_repo("https://deploy.example.org/team/app")
        request.assert_not_called()

    def test_foreign_or_unusable_address_is_refused_without_a_request(self):
        for url in ("", "https://git.example.org/team/app", f"{API}/team/app", "http://example.org/team/app", f"{WEB}/team",
                    f"{WEB}/team/app/tree/main", f"{WEB}/team/..", f"{REPO}?x=1", f"{REPO}#x", "git@example.org:team/app.git",
                    f"https://po:{TOKEN}@example.org/team/app", "https://example.org.fremd.example/team/app", f"{WEB}/te%2Fam/app"):
            with self.subTest(url=url), configured(), on_network() as request:
                with self.assertRaisesRegex(GitServerError, "passt nicht zum eingestellten Git-Server") as caught:
                    git_server().check_repo(url)
                request.assert_not_called()
                self.assertNotIn(TOKEN, str(caught.exception))


class GitHubConnectionTests(SimpleTestCase):
    def check(self, *answers):
        with configured(), on_network(*answers) as request:
            git_server().check_repo(f"{REPO}.git")
        return request

    def error(self, *answers):
        with self.assertRaises(GitServerError) as caught:
            self.check(*answers)
        self.assertNotIn(TOKEN, str(caught.exception))
        return str(caught.exception)

    def test_request_goes_only_to_the_api_with_the_github_token(self):
        call = self.check(repo()).call_args
        method, url = call.kwargs.get("method") or call.args[0], call.kwargs.get("url") or call.args[1]
        self.assertEqual((method.upper(), url), ("GET", f"{API}/repos/team/app"))
        self.assertEqual(call.kwargs["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(call.kwargs["headers"]["X-GitHub-Api-Version"], "2022-11-28")
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertNotIn(FORGEJO_TOKEN, str(call))

    def test_refusals_are_explained(self):
        for given, text in (
            (answer(401), "Token abgelaufen oder ohne Recht"),
            (answer(403), "Token abgelaufen oder ohne Recht"),
            (answer(403, **{"X-Accepted-GitHub-Permissions": "contents=write"}), "contents=write"),
            (answer(404), "Repo nicht gefunden oder Token ohne Zugriff"),
            (answer(429), "Abfragelimit"),
            (answer(403, **{"X-RateLimit-Remaining": "0"}), "Abfragelimit"),
            (answer(403, **{"Retry-After": "60"}), "Abfragelimit"),
            (answer(301), "umbenannt"),
            (answer(500), "HTTP 500"),
            (answer(200, ["x"]), "Ungültige Antwort"),
            (requests.ConnectionError(f"Fehler {TOKEN}"), "nicht erreichbar"),
            (requests.Timeout(), "nicht erreichbar"),
            (repo(permissions={"pull": True, "push": False}), "Schreibrecht"),
            (repo(permissions=None), "Schreibrecht"), (repo(permissions=["push"]), "Schreibrecht"),
            (repo(archived=True), "archiviert"),
        ):
            with self.subTest(text=text):
                self.assertIn(text, self.error(given))

    def test_permission_hint_shows_no_free_text(self):
        hint = self.error(answer(403, **{"X-Accepted-GitHub-Permissions": f"<b>{TOKEN}</b>"}))
        self.assertNotIn("<b>", hint)

    def test_invalid_json_is_explained(self):
        broken = answer()
        broken.json.side_effect = ValueError("x")
        self.assertIn("Ungültige Antwort", self.error(broken))


class GitHubProjectTests(TestCase):
    def send(self, method, path, response, **data):
        with configured(), on_network(response) as request:
            res = getattr(Client(), method)(f"/api/v1{path}", data=json.dumps(data), content_type="application/json",
                                            headers={"X-User-Role": "ADMIN"})
        return res, request

    def test_repo_is_checked_before_anything_is_saved(self):
        for path, model in (("/projects/", Project), ("/projects/applications/", Application)):
            item = model.objects.create(name="Alt", git_url=f"{WEB}/team/alt")
            for given, text in ((answer(404), "nicht gefunden"), (answer(401), "Token abgelaufen"),
                                (requests.Timeout(), "nicht erreichbar")):
                with self.subTest(path=path, text=text):
                    before = model.objects.count()
                    for method, target in (("post", path), ("put", f"{path}{item.pk}")):
                        res, _ = self.send(method, target, given, name="Neu", git_url=REPO)
                        self.assertEqual(res.status_code, 409, res.content)
                        self.assertIn(text, res.json()["detail"])
                        self.assertNotIn(TOKEN, res.content.decode())
                    item.refresh_from_db()
                    self.assertEqual((model.objects.count(), item.name, item.git_url), (before, "Alt", f"{WEB}/team/alt"))

    def test_reachable_repo_is_saved_and_unchanged_repo_is_not_asked_again(self):
        res, _ = self.send("post", "/projects/", repo(), name="Neu", git_url=REPO)
        self.assertEqual(res.status_code, 200, res.content)
        res, request = self.send("put", f"/projects/{res.json()['id']}", answer(404), name="Neuer Name", git_url=REPO)
        self.assertEqual(res.status_code, 200, res.content)
        request.assert_not_called()

    def test_approvals_are_bound_to_the_repo_regardless_of_case(self):
        project = Project.objects.create(name="Test", git_url=f"{WEB}/Team/App.git")
        with configured():
            self.assertEqual(git_server().repo_id(Task.objects.create(project=project, title="Test")), f"{API}/repos/team/app")
