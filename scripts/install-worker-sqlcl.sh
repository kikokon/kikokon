#!/usr/bin/env bash
# TW-177: Java-Laufzeit und Oracle SQLcl für den APEX-Weg auf dem Worker installieren.
#
# Läuft ohne sudo als User runner und ist idempotent: Ist alles da, endet es nach wenigen Millisekunden.
# Aufgerufen von scripts/imac-worker-self-update.sh (nach jedem grünen main-Build) – niemand muss etwas
# in der Shell tun. Kein Java/SQLcl im Backend-Image auf dem Pi; nur hier auf dem Worker.
#
# Ziel (ohne Root-Rechte, /opt gehört root): $TW_TOOLS_DIR (Standard /home/runner/opt)
#   $TW_TOOLS_DIR/jre      Eclipse Temurin JRE 21 (Prüfsumme aus der Adoptium-API)
#   $TW_TOOLS_DIR/sqlcl    Oracle SQLcl (neueste Version, download.oracle.com)
#   /home/runner/bin/tw-sql  Wrapper, der JAVA_HOME setzt
#
# Aktualisierung: SQLcl wird höchstens alle 7 Tage auf eine neue Version geprüft (TW_SQLCL_REFRESH_DAYS).
set -euo pipefail

TOOLS="${TW_TOOLS_DIR:-/home/runner/opt}"
BIN="${TW_BIN_DIR:-/home/runner/bin}"
JRE_MAJOR="${TW_JRE_MAJOR:-21}"
SQLCL_URL="${TW_SQLCL_URL:-https://download.oracle.com/otn_software/java/sqldeveloper/sqlcl-latest.zip}"
REFRESH_DAYS="${TW_SQLCL_REFRESH_DAYS:-7}"
log() { echo "[sqlcl-install $(date '+%F %T')] $*"; }

mkdir -p "$TOOLS" "$BIN"
TMP="$(mktemp -d "$TOOLS/.install-XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# --- Java -------------------------------------------------------------------------------------
if [ ! -x "$TOOLS/jre/bin/java" ]; then
  log "Lade Temurin JRE $JRE_MAJOR …"
  meta="$(curl -fsS -m 30 "https://api.adoptium.net/v3/assets/latest/${JRE_MAJOR}/hotspot?architecture=x64&image_type=jre&os=linux&vendor=eclipse")"
  link="$(printf '%s' "$meta" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["binary"]["package"]["link"])')"
  sum="$(printf '%s' "$meta" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["binary"]["package"]["checksum"])')"
  curl -fsSL -m 600 -o "$TMP/jre.tgz" "$link"
  echo "$sum  $TMP/jre.tgz" | sha256sum -c --quiet -
  mkdir -p "$TMP/jre" && tar -xzf "$TMP/jre.tgz" -C "$TMP/jre" --strip-components=1
  "$TMP/jre/bin/java" -version >/dev/null 2>&1
  rm -rf "$TOOLS/jre.old"; [ -d "$TOOLS/jre" ] && mv "$TOOLS/jre" "$TOOLS/jre.old"
  mv "$TMP/jre" "$TOOLS/jre" && rm -rf "$TOOLS/jre.old"
  log "Java installiert: $("$TOOLS/jre/bin/java" -version 2>&1 | head -1)"
fi

# --- SQLcl ------------------------------------------------------------------------------------
stamp="$TOOLS/sqlcl/.tw-etag"
need=""
if [ ! -x "$TOOLS/sqlcl/bin/sql" ]; then
  need=1
elif [ -z "$(find "$stamp" -mtime -"$REFRESH_DAYS" 2>/dev/null)" ]; then
  remote="$(curl -fsSI -m 20 "$SQLCL_URL" | tr -d '\r' | sed -n 's/^[Ee][Tt]ag: //p' | head -1 || true)"
  if [ -n "$remote" ] && [ "$remote" != "$(cat "$stamp" 2>/dev/null)" ]; then need=1; else touch "$stamp" 2>/dev/null || true; fi
fi
if [ -n "$need" ]; then
  log "Lade SQLcl …"
  etag="$(curl -fsSI -m 20 "$SQLCL_URL" | tr -d '\r' | sed -n 's/^[Ee][Tt]ag: //p' | head -1 || true)"
  curl -fsSL -m 900 -o "$TMP/sqlcl.zip" "$SQLCL_URL"
  python3 -I - "$TMP/sqlcl.zip" "$TMP/x" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
if any(n.startswith("/") or ".." in n.split("/") for n in z.namelist()):
    sys.exit("unsichere Pfade im SQLcl-ZIP")
z.extractall(sys.argv[2])
PY
  chmod +x "$TMP/x/sqlcl/bin/sql"
  JAVA_HOME="$TOOLS/jre" "$TMP/x/sqlcl/bin/sql" -V >/dev/null 2>&1 || { log "!! Neues SQLcl startet nicht – alte Fassung bleibt."; exit 1; }
  printf '%s' "$etag" > "$TMP/x/sqlcl/.tw-etag"
  rm -rf "$TOOLS/sqlcl.old"; [ -d "$TOOLS/sqlcl" ] && mv "$TOOLS/sqlcl" "$TOOLS/sqlcl.old"
  mv "$TMP/x/sqlcl" "$TOOLS/sqlcl" && rm -rf "$TOOLS/sqlcl.old"
fi

# --- Wrapper ----------------------------------------------------------------------------------
cat > "$TMP/tw-sql" <<EOF
#!/usr/bin/env bash
# Von install-worker-sqlcl.sh erzeugt (TW-177). SQLcl mit eigener Java-Laufzeit.
export JAVA_HOME="$TOOLS/jre"
export PATH="\$JAVA_HOME/bin:\$PATH"
exec "$TOOLS/sqlcl/bin/sql" "\$@"
EOF
chmod 0755 "$TMP/tw-sql"
cmp -s "$TMP/tw-sql" "$BIN/tw-sql" || cp "$TMP/tw-sql" "$BIN/tw-sql"
# Prüfbefehl für die Worker-Prüfläufe (verify_runs.apex_validate_commands): apex validate ohne Datenbank
cat > "$TMP/tw-apex-validate" <<'VALIDATE'
#!/usr/bin/env bash
# Von install-worker-sqlcl.sh erzeugt (TW-177). Aufruf im Repo/Worktree: tw-apex-validate <APEXlang-Ordner>
set -uo pipefail
dir="${1:-apex}"
case "$dir" in /*|*..*) echo "tw-apex-validate: ungültiger Ordner '$dir'" >&2; exit 2;; esac
if [ ! -d "$dir" ] || [ -z "$(find "$dir" -type f ! -name .gitkeep -print -quit)" ]; then
  echo "tw-apex-validate: Kein APEXlang im Ordner '$dir' – Prüfung übersprungen."; exit 0
fi
home="$(mktemp -d)"; trap 'rm -rf "$home"' EXIT
out="$(printf 'apex validate -input %s\nexit\n' "$dir" | HOME="$home" "$(dirname "$0")/tw-sql" -S -nohistory /nolog 2>&1)"
code=$?
echo "$out"
if [ $code -ne 0 ] || printf '%s' "$out" | grep -qiE '\b(error|fehler)\b'; then
  echo "tw-apex-validate: apex validate meldet Fehler in '$dir'." >&2; exit 1
fi
printf 'TW_APEX_VALIDATED=%s\n' "$dir"
VALIDATE
chmod 0755 "$TMP/tw-apex-validate"
cmp -s "$TMP/tw-apex-validate" "$BIN/tw-apex-validate" || cp "$TMP/tw-apex-validate" "$BIN/tw-apex-validate"
# TW-199: APEXlang-Metadaten-Abfrage für KI-Läufe
SRC_META="$(cd "$(dirname "$0")" && pwd)/tw-apexlang-meta"
if [ -f "$SRC_META" ]; then
  cmp -s "$SRC_META" "$BIN/tw-apexlang-meta" || { cp "$SRC_META" "$BIN/tw-apexlang-meta"; chmod 0755 "$BIN/tw-apexlang-meta"; }
fi
log "SQLcl bereit: $("$BIN/tw-sql" -V 2>/dev/null | head -1)"
