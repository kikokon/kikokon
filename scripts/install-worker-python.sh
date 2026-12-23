#!/usr/bin/env bash
# TW-317: Python 3.12 (inkl. ensurepip/venv) für die Codex-Prüfumgebung auf dem Worker, ohne sudo.
#
# Läuft idempotent als User runner über scripts/imac-worker-self-update.sh.
# Ziel: $TW_TOOLS_DIR/python-3.12 (Symlink $TW_TOOLS_DIR/python -> python-3.12).
set -euo pipefail

TOOLS="${TW_TOOLS_DIR:-/home/runner/opt}"
case "$(uname -m)" in
  x86_64) arch=x86_64 ;;
  aarch64) arch=aarch64 ;;
  *) echo "Python-Toolchain: nicht unterstützte Architektur $(uname -m)" >&2; exit 1 ;;
esac

# CI verwendet ein festes Release samt architekturspezifischer Archiv-Prüfsumme.
# Der Worker kann weiterhin unabhängig davon seine lokale Python-Installation pflegen.
if [ "${TW_PYTHON_PINNED:-0}" = "1" ]; then
  pinned_release="20261215"
  pinned_version="3.12.16"
  case "$arch" in
    x86_64) TW_PYTHON_SHA256="bcf13b51a5db1de95ae4e72498c0d46f14dd79a7fee55b58cb7f4166687b9093" ;;
    aarch64) TW_PYTHON_SHA256="71bdb4f0109369e12e46517eaf12b0b665164afa7742845e7bca9344ae66e7ae" ;;
  esac
  TW_PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${pinned_release}/cpython-${pinned_version}+${pinned_release}-${arch}-unknown-linux-gnu-install_only.tar.gz"
fi

has_valid_python312() {
  local py="$TOOLS/python/bin/python3"
  if [ "${TW_PYTHON_PINNED:-0}" = "1" ]; then
    [ "$(cat "$TOOLS/python/.tw-archive-sha256" 2>/dev/null || true)" = "$TW_PYTHON_SHA256" ] \
      && [ "$("$py" --version 2>/dev/null || true)" = "Python $pinned_version" ] || return 1
  fi
  [ -x "$py" ] \
    && [[ "$("$py" --version 2>/dev/null || true)" =~ ^Python\ 3\.12(\.|$) ]] \
    && "$py" -m ensurepip --version >/dev/null 2>&1 \
    && "$py" -m venv --help >/dev/null 2>&1
}

if [ "${TW_PYTHON_FORCE:-0}" != "1" ] && has_valid_python312; then
  exit 0
fi

mkdir -p "$TOOLS"
exec 9>"$TOOLS/.python.lock"
flock -w 60 9

if [ "${TW_PYTHON_FORCE:-0}" != "1" ] && has_valid_python312; then
  exit 0
fi

tmp="$(mktemp -d "$TOOLS/.python-XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

if [ -n "${TW_PYTHON_URL:-}" ] && [ -n "${TW_PYTHON_SHA256:-}" ]; then
  py_url="$TW_PYTHON_URL"
  py_sum="$TW_PYTHON_SHA256"
else
  release_json="${TW_PYTHON_RELEASE_JSON:-https://raw.githubusercontent.com/astral-sh/python-build-standalone/latest-release/latest-release.json}"
  curl -fsS --max-time 30 -o "$tmp/release.json" "$release_json"
  prefix="$(python3 -I - "$tmp/release.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    print(json.load(fh)["asset_url_prefix"])
PY
  )"
  [[ "$prefix" == https://github.com/astral-sh/python-build-standalone/releases/download/* ]]
  curl -fsSL --max-time 30 -o "$tmp/SHA256SUMS" "$prefix/SHA256SUMS"
  read -r py_sum py_file < <(python3 -I - "$tmp/SHA256SUMS" "$arch" <<'PY'
import re, sys
sums_path, arch = sys.argv[1:3]
pattern = re.compile(
    rf"^([0-9a-f]{{64}})\s+(cpython-3\.12\.(\d+)\+[^-]+-{re.escape(arch)}-unknown-linux-gnu-install_only\.tar\.gz)$"
)
matches = []
with open(sums_path, encoding="utf-8") as fh:
    for line in fh:
        m = pattern.match(line.strip())
        if m:
            matches.append((int(m.group(3)), m.group(1), m.group(2)))
if not matches:
    sys.exit("Kein passendes Python-3.12-Archiv in SHA256SUMS gefunden")
matches.sort(reverse=True)
_, digest, filename = matches[0]
print(digest, filename)
PY
  )
  py_url="$prefix/$py_file"
fi

[[ "$py_sum" =~ ^[[:xdigit:]]{64}$ ]]
if [ -z "${TW_PYTHON_URL:-}" ]; then
  [[ "$py_url" == https://* ]]
fi

curl -fsSL --max-time 600 -o "$tmp/python.tar.gz" "$py_url"
printf '%s  %s\n' "$py_sum" "$tmp/python.tar.gz" | sha256sum --check --quiet

mkdir "$tmp/python"
tar -xzf "$tmp/python.tar.gz" -C "$tmp/python" --strip-components=1

py_ver="$("$tmp/python/bin/python3" --version)"
[[ "$py_ver" =~ ^Python\ 3\.12(\.|$) ]]
"$tmp/python/bin/python3" -m ensurepip --version >/dev/null
"$tmp/python/bin/python3" -m venv "$tmp/smoke-venv"
"$tmp/smoke-venv/bin/python" --version >/dev/null
"$tmp/smoke-venv/bin/pip" --version >/dev/null
rm -rf "$tmp/smoke-venv"

py_dir="python-3.12"
printf '%s\n' "${py_ver#Python }" > "$tmp/python/.tw-version"
printf '%s\n' "$py_sum" > "$tmp/python/.tw-archive-sha256"
rm -rf "$TOOLS/${py_dir}.old"
[ -d "$TOOLS/$py_dir" ] && mv "$TOOLS/$py_dir" "$TOOLS/${py_dir}.old"
mv -T "$tmp/python" "$TOOLS/$py_dir"
rm -rf "$TOOLS/${py_dir}.old"

if [ "$(readlink "$TOOLS/python" || true)" != "$py_dir" ]; then
  ln -s "$py_dir" "$tmp/current-python"
  mv -Tf "$tmp/current-python" "$TOOLS/python"
fi

echo "Python-Toolchain bereit ($py_ver, ensurepip/venv geprüft)."
