#!/usr/bin/env bash
# Secret-Scan ueber Git-Aenderungen mit gitleaks in fest gepinnter Version (TW-397).
#
# Laedt das gitleaks-Binary bei Bedarf einmalig in den Cache, prueft die SHA-256-Pruefsumme
# und scannt den relevanten Commit-Bereich (PR-Diff, Push-Bereich oder Branch-Diff gegen main).
# Bricht bei Funden ab; im Log erscheinen ausschliesslich die Fundstellen.
# --all-history prueft alle erreichbaren Commits inkl. Merge-Diffs und verwendet
# die begruendeten historischen Ausnahmen (TW-436).
set -euo pipefail

# Aeltere Versionen brechen bei leeren Listen ab. macOS liefert nur Bash 3.2 mit.
if [ "${BASH_VERSINFO[0]}" -lt 4 ] || { [ "${BASH_VERSINFO[0]}" -eq 4 ] && [ "${BASH_VERSINFO[1]}" -lt 4 ]; }; then
  echo "Fehler: Der Secret-Scan braucht Bash 4.4 oder neuer, gefunden: ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}. Es wurde nichts geprueft. Unter macOS hilft: brew install bash" >&2
  exit 2
fi

GITLEAKS_VERSION="8.30.1"
GITLEAKS_SHA256_X64="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
GITLEAKS_SHA256_ARM64="e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080"
GITLEAKS_SHA256_DARWIN_X64="dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709"
GITLEAKS_SHA256_DARWIN_ARM64="b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5"
ZERO_SHA="0000000000000000000000000000000000000000"

REPO="."
EXPLICIT_RANGE=""
GITLEAKS_BIN=""
CACHE_DIR="${GITLEAKS_CACHE_DIR:-${HOME:-/tmp}/.cache/gitleaks}"
PRINT_RANGE_ONLY=0
ALL_HISTORY=0
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --repo)
      REPO="$2"
      shift 2
      ;;
    --range)
      EXPLICIT_RANGE="$2"
      shift 2
      ;;
    --gitleaks-bin)
      GITLEAKS_BIN="$2"
      shift 2
      ;;
    --cache-dir)
      CACHE_DIR="$2"
      shift 2
      ;;
    --print-range-only)
      PRINT_RANGE_ONLY=1
      shift
      ;;
    --all-history)
      ALL_HISTORY=1
      shift
      ;;
    -h|--help)
      echo "Verwendung: $0 [--repo PFAD] [--range GIT-BEREICH | --all-history] [--gitleaks-bin PFAD] [--cache-dir PFAD] [--print-range-only]"
      exit 0
      ;;
    *)
      echo "Unbekannte Option: $1" >&2
      exit 2
      ;;
  esac
done

commit_exists() {
  local sha="$1"
  [ -n "$sha" ] && [ "$sha" != "$ZERO_SHA" ] && git -C "$REPO" cat-file -e "${sha}^{commit}" 2>/dev/null
}

resolve_log_opts() {
  if [ "$ALL_HISTORY" -eq 1 ]; then
    printf '%s' '--all --full-history -m'
    return 0
  fi
  if [ -n "$EXPLICIT_RANGE" ]; then
    printf '%s' "$EXPLICIT_RANGE"
    return 0
  fi

  local event_name="${EVENT_NAME:-${GITHUB_EVENT_NAME:-}}"
  local base_sha="${BASE_SHA:-}"
  local head_sha="${HEAD_SHA:-}"
  local base_ref="${BASE_REF:-${GITHUB_BASE_REF:-}}"
  local before_sha="${BEFORE_SHA:-}"
  local commit_sha="${COMMIT_SHA:-${GITHUB_SHA:-}}"
  local ref_name="${REF_NAME:-${GITHUB_REF_NAME:-}}"

  if [ "$event_name" = "pull_request" ]; then
    if [ -n "$base_sha" ] && [ -n "$head_sha" ]; then
      if ! commit_exists "$base_sha" || ! commit_exists "$head_sha"; then
        git -C "$REPO" fetch --no-tags --quiet origin "$base_sha" "$head_sha" 2>/dev/null || true
      fi
      if commit_exists "$base_sha" && commit_exists "$head_sha"; then
        printf '%s..%s' "$base_sha" "$head_sha"
        return 0
      fi
    fi
    if [ -n "$base_ref" ]; then
      if ! commit_exists "origin/${base_ref}"; then
        git -C "$REPO" fetch --no-tags --quiet origin "$base_ref" 2>/dev/null || true
      fi
      if commit_exists "origin/${base_ref}"; then
        local merge_base
        merge_base="$(git -C "$REPO" merge-base "origin/${base_ref}" HEAD 2>/dev/null || true)"
        if [ -n "$merge_base" ]; then
          printf '%s..HEAD' "$merge_base"
          return 0
        fi
      fi
    fi
  fi

  if [ "$event_name" = "push" ]; then
    local target="${commit_sha:-HEAD}"
    if ! commit_exists "$target"; then
      target="HEAD"
    fi
    if commit_exists "$before_sha"; then
      if git -C "$REPO" merge-base --is-ancestor "$before_sha" "$target" 2>/dev/null; then
        printf '%s..%s' "$before_sha" "$target"
        return 0
      fi
      local merge_base
      merge_base="$(git -C "$REPO" merge-base "$before_sha" "$target" 2>/dev/null || true)"
      local target_sha
      target_sha="$(git -C "$REPO" rev-parse "$target")"
      if [ -n "$merge_base" ] && [ "$merge_base" != "$target_sha" ]; then
        printf '%s..%s' "$merge_base" "$target"
        return 0
      fi
      printf -- '-n 1 %s' "$target"
      return 0
    fi
  fi

  # Neuer Branch (BEFORE_SHA == 0000...), workflow_dispatch oder lokaler Lauf:
  # Gegen origin/main vergleichen, falls ein anderer Branch geprueft wird.
  if [ -n "$ref_name" ] && [ "$ref_name" != "main" ]; then
    if ! commit_exists "origin/main"; then
      git -C "$REPO" fetch --no-tags --quiet origin main 2>/dev/null || true
    fi
    if commit_exists "origin/main"; then
      local merge_base head_rev
      merge_base="$(git -C "$REPO" merge-base origin/main HEAD 2>/dev/null || true)"
      head_rev="$(git -C "$REPO" rev-parse HEAD)"
      if [ -n "$merge_base" ] && [ "$merge_base" != "$head_rev" ]; then
        printf '%s..HEAD' "$merge_base"
        return 0
      fi
    fi
  fi

  if commit_exists "HEAD~1"; then
    printf 'HEAD~1..HEAD'
  else
    printf -- '-n 1 HEAD'
  fi
}

fail() {
  echo "Fehler: $1 Es wurde nichts geprueft." >&2
  exit 2
}

verify_checksum() {
  if command -v sha256sum >/dev/null; then
    sha256sum -c - >/dev/null 2>&1
  else
    shasum -a 256 -c - >/dev/null 2>&1
  fi
}

ensure_gitleaks_bin() {
  if [ -n "$GITLEAKS_BIN" ]; then
    if [ ! -x "$GITLEAKS_BIN" ]; then
      echo "Fehler: Angegebenes gitleaks-Binary nicht ausfuehrbar: $GITLEAKS_BIN" >&2
      exit 2
    fi
    return 0
  fi

  local cached_dir="${CACHE_DIR}/v${GITLEAKS_VERSION}"
  local cached_bin="${cached_dir}/gitleaks"
  if [ -x "$cached_bin" ]; then
    local installed_ver
    installed_ver="$("$cached_bin" version 2>/dev/null | tr -d 'v\r\n' || true)"
    if [ "$installed_ver" = "$GITLEAKS_VERSION" ]; then
      GITLEAKS_BIN="$cached_bin"
      return 0
    fi
  fi

  local platform target expected_sha
  platform="$(uname -s) $(uname -m)"
  case "$platform" in
    "Linux x86_64"|"Linux amd64")
      target="linux_x64"
      expected_sha="$GITLEAKS_SHA256_X64"
      ;;
    "Linux aarch64"|"Linux arm64")
      target="linux_arm64"
      expected_sha="$GITLEAKS_SHA256_ARM64"
      ;;
    "Darwin x86_64")
      target="darwin_x64"
      expected_sha="$GITLEAKS_SHA256_DARWIN_X64"
      ;;
    "Darwin arm64")
      target="darwin_arm64"
      expected_sha="$GITLEAKS_SHA256_DARWIN_ARM64"
      ;;
    *)
      fail "Nicht unterstuetztes System fuer gitleaks: $platform."
      ;;
  esac
  command -v curl >/dev/null || fail "Zum Herunterladen von gitleaks fehlt curl."
  command -v sha256sum >/dev/null || command -v shasum >/dev/null \
    || fail "Fuer die Pruefsumme fehlt sha256sum oder shasum."

  local archive="gitleaks_${GITLEAKS_VERSION}_${target}.tar.gz"
  local url="https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${archive}"
  local tmp_dir
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir:-}"' EXIT

  echo "Lade gitleaks v${GITLEAKS_VERSION} (${target}) herunter ..."
  curl -fsSL --retry 3 --retry-delay 3 -o "${tmp_dir}/${archive}" "$url" || fail "gitleaks konnte nicht geladen werden."
  echo "${expected_sha}  ${tmp_dir}/${archive}" | verify_checksum || fail "Die Pruefsumme von ${archive} stimmt nicht."
  tar -xzf "${tmp_dir}/${archive}" -C "$tmp_dir" gitleaks || fail "Das Archiv ${archive} ist nicht lesbar."
  chmod +x "${tmp_dir}/gitleaks"
  "${tmp_dir}/gitleaks" version >/dev/null 2>&1 || fail "Das geladene gitleaks startet nicht auf diesem System ($platform)."

  mkdir -p "$cached_dir"
  mv "${tmp_dir}/gitleaks" "${cached_bin}.tmp.$$"
  mv "${cached_bin}.tmp.$$" "$cached_bin"
  rm -rf "$tmp_dir"
  trap - EXIT

  GITLEAKS_BIN="$cached_bin"
}

if [ "$ALL_HISTORY" -eq 1 ]; then
  if [ -n "$EXPLICIT_RANGE" ] || [ "$(git -C "$REPO" rev-parse --is-shallow-repository)" != false ]; then
    echo "Secret-Scan: Vollscan benoetigt eine vollstaendige Git-Historie ohne Bereichseinschraenkung." >&2
    exit 2
  fi
fi

LOG_OPTS="$(resolve_log_opts)"

if [ "$PRINT_RANGE_ONLY" -eq 1 ]; then
  printf '%s\n' "$LOG_OPTS"
  exit 0
fi

# shellcheck disable=SC2086
COMMIT_COUNT="$(git -C "$REPO" rev-list --count $LOG_OPTS)"
if [ "$COMMIT_COUNT" -eq 0 ]; then
  echo "Secret-Scan: Keine neuen Commits im Bereich (${LOG_OPTS}) – uebersprungen."
  exit 0
fi

ensure_gitleaks_bin

echo "Secret-Scan (gitleaks v${GITLEAKS_VERSION}): Pruefe ${COMMIT_COUNT} Commit(s) (${LOG_OPTS}) ..."
umask 077
report_dir="$(mktemp -d)"
trap 'rm -rf "$report_dir"' EXIT

# Auch Diagnoseausgaben koennen Ausschnitte aus Commits enthalten. Nur der
# gefilterte JSON-Bericht darf Fundstellen ausgeben. Exit 3 steht fuer Funde.
scan_rc=0
"$GITLEAKS_BIN" git --no-banner --redact=100 --exit-code=3 \
  --report-format=json --report-path="$report_dir/findings.json" \
  --log-opts="$LOG_OPTS" "$REPO" > /dev/null 2>&1 || scan_rc=$?
if [ "$scan_rc" -ne 0 ] && [ "$scan_rc" -ne 3 ]; then
  echo "Secret-Scan fehlgeschlagen (Scanner-Exit $scan_rc)." >&2
  exit 2
fi

report_args=()
if [ "$ALL_HISTORY" -eq 1 ]; then
  report_args+=(--exceptions "$REPO/.forgejo/secret-scan-exceptions.json")
fi
python3 "$SCRIPT_DIR/ci_secret_report.py" "$report_dir/findings.json" "$scan_rc" "${report_args[@]}"
