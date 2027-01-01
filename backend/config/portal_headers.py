"""Angemeldeter Benutzer aus den X-PVP-Kopfzeilen eines Portals, PVP2-R-Profil (TW-830).

Hier wird nur gelesen. Ob die Angaben vom Portal stammen, entscheidet ``config.auth`` mit Adresse und Geheimnis der Brücke.
"""
import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional

_REFERENCE = re.compile(r"&#(?:([0-9]{1,7})|[xX]([0-9a-fA-F]{1,6}));")
_PARTICIPANT = re.compile(r"[A-Za-z0-9:._-]{1,80}")
PARTICIPANT_HEADER = "X-Forwarded-Participant"  # dieselbe Angabe von einem Anmelde-Proxy mit OIDC
UNUSABLE = "\x00"  # Steuerzeichen: Jede spätere Prüfung weist es ab


@dataclass(frozen=True)
class PortalUser:
    username: str
    subject: str
    name: str
    email: str
    roles: str  # unverändert, Zeichenreferenzen löst erst config.portal_roles auf
    participant: str  # Herkunft, nur für das Log. Sie gibt und verhindert keinen Zugang.
    sent_twice: bool


def participant(raw: str) -> str:
    """Herkunft fürs Log, leer bei unerwarteten Zeichen."""
    return raw if _PARTICIPANT.fullmatch(raw) else ""


def is_citizen(username: str) -> bool:
    """Steht der Name für Bürgerinnen und Bürger statt für ein Verwaltungskonto? Im Zweifel weit, auch doppelt kodiert."""
    text = unicodedata.normalize("NFKC", html.unescape(html.unescape(username))).casefold()
    return "[citizen]" in "".join(text.split())


def _character(match: re.Match) -> str:
    code = int(match[1]) if match[1] else int(match[2], 16)
    return UNUSABLE if code == 0 or 0xD800 <= code <= 0xDFFF or code > 0x10FFFF else chr(code)


def read(header: Callable[[str], Optional[str]]) -> Optional[PortalUser]:
    """Liest die Kopfzeilen, None ohne Benutzer. Zeichenreferenzen werden genau einmal aufgelöst."""

    def raw(name: str) -> str:
        return header(name) or ""

    def text(name: str) -> str:
        return _REFERENCE.sub(_character, raw(name))

    user, subject, email, roles = "X-PVP-USERID", "X-PVP-GID", "X-PVP-MAIL", "X-PVP-ROLES"
    if not (raw(user) or raw(subject) or raw(roles)):
        return None
    given_name = text("X-PVP-GIVEN-NAME") or text("X-PVP-GIVENNAME")
    return PortalUser(
        username=text(user),
        subject=text(subject),
        name=f"{given_name} {text('X-PVP-PRINCIPAL-NAME')}".strip(),
        email=text(email),
        roles=raw(roles),
        participant=participant(raw("X-PVP-PARTICIPANT-ID")),
        # Doppelte Header kommen mit Komma verbunden an. Bei den Rollen erkennt das portal_roles.
        sent_twice=any("," in raw(name) for name in (user, subject, email)),
    )
