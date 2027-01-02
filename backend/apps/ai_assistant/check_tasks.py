"""
Prüfaufgaben: Tasks, die nur lesen und berichten (Task-Art `PRUEFUNG`).

Eine Prüfaufgabe läuft in einem frischen, lesenden Checkout des Zielbranches (eigener Ordner je Lauf,
danach entfernt) und darf die in den Systemeinstellungen freigegebenen Prüfbefehle ausführen, ohne
versionierte Dateien zu ändern. Ihr Ergebnis steht im KI-Lauf und als Kommentar am Task; erzeugte
Berichte unter ignorierten Pfaden landen als Anhang/Kommentar am Task. Der Task lässt sich ohne
Pull-Request abschließen.
"""
import base64
import binascii
import logging
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.db import transaction

KIND_IMPLEMENTATION = "UMSETZUNG"
KIND_CHECK = "PRUEFUNG"
RESULT_AUTHOR = "KI-Prüfung"
MAX_RESULT_COMMENT_CHARS = 12000
INSTRUCTION_MARKER = "PRÜFAUFGABE (nur lesen)"
# Wie CHECK_REPORT_REL im Worker-Agenten. Der Pfad steht im Auftrag, weil das Schutzgeländer Abfragen wie printenv
# sperrt und jede Sperre als schwerer Zwischenfall den Automatiklauf anhält.
REPORT_DIR = ".kikokon/reports"
CHECK_TASK_INSTRUCTION = (
    f"{INSTRUCTION_MARKER}: Dieser Task ist eine Prüfaufgabe. Du arbeitest in einem frischen, lesenden "
    "Checkout des Zielbranches: Lies und untersuche Dateien im Repository und führe bei Bedarf die "
    "freigegebenen Prüfbefehle aus, ändere aber nichts an versionierten Dateien: keine Dateien schreiben, "
    "kein Commit, kein Push, keine Änderung an laufenden Systemen. "
    f"Erzeugte Prüfberichte gehören nur in den Ordner `{REPORT_DIR}/` dieses Checkouts, Berichte der UI-Prüfung nach "
    f"`{REPORT_DIR}/ui-audit/`. Beides ist für die Prüfbefehle bereits eingestellt: Frage keine Umgebungsvariablen ab "
    "(`env`, `printenv` und `echo $…` sind gesperrt). "
    "Wenn du die Prüfung nicht erfüllen kannst (z. B. fehlendes Werkzeug, gesperrter Befehl oder Fehler), "
    "beginne den Befund mit „Status: BLOCKED“ und nenne den konkreten Grund. "
    "Antworte mit einem Bericht: 1. Befund (was du geprüft hast und was du gefunden hast, mit Datei und Zeile), "
    "2. was du nicht prüfen konntest, 3. Empfehlung für die nächsten Schritte. "
    "Dein Bericht wird als Ergebnis am Task gespeichert und geht als Kontext an die Tasks, die auf ihn warten."
)

_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\r\n]+`")
_BLOCKED_STATUS_RE = re.compile(
    r"^\s*(?:[#>*_•-]+\s*)*(?:status|ergebnis|verdict|bewertung|befund)\s*[:–—-]\s*"
    r"(?:\*\*|__)?\s*(?:BLOCKED|BLOCKIERT|NICHT\s+PR[ÜU]FBAR|NICHT\s+AUSF[ÜU]HRBAR|UNVOLLST[ÄA]NDIG|ABGEBROCHEN)\b",
    re.IGNORECASE,
)
_BLOCKED_HEAD_RE = re.compile(
    r"^\s*(?:[#>*_•-]+\s*)*\[?\s*(?:BLOCKED|BLOCKIERT|NICHT\s+PR[ÜU]FBAR|NICHT\s+AUSF[ÜU]HRBAR)\s*\]?"
    r"(?:\*\*|__)?(?:\s*[:–—-]|\s*$)",
    re.IGNORECASE,
)
_BLOCKED_PROSE_RE = re.compile(
    r"(?:(?:aufgabe|pr[üu]fung|abnahme)\s+konnte\s+nicht\s+(?:erf[üu]llt|durchgef[üu]hrt|ausgef[üu]hrt|abgeschlossen)\s+werden"
    r"|pr[üu]fung\s+(?:ist|war)\s+(?:blockiert|nicht\s+m[öo]glich|nicht\s+ausf[üu]hrbar|nicht\s+pr[üu]fbar))",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)


def _add_comment(task, model: str, content: str) -> None:
    from apps.collaboration.models import Comment

    with transaction.atomic():
        Comment.objects.create(
            task=task,
            author_name=RESULT_AUTHOR,
            is_ai_agent=True,
            agent_name=model or RESULT_AUTHOR,
            kind=Comment.KIND_PRECHECK,
            content=content,
        )


def _raise_storage_error(exc: Exception) -> None:
    """Bei einer gesperrten Datenbank speichert der Aufrufer das ganze Ergebnis noch einmal."""
    from .worker_queue import is_storage_error

    if is_storage_error(exc):
        raise exc


def is_check_task(task) -> bool:
    return task is not None and getattr(task, "task_kind", KIND_IMPLEMENTATION) == KIND_CHECK


# Dateipfad mit Ordner und Endung, z. B. docs/ABNAHME.md; reine Quellenangaben ohne Schreibverb zählen nicht
_REPO_FILE_RE = re.compile(r"(?<![\w/:.])(?:[\w.-]+/)+[\w.-]+\.[A-Za-z]{1,6}\b")
_WRITE_VERB_RE = re.compile(
    r"\b(?:(?:nach|ein)(?:zu)?tragen|(?:nach|ein)getragen|(?:er|fort|um)?schreiben|erg[äa]nzen|erg[äa]nzt|aktualisier(?:en|t)|"
    r"anpassen|angepasst|[äa]ndern|dokumentier(?:en|t)|festhalten|festgehalten|anlegen)\b",
    re.IGNORECASE,
)


def repo_change_hint(task) -> str:
    """Hinweis, wenn eine Prüfaufgabe laut Beschreibung eine Repo-Datei ändern soll; sie kann das nicht. Sonst ""."""
    if not is_check_task(task):
        return ""
    for sentence in re.split(r"\n|(?<=[.;!?])\s+", getattr(task, "description", "") or ""):
        path = _REPO_FILE_RE.search(sentence)
        if path and _WRITE_VERB_RE.search(sentence[:path.start()] + " " + sentence[path.end():]):
            return (
                f"Die Beschreibung verlangt offenbar eine Änderung an {path.group(0)}. Eine Prüfaufgabe liefert nur einen "
                "Bericht am Task und ändert keine Datei. Soll das Ergebnis ins Repository, stelle die Task-Art auf Umsetzung."
            )
    return ""


def add_check_instruction(prompt: str) -> str:
    """Stellt die Vorgabe „nur lesen, Bericht liefern“ voran (idempotent)."""
    if INSTRUCTION_MARKER in (prompt or ""):
        return prompt
    return f"{CHECK_TASK_INSTRUCTION}\n\n{prompt}"


def detect_blocked_check_report(output: str) -> Optional[str]:
    """Erkennt, wenn der Bericht einer Prüfaufgabe meldet, dass er die Aufgabe nicht erfüllen konnte (z. B. BLOCKED)."""
    cleaned = _CODE_FENCE_RE.sub("", output or "")
    cleaned = _INLINE_CODE_RE.sub("", cleaned)
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _BLOCKED_STATUS_RE.search(line) or _BLOCKED_HEAD_RE.search(line) or _BLOCKED_PROSE_RE.search(line):
            plain = re.sub(r"[*_#`]+", "", line).strip()
            return " ".join(plain.split())[:300]
    return None


def save_check_result(task, run, output: str, commit: str = "") -> bool:
    """Speichert das Ergebnis einer Prüfaufgabe als Kommentar am Task. Fehler hier kosten nie den Lauf."""
    text = (output or "").strip()
    if not is_check_task(task) or not text:
        return False
    try:
        if len(text) > MAX_RESULT_COMMENT_CHARS:
            text = text[: MAX_RESULT_COMMENT_CHARS - 1].rstrip() + "…\n\n_Gekürzt. Der ganze Bericht steht im KI-Lauf._"
        if commit:
            text = f"Geprüfter Commit: `{commit}`\n\n{text}"
        model = (getattr(run, "model_name", "") or "").strip()
        _add_comment(task, model, f"**Ergebnis der Prüfung**{f' ({model})' if model else ''}\n\n{text}")
        return True
    except Exception as exc:
        _raise_storage_error(exc)
        logger.warning("Ergebnis der Prüfaufgabe %s nicht als Kommentar gespeichert: %s", getattr(task, "id", "?"), exc)
        return False


def prepare_check_reports(task, run, reports: List[Dict[str, Any]]) -> Dict[str, List[Any]]:
    """Legt die Dateien erzeugter Prüfberichte ab. Ein weiterer Versuch für denselben Lauf ersetzt sie."""
    prepared: Dict[str, List[Any]] = {"attachments": [], "texts": []}
    if not is_check_task(task) or not isinstance(reports, list) or not reports:
        return prepared
    from django.conf import settings as django_settings
    from apps.tasks.models import TaskAttachment
    from config.upload_validation import IMAGE_EXTENSIONS, IMAGE_TYPES, UploadValidationError, validate_upload

    att_dir = Path(django_settings.DATA_DIR) / "attachments"

    for index, item in enumerate(reports):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        kind = str(item.get("kind") or "").strip().lower()
        if not name:
            continue
        if kind == "text":
            content = str(item.get("content") or "").strip()
            if len(content) > MAX_RESULT_COMMENT_CHARS:
                content = content[: MAX_RESULT_COMMENT_CHARS - 1].rstrip() + "…\n\n_Bericht gekürzt._"
            if content:
                prepared["texts"].append((name, content))
        if kind == "image" and item.get("data_b64"):
            try:
                raw = base64.b64decode(str(item["data_b64"]), validate=True)
                if not raw or len(raw) > 10 * 1024 * 1024:
                    continue
                ctype = validate_upload(raw, IMAGE_TYPES)
                ext = IMAGE_EXTENSIONS[ctype]
                fname = Path(name).name[:255] or f"bericht{ext}"
                att = TaskAttachment(
                    id=uuid.uuid5(run.pk, f"{index}:{name}"),
                    task=task, filename=fname, content_type=ctype, stored_name="", size_bytes=len(raw),
                )
                att_dir.mkdir(parents=True, exist_ok=True)
                stored_name = f"{att.id}{ext}"
                (att_dir / stored_name).write_bytes(raw)
                att.stored_name = stored_name
                prepared["attachments"].append((name, att))
            except (binascii.Error, ValueError, OSError, UploadValidationError) as exc:
                logger.warning("Prüf-Anhang %s nicht gespeichert: %s", name, exc)

    return prepared


def save_check_reports(task, run, prepared: Dict[str, List[Any]]) -> Dict[str, int]:
    """Speichert erzeugte Prüfberichte unter ignorierten Pfaden als Anhang bzw. Kommentar am Task (TW-558)."""
    saved = {"attachments": 0, "comments": 0}
    model = (getattr(run, "model_name", "") or "").strip()
    att_links: List[str] = []
    for name, att in prepared["attachments"]:
        att.save()
        saved["attachments"] += 1
        att_links.append(f"- [{name}](/api/v1/tasks/attachments/{att.id}/file)")

    for name, content in prepared["texts"]:
        try:
            body = f"**Erzeugter Prüfbericht: `{name}`**\n\n{content}"
            if att_links and saved["comments"] == 0:
                body += "\n\n**Anhänge**\n" + "\n".join(att_links)
            _add_comment(task, model, body)
            saved["comments"] += 1
        except Exception as exc:
            _raise_storage_error(exc)
            logger.warning("Prüfbericht %s nicht als Kommentar gespeichert: %s", name, exc)

    return saved
