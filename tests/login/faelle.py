"""Prüffälle für den Testaufbau mit Keycloak (TW-798). Läuft im Container „pruefer“, gestartet von pruefen.py.

    faelle.py --portal              Portal vor Keycloak: gibt die Adresse für Userinfo nicht an
    faelle.py <teil> [<fall> …]     Prüffälle eines Teils („portal“, „oidc“ oder „pfad“) ausführen

Adressen wie https://kikokon.example.org gibt es nur in ORTE unten. TLS endet in Wirklichkeit davor, am eigenen Webserver.
"""
import contextlib
import html
import http.client
import http.server
import json
import re
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.parse
import zlib

ORTE = {
    "kikokon.example.org": "proxy-standard:4180", "eins.example.org": "proxy-eins:4180", "zwei.example.org": "proxy-zwei:4180",
    "login.example.org": "login.example.org:80", "portal.example.org": "portal.example.org:80",
}
STANDARD, EINS, ZWEI = (f"https://{name}.example.org" for name in ("kikokon", "eins", "zwei"))
KEYCLOAK = "http://login.example.org"
STATUS = "/api/v1/auth/status"
TASKS = "/api/v1/tasks"
IDENTITAET = ("X-Forwarded-User", "X-Forwarded-Groups", "X-Forwarded-Subject", "X-Forwarded-Name", "X-Forwarded-Email", "X-Forwarded-Participant",
              "X-Forwarded-Role", "X-KIKokon-Proxy-Secret", "X-KIKokon-Login-Proxy", "X-KIKokon-User", "X-KIKokon-Role")
WERTE = {}
FAELLE = {"portal": {}, "oidc": {}, "pfad": {}}


def fall(teil, titel):
    def eintragen(funktion):
        FAELLE[teil][funktion.__name__] = (titel, funktion)
        return funktion
    return eintragen


def gleich(was, erwartet, erhalten):
    if erwartet != erhalten:
        raise AssertionError(f"{was}: erwartet {erwartet!r}, erhalten {erhalten!r}")


def anfrage(ziel, methode, pfad, kopf=None, daten=None, tls=None, roh=False):
    """Eine Anfrage an „rechner:port“ ohne Umleitungen. Liefert Code, Header und Text, mit roh=True die Bytes."""
    rechner, port = ziel.split(":")
    if tls:
        verbindung = http.client.HTTPSConnection(rechner, int(port), timeout=30, context=tls)
    else:
        verbindung = http.client.HTTPConnection(rechner, int(port), timeout=30)
    with contextlib.closing(verbindung):
        verbindung.request(methode, pfad, body=daten, headers={k: v.encode() for k, v in (kopf or {}).items() if v is not None})
        antwort = verbindung.getresponse()
        inhalt = antwort.read()
        return antwort.status, antwort.headers, inhalt if roh else inhalt.decode("utf-8", "replace")


class Browser:
    """Das Nötigste eines Browsers: Cookies je Rechner, Umleitungen, Formulare."""

    def __init__(self):
        self.cookies = {}
        self.gesetzt = {}  # letzte Set-Cookie-Zeile je Cookie, samt Eigenschaften
        self.meldung = ""  # Absage auf der Anmeldeseite von Keycloak

    def hole(self, adresse, methode="GET", kopf=None, daten=None):
        teile = urllib.parse.urlsplit(adresse)
        keks = self.cookies.setdefault(teile.netloc, {})
        # X-Forwarded-Proto setzt in Wirklichkeit der eigene Webserver mit HTTPS
        kopf = {"Host": teile.netloc, "X-Forwarded-Proto": "https", "Cookie": "; ".join(f"{k}={v}" for k, v in keks.items()), **(kopf or {})}
        pfad = (teile.path or "/") + (f"?{teile.query}" if teile.query else "")
        code, header, text = anfrage(ORTE[teile.netloc], methode, pfad, {k: v for k, v in kopf.items() if v}, daten)
        for zeile in header.get_all("Set-Cookie") or []:
            name, _, wert = zeile.split(";")[0].partition("=")
            self.gesetzt[name] = zeile
            if wert and "max-age=0" not in zeile.lower():
                keks[name] = wert
            else:
                keks.pop(name, None)
        return code, header, text

    def folge(self, adresse, **angaben):
        """Folgt Umleitungen. Liefert Code, Text und die letzte Adresse."""
        for _ in range(12):
            code, header, text = self.hole(adresse, **angaben)
            if code not in (301, 302, 303, 307):
                return code, text, adresse
            adresse, angaben = urllib.parse.urljoin(adresse, header["Location"]), {}
        raise AssertionError("Die Anmeldung dreht sich im Kreis")

    def sende_formular(self, text, adresse, **felder):
        aktion = re.search(r'<form[^>]*\saction="([^"]+)"', text)
        if not aktion:
            raise AssertionError(f"Kein Formular auf {adresse}")
        versteckt = {}
        for feld in re.findall(r"<input[^>]*>", text):
            angaben = dict(re.findall(r'(\w+)="([^"]*)"', feld))
            if angaben.get("type") in ("hidden", "submit") and angaben.get("name"):
                versteckt[angaben["name"]] = html.unescape(angaben.get("value", ""))
        return self.folge(
            urllib.parse.urljoin(adresse, html.unescape(aktion[1])), methode="POST",
            kopf={"Content-Type": "application/x-www-form-urlencoded"}, daten=urllib.parse.urlencode({**versteckt, **felder}),
        )

    def melde_an(self, seite, name):
        """Anmeldung wie eine Person: Oberfläche öffnen, Formular von Keycloak ausfüllen. Liefert Code und letzte Adresse."""
        code, text, adresse = self.folge(seite + "/tasks")
        gleich("Anmeldeseite von Keycloak", (200, True), (code, 'id="kc-form-login"' in text))
        code, text, adresse = self.sende_formular(text, adresse, username=name, password=WERTE["passwoerter"][name])
        if meldung := re.search(r'class="[^"]*(?:input-error|kc-feedback-text)[^"]*"[^>]*>([^<]+)<', text):
            self.meldung = html.unescape(meldung[1]).strip()
        return code, adresse

    def api(self, seite, pfad, methode="GET", kopf=None, inhalt=None):
        kopf = dict(kopf or {})
        if methode != "GET":
            teile = urllib.parse.urlsplit(seite)
            keks = self.cookies.get(teile.netloc, {})
            kopf |= {"Content-Type": "application/json", "Origin": f"{teile.scheme}://{teile.netloc}", "X-CSRFToken": keks.get("csrftoken", "")}
        code, _, text = self.hole(seite + pfad, methode, kopf, None if inhalt is None else json.dumps(inhalt))
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text


def zugang(browser, seite, kopf=None):
    """Rolle, wenn die Person Daten bekommt, sonst der HTTP-Code der Absage."""
    code, _ = browser.api(seite, TASKS, kopf=kopf)
    if code != 200:
        return code
    code, stand = browser.api(seite, STATUS, kopf=kopf)
    gleich("Anmeldung über den Proxy", (200, "proxy"), (code, stand.get("via")))
    return stand["role"]


def angemeldet(seite, name):
    browser = Browser()
    code, adresse = browser.melde_an(seite, name)
    gleich(f"{name} landet wieder in KIKokon ({browser.meldung or 'ohne Absage von Keycloak'})", (200, seite + "/tasks"), (code, adresse))
    return browser


def frist_erneuern():
    """Bis dahin muss eine Änderung wirken. Mit den Testzeiten (20 s) liegt das vor dem Ende des id_token (30 s): Es zählt also das Erneuern.

    Mit --echte-zeiten fallen beide auf 300 s. Der Messwert stimmt dann, zeigt aber nicht, was von beidem das Erneuern ausgelöst hat.
    """
    return WERTE["erneuern"] + 15


def dauer_bis(erwartet, browser, seite, frist, start):
    """Sekunden seit start, bis die API den erwarteten HTTP-Code liefert. Bis dahin zählt nur das bisherige Ergebnis.

    Eine einzige Abfrage je Runde: Zwischen zwei Abfragen könnte der Entzug wirksam werden.
    """
    pause = 0.2 if frist < 120 else 2
    bisher = None
    while time.monotonic() - start < frist:
        stand = browser.api(seite, TASKS)[0]
        if stand == erwartet:
            return time.monotonic() - start
        if bisher not in (None, stand):
            raise AssertionError(f"unerwartet {stand!r} statt {bisher!r} oder {erwartet!r}")
        bisher = stand
        time.sleep(pause)
    raise AssertionError(f"nach {frist:.0f} s immer noch {bisher!r} statt {erwartet!r}")


# --- Verwaltung von Keycloak ---

def verwaltung(methode, pfad, inhalt=None):
    form = urllib.parse.urlencode({"grant_type": "password", "client_id": "admin-cli", "username": "test-verwaltung", "password": WERTE["verwaltung"]})
    kopf = {"Host": "login.example.org", "Content-Type": "application/x-www-form-urlencoded"}
    code, _, text = anfrage("login.example.org:80", "POST", "/realms/master/protocol/openid-connect/token", kopf, form)
    gleich("Anmeldung an der Verwaltung von Keycloak", 200, code)
    kopf |= {"Content-Type": "application/json", "Authorization": f"Bearer {json.loads(text)['access_token']}"}
    code, _, text = anfrage("login.example.org:80", methode, f"/admin/realms/kikokon{pfad}", kopf, None if inhalt is None else json.dumps(inhalt))
    if code >= 300:
        raise AssertionError(f"Keycloak lehnt {methode} {pfad.split('?')[0]} ab: HTTP {code}")
    return json.loads(text) if text else None


def person(name):
    return verwaltung("GET", f"/users?exact=true&username={name}")[0]


@contextlib.contextmanager
def ohne_gruppe(name, gruppe):
    wer = person(name)["id"]
    was = next(g["id"] for g in verwaltung("GET", "/groups") if g["name"] == gruppe)
    verwaltung("DELETE", f"/users/{wer}/groups/{was}")
    try:
        yield
    finally:
        verwaltung("PUT", f"/users/{wer}/groups/{was}", {})


def setze_portal_person(rollen, **attribute):
    """Rollen und Herkunft der Person am Portal, als Text für „eins“ und als Liste für „zwei“."""
    wer = person("test-portal")
    werte = {"rollen_text": [";".join(rollen)] if rollen else [], "rollen": rollen,
             **{k: [] if v is None else [v] for k, v in attribute.items()}}
    wer["attributes"] = {**wer.get("attributes", {}), **werte}
    verwaltung("PUT", f"/users/{wer['id']}", wer)


# --- Teil 1: Portal im PVP-R-Profil. Das Portal ist hier diese Funktion: Sie setzt die X-PVP-Kopfzeilen selbst. ---

def nachweis(zertifikat):
    tls = ssl.create_default_context(cafile="/werkzeug/ca.crt")
    tls.check_hostname = False
    if zertifikat:
        tls.load_cert_chain(f"/werkzeug/{zertifikat}.crt", f"/werkzeug/{zertifikat}.key")
    return tls


def bruecke(ort, rollen, zertifikat="portal.example.org", pfad=TASKS, methode="GET", inhalt=None, kopf=None, **angaben):
    """Aufruf vom Portal über die Brücke. ort ist „eins“ oder „zwei“. Liefert Code, Header und Text."""
    kopf = {**pvp(ort, rollen, **angaben), **(kopf or {}), **({"Content-Type": "application/json"} if inhalt else {})}
    return anfrage(f"bruecke-{ort}:8443", methode, pfad, kopf, json.dumps(inhalt) if inhalt else None, nachweis(zertifikat))


def portal(ort, rollen, pfad=TASKS, **angaben):
    """Wie bruecke(), liefert Code und Antwort."""
    code, header, text = bruecke(ort, rollen, pfad=pfad, **angaben)
    if "application/json" in (header["Content-Type"] or ""):
        text = json.loads(text)
        if pfad == STATUS:
            text["cookies"] = "; ".join(z.split(";")[0] for z in header.get_all("Set-Cookie") or [])
    return code, text


def pvp(ort, rollen, herkunft="AT:TEST:A", ou="TEST-02"):
    kopf = {"Host": f"{ort}.example.org", "X-PVP-USERID": "zoe@portal.test", "X-PVP-GID": "AT:TEST:1:Zoe", "X-PVP-GIVEN-NAME": "Zoë",
            "X-PVP-PRINCIPAL-NAME": "Müller-Straßer", "X-PVP-PARTICIPANT-ID": herkunft, "X-PVP-OU": "Abteilung", "X-PVP-OU-OKZ": ou}
    return {**kopf, "X-PVP-ROLES": ";".join(rollen)} if rollen else kopf


def rolle_am_portal(ort, rollen, **angaben):
    code, _ = portal(ort, rollen, **angaben)
    return portal(ort, rollen, pfad=STATUS, **angaben)[1]["role"] if code == 200 else code


@fall("portal", "R-Profil: nur das Portal mit gültigem Nachweis kommt durch")
def r_nachweis():
    rollen = ["APP_ADMIN(OKZ=TEST-01)"]
    gleich("Zertifikat des Portals", "ADMIN", rolle_am_portal("eins", rollen))
    gleich("ohne Zertifikat", 400, portal("eins", rollen, zertifikat=None)[0])
    gleich("anderes Zertifikat derselben CA", 403, portal("eins", rollen, zertifikat="fremd.example.org")[0])
    for ziel in ("frontend-eins:80", "backend-eins:8000"):
        gleich(f"an der Brücke vorbei zu {ziel}", 403, anfrage(ziel, "GET", TASKS, pvp("eins", rollen))[0])


@fall("portal", "R-Profil: ohne Kennung (GID) kein Zugang")
def r_ohne_kennung():
    rollen = ["APP_ADMIN(OKZ=TEST-01)"]
    gleich("mit GID", "ADMIN", rolle_am_portal("eins", rollen))
    gleich("GID fehlt", 403, rolle_am_portal("eins", rollen, kopf={"X-PVP-GID": None}))
    gleich("GID ist leer", 403, rolle_am_portal("eins", rollen, kopf={"X-PVP-GID": ""}))


@fall("portal", "R-Profil: Bürgerinnen und Bürger und unklare Klammern bekommen nichts")
def r_buerger_und_klammern():
    rollen = ["APP_ADMIN(OKZ=TEST-01)"]
    gleich("dieselbe Rolle für ein Konto der Organisation", "ADMIN", rolle_am_portal("eins", rollen))
    for name in ("[citizen]", "[CITIZEN]", "&#91;citizen&#93;"):
        gleich(name, 403, rolle_am_portal("eins", rollen, kopf={"X-PVP-USERID": name}))
    gleich("Klammer in der Klammer", 403, rolle_am_portal("eins", ["APP_ADMIN(OKZ=TEST-01,OKZ=a(b)"]))


@fall("portal", "Portal ausgefallen: Nur der feste API-Token hilft, kein Passwort")
def notzugang():
    """Beim Backend direkt, wie in docs/installation/organisation.md beschrieben. An Portal und Brücke vorbei."""
    def direkt(pfad, methode="GET", inhalt=None, **kopf):
        kopf = {"Host": "eins.example.org", "Content-Type": "application/json", **kopf}
        return anfrage("backend-eins:8000", methode, pfad, kopf, inhalt and json.dumps(inhalt))[0]

    token = {"Authorization": f"Bearer {WERTE['api_token']}"}
    gleich("mit festem API-Token", 200, direkt(TASKS, **token))
    gleich("ohne Nachweis", 401, direkt(TASKS))
    gleich("Passwort-Anmeldung", 403, direkt("/api/v1/auth/login", "POST", {"username": "test", "password": "test"}, Origin="https://eins.example.org"))
    gleich("/admin", 404, direkt("/admin/login/"))


@fall("portal", "Kopfzeilen eines Portals aus dem Browser wirken am Anmelde-Proxy nicht")
def pvp_am_anmeldeproxy():
    """Mitten in der Umstellung: oauth2-proxy läuft schon, das Backend wertet noch X-PVP-Kopfzeilen aus."""
    setze_portal_person(["APP_LESEN(OKZ=TEST-01)"])
    browser = angemeldet(EINS, "test-portal")
    erhalten = zugang(browser, EINS, pvp("eins", ["APP_ADMIN(OKZ=TEST-01)"]))
    gleich(f"gefälschte X-PVP-Kopfzeilen abgewiesen ({erhalten})", True, erhalten in (401, 403))


@fall("portal", "R-Profil: Es zählt die Berechtigung, nicht die Herkunft")
def r_berechtigung():
    # Herkunft und Organisationseinheit nennen jeweils die Installation, für die KEINE Berechtigung besteht
    nur_eins = {"rollen": ["APP_LESEN(OKZ=TEST-01)"], "herkunft": "AT:TEST:TEST-02", "ou": "TEST-02"}
    nur_zwei = {"rollen": ["APP_LESEN(OKZ=TEST-02)"], "herkunft": "AT:TEST:TEST-01", "ou": "TEST-01"}
    gleich("berechtigt für TEST-01", ("DEVELOPER", 403), (rolle_am_portal("eins", **nur_eins), rolle_am_portal("zwei", **nur_eins)))
    gleich("berechtigt für TEST-02", (403, "DEVELOPER"), (rolle_am_portal("eins", **nur_zwei), rolle_am_portal("zwei", **nur_zwei)))


@fall("portal", "R-Profil: Entzogene Berechtigung wirkt sofort")
def r_entzogen():
    gleich("vorher", "DEVELOPER", rolle_am_portal("eins", ["APP_LESEN(OKZ=TEST-01)"]))
    gleich("nächste Anfrage mit derselben GID", 403, rolle_am_portal("eins", []))
    gleich("andere Anwendung", 403, rolle_am_portal("eins", ["FREMD_LESEN(OKZ=TEST-01)"]))


@fall("portal", "R-Profil: Rolle ohne Zusatz gilt nur, wenn die Zuordnung es erlaubt")
def r_ohne_zusatz():
    for rolle, erwartet in (("APP_ADMIN", 403), ("APP_ADMIN()", 403), ("APP_OFFEN", "OPERATOR"), ("APP_OFFEN(OKZ=TEST-02)", 403)):
        gleich(rolle, erwartet, rolle_am_portal("eins", [rolle]))


@fall("portal", "R-Profil: Ein Muster gilt für alle Abteilungen einer Organisation, die höchste Rolle zählt")
def r_abteilungen():
    for werte, erwartet in (
        (["APP_LESEN(OKZ=TEST-01-ABT01)"], ("DEVELOPER", 403)),
        (["APP_LESEN(OKZ=TEST-01-ABT01)", "APP_ADMIN(OKZ=TEST-01-ABT02)"], ("ADMIN", 403)),
        (["APP_ADMIN(OKZ=TEST-01X)", "APP_ADMIN(OKZ=TEST-01X-ABT01)"], (403, 403)),
        (["APP_ADMIN(OKZ=TEST-01-*)", "APP_ADMIN(OKZ=TEST-01-&#42;)", "APP_ADMIN(OKZ=*)"], (403, 403)),
        (["APP_ADMIN(OKZ=TEST-02-ABT01)"], (403, 403)),  # „zwei“ hat nur den genauen Wert eingetragen
    ):
        gleich(", ".join(werte), erwartet, tuple(rolle_am_portal(ort, werte) for ort in ("eins", "zwei")))


@fall("portal", "R-Profil: verschiedene Rollen in zwei Installationen")
def r_zwei_installationen():
    beide = ["APP_ADMIN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02)"]
    gleich("je Installation die eigene Rolle", ("ADMIN", "DEVELOPER"), tuple(rolle_am_portal(ort, beide) for ort in ("eins", "zwei")))
    gleich("nur der entzogene Zugang endet", (403, "DEVELOPER"), tuple(rolle_am_portal(ort, beide[1:]) for ort in ("eins", "zwei")))


def viele_rollen(okz):
    """Rund 32000 Zeichen, nur die letzte Rolle gilt in KIKokon."""
    eigene = f"APP_LESEN(OKZ={okz})"
    fremde = [f"FREMD_{nummer:05}(OKZ=TEST-01)" for nummer in range(1285)]
    gleich("Länge der Rollen im Test", True, 32000 <= len(";".join([*fremde, eigene])) <= 32767)
    return [*fremde, eigene]


HSTS = "Strict-Transport-Security"


@fall("portal", "R-Profil: HTTPS-Schutz (HSTS) in den Antworten")
def r_https():
    rollen = ["APP_LESEN(OKZ=TEST-01)"]
    for pfad in (TASKS, "/api/v1/health"):
        for kopf in ({}, {"X-Forwarded-Proto": "http"}):
            code, header, _ = bruecke("eins", rollen, pfad=pfad, kopf=kopf)
            gleich(f"{pfad} mit {kopf}", (200, "max-age=3600"), (code, header[HSTS]))
        code, header, _ = bruecke("zwei", ["APP_LESEN(OKZ=TEST-02)"], pfad=pfad)
        gleich(f"{pfad} ohne eigene Angabe", (200, None), (code, header[HSTS]))


@fall("portal", "R-Profil: 32000 Zeichen Rollen melden an, zu viele geben eine Meldung")
def r_viele_rollen():
    gleich("Rolle", "DEVELOPER", rolle_am_portal("eins", viele_rollen("TEST-01")))
    code, _, text = bruecke("eins", viele_rollen("TEST-01") * 3)
    gleich("zu groß", (431, True), (code, "zu groß" in text))


def ziele(ort, *organisationen):
    """Eintrag unter Einstellungen → Verbindungen → Organisationen."""
    return {"other_installations": [{"name": ort, "organisations": ",".join(f"OKZ={o}" for o in organisationen), "url": f"https://{ort}.example.org"}]}


def auswahl(stand):
    """Rolle hier, Name der eigenen Organisation und die Adressen, die KIKokon zum Wechseln anbietet."""
    return stand["role"], stand.get("organisation"), [ziel["url"] for ziel in stand.get("other_installations") or []]


@fall("portal", "R-Profil: Die Auswahl zeigt nur Organisationen, für die eine Rolle gilt")
def r_auswahl():
    for ort, inhalt in (("eins", ziele("zwei", "TEST-02", "TEST-03")), ("zwei", ziele("eins", "TEST-01"))):
        rollen = ["APP_ADMIN(OKZ=TEST-01,OKZ=TEST-02)"]
        keks = portal(ort, rollen, pfad=STATUS)[1]["cookies"]
        kopf = {"Origin": f"https://{ort}.example.org", "Cookie": keks, "X-CSRFToken": keks.partition("csrftoken=")[2].split(";")[0]}
        code, antwort = portal(ort, rollen, pfad="/api/v1/settings/", methode="PUT", kopf=kopf, inhalt=inhalt)
        gleich(f"Eintrag in {ort} gespeichert", 200, code)
    for rollen, in_eins, in_zwei in (
        (["APP_ADMIN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02)"], ("ADMIN", "TEST-01", [ZWEI]), ("DEVELOPER", "TEST-02", [EINS])),
        (["APP_LESEN(OKZ=TEST-01)"], ("DEVELOPER", "TEST-01", []), ("", None, [EINS])),
        (["APP_LESEN(OKZ=TEST-03)"], ("", None, [ZWEI]), ("", None, [])),  # „zwei“ steht in „eins“ für zwei Organisationen
        (["APP_LESEN", "FREMD_LESEN(OKZ=TEST-02)"], ("", None, []), ("", None, [])),
    ):
        gleich(", ".join(rollen), (in_eins, in_zwei), tuple(auswahl(portal(ort, rollen, pfad=STATUS)[1]) for ort in ("eins", "zwei")))


# --- Unterpfad (TW-848): Portaladresse und Zieladresse sind getrennt, zwei Installationen teilen sich eine Adresse ---

START = "https://start.example.org"  # Portaladresse. Als Zieladresse nennt das Portal ziel-eins.example.org oder ziel-zwei.example.org
PFADE = {"eins": "/org.example.kikokon-t", "zwei": "/org.example.kikokon-p"}
HEIKEL = {"title": "Abfrage prüfen", "description": "SELECT name FROM konten WHERE id = 1 OR 1=1; -- \n<script>alert('x')</script><b onclick=\"x()\">fett</b>"}
SPERRSEITE = "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>"


class Unterpfadportal(http.server.BaseHTTPRequestHandler):
    """Gemeinsame Adresse mehrerer Anwendungen. Ersetzt nur den Rechnernamen, sendet den Pfad mit und kann wie ein Filter sperren."""
    rollen, sperren = (), False

    def log_message(self, *args):
        pass

    def do_GET(self):
        daten = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        ort = next((ort for ort, pfad in PFADE.items() if self.path.partition("?")[0] == pfad or self.path.startswith(pfad + "/")), None)
        if self.sperren and re.search(rb"<script|\bselect\b.+\bfrom\b", daten, re.IGNORECASE):
            return self.antworte(403, [("Content-Type", "text/html")], SPERRSEITE.encode())
        if ort is None:  # eine andere Anwendung mit gleichnamigem Cookie für die ganze Adresse
            return self.antworte(200, [("Set-Cookie", "csrftoken=fremd; Path=/")], b"andere Anwendung")
        kopf = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection") and not k.lower().startswith("x-pvp-")}
        kopf |= {**pvp(ort, self.rollen), "Host": f"ziel-{ort}.example.org"}
        code, header, inhalt = anfrage(f"bruecke-pfad-{ort}:8443", self.command, self.path, kopf, daten, nachweis("portal.example.org"), roh=True)
        self.antworte(code, header.items(), inhalt)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    def antworte(self, code, header, inhalt):
        self.send_response_only(code)
        for name, wert in header:
            if name.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(name, wert)
        self.send_header("Content-Length", str(len(inhalt)))
        self.end_headers()
        self.wfile.write(inhalt)


@contextlib.contextmanager
def dienst(klasse, port=0, **angaben):
    """Server neben dem Prüffall. Liefert den Port."""
    server = http.server.ThreadingHTTPServer(("", port), type("Dienst", (klasse,), angaben))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def unterpfadportal(*rollen, sperren=False):
    with dienst(Unterpfadportal, rollen=rollen, sperren=sperren) as port:
        ORTE["start.example.org"] = f"127.0.0.1:{port}"
        yield Pfadbrowser()


class Pfadbrowser(Browser):
    """Cookies gelten je Pfad. Von gleichnamigen kommt das genauere zuerst, wie es Browser tun (RFC 6265, 5.4)."""

    def sichtbar(self, pfad):
        passend = [(ort, name, wert) for (name, ort), wert in self.cookies.items() if pfad == ort or pfad.startswith(ort.rstrip("/") + "/")]
        return [(name, wert) for ort, name, wert in sorted(passend, key=lambda keks: -len(keks[0]))]

    def pfade(self, name):
        return sorted(ort for eigener, ort in self.cookies if eigener == name)

    def hole(self, adresse, methode="GET", kopf=None, daten=None, roh=False):
        teile = urllib.parse.urlsplit(adresse)
        kopf = {"Host": teile.netloc, "Cookie": "; ".join(f"{k}={v}" for k, v in self.sichtbar(teile.path)), **(kopf or {})}
        pfad = teile.path + (f"?{teile.query}" if teile.query else "")
        code, header, inhalt = anfrage(ORTE[teile.netloc], methode, pfad, {k: v for k, v in kopf.items() if v}, daten, roh=roh)
        for zeile in header.get_all("Set-Cookie") or []:
            name, _, wert = zeile.split(";")[0].partition("=")
            ort = re.search(r";\s*path=([^;]*)", zeile, re.IGNORECASE)[1]
            if wert and "max-age=0" not in zeile.lower():
                self.cookies[name, ort] = wert
            else:
                self.cookies.pop((name, ort), None)
        return code, header, inhalt

    def api(self, seite, pfad, methode="GET", kopf=None, inhalt=None):
        """Wie die Oberfläche: Das Token kommt aus dem ersten sichtbaren Cookie. Ein Paar aus Art und Bytes geht unverändert hinaus."""
        kopf = dict(kopf or {})
        art, daten = inhalt if isinstance(inhalt, tuple) else ("application/json", None if inhalt is None else json.dumps(inhalt))
        if methode != "GET":
            token = dict(reversed(self.sichtbar(urllib.parse.urlsplit(seite).path + "/"))).get("csrftoken")
            kopf = {"Content-Type": art, "Origin": START, "X-CSRFToken": token, **kopf}
        code, _, text = self.hole(seite + pfad, methode, kopf, daten)
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text


T, P = (START + pfad for pfad in PFADE.values())


def png(groesse):
    """Gültiges Bild mit einem Pixel und einem eigenen Abschnitt, der es auf genau diese Größe bringt."""
    def abschnitt(art, inhalt):
        return len(inhalt).to_bytes(4, "big") + art + inhalt + zlib.crc32(art + inhalt).to_bytes(4, "big")

    anfang = b"\x89PNG\r\n\x1a\n" + abschnitt(b"IHDR", bytes([0, 0, 0, 1, 0, 0, 0, 1, 8, 0, 0, 0, 0]))
    ende = abschnitt(b"IDAT", zlib.compress(b"\0\0")) + abschnitt(b"IEND", b"")
    fuellung = bytes(range(256)) * (groesse // 256 + 1)
    return anfang + abschnitt(b"prVt", fuellung[:groesse - len(anfang) - len(ende) - 12]) + ende


def formular(task, bild):
    grenze = "grenze-4711"
    kopf = f'--{grenze}\r\nContent-Disposition: form-data; name="task_id"\r\n\r\n{task}\r\n' \
           f'--{grenze}\r\nContent-Disposition: form-data; name="file"; filename="bild.png"\r\nContent-Type: image/png\r\n\r\n'
    return f"multipart/form-data; boundary={grenze}", kopf.encode() + bild + f"\r\n--{grenze}--\r\n".encode()


@fall("portal", "Unterpfad: Seiten, Dateien, Neuladen, Kurzlink und Abmelden liegen unter dem Pfad")
def pfad_seiten():
    pfad = PFADE["eins"]
    with unterpfadportal("APP_ADMIN(OKZ=TEST-01)") as browser:
        code, header, _ = browser.hole(T)
        gleich("ohne Schrägstrich am Ende", (302, pfad + "/"), (code, header["Location"]))
        for seite in ("/", "/tasks?status=TODO", "/settings/users", "/TW-1"):
            code, _, text = browser.hole(T + seite)
            gleich(seite, (200, True), (code, f'<meta name="kikokon-base-path" content="{pfad}/"' in text))
        dateien = re.findall(r'(?:src|href)="(/[^"]*)"', text)
        gleich("Dateien der Seite außerhalb des Pfads", [], [datei for datei in dateien if not datei.startswith(pfad + "/")])
        gleich("Programm und Aussehen dabei", True, any(d.endswith(".js") for d in dateien) and any(d.endswith(".css") for d in dateien))
        for datei in dateien:
            code, header, _ = browser.hole(START + datei)
            gleich(f"{datei} ist nicht die Startseite", (200, False), (code, (header["Content-Type"] or "").startswith("text/html")))
        code, stand = browser.api(T, STATUS)
        gleich("Anmeldung", (200, "ADMIN", "/portal-abmelden"), (code, stand.get("role"), stand.get("logout_url")))
        code, _, text = browser.hole(T + stand["logout_url"])
        gleich("Abmeldeseite der Brücke, Ziel an der Wurzel des Portals", (200, True), (code, 'action="/pvp/LOGOUT"' in text))


@fall("portal", "Unterpfad: SQL und HTML, Upload knapp unter 10 MB, PUT, PATCH und DELETE kommen durch")
def pfad_filterpunkte():
    with unterpfadportal("APP_ADMIN(OKZ=TEST-01)") as browser:
        browser.api(T, STATUS)
        code, task = browser.api(T, TASKS, "POST", inhalt=HEIKEL)
        gleich("Task mit SQL und HTML", 201, code)
        eigener = f"{TASKS}/{task['id']}"
        gleich("unverändert gespeichert", HEIKEL["description"], browser.api(T, eigener)[1]["description"])
        gleich("PUT", (200, "geändert"), (lambda c, t: (c, t.get("title")))(*browser.api(T, eigener, "PUT", inhalt={"title": "geändert"})))
        code, kommentar = browser.api(T, "/api/v1/collaboration/comments", "POST", inhalt={"content": "vorher", "task_id": task["id"]})
        gleich("POST", 200, code)
        gleich("PATCH", 200, browser.api(T, f"/api/v1/collaboration/comments/{kommentar['id']}", "PATCH", inhalt={"content": "nachher"})[0])
        bild = png(10 * 1024 * 1024 - 1000)
        code, anhang = browser.api(T, f"{TASKS}/attachments", "POST", inhalt=formular(task["id"], bild))
        gleich("Upload knapp unter 10 MB", 200, code)
        gleich("Adresse des Bildes ohne Pfad gespeichert", True, anhang["url"].startswith("/api/v1/"))
        code, _, erhalten = browser.hole(T + anhang["url"], roh=True)
        gleich("Download, derselbe Inhalt", (200, True), (code, erhalten == bild))
        gleich("fremde Herkunft", 403, browser.api(T, eigener, "PUT", {"Origin": "https://fremd.example.org"}, {"title": "x"})[0])
        for ziel in (f"{TASKS}/attachments/{anhang['id']}", eigener):
            gleich(f"DELETE {ziel.rsplit('/', 1)[0]}", 200, browser.api(T, ziel, "DELETE")[0])
        gleich("Task gelöscht", 404, browser.api(T, eigener)[0])


@fall("portal", "Unterpfad: Eine lang laufende Aktion bricht nicht ab")
def pfad_lang():
    """Das Backend wartet auf ein nachgestelltes Sprachmodell (OLLAMA_BASE_URL in compose.portal.yml)."""
    class Sprachmodell(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            time.sleep(WERTE["lang"])
            inhalt = b'{"response": "fertig"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(inhalt)))
            self.end_headers()
            self.wfile.write(inhalt)

    with unterpfadportal("APP_ADMIN(OKZ=TEST-01)") as browser, dienst(Sprachmodell, 8001):
        browser.api(T, STATUS)
        code, antwort = browser.api(T, "/api/v1/ai/execute", "POST", inhalt={"user_prompt": "Test"})
        gleich("lang laufende Aktion", 200, code)
        gleich("Antwort", "fertig", antwort["response"])


@fall("portal", "Unterpfad: Sperrt der Filter, kommt dessen HTML-Seite. Eine 403 von KIKokon bleibt JSON mit Begründung")
def pfad_sperre():
    """Daran unterscheidet die Oberfläche beides (frontend/src/utils/blockedRequest.ts)."""
    with unterpfadportal("APP_LESEN(OKZ=TEST-01)", sperren=True) as browser:
        browser.api(T, STATUS)
        vorher = len(browser.api(T, TASKS)[1])
        gleich("vom Filter gesperrt", (403, SPERRSEITE), browser.api(T, TASKS, "POST", inhalt=HEIKEL))
        gleich("nichts gespeichert", vorher, len(browser.api(T, TASKS)[1]))
        code, antwort = browser.api(T, "/api/v1/settings/", "PUT", inhalt={"brand_name": "Test"})
        gleich("403 von KIKokon", (403, True), (code, isinstance(antwort, dict) and bool(antwort.get("detail"))))


@fall("portal", "Unterpfad: Zwei Installationen unter einer Adresse bleiben getrennt, auch neben einem fremden csrftoken")
def pfad_zwei():
    kommentare = "/api/v1/collaboration/comments"
    with unterpfadportal("APP_ADMIN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02)") as browser:
        browser.hole(START + "/andere-anwendung")
        gleich("Rolle je Installation", ("ADMIN", "DEVELOPER"), tuple(browser.api(seite, STATUS)[1]["role"] for seite in (T, P)))
        gleich("csrftoken je Pfad", ["/", PFADE["zwei"] + "/", PFADE["eins"] + "/"], browser.pfade("csrftoken"))
        # Hin und zurück: Ein Wechsel darf die andere Installation nicht abmelden
        for name, seite in (("eins", T), ("zwei", P), ("eins", T)):
            gleich(f"Wechsel nach {name}", 200, browser.hole(seite + "/?weitergeleitet=1")[0])
            gleich(f"Speichern in {name}", 200, browser.api(seite, kommentare, "POST", inhalt={"content": f"nur in {name}"})[0])
        for name, seite in (("eins", T), ("zwei", P)):
            inhalte = {k["content"] for k in browser.api(seite, kommentare)[1] if k["content"].startswith("nur in ")}
            gleich(f"Kommentare in {name}", {f"nur in {name}"}, inhalte)
        gleich("fremdes Cookie unverändert", "fremd", browser.cookies["csrftoken", "/"])


@fall("portal", "Wechsel von R auf O, Teil 1: Person arbeitet über die Brücke")
def wechsel_vorher():
    rollen = ["APP_LESEN(OKZ=TEST-01)"]
    _, stand = portal("eins", rollen, pfad=STATUS)
    keks = stand.pop("cookies")
    schreiben = {"Origin": "https://eins.example.org", "Cookie": keks, "X-CSRFToken": keks.partition("csrftoken=")[2].split(";")[0]}
    code, kommentar = portal("eins", rollen, pfad="/api/v1/collaboration/comments", methode="POST", kopf=schreiben, inhalt={"content": "vor dem Wechsel"})
    gleich("Kommentar gespeichert", 200, code)
    _, konten = portal("eins", rollen, pfad="/api/v1/collaboration/users")
    with open("/tmp/wechsel.json", "w", encoding="utf-8") as datei:
        json.dump({"stand": stand, "konten": konten, "kommentar": kommentar}, datei)


# --- Teil 2: oauth2-proxy und Keycloak ---

@fall("oidc", "Wechsel von R auf O, Teil 2: gleiches Konto, gleiche Rolle, gleicher Verlauf")
def wechsel_nachher():
    with open("/tmp/wechsel.json", encoding="utf-8") as datei:
        vorher = json.load(datei)
    setze_portal_person(["APP_LESEN(OKZ=TEST-01)"])
    browser = angemeldet(EINS, "test-portal")
    _, stand = browser.api(EINS, STATUS)
    for angabe in ("username", "role", "display_name"):
        gleich(angabe, vorher["stand"][angabe], stand[angabe])
    gleich("Konten samt Nummern", vorher["konten"], browser.api(EINS, "/api/v1/collaboration/users")[1])
    kommentare = {k["id"]: k["author_name"] for k in browser.api(EINS, "/api/v1/collaboration/comments")[1]}
    gleich("Verfasser des Kommentars", stand["username"], kommentare.get(vorher["kommentar"]["id"]))
    pfad = f"/api/v1/collaboration/comments/{vorher['kommentar']['id']}"
    gleich("Eigener Kommentar lässt sich ändern", 200, browser.api(EINS, pfad, "PATCH", inhalt={"content": "nach dem Wechsel"})[0])


@fall("oidc", "Anmeldung je Rolle, mit Name und E-Mail")
def rollen():
    for name, rolle in (("test-admin", "ADMIN"), ("test-po", "PRODUCT_OWNER"), ("test-dev", "DEVELOPER")):
        browser = angemeldet(STANDARD, name)
        gleich(name, rolle, zugang(browser, STANDARD))
        _, stand = browser.api(STANDARD, STATUS)
        gleich(f"{name}: Benutzer und E-Mail", (name, f"{name}@example.org"), (stand["username"], stand["email"]))
    gleich("Name mit Umlauten", "Zoë Müller-Straßer", stand["display_name"])
    sitzung = {name: zeile.lower() for name, zeile in browser.gesetzt.items() if name.startswith("_oauth2_proxy") and "csrf" not in name}
    gleich("Sitzungscookie gefunden", True, bool(sitzung))
    for name, zeile in sitzung.items():
        eigenschaften = {teil.strip() for teil in zeile.split(";")[1:]}
        gleich(f"Cookie {name} mit Secure, HttpOnly und SameSite=Lax", set(), {"secure", "httponly", "samesite=lax"} - eigenschaften)


@fall("oidc", "Ohne Gruppe kein Zugang")
def ohne_gruppen():
    browser = angemeldet(STANDARD, "test-ohne")
    gleich("Zugang", 403, zugang(browser, STANDARD))
    gleich("Grund für die Oberfläche", True, "kein Zugang" in browser.api(STANDARD, STATUS)[1]["access_denied"])


@fall("oidc", "Gesperrtes Konto, in Keycloak und in KIKokon")
def gesperrt():
    wer = person("test-gesperrt")
    verwaltung("PUT", f"/users/{wer['id']}", {**wer, "enabled": True})
    try:
        gleich("dieselbe Person ohne Sperre", "ADMIN", zugang(angemeldet(STANDARD, "test-gesperrt"), STANDARD))
    finally:
        verwaltung("PUT", f"/users/{wer['id']}", {**wer, "enabled": False})
    browser = Browser()
    code, adresse = browser.melde_an(STANDARD, "test-gesperrt")
    gleich("Keycloak lässt nicht herein", "login.example.org", urllib.parse.urlsplit(adresse).netloc)
    gleich("Grund auf der Anmeldeseite", "Account is disabled, contact your administrator.", browser.meldung)
    gleich("keine Sitzung an KIKokon", 401, zugang(browser, STANDARD))

    entwicklung, leitung = angemeldet(STANDARD, "test-dev"), angemeldet(STANDARD, "test-admin")
    gleich("vor der Sperre", "DEVELOPER", zugang(entwicklung, STANDARD))
    leitung.api(STANDARD, STATUS)  # setzt das CSRF-Cookie
    konto = next(k["id"] for k in leitung.api(STANDARD, "/api/v1/auth/accounts")[1] if k["username"] == "test-dev")
    gleich("Sperren", 200, leitung.api(STANDARD, f"/api/v1/auth/accounts/{konto}", "PATCH", inhalt={"is_active": False})[0])
    try:
        gleich("nächste Anfrage nach der Sperre", 403, zugang(entwicklung, STANDARD))
    finally:
        leitung.api(STANDARD, f"/api/v1/auth/accounts/{konto}", "PATCH", inhalt={"is_active": True})


@fall("oidc", "Entzogene Gruppe wirkt nach dem Erneuern des Tokens")
def entzogene_gruppe():
    browser = angemeldet(STANDARD, "test-po")
    start = time.monotonic()
    gleich("vorher", "PRODUCT_OWNER", zugang(browser, STANDARD))
    with ohne_gruppe("test-po", "kk-po"):
        dauer = dauer_bis(403, browser, STANDARD, frist_erneuern(), start)
    print(f"        Messwert: Entzug wirkt {dauer:.1f} s nach der Anmeldung (oauth2-proxy erneuert alle {WERTE['erneuern']} s)")


@fall("oidc", "In Keycloak beendete Sitzung endet mit dem Erneuern: API meldet 401, Oberfläche führt zur Anmeldung")
def abgelaufen():
    browser = angemeldet(STANDARD, "test-dev")
    start = time.monotonic()
    verwaltung("POST", f"/users/{person('test-dev')['id']}/logout", {})
    dauer = dauer_bis(401, browser, STANDARD, frist_erneuern(), start)
    print(f"        Messwert: Beendete Sitzung endet {dauer:.1f} s nach der Anmeldung (id_token gilt {WERTE['gueltig']} s)")
    code, header, _ = browser.hole(STANDARD + "/tasks")
    gleich("Oberfläche", (302, True), (code, header["Location"].startswith(KEYCLOAK + "/realms/kikokon/")))


@fall("oidc", "Abmelden beendet auch die Sitzung bei Keycloak")
def abmelden():
    browser = angemeldet(STANDARD, "test-dev")
    ziel = browser.api(STANDARD, STATUS)[1]["logout_url"]

    def abmeldeseite():
        code, text, adresse = browser.folge(STANDARD + ziel)
        gleich("Abmeldeseite von Keycloak", (200, "login.example.org"), (code, urllib.parse.urlsplit(adresse).netloc))
        gleich("KIKokon ist sofort abgemeldet", 401, zugang(browser, STANDARD))
        gleich("Keycloak fragt nach", True, 'name="confirmLogout"' in text)
        return text, adresse

    abmeldeseite()
    code, _, adresse = browser.folge(STANDARD + "/tasks")
    gleich("Ohne Bestätigung gilt die Sitzung bei Keycloak weiter", (200, STANDARD + "/tasks"), (code, adresse))
    gleich("Bestätigung", 200, browser.sende_formular(*abmeldeseite())[0])
    code, text, _ = browser.folge(STANDARD + "/tasks")
    gleich("Neue Anmeldung verlangt das Passwort", (200, True), (code, 'id="kc-form-login"' in text))


@fall("oidc", "Gefälschte Kopfzeilen von außen wirken nicht")
def gefaelscht_aussen():
    falsch = {**pvp("kikokon", ["kk-admins", "APP_ADMIN(OKZ=TEST-01)"]), **{name: "kk-admins" for name in IDENTITAET}, "X-KIKokon-Role": "ADMIN"}
    gleich("ohne Anmeldung", 401, zugang(Browser(), STANDARD, falsch))
    code, header, _ = Browser().hole(STANDARD + "/tasks", kopf=falsch)
    gleich("Oberfläche ohne Anmeldung", (302, True), (code, (header["Location"] or "").startswith(KEYCLOAK)))
    browser = angemeldet(STANDARD, "test-dev")
    gleich("angemeldete Person behält ihre Rolle", "DEVELOPER", zugang(browser, STANDARD, falsch))
    gleich("und ihren Namen", "test-dev", browser.api(STANDARD, STATUS, kopf=falsch)[1]["username"])
    ohne = angemeldet(STANDARD, "test-ohne")
    gleich("Person ohne Gruppe bekommt keine", 403, zugang(ohne, STANDARD, falsch))


@fall("oidc", "Gefälschte Kopfzeilen direkt an nginx und am Backend")
def gefaelscht_backend():
    kopf = {"Host": "kikokon.example.org", "X-Forwarded-User": "test-admin", "X-Forwarded-Groups": "kk-admins", "X-Forwarded-Subject": "gefaelscht"}
    echt = {**kopf, "X-KIKokon-Proxy-Secret": WERTE["proxy_geheimnis"], "X-Forwarded-User": "test-gegenstueck", "X-Forwarded-Subject": "gegenstueck"}
    for ziel in ("frontend-standard:80", "backend-innen:8000"):
        gleich(f"ohne Geheimnis an {ziel}", 403, anfrage(ziel, "GET", TASKS, kopf)[0])
        gleich(f"mit falschem Geheimnis an {ziel}", 403, anfrage(ziel, "GET", TASKS, {**kopf, "X-KIKokon-Proxy-Secret": "x" * 64})[0])
        # Sonst bliebe unbemerkt, wenn die Anfragen aus einem anderen Grund scheitern
        gleich(f"Gegenstück mit Geheimnis an {ziel}", 200, anfrage(ziel, "GET", TASKS, echt)[0])
    gleich("mit Geheimnis von fremder Adresse", 403, anfrage("backend-fremd:8000", "GET", TASKS, echt)[0])


@fall("oidc", "Mit „Connection“ entfernte Angaben des Proxys geben nie Zugang")
def connection_kopfzeile():
    """Ein Browser kann oauth2-proxy damit bringen, eigene Kopfzeilen wegzulassen. Das Backend muss dann ablehnen, nicht raten."""
    browser = angemeldet(STANDARD, "test-dev")
    kommentare = "/api/v1/collaboration/comments"

    def aufrufe(kopf):
        lesen = browser.api(STANDARD, TASKS, kopf=kopf)[0]
        return lesen, browser.api(STANDARD, kommentare, "POST", kopf, {"content": "Test"})[0]

    browser.api(STANDARD, STATUS)  # setzt das CSRF-Cookie, sonst scheiterte das Schreiben schon daran
    gleich("ohne die Kopfzeile: lesen und schreiben", (200, 200), aufrufe({}))
    for name in ("X-Forwarded-Subject", "X-Forwarded-User", "X-KIKokon-Proxy-Secret", "X-Forwarded-Groups"):
        for wert in (name, f"close, {name}"):
            codes = aufrufe({"Connection": wert})
            gleich(f"Connection: {wert}, lesen und schreiben abgewiesen {codes}", True, set(codes) <= {401, 403})


@fall("oidc", "API-Token, Worker und Webhook ohne Browser")
def ohne_browser():
    kopf = {"Host": "kikokon.example.org"}
    token = {"Authorization": f"Bearer {WERTE['api_token']}"}
    skalieren = {"Authorization": f"Bearer {WERTE['skalieren']}"}
    backend = "backend-innen:8000"
    gleich("API-Token im internen Netz", 200, anfrage(backend, "GET", TASKS, kopf | token)[0])
    gleich("ohne API-Token", 401, anfrage(backend, "GET", TASKS, kopf)[0])
    gleich("API-Token am Anmelde-Proxy", 401, zugang(Browser(), STANDARD, token))
    # Ohne eingerichtete Worker gibt es keine Werte (503). Der Nachweis gilt trotzdem, sonst käme 401.
    code = anfrage(backend, "GET", "/api/v1/worker-scaling", kopf | skalieren)[0]
    gleich(f"Bedarf an Workern im internen Netz angenommen ({code})", True, code in (200, 503))
    gleich("Bedarf an Workern ohne Token", 401, anfrage(backend, "GET", "/api/v1/worker-scaling", kopf)[0])
    gleich("Bedarf an Workern am Anmelde-Proxy", 401, Browser().hole(STANDARD + "/api/v1/worker-scaling", kopf=skalieren)[0])
    for wert, erwartet in ((WERTE["webhook"], 200), ("falsch", 401), ("", 401)):
        nachweis = {"Content-Type": "application/json", "X-Webhook-Secret": wert}
        code = Browser().hole(STANDARD + "/api/v1/cicd/forgejo-webhook", "POST", nachweis, "{}")[0]
        gleich(f"Webhook durch den Proxy mit {'richtigem' if erwartet == 200 else 'falschem oder ohne'} Nachweis", erwartet, code)
    gleich("Zustandsprüfung", 200, Browser().hole(STANDARD + "/api/v1/health")[0])


@fall("oidc", "O-Profil: abweichende Angaben, nur scope=openid, keine Adresse für Userinfo")
def o_angaben():
    angaben = json.loads(anfrage(ORTE["portal.example.org"], "GET", "/realms/kikokon/.well-known/openid-configuration", {"Host": "portal.example.org"})[2])
    gleich("Adresse für Userinfo fehlt", False, "userinfo_endpoint" in angaben)
    setze_portal_person(["APP_LESEN(OKZ=TEST-01,OKZ=TEST-02)"])
    for seite, form in ((EINS, "Text"), (ZWEI, "Liste")):
        _, header, _ = Browser().hole(seite + "/tasks")
        gleich("Scope", ["openid"], urllib.parse.parse_qs(urllib.parse.urlsplit(header["Location"]).query)["scope"])
        browser = angemeldet(seite, "test-portal")
        gleich(f"Rollen als {form}", "DEVELOPER", zugang(browser, seite))
        _, stand = browser.api(seite, STATUS)
        gleich("Benutzer, Name, E-Mail", ("zoe@portal.test", "Zoë Müller-Straßer", None), (stand["username"], stand["display_name"], stand.get("email")))


@fall("oidc", "O-Profil: ohne Kennung (GID) kein Zugang")
def o_ohne_kennung():
    rollen = ["APP_ADMIN(OKZ=TEST-01)"]
    setze_portal_person(rollen)
    gleich("mit GID", "ADMIN", zugang(angemeldet(EINS, "test-portal"), EINS))
    try:
        for was, gid in (("fehlt", None), ("ist leer", "")):
            setze_portal_person(rollen, gid=gid)
            # angemeldet() verlangt, dass oauth2-proxy die Anmeldung annimmt. Die Absage muss also von KIKokon kommen.
            gleich(f"GID {was}: Absage von KIKokon", 403, zugang(angemeldet(EINS, "test-portal"), EINS))
        # Fehlt auch die Angabe für die E-Mail, bricht schon oauth2-proxy ab
        setze_portal_person(rollen, gid=None, teilnehmer=None)
        browser = Browser()
        code, adresse = browser.melde_an(EINS, "test-portal")
        gleich("GID und E-Mail fehlen: oauth2-proxy bricht ab", (500, "/oauth2/callback"), (code, urllib.parse.urlsplit(adresse).path))
        gleich("GID und E-Mail fehlen: keine Sitzung", 401, zugang(browser, EINS))
    finally:
        setze_portal_person(rollen, gid="AT:TEST:1:Zoe", teilnehmer="AT:TEST:A")


@fall("oidc", "O-Profil: Es zählt die Berechtigung, nicht die Herkunft")
def o_berechtigung():
    # Die Herkunft nennt jeweils die Installation, für die KEINE Berechtigung besteht
    for berechtigt, herkunft, erwartet in (("TEST-01", "TEST-02", ("DEVELOPER", 403)), ("TEST-02", "TEST-01", (403, "DEVELOPER"))):
        setze_portal_person([f"APP_LESEN(OKZ={berechtigt})"], teilnehmer=f"AT:TEST:{herkunft}", ou_okz=herkunft)
        gleich(f"berechtigt für {berechtigt}", erwartet, tuple(zugang(angemeldet(seite, "test-portal"), seite) for seite in (EINS, ZWEI)))


@fall("oidc", "O-Profil: Rolle ohne Zusatz gilt nur, wenn die Zuordnung es erlaubt")
def o_ohne_zusatz():
    for rolle, erwartet in (("APP_ADMIN", 403), ("APP_ADMIN()", 403), ("APP_OFFEN", "OPERATOR")):
        setze_portal_person([rolle])
        gleich(rolle, (erwartet, erwartet), tuple(zugang(angemeldet(seite, "test-portal"), seite) for seite in (EINS, ZWEI)))


@fall("oidc", "O-Profil: verschiedene Rollen in zwei Installationen, Entzug trifft nur eine")
def o_zwei_installationen():
    beide = ["APP_ADMIN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02)"]
    setze_portal_person(beide)
    eins, zwei = angemeldet(EINS, "test-portal"), angemeldet(ZWEI, "test-portal")
    start = time.monotonic()
    gleich("je Installation die eigene Rolle", ("ADMIN", "DEVELOPER"), (zugang(eins, EINS), zugang(zwei, ZWEI)))
    setze_portal_person(beide[1:])
    dauer = dauer_bis(403, eins, EINS, frist_erneuern(), start)
    print(f"        Messwert: Entzug wirkt {dauer:.1f} s nach der Anmeldung (oauth2-proxy erneuert alle {WERTE['erneuern']} s)")
    time.sleep(1)  # auch die zweite Installation hat danach erneuert
    gleich("die andere Installation", "DEVELOPER", zugang(zwei, ZWEI))


@fall("oidc", "O-Profil: Auswahl der Organisation, nach dem Wechsel gilt nur die Rolle der anderen")
def o_auswahl():
    # Die Einträge stammen aus r_auswahl. Wechseln und Weiterleiten übernimmt sonst die Oberfläche, hier folgt der Test der Adresse.
    for rollen, in_eins, in_zwei in (
        (["APP_ADMIN(OKZ=TEST-01)", "APP_LESEN(OKZ=TEST-02)"], ("ADMIN", "TEST-01", [ZWEI]), ("DEVELOPER", "TEST-02", [EINS])),
        (["APP_LESEN(OKZ=TEST-02)"], ("", None, [ZWEI]), ("DEVELOPER", "TEST-02", [])),
    ):
        setze_portal_person(rollen)
        browser = angemeldet(EINS, "test-portal")
        gleich("Auswahl in eins", in_eins, auswahl(browser.api(EINS, STATUS)[1]))
        code, _, adresse = browser.folge(ZWEI + "/?weitergeleitet=1")
        gleich("Wechsel ohne neue Anmeldung", (200, ZWEI + "/?weitergeleitet=1"), (code, adresse))
        gleich("Auswahl in zwei", in_zwei, auswahl(browser.api(ZWEI, STATUS)[1]))
    setze_portal_person(["FREMD_LESEN(OKZ=TEST-02)"])
    browser = angemeldet(EINS, "test-portal")
    gleich("ohne Berechtigung kein Name und kein Ziel", ("", None, []), auswahl(browser.api(EINS, STATUS)[1]))


@fall("oidc", "HTTPS-Schutz (HSTS) in den Antworten, nur bei https")
def o_https():
    browser = angemeldet(STANDARD, "test-dev")
    for pfad in (TASKS, "/api/v1/health"):
        for wert, erwartet in (("https", "max-age=3600"), ("http", None), ("unsinn", None), (None, None)):
            code, header, _ = browser.hole(STANDARD + pfad, kopf={"X-Forwarded-Proto": wert})
            gleich(f"{pfad} mit {wert}", (200, erwartet), (code, header[HSTS]))


@fall("oidc", "O-Profil: 32000 Zeichen Rollen melden an, zu viele geben eine Meldung")
def o_viele_rollen():
    # Nur als Liste („zwei“): Einen einzelnen Wert dieser Länge muss Keycloak nicht annehmen.
    setze_portal_person(viele_rollen("TEST-02"), rollen_text=None)
    try:
        browser = angemeldet(ZWEI, "test-portal")
        gleich("Rolle", "DEVELOPER", zugang(browser, ZWEI))
        laenge = sum(len(name) + len(wert) + 3 for name, wert in browser.cookies["zwei.example.org"].items())
        print(f"        Messwert: Cookie mit {laenge} Zeichen, nginx und Backend nehmen 128 KiB an")
    finally:
        setze_portal_person(["APP_LESEN(OKZ=TEST-02)"])
    code, _, text = anfrage("frontend-zwei:80", "GET", TASKS, {"Host": "zwei.example.org", "X-Forwarded-Groups": "x" * 140000})
    gleich("zu groß", (431, True), (code, "zu groß" in text))


# --- Teil 3: oauth2-proxy unter einem Unterpfad, eingestellt nur über KIKOKON_BASE_PATH ---

@fall("pfad", "Unterpfad mit oauth2-proxy: Anmeldung, Speichern und Abmelden mit echtem Keycloak")
def pfad_oidc():
    pfad = PFADE["eins"]
    seite = STANDARD + pfad
    code, header, _ = Browser().hole(seite + "/tasks")
    ziel = urllib.parse.parse_qs(urllib.parse.urlsplit(header["Location"] or "").query).get("redirect_uri")
    gleich("Rücksprungadresse unter dem Pfad", (302, [seite + "/oauth2/callback"]), (code, ziel))
    gleich("API ohne Anmeldung", 401, zugang(Browser(), seite))
    gleich("Zustandsprüfung ohne Anmeldung", 200, Browser().hole(seite + "/api/v1/health")[0])
    browser = angemeldet(seite, "test-dev")
    gleich("Rolle", "DEVELOPER", zugang(browser, seite))
    orte = {re.search(r";\s*path=([^;]*)", zeile, re.IGNORECASE)[1] for name, zeile in browser.gesetzt.items()
            if name == "csrftoken" or name.startswith("_oauth2_proxy")}
    gleich("Cookies nur unter dem Pfad", [pfad + "/"], sorted(orte))
    gleich("Speichern", 200, browser.api(seite, "/api/v1/collaboration/comments", "POST", inhalt={"content": "unter dem Pfad"})[0])
    code, _, adresse = browser.folge(seite + browser.api(seite, STATUS)[1]["logout_url"])
    gleich("Abmeldeseite von Keycloak", (200, "login.example.org"), (code, urllib.parse.urlsplit(adresse).netloc))
    gleich("KIKokon ist abgemeldet", 401, zugang(browser, seite))


@fall("pfad", "Unterpfad mit oauth2-proxy: Die Sitzung einer Installation an der Wurzel gilt hier nie, auch nicht nach dem Abmelden")
def pfad_neben_wurzel():
    seite = STANDARD + PFADE["eins"]
    wurzel = angemeldet(EINS, "test-portal").cookies["eins.example.org"]
    # Unter einer gemeinsamen Adresse sendet der Browser das Cookie der Wurzel auch hierher. Beide haben dasselbe Cookie-Geheimnis.
    browser = Browser()
    browser.cookies["kikokon.example.org"] = {name: wert for name, wert in wurzel.items() if name.startswith("_oauth2_proxy")}
    gleich("Sitzung der Wurzel im Unterpfad", 401, browser.hole(seite + "/oauth2/auth")[0])
    code, adresse = browser.melde_an(seite, "test-dev")
    gleich("eigene Anmeldung", (200, seite + "/tasks", 202), (code, adresse, browser.hole(seite + "/oauth2/auth")[0]))
    browser.hole(seite + "/oauth2/sign_out")
    gleich("nach dem Abmelden", 401, browser.hole(seite + "/oauth2/auth")[0])


class Portal(http.server.BaseHTTPRequestHandler):
    """Reicht an Keycloak weiter. In den Angaben des Anmeldedienstes fehlt die Adresse für Userinfo."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        pfad = self.path.partition("?")[0]
        daten = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        verbindung = http.client.HTTPConnection("login.example.org", 80, timeout=30)
        with contextlib.closing(verbindung):
            # Host bleibt portal.example.org, damit Keycloak seine Token auf diese Adresse ausstellt
            verbindung.request(self.command, self.path, daten, {k: v for k, v in self.headers.items() if k.lower() != "connection"})
            antwort = verbindung.getresponse()
            inhalt = antwort.read()
        if pfad.endswith("/.well-known/openid-configuration") and antwort.status == 200:
            inhalt = json.dumps({k: v for k, v in json.loads(inhalt).items() if k != "userinfo_endpoint"}).encode()
        self.antworte(antwort.status, antwort.getheaders(), inhalt)

    do_POST = do_GET

    def antworte(self, code, header, inhalt):
        self.send_response(code)
        for name, wert in header:
            if name.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(name, wert)
        self.send_header("Content-Length", str(len(inhalt)))
        self.end_headers()
        self.wfile.write(inhalt)


def warte_auf(teil):
    """Für oauth2-proxy und die Brücke kennt Compose nur „gestartet“. Ohne Antwort hätte jeder Fall denselben Fehler."""
    offen = {"portal": [*(f"bruecke-{ort}:8443" for ort in ("eins", "zwei", "pfad-eins", "pfad-zwei")), ORTE["eins.example.org"]],
             "oidc": list(ORTE.values()), "pfad": [ORTE[f"{ort}.example.org"] for ort in ("kikokon", "eins", "login")]}[teil]
    frist = time.monotonic() + 40
    while offen:
        rechner, port = offen[0].split(":")
        try:
            socket.create_connection((rechner, int(port)), 2).close()
            offen.pop(0)
        except OSError as grund:
            if time.monotonic() > frist:
                sys.exit(f"FEHLER  {offen[0]} ist nicht erreichbar: {grund}")
            time.sleep(0.3)


def main(teil, *namen):
    with open("/werkzeug/werte.json", encoding="utf-8") as datei:
        WERTE.update(json.load(datei))
    warte_auf(teil)
    fehler = 0
    for name in namen or FAELLE[teil]:
        titel, funktion = FAELLE[teil][name]
        start = time.monotonic()
        try:
            funktion()
        except Exception as grund:
            fehler += 1
            stelle = traceback.extract_tb(grund.__traceback__)[-1].lineno
            text = str(grund) if isinstance(grund, AssertionError) else f"{type(grund).__name__} in Zeile {stelle}: {grund}"
            print(f"FEHLER  {name}: {titel}\n        {text}")
        else:
            print(f"ok      {name}: {titel} ({time.monotonic() - start:.1f} s)")
    return min(fehler, 100)


if __name__ == "__main__":
    if sys.argv[1] == "--portal":
        print("Portal bereit", flush=True)
        http.server.ThreadingHTTPServer(("", 80), Portal).serve_forever()
    sys.exit(main(*sys.argv[1:]))
