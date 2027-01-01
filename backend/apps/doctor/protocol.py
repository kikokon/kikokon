"""JSONL-Protokoll für doctor_* gemäß contracts/doctor/protokoll.example.jsonl."""

import json
import os
import re
import sys
from datetime import UTC, datetime
from typing import Literal, LiteralString

MAX_LINE = 4096
_CREDENTIAL = re.compile(
    r"(?P<option>--(?:password|token)(?:\s*=\s*|\s+)|\w*_key=\s*)"
    r"""(?:"(?:\\.|[^"\\])*"?|'[^']*'?|\S+)""",
    re.IGNORECASE,
)


def _mask(text: str) -> str:
    return _CREDENTIAL.sub(r"\g<option>***", text)


def _encode(entry: dict) -> bytes:
    return (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _line(entry: dict, message: str) -> bytes:
    # Jedes Zeichen braucht mindestens ein Byte. Auch JSON-Escapes und der Zeilenumbruch zählen.
    entry["message"] = message[:MAX_LINE]
    line = _encode(entry)
    if len(line) <= MAX_LINE:
        return line

    start, end = 0, len(entry["message"])
    while start < end:
        middle = (start + end + 1) // 2
        entry["message"] = message[:middle]
        if len(_encode(entry)) <= MAX_LINE:
            start = middle
        else:
            end = middle - 1
    entry["message"] = message[:start]
    return _encode(entry)


def append(
    command: LiteralString,
    *,
    dry_run: bool,
    result: Literal["ok", "fehler", "abgebrochen"],
    exit_code: int,
    message: LiteralString,
) -> None:
    """Nur feste Befehlsnamen und Meldungen übergeben, niemals Argumente oder Ausgaben."""
    path = os.environ.get("KIKOKON_DOCTOR_LOG", "").strip()
    if not path:
        print("Hinweis: KIKOKON_DOCTOR_LOG ist nicht gesetzt, der Aufruf wird nicht protokolliert.", file=sys.stderr)
        return

    entry = {
        "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "python",
        "command": _mask(command),
        "dry_run": dry_run,
        "result": result,
        "exit_code": exit_code,
    }
    line = _line(entry, _mask(message))
    if len(line) > MAX_LINE:
        print("Achtung: Protokoll nicht geschrieben (Zeile zu lang).", file=sys.stderr)
        return

    try:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o660)
        except FileExistsError:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND)
            created = False
        else:
            created = True
        try:
            if created:
                # Nur die neue Datei unabhängig von der umask für die Gruppe freigeben.
                os.fchmod(fd, 0o660)
            if os.write(fd, line) != len(line):
                raise OSError
        finally:
            os.close(fd)
    except OSError:
        print("Achtung: Protokoll nicht geschrieben.", file=sys.stderr)
