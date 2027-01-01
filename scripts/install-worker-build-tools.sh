#!/usr/bin/env bash
# TW-204: Toolchain für Jakarta EE / Angular, ohne sudo. SQLcl behält seine eigene JRE.
set -euo pipefail

TOOLS="${TW_TOOLS_DIR:-/home/runner/opt}"
NODE_VERSION=22.24.0
case "$(uname -m)" in
  x86_64) arch=x64; node_sum=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2 ;;
  aarch64) arch=arm64; node_sum=2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152 ;;
  *) echo "Build-Toolchain: nicht unterstützte Architektur $(uname -m)" >&2; exit 1 ;;
esac

mkdir -p "$TOOLS"
exec 9>"$TOOLS/.build-tools.lock"
flock -w 60 9
tmp="$(mktemp -d "$TOOLS/.build-tools-XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

# Eine Installation wird erst veröffentlicht, wenn Prüfsumme und Binärprüfung grün sind.
for java in 21 17 11 8; do
  if [ -x "$TOOLS/jdk-$java/bin/javac" ]; then continue; fi
  curl -fsS --max-time 30 -o "$tmp/jdk.json" \
    "https://api.adoptium.net/v3/assets/latest/$java/hotspot?architecture=$arch&image_type=jdk&os=linux&vendor=eclipse"
  read -r jdk_url jdk_sum < <(python3 -I - "$tmp/jdk.json" <<'PY'
import json, sys
with open(sys.argv[1]) as source:
    package = json.load(source)[0]["binary"]["package"]
print(package["link"], package["checksum"])
PY
  )
  [[ "$jdk_url" == https://* && "$jdk_sum" =~ ^[[:xdigit:]]{64}$ ]]
  curl -fsSL --max-time 600 -o "$tmp/jdk.tgz" "$jdk_url"
  printf '%s  %s\n' "$jdk_sum" "$tmp/jdk.tgz" | sha256sum --check --quiet
  mkdir "$tmp/jdk"
  tar -xzf "$tmp/jdk.tgz" -C "$tmp/jdk" --strip-components=1
  "$tmp/jdk/bin/java" -version
  # Java 8 meldet die Version auf stderr.
  javac_version="$("$tmp/jdk/bin/javac" -version 2>&1)"
  [[ "$javac_version" =~ ^javac\ (1\.)?$java(\.|$) ]]
  mv -T "$tmp/jdk" "$TOOLS/jdk-$java"
done

node_dir="node-$NODE_VERSION"
if [ ! -x "$TOOLS/$node_dir/bin/node" ] || [ ! -x "$TOOLS/$node_dir/bin/npm" ]; then
  curl -fsSL --max-time 600 -o "$tmp/node.tar.xz" \
    "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-$arch.tar.xz"
  printf '%s  %s\n' "$node_sum" "$tmp/node.tar.xz" | sha256sum --check --quiet
  mkdir "$tmp/node"
  tar -xJf "$tmp/node.tar.xz" -C "$tmp/node" --strip-components=1
  [ "$("$tmp/node/bin/node" --version)" = "v$NODE_VERSION" ]
  PATH="$tmp/node/bin:$PATH" "$tmp/node/bin/npm" --version
  printf '%s\n' "$NODE_VERSION" > "$tmp/node/.tw-version"
  mv -T "$tmp/node" "$TOOLS/$node_dir"
fi
if [ "$(readlink "$TOOLS/node" || true)" != "$node_dir" ]; then
  ln -s "$node_dir" "$tmp/current-node"
  mv -Tf "$tmp/current-node" "$TOOLS/node"
fi

bin="${TW_BIN_DIR:-/home/runner/bin}"
mkdir -p "$bin"
for name in tw-verify-jakarta-angular tw-verify-bestand-eap; do
  verify="$(dirname "$0")/$name"
  if ! cmp -s "$verify" "$bin/$name"; then
    staged="$(mktemp "$bin/.$name-XXXXXX")"
    install -m 0755 "$verify" "$staged"
    mv -Tf "$staged" "$bin/$name"
  fi
done
dummy_check="$(dirname "$0")/tw-dummy-check"
if [ -f "$dummy_check" ] && ! cmp -s "$dummy_check" "$bin/tw-dummy-check"; then
  staged_dummy="$(mktemp "$bin/.tw-dummy-check-XXXXXX")"
  install -m 0755 "$dummy_check" "$staged_dummy"
  mv -Tf "$staged_dummy" "$bin/tw-dummy-check"
fi
device_sim="$(dirname "$0")/tw_device_simulator.py"
if [ -f "$device_sim" ] && ! cmp -s "$device_sim" "$bin/tw_device_simulator.py"; then
  staged_sim="$(mktemp "$bin/.tw-device-sim-XXXXXX")"
  install -m 0644 "$device_sim" "$staged_sim"
  mv -Tf "$staged_sim" "$bin/tw_device_simulator.py"
fi
echo "Build-Toolchain bereit (JDK 8, 11, 17, 21, Node.js $NODE_VERSION)."
