"""Bildanhänge für KI-Läufe auf dem Worker sammeln.

Anhänge (``TaskAttachment``) stehen in Beschreibungen nur als relativer Link
``/api/v1/tasks/attachments/<id>/file``. Damit die CLI auf dem Worker sie wirklich
sehen kann, schickt ``WorkerService.execute_cli`` sie als Base64 im Feld
``attachments`` des ``/execute``-Bodys mit; der Worker-Hook
(``scripts/imac_worker_preview_routes.py``) schreibt sie als Dateien ins
Arbeitsverzeichnis und ersetzt die Links im Prompt.

Grenzen: ``SystemSettings.ai_attachments_max_count`` / ``ai_attachments_max_mb``.
Fehlende oder zu große Dateien werden übersprungen – der Lauf bricht nie ab.
"""
from __future__ import annotations

import base64
import binascii
import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from django.conf import settings as django_settings

from config.upload_validation import IMAGE_EXTENSIONS, IMAGE_TYPES, validate_upload

logger = logging.getLogger(__name__)

ATTACHMENT_LINK_RE = re.compile(
    r"/api/v1/tasks/attachments/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/file"
)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
DATA_URL_RE = re.compile(r"^data:(image/[A-Za-z0-9.+-]+);base64,(.*)$", re.DOTALL)


def attachment_limits() -> tuple[int, int]:
    """(max. Anzahl, max. Bytes gesamt) aus den Systemeinstellungen."""
    try:
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        max_count = int(getattr(cfg, "ai_attachments_max_count", 10))
        max_mb = int(getattr(cfg, "ai_attachments_max_mb", 20) or 20)
    except Exception:
        max_count, max_mb = 10, 20
    return max(0, max_count), max(1, max_mb) * 1024 * 1024


def _is_image(att) -> bool:
    ctype = (att.content_type or "").lower()
    return ctype.startswith("image/") or Path(att.filename or "").suffix.lower() in IMAGE_EXTS


def _candidates(prompt: str, task=None, thread=None, ticket=None, project=None) -> List[Any]:
    """Anhänge in fester Reihenfolge: im Prompt verlinkt, Task, Thread, Ticket (ohne Dubletten)."""
    from django.db.models import Q

    from apps.tasks.models import TaskAttachment

    ordered: List[Any] = []
    seen: set = set()

    def add(items: Iterable[Any]) -> None:
        for att in items:
            if att.id not in seen:
                seen.add(att.id)
                ordered.append(att)

    # Der Task bestimmt den Projektkontext, ansonsten das Projekt, der Thread bzw. das Ticket.
    context = task or project or thread or ticket
    project_id = project.pk if context is project and project is not None else getattr(context, "project_id", None)
    if task is not None and task.thread_id and not project_id:
        project_id = task.thread.project_id
    threads = [t for t in (thread, getattr(task, "thread", None)) if t is not None and t.project_id == project_id]
    tickets = [ticket] if ticket is not None and ticket.project_id == project_id else []
    if task is not None:
        tickets += list(task.origin_tickets.filter(Q(project_id=project_id) | Q(project__isnull=True)))

    direct = Q()
    if task is not None:
        direct |= Q(task=task)
    if threads:
        direct |= Q(thread__in=threads)
    if tickets:
        direct |= Q(ticket__in=tickets)

    # Jeder gesetzte Besitzer muss zum Kontext passen, auch bei älteren Anhängen
    # mit mehreren Zuordnungen. Projektlose Objekte nur bei direkter Zuordnung.
    task_owner = Q(task=task) if task is not None else Q(pk__in=[])
    thread_owner = Q(thread__in=threads)
    ticket_owner = Q(ticket__in=tickets)
    if project_id is not None:
        task_owner |= Q(task__project_id=project_id)
        thread_owner |= Q(thread__project_id=project_id)
        ticket_owner |= Q(ticket__project_id=project_id)
    allowed = TaskAttachment.objects.filter(task_owner | thread_owner | ticket_owner).filter(
        Q(task__isnull=True) | task_owner,
        Q(thread__isnull=True) | thread_owner,
        Q(ticket__isnull=True) | ticket_owner,
    )

    linked_ids = list(dict.fromkeys(m.lower() for m in ATTACHMENT_LINK_RE.findall(prompt or "")))
    if linked_ids:
        by_id = {str(a.id): a for a in allowed.filter(id__in=linked_ids)}
        add(by_id[i] for i in linked_ids if i in by_id)
    if direct:
        add(allowed.filter(direct).order_by("created_at"))
    return ordered


def collect_ai_attachments(
    prompt: str = "",
    task=None,
    thread=None,
    ticket=None,
    extra: Optional[List[Dict[str, Any]]] = None,
    project=None,
) -> List[Dict[str, Any]]:
    """Liefert [{id, filename, content_type, data_b64}] für den /execute-Body. Nie eine Exception."""
    try:
        max_count, max_bytes = attachment_limits()
        if max_count <= 0:
            return []
        result: List[Dict[str, Any]] = []
        total = 0
        for item in extra or []:
            size = len(item.get("data_b64") or "") * 3 // 4
            if len(result) >= max_count or total + size > max_bytes:
                break
            result.append(item)
            total += size

        att_dir = Path(django_settings.DATA_DIR) / "attachments"
        for att in _candidates(prompt, task=task, thread=thread, ticket=ticket, project=project):
            if len(result) >= max_count:
                break
            if not _is_image(att):
                continue
            path = att_dir / Path(att.stored_name or "").name
            try:
                size = path.stat().st_size
                if not path.is_file() or total + size > max_bytes:
                    continue
                data = path.read_bytes()
            except OSError:
                logger.info("KI-Anhang %s fehlt auf der Platte – übersprungen.", att.id)
                continue
            total += len(data)
            result.append(
                {
                    "id": str(att.id),
                    "filename": att.filename or path.name,
                    "content_type": att.content_type or "application/octet-stream",
                    "data_b64": base64.b64encode(data).decode("ascii"),
                }
            )
        if task is not None and len(result) < max_count:
            from apps.ai_assistant.models_mockup import DesignMockup

            for mockup in DesignMockup.objects.filter(
                task=task,
                render_status=DesignMockup.RenderStatus.READY,
            ).order_by("-rendered_at", "-created_at"):
                if len(result) >= max_count or not mockup.png_bytes:
                    break
                raw_png = bytes(mockup.png_bytes)
                if total + len(raw_png) > max_bytes:
                    continue
                total += len(raw_png)
                safe_title = re.sub(r"[^A-Za-z0-9._-]+", "-", (mockup.title or "entwurf").strip()).strip("-")[:50] or "entwurf"
                result.append(
                    {
                        "id": f"mockup-{mockup.id}",
                        "filename": f"{safe_title}.png",
                        "content_type": "image/png",
                        "data_b64": base64.b64encode(raw_png).decode("ascii"),
                    }
                )
        return result
    except Exception as exc:  # Anhänge dürfen keinen KI-Lauf verhindern
        logger.warning("KI-Anhänge konnten nicht gesammelt werden: %s", exc)
        return []


def data_url_attachment(data_url: str, filename: str) -> Optional[Dict[str, Any]]:
    """Wandelt ein ``data:image/...;base64,`` (z. B. aus dem Hilfe-Chat) in einen Anhang um."""
    match = DATA_URL_RE.match(data_url or "")
    if not match:
        return None
    payload = match.group(2).strip()
    _, max_bytes = attachment_limits()
    if len(payload) > 4 * ((max_bytes + 2) // 3):
        return None
    try:
        raw = base64.b64decode(payload, validate=True)
        if len(raw) > max_bytes:
            return None
        ctype = validate_upload(raw, IMAGE_TYPES)
    except (binascii.Error, ValueError):
        return None
    return {"id": "", "filename": f"{filename}{IMAGE_EXTENSIONS[ctype]}", "content_type": ctype, "data_b64": payload}
