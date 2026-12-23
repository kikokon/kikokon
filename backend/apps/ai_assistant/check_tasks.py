"""
Prüfaufgaben: Tasks, die nur lesen und berichten (Task-Art `PRUEFUNG`).

Eine Prüfaufgabe läuft ohne Worktree und ändert nichts im Repository. Ihr Ergebnis steht im
KI-Lauf und als Kommentar am Task; der Task lässt sich ohne Pull-Request abschließen.
Vorher liefen solche Aufgaben wie Umsetzungen: mit Worktree, mit Überschneidungsprüfung und
mit einem Zweig ohne Änderungen, der sich nicht freigeben ließ.
"""
import logging

KIND_IMPLEMENTATION = "UMSETZUNG"
KIND_CHECK = "PRUEFUNG"
RESULT_AUTHOR = "KI-Prüfung"
MAX_RESULT_COMMENT_CHARS = 12000
INSTRUCTION_MARKER = "PRÜFAUFGABE (nur lesen)"
CHECK_TASK_INSTRUCTION = (
    f"{INSTRUCTION_MARKER}: Dieser Task ist eine Prüfaufgabe. Lies und untersuche, ändere aber nichts: "
    "keine Dateien schreiben, kein Commit, kein Push, keine Änderung an laufenden Systemen. "
    "Antworte mit einem Bericht: 1. Befund (was du geprüft hast und was du gefunden hast, mit Datei und Zeile), "
    "2. was du nicht prüfen konntest, 3. Empfehlung für die nächsten Schritte. "
    "Dein Bericht wird als Ergebnis am Task gespeichert und geht als Kontext an die Tasks, die auf ihn warten."
)

logger = logging.getLogger(__name__)


def is_check_task(task) -> bool:
    return task is not None and getattr(task, "task_kind", KIND_IMPLEMENTATION) == KIND_CHECK


def add_check_instruction(prompt: str) -> str:
    """Stellt die Vorgabe „nur lesen, Bericht liefern“ voran (idempotent)."""
    if INSTRUCTION_MARKER in (prompt or ""):
        return prompt
    return f"{CHECK_TASK_INSTRUCTION}\n\n{prompt}"


def save_check_result(task, run, output: str) -> bool:
    """Speichert das Ergebnis einer Prüfaufgabe als Kommentar am Task. Fehler hier kosten nie den Lauf."""
    text = (output or "").strip()
    if not is_check_task(task) or not text:
        return False
    try:
        from apps.collaboration.models import Comment

        if len(text) > MAX_RESULT_COMMENT_CHARS:
            text = text[: MAX_RESULT_COMMENT_CHARS - 1].rstrip() + "…\n\n_Gekürzt. Der ganze Bericht steht im KI-Lauf._"
        model = (getattr(run, "model_name", "") or "").strip()
        Comment.objects.create(
            task=task,
            author_name=RESULT_AUTHOR,
            is_ai_agent=True,
            agent_name=model[:50] or RESULT_AUTHOR,
            kind=Comment.KIND_PRECHECK,
            content=f"**Ergebnis der Prüfung**{f' ({model})' if model else ''}\n\n{text}",
        )
        return True
    except Exception as exc:
        logger.warning("Ergebnis der Prüfaufgabe %s nicht als Kommentar gespeichert: %s", getattr(task, "id", "?"), exc)
        return False
