"""TW-828: genannte Dateien im Kontext lesender Läufe (Python-Agent). Die Fälle gelten auch für worker/src/context.rs."""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config.private_markers import private_only

from . import tests_worker_agent_jobs as agent_jobs
from .tests_worker_agent_jobs import LINUX, _create_worktree, _load

CASES = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts/worker/tests/context_files.json").read_text(encoding="utf-8")
)
AGENT = "scripts/imac-worker/imac-worker-agent.py"


def joined(value):
    return value if isinstance(value, str) else "".join(value)


def git(repo, *args, data=b""):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, **{
        f"GIT_{who}_{key}": value for who in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "Test"), ("EMAIL", "test@example.org"))
    }}
    return subprocess.run(["git", *args], cwd=repo, input=data, check=True, capture_output=True, env=env).stdout.decode().strip()


def build_repo(repo):
    """Legt den Baum direkt in Git an: Links und Schreibweisen hängen so nicht vom Dateisystem ab."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    contents = {name: joined(text).encode() for name, text in CASES["dateien"].items()}
    contents |= {name: (text * count).encode() for name, (text, count) in CASES["wiederholt"].items()}
    contents |= {name: base64.b64decode(data) for name, data in CASES["binaer"].items()}
    entries = [("100644", name, data) for name, data in contents.items()]
    entries += [("120000", name, target.encode()) for name, target in CASES["verweise"].items()]
    for mode, name, data in entries:
        blob = git(repo, "hash-object", "-w", "--stdin", data=data)
        git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{name}")
    commit = git(repo, "commit-tree", git(repo, "write-tree"), "-m", "init")
    git(repo, "update-ref", "refs/heads/main", commit)
    return commit


class RepoSetup(unittest.TestCase):
    def setUp(self):
        self.agent = _load()
        self.agent._tw_preview_routes = None
        self.root = Path(tempfile.mkdtemp(prefix="tw-context-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.repo = self.root / "repo"
        self.agent.GUARD_BIN = str(self.root / "missing-command-guard.py")
        self.agent.GUARD_SHIM_DIR = self.root / "guard-bin"
        self.agent.ALLOWED_REPO_ROOTS = (str(self.root), str(self.repo))


@private_only(AGENT)
class SharedCaseTests(RepoSetup):
    def setUp(self):
        super().setUp()
        # Websperre von agy und gemini: tests_worker_command_guard
        self.agent.ensure_agy_guard_hook = self.agent.gemini_read_only_args = lambda *_: []
        self.commit = build_repo(self.repo)

    def test_shared_cases(self):
        for case in CASES["faelle"]:
            with self.subTest(case["name"]):
                args = (str(self.repo), case.get("auftrag", ""), case.get("verlangt"), case["grenze"])
                if "fehler" in case:
                    with self.assertRaises(ValueError) as caught:
                        self.agent.collect_named_files(*args)
                    self.assertIn(case["fehler"], str(caught.exception))
                    continue
                text, report = self.agent.collect_named_files(*args)
                self.assertEqual([[f["path"], f["bytes"], f["sent_bytes"]] for f in report["files"]], case["meldung"])
                for item in report["files"]:
                    self.assertEqual((item["complete"], item["named"]), (item["bytes"] == item["sent_bytes"], True))
                if case["meldung"]:
                    self.assertEqual(report["commit"], self.commit)
                else:
                    self.assertEqual(text, "")
                if "text" in case:
                    self.assertEqual(text, case["text"].replace("{stand}", self.commit[:12]))
                for part in case.get("enthaelt", []):
                    self.assertIn(part, text)

    def test_shared_paths(self):
        for path, reason in CASES["pfade"]:
            with self.subTest(path):
                self.assertIn(reason or "None", str(self.agent.context_path_problem(path)))

    def test_shared_credentials(self):
        for parts, secret, *path in CASES["zugangsdaten"]:
            with self.subTest(parts=parts, path=path):
                self.assertEqual(self.agent._holds_secret(joined(parts), *path), secret)

    def test_more_than_ten_files_are_refused(self):
        with self.assertRaisesRegex(ValueError, "Höchstens 10 Dateien"):
            self.agent.collect_named_files(str(self.repo), "", [f"src/{n}.py" for n in range(11)], 1000)

    def test_newer_state_of_origin_counts(self):
        """Der Haupt-Klon wird nicht vorgespult. Geprüft wird der zuletzt geholte Stand von origin."""
        blob = git(self.repo, "hash-object", "-w", "--stdin", data=b"neu\n")
        git(self.repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},src/neu.py")
        commit = git(self.repo, "commit-tree", git(self.repo, "write-tree"), "-p", self.commit, "-m", "neu")
        git(self.repo, "update-ref", "refs/remotes/origin/main", commit)
        _, report = self.agent.collect_named_files(str(self.repo), "", ["src/neu.py"], 1000)
        self.assertEqual(report["commit"], commit)

    def spec(self, cli="claude", **extra):
        return self.agent.build_cli_spec({
            "cli": cli, "prompt": "Prüfe", "repo_path": str(self.repo), "cwd": str(self.repo), **extra,
        })

    def test_named_file_reaches_every_cli_and_is_reported(self):
        for cli in ("claude", "agy", "gemini", "codex"):
            with self.subTest(cli):
                spec = self.spec(cli, context_files=["src/app.py"])
                self.assertIn("print('app')", spec["stdin"] if cli == "codex" else spec["cmd"][-1])
                self.assertEqual(spec["context"]["files"][0]["path"], "src/app.py")
                self.assertTrue(spec["context"]["files"][0]["complete"])

    def test_the_prompt_never_outgrows_one_argument(self):
        spec = self.spec(prompt="ä" * 58_000, context_files=["src/gross.py"], context_max_bytes=100_000)
        self.assertLess(len(spec["cmd"][-1].encode()), 128 * 1024)
        self.assertFalse(spec["context"]["files"][0]["complete"])

    def test_context_files_need_the_repo(self):
        with self.assertRaisesRegex(ValueError, "Repository"):
            self.agent.build_cli_spec({"cli": "claude", "prompt": "Prüfe", "context_files": ["src/app.py"]})

    def test_a_missing_file_is_refused_before_the_job_exists(self):
        self.agent.JOBS_DIR = self.root / "jobs"
        with self.assertRaisesRegex(ValueError, "gibt es im Stand"):
            self.agent.start_job({"job_id": "job-00000001", "cli": "claude", "prompt": "Prüfe", "repo_path": str(self.repo),
                                  "cwd": str(self.repo), "context_files": ["src/fehlt.py"]})
        self.assertIsNone(self.agent.job_view("job-00000001"))

    def test_capability_is_reported(self):
        self.assertIn("context_files", self.agent.CAPABILITIES)


@private_only(AGENT)
class SearchFillTests(RepoSetup):
    """Treffer der Suche füllen nur den Rest auf."""

    def setUp(self):
        super().setUp()
        source = self.repo / "backend/apps"
        source.mkdir(parents=True)
        for number in range(30):
            (source / f"treffer_{number:02}.py").write_text("suchwort = 1\n" * 90, encoding="utf-8")
        (source / "treffer_token.py").write_text("suchwort geheim\n", encoding="utf-8")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/ziel.md").write_text("Zeile\n" * 2000 + "SCHLUSS\n", encoding="utf-8")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "core.autocrlf=false", "add", "-A")
        git(self.repo, "commit", "-qm", "init")

    def prompt(self, **extra):
        spec = self.agent.build_cli_spec({
            "cli": "claude", "prompt": "Prüfe docs/ziel.md auf suchwort", "repo_path": str(self.repo), "cwd": str(self.repo), **extra,
        })
        return spec["cmd"][-1], {f["path"]: f for f in spec["context"]["files"]}

    def test_named_file_is_complete_despite_many_hits(self):
        prompt, files = self.prompt()
        self.assertIn("SCHLUSS", prompt)
        self.assertLess(prompt.index("SCHLUSS"), prompt.index("GIT GREP TREFFER"))
        self.assertTrue(files["docs/ziel.md"]["complete"])
        fill = [f for f in files.values() if not f["named"]]
        self.assertTrue(fill)
        self.assertFalse(any(f["complete"] for f in fill))
        self.assertNotIn("geheim", prompt)

    def hits_in(self, prompt):
        return set(re.findall(r"^(backend/apps/\w+\.py):\d+:", prompt, re.MULTILINE))

    def test_every_file_with_a_hit_is_reported(self):
        for number in range(30):
            (self.repo / f"backend/apps/treffer_{number:02}.py").write_text("suchwort = 1\n", encoding="utf-8")
        git(self.repo, "-c", "core.autocrlf=false", "commit", "-qam", "kurz")
        named = len((self.repo / "docs/ziel.md").read_bytes())
        # Der knappe Rest reicht nur für einen Teil der Treffer und für keinen Auszug.
        for extra in ({}, {"context_max_bytes": named + 200}):
            with self.subTest(extra):
                prompt, files = self.prompt(**extra)
                self.assertGreater(len(self.hits_in(prompt)), 3)
                reported = {path for path, item in files.items() if not item["named"]}
                self.assertLessEqual(self.hits_in(prompt), reported)
                self.assertLessEqual(len(reported - self.hits_in(prompt)), 1)  # höchstens eine angeschnittene letzte Zeile

    def test_files_with_credentials_never_reach_the_prompt(self):
        secret = "gh" + "p_" + "0123456789abcdefghij"
        (self.repo / "CLAUDE.md").write_text(f"Regel eins\n{secret}\n", encoding="utf-8")
        # Der Treffer selbst ist harmlos, die Zugangsdaten stehen weiter unten in derselben Datei.
        (self.repo / "backend/apps/treffer_00.py").write_text("suchwort = 1\n" * 95 + f"{secret}\n", encoding="utf-8")
        prompt, files = self.prompt()
        self.assertNotIn("Regel eins", prompt)
        self.assertNotIn("treffer_00.py", prompt)
        self.assertNotIn("CLAUDE.md", files)

    @unittest.skipUnless(LINUX, "Doppelpunkt im Dateinamen")
    def test_a_hit_belongs_to_the_file_git_names(self):
        apps = self.repo / "backend/apps"
        for path in apps.glob("treffer_*"):
            path.unlink()
        secret = "pass" + "word: Testwert123\n"
        (apps / "config").write_text("harmlos\n", encoding="utf-8")
        for name in ("config:local.yml", "zeile\nconfig:zwei.yml", "wagen\rconfig:drei.yml"):
            (apps / name).write_text(f"suchwort: 1\nsuchwort_{secret}", encoding="utf-8")
        (apps / "größe:eins.py").write_text("suchwort = 1\rbackend/apps/config:9:x\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        prompt, files = self.prompt()
        self.assertNotIn("Testwert", prompt)
        self.assertNotIn("local.yml", prompt)
        self.assertEqual([path for path, item in files.items() if not item["named"]], ["backend/apps/größe:eins.py"])

    def test_words_of_the_prompt_are_no_options_for_git(self):
        (self.repo / "backend/apps/lokal.py").write_text("--untracked\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        self.assertIn("lokal.py", self.agent.collect_repo_context(str(self.repo), "--untracked"))

    def test_the_limit_also_holds_without_named_files(self):
        self.assertLessEqual(len(self.agent.collect_repo_context(str(self.repo), "suchwort", 500).encode()), 500)
        _, files = self.prompt(prompt="Prüfe suchwort", context_max_bytes=500)
        self.assertLessEqual(sum(item["sent_bytes"] for item in files.values()), 500)
        self.assertTrue(files)

    def test_hits_only_use_what_is_left(self):
        prompt, files = self.prompt(context_max_bytes=6000)
        self.assertNotIn("GIT GREP TREFFER", prompt)
        self.assertEqual(list(files), ["docs/ziel.md"])
        self.assertEqual(files["docs/ziel.md"]["sent_bytes"], 6000)

    @unittest.skipUnless(LINUX, "Symbolische Links")
    def test_guide_outside_the_repo_is_not_read(self):
        (self.root / "fremd.md").write_text("FREMD\n", encoding="utf-8")
        (self.repo / "CLAUDE.md").symlink_to(self.root / "fremd.md")
        self.assertNotIn("FREMD", self.prompt()[0])

    @unittest.skipUnless(LINUX, "Symbolische Links")
    def test_link_swapped_in_after_the_check_is_not_followed(self):
        target = self.root / "fremd.md"
        target.write_text("geheimer Inhalt", encoding="utf-8")
        notes = self.repo / "CLAUDE.md"
        notes.write_text("Regeln", encoding="utf-8")
        check = self.agent._fill_file

        def swap(*args):
            full = check(*args)
            notes.unlink()
            notes.symlink_to(target)
            return full

        with patch.object(self.agent, "_fill_file", swap):
            self.assertIsNone(self.agent._fill_text(str(self.repo), "CLAUDE.md"))


@private_only(AGENT)
@unittest.skipUnless(LINUX, "Job-Ausführung braucht Linux (/proc, /bin/sh)")
class ContextJobTests(unittest.TestCase):
    setUp, _cli = agent_jobs.JobRunnerTests.setUp, agent_jobs.JobRunnerTests._cli
    _start, _wait = agent_jobs.JobRunnerTests._start, agent_jobs.JobRunnerTests._wait

    def test_finished_job_reports_the_files(self):
        self._cli("echo fertig")
        root = self.tmp / "roots"
        worktree = _create_worktree(root)
        self.agent.ALLOWED_REPO_ROOTS = (str(root),)
        repo = root / "repo"
        (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "a")
        self._start(repo_path=str(repo), cwd=str(repo), context_files=["a.py"])
        view = self._wait()
        self.assertEqual([(f["path"], f["complete"]) for f in view["context"]["files"]], [("a.py", True)])
        self._start("job-00000002", repo_path=str(repo), cwd=str(worktree))
        self.assertIsNone(self._wait("job-00000002")["context"])
