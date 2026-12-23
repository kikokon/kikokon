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

usage() {
  cat >&2 <<'EOF'
Verwendung: export-public.sh [--ref REF] [--archive DATEI | --no-archive] [--run-tests] LEERES_ZIELVERZEICHNIS

  --ref REF        Zu exportierender Commit (Standard: main)
  --archive DATEI  Archiv (.tar.gz) für den ersten Commit (Standard: ZIEL.tar.gz)
  --no-archive     Kein Archiv anlegen (z. B. in der CI)
  --run-tests      Zusätzlich Backend-Tests und `npm run verify` im Exportbaum ausführen
EOF
  exit 2
}

ref="main"
archive=""
make_archive=1
run_tests=0
target=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --ref) [ "$#" -ge 2 ] || usage; ref="$2"; shift 2 ;;
    --archive) [ "$#" -ge 2 ] || usage; archive="$2"; shift 2 ;;
    --no-archive) make_archive=0; shift ;;
    --run-tests) run_tests=1; shift ;;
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

# Ausschlussliste und Prüfmuster stammen aus demselben Commit wie der Export.
# Beide Dateien sind selbst ausgeschlossen und liegen nur temporär vor.
git -C "$repo" show "$commit:scripts/public-exclude.txt" > "$work/exclude.txt"
git -C "$repo" show "$commit:scripts/public-private-patterns.txt" > "$work/patterns.txt"

# Literal behandelt auch Pfade mit Sonderzeichen, Verzeichnisse schliessen
# ihren gesamten Unterbaum aus.
paths=(.)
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
git -C "$repo" archive "$commit" -- "${paths[@]}" | tar -xf - -C "$target"
if [ -n "$roadmap_file" ]; then
  cp -- "$roadmap_file" "$target/ROADMAP.md"
fi

# Lizenzverzeichnis aus dem exportierten Commit erzeugen. npm sbom liest nur
# das Lockfile, sodass weder node_modules noch das Netzwerk benötigt werden.
python3 "$target/scripts/generate_third_party_licenses.py"

# Prüfung auf private Bezüge (TW-436). Läuft mit dem Skript des privaten
# Repositories, damit der Exportbaum seine eigene Prüfung nicht abschwächen kann.
if ! python3 "$repo/scripts/ci_public_scan.py" "$target" --patterns "$work/patterns.txt"; then
  echo "Export abgebrochen: Der Exportbaum enthält private Bezüge (siehe oben)." >&2
  exit 1
fi

if [ "$run_tests" -eq 1 ]; then
  (cd "$target/backend" && python manage.py check && python manage.py test)
  (cd "$target/frontend" && npm ci --legacy-peer-deps --ignore-scripts && npm run verify)
fi

if [ "$make_archive" -eq 1 ]; then
  # Reproduzierbares Archiv: feste Reihenfolge, Zeitstempel des Commits, ohne
  # lokale Benutzer. Testartefakte aus --run-tests werden nicht aufgenommen.
  mtime="$(git -C "$repo" show -s --format=%cI "$commit")"
  (cd "$target" && find . -mindepth 1 \
      \( -path ./frontend/node_modules -o -path ./frontend/dist -o -name __pycache__ \) -prune -o -print \
    | LC_ALL=C sort > "$work/files.txt")
  tar --create --use-compress-program="gzip -n" --file "$archive" --directory "$target" \
    --no-recursion --null --verbatim-files-from --files-from <(tr '\n' '\0' < "$work/files.txt") \
    --owner=0 --group=0 --numeric-owner --mtime="$mtime" --format=gnu
  echo "Archiv für den ersten Commit: $archive"
  sha256sum "$archive"
fi
echo "Export von $commit nach $target abgeschlossen. Es wurde nichts gepusht."
