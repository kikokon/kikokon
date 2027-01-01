"""Probelauf zu docs/mitentwickeln/tasks-von-hand.md (TW-488), Variante A.

Ein Task wird von Hand in einem Worktree nach der dokumentierten Konvention umgesetzt.
KIKokon muss den Worktree finden, die Änderung samt Diff zeigen und ihn weiterverwenden.
"""
import subprocess
import tempfile
from pathlib import Path

from django.test import TestCase

from apps.ai_assistant.sandbox_service import LEGACY_WORKTREES_DIR, WORKTREES_DIR, TaskWorktreeService
from apps.projects.models import Project
from apps.tasks.models import Task


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class ManualIdeWorktreeTests(TestCase):
    def _repo(self, base: Path) -> Path:
        repo = base / "mein-service"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "dev@example.org")
        _git(repo, "config", "user.name", "Dev")
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "init")
        return repo

    def _manual_round(self, worktrees_dir: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(Path(tmp))
            project = Project.objects.create(name=f"Manuell {worktrees_dir}", repo_path=str(repo))
            task = Task.objects.create(title="Von Hand", project=project, task_number=72, status="IN_PROGRESS")

            # Schritt 2 und 3 der Anleitung: Worktree anlegen, in der IDE ändern, committen
            target = f"../{worktrees_dir}/mein-service-tw-72"
            _git(repo, "worktree", "add", "-b", "ai/tw-72", target, "main")
            worktree = (repo / target).resolve()
            (worktree / "feature.py").write_text("print('von Hand')\n", encoding="utf-8")
            _git(worktree, "add", "-A")
            _git(worktree, "commit", "-m", "feat(TW-72): Umsetzung von Hand")
            (worktree / "offen.txt").write_text("noch nicht committet\n", encoding="utf-8")

            svc = TaskWorktreeService(auto_wake=False)
            status = svc.get_worktree_status(task)
            self.assertTrue(status["exists"], status)
            self.assertEqual(Path(status["worktree_path"]).resolve(), worktree)
            self.assertEqual(status["branch"], "ai/tw-72")
            self.assertEqual(status["base_branch"], "main")
            self.assertTrue(status["has_changes"])
            self.assertIn("offen.txt", status["changed_files"])
            self.assertIn("feature.py", status["diff_stat"])
            self.assertIn("+print('von Hand')", status["diff"])

            # „KI-Umsetzung starten“ bzw. Freigeben nutzt denselben Worktree, statt einen neuen anzulegen
            prepared = svc.prepare_worktree(task)
            self.assertTrue(prepared["exists"], prepared)
            self.assertEqual(Path(prepared["worktree_path"]).resolve(), worktree)
            self.assertTrue((worktree / "feature.py").exists())
            self.assertFalse((repo / "feature.py").exists())

    def test_manual_worktree_in_current_directory_is_reviewed_with_diff(self):
        self._manual_round(WORKTREES_DIR)

    def test_manual_worktree_in_legacy_directory_is_still_detected(self):
        self._manual_round(LEGACY_WORKTREES_DIR)
