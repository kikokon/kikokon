"""TW-571: Einzige Liste der CLI-Adapter für Worker-Profile.

Backend (Profilprüfung, Läufe, Erwähnungen, Überschneidungsanalyse) und Oberfläche
(``GET /api/v1/ai/worker/adapters``) lesen nur diese Liste. Ein neuer Agent wird hier ergänzt.

``required_capability``: Fähigkeit, die der Worker im Status (``capabilities``) melden muss,
bevor ein Lauf mit diesem Adapter startet. Leer = jeder Worker-Agent kann den Adapter.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class CliAdapter:
    value: str
    label: str  # Auswahl im Worker-Profil
    run_label: str  # Anzeige an Läufen, Kommentaren und Prüfberichten
    mention: str  # Standard-Erwähnung (@…), wenn das Profil keine eigene hat
    icon: str
    required_capability: str = ""
    reasoning_effort: bool = False  # Feld „Denkaufwand“ im Profil


CLI_ADAPTERS: tuple[CliAdapter, ...] = (
    CliAdapter("agy", "Google Antigravity CLI", "Google Antigravity CLI (Worker)", "antigravity", "pi pi-bolt"),
    CliAdapter("claude", "Claude Code CLI", "Claude Code (Worker, Pro-Abo)", "claude", "pi pi-microchip-ai"),
    CliAdapter("gemini", "Gemini CLI", "Google Gemini CLI (Worker, OAuth)", "gemini", "pi pi-sparkles"),
    CliAdapter("codex", "Codex CLI", "Codex CLI (Worker, ChatGPT-Abo)", "codex", "pi pi-code", reasoning_effort=True),
    CliAdapter("opencode", "OpenCode CLI", "OpenCode CLI (Worker)", "opencode", "pi pi-code", required_capability="opencode"),
)

CLI_ADAPTER_IDS: tuple[str, ...] = tuple(a.value for a in CLI_ADAPTERS)
# Weitere Namen derselben Adapter (Erwähnung/Wunsch-CLI) -> Adapter
CLI_ADAPTER_ALIASES: dict[str, str] = {"antigravity": "agy"}
# Adapter, die ohne gespeicherte Profile (frische Installation) direkt gehen
BUILTIN_DEFAULT_ADAPTERS: tuple[str, ...] = CLI_ADAPTER_IDS[:3]
# Gültige Adapter eines Worker-Profils (CLI + Gateway)
WORKER_PROFILE_ADAPTERS: frozenset[str] = frozenset(CLI_ADAPTER_IDS) | {"litellm"}

_BY_ID = {a.value: a for a in CLI_ADAPTERS}


def normalize_adapter(name: Any) -> str:
    key = str(name or "").strip().lower()
    return CLI_ADAPTER_ALIASES.get(key, key)


def get_adapter(name: Any) -> CliAdapter | None:
    return _BY_ID.get(normalize_adapter(name))


def is_cli_adapter(name: Any) -> bool:
    return get_adapter(name) is not None


def cli_names_with_aliases() -> set[str]:
    """Alle Namen, unter denen eine CLI angesprochen werden kann (Adapter + Aliase)."""
    return set(CLI_ADAPTER_IDS) | set(CLI_ADAPTER_ALIASES)


def run_label(name: Any, fallback: str = "") -> str:
    adapter = get_adapter(name)
    return adapter.run_label if adapter else (fallback or str(name or ""))


def installed_key(name: Any) -> str:
    """Feld im Worker-Status, das meldet, ob die CLI installiert ist (z. B. ``opencode_installed``)."""
    adapter = get_adapter(name)
    return f"{adapter.value}_installed" if adapter else ""


def installed_agents(status: dict[str, Any]) -> dict[str, bool]:
    """Je Adapter, ob der Worker ihn als installiert meldet. Was er nicht nennt, fehlt hier und gilt als unbekannt."""
    reported = {adapter.value: status.get(f"{adapter.value}_installed") for adapter in CLI_ADAPTERS}
    return {name: value for name, value in reported.items() if isinstance(value, bool)}


def missing_capability_error(name: Any, capabilities: Any) -> str | None:
    """Verständliche Meldung, wenn der Worker die nötige Fähigkeit des Adapters nicht meldet."""
    adapter = get_adapter(name)
    if adapter is None or not adapter.required_capability:
        return None
    if adapter.required_capability in (capabilities or []):
        return None
    return (
        f"Der Worker meldet die Fähigkeit „{adapter.required_capability}“ nicht – {adapter.label} ist dort "
        f"nicht installiert oder nicht startbar. Der Lauf wurde nicht gestartet. Bitte {adapter.label} auf dem "
        "Worker einrichten oder ein anderes Worker-Profil wählen."
    )


def adapter_options() -> list[dict[str, Any]]:
    """Auswahlliste für die Oberfläche."""
    return [asdict(a) for a in CLI_ADAPTERS]
