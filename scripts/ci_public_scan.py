#!/usr/bin/env python3
"""Prueft Pfade und Inhalte eines oeffentlichen Exportbaums oder geaenderter Dateien auf private Bezuege."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ALWAYS_EXCLUDED = ("docs/ui-audit",)


def load_excludes(exclude_path: Path) -> tuple[str, ...]:
    """Liest Ausschlusspfade im Format von scripts/public-exclude.txt (wie export-public.sh)."""
    entries: list[str] = list(ALWAYS_EXCLUDED)
    for raw in exclude_path.read_text(encoding="utf-8").splitlines():
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        normalized = entry.strip("/")
        if normalized and normalized not in entries:
            entries.append(normalized)
    return tuple(entries)


def is_excluded(relative: str, excludes: tuple[str, ...]) -> bool:
    rel = relative.strip("/")
    if rel == ".git" or rel.startswith(".git/"):
        return True
    return any(rel == entry or rel.startswith(entry + "/") for entry in excludes)


def normalize_relative(raw: str) -> str:
    """Prueft und normiert einen relativen POSIX-Pfad ohne Pfadausbruch."""
    text = raw.strip()
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or "\\" in text or "\x00" in text:
        raise ValueError
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError
    return "/".join(parts)


def export_paths(root: Path, excludes: tuple[str, ...] = ()):
    """Durchlaeuft den Baum und propagiert Lesefehler, auch bei Verzeichnissen."""
    for path in sorted(root.iterdir()):
        relative = path.relative_to(root).as_posix()
        if excludes and is_excluded(relative, excludes):
            continue
        yield path
        if not path.is_symlink() and path.is_dir():
            yield from export_paths(path, excludes)


def changed_files(root: Path, base_ref: str) -> list[str]:
    """Ermittelt alle gegenueber base_ref geaenderten und ungetrackten Dateien in root."""
    if not base_ref or base_ref.startswith("-"):
        raise ValueError
    merge_base = subprocess.run(
        ["git", "-C", str(root), "merge-base", "HEAD", base_ref],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if merge_base.returncode != 0 or not merge_base.stdout.strip():
        raise ValueError
    base_sha = merge_base.stdout.strip()
    diff = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-only", "--no-renames", "--diff-filter=ACMRT", "-z", base_sha],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if diff.returncode != 0:
        raise ValueError
    untracked = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if untracked.returncode != 0:
        raise ValueError
    candidates = [entry for entry in (diff.stdout.split("\0") + untracked.stdout.split("\0")) if entry]
    return sorted(set(candidates))


def read_files_from(source: str, null_delimited: bool) -> list[str]:
    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    entries = raw.split("\0") if null_delimited else raw.splitlines()
    return [entry for entry in entries if entry.strip()]


# Bilder, PDF, Schriften und Archive kann der Textscan nicht lesen (TW-733). Sie gehen nur in den
# Export, wenn ein Mensch sie angesehen und Pfad samt Pruefsumme in die Freigabeliste eingetragen hat.
BINARY_SUFFIXES = frozenset(
    ".7z .avif .bmp .bz2 .class .db .doc .docx .dll .eot .exe .gif .gz .heic .ico .jar .jpeg .jpg .mov .mp3 .mp4 "
    ".odp .ods .odt .otf .pdf .png .ppt .pptx .pyc .so .sqlite .sqlite3 .tar .tgz .tif .tiff .ttf .war .webm .webp "
    ".whl .woff .woff2 .xls .xlsx .xz .zip".split()
)
# In Text eingebettete Bilder und Dokumente sind ebenso wenig lesbar. Gesucht wird in allen Textdateien:
# nach data:-Adressen mit Base64 und nach langen Base64- oder Hexbloecken ohne Kennung.
DATA_URI = re.compile(rb"data:[^,\s\"'<>()]{0,120};base64,", re.IGNORECASE)
MIN_EMBEDDED = 200
# Umbrueche im Datenteil: Zeilenende, Fortsetzung mit Backslash, Escapes wie \n und HTML-Entitaeten.
DATA_BREAK = re.compile(rb"(?:\\[nrt]|\\?\s|&#(?:0*(?:9|10|13)|x0*[9ad]);|%0[9ad])+", re.IGNORECASE)
DATA_START = re.compile(rb"(?:[A-Za-z0-9+/=_-]|%%2[bf]|%%3d){%d}" % MIN_EMBEDDED, re.IGNORECASE)
# Pruefsummen in Lockfiles sind hoechstens 128 Zeichen lang und stehen nicht auf vielen Zeilen direkt untereinander.
LONG_RUN = re.compile(rb"[A-Za-z0-9+/]{300}|[A-Za-z0-9_-]{300}")
# Umbrochene Bloecke: fuenf Datenzeilen hintereinander, Leerzeilen zaehlen nicht. Bewusst zeilenweise statt mit
# einem Ausdruck ueber mehrere Zeilen, der sich an langen "+"-Zeilen festlaufen kann.
MIN_WRAPPED = 5
LINE_BREAK = re.compile(rb"[\r\n]|\\[nr]")
LINE_PREFIX = re.compile(rb"(?://|[>#*+]|[bru]{1,2}(?=[\"']))[ \t]*")
WRAPPED_LINE = re.compile(rb"[A-Za-z0-9+/]{60,}={0,2}")
BINARY_LINE = re.compile(r"([0-9a-f]{64}) [ *](\S.*)")


def has_embedded_data(data: bytes) -> bool:
    for match in DATA_URI.finditer(data):
        if DATA_START.match(DATA_BREAK.sub(b"", data[match.end():match.end() + 4 * MIN_EMBEDDED])):
            return True
    data = data.replace(b"\\/", b"/")
    # Trennlinien und Fuellzeichen ("-----", "AAAA") sind keine Daten.
    if any(len(set(match.group())) > 8 for match in LONG_RUN.finditer(data)):
        return True
    return has_wrapped_data(data)


def has_wrapped_data(data: bytes) -> bool:
    count, chars = 0, set()
    for raw in LINE_BREAK.split(data):
        line = raw.strip(b" \t")
        if prefix := LINE_PREFIX.match(line):
            line = line[prefix.end():]
        line = line.strip(b" \t\"'`,;+\\")
        if not line:
            continue
        if not WRAPPED_LINE.fullmatch(line):
            count, chars = 0, set()
            continue
        count += 1
        chars.update(line)
        if count >= MIN_WRAPPED and len(chars) > 8:
            return True
    return False


def is_binary(relative: str, data: bytes) -> bool:
    suffix = Path(relative).suffix.lower()
    if suffix in BINARY_SUFFIXES or b"\0" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return has_embedded_data(data)


def load_binaries(path: Path) -> dict[str, str]:
    """Liest die Freigabeliste (Format von sha256sum): Pruefsumme, zwei Leerzeichen, Pfad."""
    allowed: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = BINARY_LINE.fullmatch(line)
        if not match:
            raise ValueError
        relative = normalize_relative(match.group(2))
        if relative in allowed:
            raise ValueError
        allowed[relative] = match.group(1)
    return allowed


def check_binary(path: Path, relative: str, allowed: dict[str, str]) -> bool:
    """Meldet eine nicht freigegebene oder seit der Freigabe geaenderte Binaerdatei."""
    if not path.is_file():
        return False
    data = path.read_bytes()
    if not is_binary(relative, data):
        return False
    digest = hashlib.sha256(data).hexdigest()
    if allowed.get(relative) == digest:
        return False
    reason = "seit der Freigabe geaendert" if relative in allowed else "ohne Freigabe"
    print(
        f"Fehler: Binaerdatei {reason}: {json.dumps(relative)}\n"
        "  Datei ansehen (keine Namen, Konten, Adressen oder Orte, auch nicht in den Metadaten). Dann in\n"
        f"  scripts/public-binaries.txt eintragen: {digest}  {relative}\n"
        "  Bei Textdateien ist ein eingebettetes Bild oder ein langer Base64-Block gemeint.\n"
        "  Soll sie intern bleiben, gehoert der Pfad in scripts/public-exclude.txt.",
        file=sys.stderr,
    )
    return True


def _scan_path(path: Path, relative: str, patterns: list[re.Pattern[str]]) -> tuple[bool, int]:
    if path.is_symlink():
        raise ValueError
    found = False
    # Auch Dateinamen und leere Verzeichnisse koennen private Bezuege enthalten.
    if any(pattern.search(relative) for pattern in patterns):
        print(f"Privater Bezug im Pfad: {json.dumps(relative)}", file=sys.stderr)
        found = True
    if path.is_dir():
        return found, 0
    if not path.is_file():
        raise ValueError
    # Auch Binaerdateien auf direkt enthaltene UTF-8-Zeichenketten pruefen.
    with path.open("rb") as stream:
        for number, raw in enumerate(stream, 1):
            line = raw.decode("utf-8", errors="replace")
            if any(pattern.search(line) for pattern in patterns):
                print(f"Privater Bezug: {json.dumps(relative)}:{number}", file=sys.stderr)
                found = True
    return found, 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--patterns", type=Path, required=True)
    parser.add_argument("--exclude", type=Path, default=None)
    parser.add_argument("--binaries", type=Path, default=None, help="Freigabeliste fuer Binaerdateien")
    parser.add_argument("--files-from", dest="files_from", default=None)
    parser.add_argument("-0", "--null", action="store_true", dest="null_delimited")
    parser.add_argument("--file", action="append", dest="files", default=[])
    parser.add_argument("--changed", nargs="?", const="origin/main", default=None)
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
        excludes = load_excludes(args.exclude) if args.exclude is not None else ()
        binaries = load_binaries(args.binaries) if args.binaries is not None else None

        selective = args.files_from is not None or bool(args.files) or args.changed is not None
        found = False
        files = 0
        if selective:
            root_resolved = args.export.resolve()
            selected: list[str] = []
            if args.changed is not None:
                selected.extend(changed_files(args.export, args.changed))
            if args.files_from is not None:
                selected.extend(read_files_from(args.files_from, args.null_delimited))
            selected.extend(args.files)
            seen: set[str] = set()
            for raw in selected:
                relative = normalize_relative(raw)
                if relative in seen:
                    continue
                seen.add(relative)
                if is_excluded(relative, excludes):
                    continue
                path = args.export / relative
                if path.is_symlink():
                    raise ValueError
                # Pruefen, dass kein uebergeordneter Symlink aus dem Wurzelverzeichnis herausfuehrt.
                parent_resolved = path.parent.resolve()
                if parent_resolved != root_resolved and root_resolved not in parent_resolved.parents:
                    raise ValueError
                hit, count = _scan_path(path, relative, patterns)
                if binaries is not None and check_binary(path, relative, binaries):
                    hit = True
                found = found or hit
                files += count
        else:
            for path in export_paths(args.export, excludes):
                relative = path.relative_to(args.export).as_posix()
                hit, count = _scan_path(path, relative, patterns)
                if binaries is not None and check_binary(path, relative, binaries):
                    hit = True
                found = found or hit
                files += count
            if not files:
                raise ValueError
    except (OSError, ValueError, re.error):
        print("Export-Scan fehlgeschlagen: Exportbaum, Musterdatei oder Freigabeliste ungueltig.", file=sys.stderr)
        return 2

    if found:
        return 1
    print(f"Export-Scan bestanden: {files} Dateien geprueft.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
