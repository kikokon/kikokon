"""Forgejo als Git-Server (siehe `GitServer` in `apps/git_server/base.py`).

Die Module werden erst beim Aufruf geladen. Sie importieren selbst Teile der Fachlogik, sonst gäbe es einen Importkreis.
"""
from collections.abc import Callable
from typing import Any, Optional

from apps.projects.models import Project, ProjectRelease
from apps.tasks.models import Task

from .. import shared
from ..base import Timeout
from ..errors import WRONG_ADDRESS, GitServerError, GitServerUnsupported


class ForgejoServer:
    def parse_repo(self, git_url: str) -> tuple[str, str, str]:
        from . import pulls

        return pulls.parse_forgejo_repo(git_url)

    def clone_name(self, git_url: str) -> str:
        return shared.clone_name(git_url, self.parse_repo)

    def check_repo(self, git_url: str) -> None:
        from . import pulls

        try:
            pulls.parse_forgejo_repo(git_url)
        except pulls.ForgejoSyncError:
            raise GitServerError(WRONG_ADDRESS) from None

    def create_repo(self, owner: str, name: str) -> str:
        # Das Anlegen mit Rollen-Freigabe (TW-24) gibt es noch nicht.
        raise GitServerUnsupported("KIKokon kann noch keine Repos anlegen. Bitte das Repo von Hand in Forgejo anlegen.")

    def repo_id(self, task: Task) -> str:
        from . import pulls

        return pulls.repo_id(task)

    def get_branch_head(self, task: Task, branch: str) -> str:
        from . import pulls

        return pulls.get_branch_head(task, branch)

    def get_repo_head(self, git_url: str, branch: str = "main") -> str:
        from . import pulls

        return pulls.get_repo_head(git_url, branch)

    def find_branch(self, git_url: str, branch: str) -> Optional[str]:
        from . import pulls

        return pulls.find_branch(git_url, branch)

    def create_branch(self, git_url: str, branch: str, sha: str) -> None:
        from . import pulls

        return pulls.create_branch(git_url, branch, sha)

    def compare(self, git_url: str, older: str, newer: str) -> dict:
        from . import pulls

        return pulls.compare(git_url, older, newer)

    def commit_includes(self, task: Task, image_commit: str, merge_commit: str) -> bool:
        from . import pulls

        return pulls.commit_includes(task, image_commit, merge_commit)

    def is_ancestor(self, task: Task, commit: str, head: str, *, next_timeout: Callable[[], Timeout]) -> bool:
        from . import pulls

        return pulls.commit_is_ancestor(task, commit, head, next_timeout=next_timeout)

    def read_file(self, git_url: str, path: str, ref: str = "", *, max_bytes: int, timeout: float = 15) -> str:
        from . import files

        return files.read_file(git_url, path, ref, max_bytes=max_bytes, timeout=timeout)

    def list_files(self, git_url: str, ref: str = "", *, limit: int = 5000) -> dict:
        from . import files

        return files.list_files(git_url, ref, limit=limit)

    def changed_files(self, git_url: str, older: str, newer: str) -> list[dict]:
        from . import files

        return files.changed_files(git_url, older, newer)

    def commit_files(self, git_url: str, base: str, branch: str, message: str, files: dict[str, str]) -> None:
        from . import files as module

        return module.commit_files(git_url, base, branch, message, files)

    def get_pull_files(self, task: Task, number: int) -> list[dict]:
        from . import files

        return files.get_pull_files(task, number)

    def recent_closed_pulls(self, git_url: str) -> list[dict]:
        from . import files

        return files.recent_closed_pulls(git_url)

    def get_repo_check_state(self, git_url: str, sha: str) -> str:
        from . import files

        return files.get_repo_check_state(git_url, sha)

    def publish_pull(self, task: Task, branch: str, base: str, published_sha: str) -> dict:
        from . import pulls

        return pulls.create_or_update_pr(task, branch, base, published_sha)

    def get_pull(self, task: Task, *, number: Optional[int] = None, timeout: Timeout = 10) -> dict:
        from . import pulls

        return pulls.get_pr(task, number=number, timeout=timeout)

    def get_settled_pull(self, task: Task, max_wait: Optional[int] = None) -> dict:
        from . import pulls

        return pulls.get_pr_settled(task, max_wait)

    def find_pull(self, task: Task, target_branch: str) -> Optional[dict]:
        from . import pulls

        return pulls.find_pr_for_task(task, target_branch)

    def merge_pull(self, task: Task, head_sha: str) -> None:
        from . import pulls

        pulls.merge_pr(task, head_sha)

    def get_repo_pull(self, git_url: str, number: int) -> Optional[dict]:
        from . import pulls

        return pulls.get_repo_pull(git_url, number)

    def find_repo_pull(self, git_url: str, head: str, base: str) -> Optional[dict]:
        from . import pulls

        return pulls.find_repo_pull(git_url, head, base)

    def create_repo_pull(self, git_url: str, head: str, base: str, title: str, body: str) -> dict:
        from . import pulls

        return pulls.create_repo_pull(git_url, head, base, title, body)

    def actions_disabled(self, task: Task) -> bool:
        from . import pulls

        return pulls.actions_disabled(task)

    def stage_update(self, git_url: str, staging_sha: str, main_sha: str) -> dict:
        from . import stage

        return stage.stage_update(git_url, staging_sha, main_sha)

    def is_build_running(self, git_url: str, sha: str) -> bool:
        from . import pulls

        return pulls.is_build_running(git_url, sha)

    def get_check_state(
        self, task: Task, sha: str, *, exclude_pull_request: bool = False, include_run_fallback: bool = False,
        dispatch: Optional[dict] = None,
    ) -> dict:
        from . import pulls

        return pulls.get_ci_state(
            task, sha, exclude_pull_request=exclude_pull_request, include_run_fallback=include_run_fallback,
            dispatch=dispatch,
        )

    def get_push_jobs(self, task: Task, sha: str, branch: str) -> tuple[Optional[int], list[dict]]:
        from . import pulls

        return pulls.get_push_jobs(task, sha, branch)

    def restart_checks(self, git_url: str, ref: str, *, workflow: str = "ci-cd.yml", head_sha: str = "") -> dict:
        from . import pulls

        return pulls.dispatch_repo_workflow(git_url, ref, workflow=workflow, head_sha=head_sha)

    def can_restart_checks(self, git_url: str) -> bool:
        from . import pulls

        return pulls.can_dispatch_workflow(git_url)

    def get_job_log(self, task: Task, run_url: str, job_name: str = "") -> str:
        from . import pulls

        return pulls.fetch_ci_job_log(task, run_url, job_name)

    def sync_task(self, task: Task) -> Task:
        from . import pulls

        return pulls.sync_task_to_forgejo(task)

    def close_task_issue(self, task: Task, timeout: int = 10) -> None:
        from . import pulls

        pulls.close_task_issue(task, timeout)

    def sync_project(self, project: Project) -> dict[str, Any]:
        from . import projects

        return projects.sync_project_with_forgejo(project)

    def sync_milestone(self, release: ProjectRelease, close_if_prod: bool = False) -> Optional[int]:
        from . import projects

        return projects.sync_release_milestone_to_forgejo(release, close_if_prod)

    def sync_release(self, release: ProjectRelease) -> Optional[int]:
        from . import projects

        return projects.sync_release_to_forgejo_releases(release)

    def process_webhook(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        from . import webhooks

        return webhooks.process_forgejo_webhook(event_type, payload)
