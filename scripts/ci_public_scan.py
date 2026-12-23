#!/usr/bin/env python3
"""Prueft Pfade und Inhalte eines oeffentlichen Exportbaums auf private Bezuege."""

import argparse
import json
from pathlib import Path
import re
import sys


def export_paths(root: Path):
    """Durchläuft den Baum und propagiert Lesefehler, auch bei Verzeichnissen."""
    for path in sorted(root.iterdir()):
        yield path
        if not path.is_symlink() and path.is_dir():
            yield from export_paths(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--patterns", type=Path, required=True)
    args = parser.parse_args()

    try:
        patterns = [
            re.compile(line.strip(), re.IGNORECASE)
            for line in args.patterns.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if not patterns or any(pattern.search("") for pattern in patterns):
            raise ValueError
        if not args.export.is_dir() or args.export.is_symlink():
            raise ValueError

        found = False
        files = 0
        for path in export_paths(args.export):
            relative = path.relative_to(args.export).as_posix()
            if path.is_symlink():
                raise ValueError
            # Auch Dateinamen und leere Verzeichnisse koennen private Bezuege enthalten.
            if any(pattern.search(relative) for pattern in patterns):
                print(f"Privater Bezug im Pfad: {json.dumps(relative)}", file=sys.stderr)
                found = True
            if path.is_dir():
                continue
            if not path.is_file():
                raise ValueError
            files += 1
            # Auch Binaerdateien auf direkt enthaltene UTF-8-Zeichenketten pruefen.
            with path.open("rb") as stream:
                for number, raw in enumerate(stream, 1):
                    line = raw.decode("utf-8", errors="replace")
                    if any(pattern.search(line) for pattern in patterns):
                        print(f"Privater Bezug: {json.dumps(relative)}:{number}", file=sys.stderr)
                        found = True
        if not files:
            raise ValueError
    except (OSError, ValueError, re.error):
        print("Export-Scan fehlgeschlagen: Exportbaum oder Musterdatei ungueltig.", file=sys.stderr)
        return 2

    if found:
        return 1
    print(f"Export-Scan bestanden: {files} Dateien geprueft.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
