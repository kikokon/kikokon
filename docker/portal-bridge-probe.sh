#!/usr/bin/env bash
# Prüft unter Linux mit Docker am echten nginx die Brücke für Portale (docker/portal-bridge.sh):
#   docker/portal-bridge-probe.sh <frontend-image> <image-mit-python>
# Als zweites Image genügt das Backend-Image. Es liefert ein nachgestelltes Portal und ein Gegenstück, das die empfangenen Header
# nennt. Alle Werte und Zertifikate sind Wegwerfwerte, die Container werden am Ende entfernt. Auf dem Host ist openssl nötig.
set -euo pipefail

[ $# -eq 2 ] || { echo "Aufruf: $0 <frontend-image> <image-mit-python>" >&2; exit 2; }
frontend_image=$1
python_image=$2
name="kikokon-portal-bridge-probe-$$"
work="$(mktemp -d)"
restricted=(--user 1000680000:0 --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp:mode=1777)

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then docker logs --tail 40 "$name-bridge" 2>&1 || true; fi
    docker rm -f "$name-echo" "$name-bridge" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

fail() {
    echo "FEHLER  $1"
    exit 1
}

# Zwei CAs, damit auch ein gültiges Zertifikat einer fremden CA geprüft wird
for ca in ca fremd-ca; do
    openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=$ca" -keyout "$work/$ca.key" -out "$work/$ca.crt" 2>/dev/null
done
# certificate <Datei> <CA> <Name>
certificate() {
    openssl req -utf8 -newkey rsa:2048 -nodes -subj "$3" -keyout "$work/$1.key" -out "$work/$1.csr" 2>/dev/null
    openssl x509 -req -days 2 -in "$work/$1.csr" -CA "$work/$2.crt" -CAkey "$work/$2.key" -CAcreateserial -out "$work/$1.crt" 2>/dev/null
}
certificate server ca "/CN=kikokon.example.org"
certificate portal ca "/C=AT/O=Test/CN=portal.example.org"
certificate andere ca "/C=AT/O=Test/CN=andere.example.org"
certificate fremd fremd-ca "/C=AT/O=Test/CN=portal.example.org"
certificate umlaut ca "/C=AT/O=Prüfstelle Öst, Test/CN=portal.example.org"
openssl req -newkey rsa:2048 -nodes -subj "/C=AT/O=Test/CN=portal.example.org" -keyout "$work/abgelaufen.key" -out "$work/abgelaufen.csr" 2>/dev/null
openssl x509 -req -days 0 -in "$work/abgelaufen.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" -CAcreateserial -out "$work/abgelaufen.crt" 2>/dev/null
umlaut_name="$(openssl x509 -in "$work/umlaut.crt" -noout -subject -nameopt RFC2253 | sed 's/^subject=[[:space:]]*//')"
od -An -N32 -tx1 /dev/urandom | tr -d ' \n' > "$work/secret"
printf 'zu-kurz' > "$work/short"

cat > "$work/probe.py" <<'PYTHON'
import http.server
import json
import os
import socket
import ssl
import sys
import time

BASE = os.environ.get("PROBE_BASE", "")
LOGOUT = f"{BASE}/portal-abmelden"
SECRET = open("/probe/secret", encoding="ascii").read()
PORTAL = ("X-PVP-USERID: zoe@example.org", "X-PVP-GID: AT:TEST:1:Zoe==", "X-PVP-PRINCIPAL-NAME: M&#252;ller &#38; Sohn",
          "X-PVP-ROLES: APP_LESEN(OKZ=TEST-01);")
FORGED = ("X-Forwarded-User: chefin", "X-Forwarded-Groups: APP_ADMIN(OKZ=TEST-01)", "X-Forwarded-Role: ADMIN", "X-Forwarded-Subject: x",
          "X-Forwarded-Name: Chefin", "X-Forwarded-Email: chefin@example.org", "X-Forwarded-Participant: x",
          "X-KIKokon-Proxy-Secret: falsch",
          "X-KIKokon-Login-Proxy: on", "Authorization: Bearer abc", "X-API-Key: abc")


class Echo(http.server.BaseHTTPRequestHandler):
    def answer(self):
        size = len(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if self.path.endswith("/abbruch"):
            self.close_connection = True
            return
        body = json.dumps({"path": self.path, "size": size, "headers": self.headers.items()}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = answer

    def log_message(self, *args):
        pass


def request(mode, path, lines=(), body=b"", client="portal"):
    head = [f"{'POST' if body else 'GET'} {path} HTTP/1.1", "Host: kikokon.example.org", "Connection: close", *lines]
    if body:
        head.append(f"Content-Length: {len(body)}")
    with socket.create_connection(("127.0.0.1", 8443), timeout=15) as plain:
        connection = plain
        if mode == "cert":
            context = ssl.create_default_context(cafile="/probe/ca.crt")
            if client:
                context.load_cert_chain(f"/probe/{client}.crt", f"/probe/{client}.key")
            connection = context.wrap_socket(plain, server_hostname="kikokon.example.org")
        connection.sendall("\r\n".join([*head, "", ""]).encode() + body)
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, content = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), content


def expect(label, wanted, actual):
    if wanted != actual:
        sys.exit(f"FEHLER  {label}: erwartet {wanted!r}, erhalten {actual!r}".replace(SECRET, "<geheimnis>"))
    print(f"ok      {label}")


def received(mode, *lines):
    status, content = request(mode, "/api/v1/tasks", lines)
    if status != 200:
        sys.exit(f"FEHLER  HTTP {status}")
    return [(name.lower(), value) for name, value in json.loads(content)["headers"]]


def identity(items):
    return sorted(i for i in items if i[0].startswith(("x-pvp", "x-kikokon", "authorization", "x-api")) or
                  (i[0].startswith("x-forwarded") and i[0] not in ("x-forwarded-for", "x-forwarded-proto")))


def check(mode, allowed, extra):
    for _ in range(100):
        try:
            request(mode, "/")
            break
        except OSError:
            time.sleep(0.2)
    else:
        sys.exit("FEHLER  Die Brücke antwortet nicht")
    if mode == "cert":
        for client, code in ((None, 400), ("fremd", 400), ("abgelaufen", 400), ("andere", 403)):
            for path in ("/api/v1/tasks", "/", LOGOUT):
                expect(f"Zertifikat {client}: {path} gesperrt", code, request(mode, path, PORTAL, client=client)[0])
    if not allowed:
        for path in ("/api/v1/tasks", "/", LOGOUT):
            expect(f"Fremde Adresse: {path} gesperrt", 403, request(mode, path, (*PORTAL, *extra))[0])
        return
    PORTAL_LINES = (*PORTAL, *extra)
    wanted = sorted([(n.lower(), v) for n, v in (line.split(": ", 1) for line in PORTAL)] + [("x-kikokon-proxy-secret", SECRET)])
    expect("Kopfzeilen des Portals und das Geheimnis kommen an", wanted, identity(received(mode, *PORTAL_LINES)))
    expect("Mitgeschickte Identität, Geheimnis und Token wirken nie", wanted, identity(received(mode, *PORTAL_LINES, *FORGED)))
    twice = [v for n, v in received(mode, *PORTAL_LINES, "x-pvp-gid: andere") if n == "x-pvp-gid"]
    expect("Doppelte Kopfzeile bleibt erkennbar", True, len(twice) > 1 or "," in twice[0])
    expect("Unterstriche wirken nicht", wanted, identity(received(mode, *PORTAL_LINES, "X_PVP_GID: andere", "X-PVP_ROLES: APP_ADMIN")))
    if mode == "cert":
        expect("Zertifikat mit Umlaut und Komma im Namen", 200, request(mode, "/", PORTAL_LINES, client="umlaut")[0])
    for hidden in ("APP_ADMIN(OKZ=TEST-01);\\", "APP_ADMIN(OKZ=TEST-01);X(Y=\\", "APP_ADMIN(OKZ=TEST-01);\\\t",
                   "APP_ADMIN(OKZ=TEST-01);X(Y=\\ \t "):
        for lines in ((*PORTAL_LINES, f"X-PVP-ROLES: {hidden}"), (f"X-PVP-ROLES: {hidden}", *PORTAL_LINES)):
            expect("Doppelte Rollen mit verstecktem Komma", 403, request(mode, "/", lines)[0])
    halves = ("X-PVP-ROLES: APP_ADMIN(OKZ=TEST-01", "X-PVP-ROLES: OKZ=TEST-02)")
    expect("Zwei halbe Rollen ergeben keine ganze", 403, request(mode, "/", (*PORTAL[:3], *extra, *halves))[0])
    expect("Maskiertes Komma in einem Wert bleibt erlaubt", 200,
           request(mode, "/", (*PORTAL[:3], *extra, "X-PVP-ROLES: A(OU=x\\,y)"))[0])
    for lines in ((), FORGED, PORTAL[1:], ("X-PVP-USERID: ", *PORTAL[1:])):
        status, content = request(mode, "/api/v1/tasks", (*lines, *extra))
        expect("Ohne Benutzer des Portals kein Zugang", (403, True), (status, b"keinen Benutzer" in content))
    expect("Host bleibt erhalten", ["kikokon.example.org"], [v for n, v in received(mode, *PORTAL_LINES) if n == "host"])
    for lines in ((), ("X-Forwarded-Proto: http",)):
        expect("X-Forwarded-Proto kommt immer von der Brücke", ["https"],
               [v for n, v in received(mode, *PORTAL_LINES, *lines) if n == "x-forwarded-proto"])
    long = "APP_LESEN(OKZ=TEST-01);" + "x" * 32744
    without_roles = (*PORTAL[:3], *extra)
    expect("32767 Zeichen Rollen kommen vollständig an", [long],
           [v for n, v in received(mode, *without_roles, f"X-PVP-ROLES: {long}") if n == "x-pvp-roles"])
    status, content = request(mode, "/", (*without_roles, f"X-PVP-ROLES: {long * 3}"))
    expect("Zu lange Kopfzeile mit Meldung", (431, True), (status, "zu groß" in content.decode()))
    if BASE:
        status, content = request(mode, f"{BASE}/api/v1/tasks?a=%2F", PORTAL_LINES)
        expect("Der Unterpfad geht unverändert weiter", (200, f"{BASE}/api/v1/tasks?a=%2F"), (status, json.loads(content)["path"]))
        expect("Abmeldeseite nur unter dem Unterpfad", 403, request(mode, "/portal-abmelden", extra)[0])
    status, page = request(mode, LOGOUT, extra)
    expect("Abmeldeseite sendet einen POST ans Portal", (200, True), (status, b'method="post" action="/pvp/LOGOUT"' in page))
    status, content = request(mode, "/api/v1/upload", PORTAL_LINES, b"x" * (11 * 1024 * 1024))
    expect("Upload mit 11 MB", (200, 11 * 1024 * 1024), (status, json.loads(content)["size"]))
    expect("Abbruch durch KIKokon", 502, request(mode, "/api/abbruch", PORTAL_LINES)[0])


if sys.argv[1] == "serve":
    http.server.ThreadingHTTPServer(("127.0.0.1", 8000), Echo).serve_forever()
else:
    check(sys.argv[2], sys.argv[3] == "ja", sys.argv[4:])
PYTHON
chmod 755 "$work"
chmod 444 "$work"/*

run_bridge() {
    docker run -d --name "$name-bridge" -v "$work:/probe:ro" --entrypoint /portal-bridge.sh \
        -e KIKOKON_PORTAL_UPSTREAM=http://127.0.0.1:8000 -e KIKOKON_PORTAL_SECRET_FILE=/probe/secret "$@" "$frontend_image" >/dev/null
}

# probe <Titel> <cert|plain> <ja|nein> <Zusatz-Header> <docker-Argumente…>
probe() {
    local title=$1 mode=$2 allowed=$3 header=$4 place
    shift 4
    echo "== $title"
    run_bridge "$@"
    docker run -d --name "$name-echo" --network "container:$name-bridge" -v "$work:/probe:ro" \
        --entrypoint python "$python_image" -u /probe/probe.py serve >/dev/null
    docker exec -e "PROBE_BASE=${probe_base:-}" "$name-echo" python /probe/probe.py check "$mode" "$allowed" ${header:+"$header"}
    docker logs "$name-bridge" > "$work/log" 2>&1
    docker exec "$name-bridge" sh -c 'cat /proc/[0-9]*/cmdline' > "$work/processes" 2>/dev/null || true
    grep -q '/portal-abmelden\|/api/v1/tasks' "$work/log" || fail "Das Log ist leer, die Suche darin wäre wertlos"
    for place in log processes; do
        if grep -qaf "$work/secret" "$work/$place"; then fail "Das Geheimnis steht in: $place"; fi
    done
    if grep -qa 'zoe@\|OKZ=' "$work/log"; then fail "Benutzer oder Rollen stehen im Log"; fi
    echo "ok      Geheimnis, Benutzer und Rollen stehen nicht im Log"
    docker rm -f "$name-echo" "$name-bridge" >/dev/null
    rm -f "$work/log" "$work/processes"
}

# refuse <Titel> <erwartete Meldung> <docker-Argumente…>
refuse() {
    local title=$1 message=$2 code
    shift 2
    run_bridge "$@"
    code="$(timeout 30 docker wait "$name-bridge")" || fail "$title: Die Brücke läuft trotzdem"
    [ "$code" != 0 ] || fail "$title: Ende ohne Fehlercode"
    docker logs "$name-bridge" 2>&1 | grep -F -- "$message" >/dev/null || fail "$title: Meldung fehlt"
    docker rm -f "$name-bridge" >/dev/null
    echo "ok      $title: Start abgebrochen"
}

tls=(-e KIKOKON_PORTAL_TLS_CERT_FILE=/probe/server.crt -e KIKOKON_PORTAL_TLS_KEY_FILE=/probe/server.key)
ca=(-e KIKOKON_PORTAL_CLIENT_CA_FILE=/probe/ca.crt)
client=(-e "KIKOKON_PORTAL_CLIENT_NAMES=$umlaut_name; CN=portal.example.org,O=Test,C=AT")
probe "Client-Zertifikat" cert ja "" "${tls[@]}" "${ca[@]}" "${client[@]}"
probe "Client-Zertifikat, wie OpenShift und schreibgeschützt" cert ja "" "${restricted[@]}" "${tls[@]}" "${ca[@]}" "${client[@]}"
probe "Zertifikat richtig, Adresse falsch" cert nein "" "${tls[@]}" "${ca[@]}" "${client[@]}" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.7
probe "Feste Adresse" plain ja "" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.7,127.0.0.1
probe_base=/org.example.kikokon-t
probe "Client-Zertifikat unter einem Unterpfad" cert ja "" "${restricted[@]}" "${tls[@]}" "${ca[@]}" "${client[@]}" -e KIKOKON_BASE_PATH=/org.example.kikokon-t/
probe "Fremde Adresse unter einem Unterpfad" plain nein "" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.7 -e KIKOKON_BASE_PATH=/org.example.kikokon-t
probe_base=
probe "Fremde Adresse mit gefälschtem X-Forwarded-For" plain nein "X-Forwarded-For: 192.0.2.7" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.7
routed=(-e KIKOKON_PORTAL_ADDRESSES=192.0.2.7 -e KIKOKON_PORTAL_ROUTER_ADDRESSES=127.0.0.0/8)
probe "Portal hinter eingetragenem Router" plain ja "X-Forwarded-For: 192.0.2.7" "${routed[@]}"
probe "Router meldet fremden Absender hinter gefälschter Adresse" plain nein "X-Forwarded-For: 192.0.2.7, 198.51.100.9" "${routed[@]}"
echo "== Unvollständige Einstellungen"
address=(-e KIKOKON_PORTAL_ADDRESSES=192.0.2.7)
refuse "Keine Prüfung" "Keine Prüfung des Portals eingerichtet"
refuse "Nur Leerzeichen als Adresse" "Keine Prüfung des Portals eingerichtet" -e "KIKOKON_PORTAL_ADDRESSES= , "
refuse "CA ohne Namen" "KIKOKON_PORTAL_CLIENT_NAMES fehlt" "${tls[@]}" "${ca[@]}"
refuse "Namen ohne CA" "KIKOKON_PORTAL_CLIENT_CA_FILE verweist" "${tls[@]}" "${client[@]}" "${address[@]}"
refuse "Zertifikat ohne TLS" "KIKOKON_PORTAL_TLS_CERT_FILE" "${ca[@]}" "${client[@]}"
refuse "Name mit Platzhalter" "ungültigen Namen" "${tls[@]}" "${ca[@]}" -e "KIKOKON_PORTAL_CLIENT_NAMES=CN=*"
refuse "Name mit Konfiguration" "ungültigen Namen" "${tls[@]}" "${ca[@]}" -e 'KIKOKON_PORTAL_CLIENT_NAMES=CN=a" 1; default 1'
refuse "Alle Adressen" "darf nicht alle Adressen zulassen" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.7,0.0.0.0/0
refuse "Ungültige Adresse" "ungültige Adresse" -e "KIKOKON_PORTAL_ADDRESSES=192.0.2.7;default"
refuse "Unmögliche Adresse" "nginx lehnt die Konfiguration ab" -e KIKOKON_PORTAL_ADDRESSES=192.0.2.700
refuse "Router ohne Adressen" "wirkt nur zusammen mit" "${tls[@]}" "${ca[@]}" "${client[@]}" -e KIKOKON_PORTAL_ROUTER_ADDRESSES=127.0.0.1
refuse "Router vor eigenem TLS" "gehen nur mit Client-Zertifikat zusammen" "${tls[@]}" "${routed[@]}"
refuse "Verschlüsseltes Ziel ohne Prüfung" "KIKOKON_PORTAL_UPSTREAM" "${address[@]}" -e KIKOKON_PORTAL_UPSTREAM=https://a
refuse "Schwaches Geheimnis" "mindestens 32 Zeichen" "${address[@]}" -e KIKOKON_PORTAL_SECRET_FILE=/probe/short
refuse "Unterpfad mit Konfiguration" "KIKOKON_BASE_PATH ist ungültig" "${address[@]}" -e 'KIKOKON_BASE_PATH=/a"; return 200;'
refuse "Kein Geheimnis" "KIKOKON_PORTAL_SECRET_FILE verweist" "${address[@]}" -e KIKOKON_PORTAL_SECRET_FILE=/probe/fehlt
refuse "Ziel mit Konfiguration" "KIKOKON_PORTAL_UPSTREAM" "${address[@]}" -e 'KIKOKON_PORTAL_UPSTREAM=http://a;b'
echo "Alle Prüfungen bestanden."
