"""Wer handelt? Die eine Stelle für Verlauf, Protokoll, Zuordnung und Rechte (TW-796).

Maßgeblich ist allein, was ``KIKokonAuth`` an der Anfrage festgestellt hat: Proxy, Token oder Sitzung. Nur dort wird im
offenen Betrieb ohne Anmeldung auch der Komfort-Header ``X-KIKokon-User`` gelesen. Endpunkte lesen ihn nie selbst
(``config/tests_actor.py`` prüft das für das ganze Backend).

- ``actor_name`` für alles, was angezeigt oder gespeichert wird. Tokens sind erkennbar: ``anna (API-Token „CI“)``.
- ``actor_identity`` für Rechte, Zuordnung und Benachrichtigung: der reine Benutzername, bei Tokens der des Erstellers.
- ``is_same_person`` für das Vier-Augen-Prinzip: Eine Person und ihre Tokens gelten als dieselbe Person.
"""
from typing import Any

MAX_ACTOR_LENGTH = 150  # Länge der Namensfelder im Verlauf
MAX_TOKEN_NAME_LENGTH = 40
TOKEN_MARKER = " (API-Token"
# So viel vom Benutzernamen bleibt neben dem längsten Zusatz immer stehen.
_MIN_PERSON_LENGTH = MAX_ACTOR_LENGTH - len(f"{TOKEN_MARKER} „“)") - MAX_TOKEN_NAME_LENGTH


def actor_identity(request: Any) -> str:
    """Reiner Benutzername aus der Anmeldung; leer, wenn die Anfrage keine Anmeldung durchlaufen hat."""
    return str(getattr(request, "tw_username", "") or "").strip()[:MAX_ACTOR_LENGTH]


def actor_name(request: Any) -> str:
    """Name für Verlauf und Protokoll. Bei Tokens mit Zusatz und Namen des Tokens, nie mit dessen Wert."""
    identity = actor_identity(request)
    if not identity or getattr(request, "tw_authenticated", "") != "token":
        return identity
    token_name = " ".join(str(getattr(request, "tw_token_name", "") or "").split())[:MAX_TOKEN_NAME_LENGTH].strip()
    suffix = f"{TOKEN_MARKER} „{token_name}“)" if token_name and token_name != identity else f"{TOKEN_MARKER})"
    return identity[: MAX_ACTOR_LENGTH - len(suffix)] + suffix


def actor_role(request: Any) -> str:
    """Von der Anmeldung festgestellte Rolle in Großbuchstaben (leer = keine)."""
    return str(getattr(request, "tw_role", "") or "").strip().upper()


def person_name(stored: str) -> str:
    """Benutzername aus einem gespeicherten Namen, also ohne den Zusatz für Tokens."""
    return (stored or "").split(TOKEN_MARKER, 1)[0].strip()


def looks_like_token(name: str) -> bool:
    """Trägt der Name selbst die Kennzeichnung eines Tokens? Groß-/Kleinschreibung und das Leerzeichen davor zählen nicht."""
    return TOKEN_MARKER.strip().casefold() in (name or "").casefold()


def is_same_person(first: str, second: str) -> bool:
    """Vergleicht gespeicherte Namen im Zweifel weit: Sehr lange Namen können neben dem Zusatz gekürzt sein."""
    def key(name: str) -> str:
        return person_name(name)[:_MIN_PERSON_LENGTH].strip().casefold()

    return bool(key(first)) and key(first) == key(second)
