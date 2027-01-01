#!/usr/bin/env bash
# Prüft das Worker-Image je Architektur vor dem Veröffentlichen: keine Zugangsdaten, keine privaten Bezüge, kein Claude Code,
# keine Laufzeitdaten. Dazu der Start wie in OpenShift: fremde Benutzer-ID, schreibgeschützt, leerer Datenträger.
# Mit --reuse-scan-images prüft es die vorhandenen Images kikokon-scan/worker:<Architektur>, sonst baut es selbst.
# WORKER_ARCHS="amd64" beschränkt die Prüfung am eigenen Rechner auf eine Architektur.
set -euo pipefail

user=1000680000
patterns="${PRIVATE_PATTERNS:-scripts/public-private-patterns.txt}"
suffix="${GITHUB_RUN_ID:-local}-$$-$RANDOM"
volume="kikokon-worker-ci-$suffix"
tree=$(mktemp -d)
program=$(mktemp)
containers=()
images=()
cleanup() {
  if (( ${#containers[@]} )); then docker rm -f -v "${containers[@]}" >/dev/null 2>&1 || true; fi
  docker volume rm -f "$volume" >/dev/null || true
  if (( ${#images[@]} )); then docker image rm "${images[@]}" >/dev/null || true; fi
  rm -rf "$tree" "$program"
}
trap cleanup EXIT

stop() {
  printf '%s: %s\n' "$arch" "$1" >&2
  exit 1
}

build() {
  local source cache=()
  while IFS= read -r source; do
    if [[ -n "$source" ]]; then cache+=(--cache-from "$source"); fi
  done <<< "${WORKER_CACHE_FROM:-}"
  docker buildx build --load --provenance=false --platform "linux/$arch" "${cache[@]}" \
    --build-arg "CI_COMMIT_SHA=${GITHUB_SHA:-}" -f worker/Dockerfile --tag "$1" worker
  images+=("$1")
}

# Eigene Dateien, Einstellungen und Baubefehle. OpenCode, gitleaks und die Zertifikate kommen unverändert von außen.
check_content() {
  local container path status=0
  rm -rf "${tree:?}"/*
  container=$(docker create --platform "linux/$arch" "$1")
  containers+=("$container")
  for path in /etc /home /root /work /usr/local/bin /usr/share/doc/kikokon-worker; do
    docker cp "$container:$path" "$tree"
  done
  docker cp "$container:/var/lib/dpkg/status" "$tree/dpkg-status"
  docker image inspect "$1" > "$tree/image.json"
  docker history --no-trunc --format '{{.CreatedBy}}' "$1" > "$tree/history.txt"
  chmod -R u+rwX "$tree"
  if [[ -e "$tree/bin/claude" ]]; then stop 'Claude Code darf nicht im Image stehen.'; fi
  if [[ -n "$(find "$tree/work" ! -type d)" ]]; then stop 'Unter /work liegen Dateien.'; fi
  find "$tree" -type l -delete
  rm -rf "$tree/etc/ssl" "$tree/bin/opencode" "$tree/bin/gitleaks"
  # Unveränderte Einstellungen aus Debian-Paketen (Prüfsumme laut dpkg) sind nicht von uns. Eigene und geänderte bleiben.
  awk '$1 ~ "^/etc/" && length($2) == 32 { print $2 "  " substr($1, 2) }' "$tree/dpkg-status" \
    | (cd "$tree" && { md5sum -c 2>/dev/null || true; } | sed -n 's/: OK$//p' | xargs -r -d '\n' rm -f --)
  rm "$tree/dpkg-status"
  mv -f "$tree/bin/kikokon-worker" "$program"

  # gitleaks aus dem Image selbst; das Archiv des anderen Images liest es mit, ohne Emulation. Als root, weil tar sonst die
  # Rechte des Zielordners nicht setzen kann. Code 10 steht nur für Funde.
  tar -C "$tree" -c . | docker run --rm --interactive --network none --user 0 --tmpfs /pruefung --entrypoint sh "$checker" -c \
    'tar -x --no-same-owner -C /pruefung -f - || exit 90; gitleaks dir --no-banner --redact --exit-code 10 /pruefung' || status=$?
  case $status in
    0) ;;
    10) stop 'gitleaks meldet Zugangsdaten im Image.' ;;
    *) stop "gitleaks konnte das Image nicht prüfen (Code $status)." ;;
  esac
  # Vom Programm nur lesbare Zeichenketten: In Maschinencode ergäben kurze Muster Zufallstreffer.
  LC_ALL=C grep -aoE '[[:print:]]{8,}' "$program" > "$tree/programm.txt"
  if [[ -f "$patterns" ]]; then
    python3 scripts/ci_public_scan.py "$tree" --patterns "$patterns" || stop 'Private Bezüge im Image.'
  else
    printf '%s: Musterliste für private Bezüge fehlt hier, geprüft wird sie im privaten Repository.\n' "$arch"
  fi
  printf '%s: Inhalt geprüft\n' "$arch"
}

check_start() {
  local container output status=0 attempt_name="$volume-zu"
  local options=(--network none --platform "linux/$arch" --user "$user:0" --read-only --tmpfs /tmp --cap-drop ALL
    --security-opt no-new-privileges -v "$volume:/work:nocopy")
  docker volume create "$volume" >/dev/null
  # Ein frischer Datenträger gehört root und ist für andere nicht beschreibbar.
  # Startet der Worker wider Erwarten, darf der Lauf nicht hängen bleiben.
  containers+=("$attempt_name")
  output=$(timeout -k 5 60 docker run --rm --name "$attempt_name" "${options[@]}" "$1" 2>&1) || status=$?
  docker rm -f -v "$attempt_name" >/dev/null 2>&1 || true
  if [[ $status != 2 || $output != *'nicht beschreibbar'* ]]; then
    stop "Meldung „nicht beschreibbar“ mit Code 2 erwartet, erhalten: Code $status, $output"
  fi
  # So übergibt ihn OpenShift: leer, die Gruppe 0 darf schreiben.
  docker run --rm --network none --user 0 -v "$volume:/work:nocopy" --entrypoint chmod "$1" 0770 /work
  container=$(docker run --detach "${options[@]}" "$1")
  containers+=("$container")
  for attempt in $(seq 60); do
    if docker exec "$container" kikokon-worker healthcheck 2>/dev/null; then break; fi
    if [[ $attempt == 60 ]]; then
      docker logs "$container" >&2
      stop 'Der Worker wird nicht bereit.'
    fi
    sleep 1
  done
  # shellcheck disable=SC2016
  docker exec "$container" sh -euc \
    'for name in home repos state; do test "$(stat -c %u "/work/$name")" = "$1"; done; opencode --version; gitleaks version' \
    sh "$user" || stop 'Ordner unter /work fehlen, oder ein Programm startet nicht.'
  printf '%s: Start mit fremder Benutzer-ID und leerem Datenträger geprüft\n' "$arch"
}

checker=
for arch in ${WORKER_ARCHS:-amd64 arm64}; do
  if [[ ${1:-} == --reuse-scan-images ]]; then
    image="kikokon-scan/worker:$arch"
  else
    image="kikokon-worker-ci:$suffix-$arch"
    build "$image"
  fi
  checker=${checker:-$image}
  check_content "$image"
  if [[ $arch == arm64 ]]; then
    # Unter QEMU nur, ob das übersetzte Programm läuft: Ohne Worker meldet die Zustandsprüfung einen Fehler.
    status=0
    output=$(docker run --rm --network none --platform linux/arm64 --entrypoint kikokon-worker "$image" healthcheck 2>&1) || status=$?
    if [[ $status != 2 || $output != Fehler:* ]]; then stop "Der Worker läuft nicht: $output"; fi
    printf 'arm64: Programm startet\n'
  else
    check_start "$image"
  fi
done
