#!/usr/bin/env bash
# Startet beide Images unter Linux mit Docker so eingeschränkt wie OpenShift (restricted-v2) und prüft sie von außen:
#   openshift/container-probe.sh <backend-image> <frontend-image>
# Alle Schlüssel sind Wegwerfwerte. Container, Netz und Volume werden am Ende entfernt.
set -euo pipefail

[ $# -eq 2 ] || { echo "Aufruf: $0 <backend-image> <frontend-image>" >&2; exit 2; }
backend_image=$1
frontend_image=$2
name="kikokon-probe-$$"
work="$(mktemp -d)"
uid=1000680000
# Docker gibt in Containern alle Ports frei. Erst mit 1024 gilt für Port 80 dieselbe Sperre wie auf OpenShift.
restricted=(--user "$uid:0" --cap-drop ALL --security-opt no-new-privileges
            --sysctl net.ipv4.ip_unprivileged_port_start=1024)

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        for part in backend frontend compose; do
            echo "--- Log $part"
            docker logs --tail 40 "$name-$part" 2>&1 || true
        done
    fi
    docker rm -f "$name-backend" "$name-frontend" "$name-compose" >/dev/null 2>&1 || true
    docker volume rm "$name" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

random() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }

# code <container> <port> <pfad> [host]: HTTP-Status von außen, 000 ohne Verbindung
code() {
    local address
    address="$(docker port "$1" "$2" 2>/dev/null | head -n 1)" || true
    curl -s -o /dev/null -m 5 -w '%{http_code}' ${4:+-H "Host: $4"} "http://$address$3" || true
}

expect() {
    if [ "$2" != "$3" ]; then
        echo "FEHLER  $1: erwartet $2, erhalten $3"
        exit 1
    fi
    echo "ok      $1: $3"
}

# wait_for <sekunden> <code-argumente…>
wait_for() {
    local limit=$1 start=$SECONDS
    shift
    until [ "$(code "$@")" = 200 ]; do
        if [ "$(docker inspect -f '{{.State.Running}}' "$1")" != true ]; then
            echo "FEHLER  $1 hat sich beendet"
            exit 1
        fi
        if [ $((SECONDS - start)) -ge "$limit" ]; then
            echo "FEHLER  $1 antwortet nach $limit s nicht"
            exit 1
        fi
        sleep 1
    done
    echo "ok      $1 antwortet nach $((SECONDS - start)) s"
}

check_limits() {
    expect "$1: Benutzer und Gruppe" "$uid:0" "$(docker exec "$1" sh -c 'echo "$(id -u):$(id -g)"')"
    expect "$1: Capabilities" 0000000000000000 "$(docker exec "$1" awk '/^CapBnd/ {print $2}' /proc/1/status)"
    expect "$1: no-new-privileges" 1 "$(docker exec "$1" awk '/^NoNewPrivs/ {print $2}' /proc/1/status)"
}

check_backend() {
    wait_for 600 "$name-backend" 8000 /api/v1/health kikokon-backend
    expect "Bereitschaft" 200 "$(code "$name-backend" 8000 /api/v1/health/ready kikokon-backend)"
}

# Werte wie in config-secrets.example.yaml
cat > "$work/env" <<ENV
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=kikokon.example.org,kikokon-backend
CORS_ALLOWED_ORIGINS=https://kikokon.example.org
CSRF_TRUSTED_ORIGINS=https://kikokon.example.org
KIKOKON_PROFILE=organisation
KIKOKON_SECRETS_KEY_FILE=/var/run/secrets/kikokon/secrets.key
DJANGO_SECRET_KEY=$(random)
KIKOKON_API_TOKEN=$(random)
WEBHOOK_SECRET=$(random)
ENV
random > "$work/secrets.key"
chmod 444 "$work/secrets.key"

docker network create "$name" >/dev/null
docker volume create "$name" >/dev/null
# Leerer Datenträger wie ein neues PVC: gehört root, die Gruppe 0 darf schreiben
docker run --rm --user 0 --entrypoint chmod -v "$name:/app/data:nocopy" "$backend_image" 0770 /app/data

echo "== Backend"
docker run -d --name "$name-backend" --network "$name" --network-alias kikokon-backend "${restricted[@]}" \
    --env-file "$work/env" -p 127.0.0.1::8000 -v "$name:/app/data:nocopy" \
    -v "$work/secrets.key:/var/run/secrets/kikokon/secrets.key:ro" "$backend_image" >/dev/null
check_backend
check_limits "$name-backend"
expect "Pod-Adresse als Host" 400 "$(code "$name-backend" 8000 /api/v1/health 192.0.2.10:8000)"
expect "Fremder Host" 400 "$(code "$name-backend" 8000 /api/v1/health fremd.example.com)"
docker restart "$name-backend" >/dev/null
echo "== Backend, zweiter Start mit vorhandener Datenbank"
check_backend

echo "== Frontend"
docker run -d --name "$name-frontend" --network "$name" "${restricted[@]}" \
    -e BACKEND_UPSTREAM=http://kikokon-backend:8000 -p 127.0.0.1::8080 "$frontend_image" >/dev/null
wait_for 60 "$name-frontend" 8080 /
check_limits "$name-frontend"
expect "Ports in nginx" "listen 8080;" "$(docker exec "$name-frontend" grep -o 'listen [0-9]*;' /etc/nginx/conf.d/default.conf)"
docker exec "$name-frontend" wget -q -T 5 -O /dev/null --header 'Host: kikokon-backend' \
    http://kikokon-backend:8000/api/v1/health || {
    echo "FEHLER  Das Frontend erreicht das Backend nicht. Lässt dieser Rechner Verkehr zwischen Containern im Docker-Netz zu?"
    exit 1
}
expect "API über das Frontend" 200 "$(code "$name-frontend" 8080 /api/v1/health kikokon.example.org)"
expect "API mit fremdem Host" 400 "$(code "$name-frontend" 8080 /api/v1/health fremd.example.com)"

echo "== Frontend wie in Compose, ohne Einschränkungen"
docker run -d --name "$name-compose" --network "$name" -e BACKEND_UPSTREAM=http://kikokon-backend:8000 \
    -p 127.0.0.1::80 -p 127.0.0.1::8080 "$frontend_image" >/dev/null
wait_for 60 "$name-compose" 80 /
expect "Port 8080" 200 "$(code "$name-compose" 8080 /)"

echo "Alle Prüfungen bestanden."
