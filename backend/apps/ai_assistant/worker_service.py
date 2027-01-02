import logging
import re
import socket
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import cached_property
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

import requests
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from ninja.errors import HttpError
from requests.exceptions import Timeout

from apps.ai_assistant import worker_access, worker_quota
from apps.ai_assistant.audit_verdict import ANSWER_FORMAT
from apps.ai_assistant.check_tasks import is_check_task
from apps.ai_assistant.models import AgentExecutionRun, PromptLog
from apps.ai_assistant.models_workers import (
    TaskWorkerBinding, Worker, WorkerAddressNotAllowed, WorkerConfigurationError, WorkerCounters, WorkerTokenUnreadable,
    require_allowed_worker_address,
)
from apps.ai_assistant.sandbox_proof import clean_names
from apps.ai_assistant.services import check_ai_execution_guard
from apps.ai_assistant.skills_registry import build_augmented_system_prompt
from apps.git_server.config import git_server_config
from apps.system_settings.credential_targets import target_for
from apps.system_settings.models import SystemSettings, _setting_or_env
from config.cli_adapters import (
    BUILTIN_DEFAULT_ADAPTERS,
    CLI_ADAPTER_IDS,
    installed_agents,
    missing_capability_error,
    normalize_adapter,
    run_label,
)
from config.legacy_names import canonical_profile_id, same_profile_id, worker_env


logger = logging.getLogger(__name__)


WORKER_PROTOCOL_VERSION = "1"
WORKER_PROTOCOL_HEADER = "X-KIKokon-Worker-Protocol"
WORKER_PROTOCOL_MISMATCH = "Worker und Backend haben unterschiedliche Stände"


def worker_protocol_error(status: dict) -> str:
    # Agenten vor dem Versionsheader sprechen das bisherige Protokoll 1.
    version = str(status.get("protocol_version") or "1")
    if version != WORKER_PROTOCOL_VERSION:
        return f"{WORKER_PROTOCOL_MISMATCH} (Worker-Protokoll {version}, Backend {WORKER_PROTOCOL_VERSION})."
    return ""


class WorkerRepoError(ValueError):
    """Fehler der Repo-Zuordnung vor dem Start eines Jobs."""


class WorkerRepoMissing(WorkerRepoError):
    """Es ist kein Repo-Pfad eingerichtet und keiner ableitbar."""


def _missing_root_message(worker: Worker) -> str:
    return f"Für Worker {worker.name} fehlt die Einstellung „Repo-Wurzel“. Bitte in der Worker-Verwaltung eintragen."


def _worker_path(raw: str) -> PurePosixPath:
    if not isinstance(raw, str) or "\x00" in raw or "\\" in raw:
        raise WorkerRepoError("Ungültiger Worker-Pfad.")
    path = PurePosixPath(raw)
    if path.anchor != "/" or ".." in path.parts:
        raise WorkerRepoError("Ungültiger Worker-Pfad.")
    return path


def validate_clone_url(git_url: str) -> str:
    """Name des Repos, wenn der eingestellte Git-Server nutzbar ist und die Adresse zu ihm gehört."""
    from apps.git_server import GitServerError, git_server

    if error := git_server_config().blocking_error:
        raise WorkerRepoError(error)
    try:
        return git_server().clone_name(git_url)
    except GitServerError as exc:
        raise WorkerRepoError(str(exc)) from None


def check_project_assignment(worker: Worker, project) -> None:
    if getattr(project, "pk", None):
        assigned = project.workers.all()
        if assigned.exclude(pk=worker.pk).exists() and not assigned.filter(pk=worker.pk).exists():
            raise WorkerRepoError(f"Worker {worker.name} ist dem Projekt nicht zugeordnet.")


def _works_in(worker: Worker, task, repo: str, binding) -> bool:
    """Liegt der Worktree des Tasks auf diesem Worker in diesem Repo? Ist der Ort einer Bindung unbekannt, zählt er dazu."""
    from .sandbox_service import TaskWorktreeService
    from .worker_bindings import _recorded_target, _slugs

    if not getattr(task, "pk", None):
        return False
    if binding and binding.repo_path == "":
        return False
    path = task.execution_runs.filter(
        Q(worker=worker) | Q(worker__isnull=True), worktree_path__isnull=False,
    ).exclude(worktree_path="").order_by("-created_at").values_list("worktree_path", flat=True).first()
    target = _recorded_target(path, _slugs(TaskWorktreeService(), task)) if path else None
    if target is None:
        return bool(binding or path)
    return PurePosixPath(target.repo_path) == PurePosixPath(repo)


def worker_repo_path(
    worker: Worker | None, task=None, *, project=None, fallback="", repo=None, keep_worktree: bool = True,
) -> str:
    """Repo-Pfad auf dem Worker. `keep_worktree=False`: ohne Rücksicht auf einen vorhandenen Worktree des Tasks."""
    from apps.projects.models_applications import task_application, task_repo
    from apps.git_server import GitServerError, git_server

    binding = None
    if keep_worktree and worker and getattr(task, "pk", None):
        binding = TaskWorkerBinding.objects.filter(task_id=task.pk, worker=worker).first()
        if binding and binding.repo_path:
            path = _worker_path(binding.repo_path)
            validate_worker_paths(worker, str(path))
            return str(path)
    if repo is not None:
        git_url, configured = repo
    elif task is not None:
        git_url, configured = task_repo(task)
        project = getattr(task, "project", None)
    else:
        git_url = getattr(project, "git_url", "")
        configured = (getattr(project, "repo_path", "") or "").strip()
    if worker is None or (project is None and not git_url and not configured):
        return fallback or configured
    first = Worker.objects.values_list("pk", flat=True).first() == worker.pk
    if first and task is not None and project is not None and task_application(task) == project.primary_application:
        # Es gilt der Pfad der Hauptanwendung. Ein Worktree aus der Zeit mit Vorrang des Projektpfads bleibt in Gebrauch.
        own = (project.repo_path or "").strip()
        if keep_worktree and own and own != configured and _works_in(worker, task, own, binding):
            configured = own
    if first and configured:
        path = _worker_path(configured)
    else:
        if not worker.repo_root.strip():
            raise WorkerRepoMissing(_missing_root_message(worker))
        try:
            name = git_server().parse_repo(git_url)[2]
        except GitServerError:
            if not git_url:
                raise WorkerRepoMissing("Am Projekt fehlt das Git-Repository.") from None
            raise WorkerRepoError("Der Repo-Name ist ungültig oder fehlt.") from None
        path = _worker_path(worker.repo_root.strip()) / name
    validate_worker_paths(worker, str(path))
    return str(path)


def clone_target(worker, project, *, task=None, auto: bool = False):
    from apps.projects.models_applications import task_repo

    check_project_assignment(worker, project)
    name = validate_clone_url(task_repo(task)[0] if task is not None else project.git_url.strip())
    if not worker.repo_root.strip():
        if auto:
            raise WorkerRepoError(
                f"Repo {name} fehlt auf Worker {worker.name}. "
                "Für das automatische Anlegen bitte die Repo-Wurzel in der Worker-Verwaltung eintragen."
            )
        raise WorkerRepoMissing(_missing_root_message(worker))
    return worker_repo_path(worker, task, project=project)


def validate_worker_paths(worker: Worker | None, repo: str, *, status=None, cwd="") -> None:
    if worker is None:
        return
    # Importierte Alt-Worker ohne konfigurierte Wurzel überlassen die Freigabe dem Agenten.
    if not worker.repo_root and not status and not cwd and not PurePosixPath(repo).is_absolute():
        if ".." in PurePosixPath(repo).parts or "\x00" in repo:
            raise WorkerRepoError("Ungültiger Worker-Pfad.")
        return
    path = _worker_path(repo)
    root = _worker_path(worker.repo_root.strip()) if worker.repo_root.strip() else path.parent
    if path == root or not path.is_relative_to(root):
        raise WorkerRepoError("Der Repo-Pfad liegt außerhalb der Repo-Wurzel.")
    if cwd:
        directory = _worker_path(cwd)
        if directory == root or not directory.is_relative_to(root):
            raise WorkerRepoError("Der Arbeitsordner liegt außerhalb der Repo-Wurzel.")
    for key in ("allowed_repo_roots", "repo_roots", "allowed_roots"):
        if key in (status or {}):
            roots = status[key]
            if not isinstance(roots, list) or not any(root.is_relative_to(_worker_path(item)) for item in roots):
                raise WorkerRepoError("Die Repo-Wurzel ist auf dem Worker nicht freigegeben.")


MISSING_DIRECTORY = "Repository oder Arbeitsverzeichnis existiert nicht."


def missing_repo_message(worker: Worker | None, task, repo: str, message: str, *, cwd: str = "", project=None) -> str:
    if worker is None:
        return ""
    repo_errors = (
        "Dort liegt kein Git-Repository, und git_url fehlt.",
        f"Kein Git-Repository unter {repo} und keine git_url übergeben.",
        f"Kein Git-Repository unter {repo} und git_url wurde nicht übergeben.",
        f"Repository unter {repo} noch nicht geklont.",
        f"Repository unter {repo} noch nicht geklont (wird beim KI-Start automatisch angelegt).",
    )
    if message not in repo_errors and not (message == MISSING_DIRECTORY and repo and cwd == repo):
        return ""
    from apps.projects.models_applications import task_repo
    from apps.git_server import GitServerError, git_server

    try:
        name = git_server().parse_repo(project.git_url if project is not None else task_repo(task)[0])[2]
    except GitServerError:
        name = PurePosixPath(repo).name
    return f"Repo {name} fehlt auf Worker {worker.name}"


def check_execution_directory(worker: Worker | None, task, repo: str, cwd: str, result: dict) -> None:
    if worker is None or result["success"] or not repo:
        return
    missing = missing_repo_message(worker, task, repo, result["error"], cwd=cwd)
    if missing:
        result.update(error=missing, output=missing, repo_missing=True, incidents=[])
    elif result["error"] == MISSING_DIRECTORY and cwd:
        result.update(output=MISSING_DIRECTORY, worktree_missing=True, incidents=[])


def start_open_since(context: dict | None) -> datetime | None:
    try:
        return datetime.fromisoformat((context or {}).get(START_OPEN_SINCE) or "")
    except (TypeError, ValueError):
        return None


RENDER_TIMEOUT_SECONDS = 95
JOB_POLL_SECONDS = 5
# Maximale Wartezeit bei einem durchgehenden Ausfall des Agenten.
JOB_UNREACHABLE_GRACE_SECONDS = 300
# Reserve über das Zeitlimit der CLI hinaus: Der Agent beendet den Lauf selbst und meldet dann das Ergebnis.
JOB_RESULT_GRACE_SECONDS = 120
# So lange nach einem unbestätigten Jobstart kann der Auftrag noch verspätet am Worker ankommen.
JOB_START_GRACE_SECONDS = 180
# Schlüssel in resume_context: Zeitpunkt eines Jobstarts, den der Worker noch nicht bestätigt hat.
START_OPEN_SINCE = "start_open_since"
# Diese Felder meldet jeder Worker-Agent seit der ersten Fassung, aber nur im vollständigen Status (TW-857).
STATUS_FIELDS = frozenset({"host", "mac", "claude_installed"})
# Schlüssel in resume_context: Dieser Lauf merkt seinen Job vor dem Senden vor. Ohne Job-ID ging also nichts hinaus.
# Bei Läufen älterer Versionen fehlt er.
START_TRACKED = "start_tracked"
# Schlüssel in resume_context: Die Startangaben eines Laufs der vorigen Version ließen sich nicht mehr lesen.
START_UNREADABLE = "start_unreadable"
DEFAULT_IDLE_EXIT_SECONDS = 90

# Ausgang eines CLI-Laufs, wie er am Lauf gespeichert wird
OUTCOME_LABELS = {
    "OK": "OK",
    "TIMEOUT": "ZEITLIMIT",
    "HUNG": "HING",
    "ERROR": "FEHLER",
    "INTERRUPTED": "UNTERBROCHEN",
    "CANCELLED": "ABGEBROCHEN",
    "LOST": "UNTERBROCHEN",
    "UNREACHABLE": "UNTERBROCHEN",
}


MODELS_CACHE_SECONDS = 3600
SUPPORTED_CLI_ADAPTERS = CLI_ADAPTER_IDS  # TW-571: zentrale Liste in config/cli_adapters.py
PURPOSE_LABELS = {
    "IMPLEMENTATION": "Umsetzung",
    "CODE_REVIEW": "Code-Review",
    "TROUBLESHOOT": "Fehleranalyse",
    "YAML_GEN": "YAML-Generierung",
    "ANALYSIS": "Überschneidungsanalyse",
    "CUSTOM": "Allgemein",
}


def cli_model_name(cli: Any) -> str:
    """Modellbezeichnung eines Worker-CLI-Laufs ohne eigene Modellangabe, z. B. ``worker-claude-cli``."""
    name = canonical_profile_id(cli) or "cli"
    return f"{name}-cli" if name.startswith("worker-") else f"worker-{name}-cli"


def profile_model_fields(profile: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Modell, Ausweichmodell und Denkaufwand eines Profils (nur gesetzte Felder).

    Leer heißt: Es gilt die Config-Datei der CLI auf dem Worker, wie vor der Modellwahl.
    """
    fields: Dict[str, str] = {}
    for key in ("model", "fallback_model", "reasoning_effort"):
        value = str((profile or {}).get(key) or "").strip()
        if value:
            fields[key] = value
    return fields


# TW-506: Gilt für alle Worker-Profile mit Schreibrechten. Ein kaputter Heredoc hat Zeilen eines README-Textes
# als Befehle ausgeführt; Dateiinhalte deshalb nie über die Shell erzeugen.
WORKER_SHELL_RULE = (
    "Shell-Regel (Schutzgeländer): Dateiinhalte immer mit dem Editier-/Schreibwerkzeug erzeugen, nie per Heredoc, "
    "`echo` oder `cat <<` in der Shell. Keine Befehle gegen fremde Container, Compose-Projekte, Datenbanken oder "
    "Dateien außerhalb des eigenen Task-Worktrees; gesperrte Befehle nicht umgehen, sondern im Bericht nennen. "
    # TW-573: /tmp liegt auf dem Worker im RAM (tmpfs); jeder Job bekommt sein eigenes $TMPDIR auf der Platte.
    "Temporäre Dateien ausschließlich in `$TMPDIR` ablegen (nicht direkt in `/tmp`) und keine eigene venv anlegen "
    "(die vorbereitete Prüfumgebung im PATH nutzen). "
    # TW-514: Der Secret-Scan (gitleaks) prüft jeden Commit des PRs; ein Fund lässt sich danach nur durch
    # Umschreiben der Historie beheben.
    "Keine Zugangsdaten im Klartext, auch nicht in Tests; Testwerte zur Laufzeit zusammensetzen. "
    # TW-590: Der Export-Scan prüft Code, Tests und Doku auf private Bezüge; Treffer blockieren den Push.
    "Keine echten Personen-, Konto-, Firmen- oder Ortsnamen, keine Heimnetz-Adressen und keine lokalen Pfade "
    "in Code, Tests, Doku und Commit-Texten; stattdessen neutrale Testwerte (z. B. `po-test`, `example.org`)."
)
MAX_INCIDENTS = 50


def with_worker_shell_rule(prompt: str) -> str:
    return prompt if WORKER_SHELL_RULE in prompt else f"{prompt.rstrip()}\n\n{WORKER_SHELL_RULE}"


def _setting_lines(value: str) -> list:
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def command_guard_config() -> Dict[str, Any]:
    """Schutzgeländer-Konfiguration für den Worker-Agenten (SystemSettings, TW-506). Im Zweifel aktiv."""
    try:
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        return {
            "enabled": bool(cfg.worker_command_guard_enabled),
            "allowed_containers": _setting_lines(cfg.worker_command_guard_allowed_containers),
            "write_paths": _setting_lines(cfg.worker_command_guard_write_paths),
        }
    except Exception:
        return {"enabled": True, "allowed_containers": [], "write_paths": []}


def repo_context_max_bytes() -> int:
    """So viel genannte Dateien darf der Worker einem lesenden Lauf im Repo mitgeben (TW-828)."""
    from apps.system_settings.models import SystemSettings

    return SystemSettings.objects.filter(pk=1).values_list("repo_context_max_bytes", flat=True).first() or 60_000


def check_allowed_commands_config() -> list:
    """Freigegebene Prüfbefehle für Prüfaufgaben aus den Systemeinstellungen (TW-558)."""
    try:
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        return _setting_lines(cfg.worker_check_allowed_commands)
    except Exception:
        from apps.system_settings.models import SystemSettings

        return _setting_lines(SystemSettings.DEFAULT_CHECK_ALLOWED_COMMANDS)


USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "total_tokens",
)


def clean_reported_model(raw: Any) -> Optional[str]:
    """Vom Worker gemeldetes Modell; None, wenn es fehlt oder leer ist."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned[:100] if cleaned else None


def clean_optional_nonneg_int(raw: Any) -> Optional[int]:
    """Nicht-negative Ganzzahl (inkl. 0) oder None, wenn nicht gemeldet."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw >= 0:
        return raw
    return None


def clean_usage(raw: Any) -> Optional[Dict[str, Optional[int]]]:
    """Token-Verbrauch nach Kern-Worker-Vertrag; bewahrt 0 vs. None je Feld."""
    if not isinstance(raw, dict):
        return None
    return {field: clean_optional_nonneg_int(raw.get(field)) for field in USAGE_FIELDS}


def clean_incidents(raw) -> list:
    """Zwischenfälle aus der Worker-Antwort (nur wohlgeformte Einträge, gekürzt)."""
    incidents = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not item.get("kind"):
            continue
        incidents.append({
            key: (str(item.get(key) or "")[:2000] if key != "at" else item.get("at"))
            for key in ("kind", "rule", "reason", "tool", "command", "at")
        })
    return incidents[:MAX_INCIDENTS]


def incident_steps(incidents: list) -> list:
    """Lauf-Schritte für gesperrte Befehle. Format für den Folgetask „Zwischenfälle sichtbar machen“:
    type=WARNING, code=<kind>, incident={kind, rule, reason, tool, command, at}."""
    steps = []
    for incident in clean_incidents(incidents):
        if incident["kind"] == "CHECK_REPO_MODIFIED":
            title = "Zwischenfall: Prüfaufgabe hat Dateien geändert"
            detail = incident["reason"] or f"Geänderte Dateien: {incident['command']}"
        else:
            title = "Zwischenfall: Befehl vom Schutzgeländer gesperrt"
            detail = f"{incident['reason']}\nBefehl: {incident['command']}".strip()
        steps.append({
            "type": "WARNING", "code": incident["kind"],
            "title": title, "detail": detail[:500],
            "incident": incident,
        })
    return steps


def idle_exit_seconds() -> int:
    """Leerlauf-Abbruch für hängende CLIs in Sekunden (SystemSettings, 0 = aus)."""
    try:
        from apps.system_settings.models import SystemSettings

        return max(0, min(3600, int(SystemSettings.get_solo().ai_cli_idle_exit_seconds)))
    except Exception:
        return DEFAULT_IDLE_EXIT_SECONDS


def outcome_from_error(error: str) -> str:
    """Ausgang eines Laufs über den alten /execute-Weg, der nur einen Fehlertext liefert."""
    text = (error or "").lower()
    if "zeitüberschreitung" in text or "zeitlimit" in text or "timed out" in text or "timeout" in text:
        return "ZEITLIMIT"
    return "FEHLER" if text else "OK"


def is_agent_reachable(status: Optional[Dict[str, Any]]) -> bool:
    """True, wenn der Worker-Agent (nicht nur der Host) erreichbar ist."""
    if not isinstance(status, dict):
        return False
    return bool(status.get("is_awake") and status.get("agent_reachable", True))


def get_worker_token() -> str:
    """Gemeinsames Bearer-Token für den Worker-Agenten (Settings oder Umgebung)."""
    try:
        from django.conf import settings

        configured = getattr(settings, "WORKER_TOKEN", None)
        if configured is not None:
            token = str(configured).strip()
            if token:
                return token
    except Exception:
        pass
    return worker_env("WORKER_TOKEN")


def worker_target_is_approved(base_url: str) -> bool:
    """Prüft die konkrete Worker-Adresse vor der Weitergabe von Zugangsdaten."""
    from apps.system_settings.credential_targets import allowed_target, approved_target, default_target
    if not allowed_target("worker_host", base_url):
        return False
    if base_url == default_target("worker_host"):
        return True
    try:
        approvals = SystemSettings.objects.filter(pk=1).values_list("approved_credential_targets", flat=True).first() or {}
    except Exception:
        return False
    return approved_target("worker_host", base_url, approvals)


def _legacy_worker_host() -> str:
    host = SystemSettings.objects.filter(pk=1).values_list("worker_host", flat=True).first()
    return (host or "").strip() or _setting_or_env("WORKER_HOST")


def _legacy_token_for(base_url: str) -> str:
    try:
        if base_url == target_for("worker_host", _legacy_worker_host()) and worker_target_is_approved(base_url):
            return get_worker_token()
    except Exception:
        return ""
    return ""


QUOTA_INTERVAL_HEADER = "X-KIKokon-Codex-Quota-Interval"


def _worker_headers(token: str, extra: dict[str, str] | None) -> dict[str, str]:
    headers: Dict[str, str] = {
        **{key: value for key, value in (extra or {}).items() if key.lower() != "authorization"},
        WORKER_PROTOCOL_HEADER: WORKER_PROTOCOL_VERSION,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def worker_auth_headers(extra: Optional[Dict[str, str]] = None, *, base_url: str = "") -> Dict[str, str]:
    """Kompatibilität für Aufrufer, die nur die Zieladresse kennen."""
    worker = Worker.objects.order_by("pk").first()
    if worker is not None:
        if worker.address != base_url:
            return _worker_headers("", extra)
        return WorkerService(worker).auth_headers(extra)
    return _worker_headers(_legacy_token_for(base_url) if base_url else "", extra)


CLI_WORKER_DISABLED_MESSAGE = "CLI-Worker ist im aktuellen Betriebsprofil deaktiviert."
WAKE_PAUSED_MESSAGE = "Worker nicht erreichbar. Der letzte Weckversuch ist noch nicht lange her."
WOL_DISABLED_MESSAGE = "Wake-on-LAN ist im aktuellen Betriebsprofil deaktiviert."
# Eine Grenze für alle Abfragen, sonst gilt ein langsamer Worker je nach Aufrufer als erreichbar oder nicht.
ALWAYS_ON_STATUS_TIMEOUT = 5
ALWAYS_ON_MESSAGE = "Der Worker läuft dauerhaft. Schlafen und Wecken sind für ihn abgeschaltet."
ALWAYS_ON_NOT_CHECKED = "Worker noch nicht geprüft. Der Stand erscheint nach der nächsten Abfrage im Hintergrund."
SWITCHED_OFF_MESSAGE = "Der Worker ist absichtlich ausgeschaltet."
TOKEN_REJECTED_MESSAGE = "Token passt nicht. Bitte das Token in der Worker-Verwaltung mit dem Token des Workers abgleichen."
ALWAYS_ON_UNREACHABLE = "Worker nicht erreichbar. Er läuft dauerhaft und wird nicht geweckt."


def is_cli_worker_enabled() -> bool:
    """True, wenn das aktive Betriebsprofil entfernte CLI-Worker zulässt (TW-424)."""
    from config.profiles import has_capability

    return has_capability("cli_worker_enabled")


def worker_start_block_reason(*, for_update: bool = False) -> str | None:
    """Starts mit doctor_worker serialisieren. Bereits laufende Jobs dürfen weiter abgefragt werden."""
    if for_update:
        disconnected = SystemSettings.get_solo(for_update=True).worker_disconnected
    else:
        disconnected = SystemSettings.worker_is_disconnected()
    if disconnected:
        return "Der Worker ist getrennt. Neue Läufe sind gesperrt."
    return None


def is_wol_enabled() -> bool:
    """True, wenn das aktive Betriebsprofil Wake-on-LAN zulässt (TW-424)."""
    from config.profiles import has_capability

    return has_capability("wol_enabled")


def _redact(text: str) -> str:
    from apps.cicd.ci_log import redact

    return redact(text)


def _worker_error_reason(status_code: int, data: Any) -> str:
    """Grund aus einer Fehlerantwort des Workers, ohne Zugangsdaten (git nennt in Fehlern die ganze URL)."""
    reason = str((data.get("message") or data.get("error") or "") if isinstance(data, dict) else "").strip()
    return _redact(reason)[:300] or f"HTTP {status_code} ohne Begründung"


def _mask_worker_error(value, token, address, host, *, error_field=False):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            masked_key = key.replace(token, "***") if token else key
            result[masked_key] = _mask_worker_error(
                item, token, address, host, error_field=error_field or key in ("error", "message", "status_detail")
            )
        return result
    if isinstance(value, list):
        return [_mask_worker_error(item, token, address, host, error_field=error_field) for item in value]
    if isinstance(value, str):
        if token:
            value = value.replace(token, "***")
        if error_field:
            for secret in (address, host):
                if secret:
                    value = value.replace(secret, "***")
            return re.sub("authorization", "***", value, flags=re.IGNORECASE)
    return value


def _model_entries(raw: object) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    entries = []
    for model in raw:
        if isinstance(model, str):
            model = {"id": model}
        if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model["id"]:
            continue
        model_id = model["id"]
        label = model.get("label")
        entries.append({"id": model_id[:80], "label": (label if isinstance(label, str) else model_id)[:120]})
    return entries


def _status_models(raw: object) -> dict[str, Any]:
    if isinstance(raw, list):
        return {"models": _model_entries(raw)}
    if not isinstance(raw, dict):
        return {}
    return {
        cli: _model_entries(models) for cli, models in raw.items()
        if cli in SUPPORTED_CLI_ADAPTERS and isinstance(models, list)
    }


@contextmanager
def worker_state_write() -> Iterator[None]:
    """Ein Fehler beim Speichern von Worker-Zustand oder Zählern darf die äußere Transaktion nicht beschädigen."""
    try:
        with transaction.atomic():
            yield
    except DatabaseError:
        logger.warning("Worker-Zustand konnte nicht gespeichert werden.")


class WorkerService:
    """
    Steuert den entfernten Sandbox- & CLI-Worker (Host, MAC und Broadcast per Konfiguration):
    - Prüft Wach-/Schlafstatus (ACPI S3 Deep Sleep), CPU-Temperatur und Idle-Timer (15 Min.)
    - Weckt den Worker automatisch per Wake-on-LAN (Magic Packet an WORKER_MAC)
    - Versetzt den Worker gezielt in den S3 Deep Sleep (z. B. vom Smartphone aus)
    - Führt Claude Code CLI (`claude -p`) über das Claude Pro Abo sowie
      Google Gemini CLI (`gemini -p`) über das Google-Konto ohne API-Keys aus.
    """

    def __init__(self, worker: Worker | None = None) -> None:
        self.explicit_worker = worker
        self.cli_enabled = is_cli_worker_enabled()
        self.wol_enabled = is_wol_enabled()
        self._legacy_config_available = True
        if worker is None and self.cli_enabled:
            try:
                worker = Worker.objects.first()
            except Exception:
                # Ohne verlässliche Worker-Zuordnung darf kein Token weitergegeben werden.
                self._legacy_config_available = False
        self.worker = worker
        self.worker_id: int | None = worker.pk if worker is not None else None
        self.always_on = worker is not None and worker.always_on
        self.is_off = worker is not None and worker.is_off
        self.off_message = (
            f"Der Worker {worker.closed_note()}." if self.is_off and worker.state_automatic else SWITCHED_OFF_MESSAGE
        )
        self.operating_state = worker.operating_state if worker is not None else Worker.OperatingState.ACTIVE
        self._address_error: WorkerAddressNotAllowed | None = None
        if worker is not None:
            try:
                require_allowed_worker_address(worker.address, worker.name)
            except WorkerAddressNotAllowed as exc:
                if self.explicit_worker is not None:
                    raise
                # Der ungefragt gewählte erste Worker scheitert erst beim Zugriff (base_url, host). Bis dahin
                # kann ein direkter Aufruf an den nächsten Worker gehen (TW-806).
                self._address_error = exc
                self._address, self.port, self.mac, self.broadcast_ip = "", 0, "", ""
                return
            if worker._state.adding:
                raise ValidationError("Der Worker muss zuerst gespeichert werden.")
            target = urlsplit(worker.address)
            self._address = worker.address
            self.port = target.port or (443 if target.scheme == "https" else 80)
            self.mac = worker.wol_mac
            self.broadcast_ip = worker.wol_broadcast or ""
            legacy_mac = _setting_or_env("WORKER_MAC") if self.wol_enabled and not self.mac else ""
            if legacy_mac:
                if self._address == target_for("worker_host", _legacy_worker_host()) and Worker.objects.count() == 1:
                    self.mac = legacy_mac
                    self.broadcast_ip = self.broadcast_ip or _setting_or_env("WORKER_BROADCAST")
            return
        self._address = ""
        self.port = int(_setting_or_env("WORKER_PORT", "8099"))
        self.mac = _setting_or_env("WORKER_MAC") if self.wol_enabled else ""
        self.broadcast_ip = _setting_or_env("WORKER_BROADCAST") if self.wol_enabled else ""

    @cached_property
    def host(self) -> str:
        if self._address_error is not None:
            raise self._address_error
        if self._address:
            return urlsplit(self._address).hostname or ""
        if not self.cli_enabled:
            return ""
        if self._legacy_config_available:
            try:
                return _legacy_worker_host()
            except Exception:
                self._legacy_config_available = False
        return _setting_or_env("WORKER_HOST")

    @cached_property
    def base_url(self) -> str:
        if self._address_error is not None:
            raise self._address_error
        if self._address:
            return self._address
        return target_for("worker_host", self.host) if self.host else ""

    def auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        if self.worker_id is None:
            token = _legacy_token_for(self.base_url) if self._legacy_config_available and self.base_url else ""
            return _worker_headers(token, extra)
        require_allowed_worker_address(self.base_url, self.worker.name)
        # Adresse und Geheimtext aus derselben Zeile lesen, auch bei langlebigen Clients.
        worker = Worker.objects.filter(pk=self.worker_id, address=self.base_url).only("name", "token_enc").first()
        if worker is None:
            raise ValidationError("Die Worker-Konfiguration wurde geändert.")
        token = worker.read_token()
        if not worker.token_enc and not Worker.objects.filter(pk__lt=worker.pk).exists():
            token = _legacy_token_for(self.base_url)
        return _worker_headers(token, extra)

    def _update_worker(self, *, token_enc: str | None = None, **fields: Any) -> bool:
        """`token_enc`: Nur schreiben, wenn dieses Token noch gilt. Sonst gehört die Antwort zu einem alten Stand (False)."""
        changed = 1
        if self.worker_id is not None:
            unchanged: dict[str, Any] = {} if token_enc is None else {"token_enc": token_enc}
            if fields.get("reachable") and "token_rejected" not in fields:
                unchanged["token_rejected"] = False  # Nur eine Statusantwort hebt die Ablehnung auf.
            if fields.get("reachable") or fields.get("token_rejected"):
                fields["wake_since"] = None  # Er antwortet wieder. Der nächste Ausfall zählt neu.
            with worker_state_write():
                changed = Worker.objects.filter(
                    pk=self.worker_id, address=self.base_url, **unchanged,
                ).update(**fields)
        return bool(changed)

    def _count_event(self, event: str) -> None:
        if self.worker_id is not None:
            with worker_state_write():
                WorkerCounters.increment(self.worker_id, event)

    def _status_headers(self) -> dict[str, str]:
        return self.auth_headers({QUOTA_INTERVAL_HEADER: str(SystemSettings.codex_quota_interval())})

    def _request(self, method: Callable[..., requests.Response], path: str, **kwargs: Any) -> tuple[int, Any]:
        """Einziger Weg zum Worker. Was dort etwas beginnen kann, braucht die Erlaubnis der Wartung (TW-826)."""
        from . import maintenance

        if method is requests.get or maintenance.is_harmless(path):
            return self._send(method, path, **kwargs)
        with maintenance.work(
            f"Aufruf am Worker ({path})", worker_id=self.worker_id, timeout_sec=int(kwargs.get("timeout") or 0),
        ):
            return self._send(method, path, **kwargs)

    def _send(
        self, method: Callable[..., requests.Response], path: str, *, headers: dict[str, str] | None = None, **kwargs: Any,
    ) -> tuple[int, Any]:
        if headers is None:
            headers = self.auth_headers()
        try:
            response = method(f"{self.base_url}{path}", headers=headers, allow_redirects=False, **kwargs)
        except (requests.RequestException, OSError) as exc:
            if path != "/status":
                self._update_worker(reachable=False)
                logger.warning("Worker-Anfrage fehlgeschlagen.")
            if isinstance(exc, Timeout):
                raise Timeout("Zeitüberschreitung") from None
            raise requests.RequestException("Worker nicht erreichbar") from None
        status = response.status_code
        if status == 409:
            self._count_event("http_409")
        if path == "/sleep" or (status == 404 and path.startswith("/worktree/")):
            return status, {}
        try:
            data = response.json()
        except ValueError:
            if status < 400 and not path.endswith("/cancel"):
                raise ValueError("Ungültige Worker-Antwort.") from None
            data = {}
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        return status, _mask_worker_error(data, token, self.base_url, self.host)

    @staticmethod
    def _profile_supports_purpose(profile: Dict[str, Any], purpose: str) -> bool:
        if not purpose or purpose == "CUSTOM" or purpose not in PURPOSE_LABELS:
            return True
        if "purposes" not in profile or profile.get("purposes") is None:
            return True
        return purpose in {str(item).strip().upper() for item in (profile.get("purposes") or [])}

    @classmethod
    def resolve_cli_profile(cls, cli: str, purpose: str = "CUSTOM") -> tuple[Optional[dict[str, Any]], str, Optional[str]]:
        """Resolve a configured profile id or legacy adapter name to an installed Worker adapter."""
        try:
            from apps.system_settings.models import SystemSettings

            cfg = SystemSettings.get_solo()
            profiles = cfg.ai_worker_profiles or []
            routes = cfg.ai_worker_routes or {}
        except Exception:
            profiles, routes = [], {}

        purpose_key = (purpose or "CUSTOM").strip().upper()
        requested = (cli or "default").strip().lower()
        # TW-493: alte Profil-IDs (imac-*) und neue (worker-*) meinen dasselbe Profil.
        profile = next((p for p in profiles if same_profile_id(p.get("id"), requested)), None)
        if requested in ("", "default"):
            profile_id = routes.get(purpose_key) or routes.get("CUSTOM")
            profile = next((p for p in profiles if same_profile_id(p.get("id"), profile_id)), None)
        elif profile is None:
            matches = [p for p in profiles if str(p.get("adapter", "")).lower() == requested]
            profile = next(
                (
                    p for p in matches
                    if p.get("kind") == "CLI" and p.get("enabled", False) and cls._profile_supports_purpose(p, purpose_key)
                ),
                matches[0] if matches else None,
            )

        if profile:
            label = str(profile.get("name") or profile.get("id") or cli)
            if profile.get("kind") != "CLI":
                return profile, "", "Dieses Profil ist kein lokaler CLI-Worker."
            if not profile.get("enabled", False):
                return profile, "", f"Worker-Profil „{label}“ ist deaktiviert."
            adapter = str(profile.get("adapter", "")).lower()
            if adapter not in SUPPORTED_CLI_ADAPTERS:
                return profile, adapter, f"Der Worker-Agent unterstützt den Adapter „{adapter}“ noch nicht."
            if not cls._profile_supports_purpose(profile, purpose_key):
                purpose_label = PURPOSE_LABELS.get(purpose_key, purpose_key)
                return profile, "", f"Worker-Profil „{label}“ ist für „{purpose_label}“ nicht geeignet."
            return profile, adapter, None

        # Preserve the old built-in defaults if settings have not been initialized.
        if not profiles and normalize_adapter(requested) in BUILTIN_DEFAULT_ADAPTERS:
            return None, normalize_adapter(requested), None
        if requested in ("", "default"):
            purpose_label = PURPOSE_LABELS.get(purpose_key, purpose_key)
            return None, "", f"Kein geeignetes CLI-Worker-Profil für „{purpose_label}“ konfiguriert."
        return None, "", f"Unbekanntes Worker-Profil oder CLI: {cli}."

    def validate_cli_profile(self, profile_id: str = "", purpose: str = "IMPLEMENTATION") -> tuple[str, str, str]:
        """Prüft `profile_id` ("" = Route für `purpose`). Liefert (gespeicherte_id, aufgelöste_id, name)."""
        wanted = (profile_id or "").strip()
        profile, adapter, error = self.resolve_cli_profile(wanted or "default", purpose)
        if error:
            raise ValueError(error)
        resolved_id = str((profile or {}).get("id") or adapter or wanted)
        name = str((profile or {}).get("name") or adapter or resolved_id)
        if not wanted:
            purpose_label = PURPOSE_LABELS.get((purpose or "IMPLEMENTATION").upper(), purpose)
            return "", resolved_id, f"Route „{purpose_label}“ ({name})"
        return resolved_id, resolved_id, name

    def describe_cli_profile(self, profile_id: str = "", purpose: str = "IMPLEMENTATION") -> str:
        """Anzeigename eines Profils (auch wenn es inzwischen deaktiviert oder entfernt wurde)."""
        wanted = (profile_id or "").strip()
        try:
            return self.validate_cli_profile(wanted, purpose)[2]
        except ValueError:
            if not wanted:
                purpose_label = PURPOSE_LABELS.get((purpose or "IMPLEMENTATION").upper(), purpose)
                return f"Route „{purpose_label}“"
            try:
                from apps.system_settings.models import SystemSettings

                for profile in SystemSettings.get_solo().ai_worker_profiles or []:
                    if same_profile_id(profile.get("id"), wanted):
                        return str(profile.get("name") or wanted)
            except Exception:
                pass
            return wanted

    def list_cli_profiles(self, purpose: str = "IMPLEMENTATION") -> list[dict[str, Any]]:
        """Alle geeigneten und verfügbaren (aktivierten) CLI-Workerprofile für `purpose`."""
        try:
            from apps.system_settings.models import SystemSettings

            profiles = SystemSettings.get_solo().ai_worker_profiles or []
        except Exception:
            profiles = []
        purpose_key = (purpose or "IMPLEMENTATION").strip().upper()
        result: list[dict[str, Any]] = []
        for profile in profiles:
            adapter = str(profile.get("adapter", "")).lower()
            if (
                profile.get("kind") == "CLI"
                and profile.get("enabled", False)
                and adapter in SUPPORTED_CLI_ADAPTERS
                and self._profile_supports_purpose(profile, purpose_key)
            ):
                result.append({
                    "id": str(profile.get("id") or ""),
                    "name": str(profile.get("name") or profile.get("id") or adapter),
                    "adapter": adapter,
                    "model": str(profile.get("model") or ""),
                })
        return result

    def _probe_host_reachable(self, timeout: float = 0.4) -> bool:
        """Prüft schnell per TCP-Handshake (SSH Port 22), ob der Worker-Host im LAN wach ist."""
        import errno

        if not self.host:
            return False

        for port in (22, self.port):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(timeout)
                    err = sock.connect_ex((self.host, port))
                    # 0 = Port offen, ECONNREFUSED = Host-Stack wach, aber Dienst auf Port aus
                    if err in (0, errno.ECONNREFUSED, 10061, 111):
                        return True
            except Exception:
                continue
        return False

    def confirm_repo_origin(self, git_url: str, repo_path: str, timeout: int) -> None:
        """Nur nach ORIGIN_UNCONFIRMED die Adresse des vorhandenen Klons bestätigen."""
        validate_clone_url(git_url)
        validate_worker_paths(self.worker, repo_path)
        status, data = self.post_json("/repo/ensure", {"repo_path": repo_path, "git_url": git_url}, timeout)
        if status != 200 or data.get("success") is not True:
            raise WorkerRepoError(f"Git-Adresse nicht bestätigt: {_worker_error_reason(status, data)}")

    def setup_project_repo(self, project, *, task=None, status=None, auto: bool = False) -> None:
        from apps.projects.models_applications import task_repo

        git_url = task_repo(task)[0] if task is not None else project.git_url.strip()
        path = clone_target(self.worker, project, task=task, auto=auto)
        if status is None:
            status = self.get_status()
            if not self.is_agent_reachable(status):
                raise WorkerRepoError(self.worker.config_problem or "Worker aktuell nicht erreichbar.")
        if error := worker_protocol_error(status):
            raise WorkerRepoError(error)
        validate_worker_paths(self.worker, path, status=status)
        result = self.ensure_repo(git_url, path, timeout=150, explicit=True, project=project)
        if result.get("success") is not True:
            raise WorkerRepoError(_worker_error_reason(200, result))

    def ensure_repo(
        self, git_url: str, repo_path: str, timeout: float = 5.0, *, explicit: bool = False, project=None,
    ) -> Dict[str, Any]:
        if self.worker_id is not None and not self.worker.auto_ensure_repo and not explicit:
            return {"success": False, "skipped": True, "message": "Das Repo muss auf dem Worker vorhanden sein."}
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"success": False, "skipped": True, "message": CLI_WORKER_DISABLED_MESSAGE}
        if not git_url or not repo_path:
            return {"success": False, "skipped": True, "message": "git_url oder repo_path fehlt."}
        if error := git_server_config().blocking_error:
            return {"success": False, "skipped": True, "message": error}
        try:
            if self.worker is not None and project is not None:
                check_project_assignment(self.worker, project)
            validate_clone_url(git_url)
            validate_worker_paths(self.worker, repo_path)
        except WorkerRepoError as exc:
            return {"success": False, "message": str(exc)}
        try:
            status, data = self._request(
                requests.post, "/repo/ensure",
                json={"git_url": git_url, "repo_path": repo_path},
                timeout=timeout,
            )
            if status == 404:
                return {
                    "success": False,
                    "supported": False,
                    "message": "Worker stellt /repo/ensure noch nicht bereit.",
                }
            if status >= 400:
                # Der Worker hat geantwortet: seinen Grund nennen (z. B. Git-Ziel nicht freigegeben)
                return {
                    "success": False,
                    "reachable": True,
                    "message": f"Worker konnte das Repo nicht klonen: {_worker_error_reason(status, data)}",
                }
            if status != 200 or not isinstance(data, dict) or data.get("success") is not True:
                return {"success": False, "message": _worker_error_reason(status, data)}
            return data
        except Exception:
            return {
                "success": False,
                "reachable": False,
                "message": "Worker aktuell nicht erreichbar.",
            }

    def _token_version(self) -> str | None:
        """Der Geheimtext ist nach jedem Speichern ein anderer und kennzeichnet so den Stand des Tokens."""
        if self.worker_id is None:
            return None
        return Worker.objects.filter(pk=self.worker_id).values_list("token_enc", flat=True).first()

    def _record_status(self, data: dict[str, Any] | None, token_enc: str | None = None) -> bool:
        """False: Die Antwort gehört zu einem alten Token oder einer alten Adresse und wurde nicht gespeichert."""
        if self.worker_id is None:
            return True
        fields: dict[str, Any] = {"reachable": data is not None, "token_rejected": False}
        if data is not None:
            capabilities = data.get("capabilities")
            fields["status_checked_at"] = timezone.now()
            fields["capabilities"] = (
                [item for item in capabilities if isinstance(item, str)] if isinstance(capabilities, list) else []
            )
            fields["agents"] = installed_agents(data)
            fields["busy_until_next_status"] = False
            fields["access_state"] = worker_access.access_state(data)
            if "models" in data or "model" not in fields["capabilities"]:
                fields["cached_models"] = _status_models(data.get("models"))
        current = self._update_worker(token_enc=token_enc, **fields)
        if current and data is not None:
            self._store_quota(data)
        return current

    @staticmethod
    def _token_rejected(data: dict[str, Any], sent_token: bool) -> bool:
        """Mit falschem Token antwortet der Rust-Worker nur kurz, der Python-Worker mit `authorized: false`.

        Ein Python-Worker ohne dieses Feld ist älter und lässt ein falsches Token nicht erkennen.
        """
        short = data.get("is_awake") is True and not STATUS_FIELDS.issubset(data)
        return sent_token and (short or data.get("authorized") is False)

    @staticmethod
    def _is_status(data: dict[str, Any], sent_token: bool) -> bool:
        """Mit Token zählt nur ein vollständiger Status. Alles andere kommt nicht von einem Worker-Agenten."""
        return not sent_token or (data.get("is_awake") is True and STATUS_FIELDS.issubset(data))

    def _store_quota(self, data: dict[str, Any]) -> None:
        reports = worker_quota.clean(data.get("quota"))
        if worker_quota.claude_without_subscription(data):
            reports["claude"] = []
        if reports:
            with worker_state_write():
                worker_quota.store(self.worker_id, reports, address=self.base_url)

    def refresh_quota(self) -> None:
        """Liest nur das Kontingent. Weckt nicht und ändert auch bei einem Fehler nichts am Zustand des Workers."""
        if self.worker_id is None or not self.cli_enabled or self.is_off:
            return
        status, data = self._request(requests.get, "/status", headers=self._status_headers(), timeout=3)
        if status == 200 and isinstance(data, dict):
            self._store_quota(data)

    def get_status(self, timeout: float = 1.2) -> Dict[str, Any]:
        """Prüft in ~1 Sekunde, ob der Worker wach ist und wie der Status der CLIs lautet."""
        if not self.cli_enabled or not is_cli_worker_enabled() or not self.base_url or self.is_off:
            detail = (
                CLI_WORKER_DISABLED_MESSAGE
                if (not self.cli_enabled or not is_cli_worker_enabled())
                else self.polled_outage()
                if self.is_off
                else "Kein Worker-Host konfiguriert (WORKER_HOST)."
            )
            return {
                "is_awake": False,
                "host_reachable": False,
                "agent_reachable": False,
                "disconnected": False,
                "always_on": self.always_on,
                "operating_state": self.operating_state,
                "status_detail": detail,
                "host": "",
                "mac": self.mac,
                "cpu_temp_c": 0.0,
                "idle_minutes": 0,
                "idle_threshold_minutes": 15,
                "claude_installed": None,
                "claude_version": "",
                "claude_authenticated": None,
                "claude_auth_info": detail,
                "gemini_installed": None,
                "gemini_version": "",
                "gemini_authenticated": None,
                "gemini_auth_info": detail,
            }

        disconnected = SystemSettings.worker_is_disconnected()
        if self.always_on:
            timeout = ALWAYS_ON_STATUS_TIMEOUT

        problem = ""
        for _ in range(2):
            # Vor dem Versand gelesen: Ändert sich das Token danach, verfällt diese Antwort, und die nächste zählt.
            token_enc = self._token_version()
            try:
                headers = self._status_headers()
                sent_token = "Authorization" in headers
                status, data = self._request(requests.get, "/status", headers=headers, timeout=timeout)
            except (requests.RequestException, ValueError):
                status, data = 0, None
            except WorkerTokenUnreadable as exc:
                status, data, problem = 0, None, str(exc)
                logger.warning("Worker %s nicht abgefragt: Token nicht lesbar.", self.worker_id)
            answered = status == 200 and isinstance(data, dict)
            rejected = answered and self._token_rejected(data, sent_token)
            answered = answered and (rejected or self._is_status(data, sent_token))
            if rejected:
                current = self._update_worker(token_enc=token_enc, reachable=False, token_rejected=True)
            else:
                current = self._record_status(data if answered else None, token_enc)
            if current:
                break
            # Auch der Aufrufer bekommt die verfallene Antwort nicht. Bleibt es dabei, gilt der gespeicherte Stand.
            stored = Worker.objects.filter(pk=self.worker_id, address=self.base_url).only("token_rejected").first()
            answered, rejected = False, stored is not None and stored.token_rejected
            if stored is None:
                break
        if answered and not rejected:
            data.pop("quota", None)  # nur geprüft über worker_quota
            data["is_awake"] = True
            data["host_reachable"] = True
            data["agent_reachable"] = True
            data["disconnected"] = disconnected
            data["always_on"] = self.always_on
            data["operating_state"] = self.operating_state
            data.setdefault("status_detail", "Worker-Agent aktiv")
            if error := worker_protocol_error(data):
                data["status_detail"] = error
            elif reason := worker_access.refusal(worker_access.access_state(data)):
                data["status_detail"] = reason
            return data

        host_up = rejected or (self.worker_id is None and self._probe_host_reachable(timeout=min(0.4, timeout)))
        detail = problem or (
            TOKEN_REJECTED_MESSAGE
            if rejected
            else "Worker-Host ist im LAN wach, aber der Worker-Agent antwortet am konfigurierten Port nicht."
            if host_up
            else "Worker nicht erreichbar."
        )

        return {
            "is_awake": False,
            "host_reachable": host_up,
            "agent_reachable": False,
            "token_rejected": rejected,
            "disconnected": disconnected,
            "always_on": self.always_on,
            "operating_state": self.operating_state,
            "status_detail": detail,
            "host": "" if problem else self.host,
            "mac": "" if problem else self.mac,
            "cpu_temp_c": 0.0,
            "idle_minutes": 0,
            "idle_threshold_minutes": 15,
            "claude_installed": None,
            "claude_version": "",
            "claude_authenticated": None,
            "claude_auth_info": detail,
            "gemini_installed": None,
            "gemini_version": "",
            "gemini_authenticated": None,
            "gemini_auth_info": detail,
        }

    def polled_outage(self) -> str:
        """Bekannter Ausfall ohne neue Abfrage (Konfiguration, Hintergrundabfrage), sonst leer."""
        if self.worker is not None and (problem := self.worker.config_problem):
            return problem
        if self.is_off:
            return self.off_message
        if not self.always_on or self.worker.reachable:
            return ""
        if self.worker.token_rejected:
            return TOKEN_REJECTED_MESSAGE
        return ALWAYS_ON_NOT_CHECKED if self.worker.reachable is None else "Worker nicht erreichbar."

    def display_status(self, timeout: float = 1.2) -> Dict[str, Any]:
        """Status für Anzeigen: bei dauerhaften Workern der gespeicherte Stand der Hintergrundabfrage.

        Ein eingefrorener Worker hält so keinen der wenigen Gunicorn-Prozesse auf. Werte, die nicht
        gespeichert sind (Temperatur, Versionen, Anmeldung), fehlen im Ergebnis.
        """
        if not self.always_on or self.is_off or not self.cli_enabled or not is_cli_worker_enabled() or not self.base_url:
            return self.get_status(timeout=timeout)
        require_allowed_worker_address(self.base_url, self.worker.name)
        outage = self.polled_outage()
        problem = self.worker.config_problem
        reachable = self.worker.reachable is True and not outage
        return {
            "is_awake": reachable,
            "host_reachable": reachable,
            "agent_reachable": reachable,
            "disconnected": SystemSettings.worker_is_disconnected(),
            "always_on": True,
            "operating_state": self.operating_state,
            "not_checked": self.worker.reachable is None,
            "status_detail": outage or self.worker.access_refusal or "Worker-Agent aktiv",
            "host": "" if problem else self.host,
            "mac": "" if problem else self.mac,
            "capabilities": list(self.worker.capabilities or []),
        }

    def _wake_mac(self) -> bytes:
        mac_clean = self.mac.replace(":", "").replace("-", "").strip()
        if len(mac_clean) != 12:
            raise ValueError("Keine gültige Worker-MAC-Adresse konfiguriert (WORKER_MAC).")
        try:
            return bytes.fromhex(mac_clean)
        except ValueError as exc:
            raise ValueError("Keine gültige Worker-MAC-Adresse konfiguriert (WORKER_MAC).") from exc

    def can_wake(self) -> bool:
        return not self.is_off and self.has_wake_path()

    def has_wake_path(self) -> bool:
        """Weckweg eingerichtet und vom Betriebsprofil erlaubt, auch wenn der Worker gerade ausgeschaltet ist."""
        if not self.wol_enabled or self.always_on:
            return False
        try:
            self._wake_mac()
        except ValueError:
            return False
        return True

    def send_magic_packet(self) -> None:
        """Sendet UDP Wake-on-LAN Magic Packets (Unicast + Directed Broadcast + Local Broadcast)."""
        if self.always_on:
            raise ValueError(ALWAYS_ON_MESSAGE)
        # Aktuellen Stand lesen, denn ein wartender Aufrufer sendet das Paket auch mehrfach.
        if self.worker_id and Worker.objects.filter(
            pk=self.worker_id, operating_state=Worker.OperatingState.OFF,
        ).exists():
            raise ValueError(SWITCHED_OFF_MESSAGE)
        if not self.wol_enabled or not is_wol_enabled():
            raise ValueError(WOL_DISABLED_MESSAGE)
        magic = b"\xff" * 6 + self._wake_mac() * 16

        targets: list[tuple[str, int]] = []
        if self.host:
            targets.extend([(self.host, 9), (self.host, 7)])
        if self.broadcast_ip:
            targets.extend([(self.broadcast_ip, 9), (self.broadcast_ip, 7)])
        targets.append(("255.255.255.255", 9))
        for _ in range(3):
            for ip, port in targets:
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sock.settimeout(0.3)
                        sock.sendto(magic, (ip, port))
                except Exception:
                    continue
            time.sleep(0.1)

    is_agent_reachable = staticmethod(is_agent_reachable)

    def _reset_idle_after_wake(self, status: dict) -> None:
        try:
            code, _ = self.post_json("/wake", {}, timeout=2)
            if code == 200:
                status["idle_minutes"] = 0
                return
        except (requests.RequestException, ValueError, ValidationError):
            pass
        logger.warning("Leerlaufzähler des Workers konnte nicht zurückgesetzt werden.")

    def _request_start(self) -> None:
        """Einen automatisch ausgeschalteten Worker startet der Cluster, nicht dieser Aufruf (TW-768)."""
        if self.is_off:
            from . import worker_scaling

            worker_scaling.request([self.worker])

    @staticmethod
    def _token_failure(status: Dict[str, Any]) -> Dict[str, Any]:
        return {"success": False, "is_awake": False, "agent_reachable": False,
                "message": TOKEN_REJECTED_MESSAGE, "status": status}

    def claim_wake(self) -> bool:
        """Belegt den nächsten automatischen Weckversuch. Nur ein Aufrufer je Worker und Weckabstand bekommt ihn.

        Die Bedingung prüft die Datenbank, deshalb gilt sie auch zwischen mehreren Threads und Prozessen.
        """
        if self.worker_id is None:
            return True
        now, interval = timezone.now(), SystemSettings.worker_wake_interval()
        try:
            with transaction.atomic():
                claimed = Worker.objects.filter(
                    # Dieselbe Bedingung wie Worker.wake_paused
                    Q(last_wake_at__isnull=True) | Q(last_wake_at__lte=now - interval) | Q(last_wake_at__gt=now + interval),
                    pk=self.worker_id,
                ).exclude(operating_state=Worker.OperatingState.OFF).update(
                    last_wake_at=now, wake_since=Coalesce("wake_since", now),
                )
        except DatabaseError:
            # Ohne gespeicherten Zeitpunkt weckte der nächste Aufrufer gleich noch einmal.
            logger.warning("Weckversuch konnte nicht gespeichert werden.")
            return False
        return bool(claimed)

    def wake(
        self, wait_for_online: bool = True, max_wait_sec: int = 18, *, limited: bool = False,
    ) -> Dict[str, Any]:
        """Weckt den Worker per Wake-on-LAN auf und wartet optional, bis der Worker-Agent antwortet.

        `limited` gilt für automatische Aufrufe: Innerhalb des Weckabstands wartet der Aufruf nur auf einen
        bereits geweckten Worker. `wake_attempted` im Ergebnis sagt, ob dieser Aufruf geweckt hat.
        """
        if self.is_off:
            self._request_start()
            return {"success": False, "is_awake": False, "agent_reachable": False,
                    "message": self.off_message, "status": self.get_status()}
        if self.worker is not None and (problem := self.worker.config_problem):
            # Auch wach könnte KIKokon ihn nicht ansprechen.
            return {"success": False, "is_awake": False, "agent_reachable": False, "message": problem,
                    "status": {"is_awake": False, "host_reachable": False, "agent_reachable": False,
                               "always_on": self.always_on, "operating_state": self.operating_state,
                               "host": "", "mac": "", "status_detail": problem}}
        if self.always_on:
            current = self.get_status()
            reachable = self.is_agent_reachable(current)
            return {
                "success": reachable,
                "is_awake": reachable,
                "agent_reachable": reachable,
                "message": "Worker ist erreichbar." if reachable
                else TOKEN_REJECTED_MESSAGE if current.get("token_rejected") else ALWAYS_ON_UNREACHABLE,
                "status": current,
            }
        if not self.wol_enabled or not is_wol_enabled():
            return {
                "success": False,
                "is_awake": False,
                "agent_reachable": False,
                "message": WOL_DISABLED_MESSAGE,
                "status": self.get_status(timeout=0.5),
            }
        current = self.get_status(timeout=0.8)
        if self.is_agent_reachable(current):
            self._reset_idle_after_wake(current)
            return {
                "success": True,
                "is_awake": True,
                "agent_reachable": True,
                "message": f"Worker ist bereits wach ({current.get('cpu_temp_c', 0)} °C).",
                "status": current,
            }
        if current.get("token_rejected"):  # Er läuft schon, Wecken hilft nicht.
            return self._token_failure(current)

        attempted = True
        if limited:
            attempted = self.claim_wake()
        else:
            now = timezone.now()
            self._update_worker(last_wake_at=now, wake_since=Coalesce("wake_since", now))
        try:
            if attempted:
                self._count_event("wake_attempts")
                self.send_magic_packet()
        except ValueError as exc:
            return {
                "success": False,
                "is_awake": False,
                "agent_reachable": False,
                "message": str(exc),
                "status": current,
            }

        if not wait_for_online:
            return {
                "success": True,
                "is_awake": False,
                "agent_reachable": False,
                "message": "Wake-on-LAN Magic Packet gesendet." if attempted else WAKE_PAUSED_MESSAGE,
                "status": current,
                "wake_attempted": attempted,
            }

        deadline = time.time() + max_wait_sec
        while time.time() < deadline:
            time.sleep(1.0)
            st = self.get_status(timeout=1.0)
            if self.is_agent_reachable(st):
                self._reset_idle_after_wake(st)
                return {
                    "success": True,
                    "is_awake": True,
                    "agent_reachable": True,
                    "message": "Worker erfolgreich aus dem S3-Ruhezustand geweckt!",
                    "status": st,
                    "wake_attempted": attempted,
                }
            if st.get("token_rejected"):
                return self._token_failure(st)
            # Nach der Hälfte der Zeit noch einmal ein Magic Packet nachsenden
            if attempted and int(deadline - time.time()) == max_wait_sec // 2:
                try:
                    self.send_magic_packet()
                except ValueError:
                    break  # inzwischen absichtlich ausgeschaltet

        final_st = self.get_status(timeout=1.0)
        reachable = self.is_agent_reachable(final_st)
        if reachable:
            self._reset_idle_after_wake(final_st)
        return {
            "success": reachable,
            "is_awake": reachable,
            "agent_reachable": reachable,
            "message": (
                "Worker erfolgreich geweckt."
                if reachable
                else "Wake-on-LAN Signal gesendet, aber Worker antwortet noch nicht."
                if attempted
                else WAKE_PAUSED_MESSAGE
            ),
            "status": final_st,
            "wake_attempted": attempted,
        }

    @classmethod
    def _resolve_wake_result(cls, wake_res: Any, fallback_status: Dict[str, Any]) -> Dict[str, Any]:
        """Normalisiert die Rückgabe von ``wake()`` inklusive ``agent_reachable``."""
        wake_status = (
            wake_res.get("status")
            if isinstance(wake_res, dict) and isinstance(wake_res.get("status"), dict)
            else None
        )
        if wake_status is not None:
            reachable = cls.is_agent_reachable(wake_status)
        elif isinstance(wake_res, dict):
            reachable = cls.is_agent_reachable(wake_res)
        else:
            reachable = bool(getattr(wake_res, "get", lambda *_: False)("is_awake"))
        return {
            **(wake_res if isinstance(wake_res, dict) else {}),
            "success": bool(reachable),
            "is_awake": bool(reachable),
            "agent_reachable": bool(reachable),
            "status": wake_status if wake_status is not None else fallback_status,
        }

    def ensure_awake(self, max_wait_sec: int = 25, status_timeout: float = 1.2) -> Dict[str, Any]:
        """Weckt einen schlafenden Worker vor einem Schritt und wartet auf agent_reachable."""
        status = self.get_status(timeout=status_timeout)
        if self.is_agent_reachable(status):
            return {
                "success": True,
                "is_awake": True,
                "agent_reachable": True,
                "message": status.get("status_detail") or "Worker ist erreichbar.",
                "status": status,
            }
        if status.get("token_rejected"):
            return self._token_failure(status)
        if self.worker_id and not self.is_off and (problem := self.worker.config_problem):
            return {"is_awake": False, "agent_reachable": False, "status": status, "message": problem}
        if self.worker_id and not self.can_wake():
            self._request_start()
            return {"is_awake": False, "agent_reachable": False, "status": status,
                    "message": self.off_message if self.is_off
                    else ALWAYS_ON_UNREACHABLE if self.always_on
                    else "Worker nicht erreichbar. Kein Weckweg eingerichtet."}
        wake = self.wake(wait_for_online=True, max_wait_sec=max_wait_sec, limited=True)
        if self.worker_id and self.is_agent_reachable(wake) and "capabilities" not in (wake.get("status") or {}):
            wake["status"] = self.get_status()
        return {"wake_attempted": True, **self._resolve_wake_result(wake, status)}

    def sleep(self) -> Dict[str, Any]:
        """Versetzt den Worker sofort (mit 2s Verzögerung) in den ACPI S3 Deep Sleep."""
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {
                "success": False,
                "is_awake": False,
                "message": CLI_WORKER_DISABLED_MESSAGE,
                "status": self.get_status(timeout=0.5),
            }
        if self.is_off:
            return {"success": False, "is_awake": False, "message": self.off_message, "status": self.get_status()}
        if self.explicit_worker is not None and self.always_on:
            return {"success": False, "is_awake": True, "message": ALWAYS_ON_MESSAGE, "status": self.get_status()}
        from .worker_selection import SpecialWorkerError, special_worker

        try:
            client = self if self.explicit_worker or self.worker is None else None
            worker, current = special_worker("sleep", client=client, timeout=1.0, wake=False)
        except SpecialWorkerError as exc:
            if exc.sleeping and isinstance(exc.status, dict) and not exc.status.get("token_rejected"):
                return {
                    "success": True,
                    "is_awake": False,
                    "message": "Worker befindet sich bereits im S3 Deep Sleep.",
                    "status": exc.status,
                }
            return {"success": False, "is_awake": False, "message": str(exc),
                    "status": {"is_awake": False, "host": "", "mac": "",
                               "disconnected": SystemSettings.worker_is_disconnected()}}

        try:
            status, _ = worker._request(requests.post, "/sleep", json={}, timeout=3.0)
            if status == 200:
                current["is_awake"] = False
                return {
                    "success": True,
                    "is_awake": False,
                    "message": "Worker wechselt jetzt in den ACPI S3 Deep Sleep.",
                    "status": current,
                }
            return {
                "success": False,
                "is_awake": True,
                "message": f"Sleep-Befehl fehlgeschlagen (HTTP {status}).",
                "status": current,
            }
        except Exception:
            return {
                "success": False,
                "is_awake": False,
                "message": "Sleep-Signal fehlgeschlagen.",
                "status": current,
            }

    def execute_cli(
        self,
        cli: str = "default",
        prompt: str = "",
        timeout_sec: int = 180,
        auto_wake: bool = True,
        task=None,
        purpose: str = "CUSTOM",
        cwd: Optional[str] = None,
        thread=None,
        ticket=None,
        extra_attachments: Optional[list] = None,
        job_id: Optional[str] = None,
        on_job_started: Optional[Callable[[str, Any], None]] = None,
        on_busy: Callable[[bool], bool] | None = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        project=None,
        execution_run: AgentExecutionRun | None = None,
        context_files: Optional[list[str]] = None,
        about_task=None,
        on_worker: Optional[Callable[[Any], None]] = None,
        read_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Weckt bei Bedarf den Worker auf und führt `claude -p` (Claude Pro Abo)
        oder `gemini -p` (Google Account) lokal auf dem Worker aus.

        Kann der Agent Jobs (`capabilities` in /status), läuft der Aufruf als Job: Start,
        dann Abfragen. `on_job_started(job_id, prompt_log_id)` meldet den Start, damit ein
        Lauf nach einem Backend-Neustart wieder aufgenommen werden kann; `on_progress(view)`
        meldet jeden Zwischenstand.

        Bildanhänge (im Prompt verlinkt, am Task/Thread/Ticket) gehen als Dateien mit
        (Feld ``attachments``, siehe apps/ai_assistant/attachments.py).

        Aufrufe ohne Warteschlange prüfen hier den Betriebszustand (TW-766). Nimmt der erste Worker
        nichts Neues an, übernimmt der nächste passende. `on_worker(worker_id)` nennt den gewählten Worker.

        `context_files` verlangt Dateien aus dem Repo im Kontext. Was wirklich dabei war, steht im Ergebnis unter `context`.
        `about_task`: Der Lauf dreht sich um diesen Task, arbeitet aber nicht an ihm und bindet ihn an keinen Worker.
        `read_only`: Der Lauf darf nichts ändern. Prüfaufgaben lesen immer nur und bekommen dazu einen frischen Checkout.
        """
        options: Dict[str, Any] = dict(
            cli=cli, prompt=prompt, timeout_sec=timeout_sec, auto_wake=auto_wake, task=task, purpose=purpose, cwd=cwd,
            thread=thread, ticket=ticket, extra_attachments=extra_attachments, job_id=job_id,
            on_job_started=on_job_started, on_busy=on_busy, on_progress=on_progress, project=project,
            execution_run=execution_run, context_files=context_files, about_task=about_task,
            read_only=read_only,
        )
        from . import maintenance

        if execution_run is not None or not self.cli_enabled:
            return self._run_cli(**options)
        if not self.worker_id:
            try:
                with maintenance.work("KI-Aufruf ohne Warteschlange", timeout_sec=timeout_sec):
                    return self._run_cli(**options)
            except maintenance.MaintenanceActive as exc:
                return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                        "error": str(exc)}
        from .sandbox_service import worker_for_worktree
        from .worker_queue import claim_direct_run
        from .worker_selection import WorkerClosed

        context_project = project or getattr(task or thread or ticket, "project", None)
        movable = self._may_move(task or about_task, cwd, context_project)
        bound = worker_for_worktree(task or about_task) if self.explicit_worker is None else None
        if bound is not None:
            # Die Bindung des Tasks gilt auch, wenn der Aufrufer keinen Worker nennt.
            try:
                if cwd and movable:
                    options["cwd"] = worker_repo_path(bound, task or about_task, project=context_project)
                client = WorkerService(bound)
            except (WorkerRepoError, WorkerConfigurationError) as exc:
                return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                        "error": str(exc)}
            return client.execute_cli(**options, on_worker=on_worker)
        # Ein vorbereiteter Arbeitsordner hält den Aufruf auf seinem Worker, auch bei der ersten Auswahl.
        try:
            client = self if movable or self.explicit_worker is not None else WorkerService(self.worker)
        except WorkerConfigurationError as exc:
            return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                    "error": str(exc)}
        tried = set()
        while True:
            try:
                direct = claim_direct_run(
                    client, timeout_sec=timeout_sec, cli=cli, task=task, about_task=about_task, project=context_project,
                    purpose=purpose, needs={"context_files"} if context_files else set(),
                )
            except (WorkerClosed, WorkerConfigurationError, HttpError) as exc:
                return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                        "error": str(exc)}
            result: Dict[str, Any] = {}
            try:
                if on_worker:
                    on_worker(direct.client.worker_id)
                if cwd and direct.client.worker_id != self.worker_id:
                    # Der Repo-Pfad des Aufrufers gehört zum ersten Worker.
                    options["cwd"] = worker_repo_path(direct.client.worker, task or about_task, project=context_project)
                with maintenance.covered(direct.record):
                    result = direct.client._run_cli(**options)
            except (WorkerRepoError, WorkerConfigurationError) as exc:
                return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                        "error": str(exc)}
            finally:
                # Ohne bestätigten Abschluss kann der Job weiterlaufen. Der Vermerk endet dann mit dem Zeitlimit.
                if not result.get("unconfirmed"):
                    direct.release()
            # Fehlt der Agent inzwischen, kennt die Auswahl das jetzt und nimmt den nächsten passenden Worker.
            missing = result.pop("agent_missing", False)
            if not missing or direct.client.worker_id in tried or not movable:
                return result
            tried.add(direct.client.worker_id)
            client = WorkerService()

    def _may_move(self, task, cwd: Optional[str], project) -> bool:
        """Ein gebundener Task und ein vorbereiteter Arbeitsordner bleiben auf ihrem Worker."""
        from .sandbox_service import worker_for_worktree

        if self.explicit_worker is not None and worker_for_worktree(task) is not None:
            return False
        try:
            return not cwd or str(_worker_path(cwd)) == worker_repo_path(self.worker, task, project=project)
        except WorkerRepoError:
            return False

    def _run_cli(
        self, *, cli: str, prompt: str, timeout_sec: int, auto_wake: bool, task, purpose: str, cwd: Optional[str],
        thread, ticket, extra_attachments: Optional[list], job_id: Optional[str],
        on_job_started: Optional[Callable[[str, Any], None]], on_busy: Callable[[bool], bool] | None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]], project, execution_run: AgentExecutionRun | None,
        context_files: Optional[list[str]] = None, about_task=None, read_only: bool = False,
    ) -> Dict[str, Any]:
        guard = check_ai_execution_guard(task)
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {
                "success": False,
                "cli": cli,
                "model": "",
                "output": "",
                "duration_ms": 0,
                "error": CLI_WORKER_DISABLED_MESSAGE,
            }
        if guard:
            status_code, guard_msg = guard
            return {
                "success": False,
                "cli": cli,
                "model": cli_model_name(cli),
                "output": guard_msg,
                "duration_ms": 0,
                "status": status_code,
                "error": guard_msg,
            }

        if reason := worker_start_block_reason():
            return {"success": False, "cli": cli, "model": "", "output": "", "duration_ms": 0, "error": reason}

        profile, cli, profile_error = self.resolve_cli_profile(cli, purpose)
        if profile_error:
            return {
                "success": False,
                "cli": profile.get("adapter", "") if profile else cli,
                "model": cli_model_name(profile.get('adapter', cli)) if profile else "",
                "output": "",
                "duration_ms": 0,
                "error": profile_error,
            }

        queued = execution_run and self.worker_id and hasattr(execution_run, "queue_entry")
        def refused(reason: str) -> Dict[str, Any]:
            if queued:  # Ein wartender Lauf bleibt stehen, bis ein passender Worker da ist.
                from .worker_queue import defer_busy

                defer_busy(execution_run.pk, reason=reason)
                return {"busy": True}
            return {"success": False, "cli": cli, "model": cli_model_name(cli), "output": "", "duration_ms": 0,
                    "error": reason}

        status = self.get_status(timeout=1.0)
        if status.get("token_rejected"):
            if queued:
                from .worker_queue import defer_busy

                defer_busy(execution_run.pk, reason=f"Worker {self.worker.name}: {TOKEN_REJECTED_MESSAGE}", offline=True)
                return {"busy": True}
            return refused(TOKEN_REJECTED_MESSAGE)
        if not self.is_agent_reachable(status):
            # Ein bereits abgelehnter Worker wird nicht geweckt (TW-820).
            stored = Worker.objects.filter(pk=self.worker_id).first() if self.worker_id else None
            if stored and stored.access_refusal:
                return refused(stored.access_refusal)
            if not auto_wake or (queued and not self.can_wake()):
                if queued:
                    from .worker_queue import defer_busy

                    defer_busy(execution_run.pk, reason="Worker nicht erreichbar.", offline=True)
                    return {"busy": True}
                return {
                    "success": False,
                    "cli": cli,
                    "model": cli_model_name(cli),
                    "output": "",
                    "duration_ms": 0,
                    "error": ALWAYS_ON_UNREACHABLE if self.always_on
                    else "Worker schläft (S3) und auto_wake ist deaktiviert.",
                }
            wake_res = self._resolve_wake_result(
                self.wake(wait_for_online=True, max_wait_sec=18, limited=bool(queued)), status,
            )
            if not wake_res["is_awake"]:
                if queued:
                    from .worker_queue import defer_busy

                    defer_busy(execution_run.pk, reason="Worker nicht erreichbar.", offline=True,
                               wake_attempted=wake_res.get("wake_attempted", True))
                    return {"busy": True}
                return {
                    "success": False,
                    "cli": cli,
                    "model": cli_model_name(cli),
                    "output": "",
                    "duration_ms": 0,
                    "error": wake_res.get("message", "Worker konnte nicht geweckt werden."),
                }
            status = wake_res["status"]

        execution_error = "Worker CLI Fehler."
        job_sent = False
        try:
            if not self.is_agent_reachable(status):
                status = self.get_status(timeout=1.5)  # nach dem Aufwecken: Fähigkeiten des Agenten lesen
            if error := worker_protocol_error(status):
                execution_error = error
                raise ValueError
            if reason := worker_access.refusal(worker_access.access_state(status)):
                return refused(reason)
            if self.worker_id:
                from .sandbox_service import worker_for_worktree
                from .worker_selection import reported_missing

                bound = worker_for_worktree(task or about_task) == self.worker
                if reason := reported_missing(self.worker, status, cli, bound=bound):
                    if queued:
                        # Auch ein Abgleich, der mit Git begann, wartet ab hier auf den Agenten.
                        type(execution_run.queue_entry).objects.filter(run=execution_run).update(
                            required_agent=normalize_adapter(cli),
                        )
                    return {**refused(reason), "agent_missing": True}
            capabilities = status.get("capabilities") or []
            if cwd and context_files and "context_files" not in capabilities:
                # Ohne die verlangten Dateien wäre die Antwort wertlos. Ein anderer Worker kann passen.
                return {**refused("Der Worker kann dem Modell keine Dateien mitgeben. Bitte den Worker aktualisieren."),
                        "agent_missing": True}
            check_task = is_check_task(task)
            read_only = read_only or check_task
            needed = ["read_only"] * read_only + ["check_checkout"] * bool(check_task and cwd)
            lacking = next((name for name in needed if name not in capabilities), "")
            # TW-571: Adapter wie OpenCode laufen nur, wenn der Worker sie als Fähigkeit meldet.
            error = missing_capability_error(cli, capabilities)
            if (error or lacking) and on_busy and execution_run:
                # Der aktuelle Status kann von der Auswahl vor der Startvorbereitung abweichen.
                if hasattr(execution_run, "queue_entry"):
                    from .worker_queue import defer_busy

                    defer_busy(execution_run.pk, reason=error or f"Dem Worker fehlt die Fähigkeit {lacking}.")
                    return {"busy": True}
            if error:
                return {
                    "success": False,
                    "cli": cli,
                    "model": cli_model_name(cli),
                    "output": "",
                    "duration_ms": 0,
                    "error": error,
                }
            if not read_only:
                prompt = with_worker_shell_rule(prompt)
                if cwd:  # TW-507: fester Abschnitt „Zwischenfälle“ im Ergebnis aller Worker-Profile
                    from apps.ai_assistant.incidents import with_incident_report_rule

                    prompt = with_incident_report_rule(prompt)
            body: Dict[str, Any] = {"cli": cli, "prompt": prompt, "timeout_sec": timeout_sec, "read_only": read_only, "repo_path": ""}
            if cwd:
                context_project = project or getattr(thread or ticket, "project", None)
                allowed_repo = worker_repo_path(self.worker, task or about_task, project=context_project)
                if not allowed_repo:
                    execution_error = "Für diesen Lauf ist kein Repository hinterlegt."
                    raise ValueError
                validate_worker_paths(self.worker, allowed_repo, status=status, cwd=cwd)
                body["cwd"] = cwd
                body["repo_path"] = allowed_repo
            from apps.ai_assistant.attachments import collect_ai_attachments

            attachments = collect_ai_attachments(
                prompt, task=task, thread=thread, ticket=ticket, extra=extra_attachments, project=project
            )
            if attachments:
                body["attachments"] = attachments
            system_prompt = f"Worker CLI ({cli})" + (
                f", {len(attachments)} Bildanhang/-hänge" if attachments else ""
            )
            log_purpose = purpose if purpose in ("YAML_GEN", "CODE_REVIEW", "TROUBLESHOOT", "CUSTOM") else "CUSTOM"
            log_context = {"task": task or about_task, "prompt_purpose": log_purpose}
            if thread is not None and execution_run is not None:
                log_context.update(thread=thread, prompt_purpose="CONCEPT", triggered_by=execution_run.triggered_by)
            if read_only and "read_only" not in capabilities:
                execution_error = "Der Worker-Agent unterstützt noch keinen Nur-Lese-Modus. Bitte den Agenten aktualisieren."
                raise ValueError
            if lacking:
                execution_error = (f"Der Worker kann für Prüfaufgaben nicht den neuesten Stand holen (Fähigkeit {lacking} fehlt). "
                                   "Bitte den Worker aktualisieren.")
                raise ValueError
            if self.worker and self.worker.auto_ensure_repo and task and body.get("repo_path") and cwd == allowed_repo:
                from apps.ai_assistant.sandbox_service import TaskWorktreeService

                # Vor dem ersten Job prüfen, damit ein fehlendes Repo keinen Job und keine Bindung erzeugt.
                probe = TaskWorktreeService(worker=self.worker).get_worktree_status(task)
                if probe.get("repo_missing"):
                    try:
                        self.setup_project_repo(task.project, task=task, status=status, auto=True)
                    except WorkerRepoError as exc:
                        return {"success": False, "repo_missing": True, "error": str(exc), "incidents": []}
            if check_task and body.get("repo_path"):
                from apps.ai_assistant.sandbox_service import TaskWorktreeService

                allowed_cmds = check_allowed_commands_config()
                body["check_checkout"] = True
                body["base_branch"] = TaskWorktreeService.release_base_branch(task) if task is not None else ""
                body["check_allowed_commands"] = allowed_cmds
                if allowed_cmds:
                    cmds_note = "Freigegebene Prüfbefehle im Prüf-Checkout: " + ", ".join(f"`{c}`" for c in allowed_cmds)
                    if cmds_note not in prompt:
                        prompt = f"{prompt.rstrip()}\n\n{cmds_note}"
                        body["prompt"] = prompt
            if "command_guard" in capabilities:
                body["command_guard"] = command_guard_config()
            if cwd and "context_files" in capabilities:
                body["context_max_bytes"] = repo_context_max_bytes()
                if context_files:
                    body["context_files"] = list(context_files)
            model_fields = profile_model_fields(profile)
            if model_fields and "model" in capabilities:
                body.update(model_fields)
            prompt_log_id = execution_run.resume_context.get("prompt_log_id") if execution_run else None
            if "jobs" in capabilities:
                body["job_id"] = job_id or uuid.uuid4().hex
                if "idle_exit" in capabilities:
                    body["idle_exit_sec"] = idle_exit_seconds()
                if not prompt_log_id:
                    try:
                        # Protokoll und Verweis gemeinsam vor dem ersten Startversuch speichern.
                        with transaction.atomic():
                            log = PromptLog.objects.create(
                                **log_context,
                                model_name=cli_model_name(cli),
                                system_prompt=system_prompt,
                                user_prompt=prompt,
                                response_text="",
                            )
                            if execution_run:
                                execution_run.resume_context["prompt_log_id"] = str(log.pk)
                                execution_run.save(update_fields=["resume_context"])
                        prompt_log_id = log.pk
                    except Exception:
                        prompt_log_id = None
                noted = execution_run is not None and hasattr(execution_run, "queue_entry")
                if noted:
                    from .worker_queue import note_start

                    execution_error = "Der Jobstart konnte nicht vorgemerkt werden. Es wurde nichts gesendet."
                    if not note_start(execution_run, body["job_id"]):
                        return {"busy": True}  # Der Lauf ist inzwischen beendet.
                    execution_error = "Worker CLI Fehler."
                data = self.start_job(body, on_busy=on_busy)
                if data.get("status") == 409 and execution_run and on_busy and hasattr(execution_run, "queue_entry"):
                    self._update_worker(busy_until_next_status=True)
                    on_busy(True)
                    return {"busy": True}
                if data.get("busy"):
                    return data
                if execution_run and data.get("unconfirmed"):
                    execution_run.resume_context[START_OPEN_SINCE] = timezone.now().isoformat()
                elif execution_run and data.get("state"):
                    execution_run.resume_context.pop(START_OPEN_SINCE, None)
                if data.get("state") or data.get("unconfirmed"):
                    job_sent = True
                    if on_job_started:
                        from .worker_queue import store_open_job

                        store_open_job(lambda: on_job_started(body["job_id"], prompt_log_id))
                    elif task and self.worker and data.get("state") == "RUNNING":
                        from .worker_queue import bind_task, store_open_job

                        store_open_job(lambda: bind_task(task, self.worker))
                if data.get("state") == "RUNNING":
                    data = self.wait_for_job(body["job_id"], timeout_sec, on_progress=on_progress)
            else:
                if reason := worker_start_block_reason():
                    return {"success": False, "cli": cli, "model": "", "output": "", "duration_ms": 0, "error": reason}
                try:
                    _, data = self._request(
                        requests.post, "/execute",
                        json=body,
                        timeout=timeout_sec + 10,
                    )
                except requests.RequestException as exc:
                    return self.job_result({"success": False, "error": f"{execution_error} {exc}."}, cli)
            result = self.job_result(data, cli)
            if result["unconfirmed"] and execution_run:
                return result
            if not result["unconfirmed"]:
                check_execution_directory(self.worker, task, body["repo_path"], body.get("cwd", ""), result)
            if task and self.worker and result["success"]:
                from .worker_queue import bind_task, store_open_job

                store_open_job(lambda: bind_task(task, self.worker, run=execution_run))
            result["attachments_sent"] = len(attachments)
            try:
                if prompt_log_id:
                    complete_prompt_log(prompt_log_id, result)
                else:
                    PromptLog.objects.create(
                        **log_context,
                        model_name=result["model"][:100],
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        response_text=result["output"],
                        duration_ms=result["duration_ms"],
                    )
            except Exception:
                pass
            return result
        except Exception as exc:
            if isinstance(exc, (WorkerRepoError, WorkerConfigurationError)):
                execution_error = str(exc)
            logger.warning("Worker-Ausführung abgebrochen (%s).", type(exc).__name__)
            from .worker_queue import is_storage_error

            if job_sent and execution_run and is_storage_error(exc):
                execution_error = "Das Ergebnis konnte nicht gespeichert werden. Es wird erneut abgeholt."
            return {
                "success": False,
                "unconfirmed": bool(job_sent and execution_run and is_storage_error(exc)),
                "cli": cli,
                "model": cli_model_name(cli),
                "output": "",
                "duration_ms": 0,
                "error": execution_error,
            }

    def list_models(self, cli: str, refresh: bool = False) -> Dict[str, Any]:
        """Modelle, die eine CLI auf dem Worker anbietet (1 h gecacht). Weckt den Worker nicht auf."""
        from django.core.cache import cache

        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"cli": (cli or "").strip().lower(), "models": [], "default": "", "error": CLI_WORKER_DISABLED_MESSAGE, "supported": False}

        cli = (cli or "").strip().lower()
        if cli not in SUPPORTED_CLI_ADAPTERS:
            return {"cli": cli, "models": [], "default": "", "error": "Unbekannte CLI.", "supported": False}
        prefix = f"{self.worker_id}:" if self.worker_id is not None else ""
        key = f"worker_models:{prefix}{self.base_url}:{cli}"
        if self.worker is not None and (problem := self.worker.config_problem):
            return {"cli": cli, "models": [], "default": "", "supported": False, "error": problem}
        if not refresh:
            cached = cache.get(key)
            if cached:
                return cached
            if outage := self.polled_outage():
                return {"cli": cli, "models": [], "default": "", "supported": False, "error": outage}
        status = self.get_status(timeout=1.5)
        if not status.get("is_awake"):
            return {
                "cli": cli, "models": [], "default": "", "supported": False,
                "error": self.off_message if self.is_off
                else TOKEN_REJECTED_MESSAGE if status.get("token_rejected")
                else "Worker nicht erreichbar. Die Modellliste wird geladen, sobald er antwortet." if self.always_on
                else "Der Worker schläft. Die Modellliste wird geladen, sobald er wach ist.",
            }
        if "model" not in (status.get("capabilities") or []):
            return {
                "cli": cli, "models": [], "default": "", "supported": False,
                "error": "Der Worker-Agent kann noch keine Modellwahl. Bitte den Agenten aktualisieren.",
            }
        try:
            status_code, data = self._request(requests.get, "/models", params={"cli": cli}, timeout=60)
            if status_code != 200 or not isinstance(data, dict):
                raise ValueError
        except (requests.RequestException, ValueError):
            return {"cli": cli, "models": [], "default": "", "supported": True, "error": "Modellliste nicht abrufbar."}
        models = _model_entries(data.get("models"))
        result = {
            "cli": cli, "models": models, "default": str(data.get("default") or "")[:80], "supported": True,
            "error": str(data.get("error") or "")[:300],
        }
        if models:
            self._cache_models(cli, models)
            cache.set(key, {**result, "error": ""}, MODELS_CACHE_SECONDS)
        return result

    def _cache_models(self, cli: str, models: list[dict[str, str]]) -> None:
        if self.worker_id is None:
            return
        with worker_state_write():
            worker = Worker.objects.select_for_update().filter(pk=self.worker_id, address=self.base_url).first()
            if worker is not None:
                cached = worker.cached_models if isinstance(worker.cached_models, dict) else {}
                worker.cached_models = {**cached, cli: models}
                worker.save(update_fields=["cached_models"])

    def start_job(
        self, body: dict[str, Any], *, on_busy: Callable[[bool], bool] | None = None,
    ) -> dict[str, Any]:
        """Startet einen Job auf dem Agenten. Dieselbe job_id startet dort nie zweimal."""
        result = self._post_job(body)
        if not result.get("busy") or on_busy is None:
            return result
        return self._wait_for_slot(body, on_busy)

    def _wait_for_slot(self, body: dict[str, Any], on_busy: Callable[[bool], bool]) -> dict[str, Any]:
        from .router import CLI_QUEUE_MAX_WAIT_MINUTES

        deadline = time.monotonic() + CLI_QUEUE_MAX_WAIT_MINUTES * 60
        while True:
            if not on_busy(True):
                return {"busy": True}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(JOB_POLL_SECONDS, remaining))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not is_agent_reachable(self.get_status(timeout=min(1.2, remaining))):
                continue
            if time.monotonic() >= deadline:
                break
            if not on_busy(False):
                return {"busy": True}
            result = self._post_job(body)
            if not result.get("busy"):
                return result
        unit = "Minute" if CLI_QUEUE_MAX_WAIT_MINUTES == 1 else "Minuten"
        return {
            "success": False, "outcome": "ERROR",
            "error": (
                f"Der Worker war belegt. Die maximale Wartezeit von {CLI_QUEUE_MAX_WAIT_MINUTES} {unit} ist abgelaufen."
            ),
        }

    def _post_job(self, body: dict[str, Any]) -> dict[str, Any]:
        if reason := worker_start_block_reason():
            return {"success": False, "error": reason}
        try:
            status, data = self._request(requests.post, "/jobs", json=body, timeout=60)
        except requests.RequestException as exc:
            return {"success": False, "unconfirmed": True, "error": f"Jobstart unbestätigt. {exc}."}
        except ValueError:
            return {"success": False, "unconfirmed": True, "error": "Jobstart unbestätigt."}
        if status == 409 and isinstance(data, dict) and data.get("code") == "WORKER_BUSY":
            self._update_worker(busy_until_next_status=True)
            return {"busy": True}
        if status == 409:
            return {"success": False, "status": status, "outcome": "ERROR", "error": _worker_error_reason(status, data)}
        if status in (502, 504) or (status < 400 and not isinstance(data, dict)):
            # Ein Proxy oder eine unlesbare Antwort sagt nicht, ob der Worker den Auftrag angenommen hat.
            return {"success": False, "unconfirmed": True, "error": f"Jobstart unbestätigt ({status})."}
        if status >= 400:
            reason = data.get("error") if isinstance(data, dict) else ""
            return {"success": False, "error": reason or f"Job nicht gestartet ({status})."}
        return data

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """Bricht einen laufenden Job am Worker über POST /jobs/{job_id}/cancel ab (TW-572).

        Prüft bewusst nicht vorab auf die Fähigkeit ``cancel`` in ``capabilities``: Auch ältere
        Worker ohne diesen Eintrag beherrschen die Route oder antworten sauber mit HTTP 404.
        """
        if not is_cli_worker_enabled():
            return {"outcome": "ERROR", "http_status": 403, "error": CLI_WORKER_DISABLED_MESSAGE}
        cleaned_job_id = str(job_id or "").strip()
        if not cleaned_job_id or not re.fullmatch(r"[A-Za-z0-9._-]+", cleaned_job_id):
            return {"outcome": "NOT_FOUND", "http_status": 404, "error": "Ungültige Worker-Job-ID."}
        if not self.host:
            return {"outcome": "UNREACHABLE", "error": "Kein Worker-Host konfiguriert."}
        try:
            status, data = self._request(
                requests.post, f"/jobs/{cleaned_job_id}/cancel",
                timeout=30,
            )
        except requests.RequestException:
            return {"outcome": "UNREACHABLE", "error": "Worker für den Abbruch nicht erreichbar."}
        payload = data if isinstance(data, dict) else {}
        if status == 404:
            return {
                "outcome": "NOT_FOUND",
                "http_status": 404,
                "data": payload,
                "error": str(payload.get("error") or "Job oder Abbruch-Route am Worker nicht gefunden."),
            }
        if status == 401:
            return {
                "outcome": "UNAUTHORIZED",
                "http_status": 401,
                "error": "Der Worker hat das Token abgelehnt (HTTP 401).",
            }
        if (status == 503 and payload.get("code") == "JOB_STOPPING") or (status < 400 and payload.get("state") == "RUNNING"):
            return {"outcome": "STOPPING", "http_status": status, "data": payload}
        if status >= 400:
            return {
                "outcome": "ERROR",
                "http_status": status,
                "error": str(payload.get("error") or f"Abbruch am Worker fehlgeschlagen (HTTP {status})."),
            }
        worker_state = str(payload.get("state") or "").upper()
        worker_outcome = str(payload.get("outcome") or "").upper()
        if worker_outcome == "CANCELLED":
            return {"outcome": "CANCELLED", "http_status": status, "data": payload}
        if worker_state == "DONE" and worker_outcome and worker_outcome != "CANCELLED":
            return {
                "outcome": "ALREADY_FINISHED",
                "http_status": status,
                "worker_outcome": worker_outcome,
                "data": payload,
            }
        return {"outcome": "CANCELLED", "http_status": status, "data": payload}

    def post_json(self, path: str, payload: dict[str, Any], timeout: int) -> tuple[int, dict[str, Any]]:
        status, data = self._request(requests.post, path, json=payload, timeout=timeout)
        if not isinstance(data, dict):
            raise ValueError("Ungültige Worker-Antwort.")
        return status, data

    def get_job(self, job_id: str, timeout: float = 10) -> tuple[int, Any]:
        return self._request(requests.get, f"/jobs/{job_id}", timeout=timeout)

    @staticmethod
    def job_view(job_id: str, status: int, view: Any) -> dict:
        if status == 404:
            return {
                "state": "DONE", "outcome": "LOST", "success": False,
                "error": "Der Worker kennt diesen Lauf nicht mehr (Zustand verloren).",
            }
        if status != 200 or not isinstance(view, dict):
            raise ValueError("Jobstatus nicht abrufbar.")
        if view.get("job_id", job_id) != job_id:
            raise ValueError("Die Antwort gehört zu einem anderen Job.")
        if view.get("state") == "DONE" and view.get("outcome") == "LOST":
            return {**view, "outcome": "ERROR", "success": False}
        return view

    def wait_for_job(
        self,
        job_id: str,
        timeout_sec: int,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Fragt den Job ab, bis er fertig ist. Kurze Ausfälle des Agenten übersteht der Lauf."""
        deadline = time.monotonic() + timeout_sec + JOB_RESULT_GRACE_SECONDS
        unreachable_since: Optional[float] = None
        woke = False
        from . import maintenance

        while True:
            maintenance.keep()
            try:
                status, view = self.get_job(job_id)
                if status == 401:
                    return {
                        "state": "DONE", "outcome": "ERROR", "success": False, "unconfirmed": True,
                        "error": "Der Worker hat das Token abgelehnt (HTTP 401).",
                    }
                view = self.job_view(job_id, status, view)
                if unreachable_since is not None:
                    self._update_worker(reachable=True)  # Der Ausfall ist vorbei, der nächste zählt neu.
                unreachable_since = None
                if view.get("state") == "DONE":
                    return view
                if on_progress:
                    try:
                        on_progress(view)
                    except Exception:  # Fortschrittsanzeige darf den Lauf nie stören
                        pass
            except (requests.RequestException, ValueError, DatabaseError, ValidationError) as exc:
                # Auch ein Fehler auf unserer Seite beendet den Job auf dem Worker nicht: Datenbank, Token, Adressfreigabe.
                if isinstance(exc, DatabaseError) and not connection.in_atomic_block:
                    connection.close_if_unusable_or_obsolete()
                problem = str(exc) if isinstance(exc, WorkerConfigurationError) else ""
                now = time.monotonic()
                if unreachable_since is None:
                    unreachable_since = now
                if (now - unreachable_since > 30 and not woke and not self.always_on and not problem
                        and self.claim_wake()):
                    woke = True
                    self._count_event("wake_attempts")
                    try:
                        self.send_magic_packet()  # der Worker ist mitten im Lauf eingeschlafen
                    except Exception:
                        pass
                if now - unreachable_since >= JOB_UNREACHABLE_GRACE_SECONDS or now >= deadline:
                    return {
                        "state": "DONE", "outcome": "UNREACHABLE", "success": False, "unconfirmed": True,
                        "error": f"{problem or 'Der Worker war nicht erreichbar.'} Der Lauf kann dort noch laufen.",
                    }
            if unreachable_since is None and time.monotonic() > deadline:
                return {
                    "state": "DONE", "outcome": "TIMEOUT", "success": False, "unconfirmed": True,
                    "error": f"Zeitüberschreitung nach {timeout_sec}s (keine Abschlussmeldung des Workers).",
                }
            time.sleep(JOB_POLL_SECONDS)

    @staticmethod
    def job_result(data: Dict[str, Any], cli: str) -> Dict[str, Any]:
        """Einheitliches Ergebnis für beide Wege (/jobs und /execute)."""
        ok = bool(data.get("success"))
        error = None if ok else (data.get("error") or data.get("output") or "Unbekannter CLI-Fehler")
        output_text = data.get("output", "") or (data.get("error", "") if not ok else "")
        commit = str(data.get("check_commit") or "")
        outcome = OUTCOME_LABELS.get(str(data.get("outcome") or ""), "") or outcome_from_error("" if ok else error)
        reported_model = clean_reported_model(data.get("model"))
        reported_duration_ms = clean_optional_nonneg_int(data.get("duration_ms"))
        duration_ms = reported_duration_ms if reported_duration_ms is not None else 0
        started_at = data.get("started_at")
        finished_at = data.get("finished_at")
        if finished_at is None and isinstance(started_at, (int, float)) and reported_duration_ms is not None:
            finished_at = started_at + reported_duration_ms / 1000  # ältere Worker melden Start und Dauer
        return {
            "success": ok,
            "cli": cli,
            "model": reported_model or cli_model_name(cli),
            "reported_model": reported_model,
            "output": output_text,
            "duration_ms": duration_ms,
            "reported_duration_ms": reported_duration_ms,
            "usage": clean_usage(data.get("usage")),
            "error": error,
            "stderr": data.get("stderr") or "",
            "finished_at": finished_at,
            "cli_outcome": outcome,
            "worker_unreachable": data.get("outcome") == "UNREACHABLE",
            "unconfirmed": data.get("unconfirmed") is True,
            "exit_code": data.get("exit_code"),
            "changed_files_count": data.get("changed_files_count"),
            "changed_files": list(data.get("changed_files") or [])[:200],
            "context": data.get("context"),
            "check_dirty": bool(data.get("check_dirty")),
            "check_reports": list(data.get("check_reports") or []),
            "check_commit": commit if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) else "",
            "job_id": data.get("job_id"),
            "incidents": clean_incidents(data.get("incidents")),
            "sandbox_limited": clean_names(data.get("sandbox_limited")),
            "sandbox_skipped": clean_names(data.get("sandbox_skipped")),
            "parallel_test_failed": data.get("parallel_test_failed") is True,
        }

    def audit_changes_via_cli(
        self, cli: str, target_name: str, code_content: str, context_description: str = "", task=None, **options: Any,
    ) -> Dict[str, Any]:
        """Führt ein Vier-Augen-Audit auf dem Worker aus. Das Urteil liest erst `code_audit` aus der Antwort."""
        system_prompt = build_augmented_system_prompt(
            "Du agierst als unabhängiger Sicherheits- und Architektur-Auditor für KIKokon (Vier-Augen-Prinzip). "
            "Prüfe den Code strikt auf Sicherheitslücken, fehlende Fehlerbehandlung, Self-Destruction-Risiken, "
            "Datenbank-/Migrationssicherheit, ARM64-/Container-Kompatibilität und Endlosschleifen. "
            f"Du liest nur und änderst nichts. {ANSWER_FORMAT}",
            project=getattr(task, "project", None) or options.get("project"),
            thread=getattr(task, "thread", None),
            skill_id=getattr(task, "required_skill", "verification-audit"),
        )
        files = options.get("context_files")
        prompt = (
            f"{system_prompt}\n\n"
            f"Zu prüfende Komponente: {target_name}\n"
            f"Kontext: {context_description or 'Allgemeines Review'}"
            + (f"\nZu prüfende Dateien aus dem Repo: {', '.join(files)}" if files else "")
            + (f"\n\nCode / Konfiguration:\n```\n{code_content}\n```" if code_content.strip() else "")
        )
        return self.execute_cli(cli=cli, prompt=prompt, auto_wake=True, about_task=task, purpose="CODE_REVIEW", **options)

    def render_design_html(
        self,
        *,
        html: str,
        width: int = 800,
        height: int = 480,
        grayscale: bool = False,
        device_scale_factor: float = 1.0,
        full_page: bool = False,
        auto_wake: bool = True,
    ) -> Dict[str, Any]:
        """TW-313: Rendert eine HTML-Seite auf dem Worker via Headless-Browser (TW-202) als PNG."""
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"success": False, "error": CLI_WORKER_DISABLED_MESSAGE}
        if not self.base_url:
            return {"success": False, "error": "WORKER_URL ist nicht konfiguriert."}
        if self.worker_id:
            from .worker_queue import claim_direct_run
            from .worker_selection import WorkerClosed

            try:
                direct = claim_direct_run(self, timeout_sec=RENDER_TIMEOUT_SECONDS)
            except (WorkerClosed, HttpError) as exc:
                return {"success": False, "error": str(exc)}
        else:
            direct = None
        from . import maintenance

        try:
            with maintenance.covered(direct.record if direct else None):
                return (direct.client if direct else self)._render_design_html(
                    html=html, width=width, height=height, grayscale=grayscale, device_scale_factor=device_scale_factor,
                    full_page=full_page, auto_wake=auto_wake,
                )
        finally:
            if direct:
                direct.release()

    def _render_design_html(
        self, *, html: str, width: int, height: int, grayscale: bool, device_scale_factor: float, full_page: bool,
        auto_wake: bool,
    ) -> Dict[str, Any]:
        status = self.get_status(timeout=1.5)
        if not self.is_agent_reachable(status):
            if not auto_wake:
                return {"success": False, "error": ALWAYS_ON_UNREACHABLE if self.always_on
                        else "Worker schläft und auto_wake ist deaktiviert."}
            wake_res = self._resolve_wake_result(self.wake(wait_for_online=True, max_wait_sec=18), status)
            if not wake_res.get("is_awake"):
                return {"success": False, "error": wake_res.get("message") or "Worker nicht erreichbar."}
        try:
            status, data = self._request(
                requests.post, "/design/render",
                json={
                    "html": html,
                    "width": int(width),
                    "height": int(height),
                    "grayscale": bool(grayscale),
                    "device_scale_factor": float(device_scale_factor),
                    "full_page": bool(full_page),
                },
                timeout=RENDER_TIMEOUT_SECONDS,
            )
        except Exception:
            return {"success": False, "error": "Worker-Render-Aufruf fehlgeschlagen."}
        if status >= 400 or not isinstance(data, dict) or not data.get("success"):
            msg = (data.get("message") or data.get("error")) if isinstance(data, dict) else ""
            return {"success": False, "error": msg or f"Render fehlgeschlagen (HTTP {status})."}
        return data


def complete_prompt_log(prompt_log_id, result: Dict[str, Any]) -> None:
    """Trägt das Ergebnis in den vor dem Lauf angelegten Prompt-Eintrag ein."""
    if not prompt_log_id:
        return
    PromptLog.objects.filter(id=prompt_log_id).update(
        model_name=str(result.get("model") or "")[:100] or "worker-cli",
        response_text=result.get("output") or result.get("error") or "",
        duration_ms=int(result.get("duration_ms") or 0),
    )
