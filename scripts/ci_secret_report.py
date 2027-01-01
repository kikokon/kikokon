#!/usr/bin/env python3
"""Gitleaks-Berichte auf Fundstellen reduzieren und historische Ausnahmen anwenden.

Die private Ausnahmedatei enthaelt eine Liste "exceptions" mit jeweils
"fingerprint" (Commit:Datei:RuleID:StartLine) und "reason" (Bestaetigung der
Rotation bzw. fachliche Begruendung eines Fehlalarms). Nur gepruefte historische
Einzelfunde aufnehmen. Der normale Commit-Scan verwendet keine Ausnahmen.
"""

import argparse
import json
from pathlib import Path
import re
import sys


def load_exceptions(path: Path) -> set[str]:
    """Ausnahmen gelten exakt fuer Commit, Datei, Regel und Startzeile."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data["exceptions"], list):
        raise ValueError
    exceptions = set()
    for entry in data["exceptions"]:
        fingerprint = entry["fingerprint"]
        commit, remainder = fingerprint.split(":", 1)
        file, rule, line = remainder.rsplit(":", 2)
        if (
            not re.fullmatch(r"[a-f0-9]{40}", commit)
            or not file
            or not rule
            or not line.isdecimal()
            or int(line) < 1
            or not entry["reason"].strip()
            or fingerprint in exceptions
        ):
            raise ValueError
        exceptions.add(fingerprint)
    return exceptions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("scanner_exit", type=int, choices=(0, 3))
    parser.add_argument("--exceptions", type=Path)
    args = parser.parse_args()

    try:
        exceptions = load_exceptions(args.exceptions) if args.exceptions else set()
        findings = json.loads(args.report.read_text(encoding="utf-8"))
        if findings is None:
            findings = []
        if not isinstance(findings, list) or bool(findings) != (args.scanner_exit == 3):
            raise ValueError

        locations = set()
        for finding in findings:
            commit = finding["Commit"]
            file = finding["File"]
            line = finding["StartLine"]
            rule = finding["RuleID"]
            if (
                not re.fullmatch(r"[a-f0-9]{40}", commit)
                or not isinstance(file, str)
                or not file
                or type(line) is not int
                or line < 1
                or not isinstance(rule, str)
                or not rule
            ):
                raise ValueError
            if f"{commit}:{file}:{rule}:{line}" not in exceptions:
                locations.add((commit, file, line, rule))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        print("Secret-Scan: Bericht oder Ausnahmedatei ungueltig.", file=sys.stderr)
        return 2

    # Format: COMMIT "DATEI":ZEILE REGEL – KIKokon liest diese Zeilen aus dem Job-Log (TW-514).
    for commit, file, line, rule in sorted(locations):
        print(f"{commit} {json.dumps(file)}:{line} {json.dumps(rule)}", file=sys.stderr)
    if locations:
        print("Secret-Scan: Neue moegliche Zugangsdaten gefunden.", file=sys.stderr)
        return 1
    print("Secret-Scan bestanden.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
