#!/bin/sh
# Brücke für Portale im PVP-R-Profil (TW-830): eigener nginx vor dem Frontend, gestartet aus dem Frontend-Image.
# Sie prüft das Portal (Client-Zertifikat, feste Adressen oder beides), verwirft fremde Identitäts-Header und setzt das
# Geheimnis für KIKokon selbst. Die X-PVP-Kopfzeilen gehen unverändert weiter, ihren Inhalt prüft das Backend.
# Fehlt eine Angabe oder ist sie ungültig, startet die Brücke nicht. Anleitung: docs/installation/organisation.md, Abschnitt 8.
set -eu
umask 077
folder="${KIKOKON_PORTAL_WORK_DIR:-/tmp/portal-bridge}"

stop() {
    echo "portal-bridge.sh: $1" >&2
    exit 1
}

# Nur Zeichen, die in der nginx-Konfiguration nichts bedeuten. grep prüft Zeile für Zeile, deshalb nie mehrere Zeilen.
matches() {
    [ "$(printf '%s\n' "$1" | wc -l)" -eq 1 ] && printf '%s\n' "$1" | grep -Eq "$2"
}

file_setting() {
    [ -r "$2" ] && [ -s "$2" ] || stop "$1 verweist auf keine lesbare Datei."
    matches "$2" '^/[A-Za-z0-9._/-]+$' || stop "$1 enthält unzulässige Zeichen."
}

# networks <Variable> <Liste> <Zeilenanfang> <Zeilenende>
networks() {
    for network in $(printf '%s' "$2" | tr ',' ' '); do
        matches "$network" '^[0-9A-Fa-f:.]+(/[0-9]{1,3})?$' || stop "$1 enthält eine ungültige Adresse."
        case "$network" in */0 | */00 | */000) stop "$1 darf nicht alle Adressen zulassen." ;; esac
        printf '%s%s%s\n' "$3" "$network" "$4"
    done
}

upstream="${KIKOKON_PORTAL_UPSTREAM:-}"
matches "$upstream" '^http://[A-Za-z0-9.-]+(:[0-9]{1,5})?$' || stop "KIKOKON_PORTAL_UPSTREAM fehlt oder ist ungültig (z. B. http://frontend:8080)."
logout="${KIKOKON_PORTAL_LOGOUT_PATH:-/pvp/LOGOUT}"
matches "$logout" '^/[A-Za-z0-9._/-]*$' && matches "$logout" '^/[^/]' || stop "KIKOKON_PORTAL_LOGOUT_PATH ist ungültig (z. B. /pvp/LOGOUT)."
# Unterpfad (TW-847), geprüft mit denselben Regeln wie im Frontend. Nur die Abmeldeseite liegt darunter, alles andere geht unverändert weiter.
sh "${0%/*}/docker-entrypoint.d/27-nginx-base-path.sh" --check || exit 1
base="${KIKOKON_BASE_PATH:-}"
base="${base%/}"
file_setting KIKOKON_PORTAL_SECRET_FILE "${KIKOKON_PORTAL_SECRET_FILE:-}"
secret="$(cat "$KIKOKON_PORTAL_SECRET_FILE")"
matches "$secret" '^[A-Za-z0-9._~+/=-]{32,}$' || stop "KIKOKON_PORTAL_SECRET_FILE braucht genau eine Zeile mit mindestens 32 Zeichen (Buchstaben, Ziffern und ._~+/=-)."

certificate="${KIKOKON_PORTAL_TLS_CERT_FILE:-}"
key="${KIKOKON_PORTAL_TLS_KEY_FILE:-}"
ca="${KIKOKON_PORTAL_CLIENT_CA_FILE:-}"
names="${KIKOKON_PORTAL_CLIENT_NAMES:-}"
addresses="$(printf '%s' "${KIKOKON_PORTAL_ADDRESSES:-}" | tr -d ' \t\r\n' | sed 's/^,*//')"
routers="${KIKOKON_PORTAL_ROUTER_ADDRESSES:-}"

[ -n "$ca$names" ] || [ -n "$addresses" ] || stop "Keine Prüfung des Portals eingerichtet. Entweder KIKOKON_PORTAL_CLIENT_CA_FILE mit KIKOKON_PORTAL_CLIENT_NAMES oder KIKOKON_PORTAL_ADDRESSES setzen."
if [ -n "$certificate$key" ]; then
    file_setting KIKOKON_PORTAL_TLS_CERT_FILE "$certificate"
    file_setting KIKOKON_PORTAL_TLS_KEY_FILE "$key"
fi
if [ -n "$ca$names" ]; then
    file_setting KIKOKON_PORTAL_CLIENT_CA_FILE "$ca"
    [ -n "$names" ] || stop "KIKOKON_PORTAL_CLIENT_NAMES fehlt: Ohne Namen käme jedes Zertifikat dieser CA durch."
    [ -n "$certificate" ] || stop "Die Prüfung mit Client-Zertifikat braucht KIKOKON_PORTAL_TLS_CERT_FILE und KIKOKON_PORTAL_TLS_KEY_FILE."
fi
if [ -n "$routers" ]; then
    [ -n "$addresses" ] || stop "KIKOKON_PORTAL_ROUTER_ADDRESSES wirkt nur zusammen mit KIKOKON_PORTAL_ADDRESSES."
    # Endet TLS erst an der Brücke, reicht ein Router nur durch. X-Forwarded-For käme dann vom Absender selbst.
    [ -z "$certificate" ] || [ -n "$ca" ] || stop "KIKOKON_PORTAL_ROUTER_ADDRESSES und KIKOKON_PORTAL_TLS_CERT_FILE gehen nur mit Client-Zertifikat zusammen."
fi

mkdir -p "$folder"
# Als root gestartet, laufen die Arbeitsprozesse von nginx unter einem anderen Benutzer. Sie dürfen den Ordner nur durchqueren.
chmod 711 "$folder"
{
    echo '    # Prüfung des Portals'
    echo '    map $ssl_client_s_dn $portal_name_ok {'
    if [ -n "$names" ]; then
        echo '        default 0;'
        printf '%s\n' "$names" | tr ';' '\n' | while IFS= read -r name; do
            name="$(printf '%s' "$name" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
            [ -n "$name" ] || continue
            matches "$name" '^[A-Za-z0-9.]+=[^"$;{}~*]+$' || stop "KIKOKON_PORTAL_CLIENT_NAMES enthält einen ungültigen Namen (erwartet z. B. CN=portal.example.org,O=Beispiel)."
            # Umlaute und Kommas im Namen stehen als \C3\96 und \, da. In nginx steht dafür der doppelte Schrägstrich.
            printf '        "%s" 1;\n' "$(printf '%s' "$name" | sed 's/\\/\\\\/g')"
        done
    else
        echo '        default 1;'
    fi
    echo '    }'
    echo '    geo $portal_address_ok {'
    if [ -n "$addresses" ]; then
        echo '        default 0;'
        networks KIKOKON_PORTAL_ADDRESSES "$addresses" '        ' ' 1;'
    else
        echo '        default 1;'
    fi
    echo '    }'
    if [ -n "$routers" ]; then
        networks KIKOKON_PORTAL_ROUTER_ADDRESSES "$routers" '    set_real_ip_from ' ';'
        echo '    real_ip_header X-Forwarded-For;'
        echo '    real_ip_recursive on;'
    fi
} > "$folder/portal.inc"

{
    if [ -n "$certificate" ]; then
        echo '        listen 8443 ssl;'
        echo "        ssl_certificate $certificate;"
        echo "        ssl_certificate_key $key;"
        echo '        ssl_protocols TLSv1.2 TLSv1.3;'
    else
        echo '        listen 8443;'
    fi
    if [ -n "$ca" ]; then
        echo "        ssl_client_certificate $ca;"
        echo '        ssl_verify_client on;'
        echo '        ssl_verify_depth 5;'
    fi
} > "$folder/listen.inc"

cat > "$folder/nginx.conf" <<NGINX
worker_processes 2;
daemon off;
pid $folder/nginx.pid;
error_log /dev/stderr warn;
events { worker_connections 1024; }
http {
    # Platz für lange Zertifikatsnamen
    map_hash_bucket_size 1024;
    include $folder/portal.inc;
    client_body_temp_path $folder/body;
    proxy_temp_path $folder/proxy;
    fastcgi_temp_path $folder/fastcgi;
    uwsgi_temp_path $folder/uwsgi;
    scgi_temp_path $folder/scgi;
    server_tokens off;
    # Ohne Abfrageteil, Benutzer und Header
    log_format portal '\$remote_addr [\$time_iso8601] "\$request_method \$uri" \$status';
    access_log /dev/stdout portal;
    client_max_body_size 12m;
    # Platz für 32767 Zeichen Rollen, auch mit Umlauten. Mehr als 8k belegt nur eine Anfrage, die es braucht.
    client_header_buffer_size 8k;
    large_client_header_buffers 2 64k;

    server {
        include $folder/listen.inc;
        server_name _;
        default_type text/plain;
        error_page 494 = @angaben_zu_gross;
        # Diese Prüfungen gelten vor jeder Antwort, auch für die Abmeldeseite.
        if (\$portal_name_ok = 0) { return 403 "Kein Zugang: unbekanntes Portal-Zertifikat.\n"; }
        if (\$portal_address_ok = 0) { return 403 "Kein Zugang: unbekannte Absenderadresse.\n"; }

        location @angaben_zu_gross {
            default_type "text/plain; charset=utf-8";
            return 431 "Die Angaben des Portals sind zu groß, meist wegen sehr vieler Rollen. Bitte wende dich an die Verwaltung.\n";
        }

        # Das Portal erwartet zum Abmelden einen POST, KIKokon öffnet nur eine Adresse.
        location = $base/portal-abmelden {
            default_type "text/html; charset=utf-8";
            add_header Cache-Control "no-store" always;
            return 200 '<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Abmelden</title><form method="post" action="$logout"><p>Du wirst am Portal abgemeldet.</p><button>Jetzt abmelden</button></form><script>document.forms[0].submit()</script></html>';
        }

        location / {
            if (\$http_x_pvp_userid = "") { return 403 "Kein Zugang: Das Portal hat keinen Benutzer gemeldet.\n"; }
            # nginx verbindet doppelte Kopfzeilen mit Komma und Leerzeichen, das Backend sieht sie danach als eine. Aus zwei halben Rollen
            # würde so eine ganze. Die Anzahl kennt nginx nicht, deshalb ist diese Folge immer gesperrt, auch in einem Zusatz.
            if (\$http_x_pvp_roles ~ ", ") { return 403 "Kein Zugang: Die Rollen des Portals sind nicht eindeutig.\n"; }
            proxy_pass $upstream;
            proxy_http_version 1.1;
            proxy_set_header Connection "";
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            # Fest, denn das Portal ist nur über HTTPS erreichbar. Endet HTTPS vor der Brücke, sähe sie selbst nur http.
            proxy_set_header X-Forwarded-Proto https;
            proxy_set_header X-Forwarded-User "";
            proxy_set_header X-Forwarded-Role "";
            proxy_set_header X-Forwarded-Groups "";
            proxy_set_header X-Forwarded-Subject "";
            proxy_set_header X-Forwarded-Name "";
            proxy_set_header X-Forwarded-Email "";
            proxy_set_header X-Forwarded-Participant "";
            proxy_set_header X-KIKokon-Login-Proxy "";
            # Über das Portal zählt nur dessen Anmeldung, kein API-Token
            proxy_set_header Authorization "";
            proxy_set_header X-API-Key "";
            proxy_set_header X-KIKokon-Proxy-Secret "$secret";
            proxy_read_timeout 180s;
        }
    }
}
NGINX

nginx -t -q -c "$folder/nginx.conf" || stop "nginx lehnt die Konfiguration ab, Grund siehe oben."
echo "portal-bridge.sh: Die Brücke ist bereit. Prüfung des Portals:${ca:+ Client-Zertifikat}${addresses:+ feste Adressen}."
exec nginx -c "$folder/nginx.conf"
