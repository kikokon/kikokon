"""TW-455: Worker-Ziele werden vor dem Start externer Programme geprüft."""
import os
import io
import json
import importlib.util
import sys
import tempfile
from email.message import Message
from pathlib import Path
from urllib.response import addinfourl
from unittest import mock

from django.test import SimpleTestCase

from .tests_worker_agent import _load as load_agent
from .tests_worker_preview_routes import _load as load_preview
from apps.projects import tests_container_stage
from config.private_markers import private_only


@private_only("scripts/imac-worker/imac-worker-agent.py")
class WorkerDestinationTests(SimpleTestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {
            "FORGEJO_BASE_URL": "https://forgejo.example.org",
            "TW_GIT_ALLOWED_HOSTS": "",
            "TW_GIT_HTTP_HOSTS": "",
            "TW_SMOKE_ALLOWED_HOSTS": "",
        })
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.agent = load_agent()
        self.agent.ALLOWED_REPO_ROOTS = (str(self.root),)
        self.preview = load_preview()
        self.preview.ALLOWED_REPO_ROOTS = (self.root,)
        self.container = tests_container_stage.ContainerSmokeRouteTests._module(self)

    def test_both_clone_paths_reject_unapproved_urls_before_git(self):
        for url in ("https://evil.example.org/repo.git", "file:///etc", "ext::sh -c id",
                    "/tmp/repo", "http://forgejo.example.org/repo.git", "https://forgejo.example.org.evil/repo"):
            with self.subTest(url=url), mock.patch.object(self.agent.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                    mock.patch.object(self.preview, "_git", return_value=(0, "", "")) as git:
                with self.assertRaises(ValueError):
                    self.agent.ensure_repo_cloned(str(self.root / "agent"), url)
                path, cloned, error = self.preview._ensure_clone({"repo_path": str(self.root / "preview"), "git_url": url})
                self.assertIsNone(path)
                self.assertFalse(cloned)
                self.assertTrue(error)
                run.assert_not_called()
                git.assert_not_called()

    def test_clone_uses_only_selected_protocol_and_disables_http_redirects(self):
        for url, scheme in (("https://forgejo.example.org/repo.git", "https"),
                            ("ssh://git@other.example.org/repo.git", "ssh")):
            with self.subTest(url=url), mock.patch.dict(os.environ, {"TW_GIT_ALLOWED_HOSTS": "https://forgejo.example.org,ssh://other.example.org"}), \
                    mock.patch.object(self.agent.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                    mock.patch.object(self.preview, "_git", return_value=(0, "", "")) as git:
                self.agent.ensure_repo_cloned(str(self.root / "agent"), url)
                self.preview._ensure_clone({"repo_path": str(self.root / "preview"), "git_url": url})
                self.assertEqual(run.call_args.kwargs["env"]["GIT_ALLOW_PROTOCOL"], scheme)
                self.assertEqual(git.call_args.kwargs["env"]["GIT_ALLOW_PROTOCOL"], scheme)
                for args in (run.call_args.args[0][1:], git.call_args.args[1]):
                    self.assertIn("protocol.allow=never", args)
                    self.assertIn(f"protocol.{scheme}.allow=always", args)
                    self.assertIn("http.followRedirects=false", args)
                    self.assertEqual(args[-3:-1], ["--", url])

    def _clone_both(self, url, **env):
        """Klonversuch über Agent und Routen; liefert die beiden Git-Aufrufe (None = vorher abgewiesen)."""
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(self.agent.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch.object(self.preview, "_git", return_value=(0, "", "")) as git:
            try:
                self.agent.ensure_repo_cloned(str(self.root / "agent"), url)
            except ValueError:
                pass
            self.preview._ensure_clone({"repo_path": str(self.root / "preview"), "git_url": url})
        return run.call_args, git.call_args

    def test_http_clone_only_for_own_forgejo_with_release_by_the_administrator(self):
        own = {"FORGEJO_BASE_URL": "http://forgejo.example.org:3000", "TW_GIT_HTTP_HOSTS": "forgejo.example.org:3000"}
        url = "http://forgejo.example.org:3000/team/app.git"
        for extra in ({}, {"TW_GIT_ALLOWED_HOSTS": "ssh://other.example.org"}):
            run, git = self._clone_both(url, **own, **extra)
            for args, kwargs in ((run.args[0][1:], run.kwargs), (git.args[1], git.kwargs)):
                self.assertEqual(kwargs["env"]["GIT_ALLOW_PROTOCOL"], "http")
                self.assertIn("protocol.allow=never", args)
                self.assertIn("protocol.http.allow=always", args)
                self.assertIn("http.followRedirects=false", args)
                self.assertEqual(args[-3:-1], ["--", url])
        run, git = self._clone_both("http://forgejo.example.org/team/app.git",
                                    FORGEJO_BASE_URL="http://forgejo.example.org", TW_GIT_HTTP_HOSTS="forgejo.example.org:80")
        self.assertIsNotNone(run)
        self.assertIsNotNone(git)

        refused = [(url, {**own, "TW_GIT_HTTP_HOSTS": value}) for value in (
            "", "forgejo.example.org", "forgejo.example.org:3001", "http://forgejo.example.org:3000",
            "forgejo.example.org:3000/team", "x@forgejo.example.org:3000", "*", "forgejo.example.org:3000,kaputt",
        )]
        refused += [(url, {**own, "FORGEJO_BASE_URL": value}) for value in (
            "", "https://forgejo.example.org:3000", "http://forgejo.example.org", "http://other.example.org:3000",
        )]
        # Die Freigabe eines fremden Hosts reicht nicht: Es muss der eigene Forgejo sein
        refused.append(("http://other.example.org:3000/team/app.git", {**own, "TW_GIT_HTTP_HOSTS": "other.example.org:3000"}))
        refused += [(bad, own) for bad in (
            "http://forgejo.example.org/team/app.git", "http://forgejo.example.org:3001/team/app.git",
            "http://forgejo.example.org.evil:3000/team/app.git", "http://forgejo.example.org:3000@evil.example.org/app.git",
            "http://po-test@forgejo.example.org:3000/team/app.git", "http://forgejo.example.org:3000/../team/app.git",
            "http://forgejo.example.org:3000/team/%2e%2e/app.git", "http://forgejo.example.org:3000//evil.example.org/app.git",
            "http://forgejo.example.org:3000/team/app.git?x=1", "http://forgejo.example.org:3000/",
        )]
        for bad, env in refused:
            with self.subTest(url=bad, env=env):
                self.assertEqual(self._clone_both(bad, **env), (None, None))

    def test_http_release_does_not_open_other_schemes(self):
        env = {"FORGEJO_BASE_URL": "http://forgejo.example.org:3000", "TW_GIT_HTTP_HOSTS": "forgejo.example.org:3000",
               "TW_GIT_ALLOWED_HOSTS": "ssh://forgejo.example.org"}
        self.assertEqual(self._clone_both("https://forgejo.example.org/team/app.git", **env), (None, None))

    def test_smoke_rejects_foreign_host_even_if_payload_claims_it_is_allowed(self):
        with mock.patch.object(self.container.subprocess, "run", return_value=mock.Mock(stdout='{"findings": []}', stderr="")) as run:
            status, data = self.container.run_smoke({"base_url": "https://evil.example.org", "allowed_hosts": ["evil.example.org"]})
        self.assertEqual(status, 400)
        self.assertFalse(data["success"])
        run.assert_not_called()

    def test_smoke_passes_local_allowlist_to_browser(self):
        with mock.patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "stage.example.org,other.example.org"}), \
                mock.patch.object(self.container.os.path, "isfile", return_value=True), \
                mock.patch.object(self.container.os, "access", return_value=True), \
                mock.patch.object(self.container.subprocess, "run", return_value=mock.Mock(stdout='{"findings": [], "destinationPolicy": 1}', stderr="")) as run:
            status, data = self.container.run_smoke({"base_url": "https://stage.example.org"})
        self.assertEqual((status, data["success"]), (200, True))
        self.assertEqual(set(run.call_args.kwargs["env"]["TW_SMOKE_ALLOWED_HOSTS"].split(",")), {"stage.example.org", "other.example.org"})

    def test_smoke_refuses_stale_browser_without_destination_policy(self):
        with mock.patch.object(self.container.os.path, "isfile", return_value=True), \
                mock.patch.object(self.container.os, "access", return_value=True), \
                mock.patch.object(self.container.subprocess, "run", return_value=mock.Mock(stdout='{"findings": []}', stderr="")):
            status, data = self.container.run_smoke({"base_url": "https://forgejo.example.org"})
        self.assertEqual(status, 200)
        self.assertFalse(data["success"])
        self.assertTrue(data["not_run"])

    def test_default_is_own_forgejo_host_and_missing_config_fails_closed(self):
        url = "https://forgejo.example.org/repo.git"
        with mock.patch.object(self.agent.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.agent.ensure_repo_cloned(str(self.root / "agent"), url)
            run.assert_called_once()
        self.assertEqual(self.container._base_url({"base_url": "https://forgejo.example.org"}), "https://forgejo.example.org")
        with mock.patch.dict(os.environ, {"FORGEJO_BASE_URL": ""}), \
                mock.patch.object(self.agent.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                self.agent.ensure_repo_cloned(str(self.root / "agent"), url)
            run.assert_not_called()
            self.assertEqual(self.container.run_smoke({"base_url": url})[0], 400)

    def test_explicit_git_list_restricts_schemes_and_e2e_rejects_foreign_stage(self):
        with mock.patch.dict(os.environ, {"TW_GIT_ALLOWED_HOSTS": "ssh://forgejo.example.org"}), \
                mock.patch.object(self.agent.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                self.agent.ensure_repo_cloned(str(self.root / "agent"), "https://forgejo.example.org/repo.git")
            run.assert_not_called()
        with mock.patch.object(self.container, "_exec") as execute:
            status, data = self.container.run_e2e({"base_url": "https://evil.example.org"})
        self.assertEqual(status, 400)
        self.assertIn("freigegeben", data["message"])
        execute.assert_not_called()


class ApexSmokeDestinationTests(SimpleTestCase):
    base = "https://stage.example.org/ords/r/workspace/app/"
    login_form = '<form action="wwv_flow.accept"><input name="P1_USERNAME"><input id="P1_PASSWORD">'

    def setUp(self):
        env = mock.patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "stage.example.org", "FORGEJO_BASE_URL": ""})
        env.start()
        self.addCleanup(env.stop)
        # Immer die Skripte aus dem Worktree prüfen, auch bei installierten Worker-Modulen.
        scripts = Path(__file__).resolve().parents[3] / "scripts"
        spec = importlib.util.spec_from_file_location("imac_worker_destinations", scripts / "imac_worker_destinations.py")
        destinations = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(destinations)
        spec = importlib.util.spec_from_file_location("apex_smoke_destination_test", scripts / "imac_worker_apex_smoke.py")
        self.smoke = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"imac_worker_destinations": destinations}):
            spec.loader.exec_module(self.smoke)

    def _run(self, *responses, base=None):
        def respond(request):
            code, body, location = next(replies)
            headers = Message()
            if location:
                headers["Location"] = location
            response = addinfourl(io.BytesIO(body.encode()), headers, request.full_url, code)
            response.msg = "Test"
            return response

        replies = iter(responses)
        with mock.patch.object(self.smoke.urllib.request.HTTPSHandler, "https_open", side_effect=respond) as request, \
                mock.patch.object(self.smoke, "_browser_check", return_value=(False, [], "")) as browser:
            status, data = self.smoke.run_smoke({"base_url": base or self.base, "username": "tester", "password": "secret",
                                                "allowed_hosts": ["foreign.example.org"]})
        return status, data, request, browser

    def test_initial_destination_rejected_before_network(self):
        for base in ("https://foreign.example.org/ords/r/w/a/", "http://stage.example.org/ords/r/w/a/",
                     "https://user@stage.example.org/ords/r/w/a/", "https://stage.example.org:bad/ords/r/w/a/"):
            with self.subTest(base=base):
                _, data, request, browser = self._run(base=base)
                self.assertFalse(data["success"])
                request.assert_not_called()
                browser.assert_not_called()

    def test_login_form_cannot_post_to_foreign_host(self):
        for action in ("//foreign.example.org/accept", "https://foreign.example.org/accept", "http://stage.example.org/accept"):
            with self.subTest(action=action):
                _, data, request, browser = self._run((200, self.login_form.replace("wwv_flow.accept", action), None))
                self.assertFalse(data["success"])
                self.assertEqual(request.call_count, 1)
                browser.assert_not_called()

    def test_redirect_chain_checks_each_destination(self):
        for target in ("https://foreign.example.org/login", "http://stage.example.org/login", "//foreign.example.org/login"):
            with self.subTest(target=target):
                _, data, request, browser = self._run((302, "", "/ords/login"), (302, "", target))
                self.assertFalse(data["success"])
                self.assertEqual(request.call_count, 2)
                browser.assert_not_called()

    def test_login_response_and_page_redirects_are_checked(self):
        login = (200, self.login_form, None)
        for responses in ((login, (307, "", "https://foreign.example.org/accept")),
                          (login, (200, '{"redirectURL":"//foreign.example.org/home"}', None)),
                          (login, (200, '{"redirectURL":"/ords/r/workspace/app/home?session=123"}', None),
                           (302, "", "https://foreign.example.org/home"))):
            with self.subTest(responses=responses):
                _, data, request, browser = self._run(*responses)
                self.assertFalse(data["success"])
                self.assertEqual(request.call_count, len(responses))
                self.assertEqual(request.call_args_list[1].args[0].get_method(), "POST")
                browser.assert_not_called()

    def test_allowed_login_and_relative_redirects(self):
        with mock.patch.dict(os.environ, {"TW_SMOKE_ALLOWED_HOSTS": "", "FORGEJO_BASE_URL": "https://stage.example.org"}):
            _, data, request, browser = self._run((302, "", "/ords/login"), (200, self.login_form, None),
                                                 (200, '{"redirectURL":"/ords/r/workspace/app/home?session=123"}', None),
                                                 (200, "<html>ok</html>", None))
        self.assertTrue(data["success"], data)
        self.assertEqual(request.call_args_list[2].args[0].full_url, "https://stage.example.org/ords/wwv_flow.accept")
        browser.assert_called_once()

    def test_browser_receives_local_allowlist_only_after_policy_probe(self):
        with mock.patch.object(self.smoke.os.path, "isfile", return_value=True), \
                mock.patch.object(self.smoke.os, "access", return_value=True), \
                mock.patch.object(self.smoke.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout="1\n"), mock.Mock(stdout='{"findings": []}')]) as run:
            self.assertEqual(self.smoke._browser_check(self.base, "tester", "secret", []), (True, [], ""))
        self.assertEqual(run.call_args_list[0].kwargs["input"], "")
        self.assertEqual(run.call_args.kwargs["env"]["TW_SMOKE_ALLOWED_HOSTS"], "stage.example.org")
        self.assertEqual(json.loads(run.call_args.kwargs["input"])["password"], "secret")

    def test_stale_browser_never_receives_credentials(self):
        with mock.patch.object(self.smoke.os.path, "isfile", return_value=True), \
                mock.patch.object(self.smoke.os, "access", return_value=True), \
                mock.patch.object(self.smoke.subprocess, "run", return_value=mock.Mock(returncode=0, stdout='{"findings": []}')) as run:
            _, findings, _ = self.smoke._browser_check(self.base, "tester", "secret", [])
        self.assertEqual(findings[0]["kind"], "security")
        self.assertEqual(run.call_args.kwargs["input"], "")
        run.assert_called_once()
