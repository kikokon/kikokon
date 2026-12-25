import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from config.legacy_names import HISTORIC_REPO_META_DIR, REPO_META_DIR

# TW-491: Neue Worktree- und Markerverzeichnisse. Worker und Backend akzeptieren beide Namen.
# TW-505: LEGACY_WORKTREES_DIR bleibt bewusst als Rückfall. Auf dem Worker liegen dort die
# laufenden Task-Worktrees (u. a. offener PRs); der Ordner wird laut Anleitung nicht verschoben
# (docs/TW-491_TECHNISCHE_BEZEICHNER.md, Schritt E). Ein vorhandener Worktree unter
# WORKTREES_DIR hat Vorrang. Ein Build-Profil unter .kikokon/ hat Vorrang vor dem historischen
# Ordner in älteren Anwendungs-Repos (HISTORIC_REPO_META_DIR).
WORKTREES_DIR = ".kikokon-worktrees"
LEGACY_WORKTREES_DIR = ".threadweaver-worktrees"
WORKTREE_DIRS = (WORKTREES_DIR, LEGACY_WORKTREES_DIR)
BUILD_PROFILE_FILE = f"{REPO_META_DIR}/build-profile"
LEGACY_BUILD_PROFILE_FILE = f"{HISTORIC_REPO_META_DIR}/build-profile"


def worktree_path(repo_path: Path, slug: str) -> Path:
    """Pfad des Task-Worktrees; identisch zu ``worktree_path`` in scripts/imac_worker_preview_routes.py."""
    name = f"{repo_path.name}-{slug}"
    current = repo_path.parent / WORKTREES_DIR / name
    if current.exists():
        return current
    return repo_path.parent / LEGACY_WORKTREES_DIR / name


def is_task_worktree(path: str) -> bool:
    """True, wenn der Pfad in einem der Worktree-Verzeichnisse liegt."""
    from pathlib import PurePosixPath

    parts = PurePosixPath(path or "").parts
    return any(name in parts for name in WORKTREE_DIRS)


class TaskWorktreeService:
    """
    Verwaltet isolierte Git-Worktrees pro Task, damit KI-Umsetzungen
    in einem geschützten Branch laufen und erst nach expliziter Freigabe
    in den Basis-Branch (z. B. main) übernommen werden.
    """

    MAX_DIFF_CHARS = 25000

    def __init__(self, auto_wake: bool = False):
        self.auto_wake = auto_wake

    def _run_git(self, cwd: Path, args: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )

    def _raw_repo_path(self, task, repo_path_override: Optional[str] = None) -> str:
        raw = (repo_path_override or "").strip()
        if not raw and task is not None:
            from apps.projects.models_applications import task_repo

            _, raw = task_repo(task)
        return raw

    def _git_url(self, task) -> str:
        if task is not None:
            from apps.projects.models_applications import task_repo

            git_url, _ = task_repo(task)
            return git_url
        return ""

    def _resolve_repo_path(self, task, repo_path_override: Optional[str] = None) -> Optional[Path]:
        raw = self._raw_repo_path(task, repo_path_override)
        if not raw:
            return None
        path = Path(raw)
        if not path.exists() or not path.is_dir():
            return None
        probe = self._run_git(path, ["rev-parse", "--is-inside-work-tree"])
        if probe.returncode != 0 or probe.stdout.strip() != "true":
            return None
        return path

    def _call_remote_worktree(self, action: str, payload: Dict[str, Any], timeout: int = 30) -> Optional[Dict[str, Any]]:
        try:
            from apps.ai_assistant.worker_service import WorkerService

            worker = WorkerService()
            if getattr(self, "auto_wake", False):
                wake_res = worker.ensure_awake()
                if not wake_res.get("is_awake") or not wake_res.get("agent_reachable", True):
                    return {
                        "supported": False,
                        "exists": False,
                        "success": False,
                        "message": wake_res.get("message") or "Worker konnte nicht geweckt werden.",
                    }
            resp = requests.post(
                f"{worker.base_url}/worktree/{action}",
                json=payload,
                headers=worker.auth_headers(),
                timeout=timeout,
                allow_redirects=False,
            )
            if resp.status_code == 404:
                return {
                    "supported": False,
                    "exists": False,
                    "success": False,
                    "message": f"Worker stellt /worktree/{action} noch nicht bereit (HTTP 404).",
                }
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            return {
                "supported": False,
                "exists": False,
                "success": False,
                "message": f"Remote-Worktree über Worker nicht erreichbar: {exc}",
            }

    def _task_slug(self, task) -> str:
        num = getattr(task, "task_number", None)
        short_id = str(getattr(task, "id", "task"))[:8]
        slug = f"tw-{num}" if num else re.sub(r"[^a-zA-Z0-9_-]", "", short_id) or "task"
        if getattr(task, "dummy_round_started_at", None):
            round_number = task.initialized_dummy_state()["round"]
            return f"{slug}-dummy-{round_number}"
        return slug

    def _branch_name(self, task) -> str:
        return f"ai/{self._task_slug(task)}"

    @staticmethod
    def release_base_branch(task) -> str:
        """Zielbranch des Releases, dem der Task zugeordnet ist; leer = Standardbranch des Repos (origin/HEAD).

        Abzweigen, Vergleichen, Abgleichen und der Pull-Request müssen denselben Branch meinen. Sonst
        zweigt ein Hotfix-Task von main ab, und sein PR zeigt auf den Hotfix-Branch.
        """
        if getattr(task, "ui_phase", None) == "DUMMY":
            from apps.projects.services_release_merge import task_merge_release

            release = task_merge_release(task)
            return (release.target_branch or "main").strip() if release else ""
        if not getattr(task, "release_id", None):
            return ""
        try:
            return (task.release.target_branch or "main").strip()
        except Exception:  # Release inzwischen gelöscht
            return ""

    def _worktree_path(self, repo_path: Path, task) -> Path:
        return worktree_path(repo_path, self._task_slug(task))

    def _current_branch(self, repo_path: Path) -> str:
        res = self._run_git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        name = res.stdout.strip()
        return name if res.returncode == 0 and name and name != "HEAD" else "main"

    def prepare_worktree(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                payload: Dict[str, Any] = {
                    "repo_path": raw_repo,
                    "branch": self._branch_name(task),
                    "slug": self._task_slug(task),
                    "base_branch": self.release_base_branch(task),
                }
                git_url = self._git_url(task)
                if git_url:
                    payload["git_url"] = git_url
                remote = self._call_remote_worktree(
                    "prepare",
                    payload,
                    timeout=90,
                )
                if remote is not None:
                    return remote
            return {
                "supported": False,
                "exists": False,
                "message": "Kein lokales Git-Repository unter repo_path gefunden (Worktree-Isolation übersprungen).",
            }

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        base_branch = self._current_branch(repo_path)

        if wt_path.exists():
            status = self.get_worktree_status(task, repo_path_override=str(repo_path))
            status["supported"] = True
            status["message"] = f"Bestehender geschützter Worktree ({branch}) wird weiterverwendet."
            return status

        wt_path.parent.mkdir(parents=True, exist_ok=True)
        branch_exists = self._run_git(repo_path, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"]).returncode == 0

        if branch_exists:
            add_res = self._run_git(repo_path, ["worktree", "add", str(wt_path), branch])
        else:
            add_res = self._run_git(repo_path, ["worktree", "add", "-b", branch, str(wt_path), base_branch])

        if add_res.returncode != 0:
            return {
                "supported": False,
                "exists": False,
                "branch": branch,
                "base_branch": base_branch,
                "worktree_path": str(wt_path),
                "message": f"Worktree konnte nicht angelegt werden: {add_res.stderr.strip() or add_res.stdout.strip()}",
            }

        status = self.get_worktree_status(task, repo_path_override=str(repo_path))
        status["supported"] = True
        status["message"] = f"Geschützter Worktree erstellt ({branch} auf Basis von {base_branch})."
        return status

    def get_worktree_status(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                remote = self._call_remote_worktree(
                    "status",
                    {
                        "repo_path": raw_repo,
                        "branch": self._branch_name(task),
                        "slug": self._task_slug(task),
                        "base_branch": self.release_base_branch(task),
                    },
                )
                if remote is not None:
                    return remote
            return {
                "supported": False,
                "exists": False,
                "branch": "",
                "base_branch": "",
                "worktree_path": "",
                "has_changes": False,
                "changed_files": [],
                "uncommitted_files": [],
                "diff_stat": "",
                "diff": "",
                "diff_truncated": False,
                "message": "Kein lokales Git-Repository konfiguriert.",
            }

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        base_branch = self._current_branch(repo_path)

        if not wt_path.exists():
            return {
                "supported": True,
                "exists": False,
                "branch": branch,
                "base_branch": base_branch,
                "worktree_path": str(wt_path),
                "has_changes": False,
                "changed_files": [],
                "uncommitted_files": [],
                "diff_stat": "",
                "diff": "",
                "diff_truncated": False,
                "message": "Noch kein aktiver Worktree für diesen Task.",
            }

        # Gleiches versioniertes Profil wie beim Freigabe-Gate des Workers.
        marker = BUILD_PROFILE_FILE
        entry = self._run_git(wt_path, ["ls-tree", "HEAD", "--", marker])
        if not entry.returncode and not entry.stdout:
            legacy_entry = self._run_git(wt_path, ["ls-tree", "HEAD", "--", LEGACY_BUILD_PROFILE_FILE])
            if legacy_entry.returncode or legacy_entry.stdout:
                marker, entry = LEGACY_BUILD_PROFILE_FILE, legacy_entry
        profile_info = {"build_profile": ""}
        if entry.returncode:
            profile_info = {"build_profile_error": "Build-Profil des Worktrees nicht lesbar."}
        elif entry.stdout:
            value = self._run_git(wt_path, ["show", f"HEAD:{marker}"])
            if value.returncode or not entry.stdout.startswith(("100644 blob ", "100755 blob ")) or value.stdout.strip() != "jakarta-angular":
                profile_info = {"build_profile_error": "Ungültiges Build-Profil im Worktree."}
            else:
                profile_info = {"build_profile": value.stdout.strip()}

        porcelain = self._run_git(wt_path, ["status", "--porcelain"]).stdout
        changed_files = [line[3:].strip() for line in porcelain.splitlines() if line.strip()]

        # Compare both committed and uncommitted changes against base_branch
        diff_stat = self._run_git(wt_path, ["diff", "--stat", base_branch]).stdout.strip()
        if not diff_stat and changed_files:
            diff_stat = f"{len(changed_files)} Datei(en) geändert/neu (uncommitted)"

        raw_diff = self._run_git(wt_path, ["diff", base_branch]).stdout
        diff_truncated = len(raw_diff) > self.MAX_DIFF_CHARS
        diff_preview = raw_diff[: self.MAX_DIFF_CHARS] if diff_truncated else raw_diff

        ahead_res = self._run_git(wt_path, ["rev-list", "--count", f"{base_branch}..HEAD"])
        ahead_commits = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
        has_changes = bool(changed_files) or ahead_commits > 0

        return {
            "supported": True,
            "exists": True,
            "branch": branch,
            "base_branch": base_branch,
            "worktree_path": str(wt_path),
            "head_sha": self._run_git(wt_path, ["rev-parse", "HEAD"]).stdout.strip(),
            "has_changes": has_changes,
            **profile_info,
            "changed_files": changed_files,
            "uncommitted_files": changed_files,
            "diff_stat": diff_stat,
            "diff": diff_preview,
            "diff_truncated": diff_truncated,
            "message": (
                f"{len(changed_files)} geänderte Datei(en) im geschützten Worktree ({branch})."
                if has_changes
                else f"Geschützter Worktree ({branch}) aktiv, noch keine Änderungen."
            ),
        }

    def approve_and_merge(
        self,
        task,
        commit_message: Optional[str] = None,
        repo_path_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                remote = self._call_remote_worktree(
                    "approve",
                    {
                        "repo_path": raw_repo,
                        "branch": self._branch_name(task),
                        "slug": self._task_slug(task),
                        "commit_message": commit_message,
                        "push": True,
                    },
                    timeout=60,
                )
                if remote is not None:
                    return remote
            return {"success": False, "message": "Kein lokales Git-Repository gefunden."}

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        base_branch = self._current_branch(repo_path)

        if not wt_path.exists():
            return {"success": False, "message": "Kein aktiver Worktree zum Übernehmen vorhanden."}

        # Check main repo working tree is clean so merge is safe
        main_status = self._run_git(repo_path, ["status", "--porcelain"]).stdout.strip()
        if main_status:
            return {
                "success": False,
                "message": (
                    f"Im Haupt-Repository ({base_branch}) liegen noch uncommittete Änderungen. "
                    "Bitte zuerst committen oder stashen, bevor der KI-Worktree gemergt wird."
                ),
            }

        # Stage and commit any uncommitted work inside the worktree
        wt_status = self._run_git(wt_path, ["status", "--porcelain"]).stdout.strip()
        if wt_status:
            add_res = self._run_git(wt_path, ["add", "-A"])
            if add_res.returncode != 0:
                return {"success": False, "message": f"git add fehlgeschlagen: {add_res.stderr.strip()}"}
            slug = self._task_slug(task).upper()
            msg = (commit_message or "").strip() or f"feat({slug}): {getattr(task, 'title', 'KI-Umsetzung')[:72]}"
            commit_res = self._run_git(wt_path, ["commit", "-m", msg])
            if commit_res.returncode != 0:
                return {
                    "success": False,
                    "message": f"Commit im Worktree fehlgeschlagen: {commit_res.stderr.strip() or commit_res.stdout.strip()}",
                }

        ahead_res = self._run_git(repo_path, ["rev-list", "--count", f"{base_branch}..{branch}"])
        ahead_commits = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
        if ahead_commits == 0:
            return {"success": False, "message": "Keine Änderungen zum Übernehmen vorhanden."}

        merge_msg = (commit_message or "").strip() or f"merge({self._task_slug(task).upper()}): Freigegebene KI-Umsetzung"
        merge_res = self._run_git(repo_path, ["merge", "--no-ff", branch, "-m", merge_msg])
        if merge_res.returncode != 0:
            self._run_git(repo_path, ["merge", "--abort"])
            return {
                "success": False,
                "message": f"Merge-Konflikt mit {base_branch} – Merge wurde abgebrochen: {merge_res.stderr.strip() or merge_res.stdout.strip()}",
            }

        merge_sha = self._run_git(repo_path, ["rev-parse", "--short", "HEAD"]).stdout.strip()

        # Clean up temporary worktree & branch after successful merge
        self._cleanup_worktree(repo_path, wt_path, branch, force_branch=False)

        return {
            "success": True,
            "merge_commit_sha": merge_sha,
            "branch": branch,
            "base_branch": base_branch,
            "message": f"Änderungen aus {branch} freigegeben und in {base_branch} übernommen ({merge_sha}).",
        }

    def publish_branch(
        self, task, commit_message: Optional[str] = None, build_check: str = "", merge_remote: bool = False,
    ) -> Dict[str, Any]:
        """Committet den Worktree und pusht den Task-Zweig nach origin (Grundlage für den Pull-Request).

        Erfolg nur bei bestätigtem Push. Nur über den Worker (dort liegen Worktrees und Zugangsdaten).
        """
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"success": False, "pushed": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        from apps.ai_assistant.verify_runs import timeout_seconds

        remote = self._call_remote_worktree(
            "publish-checked" if build_check else "publish",
            {
                "repo_path": raw_repo,
                "branch": self._branch_name(task),
                "slug": self._task_slug(task),
                "base_branch": self.release_base_branch(task),
                "commit_message": commit_message or f"feat({self._task_slug(task).upper()}): {getattr(task, 'title', '')[:72]}",
                "build_check": build_check,
                "build_timeout_sec": timeout_seconds(),
                "merge_remote": bool(merge_remote and not build_check),
            },
            timeout=180,
        )
        remote = remote or {}
        remote["pushed"] = bool(remote.get("success") and remote.get("pushed"))
        remote["success"] = remote["pushed"]
        return remote

    def squash_branch(self, task, expected_head: str = "") -> Dict[str, Any]:
        """Fasst die Commits des Task-Zweigs zusammen und pusht mit --force-with-lease (TW-514, nur Worker).

        Der Worker prüft: nur ai/<slug>, nie der Zielbranch; Tree unverändert; Secret-Scan des neuen Commits
        ohne Fund; Lease gegen expected_head (PR-Head auf Forgejo). Danach steht der Worktree auf dem neuen Commit.
        """
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"success": False, "pushed": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        branch = self._branch_name(task)
        base = self.release_base_branch(task)
        if branch in ("main", "master") or (base and branch == base):
            return {"success": False, "pushed": False, "message": "Zusammenfassen ist für den Zielbranch nicht erlaubt."}
        remote = self._call_remote_worktree(
            "squash",
            {
                "repo_path": raw_repo,
                "branch": branch,
                "slug": self._task_slug(task),
                "base_branch": base,
                "expected_head": expected_head,
                "commit_message": f"feat({self._task_slug(task).upper()}): {getattr(task, 'title', '')[:72]}",
            },
            timeout=420,
        )
        remote = remote or {}
        remote["success"] = bool(remote.get("success") and remote.get("pushed"))
        return remote

    def secret_scan_head(self, task) -> Dict[str, Any]:
        """Secret-Scan über den committeten Stand des Task-Zweigs als ein Commit (TW-514, nur lesend)."""
        raw_repo = self._raw_repo_path(task)
        if not raw_repo:
            return {"supported": False, "message": "Am Projekt ist kein Repo-Pfad (Worker) eingetragen."}
        return self._call_remote_worktree(
            "secret-scan",
            {
                "repo_path": raw_repo,
                "branch": self._branch_name(task),
                "slug": self._task_slug(task),
                "base_branch": self.release_base_branch(task),
            },
            timeout=150,
        ) or {"supported": False}

    def repo_health(self, repo_path: str) -> Dict[str, Any]:
        """Zustand des Worker-Klons: lokales main vs. Forgejo, Worktrees, Migrations-Kollisionen."""
        try:
            from apps.ai_assistant.worker_service import WorkerService

            worker = WorkerService()
            if not worker.get_status(timeout=1.0).get("is_awake"):
                return {"supported": False, "message": "Worker schläft – Repo-Zustand wird beim nächsten Wachsein geprüft."}
            resp = requests.post(
                f"{worker.base_url}/repo/health",
                json={"repo_path": repo_path},
                headers=worker.auth_headers(),
                allow_redirects=False,
                timeout=90,
            )
            if resp.status_code == 404:
                return {"supported": False, "message": "Worker kennt /repo/health noch nicht (Routen-Modul aktualisieren)."}
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            return {"supported": False, "message": f"Worker nicht erreichbar: {exc}"}

    def discard_worktree(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        raw_repo = self._raw_repo_path(task, repo_path_override)
        repo_path = self._resolve_repo_path(task, repo_path_override)
        if not repo_path:
            if raw_repo:
                remote = self._call_remote_worktree(
                    "discard",
                    {
                        "repo_path": raw_repo,
                        "branch": self._branch_name(task),
                        "slug": self._task_slug(task),
                    },
                )
                if remote is not None:
                    return remote
            return {"success": False, "message": "Kein lokales Git-Repository gefunden."}

        branch = self._branch_name(task)
        wt_path = self._worktree_path(repo_path, task)
        self._cleanup_worktree(repo_path, wt_path, branch, force_branch=True)
        return {
            "success": True,
            "branch": branch,
            "message": f"Geschützter Worktree und Branch {branch} verworfen. Haupt-Branch bleibt unverändert.",
        }

    def _cleanup_worktree(self, repo_path: Path, wt_path: Path, branch: str, force_branch: bool) -> None:
        if wt_path.exists():
            rem = self._run_git(repo_path, ["worktree", "remove", "--force", str(wt_path)])
            if rem.returncode != 0 and wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)
                self._run_git(repo_path, ["worktree", "prune"])
        branch_flag = "-D" if force_branch else "-d"
        self._run_git(repo_path, ["branch", branch_flag, branch])


    @staticmethod
    def _preview_limits() -> Dict[str, int]:
        try:
            from apps.system_settings.models import SystemSettings

            cfg = SystemSettings.get_solo()
            return {
                "static_max_slots": int(cfg.preview_static_max_slots),
                "static_ttl_hours": int(getattr(cfg, "preview_static_ttl_hours", 48) or 48),
                "backend_max_slots": int(getattr(cfg, "preview_backend_max_slots", 1) if getattr(cfg, "preview_backend_max_slots", 1) is not None else 1),
                "backend_ttl_hours": int(getattr(cfg, "preview_backend_ttl_hours", 4) or 4),
            }
        except Exception:
            return {
                "static_max_slots": 6,
                "static_ttl_hours": 48,
                "backend_max_slots": 1,
                "backend_ttl_hours": 4,
            }

    @staticmethod
    def _resolve_preview_mode(task, requested: Optional[str] = None) -> str:
        from apps.ai_assistant.dummy_context import resolve_dummy_profile
        from apps.projects.models_applications import Application

        req = (requested or "").strip().lower()
        if req in ("static", "backend", "device_sim"):
            return req
        if getattr(task, "ui_phase", "") == "DUMMY":
            if resolve_dummy_profile(task) == Application.DummyProfile.DEVICE_SIM:
                return "device_sim"
            return "static"
        return "auto"

    def get_preview_status(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        slug = self._task_slug(task)
        raw_repo = self._raw_repo_path(task, repo_path_override)
        remote = self._call_remote_worktree(
            "preview/status",
            {
                "repo_path": raw_repo,
                "slug": slug,
                "branch": self._branch_name(task),
                "limits": self._preview_limits(),
            },
            timeout=10,
        )
        if remote and remote.get("supported", True) is not False:
            running = bool(remote.get("running"))
            active_slug = str(remote.get("slug") or "")
            active_for_task = bool(remote.get("active_for_task")) if "active_for_task" in remote else bool(running and active_slug == slug)
            return {
                "supported": True,
                "success": True,
                "running": running,
                "active_for_task": active_for_task,
                "slug": active_slug,
                "branch": str(remote.get("branch") or ""),
                "mode": str(remote.get("mode") or ""),
                "preview_url": str(remote.get("preview_url") or ""),
                "backend_url": str(remote.get("backend_url") or ""),
                "simulator_kind": str(remote.get("simulator_kind") or ""),
                "simulator_url": str(remote.get("simulator_url") or ""),
                "simulator_scenarios": list(remote.get("simulator_scenarios") or []),
                "message": str(remote.get("message") or ""),
                "evicted_slugs": list(remote.get("evicted_slugs") or []),
                "slots": list(remote.get("slots") or []),
                "capacity": remote.get("capacity"),
            }
        return {
            "supported": False,
            "success": False,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": "",
            "mode": "",
            "preview_url": "",
            "backend_url": "",
            "message": (remote or {}).get("message", "Test-Stage Preview auf dem Worker nicht erreichbar."),
            "evicted_slugs": [],
            "slots": [],
            "capacity": None,
        }

    def start_preview(
        self,
        task,
        repo_path_override: Optional[str] = None,
        *,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        from apps.ai_assistant.worker_service import WorkerService

        worker = WorkerService()
        if not worker.get_status(timeout=1.0).get("is_awake"):
            wake_res = worker.wake(wait_for_online=True, max_wait_sec=18)
            if not wake_res.get("is_awake"):
                return {
                    "supported": True,
                    "success": False,
                    "running": False,
                    "active_for_task": False,
                    "slug": "",
                    "branch": "",
                    "mode": "",
                    "preview_url": "",
                    "backend_url": "",
                    "message": wake_res.get("message", "Worker konnte nicht geweckt werden."),
                    "evicted_slugs": [],
                    "slots": [],
                    "capacity": None,
                }

        slug = self._task_slug(task)
        branch = self._branch_name(task)
        raw_repo = self._raw_repo_path(task, repo_path_override)
        effective_mode = self._resolve_preview_mode(task, mode)
        from apps.ai_assistant.dummy_context import resolve_dummy_profile
        from apps.cicd.services import DeployConfigurationError, validate_deploy_url
        from apps.projects.models_applications import Application, task_application

        dummy_profile = resolve_dummy_profile(task)
        ha_demo_url = ""
        if effective_mode == "device_sim" or dummy_profile == Application.DummyProfile.DEVICE_SIM:
            app = task_application(task)
            raw_ha = (getattr(app, "simulator_ha_url", "") or "").strip() if app else ""
            if raw_ha:
                try:
                    ha_demo_url = validate_deploy_url(raw_ha)
                except DeployConfigurationError as exc:
                    return {
                        "supported": True,
                        "success": False,
                        "running": False,
                        "active_for_task": False,
                        "slug": "",
                        "branch": branch,
                        "mode": effective_mode,
                        "preview_url": "",
                        "backend_url": "",
                        "message": str(exc),
                        "evicted_slugs": [],
                        "slots": [],
                        "capacity": None,
                    }
        remote = self._call_remote_worktree(
            "preview/start",
            {
                "repo_path": raw_repo,
                "slug": slug,
                "branch": branch,
                "task_title": getattr(task, "title", ""),
                "mode": effective_mode,
                "dummy_profile": dummy_profile,
                "ha_demo_url": ha_demo_url,
                "dummy_flags": "*",
                "limits": self._preview_limits(),
            },
            timeout=120,
        )
        if remote and remote.get("success"):
            return {
                "supported": True,
                "success": True,
                "running": bool(remote.get("running", True)),
                "active_for_task": True,
                "slug": str(remote.get("slug") or slug),
                "branch": str(remote.get("branch") or branch),
                "mode": str(remote.get("mode") or ("" if effective_mode == "auto" else effective_mode)),
                "preview_url": str(remote.get("preview_url") or ""),
                "backend_url": str(remote.get("backend_url") or ""),
                "simulator_kind": str(remote.get("simulator_kind") or ""),
                "simulator_url": str(remote.get("simulator_url") or ""),
                "simulator_scenarios": list(remote.get("simulator_scenarios") or []),
                "message": str(remote.get("message") or "Test-Preview gestartet."),
                "evicted_slugs": list(remote.get("evicted_slugs") or []),
                "slots": list(remote.get("slots") or []),
                "capacity": remote.get("capacity"),
            }
        return {
            "supported": bool((remote or {}).get("supported", True)),
            "success": False,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": branch,
            "mode": str((remote or {}).get("mode") or ""),
            "preview_url": "",
            "backend_url": "",
            "message": (remote or {}).get("message", "Start der Test-Preview fehlgeschlagen."),
            "evicted_slugs": list((remote or {}).get("evicted_slugs") or []),
            "slots": list((remote or {}).get("slots") or []),
            "capacity": (remote or {}).get("capacity"),
        }

    def stop_preview(self, task, repo_path_override: Optional[str] = None) -> Dict[str, Any]:
        slug = self._task_slug(task)
        raw_repo = self._raw_repo_path(task, repo_path_override)
        return self.stop_preview_by_slug(slug, raw_repo)

    def stop_preview_by_slug(self, slug: str, raw_repo: str = "") -> Dict[str, Any]:
        remote = self._call_remote_worktree(
            "preview/stop",
            {"repo_path": raw_repo, "slug": slug},
            timeout=25,
        )
        ok = bool((remote or {}).get("success", False))
        return {
            "supported": bool((remote or {}).get("supported", True)),
            "success": ok,
            "running": False,
            "active_for_task": False,
            "slug": "",
            "branch": "",
            "mode": "",
            "preview_url": str((remote or {}).get("preview_url") or ""),
            "backend_url": str((remote or {}).get("backend_url") or ""),
            "message": (remote or {}).get("message", "Test-Preview gestoppt."),
            "evicted_slugs": [],
            "slots": list((remote or {}).get("slots") or []),
            "capacity": (remote or {}).get("capacity"),
        }

    def stop_preview_if_awake(self, task, repo_path_override: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Stoppt eine laufende Preview nach Merge nur, wenn der Worker bereits wach ist."""
        raw_repo = self._raw_repo_path(task, repo_path_override)
        if not raw_repo:
            return None
        return self.stop_preview_slug_if_awake(self._task_slug(task), raw_repo)

    def stop_preview_slug_if_awake(self, slug: str, raw_repo: str = "") -> Optional[Dict[str, Any]]:
        """Stoppt eine laufende Preview ohne DB-Zugriff (sicher für Hintergrund-Threads nach Commit)."""
        if not raw_repo or not slug:
            return None
        from apps.ai_assistant.worker_service import WorkerService

        if not WorkerService().get_status(timeout=1.0).get("is_awake"):
            return None
        return self.stop_preview_by_slug(slug, raw_repo)
