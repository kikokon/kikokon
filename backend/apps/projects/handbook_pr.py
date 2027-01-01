"""Erzeugt das öffentliche Handbuch mit Django und lässt den Worker einen PR-Zweig veröffentlichen."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import requests
from django.conf import settings
from django.core.management import CommandError, call_command
from django.utils import timezone
from ninja.errors import HttpError

from apps.ai_assistant import maintenance
from apps.ai_assistant.worker_queue import worker_for_new_run
from apps.ai_assistant.worker_selection import WorkerClosed
from apps.ai_assistant.worker_service import WorkerRepoError, WorkerService, worker_repo_path
from apps.cicd.services import validate_deploy_url
from apps.tasks.services_forgejo import ForgejoSyncError, forgejo_request, parse_forgejo_repo
from config.outbound_http import credentialed_request

from .management.commands.export_handbuch import README, previous_files
from .models_applications import resolve_repo


def _export(readme):
    with TemporaryDirectory() as temp:
        output = Path(temp) / "docs" / "handbuch"
        output.mkdir(parents=True)
        index = output / README
        if readme:
            index.write_text(readme, encoding="utf-8")
        previous = sorted(previous_files(index))
        call_command("export_handbuch", "--output", str(output))
        files = {path.name: path.read_text(encoding="utf-8") for path in output.iterdir()}
        return {"files": files, "previous": previous}


def _worker_call(worker, path, payload):
    try:
        response = credentialed_request(
            requests.post, f"{worker.base_url}{path}", base_url=worker.base_url,
            headers=worker.auth_headers(), json=payload, timeout=300,
        )
        if response.status_code != 200:
            raise HttpError(502, f"Der Worker antwortete mit HTTP {response.status_code}.")
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise HttpError(502, "Der Worker konnte das Handbuch nicht verarbeiten.") from exc
    if not isinstance(result, dict) or result.get("success") is not True:
        raise HttpError(409, "Der Worker konnte das Handbuch nicht veröffentlichen. Bitte Repository-Stand und Scans prüfen.")
    return result


@maintenance.guarded("Handbuch veröffentlichen")
def propose_handbook(project):
    git_url, repo_path = resolve_repo(project=project)
    token = settings.FORGEJO_API_TOKEN.strip()
    if not repo_path or not token:
        raise HttpError(409, "Für das Handbuch fehlen der Worker-Repository-Pfad oder die Forgejo-Konfiguration.")
    try:
        replacement = worker_for_new_run(project, start=True)
        if replacement is not None:
            repo_path = worker_repo_path(replacement, project=project)
    except (WorkerClosed, WorkerRepoError) as exc:
        raise HttpError(409, str(exc)) from exc
    worker = WorkerService(replacement)
    try:
        base, owner, repo = parse_forgejo_repo(git_url)
        validate_deploy_url(worker.base_url)
    except (ForgejoSyncError, ValueError) as exc:
        raise HttpError(409, "Das Repository oder der Worker ist nicht freigegeben.") from exc
    if not worker.ensure_awake().get("success"):
        raise HttpError(503, "Der Worker ist nicht erreichbar.")

    target = {"git_url": git_url, "repo_path": repo_path}
    snapshot = _worker_call(worker, "/repo/handbook-base", target)
    if not snapshot.get("base_sha") or not isinstance(snapshot.get("readme"), str):
        raise HttpError(502, "Der Worker hat keinen gültigen Handbuchstand geliefert.")
    try:
        export = _export(snapshot["readme"])
    except (CommandError, OSError, UnicodeError) as exc:
        raise HttpError(409, "Der Handbuchexport ist fehlgeschlagen. Bitte die README.md prüfen.") from exc

    branch = f"docs/handbuch-{timezone.localtime():%Y-%m-%d-%H%M%S}-{uuid4().hex[:8]}"
    result = _worker_call(worker, "/worktree/handbook", {
        **target, **export, "branch": branch, "base_sha": snapshot["base_sha"],
    })
    if result.get("changed") is False:
        return {"message": "Keine Änderungen am Handbuch. Es wurde kein Pull-Request erstellt."}
    if result.get("pushed") is not True:
        raise HttpError(502, "Der Worker hat den Push nicht bestätigt.")

    repository = f"{base}/{owner}/{repo}"
    try:
        response = forgejo_request(
            requests.post, f"{base}/api/v1/repos/{owner}/{repo}/pulls",
            headers={"Authorization": f"token {token}"}, timeout=20,
            json={"head": branch, "base": "main", "title": "Handbuch aktualisieren"},
        )
        number = response.json().get("number") if response.status_code in (200, 201) else None
    except (ForgejoSyncError, ValueError, AttributeError):
        number = None
    if type(number) is not int or number < 1:
        raise HttpError(502, f"Forgejo hat den Pull-Request für {branch} nicht bestätigt.")
    return {"message": "Handbuch aktualisieren", "url": f"{repository}/pulls/{number}", "branch": branch}
