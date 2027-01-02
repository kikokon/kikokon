"""Tests für scripts/imac_worker_preview_routes.py (Zusatz-Routen des Worker-Agenten)."""
import base64
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import sys
import zipfile
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from .tests_worker_agent_jobs import _load as _load_agent
from config.check_mode import needs_real_npm
from config.private_markers import private_only

MODULE_PATH = Path(__file__).resolve().parents[3] / "scripts" / "imac_worker_preview_routes.py"
TEST_WORKER_TOKEN = "test-worker-token"


def _load():
    spec = importlib.util.spec_from_file_location("imac_worker_preview_routes", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeHandler:
    def __init__(self, path, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        self.path = path
        self.headers = {"Content-Length": str(len(raw)), "Authorization": f"Bearer {TEST_WORKER_TOKEN}"}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = {}

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.sent_headers[key] = value

    def end_headers(self):
        pass

    def json(self):
        return json.loads(self.wfile.getvalue().decode())


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class WorkerPreviewRoutesTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "ai-taskmanager"
        self.repo.mkdir()
        self.mod.ALLOWED_REPO_ROOTS = (self.root,)
        self.enterContext(mock.patch.dict(os.environ, {"WORKER_TOKEN": TEST_WORKER_TOKEN}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_path_is_passed_through(self):
        handler = _FakeHandler("/execute", {})
        self.assertFalse(self.mod.handle_post(handler))
        self.assertIsNone(handler.status)

    def test_validate_repo_path_blocks_outside_roots(self):
        self.assertEqual(self.mod.validate_repo_path(str(self.repo)), self.repo)
        self.assertIsNone(self.mod.validate_repo_path("/etc"))
        self.assertIsNone(self.mod.validate_repo_path(str(self.repo / ".." / ".." / "etc")))
        self.assertIsNone(self.mod.validate_repo_path(""))

    def test_worktree_path_matches_backend_convention(self):
        self.assertEqual(
            self.mod.worktree_path(self.repo, "tw-66"),
            self.root / ".threadweaver-worktrees" / "ai-taskmanager-tw-66",
        )

    def test_preview_status_uses_preview_slots(self):
        with mock.patch.object(
            self.mod._preview_slots,
            "get_preview_status",
            return_value={"supported": True, "success": True, "running": True, "slug": "tw-66", "slots": []},
        ) as status_fn:
            handler = _FakeHandler("/worktree/preview/status", {"slug": "tw-66"})
            self.assertTrue(self.mod.handle_post(handler))
        status_fn.assert_called_once_with(slug="tw-66", limits=None)
        data = handler.json()
        self.assertEqual(handler.status, 200)
        self.assertTrue(data["supported"] and data["success"] and data["running"])
        self.assertEqual(data["slug"], "tw-66")

    def test_preview_start_validates_and_calls_preview_slots(self):
        wt = self.mod.worktree_path(self.repo, "tw-66")
        wt.mkdir(parents=True)
        with mock.patch.object(
            self.mod._preview_slots,
            "start_preview",
            return_value={"supported": True, "success": True, "running": True, "mode": "static"},
        ) as start_fn:
            status, data = self.mod.dispatch(
                "/worktree/preview/start",
                {"repo_path": str(self.repo), "slug": "tw-66", "branch": "ai/tw-66", "mode": "static"},
            )
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        start_fn.assert_called_once_with(
            wt, "tw-66", "ai/tw-66", mode="static", dummy_flags="*", limits=None
        )

    def test_preview_start_rejects_bad_input(self):
        status, data = self.mod.dispatch("/worktree/preview/start", {"repo_path": str(self.repo), "slug": "x; rm -rf /"})
        self.assertEqual(status, 400)
        status, data = self.mod.dispatch("/worktree/preview/start", {"repo_path": "/etc", "slug": "tw-66"})
        self.assertEqual(status, 400)
        status, data = self.mod.dispatch("/worktree/preview/start", {"repo_path": str(self.repo), "slug": "tw-66"})
        self.assertEqual(status, 200)
        self.assertFalse(data["success"])
        self.assertIn("existiert nicht", data["message"])

    def test_script_failure_reports_error(self):
        with mock.patch.object(self.mod, "_preview_slots", None), mock.patch.object(
            self.mod, "_script_path", return_value="/bin/fake.sh"
        ), mock.patch.object(self.mod, "_run", return_value=(2, "", "kaputt")):
            status, data = self.mod.dispatch("/worktree/preview/stop", {})
        self.assertEqual(status, 200)
        self.assertFalse(data["success"])
        self.assertIn("kaputt", data["message"])

    def test_missing_script(self):
        with mock.patch.object(self.mod, "_script_path", return_value=None):
            _, data = self.mod.dispatch("/staging/deploy", {})
        self.assertFalse(data["success"])

    def test_staging_deploy(self):
        with mock.patch.object(self.mod, "_script_path", return_value="/bin/fake.sh"), mock.patch.object(
            self.mod, "_staging_images", return_value={"backend": "r/b:staging", "frontend": "r/f:staging"}
        ), mock.patch.object(
            self.mod, "_staging_revisions", return_value={}
        ), mock.patch.object(
            self.mod, "_run", return_value=(0, "Staging aktualisiert", "")
        ) as run:
            _, data = self.mod.dispatch("/staging/deploy", {"registry_prefix": "192.0.2.221:3030/team"})
        self.assertTrue(data["success"])
        run.assert_called_once_with(["/bin/fake.sh", "staging-up", "192.0.2.221:3030/team"], timeout=600)
        # TW-126: optional ein bestimmtes Tag (Hotfix-Image), streng geprüft
        with mock.patch.object(self.mod, "_script_path", return_value="/bin/fake.sh"), \
             mock.patch.object(self.mod, "_staging_images", return_value={}), \
             mock.patch.object(self.mod, "_run", return_value=(0, '{"success": true}', "")) as tagged:
            self.mod.dispatch("/staging/deploy", {"registry_prefix": "192.0.2.221:3030/team", "image_tag": "hotfix-1.4.1-0123456789ab"})
            bad, _ = self.mod.dispatch("/staging/deploy", {"registry_prefix": "192.0.2.221:3030/team", "image_tag": "x; rm -rf /"})
        tagged.assert_called_once_with(
            ["/bin/fake.sh", "staging-up", "192.0.2.221:3030/team", "hotfix-1.4.1-0123456789ab"], timeout=600
        )
        self.assertEqual(bad, 400)
        status, _ = self.mod.dispatch("/staging/deploy", {"registry_prefix": "$(evil)"})
        self.assertEqual(status, 400)

    def test_staging_deploy_returns_revisions_from_the_running_containers(self):
        prefix = "192.0.2.221:3030/team"
        backend, frontend = "a" * 40, "b" * 40

        def fake_run(cmd, timeout):
            if cmd[:2] != ["docker", "inspect"]:
                return 0, "Staging aktualisiert", ""
            role = cmd[-1].removeprefix("tw-staging-")
            ref = f"{prefix}/kikokon-{role}:staging"
            template = cmd[3]
            if template == "{{.Config.Image}}":
                return 0, ref, ""
            self.assertIn(".State.Running", template)
            if role == "backend":
                self.assertIn("CI_COMMIT_SHA", template)
                return 0, f"{ref} CI_COMMIT_SHA={backend}\n", ""
            self.assertIn("org.opencontainers.image.revision", template)
            return 0, f"{ref} {frontend}\n", ""

        with mock.patch.object(self.mod, "_script_path", return_value="/bin/fake.sh"), \
             mock.patch.object(self.mod, "_run", side_effect=fake_run):
            _, data = self.mod.dispatch("/staging/deploy", {"registry_prefix": prefix})
        self.assertEqual(data["deployed_revisions"], {"backend": backend, "frontend": frontend})

    def test_staging_deploy_reports_what_actually_runs(self):
        """TW-172: Die Antwort nennt die Images der laufenden Container, nicht nur „hat geklappt“."""
        calls = []

        def fake_run(cmd, timeout):
            calls.append(cmd)
            if cmd[:2] == ["docker", "inspect"]:
                return 0, f"reg/team/ai-taskmanager-{cmd[-1].split('-')[-1]}:hotfix-1.0.1-abc\n", ""
            return 0, "Staging aktualisiert (Tag hotfix-1.0.1-abc)", ""

        with mock.patch.object(self.mod, "_script_path", return_value="/bin/fake.sh"), \
             mock.patch.object(self.mod, "_run", side_effect=fake_run):
            _, data = self.mod.dispatch(
                "/staging/deploy", {"registry_prefix": "192.0.2.221:3030/team", "image_tag": "hotfix-1.0.1-abc"}
            )
        self.assertEqual(data["deployed_images"], {
            "backend": "reg/team/ai-taskmanager-backend:hotfix-1.0.1-abc",
            "frontend": "reg/team/ai-taskmanager-frontend:hotfix-1.0.1-abc",
        })
        self.assertIn(["docker", "inspect", "-f", "{{.Config.Image}}", "tw-staging-backend"], calls)
        # Fehlt ein Container, bleibt sein Eintrag leer (das Backend verbucht dann nichts)
        with mock.patch.object(self.mod, "_run", return_value=(1, "", "No such object")):
            self.assertEqual(self.mod._staging_images(), {"backend": "", "frontend": ""})

    def test_tail_keeps_whole_lines_and_marks_cut(self):
        """TW-228: Kürzen schneidet nie mitten in Wort/Zeile („tatus: …“) und beginnt mit „…“."""
        pull = "\n".join(f"Status: Image is up to date for reg/team/img-{i}:staging" for i in range(30))
        text = pull + "\nStaging aktualisiert auf http://192.0.2.183:3100 (Tag 18)"
        cut = self.mod._tail(text, 500)
        self.assertLessEqual(len(cut), 500)
        self.assertTrue(cut.startswith("…"))
        self.assertTrue(cut.lstrip("…\n").startswith("Status: "), cut[:40])
        self.assertTrue(cut.endswith("(Tag 18)"))
        # Kurze Texte bleiben unverändert (nur gestrippt)
        self.assertEqual(self.mod._tail("  kurz \n", 500), "kurz")
        self.assertEqual(self.mod._tail(None, 500), "")
        # Eine einzelne überlange Zeile wird am Wortanfang geschnitten
        long_line = " ".join(f"wort{i:03d}" for i in range(200))
        cut = self.mod._tail(long_line, 100)
        self.assertLessEqual(len(cut), 100)
        self.assertTrue(cut.startswith("… wort"), cut[:20])
        self.assertTrue(long_line.endswith(cut[2:]))
        # Pflichtzeile bleibt erhalten, auch wenn danach noch viel Ausgabe folgt
        text = "Staging aktualisiert auf http://x:3100 (Tag 18)\n" + pull
        cut = self.mod._tail(text, 300, keep=self.mod.STAGING_KEEP_RE)
        self.assertLessEqual(len(cut), 300)
        self.assertIn("Staging aktualisiert auf http://x:3100 (Tag 18)", cut)
        self.assertTrue(cut.startswith("…"))

    def test_staging_deploy_message_not_cut_mid_word(self):
        """TW-228: Die Testdeploy-Meldung beginnt nicht mit „tatus: …“."""
        pull = "\n".join(f"Status: Image is up to date for reg/team/ai-taskmanager-{i}:staging" for i in range(20))
        out = pull + "\nStaging aktualisiert auf http://192.0.2.183:3100 (Tag 18)"
        with mock.patch.object(self.mod, "_script_path", return_value="/bin/fake.sh"), \
             mock.patch.object(self.mod, "_staging_images", return_value={}), \
             mock.patch.object(self.mod, "_run", return_value=(0, out, "")):
            _, data = self.mod.dispatch("/staging/deploy", {"registry_prefix": "192.0.2.221:3030/team"})
        self.assertTrue(data["message"].startswith("…\nStatus: "), data["message"][:30])
        self.assertIn("Staging aktualisiert auf http://192.0.2.183:3100 (Tag 18)", data["message"])

    def test_registry_promote_remains_compatible_with_live_backend(self):
        body = {
            "registry_prefix": "192.0.2.221:3030/team",
            "images": ["ai-taskmanager-backend", "ai-taskmanager-frontend"],
            "source_tag": "staging",
            "target_tags": ["latest", "prod"],
        }
        with mock.patch.dict(self.mod.os.environ, {"TW_PROMOTE_BUILDER": "tw-promote"}), mock.patch.object(
            self.mod, "_run", return_value=(0, "", "")
        ) as run:
            handler = _FakeHandler("/registry/promote", body)
            self.assertTrue(self.mod.handle_post(handler))
        self.assertEqual(handler.status, 200)
        data = handler.json()
        self.assertTrue(data["success"])
        self.assertEqual(len(data["promoted"]), 4)
        run.assert_any_call(
            [
                "docker", "buildx", "imagetools", "create", "--builder", "tw-promote",
                "-t", "192.0.2.221:3030/team/ai-taskmanager-backend:latest",
                "192.0.2.221:3030/team/ai-taskmanager-backend:staging",
            ],
            timeout=180,
        )

    def test_registry_promote_builder_env(self):
        body = {
            "registry_prefix": "192.0.2.221:3030/team",
            "images": ["ai-taskmanager-frontend"],
            "target_tags": ["latest"],
        }
        expected_tail = [
            "-t", "192.0.2.221:3030/team/ai-taskmanager-frontend:latest",
            "192.0.2.221:3030/team/ai-taskmanager-frontend:staging",
        ]
        for env_value, prefix in (
            ("my-builder", ["--builder", "my-builder"]),
            ("", []),
            ("bad builder;rm", []),
        ):
            with mock.patch.dict("os.environ", {"TW_PROMOTE_BUILDER": env_value}), mock.patch.object(
                self.mod, "_run", return_value=(0, "", "")
            ) as run:
                self.mod.dispatch("/registry/promote", body)
            run.assert_called_once_with(
                ["docker", "buildx", "imagetools", "create", *prefix, *expected_tail], timeout=180
            )

    def test_registry_promote_failure_and_validation(self):
        body = {
            "registry_prefix": "192.0.2.221:3030/team",
            "images": ["ai-taskmanager-backend"],
            "target_tags": ["latest"],
        }
        with mock.patch.object(self.mod, "_run", return_value=(1, "", "denied")) as run:
            _, data = self.mod.dispatch("/registry/promote", body)
            self.assertFalse(data["success"])
            self.assertIn("denied", data["message"])
            run.reset_mock()
            status, _ = self.mod.dispatch("/registry/promote", {**body, "images": ["../x"]})
            self.assertEqual(status, 400)
            run.assert_not_called()

    def test_internal_error_never_crashes(self):
        with mock.patch.object(self.mod._preview_slots, "get_preview_status", side_effect=RuntimeError("boom")):
            status, data = self.mod.dispatch("/worktree/preview/status", {})
        self.assertEqual(status, 500)
        self.assertIn("boom", data["message"])

    def test_run_handles_timeout_and_missing_binary(self):
        code, _, err = self.mod._run(["/nonexistent-binary-xyz"], timeout=5)
        self.assertEqual(code, 127)
        code, _, _ = self.mod._run([sys.executable, "-c", "import time; time.sleep(3)"], timeout=1)
        self.assertEqual(code, 124)

    def test_codex_workspace_write_uses_approve_flag_without_sandbox_flag(self):
        worktree = self.repo / ".threadweaver-worktrees" / "feature"
        worktree.mkdir(parents=True)
        completed = mock.Mock(returncode=0, stdout=json.dumps({"item": {"type": "agent_message", "text": "ok"}}), stderr="")
        with mock.patch.dict(self.mod.os.environ, {"TW_CODEX_BIN": "/usr/bin/codex", "TW_SECRET_PROBE": "secret", "OPENAI_API_KEY": "probe"}), \
             mock.patch.object(self.mod, "prepare_check_env", return_value=({"TW_SECRET_PROBE": "secret", "PATH": "/venv/bin:/usr/bin"}, ["Python-venv bereit"])), \
             mock.patch.object(self.mod.subprocess, "run", return_value=completed) as run:
            status, response = self.mod.codex_execute({"prompt": "ändern", "cwd": str(worktree), "read_only": False}, _load_agent().cli_environment)

        command = run.call_args.args[0]
        self.assertEqual(status, 200)
        self.assertIn("--approve-for-me", command)
        self.assertNotIn("--sandbox", command)
        self.assertEqual(response["output"], "ok")
        self.assertIn("Installationsskripte nur innerhalb der Sandbox", run.call_args.kwargs["input"])
        self.assertNotIn("TW_SECRET_PROBE", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["env"]["OPENAI_API_KEY"], "probe")
        self.assertEqual(run.call_args.kwargs["env"]["PATH"], "/venv/bin:/usr/bin")

    def test_codex_read_only_uses_sandbox_without_approve_flag(self):
        completed = mock.Mock(returncode=0, stdout=json.dumps({"item": {"type": "agent_message", "text": "ok"}}), stderr="")
        with mock.patch.dict(self.mod.os.environ, {"TW_CODEX_BIN": "/usr/bin/codex"}), \
             mock.patch.object(self.mod.subprocess, "run", return_value=completed) as run:
            status, response = self.mod.codex_execute({"prompt": "prüfen"}, _load_agent().cli_environment)

        command = run.call_args.args[0]
        self.assertEqual(status, 200)
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertNotIn("--approve-for-me", command)
        self.assertEqual(run.call_args.kwargs["cwd"], "/tmp")
        self.assertEqual(response["output"], "ok")

    def test_codex_read_only_in_worktree_skips_dependency_installation(self):
        worktree = self.repo / ".threadweaver-worktrees" / "feature"
        worktree.mkdir(parents=True)
        completed = mock.Mock(returncode=0, stdout=json.dumps({"item": {"type": "agent_message", "text": "ok"}}), stderr="")
        for fields in ({"read_only": True}, {}):
            with self.subTest(fields=fields), \
                    mock.patch.object(self.mod, "prepare_check_env") as prepare, \
                    mock.patch.object(self.mod.subprocess, "run", return_value=completed) as run:
                prepare.return_value = ({}, [])
                status, _ = self.mod.codex_execute({"prompt": "prüfen", "cwd": str(worktree), **fields}, _load_agent().cli_environment)
                self.assertEqual(status, 200)
                cmd = run.call_args.args[0]
                self.assertNotIn("--approve-for-me", cmd)
                self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
                prepare.assert_not_called()


def _sh(cwd, *args):
    import subprocess

    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


def _sh_out(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def _remote_heads(origin):
    """Branches im Test-Origin, unabhängig vom Arbeitsverzeichnis des Testlaufs (TW-233).

    Ohne eigenes ``cwd`` sucht Git das umgebende Repo und bricht ab, wenn dort eine
    Worktree-``.git``-Datei mit ungültigem ``gitdir`` liegt (z. B. Kopie im Container).
    """
    origin = Path(origin)
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(origin.parent)}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    res = subprocess.run(["git", "ls-remote", "--heads", str(origin)], cwd=str(origin), env=env,
                         check=True, capture_output=True, text=True)
    return res.stdout


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class WorkerGitRoutesTests(SimpleTestCase):
    """Freigabe per Pull-Request: Worktrees immer auf origin/main, Push-Fehler = Misserfolg."""

    def setUp(self):
        import os

        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.mod.ALLOWED_REPO_ROOTS = (self.root,)
        self.enterContext(mock.patch.dict(os.environ, {"WORKER_TOKEN": TEST_WORKER_TOKEN}))
        ident = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
        }
        os.environ.update(ident)
        self.mod.GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        self.origin = self.root / "origin.git"
        _sh(self.root, "init", "--bare", "-b", "main", str(self.origin))
        seed = self.root / "seed"
        _sh(self.root, "clone", str(self.origin), str(seed))
        (seed / "app.py").write_text("x = 1\n")
        _sh(seed, "add", "-A")
        _sh(seed, "commit", "-m", "init")
        _sh(seed, "push", "origin", "HEAD:main")
        self.seed = seed
        self.repo = self.root / "ai-taskmanager"
        _sh(self.root, "clone", str(self.origin), str(self.repo))

    def tearDown(self):
        self.tmp.cleanup()

    def _post(self, path, **body):
        handler = _FakeHandler(path, {"repo_path": str(self.repo), "slug": "tw-5", "branch": "ai/tw-5", **body})
        self.assertTrue(self.mod.handle_post(handler))
        return handler.json()

    def _advance_origin(self, name="other.py"):
        (self.seed / name).write_text("y = 2\n")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", f"add {name}")
        _sh(self.seed, "push", "origin", "HEAD:main")

    def test_handbook_only_publishes_changes_from_current_main(self):
        self._advance_origin()
        main = _sh_out(self.origin, "rev-parse", "main")
        branch = "docs/handbuch-2026-12-27-120000-abcdef12"
        files = {"README.md": "# Handbuch\n\n- [Hilfe](hilfe.md)\n", "hilfe.md": "# Hilfe\n"}
        base = self._post("/repo/handbook-base", git_url=str(self.origin))
        self.assertEqual(base["base_sha"], main)
        self.assertEqual(base["readme"], "")
        result = self._post("/worktree/handbook", git_url=str(self.origin), branch=branch,
                            base_sha=main, files=files, previous=[])
        self.assertTrue(result["pushed"], result)
        self.assertEqual(_sh_out(self.origin, "rev-parse", f"{branch}^"), main)
        self.assertEqual(_sh_out(self.origin, "diff", "--name-only", "main", branch).splitlines(),
                         ["docs/handbuch/README.md", "docs/handbuch/hilfe.md"])
        self.assertEqual(_sh_out(self.origin, "rev-parse", "main"), main)
        _sh(self.seed, "pull", "--ff-only", "origin", branch)
        _sh(self.seed, "push", "origin", "HEAD:main")
        base = self._post("/repo/handbook-base", git_url=str(self.origin))
        self.assertEqual(base["readme"], files["README.md"])
        next_branch = "docs/handbuch-2026-12-27-120001-abcdef12"
        result = self._post("/worktree/handbook", git_url=str(self.origin), branch=next_branch,
                            base_sha=base["base_sha"], files=files, previous=["hilfe.md"])
        self.assertFalse(result["changed"])
        self.assertEqual(_sh_out(self.origin, "branch", "--list", next_branch), "")
        self.assertEqual(_sh_out(self.repo, "branch", "--list", "docs/*"), "")

    def test_handbook_removes_only_previous_exports(self):
        directory = self.seed / "docs" / "handbuch"
        directory.mkdir(parents=True)
        (directory / "README.md").write_text("# Handbuch\n\n- [Alt](alt.md)\n")
        (directory / "alt.md").write_text("# Alt\n")
        (directory / "eigene.md").write_text("Eigener Text\n")
        _sh(self.seed, "add", "docs")
        _sh(self.seed, "commit", "-m", "Handbuch")
        _sh(self.seed, "push", "origin", "HEAD:main")
        branch = "docs/handbuch-2026-12-27-120000-abcdef12"
        result = self._post(
            "/worktree/handbook", git_url=str(self.origin), branch=branch,
            base_sha=_sh_out(self.origin, "rev-parse", "main"), previous=["alt.md"],
            files={"README.md": "# Handbuch\n"},
        )
        self.assertTrue(result["pushed"], result)
        self.assertEqual(_sh_out(self.origin, "diff", "--name-status", "main", branch).splitlines(),
                         ["M\tdocs/handbuch/README.md", "D\tdocs/handbuch/alt.md"])

    def test_handbook_rejects_unsafe_paths_and_stale_base(self):
        main = _sh_out(self.origin, "rev-parse", "main")
        self._advance_origin()
        body = {"git_url": str(self.origin), "branch": "docs/handbuch-2026-12-27-120000-abcdef12",
                "files": {"README.md": "# Handbuch\n"}, "previous": [], "base_sha": main}
        stale_handler = _FakeHandler("/worktree/handbook", {"repo_path": str(self.repo), **body})
        self.assertTrue(self.mod.handle_post(stale_handler))
        self.assertEqual(stale_handler.status, 200)
        self.assertFalse(stale_handler.json()["success"])
        self.assertFalse(stale_handler.json().get("pushed", False))
        body["base_sha"] = _sh_out(self.origin, "rev-parse", "main")
        for change in ({"branch": "main"}, {"files": {**body["files"], "../test.md": "Text"}},
                       {"previous": ["../test.md"]}):
            handler = _FakeHandler("/worktree/handbook", {"repo_path": str(self.repo), **body, **change})
            self.assertTrue(self.mod.handle_post(handler))
            self.assertEqual(handler.status, 200)
            self.assertFalse(handler.json()["success"])
        self.assertEqual(_sh_out(self.origin, "branch", "--list", "docs/*"), "")

    def test_handbook_publishes_even_when_repo_has_build_profile(self):
        (self.seed / ".kikokon").mkdir()
        (self.seed / ".kikokon" / "build-profile").write_text("bestand-eap\n", encoding="utf-8")
        _sh(self.seed, "add", ".kikokon")
        _sh(self.seed, "commit", "-m", "add build profile")
        _sh(self.seed, "push", "origin", "HEAD:main")
        main = _sh_out(self.origin, "rev-parse", "main")
        branch = "docs/handbuch-2026-12-27-120000-abcdef12"
        result = self._post(
            "/worktree/handbook", git_url=str(self.origin), branch=branch, base_sha=main,
            files={"README.md": "# Handbuch\n\n- [Hilfe](hilfe.md)\n", "hilfe.md": "# Hilfe\n"}, previous=[],
        )
        self.assertTrue(result["pushed"], result)
        self.assertEqual(_sh_out(self.origin, "diff", "--name-only", "main", branch).splitlines(),
                         ["docs/handbuch/README.md", "docs/handbuch/hilfe.md"])

    def test_handbook_cannot_overwrite_existing_remote_branch(self):
        branch = "docs/handbuch-2026-12-27-120000-abcdef12"
        _sh(self.seed, "push", "origin", f"HEAD:refs/heads/{branch}")
        main = _sh_out(self.origin, "rev-parse", "main")
        handler = _FakeHandler(
            "/worktree/handbook",
            {"repo_path": str(self.repo), "git_url": str(self.origin), "branch": branch, "base_sha": main,
             "files": {"README.md": "# Handbuch\n"}, "previous": []},
        )
        self.assertTrue(self.mod.handle_post(handler))
        self.assertEqual(handler.status, 200)
        self.assertFalse(handler.json()["success"])
        self.assertEqual(_sh_out(self.origin, "rev-parse", branch), main)

    def test_prepare_bases_worktree_on_origin_not_stale_local_main(self):
        self._advance_origin()  # lokales main im Worker-Klon ist jetzt veraltet
        res = self._post("/worktree/prepare")
        self.assertTrue(res["exists"], res)
        wt = Path(res["worktree_path"])
        self.assertTrue((wt / "other.py").exists())
        self.assertEqual(res["behind"], 0)

    def test_status_counts_committed_and_uncommitted_changes(self):
        res = self._post("/worktree/prepare")
        wt = Path(res["worktree_path"])
        (wt / "a.py").write_text("a\n")
        _sh(wt, "add", "a.py")
        _sh(wt, "commit", "-m", "a")
        (wt / "b.py").write_text("b\n")
        st = self._post("/worktree/status")
        self.assertEqual(st["changed_files"], ["a.py", "b.py"])
        self.assertEqual(st["uncommitted_files"], ["b.py"])
        self.assertTrue(st["has_changes"])
        self.assertFalse(st["pushed"])

    def test_publish_commits_and_pushes_branch_only(self):
        res = self._post("/worktree/prepare")
        wt = Path(res["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        pub = self._post("/worktree/publish", commit_message="feat(TW-5): x")
        self.assertTrue(pub["success"], pub)
        self.assertTrue(pub["pushed"])
        import subprocess

        heads = _remote_heads(self.origin)
        self.assertIn("refs/heads/ai/tw-5", heads)
        main_sha = subprocess.run(["git", "rev-parse", "main"], cwd=str(self.origin), capture_output=True, text=True).stdout
        seed_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(self.seed), capture_output=True, text=True).stdout
        self.assertEqual(main_sha, seed_sha)  # main unverändert
        self.assertTrue(self._post("/worktree/status")["pushed"])

    # TW-515: Freigabe-Push darf neuere Commits auf dem Task-Branch nie überschreiben
    def _branch_sha(self, branch="ai/tw-5"):
        return subprocess.run(
            ["git", "rev-parse", f"refs/heads/{branch}"], cwd=str(self.origin), capture_output=True, text=True,
        ).stdout.strip()

    def _published_worktree(self):
        wt = Path(self._post("/worktree/prepare")["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        self.assertTrue(self._post("/worktree/publish", commit_message="feat(TW-5): x")["pushed"])
        return wt

    def _push_manual_fix(self, name="fix.py"):
        _sh(self.seed, "fetch", "origin", "ai/tw-5")
        _sh(self.seed, "checkout", "-B", "fix", "FETCH_HEAD")
        (self.seed / name).write_text("fix\n")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "manueller Fix")
        _sh(self.seed, "push", "origin", "HEAD:refs/heads/ai/tw-5")
        return _sh_out(self.seed, "rev-parse", "HEAD")

    def test_publish_fast_forwards_worktree_when_remote_branch_is_ahead(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix()
        (wt / "more.py").write_text("m\n")  # neue Änderung beim Fortsetzen
        pub = self._post("/worktree/publish")
        self.assertTrue(pub["pushed"], pub)
        head = _sh_out(wt, "rev-parse", "HEAD")
        self.assertEqual(self._branch_sha(), head)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD^"), fix)  # Fix-Commit bleibt erhalten
        self.assertTrue((wt / "fix.py").exists())
        self.assertIn(fix[:12], pub["message"])

    def test_publish_keeps_remote_commit_when_resuming_without_new_changes(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix()
        pub = self._post("/worktree/publish")
        self.assertTrue(pub["pushed"], pub)
        self.assertEqual(pub["head_sha"], fix)
        self.assertEqual(self._branch_sha(), fix)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), fix)

    def test_publish_halts_without_push_when_branches_diverged(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix()
        (wt / "local.py").write_text("l\n")
        _sh(wt, "add", "-A")
        _sh(wt, "commit", "-m", "nur im Worktree")
        local = _sh_out(wt, "rev-parse", "HEAD")
        pub = self._post("/worktree/publish")
        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertTrue(pub["branch_diverged"])
        self.assertEqual([c["sha"] for c in pub["remote_only_commits"]], [fix])
        self.assertIn(fix[:12], pub["message"])
        self.assertIn("manueller Fix", pub["message"])
        self.assertEqual(self._branch_sha(), fix)  # nichts überschrieben
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), local)

    def test_publish_can_merge_diverged_remote_branch_on_request(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix()
        (wt / "local.py").write_text("l\n")
        pub = self._post("/worktree/publish", merge_remote=True)
        self.assertTrue(pub["pushed"], pub)
        head = _sh_out(wt, "rev-parse", "HEAD")
        self.assertEqual(self._branch_sha(), head)
        self.assertEqual(subprocess.run(
            ["git", "merge-base", "--is-ancestor", fix, head], cwd=str(wt)).returncode, 0)
        self.assertTrue((wt / "fix.py").exists() and (wt / "local.py").exists())

    def test_publish_merge_conflict_leaves_worktree_and_remote_untouched(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="feature.py")
        (wt / "feature.py").write_text("lokal\n")
        _sh(wt, "commit", "-am", "lokale Änderung")
        local = _sh_out(wt, "rev-parse", "HEAD")
        pub = self._post("/worktree/publish", merge_remote=True)
        self.assertFalse(pub["pushed"])
        self.assertTrue(pub["branch_diverged"])
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), local)
        self.assertEqual(_sh_out(wt, "status", "--porcelain"), "")
        self.assertEqual(self._branch_sha(), fix)

    def test_publish_pushes_when_remote_branch_is_equal_or_behind_with_explicit_lease(self):
        wt = self._published_worktree()
        before = self._branch_sha()
        self.assertTrue(self._post("/worktree/publish")["pushed"])  # gleich: Push wie bisher
        self.assertEqual(self._branch_sha(), before)
        (wt / "next.py").write_text("n\n")
        calls = []
        real_git = self.mod._git
        self.mod._git = lambda cwd, args, **kw: (calls.append(list(args)), real_git(cwd, args, **kw))[1]
        try:
            pub = self._post("/worktree/publish")
        finally:
            self.mod._git = real_git
        self.assertTrue(pub["pushed"], pub)
        self.assertEqual(self._branch_sha(), _sh_out(wt, "rev-parse", "HEAD"))
        pushes = [c for c in calls if c and c[0] == "push"]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][1], f"--force-with-lease=refs/heads/ai/tw-5:{before}")

    def test_first_publish_leases_on_absent_remote_branch(self):
        wt = Path(self._post("/worktree/prepare")["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        calls = []
        real_git = self.mod._git
        self.mod._git = lambda cwd, args, **kw: (calls.append(list(args)), real_git(cwd, args, **kw))[1]
        try:
            pub = self._post("/worktree/publish")
        finally:
            self.mod._git = real_git
        self.assertTrue(pub["pushed"], pub)
        push = [c for c in calls if c and c[0] == "push"][0]
        self.assertEqual(push[1], "--force-with-lease=refs/heads/ai/tw-5:")

    # TW-591: Auch bei Single-Branch-Klon, Status-Abgleich, Prepare und uncommitteten Konflikten
    # werden neuere Commits auf origin nie überschrieben und Datei + Commit im Haltegrund genannt.
    def test_publish_fetches_remote_branch_even_with_single_branch_fetch_refspec(self):
        wt = self._published_worktree()
        # Simuliert einen Klon mit eingeschränktem Fetch-Refspec (nur main)
        _sh(self.repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
        fix = self._push_manual_fix(name="manual_fix.py")
        pub = self._post("/worktree/publish")
        self.assertTrue(pub["pushed"], pub)
        self.assertEqual(pub["head_sha"], fix)
        self.assertEqual(self._branch_sha(), fix)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), fix)
        self.assertTrue((wt / "manual_fix.py").exists())

    def test_publish_uncommitted_conflict_with_remote_commit_halts_as_diverged_with_file_and_commit(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="feature.py")
        (wt / "feature.py").write_text("lokal uncommittet\n")
        head_before = _sh_out(wt, "rev-parse", "HEAD")
        pub = self._post("/worktree/publish")
        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertTrue(pub["branch_diverged"])
        self.assertEqual([c["sha"] for c in pub["remote_only_commits"]], [fix])
        self.assertIn("feature.py", pub["remote_only_files"])
        self.assertIn(fix[:12], pub["message"])
        self.assertIn("feature.py", pub["message"])
        self.assertEqual(self._branch_sha(), fix)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), head_before)

    def test_publish_diverged_names_affected_files_and_commits(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="fix_remote.py")
        (wt / "local.py").write_text("l\n")
        _sh(wt, "add", "-A")
        _sh(wt, "commit", "-m", "nur im Worktree")
        pub = self._post("/worktree/publish")
        self.assertFalse(pub["pushed"])
        self.assertTrue(pub["branch_diverged"])
        self.assertIn("fix_remote.py", pub["remote_only_files"])
        self.assertIn("fix_remote.py", pub["message"])
        self.assertIn(fix[:12], pub["message"])

    def test_status_with_sync_remote_fast_forwards_older_worktree_to_manual_commit(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="manual.py")
        st = self._post("/worktree/status", sync_remote=True)
        self.assertTrue(st["exists"])
        self.assertTrue(st["remote_synced"])
        self.assertEqual(st["head_sha"], fix)
        self.assertEqual(st["remote_sha"], fix)
        self.assertEqual(st["remote_relation"], "equal")
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), fix)
        self.assertEqual(self._branch_sha(), fix)
        self.assertTrue((wt / "manual.py").exists())

    def test_status_with_sync_remote_reports_divergence_with_file_and_commit_without_push(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="remote_only.py")
        (wt / "local.py").write_text("l\n")
        _sh(wt, "add", "-A")
        _sh(wt, "commit", "-m", "lokaler Commit")
        local = _sh_out(wt, "rev-parse", "HEAD")
        st = self._post("/worktree/status", sync_remote=True)
        self.assertTrue(st["branch_diverged"])
        self.assertEqual(st["remote_relation"], "diverged")
        self.assertEqual([c["sha"] for c in st["remote_only_commits"]], [fix])
        self.assertIn("remote_only.py", st["remote_only_files"])
        self.assertIn(fix[:12], st["message"])
        self.assertIn("remote_only.py", st["message"])
        self.assertEqual(self._branch_sha(), fix)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), local)

    def test_prepare_fast_forwards_existing_worktree_when_remote_is_ahead(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="from_hand.py")
        prep = self._post("/worktree/prepare")
        self.assertTrue(prep["exists"])
        self.assertEqual(prep["head_sha"], fix)
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), fix)
        self.assertTrue((wt / "from_hand.py").exists())

    def test_prepare_reports_divergence_without_modifying_worktree(self):
        wt = self._published_worktree()
        fix = self._push_manual_fix(name="remote_side.py")
        (wt / "local_side.py").write_text("x\n")
        _sh(wt, "add", "-A")
        _sh(wt, "commit", "-m", "lokal")
        local = _sh_out(wt, "rev-parse", "HEAD")
        prep = self._post("/worktree/prepare")
        self.assertTrue(prep["branch_diverged"])
        self.assertIn(fix[:12], prep["message"])
        self.assertIn("remote_side.py", prep["message"])
        self.assertEqual(_sh_out(wt, "rev-parse", "HEAD"), local)
        self.assertEqual(self._branch_sha(), fix)

    def test_remote_heads_ignores_broken_git_file_in_cwd(self):
        """TW-233: Eine Worktree-.git-Datei mit ungültigem gitdir im Testverzeichnis stört nicht."""
        _sh(self.seed, "push", "origin", "HEAD:refs/heads/ai/probe")
        broken = self.root / "copy" / "backend"
        broken.mkdir(parents=True)
        (broken.parent / ".git").write_text("gitdir: /nonexistent/worktrees/x\n", encoding="utf-8")
        old_cwd = os.getcwd()
        os.chdir(broken)
        self.addCleanup(os.chdir, old_cwd)
        self.assertIn("refs/heads/ai/probe", _remote_heads(self.origin))

    def test_publish_failure_is_reported_as_failure(self):
        res = self._post("/worktree/prepare")
        wt = Path(res["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        _sh(self.repo, "remote", "set-url", "--push", "origin", str(self.root / "gibt-es-nicht.git"))
        pub = self._post("/worktree/publish")
        self.assertFalse(pub["success"])
        self.assertFalse(pub["pushed"])
        self.assertTrue(wt.exists())  # Worktree bleibt erhalten

    def _prepare_jakarta(self):
        marker = self.seed / self.mod.BUILD_PROFILE_FILE
        marker.parent.mkdir()
        marker.write_text("jakarta-angular\n")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build-Profil aktivieren")
        _sh(self.seed, "push", "origin", "HEAD:main")
        prepared = self._post("/worktree/prepare")
        self.assertEqual(prepared["build_profile"], "jakarta-angular")
        wt = Path(prepared["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        self.assertEqual(self._post("/worktree/status")["build_profile"], "jakarta-angular")
        return wt

    def test_eap_detection_uses_tracked_build_files(self):
        (self.seed / "build.gradle").write_text("""
        java { toolchain { languageVersion = JavaLanguageVersion.of(17) } }
        dependencies { implementation 'org.jboss.bom:jboss-eap-ee:8.1.0.GA' }
        """)
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build")
        _sh(self.seed, "push", "origin", "HEAD:main")
        health = self._post("/repo/health", detect_eap=True)
        self.assertEqual(health["eap_build"], {"java": 17, "tool": "gradle", "server": "eap", "version": "8.1.0"})

    def test_eap_detection_handles_maven_and_missing_version(self):
        pom = self.seed / "pom.xml"
        pom.write_text("""<project><properties><maven.compiler.release>11</maven.compiler.release></properties>
        <dependency><groupId>org.apache.tomcat</groupId><artifactId>tomcat-catalina</artifactId>
        <version>9.0.90</version></dependency></project>""")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build")
        self.assertEqual(self.mod._detect_eap(self.seed, "HEAD"),
                         {"tool": "maven", "java": 11, "server": "tomcat", "version": "9.0.90"})
        pom.write_text("<project/>")
        descriptor = self.seed / "src/main/webapp/WEB-INF/jboss-deployment-structure.xml"
        descriptor.parent.mkdir(parents=True)
        descriptor.write_text("<jboss-deployment-structure/>")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "JBoss")
        self.assertEqual(self.mod._detect_eap(self.seed, "HEAD"), {"tool": "maven", "java": 17, "server": "eap"})

    def test_eap_detection_prefers_explicit_profile(self):
        (self.seed / "build.gradle").write_text("plugins { id 'war' }")
        marker = self.seed / self.mod.BUILD_PROFILE_FILE
        marker.parent.mkdir()
        marker.write_text("bestand-eap\n")
        (marker.parent / "eap.json").write_text('{"tool":"gradle","java":11,"server":"eap","version":"7.4"}')
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build")
        self.assertEqual(self.mod._detect_eap(self.seed, "HEAD"),
                         {"tool": "gradle", "java": 11, "server": "eap", "version": "7.4"})

    def test_eap_publish_requires_matching_profile_and_commit_evidence(self):
        marker = self.seed / self.mod.BUILD_PROFILE_FILE
        marker.parent.mkdir()
        marker.write_text("bestand-eap\n")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build")
        _sh(self.seed, "push", "origin", "HEAD:main")
        prepared = self._post("/worktree/prepare")
        self.assertEqual(prepared["build_profile"], "bestand-eap")
        (Path(prepared["worktree_path"]) / "feature.py").write_text("f\n")
        config = {"java": 17, "tool": "gradle", "server": "eap", "version": "8.0"}
        self.enterContext(mock.patch.dict("os.environ", {"TW_BUILD_JOB_KEY_FILE": str(self.root / "key")}))
        with mock.patch.object(self.mod, "_build_job", return_value={"state": "RUNNING"}) as build:
            pending = self._post("/worktree/publish", eap_build=config)
            token = pending["build_check"]
            head = token.split(":")[0]
            self.assertIn(f"tw-verify-bestand-eap gradle 17 eap 8.0 {head}", build.call_args.args[1]["commands"][0])
            build.return_value = {"state": "DONE", "success": True, "output": f"TW_JAKARTA_VERIFIED={head}"}
            self.assertFalse(self._post("/worktree/publish-checked", build_check=token, eap_build=config)["pushed"])
            build.return_value["output"] = f"TW_EAP_VERIFIED={head}"
            self.assertTrue(self._post("/worktree/publish-checked", build_check=token, eap_build=config)["pushed"])

    def test_jakarta_build_blocks_push_until_the_checked_commit_passes(self):
        wt = self._prepare_jakarta()
        with mock.patch.object(self.mod, "_build_job", return_value={"state": "RUNNING"}) as build:
            pending = self._post("/worktree/publish")
            token = pending["build_check"]
            head = token.split(":")[0]
            self.assertFalse(pending["pushed"])
            self.assertFalse(self._post("/worktree/status")["pushed"])
            job_id, payload = build.call_args.args
            self.assertEqual(payload["cwd"], str(wt))
            self.assertEqual(payload["commands"], [f"/home/runner/bin/tw-verify-jakarta-angular {head}"])

            build.return_value = {"state": "DONE", "success": True, "output": f"TW_JAKARTA_VERIFIED={head}\nTW_VERIFY_OK"}
            published = self._post("/worktree/publish-checked", build_check=token)
            build.assert_called_with(job_id, None)
            self.assertTrue(published["pushed"], published)
            self.assertEqual(published["head_sha"], head)
            self.assertTrue(self._post("/worktree/status")["pushed"])

    def test_jakarta_build_failure_leaves_the_remote_branch_absent(self):
        self._prepare_jakarta()
        with mock.patch.object(self.mod, "_build_job", side_effect=[
            {"state": "RUNNING"},
            {"state": "DONE", "success": False, "output": ":compileJava FAILED\nTW_VERIFY_FAILED=1"},
        ]):
            pending = self._post("/worktree/publish")
            rejected = self._post("/worktree/publish-checked", build_check=pending["build_check"])
        self.assertFalse(rejected["pushed"])
        self.assertIn(":compileJava FAILED", rejected["message"])
        self.assertFalse(self._post("/worktree/status")["pushed"])

    def test_jakarta_build_cannot_publish_new_changes_or_drop_the_profile(self):
        wt = self._prepare_jakarta()
        with mock.patch.object(self.mod, "_build_job", return_value={"state": "RUNNING"}) as build:
            pending = self._post("/worktree/publish")
            (wt / self.mod.BUILD_PROFILE_FILE).unlink()
            rejected = self._post("/worktree/publish-checked", build_check=pending["build_check"])
            self.assertIn("Worktree während", rejected["message"])
            rejected = self._post("/worktree/publish")
            self.assertIn("build-profile fehlt", rejected["message"])
            self.assertFalse(self._post("/worktree/status")["pushed"])
            build.assert_called_once()

    def test_repo_without_build_profile_publishes_without_build_gate(self):
        """KIKokon selbst und APEX-Repos haben kein Build-Profil: Ablauf unverändert."""
        wt = Path(self._post("/worktree/prepare")["worktree_path"])
        (wt / "feature.py").write_text("f\n")
        with mock.patch.object(self.mod, "_build_job") as build:
            pub = self._post("/worktree/publish")
        self.assertTrue(pub["pushed"], pub)
        self.assertNotIn("build_check", pub)
        build.assert_not_called()

    def test_publish_without_changes_fails(self):
        self._post("/worktree/prepare")
        self.assertFalse(self._post("/worktree/publish")["success"])

    def test_direct_approve_is_disabled(self):
        res = self._post("/worktree/approve")
        self.assertFalse(res["success"])
        self.assertIn("Pull-Request", res["message"])

    def test_repo_health_warns_about_unpushed_main_and_migration_collisions(self):
        (self.repo / "local.py").write_text("l\n")
        _sh(self.repo, "add", "-A")
        _sh(self.repo, "commit", "-m", "nur lokal")
        for slug in ("tw-1", "tw-2"):
            h = _FakeHandler("/worktree/prepare", {"repo_path": str(self.repo), "slug": slug, "branch": f"ai/{slug}"})
            self.mod.handle_post(h)
            wt = Path(h.json()["worktree_path"])
            mig = wt / "backend" / "apps" / "x" / "migrations"
            mig.mkdir(parents=True)
            (mig / f"0005_{slug.replace('-', '')}.py").write_text("#\n")
        h = _FakeHandler("/repo/health", {"repo_path": str(self.repo)})
        self.mod.handle_post(h)
        health = h.json()
        self.assertEqual(health["local_ahead"], 1)
        self.assertFalse(health["ok"])
        self.assertTrue(any("ungepushte" in w for w in health["warnings"]))
        self.assertTrue(any("0005" in w and "ai/tw-1" in w and "ai/tw-2" in w for w in health["warnings"]))
        self.assertEqual(len(health["worktrees"]), 2)

    def test_repo_health_reports_build_profile_of_base_branch(self):
        """TW-230: /repo/health meldet das versionierte Profil von origin/<base> zurück."""
        health = self._post("/repo/health")
        self.assertEqual(health["build_profile"], "")
        self.assertNotIn("build_profile_error", health)
        marker = self.seed / self.mod.LEGACY_BUILD_PROFILE_FILE
        marker.parent.mkdir()
        marker.write_text("jakarta-angular\n")
        _sh(self.seed, "add", "-A")
        _sh(self.seed, "commit", "-m", "Build-Profil (Altpfad)")
        _sh(self.seed, "push", "origin", "HEAD:main")
        self.assertEqual(self._post("/repo/health")["build_profile"], "jakarta-angular")
        marker.write_text("unbekannt\n")
        _sh(self.seed, "commit", "-am", "kaputtes Profil")
        _sh(self.seed, "push", "origin", "HEAD:main")
        broken = self._post("/repo/health")
        self.assertNotIn("build_profile", broken)
        self.assertIn("Ungültiges Build-Profil", broken["build_profile_error"])


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class WorkerExecuteAttachmentsTests(SimpleTestCase):
    """/execute mit attachments: Dateien schreiben, Links ersetzen, sauber weiterreichen."""

    PNG = b"\x89PNG\r\n\x1a\nbild"
    ATT_ID = "0b6c1d2e-3f40-4a5b-8c6d-7e8f90a1b2c3"

    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "ai-taskmanager"
        self.repo.mkdir()
        self.mod.ALLOWED_REPO_ROOTS = (self.root,)
        self.enterContext(mock.patch.dict(os.environ, {"WORKER_TOKEN": TEST_WORKER_TOKEN}))

    def tearDown(self):
        self.tmp.cleanup()

    def _body(self, **extra):
        body = {
            "cli": "claude",
            "read_only": False,
            "prompt": f"Fehler siehe ![s](/api/v1/tasks/attachments/{self.ATT_ID}/file) und "
                      f"http://pi:3000/api/v1/tasks/attachments/{self.ATT_ID}/file",
            "timeout_sec": 60,
            "attachments": [{
                "id": self.ATT_ID, "filename": "../../etc/Screen shot.png",
                "content_type": "image/png", "data_b64": base64.b64encode(self.PNG).decode(),
            }],
        }
        body.update(extra)
        return body

    def test_materialize_writes_files_replaces_links_and_excludes(self):
        git_dir = self.repo / ".git"
        (git_dir / "info").mkdir(parents=True)
        with mock.patch.object(self.mod, "_git_common_dir", return_value=git_dir):
            body, run_dir = self.mod.materialize_attachments(self._body(cwd=str(self.repo)))
        self.assertNotIn("attachments", body)
        files = list(run_dir.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), self.PNG)
        self.assertEqual(files[0].name, "01-Screen_shot.png")
        self.assertTrue(run_dir.resolve().is_relative_to((self.repo / ".kikokon" / "attachments").resolve()))
        rel = files[0].resolve().relative_to(self.repo).as_posix()
        self.assertNotIn("/api/v1/tasks/attachments", body["prompt"])
        self.assertEqual(body["prompt"].count(rel), 3)  # zwei Links + Hinweisblock
        self.assertIn("Bildanhänge", body["prompt"])
        self.assertIn(".kikokon/", (git_dir / "info" / "exclude").read_text().splitlines())
        # zweiter Lauf trägt nicht doppelt ein
        with mock.patch.object(self.mod, "_git_common_dir", return_value=git_dir):
            self.mod.materialize_attachments(self._body(cwd=str(self.repo)))
        self.assertEqual((git_dir / "info" / "exclude").read_text().count(".kikokon/"), 1)

    def test_safe_attachment_name_blocks_traversal(self):
        for raw in ("../../x.png", "..\\..\\x.png", "/etc/passwd", ".bashrc", ""):
            name = self.mod.safe_attachment_name(raw, 3)
            self.assertNotIn("/", name)
            self.assertNotIn("\\", name)
            self.assertTrue(name.startswith("03-"))
            self.assertNotEqual(name[3:4], ".")

    def test_without_cwd_uses_temp_dir_and_absolute_paths(self):
        with mock.patch.object(self.mod.tempfile, "gettempdir", return_value=str(self.root / "tmp")):
            body, run_dir = self.mod.materialize_attachments(self._body())
        path = next(run_dir.iterdir())
        self.assertTrue(path.is_absolute())
        self.assertIn(str(path), body["prompt"])

    def test_read_only_attachments_are_kept_outside_the_repository(self):
        for mode in ({"read_only": True}, {}):
            body = self._body(cwd=str(self.repo))
            del body["read_only"]
            body.update(mode)
            with self.subTest(mode=mode), \
                    mock.patch.object(self.mod.tempfile, "gettempdir", return_value=str(self.root / "tmp")), \
                    mock.patch.object(self.mod, "ensure_git_exclude") as exclude:
                new_body, run_dir = self.mod.materialize_attachments(body)
                path = next(run_dir.iterdir())
                self.assertTrue(path.is_relative_to(self.root / "tmp"))
                self.assertIn(str(path), new_body["prompt"])
                self.assertEqual(new_body["cwd"], str(self.repo))
                exclude.assert_not_called()

    def test_invalid_data_is_skipped_without_files(self):
        body = self._body(cwd=str(self.repo))
        body["attachments"][0]["data_b64"] = "***kein base64***"
        with mock.patch.object(self.mod, "_git_common_dir", return_value=None):
            new_body, run_dir = self.mod.materialize_attachments(body)
        self.assertIsNone(run_dir)
        self.assertNotIn("attachments", new_body)
        self.assertNotIn("Bildanhänge", new_body["prompt"])

    def test_handle_post_passes_body_to_original_agent_and_cleans_up(self):
        seen = {}
        mod = self.mod

        class Handler(_FakeHandler):
            def do_POST(inner):
                # Original-Agent: Hook wird erneut aufgerufen und reicht durch
                self_return = mod.handle_post(inner)
                seen["hook"] = self_return
                length = int(inner.headers["Content-Length"])
                seen["body"] = json.loads(inner.rfile.read(length))
                seen["files"] = list((self.repo / ".kikokon" / "attachments").rglob("*.png"))

        handler = Handler("/execute", self._body(cwd=str(self.repo)))
        with mock.patch.object(self.mod, "_git_common_dir", return_value=None):
            self.assertTrue(self.mod.handle_post(handler))
        self.assertFalse(seen["hook"])
        self.assertNotIn("attachments", seen["body"])
        self.assertEqual(len(seen["files"]), 1)
        self.assertIn(".kikokon/attachments/", seen["body"]["prompt"])
        self.assertNotIn("../", seen["body"]["prompt"])
        self.assertEqual(list((self.repo / ".kikokon" / "attachments").rglob("*.png")), [])

    def test_handle_post_codex_uses_rewritten_prompt(self):
        captured = {}

        def fake_codex(body, cli_environment):
            captured["body"] = body
            captured["exists"] = any((self.repo / ".kikokon" / "attachments").rglob("*.png"))
            return 200, {"success": True, "output": "ok"}

        handler = _FakeHandler("/execute", self._body(cli="codex", cwd=str(self.repo)))
        handler.cli_environment = _load_agent().cli_environment
        with mock.patch.object(self.mod, "codex_execute", side_effect=fake_codex), \
                mock.patch.object(self.mod, "_git_common_dir", return_value=None):
            self.assertTrue(self.mod.handle_post(handler))
        self.assertEqual(handler.status, 200)
        self.assertTrue(captured["exists"])
        self.assertNotIn("attachments", captured["body"])
        self.assertNotIn("/api/v1/tasks/attachments", captured["body"]["prompt"])
        self.assertEqual(list((self.repo / ".kikokon" / "attachments").rglob("*.png")), [])

    @skipUnless(hasattr(os, "mkfifo") and shutil.which("git"), "braucht Linux und git")
    def test_ensure_git_exclude_neither_waits_for_a_pipe_nor_follows_a_link(self):
        foreign = self.repo / "fremd"
        foreign.write_text("bleibt")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        for plant in (os.mkfifo, lambda path: path.symlink_to(foreign)):
            exclude.unlink(missing_ok=True)
            plant(exclude)
            self.assertFalse(self.mod.ensure_git_exclude(self.repo))
        self.assertEqual(foreign.read_text(), "bleibt")

    def test_ensure_git_exclude_real_repo(self):
        import shutil as _sh
        import subprocess as _sp
        if not _sh.which("git"):
            self.skipTest("git fehlt")
        _sp.run(["git", "init", "-q", str(self.repo)], check=True)
        self.assertTrue(self.mod.ensure_git_exclude(self.repo))
        exclude = (self.repo / ".git" / "info" / "exclude").read_text()
        self.assertIn(".kikokon/", exclude.splitlines())


class ReadableRepoFileTests(SimpleTestCase):
    """/repo/read-files: ganzes Repo lesbar (Konzept-Repo-Kontext), Geheimnisse nie."""

    @private_only("scripts/imac_worker_preview_routes.py")
    def test_allowlist(self):
        mod = _load()
        for ok in (
            "backend/apps/tasks/models.py", "README.md", "docker/docker-compose.yml", "Dockerfile",
            "custom_components/solar/sensor.py", ".env.example", "frontend/src/App.tsx", "docs/handbuch.txt",
            "src/main/java/app/System.java", "apex/seite.apx",
        ):
            self.assertTrue(mod._readable_repo_file(ok), ok)
        for bad in (
            ".env", "backend/.env.prod", "certs/server.key", "id_rsa", "data/db.sqlite3", "secrets.yaml",
            "config/credentials.json", "../etc/passwd", "/abs.py", "node_modules/x/index.js", "logo.png",
            "api_token.txt",
        ):
            self.assertFalse(mod._readable_repo_file(bad), bad)


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class StdinPromptPatchTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load()

    def test_large_claude_prompt_is_taken_out_of_argv(self):
        big = "ä" * 60000  # 120000 Bytes
        args, prompt = self.mod.split_large_prompt(["/usr/bin/claude", "-p", big, "--output-format", "json"])
        self.assertEqual(args, ["/usr/bin/claude", "-p", "--output-format", "json"])
        self.assertEqual(prompt, big)

    def test_small_prompts_and_other_programs_stay_unchanged(self):
        small = ["/usr/bin/claude", "-p", "Hallo"]
        self.assertEqual(self.mod.split_large_prompt(small), (small, None))
        other = ["git", "commit", "-m", "x" * 200000]
        self.assertEqual(self.mod.split_large_prompt(other), (other, None))
        self.assertEqual(self.mod.split_large_prompt("claude -p x"), ("claude -p x", None))

    def test_patch_is_installed_once(self):
        import subprocess as sp

        self.assertTrue(getattr(sp.Popen.__init__, "_tw_stdin_prompt", False))
        _load()
        self.assertTrue(getattr(sp.Popen.__init__, "_tw_stdin_prompt", False))

    @skipUnless(sys.platform.startswith("linux"), "MAX_ARG_STRLEN gilt nur unter Linux")
    def test_real_run_with_200kb_prompt_goes_through_stdin(self):
        import os
        import subprocess as sp

        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude"
            fake.write_text("#!/bin/sh\nwc -c\n", encoding="utf-8")
            os.chmod(fake, 0o755)
            big = "x" * 200000
            res = sp.run([str(fake), "-p", big], capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "200000")


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class WorktreeDiffTests(SimpleTestCase):
    def test_diff_shows_only_branch_changes_not_newer_main(self):
        import subprocess as sp

        mod = _load()

        def git(cwd, *args):
            sp.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True, capture_output=True)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin, repo = root / "origin.git", root / "repo"
            git(root, "init", "--bare", "-b", "main", str(origin))
            git(root, "clone", str(origin), str(repo))
            (repo / "a.txt").write_text("eins\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "init")
            git(repo, "push", "origin", "main")
            wt = mod.worktree_path(repo, "tw-1")
            git(repo, "worktree", "add", "-b", "ai/tw-1", str(wt), "origin/main")
            (wt / "a.txt").write_text("eins\nvom Task\n", encoding="utf-8")
            (repo / "main.txt").write_text("neu in main\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "main weiter")
            git(repo, "push", "origin", "main")
            git(repo, "fetch", "origin")
            status = mod.worktree_status_git(repo, "tw-1", "ai/tw-1", "main")
        self.assertIn("+vom Task", status["diff"])
        self.assertNotIn("main.txt", status["diff"])
        self.assertEqual(status["behind"], 1)

    def test_changed_files_includes_new_deleted_renamed_old_and_new_and_untracked(self):
        import subprocess as sp

        mod = _load()

        def git(cwd, *args):
            sp.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True, capture_output=True)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin, repo = root / "origin.git", root / "repo"
            git(root, "init", "--bare", "-b", "main", str(origin))
            git(root, "clone", str(origin), str(repo))
            (repo / "frontend").mkdir()
            (repo / "backend").mkdir()
            (repo / "frontend" / "move_commit.ts").write_text("export const a = 1;\n", encoding="utf-8")
            (repo / "frontend" / "move_staged.ts").write_text("export const b = 2;\n", encoding="utf-8")
            (repo / "backend" / "remove_me.py").write_text("x = 1\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "init")
            git(repo, "push", "origin", "main")

            wt = mod.worktree_path(repo, "tw-711")
            git(repo, "worktree", "add", "-b", "ai/tw-711", str(wt), "origin/main")

            # Committed rename from frontend -> backend + committed delete + committed add
            git(wt, "mv", "frontend/move_commit.ts", "backend/move_commit.ts")
            git(wt, "rm", "backend/remove_me.py")
            (wt / "backend" / "added.py").write_text("y = 2\n", encoding="utf-8")
            git(wt, "add", ".")
            git(wt, "commit", "-m", "task changes")

            # Staged rename + untracked file
            git(wt, "mv", "frontend/move_staged.ts", "backend/move_staged.ts")
            (wt / "frontend" / "untracked.tsx").write_text("export const U = () => null;\n", encoding="utf-8")

            status = mod.worktree_status_git(repo, "tw-711", "ai/tw-711", "main")
        self.assertTrue(status.get("changed_files_available"))
        self.assertEqual(
            set(status["changed_files"]),
            {
                "frontend/move_commit.ts",
                "backend/move_commit.ts",
                "backend/remove_me.py",
                "backend/added.py",
                "frontend/move_staged.ts",
                "backend/move_staged.ts",
                "frontend/untracked.tsx",
            },
        )

    def test_link_to_another_worktree_of_the_repo_is_not_this_worktree(self):
        mod = _load()
        place = Path("/repos/.kikokon-worktrees/repo-tw-1")
        main = Path("/repos/repo")
        for target, expected in ((place, True), (main, False)):
            def resolve(path, strict=False, target=target):
                return target if path == place else path

            def git(cwd, args, timeout=60, env=None, target=target):
                lines = [target, main / ".git"] if "--show-toplevel" in args else [main / ".git"]
                return 0, "\n".join(map(str, lines)), ""

            with self.subTest(target=target), mock.patch.object(Path, "resolve", resolve), \
                 mock.patch.object(mod, "_git", side_effect=git):
                self.assertEqual(mod._is_worktree_of(main, place), expected)

    def test_file_in_place_of_the_worktree_folder_is_unclear(self):
        mod = _load()
        with mock.patch.object(Path, "lstat", side_effect=NotADirectoryError):
            self.assertTrue(mod._lies_there(Path("/repos/.threadweaver-worktrees/repo-tw-1")))

    def test_changed_files_marks_unavailable_when_git_diff_or_status_fails_preview_routes(self):
        mod = _load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            wt = mod.worktree_path(repo, "tw-711")
            wt.mkdir(parents=True)

            # Fall 1: git diff schlägt fehl, git status liefert noch eine offene Datei
            def fake_git_diff_fails(cwd, args, timeout=60, env=None):
                if args[:1] == ["diff"] and "--name-only" in args:
                    return 128, "", "fatal: bad revision"
                if args[:1] == ["status"]:
                    return 0, "?? frontend/only_open.tsx\0", ""
                if args[:1] == ["rev-parse"]:
                    return 0, "a" * 40 + "\n", ""
                return 0, "", ""

            with mock.patch.object(mod, "_git", side_effect=fake_git_diff_fails), \
                 mock.patch.object(mod, "_is_worktree_of", return_value=True), \
                 mock.patch.object(mod, "_remote_branch_sha", return_value=""), \
                 mock.patch.object(mod, "_build_profile", return_value=""):
                status = mod.worktree_status_git(repo, "tw-711", "ai/tw-711", "main")
            self.assertFalse(status.get("changed_files_available"))
            self.assertEqual(status["changed_files"], [])
            self.assertTrue(status["has_changes"])

            # Fall 2: git status schlägt fehl, git diff liefert noch eine committete Datei
            def fake_git_status_fails(cwd, args, timeout=60, env=None):
                if args[:1] == ["diff"] and "--name-only" in args:
                    return 0, "backend/committed.py\0", ""
                if args[:1] == ["status"]:
                    return 128, "", "fatal: index file corrupt"
                if args[:1] == ["rev-parse"]:
                    return 0, "a" * 40 + "\n", ""
                return 0, "", ""

            with mock.patch.object(mod, "_git", side_effect=fake_git_status_fails), \
                 mock.patch.object(mod, "_is_worktree_of", return_value=True), \
                 mock.patch.object(mod, "_remote_branch_sha", return_value=""), \
                 mock.patch.object(mod, "_build_profile", return_value=""):
                status = mod.worktree_status_git(repo, "tw-711", "ai/tw-711", "main")
            self.assertFalse(status.get("changed_files_available"))
            self.assertEqual(status["changed_files"], [])
            self.assertTrue(status["has_changes"])

    def test_changed_files_marks_unavailable_when_git_diff_or_status_fails_agent_fallback(self):
        agent = _load_agent()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            wt = agent._worktree_path(repo, "tw-711")
            wt.mkdir(parents=True)

            def completed(code, out="", err=""):
                return subprocess.CompletedProcess(["git"], code, out, err)

            # Fall 1: git diff schlägt fehl, git status liefert noch eine offene Datei
            def fake_diff_fails(cwd, args, timeout=30):
                if args[:1] == ["diff"] and "--name-only" in args:
                    return completed(128, "", "fatal: bad revision")
                if args[:1] == ["status"]:
                    return completed(0, "?? frontend/only_open.tsx\0", "")
                return completed(0, "", "")

            with mock.patch.object(agent, "_current_branch", return_value="main"), \
                 mock.patch.object(agent, "_run_git", side_effect=fake_diff_fails):
                status = agent.worktree_status_payload(repo, "ai/tw-711", "tw-711")
            self.assertFalse(status.get("changed_files_available"))
            self.assertEqual(status["changed_files"], [])
            self.assertTrue(status["has_changes"])

            # Fall 2: git status schlägt fehl, git diff liefert noch eine committete Datei
            def fake_status_fails(cwd, args, timeout=30):
                if args[:1] == ["diff"] and "--name-only" in args:
                    return completed(0, "backend/committed.py\0", "")
                if args[:1] == ["status"]:
                    return completed(128, "", "fatal: index file corrupt")
                return completed(0, "", "")

            with mock.patch.object(agent, "_current_branch", return_value="main"), \
                 mock.patch.object(agent, "_run_git", side_effect=fake_status_fails):
                status = agent.worktree_status_payload(repo, "ai/tw-711", "tw-711")
            self.assertFalse(status.get("changed_files_available"))
            self.assertEqual(status["changed_files"], [])
            self.assertTrue(status["has_changes"])


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class CheckEnvTests(SimpleTestCase):
    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.wt = Path(self.tmp.name)
        (self.wt / "backend").mkdir()
        (self.wt / "backend" / "requirements.txt").write_text("Django\n", encoding="utf-8")
        (self.wt / "frontend").mkdir()
        (self.wt / "frontend" / "package.json").write_text("{}", encoding="utf-8")
        (self.wt / "frontend" / "package-lock.json").write_text("{}", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_prefers_requirements_lock_for_check_environment(self):
        lock = self.wt / "backend" / "requirements.lock"
        lock.write_text("Django==5.2.20 --hash=sha256:" + "a" * 64 + "\n")
        with mock.patch.object(self.mod, "_python_env", return_value=(None, "")) as install, \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.object(self.mod.shutil, "which", return_value=None):
            self.mod.prepare_check_env(self.wt)
        install.assert_called_once_with(lock)

    def test_venv_goes_first_in_path_and_npm_ci_runs_in_worktree(self):
        venv_bin = self.wt / "venv-bin"
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(self.mod, "_python_env", return_value=(venv_bin, "Python-venv bereit")), \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/npm"), \
             mock.patch.object(self.mod.subprocess, "run", return_value=done) as run:
            env, notes = self.mod.prepare_check_env(self.wt)
        self.assertTrue(env["PATH"].startswith(str(venv_bin)))
        self.assertEqual(run.call_args.args[0][:2], ["npm", "ci"])
        self.assertIn("--ignore-scripts", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["cwd"], str(self.wt / "frontend"))
        self.assertIn("Node-Abhängigkeiten installiert", notes)

    def test_npm_install_without_lockfile_ignores_scripts(self):
        (self.wt / "frontend" / "package-lock.json").unlink()
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(self.mod, "_python_env", return_value=(None, "")), \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/npm"), \
             mock.patch.object(self.mod.subprocess, "run", return_value=done) as run:
            self.mod.prepare_check_env(self.wt)
        self.assertEqual(run.call_args.args[0][:2], ["npm", "install"])
        self.assertIn("--ignore-scripts", run.call_args.args[0])

    @skipUnless(shutil.which("npm"), "npm nicht vorhanden")
    @needs_real_npm
    def test_npm_preparation_does_not_execute_postinstall(self):
        fe = self.wt / "frontend"
        package = {
            "name": "tw-install-probe", "version": "1.0.0",
            "scripts": {"postinstall": "node -e \"require('fs').writeFileSync('postinstall-ran', 'yes')\""},
        }
        (fe / "package.json").write_text(json.dumps(package), encoding="utf-8")
        (fe / "package-lock.json").write_text(json.dumps({
            "name": package["name"], "version": package["version"], "lockfileVersion": 3,
            "packages": {"": {"name": package["name"], "version": package["version"], "hasInstallScript": True}},
        }), encoding="utf-8")
        (fe / ".npmrc").write_text("ignore-scripts=false\n", encoding="utf-8")
        with mock.patch.object(self.mod, "_python_env", return_value=(None, "")), \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.dict(os.environ, {"npm_config_cache": str(self.wt / "npm-cache"), "npm_config_offline": "true"}):
            for lockfile in (True, False):
                with self.subTest(lockfile=lockfile):
                    if not lockfile:
                        (fe / "package-lock.json").unlink()
                    _, notes = self.mod.prepare_check_env(self.wt)
                    self.assertIn("Node-Abhängigkeiten installiert", notes)
                    self.assertFalse((fe / "postinstall-ran").exists())
                    shutil.rmtree(fe / "node_modules", ignore_errors=True)
                    (fe / "postinstall-ran").unlink(missing_ok=True)

    @skipUnless(shutil.which("npm"), "npm nicht vorhanden")
    @needs_real_npm
    def test_npm_preparation_does_not_execute_git_dependency_prepare(self):
        source = self.wt / "git-package"
        source.mkdir()
        marker = self.wt / "prepare-ran"
        (source / "package.json").write_text(json.dumps({
            "name": "tw-prepare-probe", "version": "1.0.0",
            "scripts": {"prepare": f"node -e \"require('fs').writeFileSync('{marker}', 'yes')\""},
        }), encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=source, check=True)
        subprocess.run(["git", "add", "package.json"], cwd=source, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "probe"],
                       cwd=source, check=True)
        fe = self.wt / "frontend"
        (fe / "package-lock.json").unlink()
        (fe / "package.json").write_text(json.dumps({
            "name": "tw-install-probe", "version": "1.0.0",
            "dependencies": {"tw-prepare-probe": f"git+{source.as_uri()}"},
        }), encoding="utf-8")
        with mock.patch.object(self.mod, "_python_env", return_value=(None, "")), \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.dict(os.environ, {"npm_config_cache": str(self.wt / "npm-cache"), "npm_config_offline": "true"}):
            _, notes = self.mod.prepare_check_env(self.wt)
        self.assertFalse(marker.exists())
        self.assertTrue(any("Node-Abhängigkeiten installiert" == note or "npm-Installation fehlgeschlagen" in note for note in notes))

    def test_existing_node_modules_are_reused_and_errors_are_not_fatal(self):
        (self.wt / "frontend" / "node_modules").mkdir()
        with mock.patch.object(self.mod, "_python_env", side_effect=RuntimeError("kaputt")), \
             mock.patch.object(self.mod, "_python_shim", return_value=None), \
             mock.patch.object(self.mod.subprocess, "run") as run:
            env, notes = self.mod.prepare_check_env(self.wt)
        run.assert_not_called()
        self.assertTrue(any("nicht vorbereitet" in n for n in notes))
        self.assertTrue(any("vorhanden" in n for n in notes))

    def test_python_shim_gives_up_quietly_when_the_cache_is_read_only(self):
        """TW-164: Ein schreibgeschützter Cache bricht die Vorbereitung nicht ab."""
        which = lambda name: None if name == "python" else "/usr/bin/python3"
        with mock.patch.object(self.mod.shutil, "which", side_effect=which), \
             mock.patch.object(self.mod.Path, "mkdir", side_effect=PermissionError("read-only")):
            self.assertIsNone(self.mod._python_shim())
        with mock.patch.object(self.mod.shutil, "which", side_effect=which), \
             mock.patch.object(self.mod, "CHECK_ENV_CACHE", self.wt / "cache"), \
             mock.patch.object(self.mod.Path, "symlink_to", side_effect=OSError("kein Symlink")):
            self.assertIsNone(self.mod._python_shim())
        with mock.patch.object(self.mod.shutil, "which", side_effect=which), \
             mock.patch.object(self.mod, "CHECK_ENV_CACHE", self.wt / "cache"):
            shim = self.mod._python_shim()
        self.assertTrue((shim / "python").is_symlink())

    def test_without_cwd_nothing_is_installed(self):
        with mock.patch.object(self.mod, "_python_shim", return_value=None):
            env, notes = self.mod.prepare_check_env(None)
        self.assertEqual(notes, [])

    def test_python_env_includes_stdout_in_venv_and_pip_diagnostics(self):
        """TW-317: Debian meldet fehlendes ensurepip auf stdout statt stderr."""
        req = self.wt / "backend" / "requirements.txt"
        cache = self.wt / "cache"
        ensurepip_msg = (
            "The virtual environment was not created successfully because ensurepip is not\n"
            "available.  On Debian/Ubuntu systems, you need to install the python3-venv\n"
            "package using the following command.\n\n    apt install python3.13-venv\n"
        )
        with mock.patch.object(self.mod, "CHECK_ENV_CACHE", cache), \
             mock.patch.object(self.mod, "_python_executable", return_value="/usr/bin/python3"), \
             mock.patch.object(self.mod, "_run", return_value=(1, ensurepip_msg, "")):
            bin_dir, note = self.mod._python_env(req)
        self.assertIsNone(bin_dir)
        self.assertIn("ensurepip is not", note)
        self.assertIn("apt install python3.13-venv", note)
        digest = hashlib.sha256(req.read_bytes()).hexdigest()[:12]
        self.assertFalse((cache / "venvs" / f"py-{digest}").exists())

        with mock.patch.object(self.mod, "CHECK_ENV_CACHE", cache), \
             mock.patch.object(self.mod, "_python_executable", return_value="/usr/bin/python3"), \
             mock.patch.object(self.mod, "_run", side_effect=[
                 (0, "", ""),
                 (1, "ERROR: Could not find a version on stdout", "stderr warning"),
             ]):
            bin_dir, note = self.mod._python_env(req)
        self.assertIsNone(bin_dir)
        self.assertIn("Could not find a version on stdout", note)
        self.assertIn("stderr warning", note)
        self.assertFalse((cache / "venvs" / f"py-{digest}").exists())

    def test_python_preparation_blocks_explicit_source_build_hooks(self):
        req = self.wt / "backend" / "requirements.txt"
        source = self.wt / "source-package"
        source.mkdir()
        marker = self.wt / "build-hook-ran"
        (source / "pyproject.toml").write_text(
            '[build-system]\nrequires = []\nbuild-backend = "probe"\nbackend-path = ["."]\n',
            encoding="utf-8",
        )
        (source / "probe.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
            encoding="utf-8",
        )
        req.write_text(f"{source}\n", encoding="utf-8")
        with mock.patch.object(self.mod, "CHECK_ENV_CACHE", self.wt / "cache"), \
             mock.patch.object(self.mod, "_python_executable", return_value=sys.executable), \
             mock.patch.dict(os.environ, {"PIP_NO_INDEX": "1", "PIP_CONFIG_FILE": os.devnull}):
            bin_dir, note = self.mod._python_env(req)
        self.assertIsNone(bin_dir)
        self.assertIn("pip install fehlgeschlagen", note)
        self.assertFalse(marker.exists())

    def test_python_preparation_installs_local_wheel(self):
        req = self.wt / "backend" / "requirements.txt"
        wheel = self.wt / "tw_probe-1.0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("tw_probe.py", "VALUE = 42\n")
            archive.writestr("tw_probe-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: tw-probe\nVersion: 1.0\n")
            archive.writestr("tw_probe-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            archive.writestr("tw_probe-1.0.dist-info/RECORD", "")
        req.write_text(f"{wheel}\n", encoding="utf-8")
        with mock.patch.object(self.mod, "CHECK_ENV_CACHE", self.wt / "cache"), \
             mock.patch.object(self.mod, "_python_executable", return_value=sys.executable), \
             mock.patch.dict(os.environ, {"PIP_NO_INDEX": "1", "PIP_CONFIG_FILE": os.devnull}):
            bin_dir, note = self.mod._python_env(req)
        self.assertIsNotNone(bin_dir, note)
        result = subprocess.run([str(bin_dir / "python"), "-c", "import tw_probe; print(tw_probe.VALUE)"],
                                check=True, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "42")

    def test_python_env_prefers_worker_python_and_rebuilds_on_interpreter_change(self):
        req = self.wt / "backend" / "requirements.txt"
        cache = self.wt / "cache"
        tools = self.wt / "tools"
        py_bin = tools / "python" / "bin" / "python3"
        py_bin.parent.mkdir(parents=True)
        py_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        py_bin.chmod(0o755)

        digest = hashlib.sha256(req.read_bytes()).hexdigest()[:12]
        venv = cache / "venvs" / f"py-{digest}"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python").write_text("", encoding="utf-8")
        (venv / "bin" / "pip").write_text("", encoding="utf-8")
        # Veralteter Cache-Marker vom System-Python muss zum Neuaufbau mit Python 3.12 führen
        (venv / ".ready").write_text(f"{digest}:/usr/bin/python3", encoding="utf-8")

        calls = []

        def fake_run(cmd, timeout=120, env=None):
            calls.append(cmd)
            if "-m" in cmd and "venv" in cmd:
                (venv / "bin").mkdir(parents=True, exist_ok=True)
                (venv / "bin" / "python").write_text("", encoding="utf-8")
                (venv / "bin" / "pip").write_text("", encoding="utf-8")
            return 0, "", ""

        with mock.patch.dict(os.environ, {"TW_TOOLS_DIR": str(tools)}, clear=False), \
             mock.patch.object(self.mod, "CHECK_ENV_CACHE", cache), \
             mock.patch.object(self.mod, "_run", side_effect=fake_run):
            os.environ.pop("TW_PYTHON_BIN", None)
            bin_dir, note = self.mod._python_env(req)
            self.assertEqual(bin_dir, venv / "bin")
            self.assertIn("neu angelegt", note)
            self.assertEqual(calls[0][0], str(py_bin))
            self.assertIn("--only-binary=:all:", calls[1])
            # Zweiter Lauf verwendet den fertigen Cache ohne erneutes venv/pip
            bin_dir2, note2 = self.mod._python_env(req)
            self.assertEqual(bin_dir2, venv / "bin")
            self.assertIn("bereit", note2)
            self.assertEqual(len(calls), 2)

    def test_python_shim_replaces_stale_system_symlink_with_worker_python(self):
        tools = self.wt / "tools"
        py_bin = tools / "python" / "bin" / "python3"
        py_bin.parent.mkdir(parents=True)
        py_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        py_bin.chmod(0o755)
        cache = self.wt / "cache"
        (cache / "bin").mkdir(parents=True)
        (cache / "bin" / "python").symlink_to("/usr/bin/python3")

        with mock.patch.dict(os.environ, {"TW_TOOLS_DIR": str(tools)}), \
             mock.patch.object(self.mod, "CHECK_ENV_CACHE", cache), \
             mock.patch.object(self.mod.shutil, "which", side_effect=lambda name: None if name == "python" else "/usr/bin/python3"):
            shim = self.mod._python_shim()
        self.assertEqual(shim, cache / "bin")
        self.assertEqual(os.readlink(shim / "python"), str(py_bin))

    def test_install_imac_python_script_validates_checksum_and_is_idempotent(self):
        script = MODULE_PATH.parent / "install-worker-python.sh"
        self.assertTrue(script.is_file())
        payload_root = self.wt / "archive-src"
        bin_dir = payload_root / "python" / "bin"
        bin_dir.mkdir(parents=True)
        fake_py = bin_dir / "python3"
        fake_py.write_text(
            "#!/usr/bin/env python3\n"
            "import os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "if args == ['--version']:\n"
            "    print('Python 3.12.9')\n"
            "elif args[:2] == ['-m', 'ensurepip']:\n"
            "    print('pip 24.3.1')\n"
            "elif args[:3] == ['-m', 'venv', '--help']:\n"
            "    print('usage: venv')\n"
            "elif len(args) == 3 and args[:2] == ['-m', 'venv']:\n"
            "    vbin = pathlib.Path(args[2]) / 'bin'\n"
            "    vbin.mkdir(parents=True, exist_ok=True)\n"
            "    for name in ('python', 'pip'):\n"
            "        p = vbin / name\n"
            "        p.write_text('#!/bin/sh\\necho ok\\n', encoding='utf-8')\n"
            "        p.chmod(0o755)\n",
            encoding="utf-8",
        )
        fake_py.chmod(0o755)
        archive = self.wt / "cpython-3.12.9.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            tf.add(payload_root / "python", arcname="python")
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        tools = self.wt / "opt"

        bad = subprocess.run(
            ["bash", str(script)],
            env={**os.environ, "TW_TOOLS_DIR": str(tools), "TW_PYTHON_URL": archive.as_uri(), "TW_PYTHON_SHA256": "0" * 64},
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse((tools / "python").exists())

        ok = subprocess.run(
            ["bash", str(script)],
            env={**os.environ, "TW_TOOLS_DIR": str(tools), "TW_PYTHON_URL": archive.as_uri(), "TW_PYTHON_SHA256": sha},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
        self.assertIn("Python 3.12.9", ok.stdout)
        self.assertTrue((tools / "python" / "bin" / "python3").is_file())
        self.assertEqual((tools / "python" / ".tw-version").read_text(encoding="utf-8").strip(), "3.12.9")

        # Zweiter Lauf ohne TW_PYTHON_URL erkennt die installierte Toolchain sofort als bereit
        second = subprocess.run(
            ["bash", str(script)],
            env={**os.environ, "TW_TOOLS_DIR": str(tools)},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
        self.assertEqual(second.stdout.strip(), "")
