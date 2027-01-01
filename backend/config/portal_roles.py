"""Rollen mit Zusatz in Klammern aus einem Anmeldeportal lesen, z. B. „ROLLE(OKZ=TEST-01)“ (TW-829).

Format nach dem PVP2-Attributprofil 2.1.3, Abschnitt 3.4.1. Zugang gibt nur, wofür eine Person berechtigt ist
(Zusatz an der Rolle), nie, aus welcher Organisation sie kommt. Was nicht eindeutig lesbar ist, gibt keine Rolle.
"""
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Mapping, Union

MAX_LENGTH = 32767
ANY = "*"
# Danach darf der Stern eines Musters stehen, z. B. „TEST-*“ (TW-849). Nur Zeichen, die Ebenen trennen. „_“ gehört oft zum Namen selbst.
SEPARATORS = ("-", ".", "/")
STAR_HINT = "Ein Stern steht nur allein (OKZ=*) oder am Ende nach „-“, „.“ oder „/“ (OKZ=TEST-*)."
_REFERENCE = re.compile(r"&#(?:([0-9]{1,7})|[xX]([0-9a-fA-F]{1,6}));")
_KEY = re.compile(r"[A-Za-z0-9_-]+")
_OPEN, _CLOSE, _COMMA, _SEMICOLON, _EQUALS = (("(", False), (")", False), (",", False), (";", False), ("=", False))


class UnreadableRoles(ValueError):
    """Der Text ist nicht eindeutig lesbar. Die Meldung nennt nie seinen Inhalt."""


@dataclass(frozen=True)
class PortalRole:
    name: str
    parameters: tuple[tuple[str, str], ...] = ()  # Schlüssel in Großbuchstaben, ein Schlüssel kann mehrfach vorkommen
    has_brackets: bool = False

    def values(self, key: str) -> set[str]:
        return {value for own_key, value in self.parameters if own_key == key}


def parse(raw: Union[str, Iterable[str]], comma_separates: bool = True) -> tuple[PortalRole, ...]:
    """Ohne ``comma_separates`` gilt nur das Semikolon. Ein Komma zwischen Rollen stammt dann von einem doppelten Header."""
    texts = [raw] if isinstance(raw, str) else list(raw)
    return tuple(role for text in texts for role in _parse_text(text, comma_separates))


def _parse_text(text: str, comma_separates: bool) -> list[PortalRole]:
    if len(text) > MAX_LENGTH:
        raise UnreadableRoles("zu lang")
    roles, entry, inside = [], [], False
    for symbol in [*_symbols(text), _SEMICOLON]:
        if not inside and symbol in (_COMMA, _SEMICOLON):
            if symbol == _COMMA and not comma_separates:
                raise UnreadableRoles("Komma zwischen Rollen")
            if _text(entry):
                roles.append(_role(entry))
            entry = []
            continue
        if symbol == _OPEN and inside:
            raise UnreadableRoles("Klammer in der Klammer")  # etwa zwei verbundene Kopfzeilen, deren erste nicht endet
        if symbol == _CLOSE and not inside:
            raise UnreadableRoles("Klammer ohne Anfang")
        inside = symbol == _OPEN or (inside and symbol != _CLOSE)
        entry.append(symbol)
    if inside:
        raise UnreadableRoles("Klammer ohne Ende")
    return roles


def _symbols(text: str) -> list[tuple[str, bool]]:
    """Zeichen mit der Angabe, ob sie nur Text sind. Maskierte Zeichen und Zeichenreferenzen trennen nie."""
    symbols, position = [], 0
    while position < len(text):
        char, literal, length = text[position], False, 1
        reference = _REFERENCE.match(text, position)
        if reference:
            code = int(reference[1]) if reference[1] else int(reference[2], 16)
            if code > 0x10FFFF:
                raise UnreadableRoles("unbekanntes Zeichen")
            char, literal, length = chr(code), True, len(reference[0])
        elif char == "\\":
            char, literal, length = text[position + 1:position + 2], True, 2
            if not char or char not in ",)\\":
                raise UnreadableRoles("falsch maskiertes Zeichen")
        if unicodedata.category(char)[0] == "C":
            raise UnreadableRoles("unzulässiges Zeichen")
        symbols.append((char, literal))
        position += length
    return symbols


def _text(symbols: list[tuple[str, bool]]) -> str:
    return "".join(char for char, _ in symbols).strip()


def _role(entry: list[tuple[str, bool]]) -> PortalRole:
    start = entry.index(_OPEN) if _OPEN in entry else len(entry)
    name, rest = _text(entry[:start]), entry[start + 1:]
    if not name:
        raise UnreadableRoles("Rolle ohne Namen")
    if start == len(entry):
        return PortalRole(name)
    end = rest.index(_CLOSE)
    if _text(rest[end + 1:]):
        raise UnreadableRoles("Text nach der Klammer")
    content = rest[:end]
    return PortalRole(name, tuple(_parameters(content)) if _text(content) else (), True)


def _parameters(content: list[tuple[str, bool]]) -> list[tuple[str, str]]:
    parts: list[list[tuple[str, bool]]] = [[]]
    for symbol in content:
        if symbol == _COMMA:
            parts.append([])
        else:
            parts[-1].append(symbol)
    parameters = []
    for part in parts:
        split = part.index(_EQUALS) if _EQUALS in part else 0
        key, value = _text(part[:split]), _text(part[split + 1:])
        if not _KEY.fullmatch(key) or not value:
            raise UnreadableRoles("Zusatz ohne Schlüssel oder Wert")
        parameters.append((key.upper(), value))
    return parameters


def parse_organisations(raw: Union[str, Iterable[str], None]) -> tuple[tuple[str, str], ...]:
    """Liest „OKZ=TEST-01,OKZ=TEST-02“ oder eine Liste.

    Wert „*“: jeder Wert dieses Schlüssels. „TEST-*“: jede Abteilung von „TEST“, nicht „TEST“ selbst. Jeder andere Stern ist
    unlesbar, auch ein als Zeichenreferenz geschriebener. Ein Wert mit „*“ aus dieser Funktion ist deshalb immer ein Muster.
    """
    text = raw if isinstance(raw, str) else ",".join(str(item) for item in raw or ())
    if not text.strip():
        return ()
    symbols = _symbols(text)
    if {_OPEN, _CLOSE, _SEMICOLON} & set(symbols):
        raise UnreadableRoles("nur das Komma trennt")  # Sonst zählte ein Tippfehler still als Teil des Werts
    organisations = tuple(_parameters(symbols))
    if (ANY, True) in symbols or not all(value == ANY or _is_clear(value) for _, value in organisations):
        raise UnreadableRoles("unklarer Stern")
    return organisations


def _has_star(value: str) -> bool:
    return ANY in unicodedata.normalize("NFKC", value)  # auch Sonderformen wie „＊“


def _is_clear(value: str) -> bool:
    """Ohne Stern oder ein Muster mit genauer Grenze: Name, ein Trennzeichen, Stern."""
    prefix = value[:-1]
    return not _has_star(value) or (
        value[-1] == ANY and not _has_star(prefix) and prefix.endswith(SEPARATORS) and prefix[-2:-1].isalnum()
    )


def covers(accepted: str, value: str) -> bool:
    """Trifft ein eingetragener Wert den Wert einer Rolle? Ein Stern in der Rolle ist nur Text, und kein Muster trifft ihn."""
    if not accepted.endswith(ANY):
        return accepted == value
    prefix = accepted[:-1]
    return value.startswith(prefix) and value[len(prefix):][:1].isalnum() and not _has_star(value)


def overlap(first: str, second: str) -> bool:
    """Haben zwei eingetragene Werte etwas gemeinsam? Anders als bei „covers“ kann jeder von beiden ein Muster sein."""
    if first.endswith(ANY) and second.endswith(ANY):
        return first.startswith(second[:-1]) or second.startswith(first[:-1])
    return covers(first, second) or covers(second, first)


def share_a_role(first: tuple[tuple[str, str], ...], second: tuple[tuple[str, str], ...]) -> bool:
    """Kann eine Rolle mit einem Wert je Schlüssel für beide Installationen gelten?"""
    (first_all, first_required), (second_all, second_required) = _accepted(first), _accepted(second)
    both = first_all.keys() & second_all.keys()
    return bool(both) and first_required.keys() | second_required.keys() <= both and all(
        any(overlap(one, other) for one in first_required[key] for other in second_required[key])
        for key in first_required.keys() & second_required.keys()
    )


def _accepted(organisations: tuple[tuple[str, str], ...]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Alle Schlüssel mit ihren Werten, dazu nur jene, die an der Rolle stehen müssen (ohne „*“)."""
    accepted: dict[str, set[str]] = {}
    for key, value in organisations:
        accepted.setdefault(key, set()).add(value)
    return accepted, {key: values for key, values in accepted.items() if ANY not in values}


def is_responsible(role: PortalRole, organisations: tuple[tuple[str, str], ...]) -> bool:
    """Gilt die Rolle für eine der Organisationen dieser Installation?

    Gleicher Schlüssel mehrfach heißt „oder“. Verschiedene Schlüssel müssen alle passen. Ein Schlüssel mit „*“ darf an der
    Rolle stehen, muss aber nicht. Jeder andere Schlüssel könnte die Rolle einschränken und gibt deshalb keine Rolle.
    """
    accepted, required = _accepted(organisations)
    keys = {key for key, _ in role.parameters}
    return bool(keys) and keys <= accepted.keys() and all(
        any(covers(own, value) for own in values for value in role.values(key)) for key, values in required.items()
    )


def split_short_form(text: str) -> list[tuple[str, str]]:
    """Trennt „ROLLE(OKZ=1,OKZ=2)=ADMIN,…“ in Paare. Zeichen in der Klammer trennen nicht."""
    entries, start, inside, position = [], 0, False, 0
    while position < len(text):
        char = text[position]
        if char == "\\":
            position += 1
        elif char in "()":
            inside = char == "("
        elif char == "," and not inside:
            entries.append(text[start:position])
            start = position + 1
        position += 1
    entries.append(text[start:])
    return [entry.rpartition("=")[::2] for entry in entries if entry.strip()]


@lru_cache(maxsize=256)
def parse_rule(text: str) -> PortalRole:
    """Linke Seite einer Zuordnung: „ROLLE“, „ROLLE(OKZ=TEST-01)“ oder „ROLLE()“ für die Rolle ohne Zusatz."""
    roles = parse(text)
    if len(roles) != 1:
        raise UnreadableRoles("genau eine Rolle erwartet")
    return roles[0]


def is_known_elsewhere(role: PortalRole, rules: Iterable[PortalRole], organisation_keys: set[str]) -> bool:
    """Passt die Rolle zu einer Regel, wenn man sie auf eine andere Organisation überträgt?

    Die Werte der Organisationsschlüssel gelten nur hier und zählen deshalb nicht, jeder andere Zusatz der Regel schon.
    „ROLLE()“ zählt nie: Ohne Zusatz ist keine Organisation belegt.
    """
    return any(
        rule.name.lower() == role.name.lower() and (rule.parameters or not rule.has_brackets)
        and all(role.values(key) & rule.values(key) for key in {key for key, _ in rule.parameters} - organisation_keys)
        for rule in rules
    )


def matching_roles(
    raw: Union[str, Iterable[str]], mapping: Mapping[str, str], organisations: tuple[tuple[str, str], ...],
    comma_separates: bool = True,
) -> set[str]:
    """Rollen in KIKokon, die der Text dieser Installation belegt."""
    result = set()
    rules = [(parse_rule(text), target) for text, target in mapping.items()]
    for role in parse(raw, comma_separates):
        responsible = is_responsible(role, organisations)
        for rule, target in rules:
            if rule.name.lower() != role.name.lower():
                continue
            if rule.has_brackets and not rule.parameters:
                fits = not role.parameters
            else:
                fits = responsible and all(
                    role.values(key) & rule.values(key) for key in {key for key, _ in rule.parameters}
                )
            if fits:
                result.add(target)
    return result
