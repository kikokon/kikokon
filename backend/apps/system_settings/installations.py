"""Weitere Installationen, zu denen eine angemeldete Person wechseln kann (TW-831).

Jede Organisation hat ihre eigene Installation und Datenbank. Hier steht nur, wohin ein Wechsel führt. Ob jemand dort hinein darf,
prüft die andere Installation selbst.
"""
import ipaddress
import re
from typing import Iterable
from urllib.parse import urlsplit

from config import portal_roles
from config.profiles import is_safe_address

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")


def clean(entries: list[dict]) -> list[dict]:
    """Prüft die Liste vor dem Speichern. ValueError nennt den Eintrag und was zu tun ist."""
    result, addresses = [], set()
    for number, entry in enumerate(entries, 1):
        name, organisations, url = (str(entry.get(key) or "").strip() for key in ("name", "organisations", "url"))
        problem = _problem(name, organisations, url)
        if problem:
            raise ValueError(f"Weitere Installation {f'„{name}“' if name.isprintable() and name else number}: {problem}")
        parts = urlsplit(url)
        address = (parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"))
        if address in addresses:
            raise ValueError(
                f"Weitere Installation „{name}“: Diese Adresse steht schon in der Liste. Gilt eine Installation für mehrere "
                "Organisationen, trage sie in einem Eintrag ein, z. B. OKZ=TEST-02,OKZ=TEST-03."
            )
        addresses.add(address)
        result.append({"organisations": organisations, "name": name, "url": url})
    return result


def _problem(name: str, organisations: str, url: str) -> str:
    """Was an einem Eintrag nicht stimmt, sonst leer. Gilt beim Speichern und noch einmal bei jedem Lesen."""
    if not name or not name.isprintable():
        return "Bitte einen Anzeigenamen in einer Zeile eintragen."
    if not _fixed(_parse(organisations)):
        return f"Der Zusatz an der Rolle ist nicht lesbar. Richtig ist z. B. OKZ=TEST-02. {portal_roles.STAR_HINT}"
    if not is_safe_address(url) or "?" in url or "#" in url:
        return (
            "Die Adresse muss mit https:// beginnen (http:// nur für localhost) und darf keine Zugangsdaten, "
            "Umlaute, Leerzeichen, „?“ oder „#“ enthalten."
        )
    if not _is_host(urlsplit(url).hostname):
        return (
            "Der Rechnername in der Adresse ist ungültig. Erlaubt sind Buchstaben ohne Umlaute, Ziffern, Bindestrich und Punkt, "
            "z. B. nord.example.org, oder eine gültige IP-Adresse."
        )
    return ""


def _is_host(host: str) -> bool:
    """Strenger als der URL-Parser von Python, damit der Browser jede gespeicherte Adresse lesen kann."""
    labels = host.split(".")
    if ":" not in host and not _NUMBER.fullmatch(labels[-1]):
        return len(host) <= 253 and all(_LABEL.fullmatch(label) for label in labels)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return "%" not in host


def entitled(
    entries, roles: Iterable[portal_roles.PortalRole], rules: Iterable[portal_roles.PortalRole],
    own: tuple[tuple[str, str], ...],
) -> list[dict]:
    """Name und Adresse der Installationen, für die eine der Rollen gilt. Unbrauchbare Einträge fallen weg."""
    result = []
    for entry in entries if isinstance(entries, list) else []:
        values = [entry.get(key) for key in ("name", "organisations", "url")] if isinstance(entry, dict) else [None]
        if not all(isinstance(value, str) for value in values) or _problem(*values):
            continue
        name, organisations, url = values
        organisations = _parse(organisations)
        fixed = _fixed(organisations)
        # Gilt der Eintrag für die eigene Organisation, meint er diese Installation oder teilt sich mit ihr die Daten. Bei
        # Mustern genügt eine Überschneidung: Zwischen Abteilungen derselben Organisation gibt es keine Auswahl.
        if portal_roles.share_a_role(organisations, own):
            continue
        keys = {key for key, _ in fixed}
        if any(
            portal_roles.is_responsible(role, organisations) and portal_roles.is_known_elsewhere(role, rules, keys)
            for role in roles
        ):
            result.append({"name": name, "url": url})
    return result


def own_name(stored: str, own: tuple[tuple[str, str], ...]) -> str:
    """Eingetragener Name, sonst die Werte des ersten Schlüssels aus KIKOKON_PROXY_ORGANISATIONS, bei „TEST-*“ also „TEST“."""
    values = (value[:-2] if value.endswith(portal_roles.ANY) else value for key, value in _fixed(own) if key == own[0][0])
    return stored or ", ".join(dict.fromkeys(values))


def _parse(text: str) -> tuple[tuple[str, str], ...]:
    try:
        return portal_roles.parse_organisations(text)
    except portal_roles.UnreadableRoles:
        return ()


def _fixed(organisations: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    return tuple((key, value) for key, value in organisations if value != portal_roles.ANY)
