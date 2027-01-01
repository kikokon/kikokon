#!/usr/bin/env python3
"""DCO-Prüfung (TW-488): Jeder Commit eines Pull-Requests braucht ein passendes ``Signed-off-by:``.

Aufruf: ``python3 scripts/ci_dco_check.py <BASE_SHA> <HEAD_SHA>``

Geprüft werden alle Commits aus ``BASE..HEAD`` ohne Merge-Commits. Ein Commit gilt als
unterschrieben, wenn ein ``Signed-off-by:``-Trailer die E-Mail-Adresse des Autors trägt
(Groß-/Kleinschreibung egal). Fehlende Sign-offs werden als GitHub-Annotation
(``::error``) und, falls vorhanden, in der Job-Zusammenfassung gemeldet. Nur Standardbibliothek.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{40}$")
SIGNOFF = re.compile(r"^Signed-off-by:\s*(.+?)\s*<([^<>\s]+)>\s*$", re.IGNORECASE | re.MULTILINE)
HELP = "https://developercertificate.org/"


def commits(base: str, head: str, cwd: str | None = None) -> list[tuple[str, str, str, str]]:
    """Liefert (sha, autor, autor_email, nachricht) aller Nicht-Merge-Commits aus base..head."""
    out = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x1f%an%x1f%ae%x1f%B%x1e", f"{base}..{head}"],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout
    result = []
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, name, email, body = record.split("\x1f", 3)
        result.append((sha, name, email, body))
    return result


def missing_signoff(email: str, message: str) -> bool:
    signed = {match[1].strip().lower() for match in SIGNOFF.findall(message)}
    return email.strip().lower() not in signed


def check(base: str, head: str, cwd: str | None = None) -> list[str]:
    errors = []
    for sha, name, email, body in commits(base, head, cwd):
        if missing_signoff(email, body):
            subject = body.splitlines()[0] if body else ""
            errors.append(f"{sha[:12]} „{subject[:72]}“: Signed-off-by: {name} <{email}> fehlt")
    return errors


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not all(SHA.fullmatch(value) for value in argv):
        print("Verwendung: ci_dco_check.py BASE_SHA HEAD_SHA (je 40 Hex-Zeichen)", file=sys.stderr)
        return 2
    base, head = argv
    try:
        errors = check(base, head)
    except subprocess.CalledProcessError as exc:
        print(f"::error::DCO-Prüfung: Commits nicht lesbar ({exc.stderr.strip()[:300]})")
        return 1
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not errors:
        print("DCO: Alle Commits haben ein passendes Signed-off-by.")
        return 0
    for error in errors:
        print(f"::error title=DCO-Sign-off fehlt::{_escape(error)}")
    hint = (
        f"Bitte jeden Commit mit `git commit -s` unterschreiben ({HELP}). Bestehende Commits: "
        f"`git rebase --signoff {base[:12]}` und danach `git push --force-with-lease`."
    )
    print(hint)
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write("## DCO-Sign-off fehlt\n\n")
            handle.writelines(f"- {error}\n" for error in errors)
            handle.write(f"\n{hint}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
