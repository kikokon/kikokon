#!/bin/sh
# Ohne root und ohne freigegebene Ports unter 1024 (OpenShift) kann nginx Port 80 nicht öffnen und bricht ab.
# Nur dort bleibt allein Port 8080. Überall sonst (Compose, Portainer) ändert dieses Skript nichts.
set -eu
conf="${1:-/etc/nginx/conf.d/default.conf}"
limit="$(cat "${2:-/proc/sys/net/ipv4/ip_unprivileged_port_start}" 2>/dev/null || echo 1024)"
if [ "$(id -u)" != 0 ] && [ "$limit" -gt 80 ] && grep -q '^ *listen 80;' "$conf"; then
    sed -i '/^ *listen 80;/d' "$conf"
    echo "nginx-port-80.sh: Port 80 ist hier nicht erlaubt, nginx nutzt nur 8080."
fi
