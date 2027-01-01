"""Vier-Augen-Prinzip der Peer-Review und seine einzige Ausnahme, der Einzelbetrieb (TW-796)."""
from django.db import transaction
from django.utils import timezone

from apps.collaboration.models import Comment
from apps.system_settings.models import SystemSettings
from config.actor import is_same_person

SOLO_HINT = "Wer allein arbeitet: Ein ADMIN kann unter Einstellungen → Allgemein den „Einzelbetrieb“ einschalten."
SOLO_NOTE = "Einzelbetrieb: Du hast auch die Architektur freigegeben. Deine Freigabe wird im Verlauf des Threads vermerkt."
HISTORY_AUTHOR = "KIKokon"


def solo_mode_enabled() -> bool:
    return SystemSettings.objects.filter(pk=1, solo_mode_enabled=True).exists()


def reviewed_by_same_person(thread) -> bool:
    return is_same_person(thread.arch_approved_by, thread.peer_reviewed_by)


def _record(thread, content: str) -> None:
    """Systemeintrag im Verlauf des Threads; niemand kann ihn ändern."""
    Comment.objects.create(
        thread=thread, author_name=HISTORY_AUTHOR, is_ai_agent=True, agent_name=HISTORY_AUTHOR, content=content,
    )


@transaction.atomic
def approve_architecture(thread, approver: str) -> None:
    """
    Erteilt die Architektur-Freigabe. Eine vorhandene Code-Freigabe verfällt (TW-821),
    sonst könnte nach einem Zurücksetzen der Phase eine Person beide Freigaben halten.
    """
    reviewer, reviewed_at = thread.peer_reviewed_by, thread.peer_reviewed_at
    thread.arch_approved_by = approver
    thread.arch_approved_at = timezone.now()
    thread.peer_reviewed_by = ""
    thread.peer_reviewed_at = None
    thread.phase = "PEER_REVIEW"
    thread.save(update_fields=[
        "arch_approved_by", "arch_approved_at", "peer_reviewed_by", "peer_reviewed_at", "phase", "updated_at",
    ])
    if reviewer:
        when = f" vom {timezone.localtime(reviewed_at):%d.%m.%Y %H:%M}" if reviewed_at else ""
        _record(thread, (
            f"Neue Architektur-Freigabe durch {approver}: Die Code-Freigabe von {reviewer}{when} "
            "ist verfallen und muss neu erteilt werden."
        ))


def record_solo_review(thread) -> None:
    """Vermerkt eine Freigabe, die nur der Einzelbetrieb erlaubt hat."""
    _record(thread, (
        f"Einzelbetrieb: {thread.peer_reviewed_by} hat die Peer-Review freigegeben, ohne zweite Person. "
        f"Die Architektur hat {thread.arch_approved_by} freigegeben."
    ))
