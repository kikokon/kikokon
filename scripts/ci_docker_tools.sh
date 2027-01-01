#!/usr/bin/env bash
# Docker CLI (falls sie auf dem Runner fehlt) und das benötigte Plugin installieren.
set -euo pipefail

DOCKER_CLI_VERSION=28.5.2
BUILDX_VERSION=v0.39.1
COMPOSE_VERSION=v2.40.3
case "$(uname -m)" in
  x86_64|amd64)
    docker_arch=x86_64
    compose_sha=dba9d98e1ba5bfe11d88c99b9bd32fc4a0624a30fafe68eea34d61a3e42fd372
    buildx_arch=amd64
    docker_sha=ea90cfd12e1eeb12aa1c971741adb8bd4ed88e2a574eaac13f5029a1dbc6300d
    buildx_sha=903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4
    ;;
  aarch64|arm64)
    docker_arch=aarch64
    compose_sha=d26373b19e89160546d15407516cc59f453030d9bc5b43ba7faf16f7b4980137
    buildx_arch=arm64
    docker_sha=9e4f82996ab790724094475ebed33a736434bfe5d45231b676fef22ffb80044d
    buildx_sha=05c88e0f9152825e609a1cdb391faf14d5f94d23d071eaecb87bae69d98da8b8
    ;;
  *) echo "Nicht unterstützte Docker-Architektur: $(uname -m)" >&2; exit 1 ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL --retry 3 -o "$tmp/docker.tgz" \
    "https://download.docker.com/linux/static/stable/$docker_arch/docker-$DOCKER_CLI_VERSION.tgz"
  printf '%s  %s\n' "$docker_sha" "$tmp/docker.tgz" | sha256sum -c -
  tar -xzf "$tmp/docker.tgz" -C "$tmp" docker/docker
  install -m 0755 "$tmp/docker/docker" /usr/local/bin/docker
fi

plugin_dir="${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins"
mkdir -p "$plugin_dir"
if [[ ${1:-} == --compose ]]; then
  curl -fsSL --retry 3 -o "$tmp/compose" \
    "https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/docker-compose-linux-$docker_arch"
  printf '%s  %s\n' "$compose_sha" "$tmp/compose" | sha256sum -c -
  install -m 0755 "$tmp/compose" "$plugin_dir/docker-compose"
  docker compose version
  exit 0
fi

# Die Setup-Action verwendet das vorhandene Plugin ohne erneuten Release-Download.
plugin="$plugin_dir/docker-buildx"
if ! printf '%s  %s\n' "$buildx_sha" "$plugin" | sha256sum -c --status -; then
  curl -fsSL --retry 3 -o "$tmp/buildx" \
    "https://github.com/docker/buildx/releases/download/$BUILDX_VERSION/buildx-$BUILDX_VERSION.linux-$buildx_arch"
  printf '%s  %s\n' "$buildx_sha" "$tmp/buildx" | sha256sum -c -
  install -m 0755 "$tmp/buildx" "$plugin"
fi
docker --version
docker buildx version | grep -F " $BUILDX_VERSION "
