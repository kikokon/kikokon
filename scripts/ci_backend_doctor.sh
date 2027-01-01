#!/usr/bin/env bash
# Vergleich der unkomprimierten Docker-Image-Größen pro Architektur.
set -euo pipefail

container=
images=()
prefix="kikokon-doctor-ci:${GITHUB_RUN_ID:-local}-$$-$RANDOM"
cleanup() {
  if [[ -n "$container" ]]; then docker rm -f "$container" >/dev/null; fi
  if (( ${#images[@]} )); then docker image rm "${images[@]}" >/dev/null; fi
}
trap cleanup EXIT

build() {
  # Ohne Cache würde jeder Lauf die arm64-Pakete unter QEMU neu installieren und kikokon neu übersetzen.
  local source cache=()
  while IFS= read -r source; do
    if [[ -n "$source" ]]; then cache+=(--cache-from "$source"); fi
  done <<< "${BACKEND_CACHE_FROM:-}"
  docker buildx build --load --provenance=false --platform "linux/$arch" \
    "${cache[@]}" \
    --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile \
    --build-arg "CI_COMMIT_SHA=${GITHUB_SHA:-}" --tag "$1" "${@:2}" backend
  images+=("$1")
}

doctor_check='
import json
import platform
import shutil
import subprocess
import sys

for tool in ("cargo", "rustc", "rustup", "zig", "gcc", "ld"):
    if shutil.which(tool):
        raise SystemExit(f"Build-Werkzeug im Laufzeit-Image: {tool}")

if sys.argv[1] == "arm64":
    machine = platform.machine()
    if machine != "aarch64":
        raise SystemExit(f"arm64: aarch64 erwartet, {machine} erhalten")
    subprocess.run(["kikokon", "--version"], check=True)

# Ohne Docker und UI bleiben einzelne Punkte nicht prüfbar (Vertrag: Exit-Code 3).
result = subprocess.run(["kikokon", "doctor", "check", "--json"], stdout=subprocess.PIPE)
report = json.loads(result.stdout)
if result.returncode not in (0, 3) or report["exit_code"] != result.returncode:
    raise SystemExit("kikokon doctor check fehlgeschlagen: " + json.dumps(report))

if sys.argv[1] == "arm64":
    print("arm64: aarch64, kikokon doctor check liefert gültiges JSON")
elif any(p["id"] == "backend" and p["stufe"] == "ok" for p in report["punkte"]):
    print("kikokon doctor check: Backend OK")
else:
    raise SystemExit("kikokon doctor check fehlgeschlagen: " + json.dumps(report))
'

# Kein Schlüssel und keine Protokolle im Image; das arm64-Archiv liest das native Image, nicht QEMU.
clean_code=$(cat scripts/ci_image_clean.py)
check_clean() {
  docker save "$1" | docker run --rm --interactive --network none --platform linux/amd64 --entrypoint python \
    "$checker" -c "$clean_code"
}

checker=
for arch in amd64 arm64; do
  base="$prefix-$arch-base"
  build "$base" --target backend-base
  if [[ ${1:-} == --reuse-scan-images ]]; then
    image="kikokon-scan/backend:$arch"
  else
    image="$prefix-$arch"
    build "$image"
  fi
  checker=${checker:-$image}
  check_clean "$image"
  before=$(docker image inspect --format '{{.Size}}' "$base")
  after=$(docker image inspect --format '{{.Size}}' "$image")
  if (( after <= before )); then
    printf '%s: Ungültige Image-Größen (%s, %s Byte)\n' "$arch" "$before" "$after" >&2
    exit 1
  fi
  LC_ALL=C awk -v arch="$arch" -v before="$before" -v after="$after" 'BEGIN {
    printf "%s: Zusatzgröße %.2f MiB (ohne %d Byte, mit %d Byte)\n", arch, (after-before)/1048576, before, after
  }'

  # Unter QEMU dauern die Backend-Migrationen länger als das HTTP-Zeitlimit.
  if [[ $arch == arm64 ]]; then
    docker run --rm --network none --platform "linux/$arch" --entrypoint python \
      -e KIKOKON_DOCKER_URL= -e KIKOKON_HEALTH_URL= "$image" -c "$doctor_check" "$arch"
    continue
  fi

  health=http://127.0.0.1:8000/api/v1/health
  container=$(docker run --detach --network none --platform "linux/$arch" \
    -e DJANGO_DEBUG=True -e DJANGO_ALLOWED_HOSTS=127.0.0.1 \
    -e KIKOKON_DOCKER_URL= -e "KIKOKON_HEALTH_URL=$health" "$image")
  status=$(docker exec "$container" curl --silent --show-error --retry 60 --retry-delay 2 \
    --retry-connrefused --max-time 5 --output /dev/null --write-out '%{http_code}' "$health")
  if [[ $status != 200 ]]; then
    printf '%s: /api/v1/health liefert HTTP %s\n' "$arch" "$status" >&2
    exit 1
  fi
  printf '%s: /api/v1/health liefert HTTP 200\n' "$arch"
  docker exec "$container" python -c "$doctor_check" "$arch"
  docker rm -f "$container" >/dev/null
  container=
done
