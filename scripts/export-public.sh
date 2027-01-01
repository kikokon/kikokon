#!/usr/bin/env bash
# Öffentlicher Export von KIKokon (TH-46 / TW-439).
#
# Erzeugt aus einem eingecheckten Stand (Standard: main) einen Baum ohne
# Git-Historie und ohne die Pfade aus scripts/public-exclude.txt, prüft ihn mit
# scripts/ci_public_scan.py (TW-436) und legt ein Archiv für den ersten Commit
# des öffentlichen Repositories an.
#
# Das Skript arbeitet nur lesend auf dem Repository: kein Push, kein Remote,
# kein Anlegen eines Repositories.
set -euo pipefail
umask 0022

usage() {
  cat >&2 <<'EOF'
Verwendung: export-public.sh [--ref REF] [--archive DATEI | --no-archive] [--run-tests] [--roadmap-veraltet-ok] LEERES_ZIELVERZEICHNIS

  --ref REF        Zu exportierender Commit (Standard: main)
  --archive DATEI  Archiv (.tar.gz) für den ersten Commit (Standard: ZIEL.tar.gz)
  --no-archive     Kein Archiv anlegen (z. B. in der CI)
  --run-tests      Zusätzlich Backend-Tests und `npm run verify` in einer Kopie des Exportbaums ausführen
  --roadmap-veraltet-ok
                   Veraltete docs/roadmap.md nur melden statt abbrechen (bewusste Ausnahme)
EOF
  exit 2
}

ref="main"
archive=""
make_archive=1
run_tests=0
roadmap_stale_ok=0
target=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --ref) [ "$#" -ge 2 ] || usage; ref="$2"; shift 2 ;;
    --archive) [ "$#" -ge 2 ] || usage; archive="$2"; shift 2 ;;
    --no-archive) make_archive=0; shift ;;
    --run-tests) run_tests=1; shift ;;
    --roadmap-veraltet-ok) roadmap_stale_ok=1; shift ;;
    -h|--help) usage ;;
    --) shift; [ "$#" -eq 1 ] || usage; target="$1"; shift ;;
    -*) usage ;;
    *) [ -z "$target" ] || usage; target="$1"; shift ;;
  esac
done
[ -n "$target" ] || usage

repo="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
commit="$(git -C "$repo" rev-parse --verify --quiet "$ref^{commit}")" || {
  echo "Ref nicht gefunden: $ref" >&2
  exit 2
}

# Öffentliche Roadmap (TW-479): Optional zeigt ROADMAP_FILE auf die mit
# `python manage.py export_roadmap --output DATEI` erzeugte und gefilterte Datei.
roadmap_file="${ROADMAP_FILE:-}"
if [ -n "$roadmap_file" ] && [ ! -f "$roadmap_file" ]; then
  echo "ROADMAP_FILE nicht gefunden: $roadmap_file" >&2
  exit 2
fi
mkdir -p -- "$target"
if [ -n "$(find "$target" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
  echo "Export-Ziel muss leer sein." >&2
  exit 2
fi
target="$(cd -- "$target" && pwd)"
if [ "$make_archive" -eq 1 ]; then
  archive="${archive:-$target.tar.gz}"
  case "$archive" in /*) ;; *) archive="$PWD/$archive" ;; esac
  case "$archive/" in "$target"/*)
    echo "Archiv darf nicht im Exportbaum liegen." >&2
    exit 2
  esac
  if [ -e "$archive" ]; then
    echo "Archiv existiert bereits: $archive" >&2
    exit 2
  fi
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Ausschlussliste, Prüfmuster und Freigabeliste für Binärdateien stammen aus demselben Commit wie
# der Export. Alle drei Dateien sind selbst ausgeschlossen und liegen nur temporär vor.
git -C "$repo" show "$commit:scripts/public-exclude.txt" > "$work/exclude.txt"
git -C "$repo" show "$commit:scripts/public-private-patterns.txt" > "$work/patterns.txt"
if ! git -C "$repo" show "$commit:scripts/public-binaries.txt" > "$work/binaries.txt" 2>/dev/null; then
  echo "Export abgebrochen: scripts/public-binaries.txt fehlt im exportierten Stand (Freigabeliste für Binärdateien, TW-733)." >&2
  exit 1
fi

# Aktualität der Themen-Roadmap (TW-510). Geprüft wird nur der Git-Stand, ohne Daten aus einer
# laufenden Instanz: Das Stand-Datum in docs/roadmap.md und docs/roadmap.de.md darf nicht älter sein als
# das letzte Release-Tag (vX.Y.Z) im exportierten Stand und nicht älter als 60 Tage vor dessen Commit-Datum.
for name in roadmap.md roadmap.de.md; do
  git -C "$repo" show "$commit:docs/$name" > "$work/$name" 2>/dev/null || rm -f -- "$work/$name"
done
export_date="$(git -C "$repo" show -s --format=%cs "$commit")"
last_release="$(git -C "$repo" for-each-ref --merged "$commit" --sort=-creatordate --count=1 \
  --format='%(creatordate:short) %(refname:short)' 'refs/tags/v[0-9]*')"
if ! roadmap_report="$(python3 - "$work" "$export_date" "$last_release" <<'PY'
import re
import sys
from datetime import date
from pathlib import Path

work, export_date, last_release = Path(sys.argv[1]), date.fromisoformat(sys.argv[2]), sys.argv[3].split()
MAX_DAYS = 60
markers = {"roadmap.md": "Last updated", "roadmap.de.md": "Stand"}
dates = {}
for name, label in markers.items():
    path = work / name
    if not path.is_file():
        print(f"docs/{name} fehlt im exportierten Stand.")
        sys.exit(1)
    m = re.search(r"^\**" + label + r":?\**:?\s*(\d{4}-\d{2}-\d{2})", path.read_text(encoding="utf-8"), re.M)
    if not m:
        print(f"docs/{name} hat kein Stand-Datum (erwartet: „**{label}:** JJJJ-MM-TT“).")
        sys.exit(1)
    try:
        dates[name] = date.fromisoformat(m.group(1))
    except ValueError:
        print(f"docs/{name}: ungültiges Stand-Datum {m.group(1)}.")
        sys.exit(1)
stand = dates["roadmap.md"]
if dates["roadmap.de.md"] != stand:
    print(f"Stand-Datum von docs/roadmap.de.md ({dates['roadmap.de.md']}) weicht von docs/roadmap.md ({stand}) ab.")
    sys.exit(1)
if len(last_release) == 2 and date.fromisoformat(last_release[0]) > stand:
    print(f"Roadmap veraltet: Stand {stand} ist älter als das letzte Release {last_release[1]} ({last_release[0]}).")
    sys.exit(1)
if (export_date - stand).days > MAX_DAYS:
    print(f"Roadmap veraltet: Stand {stand} ist älter als {MAX_DAYS} Tage (Export-Stand vom {export_date}).")
    sys.exit(1)
release = f"letztes Release {last_release[1]} vom {last_release[0]}" if len(last_release) == 2 else "kein Release-Tag"
print(f"Roadmap-Stand {stand} geprüft ({release}).")
PY
)"; then
  if [ "$roadmap_stale_ok" -eq 1 ]; then
    echo "Warnung: $roadmap_report Export läuft wegen --roadmap-veraltet-ok weiter." >&2
  else
    echo "Export abgebrochen: $roadmap_report" >&2
    echo "Roadmap prüfen und Stand-Datum in beiden Sprachfassungen aktualisieren (Entwurf: python manage.py roadmap_entwurf)" >&2
    echo "oder den Export bewusst mit --roadmap-veraltet-ok ausführen." >&2
    exit 1
  fi
else
  echo "$roadmap_report"
fi

# Literal behandelt auch Pfade mit Sonderzeichen, Verzeichnisse schliessen
# ihren gesamten Unterbaum aus.
paths=(.)
# Fest ausgeschlossen, unabhängig von der Ausschlussliste (TW-512): Die Screenshots der UI-Prüfung
# kann der Text-Scan nicht prüfen, deshalb verlässt docs/ui-audit/ das private Repository nie.
for always in docs/ui-audit; do
  paths+=(":(exclude,literal)$always")
done
while IFS= read -r entry || [ -n "$entry" ]; do
  entry="${entry#"${entry%%[![:space:]]*}"}"
  entry="${entry%"${entry##*[![:space:]]}"}"
  case "$entry" in
    ''|\#*) continue ;;
  esac
  paths+=(":(exclude,literal)$entry")
done < "$work/exclude.txt"

# Schon vor dem Entpacken abbrechen, falls ein Oracle-Treiber eingecheckt wurde.
if git -C "$repo" ls-tree -r --name-only "$commit" | awk 'tolower($0) ~ /(^|\/)ojdbc[^/]*\.jar$/ { found=1 } END { exit !found }'; then
  echo "Oracle-JDBC-Binary im Exportbaum gefunden." >&2
  exit 1
fi
git -C "$repo" -c tar.umask=0022 archive "$commit" -- "${paths[@]}" | tar -xf - -C "$target"

# Ausführungsrechte (Modus 100755) explizit aus dem exportierten Git-Stand übernehmen,
# unabhängig von umask oder tar.umask (TW-564).
python3 - "$repo" "$commit" "$target" <<'PY'
import os
import subprocess
import sys
from pathlib import Path

repo, commit, target = sys.argv[1], sys.argv[2], Path(sys.argv[3])
raw = subprocess.check_output(["git", "-C", repo, "ls-tree", "-r", "-z", commit])
for entry in raw.split(b"\0"):
    if not entry:
        continue
    meta, _, rel_bytes = entry.partition(b"\t")
    mode = meta.split(b" ", 1)[0]
    rel = rel_bytes.decode("utf-8", "surrogateescape")
    dest = target / rel
    if not dest.exists() or dest.is_symlink():
        continue
    if mode == b"100755":
        os.chmod(dest, 0o755)
    elif mode == b"100644":
        os.chmod(dest, 0o644)
PY
if [ -n "$roadmap_file" ]; then
  cp -- "$roadmap_file" "$target/ROADMAP.md"
fi

# Lizenzverzeichnis aus dem exportierten Commit erzeugen. npm sbom liest nur
# das Lockfile, sodass weder node_modules noch das Netzwerk benötigt werden.
python3 "$target/scripts/generate_third_party_licenses.py"

# Prüfung auf private Bezüge (TW-436) und nicht freigegebene Binärdateien (TW-733). Läuft mit dem Skript des privaten
# Repositories, damit der Exportbaum seine eigene Prüfung nicht abschwächen kann.
if ! python3 "$repo/scripts/ci_public_scan.py" "$target" --patterns "$work/patterns.txt" --binaries "$work/binaries.txt"; then
  echo "Export abgebrochen: Der Exportbaum enthält private Bezüge oder nicht freigegebene Binärdateien (siehe oben)." >&2
  exit 1
fi

if [ "$run_tests" -eq 1 ]; then
  # In einer Kopie: Django legt beim Start Schlüssel und Protokolle an, die nicht in den Export gehören (TW-734).
  cp -a -- "$target" "$work/testbaum"
  (cd "$work/testbaum/backend" && python manage.py check && python manage.py test)
  (cd "$work/testbaum/frontend" && npm ci --legacy-peer-deps --ignore-scripts && npm run verify)
fi

if [ "$make_archive" -eq 1 ]; then
  # Reproduzierbares Archiv: feste Reihenfolge, Zeitstempel des Commits, ohne
  # lokale Benutzer. Die Tests laufen in einer Kopie, der Exportbaum enthält nur den Git-Stand.
  mtime="$(git -C "$repo" show -s --format=%cI "$commit")"
  (cd "$target" && find . -mindepth 1 -print | LC_ALL=C sort > "$work/files.txt")
  tar --create --use-compress-program="gzip -n" --file "$archive" --directory "$target" \
    --no-recursion --null --verbatim-files-from --files-from <(tr '\n' '\0' < "$work/files.txt") \
    --owner=0 --group=0 --numeric-owner --mtime="$mtime" --format=gnu
  echo "Archiv für den ersten Commit: $archive"
  sha256sum "$archive"
fi
echo "Export von $commit nach $target abgeschlossen. Es wurde nichts gepusht."
