"""Profil „organisation“: Worker nur mit API-Schlüssel oder Gateway (TW-820).

Die Zugangsart ergibt sich aus den vorhandenen Feldern der Statusantwort. Was sich daraus nicht sicher ablesen
lässt, gilt als unbekannt und startet keinen KI-Lauf.
"""
from config.profiles import active_profile

SUBSCRIPTION = "SUBSCRIPTION"
UNKNOWN = "UNKNOWN"

# Ein abgeschalteter oder schlafender Worker wird nicht erneut abgefragt. Ihn dafür zu starten, schaltete ihn
# regelmäßig ein und wieder aus. Deshalb setzt erst „Speichern“ das gespeicherte Ergebnis zurück.
SAVE_HINT = " Nach der Umstellung den Worker in der Worker-Verwaltung speichern."

REFUSALS = {
    SUBSCRIPTION: (
        "Im Profil „organisation“ nicht zugelassen: Auf dem Worker ist ein Abo oder Konto angemeldet. "
        "Bitte die Anmeldung entfernen und einen API-Schlüssel oder ein Gateway nutzen." + SAVE_HINT
    ),
    UNKNOWN: (
        "Im Profil „organisation“ nicht zugelassen: Die Zugangsart des Workers ist nicht feststellbar. "
        "Bitte Token und Stand des Workers prüfen und einen API-Schlüssel oder ein Gateway nutzen." + SAVE_HINT
    ),
}


def access_state(status: dict) -> str:
    """"" nur, wenn die Antwort jede Abo-Anmeldung ausschließt."""
    if status.get("claude_authenticated") is True or status.get("gemini_authenticated") is True:
        return SUBSCRIPTION
    # Diese Programme melden keine Art der Anmeldung.
    if any(status.get(key) is not False for key in (
        "claude_authenticated", "codex_installed", "agy_installed", "gemini_installed",
    )):
        return UNKNOWN
    # Ein Text ohne Anmeldung heißt beim Python-Agenten: Abfrage läuft noch oder ist fehlgeschlagen.
    if status.get("claude_installed") and status.get("claude_auth_info"):
        return UNKNOWN
    return ""


def enforced() -> bool:
    return active_profile() == "organisation"


def refusal(state: str) -> str:
    """Grund der Ablehnung, außerhalb des Profils „organisation“ immer leer."""
    return REFUSALS.get(state, "") if enforced() else ""


def refusal_before_preparation(client, *, wake: bool) -> str:
    """Grund der Ablehnung am aktuellen Status, bevor ein Worktree entsteht.

    Ein bereits abgelehnter Worker wird dafür nicht geweckt. Antwortet ein ungeprüfter nicht, bleibt das Ergebnis
    leer, und der Aufruf meldet den Ausfall wie bisher.
    """
    if not enforced():
        return ""
    status = client.get_status()
    if not client.is_agent_reachable(status):
        if client.worker and client.worker.access_refusal:
            return client.worker.access_refusal
        if not wake:
            return ""
        status = client.ensure_awake().get("status") or {}
        if not client.is_agent_reachable(status):
            return ""
    return refusal(access_state(status))
