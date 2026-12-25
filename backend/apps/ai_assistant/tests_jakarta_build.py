"""TW-204: Prüf-Befehl tw-verify-jakarta-angular und Build-Gate vor der PR-Erstellung.

Das Beispiel-Repo entsteht temporär (Pilot-Repo existiert noch nicht). JDK, Node.js und Gradle
werden durch Stub-Programme ersetzt, damit der Test ohne Downloads läuft; geprüft wird der
Vertrag des Skripts: Toolchain-Check, Wrapper mit fester Version + Prüfsumme, `npm ci` aus dem
Lockfile, `./gradlew check war` und das Erfolgskennzeichen für genau den geprüften Commit.
"""
import os
import subprocess
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from apps.ai_assistant.tests_worker_preview_routes import (
    MODULE_PATH, TEST_WORKER_TOKEN, _FakeHandler, _load, _remote_heads, _sh,
)
from config.private_markers import private_only

SCRIPTS = MODULE_PATH.parent
VERIFY = SCRIPTS / "tw-verify-jakarta-angular"
GRADLE_PROPS = (
    "distributionBase=GRADLE_USER_HOME\n"
    "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.14.3-bin.zip\n"
    f"distributionSha256Sum={'a' * 64}\n"
)


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _fake_tools(root: Path) -> Path:
    tools = root / "opt"
    _exe(tools / "jdk-21/bin/javac", 'echo "javac 21.0.9"')
    _exe(tools / "jdk-21/bin/java", "true")
    (tools / "jdk-21/release").write_text('JAVA_VERSION="21.0.9"\n', encoding="utf-8")
    _exe(tools / "node/bin/node", 'echo "v22.24.0"')
    # npm protokolliert seine Aufrufe; ohne Lockfile schlägt `npm ci` wie das echte npm fehl
    _exe(tools / "node/bin/npm", 'case "$1" in --version) echo 10.9.4; exit 0;; ci) [ -f package-lock.json ] || exit 1;; esac\n'
         'echo "npm $*" >> "$TW_TEST_LOG"')
    (tools / "node/.tw-version").write_text("22.24.0\n", encoding="utf-8")
    return tools


def _sample_repo(repo: Path) -> None:
    """Minimales Jakarta-EE-/Angular-Repo nach der TW-206-Vorlage."""
    _exe(repo / "gradlew", 'echo "gradlew $*" >> "$TW_TEST_LOG"\n'
         'if grep -q broken src/App.java; then echo ":compileJava FAILED"; exit 1; fi\necho "BUILD SUCCESSFUL"')
    (repo / "gradle/wrapper").mkdir(parents=True)
    (repo / "gradle/wrapper/gradle-wrapper.jar").write_bytes(b"PK\x03\x04")
    (repo / "gradle/wrapper/gradle-wrapper.properties").write_text(GRADLE_PROPS, encoding="utf-8")
    (repo / "frontend").mkdir()
    (repo / "frontend/package.json").write_text('{"name": "pilot"}', encoding="utf-8")
    (repo / "frontend/package-lock.json").write_text('{"lockfileVersion": 3}', encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src/App.java").write_text("class App {}\n", encoding="utf-8")
    (repo / ".threadweaver").mkdir()
    (repo / ".threadweaver/build-profile").write_text("jakarta-angular\n", encoding="utf-8")


@skipUnless(VERIFY.exists(), "scripts/ nicht im Image vorhanden")
class VerifyScriptTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.tools = _fake_tools(self.root)
        self.log = self.root / "calls.log"
        self.repo = self.root / "pilot"
        self.repo.mkdir()
        _sh(self.repo, "init", "-b", "main")
        _sample_repo(self.repo)
        self._commit("init")

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, msg):
        _sh(self.repo, "add", "-A")
        _sh(self.repo, "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", msg)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()

    def _verify(self, *args):
        env = {
            **os.environ, "TW_TOOLS_DIR": str(self.tools), "TW_CHECK_ENV_CACHE": str(self.root / "cache"),
            "TW_TEST_LOG": str(self.log), "GRADLE_USER_HOME": "", "npm_config_cache": "",
        }
        env.pop("GRADLE_USER_HOME")
        env.pop("npm_config_cache")
        return subprocess.run([str(VERIFY), *args], cwd=self.repo, env=env, capture_output=True, text=True, timeout=60)

    def test_sample_repo_builds_through_wrapper_and_lockfile(self):
        head = self._commit_noop()
        res = self._verify(head)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"TW_JAKARTA_VERIFIED={head}", res.stdout.splitlines())
        self.assertIn("javac 21.0.9, Node.js v22.24.0", res.stdout)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls, [
            "npm ci --prefer-offline --no-audit --no-fund", "npm test", "npm run build", "gradlew --no-daemon check war",
        ])
        # persistente Downloadcaches statt Standardpfade
        self.assertIn(f"GRADLE_USER_HOME={self.root}/cache/gradle", self._env_dump())

    def _commit_noop(self):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()

    def _env_dump(self):
        _exe(self.repo / "gradlew", 'echo "GRADLE_USER_HOME=$GRADLE_USER_HOME npm=$npm_config_cache" >> "$TW_TEST_LOG"')
        head = self._commit("env")
        self.log.unlink()
        self.assertEqual(self._verify(head).returncode, 0)
        return self.log.read_text()

    def test_broken_build_fails_without_verified_marker(self):
        (self.repo / "src/App.java").write_text("broken\n", encoding="utf-8")
        head = self._commit("kaputt")
        res = self._verify(head)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn(":compileJava FAILED", res.stdout + res.stderr)
        self.assertNotIn("TW_JAKARTA_VERIFIED", res.stdout)

    def test_checks_the_given_commit_not_the_dirty_checkout(self):
        head = self._commit_noop()
        (self.repo / "src/App.java").write_text("broken\n", encoding="utf-8")  # nicht committet
        self.assertEqual(self._verify(head).returncode, 0)

    def test_wrapper_without_checksum_or_lockfile_is_rejected(self):
        props = self.repo / "gradle/wrapper/gradle-wrapper.properties"
        props.write_text(GRADLE_PROPS.replace(f"distributionSha256Sum={'a' * 64}\n", ""), encoding="utf-8")
        res = self._verify(self._commit("ohne Prüfsumme"))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("distributionSha256Sum", res.stderr)
        props.write_text(GRADLE_PROPS, encoding="utf-8")
        (self.repo / "frontend/package-lock.json").unlink()
        res = self._verify(self._commit("ohne Lockfile"))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("package-lock.json fehlt", res.stderr)
        self.assertFalse(self.log.exists())  # nichts gebaut

    def test_missing_jdk_is_reported(self):
        (self.tools / "jdk-21/bin/javac").unlink()
        res = self._verify(self._commit_noop())
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("JDK 21 fehlt", res.stderr)


@private_only("scripts/imac_worker_preview_routes.py")
@skipUnless(VERIFY.exists(), "scripts/ nicht im Image vorhanden")
class BuildGateEndToEndTests(SimpleTestCase):
    """Freigabe mit echtem Prüf-Skript: rot = kein Push (damit kein PR), grün = Push des geprüften Commits."""

    def setUp(self):
        self.mod = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.mod.ALLOWED_REPO_ROOTS = (self.root,)
        self.enterContext(mock.patch.dict(os.environ, {"WORKER_TOKEN": TEST_WORKER_TOKEN}))
        ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
        os.environ.update(ident)
        self.mod.GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        self.tools = _fake_tools(self.root)
        self.origin = self.root / "origin.git"
        _sh(self.root, "init", "--bare", "-b", "main", str(self.origin))
        seed = self.root / "seed"
        _sh(self.root, "clone", str(self.origin), str(seed))
        _sample_repo(seed)
        _sh(seed, "add", "-A")
        _sh(seed, "commit", "-m", "init")
        _sh(seed, "push", "origin", "HEAD:main")
        self.repo = self.root / "pilot"
        _sh(self.root, "clone", str(self.origin), str(self.repo))
        self.jobs = {}
        env = {"TW_BIN_DIR": str(SCRIPTS), "TW_TOOLS_DIR": str(self.tools),
               "TW_CHECK_ENV_CACHE": str(self.root / "cache"), "TW_TEST_LOG": str(self.root / "calls.log"),
               "TW_BUILD_JOB_KEY_FILE": str(self.root / "state/build-job-key")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_job(self, job_id, data=None):
        """Worker-Job synchron nachgebildet: beim Start läuft der Befehl, Abfrage liefert das Ergebnis."""
        if data is not None:
            res = subprocess.run(data["commands"][0], shell=True, cwd=data["cwd"], capture_output=True, text=True, timeout=60)
            output = res.stdout + res.stderr
            self.jobs[job_id] = {"state": "DONE", "success": res.returncode == 0, "output": output}
            return {"state": "RUNNING"}
        return self.jobs[job_id]

    def _post(self, path, **body):
        handler = _FakeHandler(path, {"repo_path": str(self.repo), "slug": "pilot-1", "branch": "ai/pilot-1", **body})
        self.assertTrue(self.mod.handle_post(handler))
        return handler.json()

    def _remote_heads(self):
        return _remote_heads(self.origin)

    def _publish(self, java_source):
        wt = Path(self._post("/worktree/prepare")["worktree_path"])
        (wt / "src/App.java").write_text(java_source, encoding="utf-8")
        with mock.patch.object(self.mod, "_build_job", side_effect=self._fake_job):
            pending = self._post("/worktree/publish")
            self.assertFalse(pending["pushed"], pending)
            self.assertNotIn("ai/pilot-1", self._remote_heads())
            return self._post("/worktree/publish-checked", build_check=pending["build_check"])

    def test_broken_build_creates_no_branch(self):
        res = self._publish("broken\n")
        self.assertFalse(res["pushed"])
        self.assertIn(":compileJava FAILED", res["message"])
        self.assertNotIn("ai/pilot-1", self._remote_heads())

    def test_green_build_pushes_the_verified_commit(self):
        res = self._publish("class App { int x; }\n")
        self.assertTrue(res["pushed"], res)
        self.assertIn(f"{res['head_sha']}\trefs/heads/ai/pilot-1", self._remote_heads())

    def test_build_check_survives_agent_restart(self):
        """TW-220: Neustart (Self-Update) zwischen Start und Abfrage findet denselben Job wieder."""
        wt = Path(self._post("/worktree/prepare")["worktree_path"])
        (wt / "src/App.java").write_text("class App { int y; }\n", encoding="utf-8")
        with mock.patch.object(self.mod, "_build_job", side_effect=self._fake_job):
            pending = self._post("/worktree/publish")
        self.assertFalse(pending["pushed"], pending)
        old = self.mod
        self.mod = _load()  # frischer Prozess: Modulzustand neu, Schlüssel nur aus der Datei
        self.assertIsNone(self.mod._BUILD_JOB_KEY)
        self.mod.ALLOWED_REPO_ROOTS, self.mod.GIT_ENV = old.ALLOWED_REPO_ROOTS, old.GIT_ENV
        with mock.patch.object(self.mod, "_build_job", side_effect=self._fake_job):
            res = self._post("/worktree/publish-checked", build_check=pending["build_check"])
        self.assertTrue(res["pushed"], res)
        self.assertEqual(self.mod._build_job_key(), old._build_job_key())


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class BuildJobKeyTests(SimpleTestCase):
    """TW-220: Schlüssel wird einmal privat angelegt und nach Neustart wiederverwendet."""

    def test_key_is_persisted_private_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "state/kikokon/build-job-key"
            with mock.patch.dict(os.environ, {"TW_BUILD_JOB_KEY_FILE": str(key_file)}):
                key = _load()._build_job_key()
                self.assertEqual(len(key), 32)
                self.assertEqual(key_file.read_bytes(), key)
                self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(_load()._build_job_key(), key)
                key_file.write_bytes(b"kurz")  # beschädigt -> neu erzeugt
                fresh = _load()._build_job_key()
                self.assertNotEqual(fresh, key)
                self.assertEqual(key_file.read_bytes(), fresh)

    def test_unwritable_location_falls_back_to_volatile_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "datei"
            blocker.write_text("x", encoding="utf-8")
            with mock.patch.dict(os.environ, {"TW_BUILD_JOB_KEY_FILE": str(blocker / "build-job-key")}):
                mod = _load()
                key = mod._build_job_key()
                self.assertEqual(len(key), 32)
                self.assertIs(mod._build_job_key(), key)


@skipUnless(MODULE_PATH.exists(), "scripts/ nicht im Image vorhanden")
class BuildToolStatusTests(SimpleTestCase):
    def test_versions_come_from_installed_toolchain(self):
        mod = _load()
        with tempfile.TemporaryDirectory() as tmp:
            tools = _fake_tools(Path(tmp))
            with mock.patch.dict(os.environ, {"TW_TOOLS_DIR": str(tools)}):
                status = mod.status_extra()
                self.assertEqual((status["jdk_version"], status["node_version"]), ("21.0.9", "22.24.0"))
                (tools / "node/bin/npm").unlink()
                self.assertEqual(mod.status_extra()["node_version"], "")
        with mock.patch.dict(os.environ, {"TW_TOOLS_DIR": "/nonexistent"}):
            self.assertEqual(mod._build_tool_status(), {"jdk_version": "", "node_version": ""})
