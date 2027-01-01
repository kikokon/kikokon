"""Prüfungen für APEX-Stage-Angaben (TW-177).

Die Werte landen später in SQLcl-Aufrufen auf dem Worker. Deshalb nur einfache Bezeichner
zulassen – keine Leerzeichen, Anführungszeichen, Semikolons oder Pfad-Sprünge.
"""
import io
import re
import zipfile
from pathlib import PurePosixPath

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")
_TNS_ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,99}$")
# Verbindung ohne Wallet (z. B. lokale Oracle Free): EZConnect host:port/service
_EZCONNECT = re.compile(r"^(?://)?[A-Za-z0-9][A-Za-z0-9.\-]{0,62}:[0-9]{1,5}/[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}$")
_SOURCE_PART = re.compile(r"^[A-Za-z0-9_.\-]+$")
_ALIAS_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_.\-]*)\s*=", re.MULTILINE)

WALLET_MAX_BYTES = 1024 * 1024
WALLET_MAX_ENTRIES = 50
WALLET_REQUIRED = ("tnsnames.ora",)


def validate_apex_identifier(value: str) -> str:
    value = (value or "").strip()
    if value and not _IDENTIFIER.match(value):
        raise ValueError("Nur Buchstaben, Ziffern und _ $ # erlaubt (beginnend mit einem Buchstaben).")
    return value


def is_ezconnect(value: str) -> bool:
    """True für eine Verbindung ohne Wallet im Format host:port/service (z. B. 127.0.0.1:1522/FREEPDB1)."""
    value = (value or "").strip()
    if not _EZCONNECT.match(value):
        return False
    port = int(value.lstrip("/").split(":", 1)[1].split("/", 1)[0])
    return 0 < port < 65536


def validate_tns_alias(value: str) -> str:
    value = (value or "").strip()
    if value and not (_TNS_ALIAS.match(value) or is_ezconnect(value)):
        raise ValueError("TNS-Alias (z. B. apextest_low) oder ohne Wallet host:port/service (z. B. 127.0.0.1:1522/FREEPDB1).")
    return value


def validate_source_dir(value: str) -> str:
    value = (value or "").strip()
    absolute = value.startswith("/")
    value = value.rstrip("/") or "apex"
    parts = PurePosixPath(value).parts
    if absolute or "\\" in value or not parts or any(p in ("..", ".") or not _SOURCE_PART.match(p) for p in parts):
        raise ValueError("APEXlang-Ordner: relativer Pfad im Repo ohne '..' (z. B. apex).")
    return value


def inspect_wallet(data: bytes) -> list:
    """Prüft ein Wallet-ZIP und liefert die TNS-Aliase aus tnsnames.ora. Wirft ValueError mit Klartext."""
    if not data:
        raise ValueError("Die Wallet-Datei ist leer.")
    if len(data) > WALLET_MAX_BYTES:
        raise ValueError("Die Wallet-Datei ist zu groß (höchstens 1 MB). Bitte das ZIP aus der Oracle Cloud nehmen.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Die Wallet-Datei ist kein gültiges ZIP (Wallet_<name>.zip aus der Oracle Cloud).") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > WALLET_MAX_ENTRIES:
            raise ValueError("Das Wallet-ZIP enthält ungewöhnlich viele Dateien.")
        names = {}
        for info in infos:
            name = info.filename
            if name.startswith("/") or "\\" in name or ".." in PurePosixPath(name).parts:
                raise ValueError("Das Wallet-ZIP enthält ungültige Pfade.")
            if info.file_size > WALLET_MAX_BYTES:
                raise ValueError("Das Wallet-ZIP enthält eine zu große Datei.")
            names[PurePosixPath(name).name.lower()] = info
        missing = [n for n in WALLET_REQUIRED if n not in names]
        if missing:
            raise ValueError("Im Wallet-ZIP fehlt tnsnames.ora – ist das wirklich das Instance Wallet?")
        tns = archive.read(names["tnsnames.ora"]).decode("utf-8", errors="replace")
    aliases = []
    for alias in _ALIAS_LINE.findall(tns):
        if alias.lower() not in (a.lower() for a in aliases):
            aliases.append(alias.lower())
    return aliases[:30]


def preferred_alias(aliases: list) -> str:
    """Always Free: `<db>_low` reicht für Deploys und schont die OCPU."""
    for alias in aliases:
        if alias.endswith("_low"):
            return alias
    return aliases[0] if aliases else ""
