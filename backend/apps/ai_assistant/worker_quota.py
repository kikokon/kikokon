"""Gemeldetes Kontingent der KI-Konten je Worker und CLI (TW-745).

Gespeichert werden nur geprüfte Fenster, nie das Konto. Zeiten sind wie im Worker-Vertrag Unixzeiten in Sekunden.
"""
from datetime import datetime, timezone as datetime_timezone
from typing import Any

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from config.cli_adapters import CLI_ADAPTER_IDS, get_adapter

from .models_workers import Worker

MAX_WINDOWS = 8
MAX_WINDOW_MINUTES = 31 * 24 * 60
CLOCK_SLACK_SECONDS = 3600
FUTURE_SECONDS = 300


def _window(raw: object, now: int) -> dict[str, Any] | None:
    """Ein geprüftes Fenster. Fehlendes und Unplausibles gilt als nicht gemeldet."""
    if not isinstance(raw, dict) or raw.get("status") not in ("ok", "exhausted"):
        return None
    minutes, used = raw.get("window_minutes"), raw.get("used_percent")
    resets_at, reported_at = raw.get("resets_at"), raw.get("reported_at")
    if type(resets_at) is not int or type(reported_at) is not int:
        return None
    if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= MAX_WINDOW_MINUTES):
        return None
    if used is not None and (type(used) is not int or not 0 <= used <= 100):
        return None
    if not now - MAX_WINDOW_MINUTES * 60 <= reported_at <= now + FUTURE_SECONDS:
        return None
    if not 0 < resets_at - reported_at <= (minutes or MAX_WINDOW_MINUTES) * 60 + CLOCK_SLACK_SECONDS:
        return None
    return {"window_minutes": minutes, "status": raw["status"], "used_percent": used, "resets_at": resets_at,
            "reported_at": reported_at}


def clean(raw: object) -> dict[str, list[dict[str, Any]]]:
    """Feld `quota` einer Statusantwort; nur CLIs, zu denen der Worker etwas meldet."""
    now = int(timezone.now().timestamp())
    result = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("windows"), list):
            continue
        cli = item.get("cli")
        if isinstance(cli, str) and cli in CLI_ADAPTER_IDS:
            windows = (_window(window, now) for window in item["windows"][:MAX_WINDOWS])
            result[cli] = [window for window in windows if window]
    return result


def claude_without_subscription(status: dict[str, Any]) -> bool:
    """Sicher kein Abo: API-Schlüssel, Fremdanbieter oder keine Anmeldung. Eine offene Prüfung zählt nicht."""
    info = str(status.get("claude_auth_info") or "").lower()
    if not status.get("claude_installed"):
        return False
    if status.get("claude_authenticated") is True:
        return info.startswith(("api_key", "third_party"))
    return status.get("claude_authenticated") is False and info in ("", "none")


def _merge(known: list[dict[str, Any]], reported: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Je Fenster gilt die jüngste Meldung."""
    merged = {}
    for window in sorted([*known, *reported], key=lambda item: item["reported_at"]):
        merged[window["window_minutes"]] = window
    return sorted(merged.values(), key=lambda item: item["window_minutes"] or 0)


def _newest(windows: list[dict[str, Any]]) -> int:
    return max((window["reported_at"] for window in windows), default=0)


def store(worker_id: int, reports: dict[str, list[dict[str, Any]]], **match: Any) -> None:
    """Übernimmt den Stand der gemeldeten CLIs. Eine leere Liste löscht ihn, andere CLIs bleiben."""
    if not reports:
        return
    with transaction.atomic():
        # Erst schreiben: Das sperrt die Zeile (PostgreSQL) oder die Datenbank (SQLite), bevor der Stand gelesen wird.
        if not Worker.objects.filter(pk=worker_id, **match).update(quota=F("quota")):
            return
        worker = Worker.objects.only("quota").get(pk=worker_id)
        if reports.get("claude"):  # Claude Code nennt je Lauf oft nur ein Fenster.
            reports = {**reports, "claude": _merge(worker.quota.get("claude", []), reports["claude"])}
        if _newest(reports.get("codex", [])) < _newest(worker.quota.get("codex", [])) and reports.get("codex"):
            reports = {**reports, "codex": worker.quota["codex"]}  # verspätete Antwort
        merged = {cli: windows for cli, windows in {**worker.quota, **reports}.items() if windows}
        if merged != worker.quota:
            Worker.objects.filter(pk=worker_id).update(quota=merged)


def note_agy_run(worker_id: int | None, outcome: str, reset_at: datetime | None) -> None:
    """agy meldet kein Kontingent. Bekannt ist nur die erkannte Pause, bis ein Lauf wieder gelingt."""
    if worker_id is None:
        known = list(Worker.objects.values_list("pk", flat=True)[:2])
        if len(known) != 1:  # Bei mehreren Workern wäre die Zuordnung geraten.
            return
        worker_id = known[0]
    if outcome == "KONTINGENT" and reset_at:
        now = int(timezone.now().timestamp())
        window = _window({"status": "exhausted", "resets_at": int(reset_at.timestamp()), "reported_at": now}, now)
        store(worker_id, {"agy": [window] if window else []})
    elif outcome == "OK":
        store(worker_id, {"agy": []})


def rows(worker: Worker, cli: str = "", now: datetime | None = None) -> list[dict[str, Any]]:
    """Aktueller Stand für die Anzeige. Nach der Rücksetzzeit gilt ein Wert nicht mehr."""
    current = (now or timezone.now()).timestamp()
    result = []
    for name, windows in sorted((worker.quota or {}).items()):
        adapter = get_adapter(name)
        if adapter is None or (cli and name != cli):
            continue
        for window in windows:
            if window["resets_at"] > current:
                result.append({
                    **window, "cli": name, "label": adapter.label,
                    "resets_at": datetime.fromtimestamp(window["resets_at"], datetime_timezone.utc),
                    "reported_at": datetime.fromtimestamp(window["reported_at"], datetime_timezone.utc),
                })
    return result
