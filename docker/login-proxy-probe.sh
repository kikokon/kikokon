#!/usr/bin/env bash
# Prüft unter Linux mit Docker am echten nginx des Frontend-Images, welche Header eines Anmelde-Proxys ans Backend gehen:
#   docker/login-proxy-probe.sh <frontend-image> <image-mit-python>
# Als zweites Image genügt das Backend-Image, daraus läuft nur Python. Dieses Gegenstück teilt sich den Netz-Namensraum
# mit nginx und nennt die empfangenen Header. Alle Werte sind Wegwerfwerte, die Container werden am Ende entfernt.
set -euo pipefail

[ $# -eq 2 ] || { echo "Aufruf: $0 <frontend-image> <image-mit-python>" >&2; exit 2; }
frontend_image=$1
python_image=$2
name="kikokon-login-proxy-probe-$$"
work="$(mktemp -d)"
uid=1000680000
# Wie OpenShift, zusätzlich mit schreibgeschütztem Wurzelverzeichnis
restricted=(--user "$uid:0" --cap-drop ALL --security-opt no-new-privileges
            --sysctl net.ipv4.ip_unprivileged_port_start=1024 --read-only
            --tmpfs /tmp:mode=1777 --tmpfs /var/cache/nginx:mode=1777)
config_folder=(--tmpfs /etc/nginx/conf.d:mode=1777)

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        for part in nginx echo; do
            echo "--- Log $part"
            docker logs --tail 40 "$name-$part" 2>&1 || true
        done
    fi
    docker rm -f "$name-echo" "$name-nginx" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

fail() {
    echo "FEHLER  $1"
    exit 1
}

od -An -N32 -tx1 /dev/urandom | tr -d ' \n' > "$work/secret"
cat > "$work/probe.py" <<'PYTHON'
import http.client
import http.server
import json
import socket
import sys
import time

http.client._MAXLINE = 1 << 20  # Das Gegenstück soll lange Kopfzeilen annehmen, die Grenze setzt nginx
SECRET = open("/probe/secret", encoding="ascii").read()
NAMES = ("x-forwarded-user", "x-forwarded-groups", "x-forwarded-role", "x-forwarded-subject", "x-forwarded-name",
         "x-forwarded-email", "x-forwarded-participant", "x-kikokon-proxy-secret", "x-kikokon-login-proxy")


class Echo(http.server.BaseHTTPRequestHandler):
    """Antwortet mit den empfangenen Headern und der Größe des Inhalts."""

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


def request(port, path, lines=(), body=b""):
    """Rohe Anfrage, damit doppelte Header und Unterstriche unverändert bei nginx ankommen."""
    head = [f"{'POST' if body else 'GET'} {path} HTTP/1.1", "Host: kikokon.example.org:3080", "Connection: close", *lines]
    if body:
        head.append(f"Content-Length: {len(body)}")
    with socket.create_connection(("127.0.0.1", port), timeout=15) as connection:
        connection.sendall("\r\n".join([*head, "", ""]).encode() + body)
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, content = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), content


def received(port, path, *lines):
    status, content = request(port, path, lines)
    if status != 200:
        sys.exit(f"FEHLER  {path}: HTTP {status}")
    return [(name.lower(), value) for name, value in json.loads(content)["headers"]]


def expect(label, wanted, actual):
    if wanted != actual:
        # Nie den Wert ausgeben, er könnte das Geheimnis enthalten
        sys.exit(f"FEHLER  {label}: erwartet {len(wanted)} Werte, Namen erhalten: {[item[0] for item in actual]}")
    print(f"ok      {label}")


def identity(port, path, *lines):
    return sorted(item for item in received(port, path, *lines) if item[0].replace("_", "-") in NAMES)


def check(mode, port):
    for _ in range(150):
        try:
            if request(port, "/api/v1/health")[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.2)
    else:
        sys.exit("FEHLER  nginx oder Gegenstück antwortet nicht")
    marker = [("x-kikokon-login-proxy", "on")] if mode == "on" else []
    user, groups = "X-Forwarded-User: jörg", "X-Forwarded-Groups: tw-dev,tw-po"
    role, secret = "X-Forwarded-Role: ADMIN", f"X-KIKokon-Proxy-Secret: {SECRET}"
    person = ("X-Forwarded-Subject: 3f1c", "X-Forwarded-Name: Müller, Zoë", "X-Forwarded-Email: zoe@example.org",
              "X-Forwarded-Participant: AT:TEST:1")
    for path in ("/api/v1/tasks", "/media/bild.png"):
        complete = identity(port, path, user, groups, *person, role, secret)
        if mode == "off":
            expect(f"{path}: Header vom Browser kommen nicht an", [], complete)
            expect(f"{path}: auch doppelt nicht", [], identity(port, path, user, user, *person, *person, secret, secret))
        else:
            wanted = [("x-forwarded-groups", "tw-dev,tw-po"), ("x-forwarded-user", "jörg".encode().decode("latin-1")),
                      ("x-forwarded-subject", "3f1c"), ("x-forwarded-name", "Müller, Zoë".encode().decode("latin-1")),
                      ("x-forwarded-email", "zoe@example.org"),
                      ("x-forwarded-participant", "AT:TEST:1"),
                      *marker, ("x-kikokon-proxy-secret", SECRET)]
            expect(f"{path}: Benutzer, Gruppen, Person und Geheimnis je einmal, Rolle nie", sorted(wanted), complete)
            expect(f"{path}: ohne Header nur das Kennzeichen", marker, identity(port, path))
            expect(f"{path}: leerer Benutzer kommt nicht an", marker, identity(port, path, "X-Forwarded-User: "))
            twice = dict(identity(port, path, "X-Forwarded-User: anna", "x-forwarded-user: chefin",
                                  "X-KIKokon-Proxy-Secret: falsch", secret,
                                  "X-Forwarded-Subject: a", "x-forwarded-subject: b"))
            expect(f"{path}: doppelte Kennung bleibt erkennbar", [True], ["," in twice["x-forwarded-subject"]])
            expect(f"{path}: doppelter Benutzer bleibt erkennbar", ["anna", "chefin"],
                   [part.strip() for part in twice["x-forwarded-user"].split(",")])
            expect(f"{path}: doppeltes Geheimnis passt nicht", [True], [twice["x-kikokon-proxy-secret"] not in ("falsch", SECRET)])
            expect(f"{path}: Kennzeichen lässt sich nicht ändern", marker, identity(port, path, "X-KIKokon-Login-Proxy: off"))
        underscore = ("X_Forwarded_User: chefin", "X-Forwarded_Groups: tw-admins", f"X_KIKokon_Proxy_Secret: {SECRET}",
                      "X_Forwarded_Role: ADMIN", "X_Forwarded_Subject: 3f1c", "X-Forwarded_Name: Chefin",
                      "X_Forwarded_Email: chefin@example.org")
        expect(f"{path}: Unterstriche wirken nicht", marker, identity(port, path, *underscore))
        # Ohne Schalter zählt nur, wie nginx selbst aufgerufen wurde. Hier ist das immer http.
        for sent, passed in (((), "http"), (("https",), "https"), (("HTTPS",), "https"), (("http",), "http"), (("ftp",), "http"),
                             (("https, http",), "http"), (("https", "https"), "http")):
            wanted = passed if mode == "on" else "http"
            lines = [f"X-Forwarded-Proto: {value}" for value in sent]
            actual = [value for name, value in received(port, path, *lines) if name == "x-forwarded-proto"]
            expect(f"{path}: X-Forwarded-Proto {sent} kommt als {wanted} an", [wanted], actual)
        roles = "LANGE-ROLLE;" + "x" * 32755
        long = (f"X-Forwarded-Groups: {roles}", f"Cookie: a={'c' * 100000}")
        if mode == "on":
            expect(f"{path}: 32767 Zeichen Rollen und 100000 Zeichen Cookie", [roles, long[1][8:]],
                   [dict(received(port, path, *long)).get(name) for name in ("x-forwarded-groups", "cookie")])
            status, content = request(port, path, (f"X-Forwarded-Groups: {roles * 5}",))
            expect(f"{path}: zu lange Kopfzeile mit Meldung", [431, True], [status, "zu groß" in content.decode()])
        else:
            expect(f"{path}: Grenze ohne Schalter unverändert", [400], [request(port, path, long[:1])[0]])

    others = ("Authorization: Bearer abc", "Cookie: a=b", "X-Webhook-Secret: w", "X-KIKokon-User: anna", "X-API-Key: k")
    kept = dict(received(port, "/api/v1/tasks", *others))
    for line in others:
        name, _, value = line.partition(": ")
        expect(f"{name} bleibt erhalten", [value], [kept.get(name.lower())])
    expect("Host mit Port bleibt erhalten", ["kikokon.example.org:3080"], [kept.get("host")])
    expect("Absender ist gesetzt", ["127.0.0.1"], [kept.get("x-real-ip")])
    status, content = request(port, "/api/v1/upload", body=b"x" * (11 * 1024 * 1024))
    expect("Upload mit 11 MB", [200, 11 * 1024 * 1024], [status, json.loads(content)["size"]])
    expect("Oberfläche", [200], [request(port, "/")[0]])
    # Erzeugt eine Fehlerzeile im Log von nginx. Das Skript prüft danach, dass kein Geheimnis darin steht.
    expect("Abbruch durch das Backend", [502], [request(port, "/api/abbruch", (user, secret))[0]])


if sys.argv[1] == "serve":
    http.server.ThreadingHTTPServer(("127.0.0.1", 8000), Echo).serve_forever()
else:
    check(sys.argv[2], int(sys.argv[3]))
PYTHON
chmod 755 "$work"
chmod 444 "$work/secret" "$work/probe.py"

# probe <Titel> <on|off> <Port> <docker-Argumente…>
probe() {
    local title=$1 mode=$2 port=$3 place
    shift 3
    echo "== $title"
    docker run -d --name "$name-nginx" -e BACKEND_UPSTREAM=http://127.0.0.1:8000 "$@" "$frontend_image" >/dev/null
    docker run -d --name "$name-echo" --network "container:$name-nginx" -v "$work:/probe:ro" \
        --entrypoint python "$python_image" -u /probe/probe.py serve >/dev/null
    docker exec "$name-echo" python /probe/probe.py check "$mode" "$port"
    docker logs "$name-nginx" > "$work/log" 2>&1
    docker exec "$name-nginx" sh -c 'cat /etc/nginx/nginx.conf /etc/nginx/conf.d/*' > "$work/config"
    docker exec "$name-nginx" sh -c 'cat /proc/[0-9]*/cmdline' > "$work/processes" 2>/dev/null || true
    grep -q abbruch "$work/log" || fail "Der Abbruch fehlt im Log, die Suche nach dem Geheimnis wäre wertlos"
    for place in log config processes; do
        if grep -qaf "$work/secret" "$work/$place"; then fail "Das Geheimnis steht in: $place"; fi
    done
    if grep -qa 'LANGE-ROLLE' "$work/log"; then fail "Rollen stehen im Log"; fi
    echo "ok      Geheimnis weder in Log noch Konfiguration noch Prozessliste"
    docker rm -f "$name-echo" "$name-nginx" >/dev/null
}

# refuse <Titel> <erwartete Meldung> <docker-Argumente…>: Der Container muss sich mit einer Meldung beenden, statt ohne Schalter zu laufen
refuse() {
    local title=$1 message=$2 code
    shift 2
    docker run -d --name "$name-nginx" -e BACKEND_UPSTREAM=http://127.0.0.1:8000 "$@" "$frontend_image" >/dev/null
    code="$(timeout 30 docker wait "$name-nginx")" || fail "$title: nginx läuft trotzdem"
    [ "$code" != 0 ] || fail "$title: Ende ohne Fehlercode"
    docker logs "$name-nginx" 2>&1 | grep -F -- "$message" >/dev/null || fail "$title: Meldung fehlt"
    docker rm -f "$name-nginx" >/dev/null
    echo "ok      $title: Start abgebrochen"
}

probe "Heimbetrieb ohne Schalter, Port 80" off 80
probe "Schalter ausdrücklich aus, Port 8080" off 8080 -e KIKOKON_LOGIN_PROXY_ENABLED=false
probe "Proxy-Betrieb, Port 80" on 80 -e KIKOKON_LOGIN_PROXY_ENABLED=true
probe "Ohne Schalter, wie OpenShift und schreibgeschützt" off 8080 "${restricted[@]}" "${config_folder[@]}"
probe "Proxy-Betrieb, wie OpenShift und schreibgeschützt" on 8080 "${restricted[@]}" "${config_folder[@]}" \
    -e KIKOKON_LOGIN_PROXY_ENABLED=true
echo "== Unklare Einstellungen"
refuse "Unbekannter Wert" "KIKOKON_LOGIN_PROXY_ENABLED hat einen unbekannten Wert" -e KIKOKON_LOGIN_PROXY_ENABLED=ein
# Ohne beschreibbaren Ordner bricht schon das nginx-Grundimage ab
refuse "Ordner nicht beschreibbar" "Read-only file system" "${restricted[@]}" -e KIKOKON_LOGIN_PROXY_ENABLED=true
# Ein Ordner an der Stelle der Datei: Nur das eigene Skript kann nicht schreiben
refuse "Datei nicht beschreibbar" "login-proxy.inc ist nicht beschreibbar" "${restricted[@]}" "${config_folder[@]}" \
    --tmpfs /etc/nginx/conf.d/login-proxy.inc -e KIKOKON_LOGIN_PROXY_ENABLED=true

echo "Alle Prüfungen bestanden."
