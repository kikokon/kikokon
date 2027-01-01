#!/usr/bin/env bash
set -euo pipefail

name=cargo-deny-0.22.3-x86_64-unknown-linux-musl
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
curl -fsSLo "$archive" "https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3/$name.tar.gz"
printf 'f035cdae94653ba549241b4ef9e442b35649e9f7f5c1ee462381571763a9ff8c  %s\n' "$archive" | sha256sum -c -
tar -xzf "$archive" -C "$1" --strip-components=1 "$name/cargo-deny"
