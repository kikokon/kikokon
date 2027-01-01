"""Was KIKokon von einem Git-Server braucht. PR- und CI-Daten sind Dictionaries mit denselben Feldern wie bisher."""
from collections.abc import Callable
from typing import Any, Optional, Protocol

from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

# Sekunden, auch getrennt für Verbinden und Lesen
Timeout = float | tuple[float, float]


class GitServer(Protocol):
    # Repo
    def parse_repo(self, git_url: str) -> tuple[str, str, str]:
        """(Basis-URL, Besitzer, Name). Lehnt Adressen außerhalb des eingestellten Servers ab."""

    def clone_name(self, git_url: str) -> str:
        """Name des Repos zu einer Adresse, die ein Worker klonen darf. Strenger als parse_repo: nur genau dieses Repo."""

    def check_repo(self, git_url: str) -> None:
        """Prüft vor dem Verbinden, ob das Repo nutzbar ist. Meldungen nennen weder Adresse noch Token."""

    def create_repo(self, owner: str, name: str) -> str:
        """Legt ein Repo an und liefert seine git_url. GitServerUnsupported, wenn das nicht geht."""

    def repo_id(self, task: Task) -> str:
        """Feste Kennung des Repos zum Task. Eine Freigabe gilt nur für dieses Repo."""

    # Branches
    def get_branch_head(self, task: Task, branch: str) -> str: ...

    def get_repo_head(self, git_url: str, branch: str = "main") -> str:
        """Wie get_branch_head, aber zu einer Repo-Adresse statt zu einem Task."""

    def find_branch(self, git_url: str, branch: str) -> Optional[str]:
        """Commit des Branches. None, wenn es ihn nicht gibt."""

    def create_branch(self, git_url: str, branch: str, sha: str) -> None: ...

    def compare(self, git_url: str, older: str, newer: str) -> dict:
        """Commits, die nur im zweiten Stand stecken: `total`, `messages` und ob das alle sind (`complete`)."""

    def commit_includes(self, task: Task, image_commit: str, merge_commit: str) -> bool: ...

    def is_ancestor(self, task: Task, commit: str, head: str, *, next_timeout: Callable[[], Timeout]) -> bool:
        """Nachweis, dass `commit` in `head` steckt. `next_timeout` liefert vor jeder Anfrage das Zeitlimit."""

    # Dateien
    def read_file(self, git_url: str, path: str, ref: str = "", *, max_bytes: int, timeout: float = 15) -> str:
        """Text einer Datei. Ohne `ref` gilt der Standardbranch. Größere Dateien werden abgelehnt."""

    def list_files(self, git_url: str, ref: str = "", *, limit: int = 5000) -> dict:
        """Dateien zu einem Stand: `ref`, `sha`, `files` (je `path` und `size`) und ob die Liste gekürzt ist (`truncated`)."""

    def changed_files(self, git_url: str, older: str, newer: str) -> list[dict]:
        """Unterschiede zweier Stände, je `path` und `status` (added, modified, removed …). Nie eine gekürzte Liste."""

    def commit_files(self, git_url: str, base: str, branch: str, message: str, files: dict[str, str]) -> None:
        """Legt einen neuen Branch von `base` an und schreibt die Dateien in einem Commit hinein."""

    # Pull-Requests
    def publish_pull(self, task: Task, branch: str, base: str, published_sha: str) -> dict:
        """Legt den PR zum Branch an oder aktualisiert ihn."""

    def get_pull(self, task: Task, *, number: Optional[int] = None, timeout: Timeout = 10) -> dict: ...

    def get_settled_pull(self, task: Task, max_wait: Optional[int] = None) -> dict:
        """Wie get_pull, wartet aber kurz, solange der Server die Mergebarkeit noch berechnet."""

    def find_pull(self, task: Task, target_branch: str) -> Optional[dict]: ...

    def merge_pull(self, task: Task, head_sha: str) -> None:
        """Merged genau diesen freigegebenen Stand. GitServerConflict, wenn er sich geändert hat."""

    # Pull-Requests ohne Task (Rückführung eines Hotfix)
    def get_repo_pull(self, git_url: str, number: int) -> Optional[dict]:
        """Mit `body`. None, wenn es den PR nicht gibt oder er aus einem Fork kommt. Ob es der gesuchte PR ist, prüft der Aufrufer."""

    def find_repo_pull(self, git_url: str, head: str, base: str) -> Optional[dict]:
        """Offener PR vom Branch `head` nach `base`."""

    def create_repo_pull(self, git_url: str, head: str, base: str, title: str, body: str) -> dict: ...

    def get_pull_files(self, task: Task, number: int) -> list[dict]:
        """Geänderte Dateien eines PRs, je `path` und `status`. Bei sehr großen PRs nur der Anfang."""

    def recent_closed_pulls(self, git_url: str) -> list[dict]: ...

    # Prüfungen
    def get_repo_check_state(self, git_url: str, sha: str) -> str:
        """success, failure, pending oder none, wenn es zu diesem Commit keine Prüfung gibt."""

    def get_check_state(
        self, task: Task, sha: str, *, exclude_pull_request: bool = False, include_run_fallback: bool = False,
        dispatch: Optional[dict] = None,
    ) -> dict: ...

    def get_push_jobs(self, task: Task, sha: str, branch: str) -> tuple[Optional[int], list[dict]]: ...

    def actions_disabled(self, task: Task) -> bool: ...

    def stage_update(self, git_url: str, staging_sha: str, main_sha: str) -> dict: ...

    def is_build_running(self, git_url: str, sha: str) -> bool: ...

    def restart_checks(self, git_url: str, ref: str, *, workflow: str = "ci-cd.yml", head_sha: str = "") -> dict: ...

    def can_restart_checks(self, git_url: str) -> bool:
        """Ob restart_checks für diese Adresse möglich ist, ohne Anfrage an den Server."""

    def get_job_log(self, task: Task, run_url: str, job_name: str = "") -> str: ...

    # Issues, Projekt und Release
    def sync_task(self, task: Task) -> Task:
        """Legt zum Task ein Issue an, falls es noch keines gibt."""

    def close_task_issue(self, task: Task, timeout: int = 10) -> None: ...

    def sync_project(self, project: Project) -> dict[str, Any]: ...

    def sync_milestone(self, release: ProjectRelease, close_if_prod: bool = False) -> Optional[int]: ...

    def sync_release(self, release: ProjectRelease) -> Optional[int]: ...

    # Webhook
    def process_webhook(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]: ...
