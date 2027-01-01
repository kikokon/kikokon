#!/bin/sh
# KIKokon mit Podman betreiben, ohne Root-Rechte. Anleitung: docs/installation/podman.md
#   sh deploy/podman/kikokon.sh build | start | forgejo | worker | backup | restore DATEI
# Eigene Werte und Sicherungen liegen neben dem Klon in ../kikokon-config (änderbar mit KIKOKON_CONFIG_DIR).
set -eu
umask 077
case ${2:-} in
    "" | /*) backup_file=${2:-} ;;
    *) backup_file=$PWD/$2 ;;
esac
cd "$(dirname "$0")/../.."
config=${KIKOKON_CONFIG_DIR:-../kikokon-config}
env_file=$config/kikokon.env
# Feste Adresse des Backends: Die Oberfläche findet es so auch nach einem Neustart wieder.
subnet=10.89.87.0/24
backend_ip=10.89.87.10
# Forgejo 15 mit Langzeitpflege, für x86-64 und ARM64
forgejo_image=codeberg.org/forgejo/forgejo@sha256:976f532ed1953db0464b45f7efacaf5a28da77b57cd2ce56fb5c00a4bc2d8507
forgejo_url=http://kikokon-forgejo:3000
forgejo_user=kikokon-admin

fail() {
    echo "Abbruch: $*" >&2
    exit 1
}

value() {
    sed -n "s/^$1=//p" "$env_file" | tail -n 1
}

random() {
    openssl rand -hex "$1"
}

build() {
    name=$1
    shift
    podman build --format docker -t "localhost/$name:neu" "$@"
}

# Erst wenn alle Images gebaut sind: Der bisherige Stand bleibt für den Rückweg als „vorher“ erhalten.
activate() {
    for name in "$@"; do
        new=$(podman image inspect --format '{{.Id}}' "localhost/$name:neu")
        old=$(podman image inspect --format '{{.Id}}' "localhost/$name:latest" 2> /dev/null || true)
        if [ -n "$old" ] && [ "$old" != "$new" ]; then
            podman tag "localhost/$name:latest" "localhost/$name:vorher"
        fi
        podman tag "localhost/$name:neu" "localhost/$name:latest"
    done
}

build_kikokon() {
    build kikokon-backend --build-context doctor=tools/kikokon-doctor -f docker/backend.Dockerfile backend
    build kikokon-frontend -f docker/frontend.Dockerfile .
    activate kikokon-backend kikokon-frontend
}

create_env() {
    mkdir -p "$config"
    [ ! -f "$env_file" ] || return 0
    # Einzeln zugewiesen: So bricht das Skript ab, wenn openssl fehlt, statt leere Schlüssel zu schreiben.
    django_key=$(random 50)
    secrets_key=$(random 32)
    webhook_secret=$(random 32)
    cat > "$env_file" <<EOF
# KIKOKON_SECRETS_KEY verschlüsselt gespeicherte Zugangsdaten: getrennt aufbewahren und nicht ändern.
DJANGO_SECRET_KEY=$django_key
KIKOKON_SECRETS_KEY=$secrets_key
WEBHOOK_SECRET=$webhook_secret
# Namen und Adressen, unter denen KIKokon im Browser geöffnet wird, durch Komma getrennt
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
# 127.0.0.1 = nur dieser Rechner. Erst nach dem Anlegen des Admin-Kontos auf 0.0.0.0 stellen.
KIKOKON_BIND_HOST=127.0.0.1
KIKOKON_PORT=8080
EOF
    echo "Angelegt: $env_file"
}

wait_for_backend() {
    echo "Warte auf das Backend. Beim ersten Start dauert das bis zu einer Minute."
    tries=150
    until podman exec kikokon-backend curl -fsS -o /dev/null http://localhost:8000/api/v1/health 2> /dev/null; do
        tries=$((tries - 1))
        [ "$tries" -gt 0 ] || fail "Das Backend antwortet nicht. Den Grund zeigt: podman logs kikokon-backend"
        sleep 2
    done
}

create_network() {
    podman network exists kikokon || podman network create --subnet "$subnet" kikokon > /dev/null
}

start_kikokon() {
    for image in kikokon-backend kikokon-frontend; do
        podman image exists "localhost/$image:latest" || fail "Das Image $image fehlt. Zuerst: sh deploy/podman/kikokon.sh build"
    done
    create_env
    create_network
    podman run -d --replace --name kikokon-backend --restart always --stop-timeout 30 \
        --network kikokon --ip "$backend_ip" --security-opt no-new-privileges \
        --env-file "$env_file" -e KIKOKON_PROFILE=heimserver -e DJANGO_DEBUG=False \
        -v kikokon_data:/app/data \
        --health-cmd "curl -f http://localhost:8000/api/v1/health" --health-interval 30s --health-start-period 60s \
        localhost/kikokon-backend:latest > /dev/null
    wait_for_backend
    bind=$(value KIKOKON_BIND_HOST)
    port=$(value KIKOKON_PORT)
    podman run -d --replace --name kikokon-frontend --restart always \
        --network kikokon --security-opt no-new-privileges \
        -e BACKEND_UPSTREAM=http://kikokon-backend:8000 -p "${bind:-127.0.0.1}:${port:-8080}:8080" \
        localhost/kikokon-frontend:latest > /dev/null
    echo "KIKokon läuft: http://localhost:${port:-8080}/"
    podman exec kikokon-backend python manage.py write_protection --setup-code
}

ask() {
    printf '%s: ' "$1" >&2
    IFS= read -r answer || true
    [ -n "$answer" ] || fail "$1 fehlt."
}

ask_secret() {
    ! podman secret inspect "$1" > /dev/null 2>&1 || return 0
    # Ohne Terminal (Eingabe aus einer Datei) gibt es nichts auszublenden.
    if [ -t 0 ]; then
        trap 'stty echo; exit 1' INT TERM
        stty -echo
    fi
    printf '%s (Eingabe bleibt unsichtbar): ' "$2" >&2
    IFS= read -r answer || true
    if [ -t 0 ]; then
        stty echo
        trap - INT TERM
    fi
    echo >&2
    [ -n "$answer" ] || fail "$2 fehlt."
    printf '%s' "$answer" | podman secret create "$1" - > /dev/null
}

in_forgejo() {
    podman exec kikokon-forgejo forgejo admin user "$@"
}

forgejo_token() {
    token=$(in_forgejo generate-access-token --username "$forgejo_user" --token-name "$1-$(date +%s)" --scopes "$2" --raw | tail -n 1)
    case $token in
        "" | *[!A-Za-z0-9]*) fail "Forgejo hat kein Zugangstoken geliefert." ;;
    esac
}

start_forgejo() {
    create_env
    configured=$(value FORGEJO_BASE_URL)
    if [ -n "$configured" ] && [ "$configured" != "$forgejo_url" ]; then
        fail "In $env_file steht schon ein anderer Git-Server: $configured"
    fi
    if [ -z "$(value FORGEJO_SECRET_KEY)" ]; then
        secret=$(random 32)
        echo "FORGEJO_SECRET_KEY=$secret" >> "$env_file"
    fi
    create_network
    # Der Schlüssel geht über die Umgebung, damit er nicht in der Prozessliste steht.
    FORGEJO__security__SECRET_KEY=$(value FORGEJO_SECRET_KEY)
    export FORGEJO__security__SECRET_KEY
    podman run -d --replace --name kikokon-forgejo --restart always \
        --network kikokon --security-opt no-new-privileges \
        -e FORGEJO__security__SECRET_KEY -e FORGEJO__security__INSTALL_LOCK=true \
        -e FORGEJO__server__ROOT_URL="$forgejo_url/" -e FORGEJO__server__DISABLE_SSH=true \
        -e FORGEJO__service__DISABLE_REGISTRATION=true -e FORGEJO__webhook__ALLOWED_HOST_LIST=external,kikokon-backend \
        -v kikokon_forgejo:/var/lib/gitea -p 127.0.0.1:3000:3000 "$forgejo_image" > /dev/null
    echo "Warte auf Forgejo."
    tries=60
    until podman exec kikokon-forgejo curl -fsS -o /dev/null http://localhost:3000/api/healthz 2> /dev/null; do
        tries=$((tries - 1))
        [ "$tries" -gt 0 ] || fail "Forgejo antwortet nicht. Den Grund zeigt: podman logs kikokon-forgejo"
        sleep 2
    done
    if ! in_forgejo list | grep -q " $forgejo_user "; then
        # Die E-Mail-Adresse ist Pflicht und lässt sich später im Profil ändern.
        in_forgejo create --admin --username "$forgejo_user" --email "$forgejo_user@kikokon.invalid" --random-password
        echo "Notiere das Startpasswort (random password) von $forgejo_user. Es erscheint nur dieses eine Mal."
    fi
    if [ -z "$(value FORGEJO_API_TOKEN)" ]; then
        forgejo_token kikokon write:repository,write:issue,write:organization
        printf 'FORGEJO_BASE_URL=%s\nFORGEJO_API_TOKEN=%s\n' "$forgejo_url" "$token" >> "$env_file"
    fi
    if [ -z "$(value KIKOKON_WORKER_GIT_HOSTS)" ]; then
        forgejo_token worker write:repository
        podman secret rm kikokon_git_token > /dev/null 2>&1 || true
        printf '%s' "$token" | podman secret create kikokon_git_token - > /dev/null
        printf 'KIKOKON_WORKER_GIT_HOSTS=%s\nKIKOKON_WORKER_GIT_USER=%s\n' "$forgejo_url" "$forgejo_user" >> "$env_file"
    fi
    start_kikokon
    echo "Forgejo läuft: $forgejo_url/ (vorher den Namen in der hosts-Datei eintragen, siehe Anleitung)"
}

start_worker() {
    [ -f "$env_file" ] || fail "KIKokon ist noch nicht eingerichtet. Zuerst: sh deploy/podman/kikokon.sh start"
    [ -f "$config/providers.json" ] || fail "$config/providers.json fehlt. Ein Beispiel steht in docs/installation/podman.md."
    if [ -z "$(value KIKOKON_WORKER_GIT_HOSTS)" ]; then
        ask "Adresse des Git-Servers, z. B. https://git.example.org"
        host=$answer
        ask "Git-Konto des Workers"
        printf 'KIKOKON_WORKER_GIT_HOSTS=%s\nKIKOKON_WORKER_GIT_USER=%s\n' "$host" "$answer" >> "$env_file"
    fi
    ask_secret kikokon_git_token "Git-Token"
    ask_secret kikokon_modell_schluessel "Modellschlüssel"
    if [ -z "$(value WORKER_TOKEN)" ]; then
        token=$(random 32)
        printf 'WORKER_HOST=kikokon-worker\nWORKER_TOKEN=%s\n' "$token" >> "$env_file"
    fi
    build kikokon-worker worker
    activate kikokon-worker
    # Secrets statt eingebundener Dateien: So spielen Ordnerfreigaben und SELinux keine Rolle.
    podman rm -f kikokon-worker > /dev/null 2>&1 || true
    podman secret rm kikokon_worker_token > /dev/null 2>&1 || true
    podman secret rm kikokon_providers > /dev/null 2>&1 || true
    printf '%s' "$(value WORKER_TOKEN)" | podman secret create kikokon_worker_token - > /dev/null
    podman secret create kikokon_providers "$config/providers.json" > /dev/null
    # Zuerst das Backend: Es liest Adresse und Token des Workers nur beim Start.
    start_kikokon
    podman run -d --replace --name kikokon-worker --restart always --stop-timeout 45 \
        --network kikokon --read-only --tmpfs /tmp:size=1g --cap-drop ALL --security-opt no-new-privileges \
        -v kikokon_worker:/work \
        -e KIKOKON_WORKER_PROVIDERS_FILE=/etc/kikokon/providers.json \
        -e KIKOKON_WORKER_GIT_HOSTS="$(value KIKOKON_WORKER_GIT_HOSTS)" \
        -e KIKOKON_WORKER_GIT_USER="$(value KIKOKON_WORKER_GIT_USER)" \
        --secret kikokon_providers,target=/etc/kikokon/providers.json,mode=0444 \
        --secret kikokon_worker_token,type=env,target=KIKOKON_WORKER_TOKEN \
        --secret kikokon_git_token,type=env,target=KIKOKON_WORKER_GIT_TOKEN \
        --secret kikokon_modell_schluessel,type=env,target=MODELL_SCHLUESSEL \
        localhost/kikokon-worker:latest > /dev/null
    echo "Der Worker läuft. Jetzt in KIKokon eintragen und das Profil anlegen, siehe docs/installation/podman.md, Abschnitt 5"
}

in_data() {
    podman run --rm -i --network none -v kikokon_data:/data --entrypoint sh localhost/kikokon-backend:latest -c "$1"
}

backup() {
    podman volume exists kikokon_data || fail "Es gibt noch keine Daten."
    file=$config/kikokon-$(date +%Y-%m-%d-%H%M%S).tar.gz
    podman stop kikokon-backend > /dev/null 2>&1 || true
    # Auch nach einem Fehler soll KIKokon wieder laufen.
    trap 'podman start kikokon-backend > /dev/null 2>&1 || true' EXIT
    if ! in_data 'tar -C /data -czf - .' < /dev/null > "$file.teil" || ! gzip -t < "$file.teil"; then
        rm -f "$file.teil"
        fail "Die Sicherung ist fehlgeschlagen."
    fi
    mv "$file.teil" "$file"
    echo "Gesichert: $file"
}

restore() {
    source=$1
    if ! gzip -t < "$source" || ! tar -tzf "$source" ./db.sqlite3 > /dev/null 2>&1; then
        fail "$source ist keine Sicherung von KIKokon."
    fi
    file=
    if podman volume exists kikokon_data; then
        echo "Der jetzige Stand wird vorher gesichert und dann ersetzt."
        backup
    fi
    if ! in_data 'find /data -mindepth 1 -delete && tar -C /data -xzf -' < "$source"; then
        # Nicht starten: Auf einem halben Stand legte das Backend eine neue Datenbank an.
        trap - EXIT
        fail "Zurückspielen fehlgeschlagen, das Backend bleibt aus. ${file:+Der vorige Stand liegt in $file.}"
    fi
    start_kikokon
    echo "Zurückgespielt: $source"
}

command -v podman > /dev/null || fail "Podman ist nicht installiert."
case "${1:-}" in
    build) build_kikokon ;;
    start) start_kikokon ;;
    forgejo) start_forgejo ;;
    worker) start_worker ;;
    backup) backup ;;
    restore)
        [ -f "$backup_file" ] || fail "Datei fehlt. Aufruf: sh deploy/podman/kikokon.sh restore DATEI"
        restore "$backup_file"
        ;;
    *) fail "Aufruf: sh deploy/podman/kikokon.sh build | start | forgejo | worker | backup | restore DATEI" ;;
esac
