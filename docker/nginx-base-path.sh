#!/bin/sh
# Unterpfad (TW-846): Mit KIKOKON_BASE_PATH, z. B. /org.example.kikokon-t/, nimmt nginx Anfragen auch unter diesem Pfad an und
# behandelt sie danach wie dieselbe Anfrage ohne ihn. Ohne den Wert ändert dieses Skript nichts.
# /api/ und /media/ laufen durch dieselben Blöcke in nginx.conf wie ohne Pfad. Die Regeln für den Anmelde-Proxy stehen nur dort und
# gelten deshalb immer. Hier darf nie ein proxy_pass stehen.
# Cookies gelten nur für den Pfad, wenn die Anfrage darunter kam (TW-847). Direkte Aufrufe ohne Pfad behalten Path=/.
# Mit --check prüft das Skript nur den Wert, das nutzt portal-bridge.sh.
set -eu
LC_ALL=C
export LC_ALL
target="${1:-/etc/nginx/conf.d/base-path.inc}"
folder="$(dirname -- "$target")"
path="${KIKOKON_BASE_PATH:-}"
path="${path%/}"

if [ -z "$path" ]; then
    [ "$target" = --check ] || rm -f "$target" "$folder/base-path.conf" "$folder/base-cookies.inc"
    exit 0
fi

invalid() {
    echo "nginx-base-path.sh: KIKOKON_BASE_PATH ist ungültig. $1 Beispiel: /org.example.kikokon-t/" >&2
    exit 1
}

# Der Wert landet in der Konfiguration von nginx und in index.html. Andere Zeichen als diese kommen deshalb nie hinein.
case "$path" in
    *[!A-Za-z0-9._/-]*) invalid "Erlaubt sind nur Buchstaben ohne Umlaute, Ziffern, Punkt, Bindestrich, Unterstrich und Schrägstrich." ;;
esac
case "$path" in
    /*) ;;
    *) invalid "Der Pfad muss mit / beginnen, ohne https:// und Host." ;;
esac
case "$path/" in
    *//* | */.*) invalid "Kein Abschnitt darf leer sein oder mit einem Punkt beginnen." ;;
esac
[ "${#path}" -le 100 ] || invalid "Höchstens 100 Zeichen sind erlaubt."
case "$path/" in
    /api/* | /media/* | /assets/* | /brand/* | /excalidraw-assets/* | /oauth2/* | /settings/* | /index.html/* | /sw.js/* | /manifest.webmanifest/*)
        invalid "Diesen Anfang benutzt KIKokon selbst." ;;
    /tasks/ | /inbox/ | /incidents/ | /projects/ | /applications/ | /code-map/ | /specs/ | /whiteboards/ | /docs/ | /servicedesk/ | \
    /verarbeitungsverzeichnis/ | /schwachstellen/ | /compliance/ | /ai/ | /pulse/ | /logs/)
        invalid "So heißt schon eine Seite von KIKokon." ;;
esac

[ "$target" != --check ] || exit 0

not_writable() {
    echo "nginx-base-path.sh: KIKOKON_BASE_PATH ist gesetzt, aber $1 ist nicht beschreibbar." >&2
    exit 1
}

pattern="$(printf '%s' "$path" | sed 's/\./\\./g')"
cat > "$target" <<NGINX || not_writable "$target"
set \$kikokon_cookie_path /;
proxy_cookie_path / \$kikokon_cookie_path;
set \$kikokon_own_cookies "";
location = $path {
    absolute_redirect off;
    return 302 $path/\$is_args\$args;
}
location ^~ $path/ {
    set \$kikokon_cookie_path $path/;
    set \$kikokon_own_cookies "\$kikokon_sessionid\$kikokon_csrftoken";
    rewrite "(?s)^$pattern(/(?:(?:api|media)/.*|sw\.js|manifest\.webmanifest))\$" \$1 last;
    rewrite "(?s)^$pattern(/.*)\$" \$1 break;
    root /usr/share/nginx/html;
    try_files \$uri $path/index.html;
}
# Nur hier setzt nginx den Pfad vor die Adressen. Ohne Pfad aufgerufen bleibt index.html unverändert.
location = $path/index.html {
    alias /usr/share/nginx/html/index.html;
    sub_filter '="/' '="$path/';
    sub_filter_once off;
    add_header Cache-Control "no-cache" always;
}
NGINX

# Hat eine andere Anwendung oder ein früherer Aufbau ein gleichnamiges Cookie für die ganze Adresse, sendet der Browser beide, das
# genauere zuerst. Django nimmt das letzte, deshalb hängt nginx das erste noch einmal an. Nicht über $cookie_…, denn das unterscheidet
# Groß- und Kleinschreibung nicht, Django aber schon.
cat > "$folder/base-path.conf" <<'NGINX' || not_writable "$folder/base-path.conf"
map $http_cookie $kikokon_sessionid {
    default "";
    "~(?:^|;)\s*sessionid\s*=(?<kikokon_sessionid_value>[^;]*)" "; sessionid=$kikokon_sessionid_value";
}
map $http_cookie $kikokon_csrftoken {
    default "";
    "~(?:^|;)\s*csrftoken\s*=(?<kikokon_csrftoken_value>[^;]*)" "; csrftoken=$kikokon_csrftoken_value";
}
NGINX
cat > "$folder/base-cookies.inc" <<'NGINX' || not_writable "$folder/base-cookies.inc"
proxy_set_header Cookie "$http_cookie$kikokon_own_cookies";
NGINX
echo "nginx-base-path.sh: KIKokon ist auch unter $path/ erreichbar."
