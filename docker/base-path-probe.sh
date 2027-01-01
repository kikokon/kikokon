#!/usr/bin/env bash
# Prüft unter Linux mit Docker am echten nginx des Frontend-Images den Betrieb unter einem Unterpfad (KIKOKON_BASE_PATH, TW-846):
#   docker/base-path-probe.sh <frontend-image> <image-mit-python>
# Als zweites Image genügt das Backend-Image, daraus läuft nur Python. Dieses Gegenstück nennt die Anfrage, die beim Backend ankommt.
# Alle Werte sind Wegwerfwerte, die Container werden am Ende entfernt.
set -euo pipefail

[ $# -eq 2 ] || { echo "Aufruf: $0 <frontend-image> <image-mit-python>" >&2; exit 2; }
frontend_image=$1
python_image=$2
name="kikokon-base-path-probe-$$"
work="$(mktemp -d)"
base=/org.example.kikokon-t
# Wie OpenShift, zusätzlich mit schreibgeschütztem Wurzelverzeichnis
restricted=(--user 1000680000:0 --cap-drop ALL --security-opt no-new-privileges
            --sysctl net.ipv4.ip_unprivileged_port_start=1024 --read-only
            --tmpfs /tmp:mode=1777 --tmpfs /var/cache/nginx:mode=1777)
config_folder=(--tmpfs /etc/nginx/conf.d:mode=1777)

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then docker logs --tail 40 "$name-nginx" 2>&1 || true; fi
    docker rm -f "$name-echo" "$name-nginx" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

fail() {
    echo "FEHLER  $1"
    exit 1
}

cat > "$work/probe.py" <<'PYTHON'
import gzip
import hashlib
import http.client
import http.server
import json
import posixpath
import re
import socket
import sys
import time

http.client._MAXLINE = 1 << 20  # Das Gegenstück soll lange Kopfzeilen annehmen, die Grenze setzt nginx
BASE = "/org.example.kikokon-t"
SPOOF = ("X-Forwarded-User: chefin", "X-Forwarded-Groups: tw-admins", "X-Forwarded-Role: ADMIN", "X-Forwarded-Subject: 1",
         "X-KIKokon-Proxy-Secret: geheim", "X-KIKokon-Login-Proxy: aus", "X-Forwarded-Proto: https")
PROTECTED = {line.split(":")[0].lower() for line in SPOOF}


class Echo(http.server.BaseHTTPRequestHandler):
    """Antwortet mit der empfangenen Anfrage."""

    def do_GET(self):
        content = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({"path": self.path, "headers": self.headers.items(), "size": len(content),
                           "sha256": hashlib.sha256(content).hexdigest()}).encode()
        self.send_response(200)
        self.send_header("X-Echo", "1")
        # Wie Django: immer Path=/, keine Domain
        self.send_header("Set-Cookie", "csrftoken=neu; expires=Fri, 30 Dec 2099 10:00:00 GMT; Max-Age=31449600; Path=/; SameSite=Lax; Secure")
        self.send_header("Set-Cookie", 'sessionid=""; expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/; SameSite=Lax')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


def get(port, path, *lines, body=b""):
    """Rohe Anfrage: Der Pfad kommt genau so bei nginx an. Mit Inhalt wird daraus ein POST."""
    head = [f"{'POST' if body else 'GET'} {path} HTTP/1.1", "Host: portal.example.org", "Connection: close", *lines]
    head += [f"Content-Length: {len(body)}"] if body else []
    with socket.create_connection(("127.0.0.1", port), timeout=15) as connection:
        connection.sendall("\r\n".join([*head, "", ""]).encode() + body)
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, content = answer.partition(b"\r\n\r\n")
    first, *rest = head.decode("latin-1").split("\r\n")
    pairs = [(name.lower(), value.strip()) for name, _, value in (line.partition(":") for line in rest)]
    headers = dict(pairs) | {"set-cookie": [value for name, value in pairs if name == "set-cookie"]}
    if headers.get("transfer-encoding") == "chunked":
        plain, rest_of = b"", content
        while (size := int(rest_of.split(b"\r\n", 1)[0], 16)):
            rest_of = rest_of.split(b"\r\n", 1)[1]
            plain, rest_of = plain + rest_of[:size], rest_of[size + 2:]
        content = plain
    return int(first.split()[1]), headers, content


def expect(label, wanted, actual):
    if wanted != actual:
        sys.exit(f"FEHLER  {label}: erwartet {wanted}, erhalten {actual}")
    print(f"ok      {label}")


def addresses(html):
    return re.findall(r'(?:href|src|content)="(/[^"]*)"', html)


def cookie_paths(port, path):
    """Pfade der beiden Cookies, das zweite ist das zum Löschen. Alles andere daran muss bleiben, wie es das Gegenstück gesendet hat."""
    cookies = get(port, path)[1]["set-cookie"]
    if len(cookies) != 2 or any("domain" in line.lower() for line in cookies) or "Secure" not in cookies[0] or "Max-Age=0" not in cookies[1]:
        sys.exit(f"FEHLER  {path}: Cookies verändert: {cookies}")
    return [part.strip().removeprefix("Path=") for line in cookies for part in line.split(";") if part.strip().startswith("Path=")]


def cookies_received(port, path, *lines):
    return [value for name, value in json.loads(get(port, path, *lines)[2])["headers"] if name.lower() == "cookie"]


def last(header, wanted):
    """Wie Django: Bei gleichen Namen gilt das letzte Cookie."""
    return dict(part.strip().split("=", 1) for part in header.split(";")).get(wanted)


def loaded_files(port):
    """Alle Dateien, die Skripte und Stile unter dem Unterpfad nachladen, ab index.html der Reihe nach verfolgt."""
    page = get(port, f"{BASE}/")[2].decode()
    waiting = [url for url in addresses(page) if url.endswith((".js", ".css"))]
    found, wrong = set(waiting), []
    while waiting:
        url = waiting.pop()
        status, headers, content = get(port, url)
        kind = headers.get("content-type", "")
        if status != 200 or not content or "text/html" in kind:
            wrong.append((url, status, kind))
            continue
        text = content.decode("utf-8", "replace")
        if url.endswith(".js"):
            # import("./x.js"), from"./x.js" und die Liste, die Vite vorab lädt
            names = re.findall(r"""(?:from|import)\s*\(?\s*["'`](\.[^"'`]+\.js)["'`]""", text)
            for block in re.findall(r"m\.f\s*=\s*\[(.*?)\]|m\.f\s*\|\|\s*\(m\.f\s*=\s*\[(.*?)\]", text):
                names += re.findall(r"""["'`]([^"'`]+\.(?:js|css))["'`]""", "".join(block))
        elif url.endswith(".css"):
            names = [name for name in re.findall(r"""url\(["']?([^"')]+)["']?\)""", text) if not name.startswith(("data:", "#"))]
        else:
            names = []
        for name in names:
            target = name.split("?")[0].split("#")[0]
            # Wie im Browser: ab / von der Wurzel, sonst relativ zur Datei, die sie nennt
            target = posixpath.normpath(posixpath.join(posixpath.dirname(url), target))
            if target not in found:
                found.add(target)
                waiting.append(target)
    return found, wrong


def check(login_proxy, with_base, port):
    for _ in range(150):
        try:
            if get(port, "/api/v1/health")[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.2)
    else:
        sys.exit("FEHLER  nginx oder Gegenstück antwortet nicht")

    status, headers, index = get(port, "/")
    plain = index.decode()
    expect("Wurzel: Oberfläche", (200, True, False), (status, "etag" in headers, "cache-control" in headers))
    expect("Wurzel: kein Unterpfad in index.html", (True, False), ('content="/"' in plain, BASE in plain))
    expect("Wurzel: Seite neu laden", index, get(port, "/tasks?task=1")[2])
    script = next(url for url in addresses(plain) if url.startswith("/assets/") and url.endswith(".js"))
    expect("Wurzel: Skript", (200, True), (get(port, script)[0], "javascript" in get(port, script)[1]["content-type"]))
    expect("Wurzel: Health", "/api/v1/health", json.loads(get(port, "/api/v1/health")[2])["path"])
    for path in ("/api/v1/auth/status", "/media/a.png"):
        expect(f"{path}: Cookies gelten direkt für die ganze Adresse", ["/", "/"], cookie_paths(port, path))
        expect(f"{path}: ohne Cookie kommt keines an", [], cookies_received(port, path))
    if not with_base:
        twice = "sessionid=eins; a=b; sessionid=zwei"
        expect("Ohne Einstellung bleiben Cookies unverändert", [twice], cookies_received(port, "/api/v1/tasks", f"Cookie: {twice}"))
        expect("Ohne Einstellung bleibt der Pfad unbekannt", index, get(port, f"{BASE}/")[2])
        return

    status, headers, _ = get(port, f"{BASE}?a=1")
    expect("Ohne Schrägstrich: Weiterleitung ohne Host und Port", (302, f"{BASE}/?a=1"), (status, headers.get("location")))
    for path in ("/", "/tasks", "/settings/users", "/TW-1", "/index.html", "/gibt/es/nicht"):
        status, headers, content = get(port, BASE + path)
        expect(f"{path}: Seite", (200, "no-cache", True), (status, headers.get("cache-control"), "text/html" in headers["content-type"]))
        expect(f"{path}: Adressen", plain.replace('="/', f'="{BASE}/'), content.decode())
        expect(f"{path}: alle im Pfad", [], [url for url in addresses(content.decode()) if not url.startswith(f"{BASE}/")])
    files = [url for url in addresses(plain) if url != "/"]
    for path in (*files, "/sw.js", "/brand/DM-Sans-Variable.ttf", "/excalidraw-assets/fonts/Virgil/Virgil-Regular.woff2"):
        direct, below = get(port, path), get(port, BASE + path)
        expect(f"{path}: gleiche Datei", (direct[0], direct[1].get("content-type"), direct[2] == below[2]),
               (below[0], below[1].get("content-type"), True))
        expect(f"{path}: keine Ersatzseite", False, below[2].lstrip().lower().startswith(b"<!doctype"))
    loaded, wrong = loaded_files(port)
    expect("Nachgeladene Dateien: alle im Pfad", [], sorted(url for url in loaded if not url.startswith(f"{BASE}/")))
    expect("Nachgeladene Dateien: alle erreichbar", [], wrong)
    # Ohne Treffer hätte die Suche nach nachgeladenen Dateien nichts geprüft
    kinds = {end: sum(url.endswith(end) for url in loaded) for end in (".js", ".css", ".woff2", ".ttf")}
    print(f"        gefunden: {kinds}")
    expect("Nachgeladene Dateien: Skripte, Stile und Schriften gefunden", True,
           kinds[".js"] > 5 and kinds[".css"] > 1 and kinds[".woff2"] > 1 and kinds[".ttf"] > 0)

    for path in ("/", "/tasks"):
        _, headers, packed = get(port, BASE + path, "Accept-Encoding: gzip")
        expect(f"{path}: gepackt", "gzip", headers.get("content-encoding"))
        expect(f"{path}: gepackt mit denselben Adressen", plain.replace('="/', f'="{BASE}/'), gzip.decompress(packed).decode())
    expect("Service Worker wird nicht zwischengespeichert", "no-cache", get(port, f"{BASE}/sw.js")[1].get("cache-control"))

    for path, arrives in (
        ("/api/v1/tasks?q=a%20b&r=%2F", "/api/v1/tasks?q=a%20b&r=%2F"), ("/media/a%20b.png", "/media/a%20b.png"),
        ("//api/v1/tasks", "/api/v1/tasks"), ("/%61pi/v1/tasks", "/api/v1/tasks"), ("/api%2Fv1/tasks", "/api/v1/tasks"),
        ("/%2Fapi/v1/tasks", "/api/v1/tasks"), ("/x/../api/v1/tasks", "/api/v1/tasks"), ("/x/%2e%2e/api/v1/tasks", "/api/v1/tasks"),
        ("/api/v1/a%3Fb%23c%25d", "/api/v1/a%3Fb%23c%25d"), ("/api/v1/a%0Ab", "/api/v1/a%0Ab"),
    ):
        expect(f"{path}: kommt ohne Pfad an", arrives, json.loads(get(port, BASE + path)[2])["path"])
    large = bytes(range(256)) * 8192  # 2 MB, mehr als nginx im Speicher hält
    arrived = json.loads(get(port, f"{BASE}/api/v1/upload?a=1", "Content-Type: application/octet-stream", body=large)[2])
    expect("POST mit 2 MB kommt vollständig an", ("/api/v1/upload?a=1", len(large), hashlib.sha256(large).hexdigest()),
           (arrived["path"], arrived["size"], arrived["sha256"]))
    for path in ("/api/v1/auth/status", "/media/a.png", "//api/v1/tasks", "/%61pi/v1/tasks"):
        expect(f"{path}: Cookies gelten nur im Pfad, auch das zum Löschen", [f"{BASE}/"] * 2, cookie_paths(port, BASE + path))
    for path in ("/api/v1/tasks", "/media/a.png"):
        expect(f"{path}: ohne Cookie kommt keines an", [], cookies_received(port, BASE + path))
        expect(f"{path}: fremde Cookies bleiben", ["a=b"], cookies_received(port, BASE + path, "Cookie: a=b"))
        # Der Browser nennt das Cookie des Pfads zuerst, das für die ganze Adresse danach
        (header,) = cookies_received(port, BASE + path, "Cookie: csrftoken=pfad; sessionid=pfad; a=b; csrftoken=wurzel; sessionid=wurzel")
        expect(f"{path}: das Cookie des Pfads gilt", ("pfad", "pfad", "b"), tuple(last(header, name) for name in ("csrftoken", "sessionid", "a")))
        # nginx liest $cookie_csrftoken ohne Groß- und Kleinschreibung, Django unterscheidet
        for sent in ("csrfToken=fremd; csrftoken=eigen", "SessionId=fremd; sessionid=eigen; CSRFTOKEN=fremd; csrftoken=eigen"):
            (header,) = cookies_received(port, BASE + path, f"Cookie: {sent}")
            wanted = dict(part.split("=") for part in sent.split("; "))
            expect(f"{path}: Schreibweise zählt ({sent})", wanted, {name: last(header, name) for name in wanted})
            expect(f"{path}: direkt unverändert ({sent})", [sent], cookies_received(port, path, f"Cookie: {sent}"))
        twice = "sessionid=eins; csrftoken=eins; sessionid=zwei; csrftoken=zwei"
        expect(f"{path}: gleiche Cookies direkt unverändert", [twice], cookies_received(port, path, f"Cookie: {twice}"))
        (header,) = cookies_received(port, BASE + path, "Cookie: csrftoken=pfad")
        expect(f"{path}: kein leeres Cookie dazu", ("pfad", None), (last(header, "csrftoken"), last(header, "sessionid")))
    for path in ("/assets", "/brand", "/assets/", "/brand/"):
        expect(f"{path}: keine Umleitung mit dem Namen des Servers", (200, None), (lambda r: (r[0], r[1].get("location")))(get(port, BASE + path)))
    # Grenzen für lange Kopfzeilen (TW-854) gelten auch unter dem Pfad
    long = "x" * 100_000
    for start in (BASE, ""):
        status, _, content = get(port, f"{start}/api/v1/tasks", f"X-Forwarded-Groups: {long}")
        if login_proxy:
            expect(f"100000 Zeichen Rollen kommen an ({start or 'direkt'})", (200, [long]),
                   (status, [v for n, v in json.loads(content)["headers"] if n.lower() == "x-forwarded-groups"]))
            status, _, content = get(port, f"{start}/api/v1/tasks", f"X-Forwarded-Groups: {long * 2}")
            expect(f"Zu lange Kopfzeile mit Meldung ({start or 'direkt'})", (431, True), (status, "zu groß" in content.decode()))
        else:
            expect(f"Lange Kopfzeile ohne Anmelde-Proxy wie bisher abgelehnt ({start or 'direkt'})", 400, status)
    # Alles, was beim Backend ankommt, hat dieselben Regeln durchlaufen wie ohne Pfad
    for path in ("/api/v1/tasks", "/media/a.png", "//api//v1/tasks", "/%2Fapi/v1/tasks", "/x/%2e%2e/api/v1/tasks", "/%61pi/v1/tasks",
                 "/api%2Fv1/tasks", "/../media/a.png", "/API/v1/tasks", f"{BASE}/api/v1/tasks", "/api;/v1", "/api"):
        status, headers, content = get(port, BASE + path, *SPOOF)
        if "x-echo" not in headers:
            print(f"ok      {path}: erreicht das Backend nicht ({status})")
            continue
        area = "/media/a.png" if json.loads(content)["path"].startswith("/media/") else "/api/v1/tasks"
        below, direct = (sorted((name.lower(), value) for name, value in json.loads(answer)["headers"] if name.lower() in PROTECTED)
                         for answer in (content, get(port, area, *SPOOF)[2]))
        expect(f"{path}: geschützte Kopfzeilen wie ohne Pfad", direct, below)
        expect(f"{path}: Kennzeichen des Anmelde-Proxys", ["on"] if login_proxy else ["aus"],
               [value for name, value in below if name == "x-kikokon-login-proxy"])
        expect(f"{path}: Benutzer vom Browser", login_proxy, ("x-forwarded-user", "chefin") in below)


if sys.argv[1] == "serve":
    http.server.ThreadingHTTPServer(("127.0.0.1", 8000), Echo).serve_forever()
else:
    check(sys.argv[2] == "on", sys.argv[3] == "on", int(sys.argv[4]))
PYTHON
chmod 755 "$work"
chmod 444 "$work/probe.py"

# probe <Titel> <Anmelde-Proxy on|off> <Unterpfad on|off> <Port> <docker-Argumente…>
probe() {
    local title=$1 login_proxy=$2 with_base=$3 port=$4
    shift 4
    echo "== $title"
    docker run -d --name "$name-nginx" -e BACKEND_UPSTREAM=http://127.0.0.1:8000 "$@" "$frontend_image" >/dev/null
    docker run -d --name "$name-echo" --network "container:$name-nginx" -v "$work:/probe:ro" \
        --entrypoint python "$python_image" -u /probe/probe.py serve >/dev/null
    docker exec "$name-echo" python /probe/probe.py check "$login_proxy" "$with_base" "$port"
    docker rm -f "$name-echo" "$name-nginx" >/dev/null
}

# refuse <Titel> <erwartete Meldung> <docker-Argumente…>: Der Container muss sich mit einer Meldung beenden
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

probe "Ohne Unterpfad" off off 80
probe "Unterpfad" off on 80 -e KIKOKON_BASE_PATH="$base/"
probe "Unterpfad und Anmelde-Proxy" on on 80 -e KIKOKON_BASE_PATH="$base" -e KIKOKON_LOGIN_PROXY_ENABLED=true
probe "Unterpfad und Anmelde-Proxy, wie OpenShift und schreibgeschützt" on on 8080 "${restricted[@]}" "${config_folder[@]}" \
    -e KIKOKON_BASE_PATH="$base/" -e KIKOKON_LOGIN_PROXY_ENABLED=true
echo "== Ungültige Einstellungen"
refuse "Anführungszeichen" "KIKOKON_BASE_PATH ist ungültig" -e KIKOKON_BASE_PATH='/a"; return 200;'
refuse "Pfad der API" "KIKOKON_BASE_PATH ist ungültig" -e KIKOKON_BASE_PATH=/api/kikokon
refuse "Datei nicht beschreibbar" "base-path.inc ist nicht beschreibbar" "${restricted[@]}" "${config_folder[@]}" \
    --tmpfs /etc/nginx/conf.d/base-path.inc -e KIKOKON_BASE_PATH="$base/"

echo "Alle Prüfungen bestanden."
