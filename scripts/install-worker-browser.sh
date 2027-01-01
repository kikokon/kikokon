#!/usr/bin/env bash
# TW-202: Headless-Browser (Playwright + Chromium) für den APEX-Smoke-Test auf dem Worker.
#
# Ohne sudo, idempotent, läuft mit jedem Self-Update (scripts/imac-worker-self-update.sh).
# Ziel: $TW_TOOLS_DIR/tw-browser (Standard /home/runner/opt/tw-browser), Wrapper ~/bin/tw-apex-browsercheck.
# Fehlen dem Worker die Systembibliotheken für Chromium (ohne sudo nicht installierbar), läuft der Browser im
# offiziellen Playwright-Container. Nur auf dem Worker – nichts davon kommt ins Pi-Image.
set -euo pipefail

TOOLS="${TW_TOOLS_DIR:-/home/runner/opt}/tw-browser"
BIN="${TW_BIN_DIR:-/home/runner/bin}"
PW_VERSION="${TW_PLAYWRIGHT_VERSION:-1.49.1}"
IMAGE="${TW_PLAYWRIGHT_IMAGE:-mcr.microsoft.com/playwright:v$PW_VERSION-jammy}"
SRC="$(cd "$(dirname "$0")" && pwd)"
log() { echo "[browser-install $(date '+%F %T')] $*"; }

command -v node >/dev/null && command -v npm >/dev/null || { log "node/npm fehlen – Browser-Prüfung bleibt aus."; exit 0; }
mkdir -p "$TOOLS" "$BIN"

installed="$(node -e "try{console.log(require('$TOOLS/node_modules/playwright/package.json').version)}catch(e){}" 2>/dev/null || true)"
if [ "$installed" != "$PW_VERSION" ]; then
  log "Installiere Playwright $PW_VERSION …"
  npm install --prefix "$TOOLS" --no-audit --no-fund --silent "playwright@$PW_VERSION"
fi
cp "$SRC/tw-smoke-destinations.mjs" "$TOOLS/tw-smoke-destinations.mjs"
cp "$SRC/tw-apex-browsercheck.mjs" "$TOOLS/tw-apex-browsercheck.mjs"
# TW-205: Smoke-Test für Container-Stages (Routen, Konsole, Netzwerk, Screenshot)
[ -f "$SRC/tw-container-smoke.mjs" ] && cp "$SRC/tw-container-smoke.mjs" "$TOOLS/tw-container-smoke.mjs"
# TW-313: Entwurfsbilder aus Design-Guide-Tokens (HTML -> PNG in Zielgröße / Graustufen)
[ -f "$SRC/tw-design-render.mjs" ] && cp "$SRC/tw-design-render.mjs" "$TOOLS/tw-design-render.mjs"

write_wrapper() {  # $1 = host | docker, $2 = Skriptname (Standard tw-apex-browsercheck)
  local name="${2:-tw-apex-browsercheck}"
  [ -f "$TOOLS/$name.mjs" ] || return 0
  local tmp="$TOOLS/$name.tmp"
  {
    echo '#!/bin/sh'
    echo '# Von install-worker-browser.sh erzeugt (TW-202/TW-205). Eingaben nur über stdin.'
    if [ "$1" = host ]; then
      echo "export PLAYWRIGHT_BROWSERS_PATH=\"$TOOLS/browsers\""
      echo "export TW_PLAYWRIGHT_MODULE=\"$TOOLS/node_modules/playwright\""
      echo "exec node \"$TOOLS/$name.mjs\" \"\$@\""
    else
      # Entwurfsbilder brauchen kein Netz (externe Adressen sperrt das Skript ohnehin), die Smoke-Tests schon
      local net=host
      [ "$name" != tw-design-render ] || net=none
      echo "exec docker run --rm -i --network $net -v \"$TOOLS:/tw:ro\" -e PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \\"
      echo "  -e TW_SMOKE_ALLOWED_HOSTS -e TW_SMOKE_HTTP_HOSTS -e FORGEJO_BASE_URL -e TW_PLAYWRIGHT_MODULE=/tw/node_modules/playwright \"$IMAGE\" node /tw/$name.mjs \"\$@\""
    fi
  } > "$tmp"
  chmod 0755 "$tmp"
  cmp -s "$tmp" "$BIN/$name" || cp "$tmp" "$BIN/$name"
  rm -f "$tmp"
}

probe='const {chromium}=require(process.env.M);chromium.launch().then(b=>b.close()).catch(e=>{console.error(e.message);process.exit(1)})'

# 1) Direkt auf dem Worker (braucht die Chromium-Systembibliotheken)
export PLAYWRIGHT_BROWSERS_PATH="$TOOLS/browsers"
if [ -n "$(ls -d "$PLAYWRIGHT_BROWSERS_PATH"/chromium* 2>/dev/null | head -1)" ] \
   && M="$TOOLS/node_modules/playwright" node -e "$probe" >/dev/null 2>&1; then
  write_wrapper host
  write_wrapper host tw-container-smoke
  write_wrapper host tw-design-render
  log "Headless-Browser bereit (Playwright $PW_VERSION, direkt)."
  exit 0
fi

# 2) Im Playwright-Container (Browser und Bibliotheken sind dort enthalten)
if command -v docker >/dev/null && { docker image inspect "$IMAGE" >/dev/null 2>&1 || docker pull -q "$IMAGE" >/dev/null 2>&1; }; then
  if docker run --rm -v "$TOOLS:/tw:ro" -e M=/tw/node_modules/playwright -e PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
       "$IMAGE" node -e "$probe" >/dev/null 2>&1; then
    write_wrapper docker
    write_wrapper docker tw-container-smoke
    write_wrapper docker tw-design-render
    log "Headless-Browser bereit (Playwright $PW_VERSION im Container $IMAGE)."
    exit 0
  fi
fi

log "!! Kein Headless-Browser verfügbar – der Smoke-Test prüft dann nur per HTTP."
rm -f "$BIN/tw-apex-browsercheck" "$BIN/tw-container-smoke" "$BIN/tw-design-render"
