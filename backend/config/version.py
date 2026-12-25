"""Versionsnummer von KIKokon (TW-503).

Einzige Quelle ist `backend/VERSION`. Die Datei liegt im Backend-Image (Build-Kontext `backend`),
das Frontend liest sie beim Build (`frontend/vite.config.ts`) und der Release-Workflow prüft,
dass ein Tag `vX.Y.Z` genau dieser Version entspricht, und setzt daraus das Image-Label.
"""
from pathlib import Path
import re

VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"
VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$")
FALLBACK_VERSION = "0.0.0"


def read_app_version(path: Path = VERSION_FILE) -> str:
    """Liest die Version; fehlt die Datei oder ist der Inhalt ungültig, nie abbrechen (Serverstart)."""
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return FALLBACK_VERSION
    return value if VERSION_PATTERN.match(value) else FALLBACK_VERSION


APP_VERSION = read_app_version()
