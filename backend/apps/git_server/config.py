"""Auswahl des Git-Servers (GIT_SERVER). Fehler sperren nur die Git-Funktionen, nie den Start."""
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings

FORGEJO = "forgejo"
GITHUB = "github"
FORGEJO_TOKEN_MISSING = "FORGEJO_API_TOKEN ist im Backend nicht konfiguriert."
# Entfällt mit TW-672. Bis dahin fehlt der Prüfstatus: Ein Lauf bliebe nach dem Pull-Request hängen.
GITHUB_LIMITED = "Mit GitHub lassen sich bisher nur Repos verbinden und Issues abgleichen."


@dataclass(frozen=True)
class GitServerConfig:
    server: str
    error: str = ""
    # Ohne ausdrückliche Auswahl gilt Forgejo wie vor der Einführung von GIT_SERVER.
    explicit: bool = True

    @property
    def token_missing(self) -> bool:
        return self.error == FORGEJO_TOKEN_MISSING

    @property
    def blocking_error(self) -> str:
        """Grund, der Git-Funktionen schon vor dem ersten Schritt sperrt. Ohne GIT_SERVER bleibt es wie bisher."""
        if not self.explicit:
            return ""
        return self.error or (GITHUB_LIMITED if self.server == GITHUB else "")


def _missing(name: str) -> bool:
    return not str(getattr(settings, name, "") or "").strip()


def _is_https_base(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
        return bool(
            parts.scheme == "https" and parts.hostname and parts.port != 0 and "@" not in parts.netloc
            and not re.search(r"[\s\\?#]", url.strip())
        )
    except ValueError:
        return False


def _error_for(server: str) -> str:
    """Grund auf Deutsch, ohne den eingestellten Wert (er könnte versehentlich ein Token sein)."""
    if server == FORGEJO:
        if _missing("FORGEJO_API_TOKEN"):
            return FORGEJO_TOKEN_MISSING
        if _missing("FORGEJO_BASE_URL"):
            return "FORGEJO_BASE_URL ist nicht konfiguriert."
        return ""
    if server == GITHUB:
        for name in ("GITHUB_API_BASE_URL", "GITHUB_API_TOKEN"):
            if _missing(name):
                return f"GIT_SERVER ist github, aber {name} ist nicht konfiguriert."
        if not _is_https_base(settings.GITHUB_API_BASE_URL):
            return "GIT_SERVER ist github, aber GITHUB_API_BASE_URL ist keine gültige https-Adresse."
        return ""
    return "GIT_SERVER hat einen unbekannten Wert. Erlaubt sind forgejo und github."


def git_server_config() -> GitServerConfig:
    raw = str(getattr(settings, "GIT_SERVER", "") or "").strip().lower()
    server = raw or FORGEJO
    return GitServerConfig(server=server if server in (FORGEJO, GITHUB) else "", error=_error_for(server), explicit=bool(raw))


def configured_values() -> list[dict]:
    """Welche Werte zum gewählten Server gesetzt sind, nie die Werte selbst."""
    names = {
        FORGEJO: ("FORGEJO_BASE_URL", "FORGEJO_API_TOKEN", "WEBHOOK_SECRET"),
        GITHUB: ("GITHUB_API_BASE_URL", "GITHUB_API_TOKEN", "WEBHOOK_SECRET"),
    }.get(git_server_config().server, ())
    return [{"name": name, "is_set": not _missing(name)} for name in names]


def connect_repo_error(git_url: str | None, current: str | None = "") -> str:
    """Grund, warum ein neues oder geändertes Repo nicht verbunden werden kann, sonst leer.

    Ohne ausdrückliches GIT_SERVER bleibt es wie bisher: Ein Repo lässt sich auch eintragen,
    bevor Forgejo eingerichtet ist.
    """
    wanted = (git_url or "").strip()
    if not wanted or wanted == (current or "").strip():
        return ""
    config = git_server_config()
    if not config.explicit or config.error:
        return config.error if config.explicit else ""
    from . import GitServerError, git_server

    try:
        git_server().check_repo(wanted)
    except GitServerError as exc:
        return str(exc)
    return ""
