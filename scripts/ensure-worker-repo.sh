#!/usr/bin/env bash
set -euo pipefail

# Stellt sicher, dass ein Projekt-Repository auf dem Worker (eigener Linux-Host oder OpenShift-Pod)
# unter REPO_PATH geklont und aktuell ist.
# Verwendung:
#   ./scripts/ensure-worker-repo.sh <GIT_URL> <REPO_PATH> [DEFAULT_BRANCH]

GIT_URL="${1:-}"
REPO_PATH="${2:-}"
DEFAULT_BRANCH="${3:-main}"

if [[ -z "$GIT_URL" || -z "$REPO_PATH" ]]; then
  echo "Usage: $0 <GIT_URL> <REPO_PATH> [DEFAULT_BRANCH]" >&2
  exit 1
fi

if [[ -d "$REPO_PATH/.git" ]]; then
  git -C "$REPO_PATH" fetch --prune origin
  if git -C "$REPO_PATH" show-ref --verify --quiet "refs/heads/$DEFAULT_BRANCH"; then
    git -C "$REPO_PATH" checkout "$DEFAULT_BRANCH" >/dev/null 2>&1 || true
    git -C "$REPO_PATH" pull --ff-only origin "$DEFAULT_BRANCH" >/dev/null 2>&1 || true
  fi
  echo "OK: Repository unter $REPO_PATH aktualisiert."
  exit 0
fi

if [[ -e "$REPO_PATH" ]] && [[ -n "$(ls -A "$REPO_PATH" 2>/dev/null || true)" ]]; then
  echo "ERROR: Zielpfad $REPO_PATH existiert bereits und ist kein leeres Verzeichnis / Git-Repo." >&2
  exit 2
fi

mkdir -p "$(dirname "$REPO_PATH")"
git clone "$GIT_URL" "$REPO_PATH"
echo "OK: Repository von $GIT_URL nach $REPO_PATH geklont."
