"""Private Prüfbegriffe für die Neutralitätstests (TW-439).

Landes-, Personen- und Heimnetz-Begriffe stehen nur in `scripts/public-private-patterns.txt`.
Die Datei fehlt im öffentlichen Export, damit dort keine privaten Bezüge stehen; die Tests
prüfen im Export dann nur ihre neutralen Begriffe (die Exportprüfung selbst läuft vorher
mit der Datei des privaten Repositories).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import unittest

PATTERNS_FILE = Path(__file__).resolve().parents[2] / "scripts" / "public-private-patterns.txt"


@lru_cache(maxsize=1)
def private_patterns() -> tuple[re.Pattern[str], ...]:
    try:
        lines = PATTERNS_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ()
    return tuple(
        re.compile(line.strip(), re.IGNORECASE)
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    )


def find_private(text: str) -> list[str]:
    """Liefert die Muster, die in `text` einen privaten Bezug finden."""
    return [pattern.pattern for pattern in private_patterns() if pattern.search(text or "")]


REPO_ROOT = PATTERNS_FILE.parents[1]


def private_only(*relative_paths: str):
    """Überspringt Tests, deren Dateien nur im privaten Repository liegen (TW-439).

    Live-Pipeline und Pi-/iMac-Worker-Skripte stehen in `scripts/public-exclude.txt`
    und fehlen deshalb im öffentlichen Export.
    """
    missing = [path for path in relative_paths if not (REPO_ROOT / path).exists()]
    return unittest.skipIf(bool(missing), f"Nur im privaten Repository: {', '.join(missing)}")
