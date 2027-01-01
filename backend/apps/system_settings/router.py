import logging
from pathlib import Path
from typing import Literal, Optional
from django.conf import settings as django_settings
from ninja import Field, Router, Schema
from ninja.errors import HttpError
from config.log_text import count_client_message, one_line
from config.auth import ROLE_ADMIN, allow_roles, require_roles, role_exempt
from django.db import transaction
from . import credential_targets, installations
from .models import RoleProfile, SystemSettings, WorkerCommandAuditLog
from .schemas import (
    GitServerStatusOut,
    RoleProfileIn,
    RoleProfileOut,
    SystemLogsOut,
    SystemSettingsIn,
    SystemSettingsOut,
    WorkerCommandAuditOut,
)
from .worker_command_guard import (
    PROTECTED_SETTINGS_FIELDS,
    record_worker_command_changes,
    require_settings_admin,
    serialize_audit_value,
)

router = Router(tags=["System Settings"])

ADMIN_ROLES = {"ADMIN"}
ADMIN_REQUIRED = "Systemeinstellungen dürfen nur Administratoren ändern."


def _apply_log_level(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.WARNING)
    logging.getLogger("kikokon.api").setLevel(level)
    logging.getLogger("django.request").setLevel(level)


def _check_scaling_limits(current, updates) -> None:
    """1 <= Mindestzahl <= Höchstzahl <= eingetragene Worker. Ausschalten und fremde Felder gehen immer.

    Die Zeile der Einstellungen ist gesperrt. Anlegen und Löschen von Workern warten auf dieselbe Sperre.
    """
    from apps.ai_assistant.models import Worker

    fields = ("worker_scaling_enabled", "worker_scaling_min", "worker_scaling_max")
    changed = {
        field: updates[field] for field in fields
        if updates.get(field) is not None and updates[field] != getattr(current, field)
    }
    if not changed or changed == {"worker_scaling_enabled": False}:
        return
    lowest, highest = (changed.get(field, getattr(current, field)) for field in fields[1:])
    workers = Worker.objects.count()
    if highest > workers:
        raise HttpError(
            422, f"Die Höchstzahl der Worker ({highest}) darf nicht über der Zahl der eingetragenen Worker ({workers}) "
            "liegen. Bitte die Höchstzahl senken oder zuerst einen Worker eintragen.",
        )
    if lowest > highest:
        raise HttpError(422, f"Die Mindestzahl der Worker ({lowest}) darf nicht über der Höchstzahl ({highest}) liegen.")


@router.get("/", response=SystemSettingsOut)
@allow_roles(ROLE_ADMIN)
def get_settings(request):
    """Aktuelle globale Admin-Einstellungen abrufen."""
    from config.profiles import has_capability

    settings_obj = SystemSettings.get_solo()
    if not has_capability("auto_merge_enabled"):
        settings_obj.release_auto_merge_enabled = False
    return settings_obj


@router.get("/git-server", response=GitServerStatusOut)
@allow_roles(ROLE_ADMIN)
def get_git_server_status(request):
    """Gewählter Git-Server, Konfigurationsfehler und gesetzte Werte (nur ja/nein)."""
    from apps.git_server.config import configured_values, git_server_config

    config = git_server_config()
    return {"server": config.server, "error": config.error or config.blocking_error, "values": configured_values()}


@router.get("/litellm/models")
def get_litellm_models(request):
    """Lists model aliases exposed by the configured LiteLLM gateway."""
    from apps.ai_assistant.litellm_service import LiteLLMService

    return LiteLLMService().list_models()


@router.put("/", response=SystemSettingsOut)
@allow_roles(ROLE_ADMIN, message=ADMIN_REQUIRED)
@transaction.atomic
def update_settings(request, payload: SystemSettingsIn):
    """Globale Admin-Einstellungen aktualisieren."""
    from config.profiles import has_capability

    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    SystemSettings.get_solo()
    settings_obj = SystemSettings.objects.select_for_update().get(pk=1)
    updates = payload.model_dump(exclude_unset=True)
    confirm = updates.pop("confirm_credential_targets", False)
    if updates.get("release_auto_merge_enabled") is True and not has_capability("auto_merge_enabled"):
        raise HttpError(403, "Automatischer Merge ist im aktuellen Betriebsprofil deaktiviert.")
    if (
        "worker_host" in updates
        and str(updates.get("worker_host") or "").strip()
        and not has_capability("cli_worker_enabled")
    ):
        raise HttpError(403, "CLI-Worker ist im aktuellen Betriebsprofil deaktiviert.")
    if updates.get("automation_default_skill") is not None:
        from apps.ai_assistant.skills_registry import is_automation_default_skill

        updates["automation_default_skill"] = updates["automation_default_skill"].strip() or "none"
        if not is_automation_default_skill(updates["automation_default_skill"]):
            raise HttpError(400, "Als Standard-Skill für Automatikläufe ist nur ein Umsetzungs-Skill oder „kein Skill“ möglich.")
    _check_scaling_limits(settings_obj, updates)
    if updates.get("other_installations") is not None:
        try:
            updates["other_installations"] = installations.clean(updates["other_installations"])
        except ValueError as exc:
            raise HttpError(422, str(exc)) from None
    approvals = dict(settings_obj.approved_credential_targets)
    for field in ("worker_host", "litellm_base_url"):
        if updates.get(field) is None:
            continue
        value = updates[field].strip()
        target = credential_targets.target_for(field, value)
        if value and (confirm or value != getattr(settings_obj, field)) and not credential_targets.allowed_target(field, target):
            raise HttpError(400, "Zieladresse ist in der Betriebskonfiguration nicht freigegeben.")
        if value != getattr(settings_obj, field):
            approvals.pop(field, None)
        if confirm and credential_targets.allowed_target(field, target):
            approvals[field] = target
    settings_obj.approved_credential_targets = approvals
    command_changes = []
    for field in PROTECTED_SETTINGS_FIELDS:
        if field in updates and updates[field] is not None:
            old_val = getattr(settings_obj, field)
            new_val = updates[field].strip() if isinstance(updates[field], str) else updates[field]
            if serialize_audit_value(old_val) != serialize_audit_value(new_val):
                command_changes.append((field, old_val, new_val))
    require_settings_admin(request, command_changes)
    for field, value in updates.items():
        if value is not None:
            setattr(settings_obj, field, value.strip() if isinstance(value, str) else value)
    settings_obj.save()
    if command_changes:
        record_worker_command_changes(
            request,
            target_type="system_settings",
            target_id=settings_obj.pk,
            target_name="Systemeinstellungen",
            changes=command_changes,
            action="UPDATE",
        )
    if "log_level" in updates and settings_obj.log_level:
        _apply_log_level(settings_obj.log_level)
    if not has_capability("auto_merge_enabled"):
        settings_obj.release_auto_merge_enabled = False
    return settings_obj


@router.post("/reset", response=SystemSettingsOut)
@allow_roles(ROLE_ADMIN, message=ADMIN_REQUIRED)
@transaction.atomic
def reset_settings(request):
    """Setzt alle Admin-Einstellungen auf die Standardwerte zurück."""
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    SystemSettings.get_solo()
    settings_obj = SystemSettings.objects.select_for_update().get(pk=1)
    defaults = SystemSettings.default_values()
    command_changes = []
    for field in PROTECTED_SETTINGS_FIELDS:
        old_val = getattr(settings_obj, field)
        new_val = defaults[field]
        if serialize_audit_value(old_val) != serialize_audit_value(new_val):
            command_changes.append((field, old_val, new_val))
    require_settings_admin(request, command_changes)
    settings_obj.approved_credential_targets = {}
    for field, value in defaults.items():
        setattr(settings_obj, field, value)
    settings_obj.save()
    if command_changes:
        record_worker_command_changes(
            request,
            target_type="system_settings",
            target_id=settings_obj.pk,
            target_name="Systemeinstellungen",
            changes=command_changes,
            action="RESET",
        )
    _apply_log_level(settings_obj.log_level)
    return settings_obj


@router.get("/worker-command-audit", response=list[WorkerCommandAuditOut])
@allow_roles(
    ROLE_ADMIN,
    require_authenticated=True,
    message="Nur ein angemeldetes Admin-Konto darf das Audit-Log der Worker-Prüfbefehle einsehen.",
)
def list_worker_command_audit(request, limit: int = 100):
    """Zeigt die letzten Änderungen an Feldern, aus denen der Worker Befehle bildet (nur ADMIN)."""
    safe_limit = max(1, min(int(limit or 100), 500))
    return list(WorkerCommandAuditLog.objects.all()[:safe_limit])


@router.get("/logs", response=SystemLogsOut)
@allow_roles(ROLE_ADMIN)
def get_system_logs(
    request,
    limit: int = 200,
    level: Optional[str] = None,
    search: Optional[str] = None,
):
    """Liest die neuesten Einträge aus DATA_DIR/logs/kikokon.log (optional gefiltert nach Level & Suchbegriff)."""
    log_path = Path(getattr(django_settings, "LOG_FILE_PATH", Path(django_settings.DATA_DIR) / "logs" / "kikokon.log"))
    safe_limit = max(10, min(limit, 2000))
    if not log_path.exists():
        return SystemLogsOut(file_path=str(log_path), total_lines=0, lines=[])

    raw_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    filtered = raw_lines
    if level and level.upper() in ("INFO", "WARNING", "ERROR"):
        marker = f"[{level.upper()}]"
        filtered = [ln for ln in filtered if marker in ln]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [ln for ln in filtered if q in ln.lower()]

    recent = list(reversed(filtered[-safe_limit:]))
    return SystemLogsOut(file_path=str(log_path), total_lines=len(filtered), lines=recent)


class ClientLogIn(Schema):
    level: Literal["ERROR", "WARNING"] = "ERROR"
    message: str = Field(..., min_length=1, max_length=4000)
    page: str = Field("", max_length=300)
    source: str = Field("toast", max_length=40)


_frontend_logger = logging.getLogger("kikokon.frontend")


@router.post("/logs/client")
@role_exempt("Client-Fehlerprotokollierung (EXEMPT_SUFFIXES); ändert keine Fachdaten und muss beim Anmelden erreichbar bleiben.")
def log_client_message(request, payload: ClientLogIn):
    """Fehler und Hinweise, die im Frontend angezeigt wurden (Toasts, unbehandelte JS-Fehler), ins System-Log schreiben."""
    over = count_client_message()
    if over > 0:
        if over == 1:
            _frontend_logger.warning("Weitere Meldungen des Browsers werden bis zu einer Minute lang nicht protokolliert.")
        return {"success": True}
    level = logging.ERROR if payload.level == "ERROR" else logging.WARNING
    _frontend_logger.log(
        level,
        "[%s] %s | Seite: %s",
        one_line(payload.source, 40) or "toast",
        one_line(payload.message, 1000),
        one_line(payload.page, 300) or "-",
    )
    return {"success": True}


@router.delete("/logs")
@allow_roles(ROLE_ADMIN, message=ADMIN_REQUIRED)
def clear_system_logs(request):
    """Leert die persistente Fehler-Logdatei."""
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)
    log_path = Path(getattr(django_settings, "LOG_FILE_PATH", Path(django_settings.DATA_DIR) / "logs" / "kikokon.log"))
    if log_path.exists():
        log_path.write_text("", encoding="utf-8")
    return {"success": True}


@router.get("/role-profiles", response=list[RoleProfileOut])
def list_role_profiles(request):
    """Alle konfigurierten Rollenprofile abrufen."""
    return list(RoleProfile.objects.all())


@router.get("/role-profiles/{key}", response=RoleProfileOut)
def get_role_profile(request, key: str):
    """Einzelnes Rollenprofil nach Rollen-Schlüssel (case-insensitive) abrufen."""
    profile = RoleProfile.for_role(key)
    if not profile:
        raise HttpError(404, f"Rollenprofil '{key}' nicht gefunden.")
    return profile


def _normalize_route(route: str) -> str:
    """„/tasks/“ und „/tasks“ sind dieselbe Route – abschließenden „/“ entfernen (außer bei „/“)."""
    stripped = route.strip()
    if not stripped:
        return ""
    return stripped.rstrip("/") or "/"


def _is_settings_route(route: str) -> bool:
    """„/settings“ und alle Unterseiten; wer die Einstellungen ausblendet, meint auch diese."""
    return route == "/settings" or route.startswith("/settings/")


@router.put("/role-profiles/{key}", response=RoleProfileOut)
@allow_roles(ROLE_ADMIN, message=ADMIN_REQUIRED)
def update_role_profile(request, key: str, payload: RoleProfileIn):
    """Rollenprofil aktualisieren (nur ADMIN)."""
    require_roles(request, ADMIN_ROLES, ADMIN_REQUIRED)

    profile = RoleProfile.for_role(key)
    if not profile:
        raise HttpError(404, f"Rollenprofil '{key}' nicht gefunden.")

    clean_label = payload.label.strip()
    if not clean_label:
        raise HttpError(400, "Die Bezeichnung des Rollenprofils darf nicht leer sein.")

    clean_start_route = payload.start_route.strip()
    if not clean_start_route.startswith("/"):
        raise HttpError(400, "Die Startseite muss mit '/' beginnen.")
    clean_start_route = _normalize_route(clean_start_route)

    clean_hidden: list[str] = []
    for route in payload.hidden_routes:
        r = _normalize_route(str(route))
        if r and r not in clean_hidden:
            clean_hidden.append(r)

    if clean_start_route in clean_hidden or ("/settings" in clean_hidden and _is_settings_route(clean_start_route)):
        raise HttpError(
            400,
            f"Die Startseite '{clean_start_route}' darf nicht gleichzeitig ausgeblendet werden.",
        )

    if profile.key == "ADMIN" and any(_is_settings_route(route) for route in clean_hidden):
        raise HttpError(
            400,
            "Für die Rolle ADMIN darf '/settings' nicht ausgeblendet werden (Aussperrschutz).",
        )

    profile.label = clean_label
    profile.start_route = clean_start_route
    profile.hidden_routes = clean_hidden
    if payload.extra_nav is not None:
        profile.extra_nav = [item.model_dump(exclude_none=True) for item in payload.extra_nav]
    profile.save()
    return profile
