#!/usr/bin/env python3
"""Prüft die Anmeldung mit echtem Keycloak, oauth2-proxy, nginx und Backend (TW-798):

    python3 tests/login/pruefen.py

Der Befehl baut Frontend und Backend aus diesem Stand, startet alles in einem eigenen Compose-Projekt ohne Ports, prüft und räumt
genau dieses Projekt wieder weg, auch nach Fehler oder Abbruch. Voraussetzung: Linux, Docker mit Compose und Buildx, 8 GB Speicher.
Alle Zugangsdaten entstehen beim Start und werden nie ausgegeben. Beschreibung: docs/mitentwickeln/entwicklung.md.
"""
import argparse
import io
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

HIER = Path(__file__).resolve().parent
REPO = HIER.parents[1]
KENNUNG = "kikokon-logintest-"
# Namen aus den Vorlagen in docker/. Läuft einer davon, ist das ein Rechner mit einer echten Installation.
INSTALLATION = {"kikokon-backend", "kikokon-frontend", "kikokon-login-proxy", "kikokon-portal-bridge"}
MINDESTSPEICHER = 8 * 1000**3
JWT = r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*"
UNTERPFAD = "/org.example.kikokon-t"  # wie in compose.portal.yml und realm.json
LANGE_AKTION = 5  # Sekunden
PERSONEN = ("test-admin", "test-po", "test-dev", "test-ohne", "test-gesperrt", "test-portal")

# Gegenprobe: Ein Schutz fällt weg, dann muss der genannte Fall mit genau dieser Meldung scheitern. Jeder andere Fehler zählt nicht.
# Name: (Teil, Fall, Dienst, Änderung am Dienst, erwartete Meldung)
# Ohne die alte Zeile vorher oder mit ihr nachher startet das Backend nicht: Dann hätte die Änderung nicht gegriffen.
_BACKEND = 'grep -q "{alt}" /app/{datei}; sed -i "s/{alt}/{neu}/" /app/{datei}; if grep -q "{alt}" /app/{datei}; then exit 1; fi; exec /app/entrypoint.sh'
# Das Skript der Brücke prüft KIKOKON_BASE_PATH mit dem Skript daneben, die Kopie braucht deshalb beide.
_BRUECKE = ('grep -q "{muster}" /portal-bridge.sh; mkdir -p /tmp/docker-entrypoint.d; cp /docker-entrypoint.d/27-nginx-base-path.sh /tmp/docker-entrypoint.d/; '
            'sed "{aenderung}" /portal-bridge.sh > /tmp/b.sh; exec sh /tmp/b.sh')


def _backend_ohne(alt, neu, datei="config/auth.py"):
    return {"entrypoint": ["sh", "-ec", _BACKEND.format(alt=alt, neu=neu, datei=datei)]}


def _bruecke_mit(muster, aenderung):
    return {"entrypoint": ["sh", "-ec", _BRUECKE.format(muster=muster, aenderung=aenderung)]}


def _nginx_ohne(alt, neu, datei):
    """Ändert eine Datei im Frontend, bevor nginx startet. Greift die Änderung nicht, startet es nicht."""
    return {"entrypoint": ["sh", "-ec", f"grep -q '{alt}' {datei}; sed -i 's|{alt}|{neu}|' {datei}; if grep -q '{alt}' {datei}; then exit 1; fi; "
                                        "exec /docker-entrypoint.sh nginx -g 'daemon off;'"]}


_UNTERPFAD = "/docker-entrypoint.d/27-nginx-base-path.sh"

GEGENPROBEN = {
    "Portal ohne Prüfung des Zertifikats": (
        "portal", "r_nachweis", "bruecke-eins",
        _bruecke_mit("ssl_verify_client on", "s/ssl_verify_client on/ssl_verify_client off/; s/default 0;/default 1;/"),
        "ohne Zertifikat: erwartet 400, erhalten 200"),
    "oauth2-proxy verwirft Kopfzeilen eines Portals nicht": (
        "portal", "pvp_am_anmeldeproxy", "proxy-eins", {"command": ["--alpha-config=/run/secrets/ohne-pvp.yaml"]},
        "gefälschte X-PVP-Kopfzeilen abgewiesen (ADMIN): erwartet True, erhalten False"),
    "Cookies gelten für die ganze Adresse": (
        "portal", "pfad_zwei", "frontend-pfad-eins", _nginx_ohne("kikokon_cookie_path $path/;", "kikokon_cookie_path /;", _UNTERPFAD),
        "csrftoken je Pfad: erwartet ['/', '/org.example.kikokon-p/', '/org.example.kikokon-t/'], erhalten ['/', '/org.example.kikokon-p/']"),
    "Von gleichnamigen Cookies gilt das der ganzen Adresse": (
        "portal", "pfad_zwei", "frontend-pfad-eins", _nginx_ohne("$http_cookie$kikokon_own_cookies", "$http_cookie", _UNTERPFAD),
        "Speichern in eins: erwartet 200, erhalten 403"),
    "nginx nimmt nur kleine Anfragen an": (
        "portal", "pfad_filterpunkte", "frontend-pfad-eins",
        _nginx_ohne("client_max_body_size 12m", "client_max_body_size 1m", "/etc/nginx/templates/default.conf.template"),
        "Upload knapp unter 10 MB: erwartet 200, erhalten 413"),
    "Brücke wartet nur kurz": (
        "portal", "pfad_lang", "bruecke-pfad-eins",
        _bruecke_mit("read_timeout 180s", "s/read_timeout 180s/read_timeout 2s/"),
        "lang laufende Aktion: erwartet 200, erhalten 504"),
    "Cookies von oauth2-proxy gelten für die ganze Adresse": (
        "pfad", "pfad_oidc", "proxy-standard", {"environment": {"OAUTH2_PROXY_COOKIE_PATH": "/"}},
        "Cookies nur unter dem Pfad: erwartet ['/org.example.kikokon-t/'], erhalten ['/', '/org.example.kikokon-t/']"),
    "Das Cookie von oauth2-proxy heißt im Unterpfad wie an der Wurzel": (
        "pfad", "pfad_neben_wurzel", "proxy-standard", {"environment": {"OAUTH2_PROXY_COOKIE_NAME": "_oauth2_proxy"}},
        "Sitzung der Wurzel im Unterpfad: erwartet 401, erhalten 202"),
    "Backend prüft das Geheimnis des Proxys nicht": (
        "oidc", "gefaelscht_backend", "backend-standard", _backend_ohne("if trusted and proven:", "if trusted:"),
        "ohne Geheimnis an frontend-standard:80: erwartet 403, erhalten 200"),
    "Backend prüft die Adresse des Proxys nicht": (
        "oidc", "gefaelscht_backend", "backend-standard", _backend_ohne("if trusted and proven:", "if proven:"),
        "mit Geheimnis von fremder Adresse: erwartet 403, erhalten 200"),
    "Backend nimmt Anfragen ohne Kennung an": (
        "oidc", "connection_kopfzeile", "backend-standard", _backend_ohne("if not subject:", "if False:"),
        "Connection: X-Forwarded-Subject, lesen und schreiben abgewiesen (200, 200): erwartet True, erhalten False"),
    "Backend nimmt Personen ohne GID an": (
        "oidc", "o_ohne_kennung", "backend-eins", _backend_ohne("if not subject:", "if False:"),
        "GID fehlt: Absage von KIKokon: erwartet 403, erhalten 'ADMIN'"),
    "oauth2-proxy verwirft fremde Gruppen nicht": (
        "oidc", "gefaelscht_aussen", "proxy-standard", {"command": ["--alpha-config=/run/secrets/ohne-gruppen.yaml"]},
        "angemeldete Person behält ihre Rolle: erwartet 'DEVELOPER', erhalten 'ADMIN'"),
    "oauth2-proxy verlangt keine Anmeldung": (
        "oidc", "gefaelscht_aussen", "proxy-standard", {"environment": {"OAUTH2_PROXY_SKIP_AUTH_ROUTES": "^/"}},
        "Oberfläche ohne Anmeldung: erwartet (302, True), erhalten (200, False)"),
    "oauth2-proxy erneuert das Token nicht": (
        "oidc", "entzogene_gruppe", "proxy-standard", {"environment": {"OAUTH2_PROXY_COOKIE_REFRESH": "0s"}},
        "nach 20 s immer noch 200 statt 403"),
    "Jede Organisation gilt": (
        "oidc", "o_berechtigung", "backend-eins", {"environment": {"KIKOKON_PROXY_ORGANISATIONS": "OKZ=*"}},
        "berechtigt für TEST-02: erwartet (403, 'DEVELOPER'), erhalten ('DEVELOPER', 'DEVELOPER')"),
    "Auswahl zeigt jede Organisation": (
        "oidc", "o_auswahl", "backend-eins", _backend_ohne("if any(", "if True or any(", "apps/system_settings/installations.py"),
        "ohne Berechtigung kein Name und kein Ziel: erwartet ('', None, []), erhalten ('', None, ['https://zwei.example.org'])"),
}


def abweichungen(konfiguration):
    """Was Compose aus den Dateien macht, hängt bei geerbten Marken (!reset, !override) von der Fassung ab."""
    gefunden = []
    for name, dienst in konfiguration["services"].items():
        if any(eintrag["type"] != "volume" for eintrag in dienst.get("volumes") or []):
            gefunden.append(f"{name}: Verzeichnis oder Datei des Rechners eingebunden")
        gefunden += [f"{name}: {feld} gesetzt" for feld in ("ports", "secrets", "container_name") if dienst.get(feld)]
        if "fremd" in (dienst.get("networks") or {}) and name not in ("pruefer", "backend-standard"):
            gefunden.append(f"{name}: hängt am Netz „fremd“")
    return gefunden


class Abbruch(Exception):
    """Meldung für die Konsole."""


def docker(*args, **angaben):
    return subprocess.run(["docker", *args], text=True, capture_output=True, **angaben)


def ausgabe(*args):
    ergebnis = docker(*args)
    if ergebnis.returncode:
        raise Abbruch(f"docker {args[0]} schlug fehl: {ergebnis.stderr.strip()[-500:]}")
    return ergebnis.stdout.split("\n")[:-1]


def pruefe_rechner():
    """Nie neben einer Installation: Der Aufbau braucht viel Speicher und gehört auf einen Entwicklungsrechner oder in die CI."""
    if belegt := INSTALLATION & set(ausgabe("ps", "--format", "{{.Names}}")):
        raise Abbruch(f"Hier läuft eine KIKokon-Installation ({', '.join(sorted(belegt))}). Der Testaufbau startet auf diesem Rechner nicht.")
    speicher = int(ausgabe("info", "--format", "{{.MemTotal}}")[0])
    if speicher < MINDESTSPEICHER:
        raise Abbruch(f"Docker hat nur {speicher / 1000**3:.1f} GB Speicher, nötig sind 8 GB.")


def reste(projekt):
    filter_ = ("--filter", f"label=com.docker.compose.project={projekt}")
    return [
        zeile for art in (("ps", "-a", "--format", "{{.Names}}"), ("network", "ls", "--format", "{{.Name}}"), ("volume", "ls", "--format", "{{.Name}}"))
        for zeile in ausgabe(*art, *filter_)
    ]


def raeume_auf(projekt):
    """Entfernt nur, was das Etikett dieses Compose-Projekts trägt. Braucht weder die Compose-Dateien noch deren Werte."""
    if not projekt.startswith(KENNUNG):
        raise Abbruch(f"{projekt} ist kein Testaufbau.")
    docker("compose", "-p", projekt, "down", "--volumes", "--remove-orphans", "--timeout", "1", cwd=tempfile.gettempdir())
    filter_ = ("--filter", f"label=com.docker.compose.project={projekt}")
    # Falls Compose etwas übersieht, zum Beispiel Container von „compose run“
    for auflisten, entfernen in ((("ps", "-aq"), ("rm", "-f", "-v")), (("network", "ls", "-q"), ("network", "rm")), (("volume", "ls", "-q"), ("volume", "rm"))):
        if gefunden := ausgabe(*auflisten, *filter_):
            docker(*entfernen, *gefunden)
    images = ausgabe("image", "ls", "--format", "{{.Repository}}:{{.Tag}}", "--filter", f"reference={projekt}-*")
    if images:
        docker("image", "rm", *images)
    if rest := reste(projekt):
        raise Abbruch(f"Nicht entfernt: {', '.join(rest)}")


class Aufbau:
    def __init__(self, angaben):
        self.projekt = angaben.projekt
        self.erneuern, self.gueltig = (300, 300) if angaben.echte_zeiten else (5, 30)
        self.ordner = tempfile.TemporaryDirectory(prefix=KENNUNG)
        geheim = {name: secrets.token_hex(32) for name in (
            "django", "api_token", "skalieren", "webhook", "verwaltung", "proxy_geheimnis", "client", "secrets_key")}
        geheim["cookie"] = secrets.token_hex(16)  # oauth2-proxy verlangt 16, 24 oder 32 Byte
        self.passwoerter = {name: secrets.token_urlsafe(18) for name in PERSONEN}
        self.geheim = geheim
        self.umgebung = {
            **os.environ,
            "KIKOKON_LOGIN_TEST_PROJECT": self.projekt,
            "KIKOKON_LOGIN_TEST_BACKEND_IMAGE": angaben.backend_image or f"{self.projekt}-backend:test",
            "KIKOKON_LOGIN_TEST_FRONTEND_IMAGE": angaben.frontend_image or f"{self.projekt}-frontend:test",
            "KIKOKON_LOGIN_TEST_DJANGO_KEY": geheim["django"],
            "KIKOKON_LOGIN_TEST_API_TOKEN": geheim["api_token"],
            "KIKOKON_LOGIN_TEST_SCALING_TOKEN": geheim["skalieren"],
            "KIKOKON_LOGIN_TEST_WEBHOOK_SECRET": geheim["webhook"],
            "KIKOKON_LOGIN_TEST_ADMIN_PASSWORD": geheim["verwaltung"],
            "KIKOKON_LOGIN_TEST_REFRESH": f"{self.erneuern}s",
            # Werte der Vorlagen in docker/
            "KIKOKON_LOGIN_ISSUER": "http://login.example.org/realms/kikokon",
            "KIKOKON_LOGIN_CLIENT_ID": "kikokon",
            "KIKOKON_LOGIN_PUBLIC_URL": "https://kikokon.example.org",
            "KIKOKON_LOGIN_LOGOUT_DOMAIN": "login.example.org",
            "KIKOKON_BASE_PATH": "",  # nur Teil 3 setzt ihn
            # Das Netz gibt es erst nach dem ersten Schritt. 192.0.2.0/24 ist nur für Beispiele da.
            "KIKOKON_TRUSTED_PROXIES": "192.0.2.0/24",
            # Pflichtangaben der Vorlagen, die compose.yml durch Volumes ersetzt
            **dict.fromkeys(("KIKOKON_PROXY_SECRET_SOURCE", "KIKOKON_LOGIN_CLIENT_SECRET_SOURCE", "KIKOKON_LOGIN_COOKIE_SECRET_SOURCE",
                             "KIKOKON_PORTAL_FILES"), "/nicht-benutzt"),
        }
        self.dateien = []
        self.speicher = 0.0
        self.laeuft = False
        self.im_log = set()  # Funde und Lücken aus allen Prüfungen der Logs
        self.geprueft = set()  # Container, deren Log geprüft ist

    def compose(self, *args, **angaben):
        dateien = [teil for datei in self.dateien for teil in ("-f", str(datei))]
        return docker("compose", "--env-file", "/dev/null", "-p", self.projekt, *dateien, *args, env=self.umgebung, **angaben)

    def ohne_werte(self, text):
        for wert in (*self.geheim.values(), *self.passwoerter.values()):
            text = text.replace(wert, "<geheim>")
        text = re.sub(JWT, "<token>", text)
        # Codes und Token von Keycloak in Adressen
        return re.sub(r"\b(code|state|session_code|session_state|execution|tab_id|client_data|id_token_hint)=[^&\s'\"]+", r"\1=<geheim>", text)

    def realm(self):
        realm = json.loads((HIER / "realm.json").read_text(encoding="utf-8"))
        realm["accessTokenLifespan"] = self.gueltig
        for person in realm["users"]:
            person.setdefault("enabled", True)  # ohne Angabe legt Keycloak die Person gesperrt an
            person["credentials"] = [{"type": "password", "value": self.passwoerter[person["username"]], "temporary": False}]
            person["email"] = f"{person['username']}@example.org"
            person["emailVerified"] = True
        for name, ort in (("portal-text", "eins"), ("portal-liste", "zwei")):
            # Punkte im Namen eines Claims trennen bei Keycloak Ebenen und brauchen deshalb einen Schrägstrich
            claims = {"urn:example:oidc\\.gid": "gid", "urn:example:oidc\\.userid": "userid", "participant_id": "teilnehmer", "ou": "ou",
                      "ou_okz": "ou_okz", "given_name": "firstName", "family_name": "lastName",
                      "urn:example:oidc\\.roles": "rollen_text" if name == "portal-text" else "rollen"}
            realm["clients"].append({
                "clientId": name, "standardFlowEnabled": True, "directAccessGrantsEnabled": False, "defaultClientScopes": [], "optionalClientScopes": [],
                "redirectUris": [f"https://{ort}.example.org/oauth2/callback"], "attributes": {"pkce.code.challenge.method": "S256"},
                "protocolMappers": [
                    {"name": claim, "protocol": "openid-connect", "protocolMapper": "oidc-usermodel-attribute-mapper", "config": {
                        "claim.name": claim, "user.attribute": attribut, "jsonType.label": "String", "multivalued": str(attribut == "rollen").lower(),
                        "id.token.claim": "true", "access.token.claim": "false", "userinfo.token.claim": "false"}}
                    for claim, attribut in claims.items()
                ],
            })
        for client in realm["clients"]:
            client["secret"] = self.geheim["client"]
        return json.dumps(realm)

    def archiv(self):
        einstellungen = (REPO / "docker/oauth2-proxy.yaml").read_text(encoding="utf-8").replace("\r\n", "\n")
        ohne_gruppen, treffer = re.subn(r"  - name: X-Forwarded-Groups\n(?:    .*\n)+", "", einstellungen)
        ohne_pvp, treffer_pvp = re.subn(r"  - name: X-PVP-.*\n(?:    .*(?:\n|$))+", "", einstellungen)
        if treffer != 1 or treffer_pvp < 3 or "X-PVP" in ohne_pvp:
            raise Abbruch("docker/oauth2-proxy.yaml: X-Forwarded-Groups oder X-PVP-… nicht gefunden, Gegenprobe anpassen.")
        werte = {"passwoerter": self.passwoerter, "erneuern": self.erneuern, "gueltig": self.gueltig, "lang": LANGE_AKTION,
                 **{k: self.geheim[k] for k in ("verwaltung", "proxy_geheimnis", "api_token", "skalieren", "webhook")}}
        inhalt = {
            "geheim/kikokon_proxy_secret": self.geheim["proxy_geheimnis"], "geheim/kikokon_login_client_secret": self.geheim["client"],
            "geheim/kikokon_login_cookie_secret": self.geheim["cookie"], "geheim/kikokon_secrets_key": self.geheim["secrets_key"],
            "geheim/oauth2-proxy.yaml": einstellungen, "geheim/ohne-gruppen.yaml": ohne_gruppen,
            "geheim/ohne-pvp.yaml": ohne_pvp, "realm/kikokon-realm.json": self.realm(),
            "werkzeug/faelle.py": (HIER / "faelle.py").read_text(encoding="utf-8"), "werkzeug/werte.json": json.dumps(werte),
        }
        puffer = io.BytesIO()
        with tarfile.open(fileobj=puffer, mode="w") as tar:
            for name, text in inhalt.items():
                eintrag = tarfile.TarInfo(name)
                eintrag.size, eintrag.mode = len(text.encode()), 0o644
                tar.addfile(eintrag, io.BytesIO(text.encode()))
        return puffer.getvalue()

    def baue(self, angaben):
        for name, vorhanden, args in (
            # Ohne die letzte Stufe: kikokon doctor zu übersetzen dauert lange und ändert an der Anmeldung nichts
            ("backend", angaben.backend_image, ["--target", "backend-base", "--build-context", f"doctor={REPO}/tools/kikokon-doctor", str(REPO / "backend")]),
            ("frontend", angaben.frontend_image, [str(REPO)]),
        ):
            if vorhanden:
                continue
            print(f"Baue das Image für {name} …")
            ergebnis = docker("buildx", "build", "--load", "--provenance=false", "-t", f"{self.projekt}-{name}:test",
                              "-f", str(REPO / f"docker/{name}.Dockerfile"), *args)
            if ergebnis.returncode:
                raise Abbruch(f"Das Image für {name} ließ sich nicht bauen:\n{self.ohne_werte(ergebnis.stderr)[-4000:]}")

    def pruefe_konfiguration(self):
        ergebnis = self.compose("config", "--format", "json")
        if ergebnis.returncode:
            raise Abbruch("Compose lehnt den Aufbau ab:\n" + self.ohne_werte(ergebnis.stderr)[-3000:])
        gefunden = abweichungen(json.loads(ergebnis.stdout))
        if gefunden:
            raise Abbruch("Diese Compose-Fassung löst den Aufbau anders auf:\n" + "\n".join(gefunden))

    def starte(self, *zusatz):
        if self.laeuft:
            self.pruefe_logs()  # Ersetzte Container nehmen ihr Log mit
        self.laeuft = True
        self.dateien = [HIER / "compose.yml", *zusatz]
        self.pruefe_konfiguration()
        ergebnis = self.compose("up", "-d", "--wait", "--wait-timeout", "240", "--remove-orphans", "--no-build")
        if ergebnis.returncode:
            # Compose meldet auch jeden gelungenen Schritt als eingerückte Zeile
            gruende = [zeile for zeile in ergebnis.stderr.splitlines() if zeile and not zeile.startswith(" ")]
            raise Abbruch("Der Aufbau startet nicht:\n" + self.ohne_werte("\n".join(gruende[-20:])))

    def richte_ein(self):
        self.dateien = [HIER / "compose.yml"]
        self.pruefe_konfiguration()
        ergebnis = subprocess.run(
            ["docker", "compose", "--env-file", "/dev/null", "-p", self.projekt, "-f", str(HIER / "compose.yml"), "run", "--rm", "-T", "dateien"],
            input=self.archiv(), env=self.umgebung, capture_output=True)
        if ergebnis.returncode:
            raise Abbruch(f"Die Dateien ließen sich nicht ablegen:\n{self.ohne_werte(ergebnis.stderr.decode())[-3000:]}")
        netz = json.loads("".join(ausgabe("network", "inspect", f"{self.projekt}_netz")))[0]
        self.umgebung["KIKOKON_TRUSTED_PROXIES"] = ",".join(eintrag["Subnet"] for eintrag in netz["IPAM"]["Config"])

    def pruefe(self, teil, *namen, zeigen=True):
        ergebnis = self.compose("exec", "-T", "pruefer", "python", "-u", "/werkzeug/faelle.py", teil, *namen)
        text = self.ohne_werte(ergebnis.stdout + ergebnis.stderr).rstrip()
        if zeigen:
            print(text)
        return ergebnis.returncode, text

    def gegenprobe(self, teil, *zusatz):
        """Liefert die Namen der Gegenproben, bei denen der Fall nicht mit der erwarteten Meldung gescheitert ist."""
        wirkungslos = []
        for name, (eigener_teil, fall, dienst, aenderung, meldung) in GEGENPROBEN.items():
            if eigener_teil != teil:
                continue
            datei = Path(self.ordner.name) / "gegenprobe.json"
            datei.write_text(json.dumps({"services": {dienst: aenderung}}).replace("$", "$$"), encoding="utf-8")
            self.starte(*zusatz, datei)
            code, text = self.pruefe(teil, fall, zeigen=False)
            grund = re.search(rf"^FEHLER  {fall}: .*\n +(.*)", text, re.MULTILINE)
            if code == 1 and grund and grund[1] == meldung:
                print(f"ok      Gegenprobe „{name}“: {fall} scheitert ({grund[1]})")
            else:
                print(f"FEHLER  Gegenprobe „{name}“: {fall} hätte scheitern müssen mit: {meldung}\n{text}")
                wirkungslos.append(name)
        return wirkungslos

    def miss_speicher(self, ende):
        """Höchster gemeinsamer Verbrauch aller Container, ohne den Zwischenspeicher für Dateien."""
        einheiten = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
        while not ende.wait(2):
            container = docker("ps", "-q", "--filter", f"label=com.docker.compose.project={self.projekt}").stdout.split()
            if not container:
                continue
            zeilen = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", *container).stdout
            werte = re.findall(r"^([\d.]+)([KMG]?i?B) /", zeilen, re.MULTILINE)
            self.speicher = max(self.speicher, sum(float(zahl) * einheiten.get(einheit, 0) for zahl, einheit in werte))

    def pruefe_logs(self):
        """Prüft die Logs aller Container, die gerade da sind. Vor jedem Neustart und am Ende."""
        vorhanden = self.compose("ps", "-a", "--format", "{{.ID}} {{.Service}} {{.State}}")
        if vorhanden.returncode or not vorhanden.stdout.strip():
            self.im_log.add("Container nicht lesbar")
        for zeile in vorhanden.stdout.splitlines():
            container, dienst, zustand = zeile.split()
            log = docker("logs", container)
            text = log.stdout + log.stderr
            if log.returncode:
                self.im_log.add(f"Log von {dienst} nicht lesbar")
            elif not text.strip() and zustand == "running":
                self.im_log.add(f"Log von {dienst} ist leer")
            self.im_log |= {f"{name} im Log von {dienst}" for name, wert in {**self.geheim, **self.passwoerter}.items() if wert in text}
            if re.search(JWT, text):
                self.im_log.add(f"Token (JWT) im Log von {dienst}")
            self.geprueft.add(container)

    def zeige_log(self):
        for dienst in self.compose("ps", "-a", "--services").stdout.split():
            zeilen = self.ohne_werte(self.compose("logs", "--no-color", "--no-log-prefix", "--tail", "200", dienst).stdout).splitlines()
            wichtig = [z for z in zeilen if re.search(r"warning|error:|\berror\b|fehler:|abgewiesen|invalid|panic|stop", z, re.IGNORECASE) and "code" not in z.lower()]
            if wichtig:
                print(f"--- {dienst}\n" + "\n".join(z[:700] for z in wichtig[-12:]))


def pruefe_alles(aufbau, angaben):
    """Liefert die Zahl der Fehler."""
    start = time.monotonic()
    aufbau.baue(angaben)
    gebaut = time.monotonic()
    aufbau.richte_ein()
    portal = HIER / "compose.portal.yml"
    fehler = 0
    if angaben.echte_zeiten:
        print("Mit den Zeiten der Vorlage dauert dieser Lauf über 5 Minuten.")
        aufbau.starte()
        fehler += aufbau.pruefe("oidc", "entzogene_gruppe")[0]
    else:
        aufbau.starte(portal)
        print(f"Bereit nach {time.monotonic() - gebaut:.0f} s. Teil 1: Portal im PVP-R-Profil")
        fehler += aufbau.pruefe("portal")[0]
        if angaben.gegenprobe:
            fehler += len(aufbau.gegenprobe("portal", portal))
        aufbau.starte()
        print("Teil 2: oauth2-proxy und Keycloak")
        fehler += aufbau.pruefe("oidc")[0]
        if not fehler and angaben.gegenprobe:
            fehler += len(aufbau.gegenprobe("oidc"))
        if not fehler:
            pfad = HIER / "compose.pfad.yml"
            aufbau.umgebung["KIKOKON_BASE_PATH"] = UNTERPFAD
            aufbau.starte(pfad)
            print("Teil 3: oauth2-proxy unter einem Unterpfad")
            fehler += aufbau.pruefe("pfad")[0]
            if not fehler and angaben.gegenprobe:
                fehler += len(aufbau.gegenprobe("pfad", pfad))
    if fehler:
        aufbau.zeige_log()
    aufbau.pruefe_logs()
    if aufbau.im_log:
        fehler += 1
        print(f"FEHLER  Logs der Container: {', '.join(sorted(aufbau.im_log))}")
    else:
        print(f"ok      Logs von {len(aufbau.geprueft)} Containern: keines der erzeugten Geheimnisse und Passwörter, kein JWT")
    ende = time.monotonic()
    print(f"Dauer: Images {gebaut - start:.0f} s, Aufbau und Prüfung {ende - gebaut:.0f} s. Speicher: höchstens {aufbau.speicher / 2**30:.1f} GiB")
    return fehler


def main():
    parser = argparse.ArgumentParser(description="Anmeldung mit echtem Keycloak prüfen")
    parser.add_argument("--backend-image", help="fertiges Image statt eines eigenen Baus")
    parser.add_argument("--frontend-image", help="fertiges Image statt eines eigenen Baus")
    parser.add_argument("--gegenprobe", action="store_true", help="zusätzlich je einen Schutz entfernen: Der passende Fall muss scheitern")
    parser.add_argument("--echte-zeiten", action="store_true", help="nur den Entzug einer Gruppe messen, mit den 5 Minuten der Vorlage")
    parser.add_argument("--projekt", default=KENNUNG + secrets.token_hex(4), help=f"Name des Compose-Projekts, beginnt mit {KENNUNG}")
    parser.add_argument("--aufraeumen", action="store_true", help="nur die Reste von --projekt entfernen")
    angaben = parser.parse_args()
    if not re.fullmatch(KENNUNG + "[a-z0-9-]{4,40}", angaben.projekt):
        parser.error(f"--projekt beginnt mit {KENNUNG}, danach Kleinbuchstaben, Ziffern und Bindestrich")

    def beende(nummer, _):
        raise KeyboardInterrupt(nummer)

    signal.signal(signal.SIGTERM, beende)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, beende)
    try:
        if angaben.aufraeumen:
            raeume_auf(angaben.projekt)
            return 0
        pruefe_rechner()
        if reste(angaben.projekt):
            raise Abbruch(f"{angaben.projekt} gibt es schon. Zuerst mit --aufraeumen entfernen.")
    except Abbruch as grund:
        print(grund, file=sys.stderr)
        return 2

    aufbau = Aufbau(angaben)
    ende = threading.Event()
    messung = threading.Thread(target=aufbau.miss_speicher, args=(ende,), daemon=True)
    messung.start()
    fehler = 1
    try:
        fehler = pruefe_alles(aufbau, angaben)
    except KeyboardInterrupt:
        print("Abgebrochen.")
    except Abbruch as grund:
        print(aufbau.ohne_werte(str(grund)))
        aufbau.zeige_log()
    finally:
        # Ein zweites Strg+C soll das Aufräumen nicht unterbrechen
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
        ende.set()
        messung.join(30)
        aufbau.ordner.cleanup()
        try:
            raeume_auf(angaben.projekt)
            print("Aufgeräumt: keine Container, Netze oder Volumes dieses Laufs übrig.")
        except Abbruch as grund:
            print(grund)
            fehler += 1
    print("Alle Prüfungen bestanden." if not fehler else f"{fehler} Fehler.")
    return min(fehler, 1)


if __name__ == "__main__":
    sys.exit(main())
