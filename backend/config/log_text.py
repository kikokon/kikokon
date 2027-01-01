"""TW-876: Fremde Texte sicher ins Log schreiben."""
from threading import Lock
from time import monotonic

from django.conf import settings

_client_window = [0.0, 0]  # Beginn und Anzahl, je Prozess
_client_lock = Lock()


def one_line(text, limit: int) -> str:
    """Ohne Zeilenumbrüche und Steuerzeichen, sonst ließen sich Logzeilen fälschen."""
    return " ".join("".join(char if char.isprintable() else " " for char in str(text or "")).split())[:limit]


def count_client_message() -> int:
    """Wie viele Meldungen über der Grenze je Minute liegen. 0 oder weniger: noch Platz."""
    with _client_lock:
        now = monotonic()
        if now - _client_window[0] >= 60:
            _client_window[:] = [now, 0]
        _client_window[1] += 1
        return _client_window[1] - settings.KIKOKON_CLIENT_LOG_PER_MINUTE
