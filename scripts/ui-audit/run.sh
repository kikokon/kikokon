#!/usr/bin/env bash
# TW-512: Wiederholbare UI-Prüfung (iPhone-Breiten und nicht funktionale Elemente).
# Aufruf aus frontend/: npm run audit:ui
#
# Ablauf: Backend mit temporärer Datenbank und Demo-Daten (seed_demo) starten, Frontend bauen,
# Build mit /api-Weiterleitung auf 127.0.0.1 ausliefern, statische Prüfung gegen die OpenAPI-Beschreibung,
# Browser-Prüfung (Playwright) in 375/390/1400 px, Bericht nach docs/ui-audit/BERICHT.md.
# Es wird nichts gepusht und keine bestehende Datenbank berührt. Nur für den Worker/Entwicklungsrechner.
#
# Umgebung (optional):
#   UI_AUDIT_PYTHON   Python mit den Backend-Abhängigkeiten (Standard: backend/venv, sonst python3)
#   UI_AUDIT_BROWSER  docker | host (Standard: docker, falls das Playwright-Image vorhanden ist)
#   UI_AUDIT_IMAGE    Playwright-Image (Standard: mcr.microsoft.com/playwright:v1.49.1-jammy)
#   TW_PLAYWRIGHT_MODULE  Pfad zum Playwright-Paket (Standard: /home/runner/opt/tw-browser/node_modules/playwright)
#   UI_AUDIT_BUILD=0  vorhandenes frontend/dist verwenden statt neu zu bauen
#   UI_AUDIT_OUT      Zielordner (Standard: docs/ui-audit)
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
here="$repo/scripts/ui-audit"
out="${UI_AUDIT_OUT:-$repo/docs/ui-audit}"
image="${UI_AUDIT_IMAGE:-mcr.microsoft.com/playwright:v1.49.1-jammy}"
pw_module="${TW_PLAYWRIGHT_MODULE:-/home/runner/opt/tw-browser/node_modules/playwright}"
log() { echo "[ui-audit] $*"; }

py="${UI_AUDIT_PYTHON:-}"
if [ -z "$py" ]; then
  for cand in "$repo/backend/venv/bin/python" "$repo/backend/.venv/bin/python" "$(command -v python3)"; do
    if [ -x "$cand" ] && "$cand" -c 'import django, ninja' 2>/dev/null; then py="$cand"; break; fi
  done
fi
[ -n "$py" ] || { echo "Kein Python mit Django/Ninja gefunden (UI_AUDIT_PYTHON setzen)." >&2; exit 2; }

free_port() { "$py" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'; }
backend_port="$(free_port)"
front_port="$(free_port)"
work="$(mktemp -d)"
pids=()
cleanup() {
  for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
  rm -rf "$work"
}
trap cleanup EXIT

# Backend in leerer Umgebung: keine Zugangsdaten, Hostnamen oder Konfigurationsdateien aus der Shell.
backend_env=(env -i "PATH=/usr/local/bin:/usr/bin:/bin" "HOME=$work" "LANG=C.UTF-8"
  "PYTHONPATH=$here" "DJANGO_SETTINGS_MODULE=ui_audit_settings" "UI_AUDIT_DB=$work/db.sqlite3"
  "DJANGO_DEBUG=true")
log "Backend: temporäre Datenbank, Demo-Daten"
(cd "$repo/backend" && "${backend_env[@]}" "$py" manage.py migrate --noinput >"$work/migrate.log" 2>&1) \
  || { cat "$work/migrate.log" >&2; exit 1; }
(cd "$repo/backend" && "${backend_env[@]}" "$py" manage.py seed_demo >>"$work/migrate.log" 2>&1) \
  || { cat "$work/migrate.log" >&2; exit 1; }
(cd "$repo/backend" && exec "${backend_env[@]}" "$py" manage.py runserver "127.0.0.1:$backend_port" --noreload >"$work/backend.log" 2>&1) &
pids+=($!)
for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$backend_port/api/v1/health" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:$backend_port/api/v1/health" >/dev/null || { cat "$work/backend.log" >&2; exit 1; }

if [ "${UI_AUDIT_BUILD:-1}" != "0" ] || [ ! -f "$repo/frontend/dist/index.html" ]; then
  log "Frontend bauen"
  (cd "$repo/frontend" && npx vite build --logLevel error)
fi
node "$here/serve.mjs" "$repo/frontend/dist" "$front_port" "$backend_port" >"$work/serve.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 20); do curl -fsS "http://127.0.0.1:$front_port/" >/dev/null 2>&1 && break; sleep 0.5; done

log "Statische Prüfung"
curl -fsS "http://127.0.0.1:$backend_port/api/v1/openapi.json" -o "$work/openapi.json"
node "$here/static-audit.mjs" "$repo" "$work/openapi.json" "$work/static.json"
routes="$(node -e 'console.log(JSON.stringify(require(process.argv[1]).routes))' "$work/static.json")"

mkdir -p "$out/screenshots"
find "$out/screenshots" -maxdepth 1 -name '*.jpg' -delete
mode="${UI_AUDIT_BROWSER:-}"
if [ -z "$mode" ]; then
  if command -v docker >/dev/null && docker image inspect "$image" >/dev/null 2>&1 && [ -d "$pw_module" ]; then mode=docker; else mode=host; fi
fi
log "Browser-Prüfung ($mode)"
patterns=""
[ -f "$repo/scripts/public-private-patterns.txt" ] && patterns="$repo/scripts/public-private-patterns.txt"
if [ "$mode" = docker ]; then
  docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$(dirname "$pw_module")/..:/tw:ro" -v "$here:/audit:ro" -v "$out/screenshots:/shots" -v "$work:/work" \
    ${patterns:+-v "$patterns:/patterns.txt:ro" -e UI_AUDIT_PATTERNS=/patterns.txt} \
    -e TW_PLAYWRIGHT_MODULE=/tw/node_modules/playwright \
    -e UI_AUDIT_BASE_URL="http://127.0.0.1:$front_port" -e UI_AUDIT_ROUTES="$routes" \
    -e UI_AUDIT_SHOTS=/shots -e UI_AUDIT_RESULT=/work/browser.json \
    "$image" node /audit/browser-audit.mjs
else
  [ -d "$pw_module" ] || pw_module=playwright
  TW_PLAYWRIGHT_MODULE="$pw_module" UI_AUDIT_PATTERNS="$patterns" \
    UI_AUDIT_BASE_URL="http://127.0.0.1:$front_port" UI_AUDIT_ROUTES="$routes" \
    UI_AUDIT_SHOTS="$out/screenshots" UI_AUDIT_RESULT="$work/browser.json" \
    node "$here/browser-audit.mjs"
fi

node "$here/report.mjs" "$work/browser.json" "$work/static.json" "$here/einstufung.json" "$out/BERICHT.md"
log "Fertig: $out/BERICHT.md (Screenshots in $out/screenshots)"
