#!/bin/sh
# Anmelde-Proxy vor dem Frontend (TW-794): Nur mit KIKOKON_LOGIN_PROXY_ENABLED=true reicht nginx Benutzer, Gruppen,
# Kennung, Name, E-Mail und den Nachweis des Proxys ans Backend weiter. Ohne den Schalter bleiben diese Header leer (nginx.conf).
# nginx kennt das Geheimnis nicht. Wer am Proxy vorbei zu nginx kommt, hat keinen Nachweis und wird vom Backend abgewiesen.
# X-KIKokon-Login-Proxy sagt dem Backend, dass die Adresse von nginx allein hier nie genügt.
# Die zweite Datei (Endung .conf) gilt für den ganzen Server: Herkunft über HTTPS und Platz für lange Rollenlisten (TW-854).
set -eu
target="${1:-/etc/nginx/conf.d/login-proxy.inc}"
server="${target%.inc}.conf"

case "${KIKOKON_LOGIN_PROXY_ENABLED:-}" in
    true | True | TRUE | 1 | yes) ;;
    "" | false | False | FALSE | 0 | no)
        rm -f "$target" "$server"
        exit 0
        ;;
    *)
        echo "nginx-login-proxy.sh: KIKOKON_LOGIN_PROXY_ENABLED hat einen unbekannten Wert (erlaubt: true oder false)." >&2
        exit 1
        ;;
esac

# X-Forwarded-Role fehlt hier absichtlich: KIKokon wertet eine Rolle aus einem Header nie aus.
if ! cat > "$target" <<'NGINX'
proxy_set_header X-Forwarded-User $http_x_forwarded_user;
proxy_set_header X-Forwarded-Groups $http_x_forwarded_groups;
proxy_set_header X-Forwarded-Subject $http_x_forwarded_subject;
proxy_set_header X-Forwarded-Name $http_x_forwarded_name;
proxy_set_header X-Forwarded-Email $http_x_forwarded_email;
proxy_set_header X-Forwarded-Participant $http_x_forwarded_participant;
proxy_set_header X-KIKokon-Proxy-Secret $http_x_kikokon_proxy_secret;
proxy_set_header X-KIKokon-Login-Proxy on;
set $forwarded_proto $login_proxy_proto;
NGINX
then
    echo "nginx-login-proxy.sh: KIKOKON_LOGIN_PROXY_ENABLED ist an, aber $target ist nicht beschreibbar." >&2
    exit 1
fi

# 128k je Kopfzeile: Das Cookie von oauth2-proxy enthält das ganze Token und ist deshalb größer als die Rollen selbst.
# Große Puffer belegt nginx erst, wenn eine Anfrage nicht in die ersten 8k passt, und höchstens zwei. Die Grenze des Backends
# steht in backend/entrypoint.sh und darf nicht kleiner sein.
if ! cat > "$server" <<'NGINX'
map $http_x_forwarded_proto $login_proxy_proto {
    default $scheme;
    http http;
    https https;
}
client_header_buffer_size 8k;
large_client_header_buffers 2 128k;
error_page 494 = @angaben_zu_gross;
NGINX
then
    echo "nginx-login-proxy.sh: KIKOKON_LOGIN_PROXY_ENABLED ist an, aber $server ist nicht beschreibbar." >&2
    exit 1
fi
echo "nginx-login-proxy.sh: nginx reicht die Header des Anmelde-Proxys an das Backend weiter."
