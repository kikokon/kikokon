#!/usr/bin/env bash
# Prüft unter Linux mit Docker die Vorlage docker/oauth2-proxy.yaml am echten oauth2-proxy, mit einem nachgestellten Anmeldedienst:
#   docker/oauth2-proxy-probe.sh <image-mit-python>
# Als Image genügt das Backend-Image. Alle Werte und Schlüssel sind Wegwerfwerte, die Container werden am Ende entfernt.
set -euo pipefail

[ $# -eq 1 ] || { echo "Aufruf: $0 <image-mit-python>" >&2; exit 2; }
python_image=$1
here="$(cd "$(dirname "$0")" && pwd)"
compose="$here/docker-compose.oauth2-proxy.yml"
proxy_image="$(sed -n 's/^ *image: \(quay\.io.*\)$/\1/p' "$compose")"
name="kikokon-oauth2-proxy-probe-$$"
work="$(mktemp -d)"

cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then for part in proxy net; do docker logs --tail 25 "$name-$part" 2>&1 || true; done; fi
    docker rm -f "$name-proxy" "$name-net" >/dev/null 2>&1 || true
    rm -rf "$work"
    exit "$status"
}
trap cleanup EXIT

for file in secret client cookie; do od -An -N16 -tx1 /dev/urandom | tr -d ' \n' > "$work/$file"; done
cp "$here/oauth2-proxy.yaml" "$work/config.yaml"
cat > "$work/probe.py" <<'PYTHON'
import base64
import hashlib
import http.client
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

SECRET, CLIENT = (open(f"/probe/{name}", encoding="ascii").read() for name in ("secret", "client"))
BASE = os.environ.get("PROBE_BASE", "")
COOKIE = "_oauth2_proxy" + ("_pfad" if BASE else "")  # eigener Name, damit die Sitzung der Wurzel nicht gilt
ISSUER = "http://127.0.0.1:9000"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
WRONG = rsa.generate_private_key(public_exponent=65537, key_size=2048)
STATE = {"claims": {}, "key": KEY, "nonce": None, "codes": {}, "scope": "", "userinfo": 0, "ttl": 300, "refresh": False}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def number(value):
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def token(nonce):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": "kikokon", "iat": now, "exp": now + STATE["ttl"], "nonce": STATE["nonce"] or nonce, **STATE["claims"]}
    head = b64(json.dumps({"alg": "RS256", "kid": "probe", "typ": "JWT"}).encode())
    text = f"{head}.{b64(json.dumps(claims).encode())}"
    return f"{text}.{b64(STATE['key'].sign(text.encode(), padding.PKCS1v15(), hashes.SHA256()))}"


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, code, body, **headers):
        raw = json.dumps(body).encode()
        self.send_response(code)
        for key, value in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **headers}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class Login(Handler):
    """Nachgestellter Anmeldedienst. userinfo_endpoint fehlt absichtlich."""

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/.well-known/openid-configuration":
            self.reply(200, {
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/auth", "token_endpoint": f"{ISSUER}/token",
                "jwks_uri": f"{ISSUER}/keys", "id_token_signing_alg_values_supported": ["RS256"],
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "code_challenge_methods_supported": ["S256"],
            })
        elif url.path == "/keys":
            public = KEY.public_key().public_numbers()
            self.reply(200, {"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "probe", "n": number(public.n), "e": number(public.e)}]})
        elif url.path == "/auth":
            code = secrets.token_urlsafe(16)
            STATE["codes"][code], STATE["scope"] = query, query["scope"]
            back = urllib.parse.urlencode({"code": code, "state": query["state"]})
            self.reply(302, {}, Location=f"{query['redirect_uri']}?{back}")
        else:
            STATE["userinfo"] += 1
            self.reply(404, {})

    def do_POST(self):
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        answer = {"access_token": "undurchsichtig", "token_type": "Bearer", "expires_in": STATE["ttl"]}
        if form.get("grant_type") == "refresh_token":
            if not STATE["refresh"] or form.get("refresh_token") != "erneuern":
                return self.reply(400, {"error": "invalid_grant"})
            return self.reply(200, {**answer, "refresh_token": "erneuern", "id_token": token(None)})
        asked = STATE["codes"].pop(form.get("code"), None)
        basic = base64.b64decode((self.headers.get("Authorization") or " ").split(" ", 1)[1]).decode()
        if not asked or CLIENT not in (form.get("client_secret"), basic.partition(":")[2]):
            return self.reply(400, {"error": "invalid_grant"})
        if b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) != asked.get("code_challenge"):
            return self.reply(400, {"error": "invalid_grant", "error_description": "PKCE"})
        if STATE["refresh"]:
            answer["refresh_token"] = "erneuern"
        self.reply(200, {**answer, "id_token": token(asked.get("nonce"))})


class Echo(Handler):
    def do_GET(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.reply(200, {"path": self.path, "headers": [(k.lower(), v.encode("latin-1").decode("utf-8", "replace")) for k, v in self.headers.items()]})

    do_POST = do_PUT = do_GET


class Control(Handler):
    def do_POST(self):
        change = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        change["key"] = WRONG if change.pop("wrong_key", False) else KEY
        STATE.update({"nonce": None, "ttl": 300, "refresh": False, **change})
        self.reply(200, {"scope": STATE["scope"], "userinfo": STATE["userinfo"]})


def serve():
    for port, handler in ((9000, Login), (8080, Echo), (9001, Control)):
        threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever).start()


def call(port, method, path, headers=(), body=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for name, value in (("Host", "kikokon.example.org"), *headers, ("Content-Length", str(len(body or b"")))):
        connection.putheader(name, value.encode())
    connection.endheaders(body or b"")
    answer = connection.getresponse()
    return answer, answer.read()


def control(**change):
    return json.loads(call(9001, "POST", "/", body=json.dumps(change).encode())[1])


def proxy(method, path, *headers):
    answer, body = call(4180, method, path if path == "/ping" else BASE + path, headers)
    return answer.status, answer.headers, body


def check_paths(headers):
    """Jedes gesetzte oder gelöschte Cookie gilt genau für den Unterpfad. Gibt die Namen zurück."""
    names = set()
    for line in headers.get_all("Set-Cookie") or []:
        name = line.split("=", 1)[0]
        if f"path={BASE}/" not in [part.strip().lower() for part in line.split(";")] or "domain=" in line.lower():
            sys.exit(f"FEHLER  Cookie {name} gilt nicht genau für {BASE}/")
        names.add(name)
    return names


def login(**change):
    """Anmeldung wie im Browser. Gibt das Cookie zurück oder den HTTP-Code der Absage."""
    control(**change)
    cookies = {}

    def keep(headers):
        for line in headers.get_all("Set-Cookie") or []:
            key, _, value = line.split(";")[0].partition("=")
            cookies[key] = value
            if "HttpOnly" not in line or "Secure" not in line or "SameSite=Lax" not in line:
                sys.exit(f"FEHLER  Cookie {key} ist nicht geschützt")
        return check_paths(headers)

    status, headers, _ = proxy("GET", "/oauth2/start?rd=%2Ftasks")
    if not any("csrf" in name for name in keep(headers)):
        sys.exit("FEHLER  Beim Start der Anmeldung fehlt das CSRF-Cookie")
    answer, _ = call(9000, "GET", headers["Location"].removeprefix(ISSUER))
    back = urllib.parse.urlsplit(answer.headers["Location"])
    if f"{back.scheme}://{back.netloc}{back.path}" != f"https://kikokon.example.org{BASE}/oauth2/callback":
        sys.exit("FEHLER  falsche Rücksprungadresse")
    status, headers, _ = proxy("GET", f"{back.path.removeprefix(BASE)}?{back.query}", ("Cookie", "; ".join(f"{k}={v}" for k, v in cookies.items())))
    if status != 302:
        return status
    keep(headers)
    return "Cookie", "; ".join(f"{k}={v}" for k, v in cookies.items() if v)


def identity(method, path, *headers):
    status, _, body = proxy(method, path, *headers)
    if status != 200:
        return status
    return sorted((k, v) for k, v in json.loads(body)["headers"]
                  if k in ("x-forwarded-user", "x-forwarded-groups", "x-forwarded-subject", "x-forwarded-name", "x-forwarded-email",
                           "x-forwarded-participant", "x-forwarded-role") or k.startswith(("x-kikokon", "x-pvp")))


def expect(label, wanted, actual):
    if wanted != actual:
        sys.exit(f"FEHLER  {label}: erwartet {wanted!r}, erhalten {actual!r}".replace(SECRET, "<geheimnis>"))
    print(f"ok      {label}")


FORGED = [(name, "chefin") for name in ("X-Forwarded-User", "X-Forwarded-Groups", "X-Forwarded-Subject", "X-Forwarded-Name", "X-Forwarded-Email",
                                       "X-Forwarded-Participant", "X-Forwarded-Role", "X-KIKokon-Proxy-Secret", "X-KIKokon-Login-Proxy",
                                       "X-KIKokon-User", "X-KIKokon-Role", "X-PVP-USERID", "X-PVP-GID", "X-PVP-ROLES", "x-pvp-principal-name",
                                       "X-PVP-GIVEN-NAME", "X-PVP-GIVENNAME", "X-PVP-MAIL", "X-PVP-PARTICIPANT-ID")]
PROOF = [("x-kikokon-proxy-secret", SECRET)]
OPEN = (("GET", "/api/v1/health"), ("POST", "/api/v1/cicd/forgejo-webhook"), ("POST", "/api/v1/cicd/job-failure"), ("POST", "/api/v1/cicd/webhook"),
        ("POST", "/api/v1/compliance/security-alerts/ci-audit"), ("POST", "/api/v1/compliance/security-alerts/resolve-missing"),
        ("POST", "/api/v1/projects/sbom-metrics"), ("POST", "/api/v1/projects/sbom-upload"), ("POST", "/api/v1/servicedesk/webhook/generic"))
CLOSED = (("POST", "/api/v1/health"), ("GET", "/api/v1/healthx"), ("GET", "/api/v1/health/../tasks"), ("GET", "/api/v1/tasks?x=/api/v1/health"),
          ("GET", "/api/v1/cicd/webhook"), ("POST", "/api/v1/servicedesk/webhook/a/b"), ("POST", "/api/v1/projects/sbom-upload/x"),
          ("GET", "/api/v1/tasks#/api/v1/health"), ("GET", "/x/api/v1/health"), ("GET", "/api/v1/tasks"), ("PUT", "/api/v1/tasks/1"))


def check(profile):
    for _ in range(100):
        try:
            if proxy("GET", "/ping")[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.2)
    else:
        sys.exit("FEHLER  oauth2-proxy antwortet nicht")
    if profile == "portal":
        person = {"sub": "wechselt-je-anmeldung", "urn:example:oidc.gid": "AT:TEST:1:Zoe", "urn:example:oidc.userid": "zoe@test",
                  "given_name": "Zoë", "family_name": "Müller-Straßer", "participant_id": "AT:TEST:FREMD"}
        wanted = [("x-forwarded-email", "AT:TEST:1:Zoe"), ("x-forwarded-name", "Zoë,Müller-Straßer"), ("x-forwarded-participant", "AT:TEST:FREMD"),
                  ("x-forwarded-subject", "AT:TEST:1:Zoe"), ("x-forwarded-user", "zoe@test"), *PROOF]
        text = "APP_LESEN(OKZ=TEST-01,OKZ=TEST-02);APP_ADMIN()"
        for roles, header in ((text, text), (text.split(";"), text.replace(";", ",")), ([], None), (None, None)):
            claims = person if roles is None else {**person, "urn:example:oidc.roles": roles}
            cookie = login(claims=claims)
            groups = [("x-forwarded-groups", header)] if header else []
            expect(f"Rollen {roles!r}", sorted(wanted + groups), identity("GET", "/api/v1/tasks", cookie, *FORGED))
        state = control(claims=person)
        expect("Nur scope=openid, keine Abfrage von Userinfo", {"scope": "openid", "userinfo": 0}, state)
        end = "https://login.example.org/logout?client_id=kikokon"
        for target, wanted in ((end, end), ("https://fremd.example.org/", "/")):
            _, headers, _ = proxy("GET", "/oauth2/sign_out?rd=" + urllib.parse.quote(target, safe=""))
            expect(f"Abmelden mit Ziel {target}", wanted, headers["Location"])
        expect("Ohne Kennung keine Anmeldung", True, login(claims={k: v for k, v in person.items() if "gid" not in k}) in (403, 500))
        return
    person = {"sub": "3f1c", "preferred_username": "zoe", "name": "Müller, Zoë", "email": "zoe@example.org", "groups": ["tw-dev", "tw-po"]}
    wanted = [("x-forwarded-email", "zoe@example.org"), ("x-forwarded-groups", "tw-dev,tw-po"), ("x-forwarded-name", "Müller, Zoë"),
              ("x-forwarded-subject", "3f1c"), ("x-forwarded-user", "zoe"), *PROOF]
    cookie = login(claims=person)
    expect("Angaben kommen je einmal an", wanted, identity("GET", "/api/v1/tasks", cookie))
    expect("Gefälschte Header wirken nicht", wanted, identity("GET", "/api/v1/tasks", cookie, *FORGED))
    # Mit „Connection“ kann der Browser einzelne Header des Proxys entfernen, aber nie eigene einschleusen. Das Backend weist dann ab.
    for name, _ in FORGED[:6]:
        for value in (name, f"close, {name}"):
            left = identity("GET", "/api/v1/tasks", cookie, ("Connection", value), *FORGED)
            expect(f"Connection: {value}", True, isinstance(left, list) and not set(left) - set(wanted))
    empty = login(claims={"sub": "3f1c", "email": "zoe@example.org"})
    expect("Auch nicht, wenn der Anmeldedienst wenig liefert", [wanted[0], wanted[3], *PROOF], identity("GET", "/", empty, *FORGED))
    expect("Ohne E-Mail keine Anmeldung", True, login(claims={"sub": "3f1c"}) in (403, 500))
    unverified = login(claims={**person, "email_verified": False})
    expect("Unbestätigte E-Mail sperrt nicht aus", wanted, identity("GET", "/", unverified))
    expect("Oberfläche ohne Anmeldung führt zum Anmeldedienst", (302, True),
           (lambda r: (r[0], (r[1]["Location"] or "").startswith(f"{ISSUER}/auth")))(proxy("GET", "/tasks")))
    for method, path in CLOSED:
        for headers in ((), FORGED, [("Authorization", "Bearer abc"), ("X-API-Key", "abc")], [("X-Forwarded-Uri", "/api/v1/health"), ("X-Original-Url", "/api/v1/health")]):
            status = proxy(method, path, *headers)[0]
            expect(f"{method} {path} ohne Anmeldung gesperrt", True, status in (301, 302, 307, 308, 401, 403))
    expect("API ohne Anmeldung", 401, proxy("GET", "/api/v1/tasks")[0])
    expect("/ping antwortet ohne Unterpfad", 200, call(4180, "GET", "/ping")[0].status)
    if BASE:
        expect("Der Unterpfad geht unverändert weiter", f"{BASE}/api/v1/tasks?a=%2F",
               json.loads(proxy("GET", "/api/v1/tasks?a=%2F", login(claims=person))[2])["path"])
        for method, path in OPEN:
            expect(f"{method} {path} ohne Unterpfad gesperrt", True, call(4180, method, path)[0].status in (302, 401, 403))
        _, headers, _ = proxy("GET", "/oauth2/sign_out?rd=" + urllib.parse.quote(f"{BASE}/", safe=""), cookie)
        expect("Abmelden führt zurück in den Unterpfad", f"{BASE}/", headers["Location"])
        expect("Abmelden löscht das Cookie im Unterpfad", True, COOKIE in check_paths(headers))
        expect("Ein Cookie mit dem Namen der Wurzel gilt nicht", 401,
               proxy("GET", "/api/v1/tasks", ("Cookie", cookie[1].replace(COOKIE, "_oauth2_proxy")))[0])
        for method, path in OPEN:
            expect(f"{method} {path}: Ein Punkt im Unterpfad ist kein beliebiges Zeichen", True,
                   call(4180, method, BASE.replace(".", "X") + path)[0].status in (302, 401, 403))
    for method, path in OPEN:
        expect(f"{method} {path} offen, gefälschte Header wirken nicht", PROOF, identity(method, path, *FORGED))
        kept = [v for k, v in json.loads(proxy(method, path, ("X-Webhook-Secret", "abc"))[2])["headers"] if k == "x-webhook-secret"]
        expect(f"{method} {path} behält seinen eigenen Nachweis", ["abc"], kept)
    expect("Verändertes Cookie gilt nicht", 401, proxy("GET", "/api/v1/tasks", (cookie[0], cookie[1][:-6] + "AAAAAA"))[0])
    expect("Falsche Unterschrift", True, login(claims=person, wrong_key=True) in (403, 500))
    expect("Falsche Nonce", True, login(claims=person, nonce="fremd") in (403, 500))
    expect("Token für eine andere Anwendung", True, login(claims={**person, "aud": "andere"}) in (403, 500))
    short = login(claims=person, ttl=2)
    renewed = login(claims=person, refresh=True)
    control(claims={**person, "groups": ["tw-dev"]}, refresh=True)
    time.sleep(3)
    expect("Abgelaufene Anmeldung", 401, proxy("GET", "/api/v1/tasks", short)[0])
    expect("Entzogene Gruppe fehlt nach dem Erneuern", [wanted[0], ("x-forwarded-groups", "tw-dev"), *wanted[2:]], identity("GET", "/api/v1/tasks", renewed))
    status, headers, _ = proxy("GET", "/oauth2/sign_out?rd=https%3A%2F%2Ffremd.example.com%2F", cookie)
    expect("Abmelden löscht das Cookie und führt nie auf fremde Seiten", (302, "/", True),
           (status, headers["Location"], any(f"{COOKIE}=;" in c for c in headers.get_all("Set-Cookie") or [])))


if sys.argv[1] == "serve":
    serve()
else:
    check(sys.argv[2])
PYTHON
chmod 755 "$work"
chmod 444 "$work"/*

# Die Werte des Dienstes aus der Compose-Vorlage, damit genau sie geprüft werden
compose_settings="$(
    docker compose --env-file /dev/null -f "$compose" config --no-interpolate --format json | docker run --rm -i --network none --entrypoint python \
        "$python_image" -c '
import json, re, sys
for key, value in json.load(sys.stdin)["services"]["login-proxy"]["environment"].items():
    value = value.replace("${KIKOKON_BASE_PATH:-}", "<unterpfad>").replace("${KIKOKON_BASE_PATH:+_pfad}", "<endung>")
    value = re.sub(r"\$\{[A-Z_]+:-\}", "", value)  # nicht gesetzt: kommt leer an
    if "${" not in value:
        print(f"{key}={value}".replace("$$", "$"))'
)"

# probe <Titel> <Profil> <weitere Umgebung…>
probe() {
    local title=$1 profile=$2
    shift 2
    echo "== $title"
    local base="${probe_base:-}" suffix="${probe_base:+_pfad}" settings=() line
    while IFS= read -r line; do line="${line//<unterpfad>/$base}"; settings+=(-e "${line//<endung>/$suffix}"); done <<< "$compose_settings"
    docker run -d --name "$name-net" -v "$work:/probe:ro" --entrypoint python "$python_image" /probe/probe.py serve >/dev/null
    until docker exec "$name-net" python -c 'import socket; socket.create_connection(("127.0.0.1", 9001))' 2>/dev/null; do sleep 0.2; done
    docker run -d --name "$name-proxy" --network "container:$name-net" -v "$work:/probe:ro" --user 1000680000:0 --cap-drop ALL --read-only \
        "${settings[@]}" -e KIKOKON_LOGIN_UPSTREAM=http://127.0.0.1:8080 \
        -e KIKOKON_LOGIN_ISSUER=http://127.0.0.1:9000 -e KIKOKON_LOGIN_CLIENT_ID=kikokon \
        -e KIKOKON_LOGIN_CLIENT_SECRET_FILE=/probe/client -e KIKOKON_LOGIN_PROXY_SECRET_FILE=/probe/secret \
        -e OAUTH2_PROXY_COOKIE_SECRET_FILE=/probe/cookie -e OAUTH2_PROXY_REDIRECT_URL="https://kikokon.example.org$base/oauth2/callback" \
        "$@" "$proxy_image" --alpha-config=/probe/config.yaml >/dev/null
    docker exec -e "PROBE_BASE=$base" "$name-net" python /probe/probe.py check "$profile"
    docker logs "$name-proxy" > "$work.log" 2>&1
    for file in secret client cookie; do
        if grep -qaf "$work/$file" "$work.log"; then echo "FEHLER  $file steht im Log"; rm -f "$work.log"; exit 1; fi
    done
    if grep -qa 'code=\|undurchsichtig\|eyJ' "$work.log"; then echo "FEHLER  Anmeldecode oder Token stehen im Log"; rm -f "$work.log"; exit 1; fi
    rm -f "$work.log"
    echo "ok      Geheimnisse, Anmeldecodes und Token stehen nicht im Log"
    docker rm -f "$name-proxy" "$name-net" >/dev/null
}

probe "Übliche Angaben" standard -e OAUTH2_PROXY_COOKIE_REFRESH=2s -e OAUTH2_PROXY_WHITELIST_DOMAINS=
probe_base=/org.example.kikokon-t
probe "Übliche Angaben unter einem Unterpfad" standard -e OAUTH2_PROXY_COOKIE_REFRESH=2s -e OAUTH2_PROXY_WHITELIST_DOMAINS=
probe_base=
probe "Portal mit abweichenden Angaben" portal -e OAUTH2_PROXY_WHITELIST_DOMAINS=login.example.org -e KIKOKON_LOGIN_SCOPE=openid -e KIKOKON_LOGIN_CLAIM_SUBJECT=urn:example:oidc.gid \
    -e KIKOKON_LOGIN_CLAIM_USER=urn:example:oidc.userid -e KIKOKON_LOGIN_CLAIM_GROUPS=urn:example:oidc.roles \
    -e KIKOKON_LOGIN_CLAIM_EMAIL=urn:example:oidc.gid -e KIKOKON_LOGIN_CLAIM_NAME=given_name -e KIKOKON_LOGIN_CLAIM_LAST_NAME=family_name \
    -e KIKOKON_LOGIN_CLAIM_PARTICIPANT=participant_id
echo "Alle Prüfungen bestanden."
