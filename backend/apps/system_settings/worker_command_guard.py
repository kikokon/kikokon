"""Schutz & Audit-Log für alle Felder, aus denen der KI-Worker Befehle bildet (TW-568 / Befund S1).

Baut auf dem Rollen-Mechanismus aus TW-567 (`config.auth.require_roles`) auf:
- Änderungen an Worker-Befehlsfeldern verlangen immer eine echte Anmeldung (`request.tw_authenticated`)
  und die Rolle `ADMIN` – auch bei abgeschaltetem Schreibschutz (anonym -> 401, Nicht-ADMIN -> 403).
- Jede tatsächliche Änderung wird persistent in `WorkerCommandAuditLog` sowie im System-Log
  (`kikokon.api` mit Präfix `[AUDIT]`) mit altem Wert, neuem Wert und angemeldetem Benutzer protokolliert.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Tuple

from ninja.errors import HttpError

from config.actor import actor_name
from config.auth import KIKokonAuth, ROLE_ADMIN, require_roles

from .models import WorkerCommandAuditLog

logger = logging.getLogger("kikokon.api")

SYSTEM_SETTINGS_COMMAND_FIELDS: Tuple[str, ...] = (
    "worker_check_allowed_commands",
    "worker_command_guard_enabled",
    "worker_command_guard_allowed_containers",
    "worker_command_guard_write_paths",
)
# Kein Befehl, aber ebenso geschützt und protokolliert: Der Einzelbetrieb hebt das Vier-Augen-Prinzip der Peer-Review auf (TW-796).
SOLO_MODE_FIELD = "solo_mode_enabled"
# Ziele, an die KIKokon Personen bei der Anmeldung weiterleitet (TW-831)
OTHER_INSTALLATIONS_FIELD = "other_installations"
PROTECTED_SETTINGS_FIELDS: Tuple[str, ...] = (*SYSTEM_SETTINGS_COMMAND_FIELDS, SOLO_MODE_FIELD, OTHER_INSTALLATIONS_FIELD)


def serialize_audit_value(value: Any) -> str:
    """Serialisiert Feldwerte deterministisch und lesbar fürs Audit-Log."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(value)


def require_worker_command_admin(request, *, field_label: str = "Prüfbefehle des Workers") -> str:
    """Erlaubt Änderungen an Worker-Befehlsfeldern ausschließlich angemeldeten Administratoren (ADMIN)."""
    if not getattr(request, "tw_authenticated", ""):
        raise HttpError(
            401,
            f"Nur ein angemeldetes Admin-Konto darf {field_label} festlegen oder ändern.",
        )
    current_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")
    return require_roles(
        request,
        ROLE_ADMIN,
        f"Nur Administrator (ADMIN) darf {field_label} festlegen oder ändern (aktuell: {current_role or 'unbekannt'}).",
    )


def require_settings_admin(request, changes: Iterable[Tuple[str, Any, Any]]) -> None:
    """Prüft die Anmeldung für geänderte `PROTECTED_SETTINGS_FIELDS` und nennt in der Meldung den Grund."""
    fields = {field_name for field_name, _, _ in changes}
    if fields - {SOLO_MODE_FIELD, OTHER_INSTALLATIONS_FIELD}:
        require_worker_command_admin(request, field_label="Worker-Prüfbefehle und Schutzgeländer-Einstellungen")
    elif SOLO_MODE_FIELD in fields:
        require_worker_command_admin(request, field_label="den Einzelbetrieb")
    elif fields:
        require_worker_command_admin(request, field_label="die weiteren Installationen")


def record_worker_command_audit(
    request,
    *,
    target_type: str,
    target_id: Any,
    target_name: str,
    field_name: str,
    old_value: Any,
    new_value: Any,
    action: str = "UPDATE",
) -> WorkerCommandAuditLog:
    """Protokolliert eine Änderung an einem Worker-Befehlsfeld in DB und kikokon.api-Log."""
    actor = actor_name(request) or "unbekannt"
    actor_role = KIKokonAuth._normalize_role(getattr(request, "tw_role", ""), default="")[:32]
    auth_via = str(getattr(request, "tw_authenticated", "") or "").strip()[:32]
    old_str = serialize_audit_value(old_value)
    new_str = serialize_audit_value(new_value)

    entry = WorkerCommandAuditLog.objects.create(
        actor=actor,
        actor_role=actor_role,
        auth_via=auth_via,
        target_type=str(target_type)[:40],
        target_id=str(target_id)[:64],
        target_name=str(target_name or "")[:200],
        field_name=str(field_name)[:80],
        action=action,
        old_value=old_str,
        new_value=new_str,
    )
    logger.info(
        "[AUDIT] Geschützte Einstellung geändert | target=%s:%s (%s) | field=%s | action=%s | user=%s (%s, via=%s) | old=%r | new=%r",
        entry.target_type,
        entry.target_id,
        entry.target_name or "-",
        entry.field_name,
        entry.action,
        entry.actor,
        entry.actor_role or "-",
        entry.auth_via or "-",
        old_str,
        new_str,
    )
    return entry


def record_worker_command_changes(
    request,
    *,
    target_type: str,
    target_id: Any,
    target_name: str,
    changes: Iterable[Tuple[str, Any, Any]],
    action: str = "UPDATE",
) -> list[WorkerCommandAuditLog]:
    """Protokolliert alle tatsächlichen Feldänderungen aus `(field_name, old_val, new_val)`."""
    entries: list[WorkerCommandAuditLog] = []
    for field_name, old_val, new_val in changes:
        if serialize_audit_value(old_val) == serialize_audit_value(new_val):
            continue
        entries.append(
            record_worker_command_audit(
                request,
                target_type=target_type,
                target_id=target_id,
                target_name=target_name,
                field_name=field_name,
                old_value=old_val,
                new_value=new_val,
                action=action,
            )
        )
    return entries
