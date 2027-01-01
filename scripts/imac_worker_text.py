"""TW-236: gemeinsame Text-Hilfen der Worker-Routen (installiert neben den Routen-Modulen).

Wird von ``imac_worker_preview_routes``, ``imac_worker_apex_routes`` und ``imac_worker_apex_smoke``
importiert; nur Standardbibliothek, damit es auf jedem Worker ohne Zusatzpakete läuft.
"""
from __future__ import annotations

import re
from typing import Dict, Optional

TAIL_MARK = "…"


def _cut_line(line: str, budget: int) -> str:
    """Ende einer überlangen Zeile, am Wortanfang beginnend (ohne Wortgrenze: harter Schnitt)."""
    part = line[-budget:] if budget > 0 else ""
    if part and part != line and not line[-len(part) - 1].isspace():
        space = re.search(r"\s", part)
        if space:
            part = part[space.end():]
    return part.lstrip()


def tail(text: Optional[str], limit: int, keep: Optional["re.Pattern[str]"] = None) -> str:
    """TW-228: Ende einer Skriptausgabe auf ``limit`` Zeichen kürzen, ohne mitten in Wort/Zeile zu schneiden.

    Behält die letzten ganzen Zeilen; wurde gekürzt, beginnt das Ergebnis mit „…“. Zeilen, die ``keep``
    treffen (z. B. „Staging aktualisiert auf …“), bleiben immer erhalten. Ist schon die letzte Zeile zu
    lang, wird sie am Wortanfang geschnitten.
    """
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    budget = limit - len(TAIL_MARK) - 1  # Markierung + Trenner
    picked: Dict[int, str] = {}
    if keep is not None:
        for idx, line in enumerate(lines):
            if keep.search(line.strip()):
                picked[idx] = line if len(line) <= budget else _cut_line(line, budget)
                break
    used = sum(len(v) + 1 for v in picked.values())
    for idx in range(len(lines) - 1, -1, -1):
        if idx in picked:
            continue
        if used + len(lines[idx]) + 1 > budget + 1:
            if not picked:
                picked[idx] = _cut_line(lines[idx], budget)
            break
        picked[idx] = lines[idx]
        used += len(lines[idx]) + 1
    body = "\n".join(picked[i] for i in sorted(picked))
    sep = " " if len(picked) == 1 and body not in lines else "\n"
    return f"{TAIL_MARK}{sep}{body}"
