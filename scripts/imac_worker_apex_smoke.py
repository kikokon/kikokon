"""TW-200/TW-202: Smoke-Test einer APEX-App nach dem Einspielen (läuft auf dem Worker).

Ablauf: an der Ziel-URL der Stage mit dem Testbenutzer anmelden, alle erreichbaren Seiten der App
(Links mit Checksumme, Dialoge) per HTTP abrufen und prüfen:
- APEX-Fehlerseiten bzw. ORA-/PLS-Fehler im HTML
- Interactive Reports ohne angezeigte Spalten („Keine Spalten zur Anzeige“ / „No columns selected“)
- dynamische Aktionen, die beim Seitenaufbau neu laden oder absenden (location.reload/apex.submit mit
  executeOnPageInit) – die Ursache von Reload-Schleifen
Optional (TW-202) zusätzlich im Headless-Browser (Playwright/Chromium, falls installiert): Navigationen
nach dem Laden (Reload-Schleifen) und JavaScript-Fehler in der Konsole.

Es wird nur gelesen (GET); Formulare werden nicht abgeschickt – außer dem Login.
Zugangsdaten kommen je Auftrag vom Backend und werden nicht gespeichert oder ausgegeben.
"""
import html
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from imac_worker_destinations import smoke_allowed_hosts, smoke_http_hosts, validate_smoke_url
try:
    from imac_worker_text import tail as _tail
except ImportError:  # TW-236-Übergang: root-Installer vor TW-236 liefert das Modul nicht aus – harter Schnitt
    def _tail(text: Optional[str], limit: int, keep: Any = None) -> str:
        text = (text or "").strip()
        return text if len(text) <= limit else "… " + text[-(limit - 2):]

MAX_PAGES = int(os.getenv("TW_APEX_SMOKE_MAX_PAGES", "40"))
TIMEOUT = 30
BROWSER_CHECK = os.getenv("TW_APEX_BROWSER_CHECK", str(os.path.expanduser("~/bin/tw-apex-browsercheck")))
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) KIKokon-Smoke"
ERROR_RE = re.compile(r"(ORA-\d{5}[^<\"\\]{0,160}|PLS-\d{5}[^<\"\\]{0,160})")
NO_COLUMNS_RE = re.compile(r"Keine Spalten zur Anzeige|No columns selected for display", re.I)
SKIP_RE = re.compile(r"(request=|logout|apex_authentication\.logout|\.(css|js|png|jpg|svg|ico|woff2?)(\?|$))", re.I)
DUMMY_STORY_ATTR_RE = re.compile(r'data-tw-story\s*=\s*"([^"]+)"', re.I)
DUMMY_STATIC_ID_RE = re.compile(r'(?<![a-z0-9_])tw_story_\d+', re.I)
DUMMY_INACTIVE_VALUES = {"", "off", "none", "false", "0"}


class SmokeError(Exception):
    pass


def _validate_url(url: str) -> str:
    try:
        validate_smoke_url(url)
    except ValueError:
        raise SmokeError("Smoke-Test-Ziel ist auf dem Worker nicht freigegeben.") from None
    if not _scheme_ok(url):
        raise SmokeError("APEX-Smoke-Test erfordert HTTPS (http nur für Hosts in TW_SMOKE_HTTP_HOSTS).")
    return url


def _scheme_ok(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        return True
    try:
        return parts.scheme == "http" and (parts.hostname or "").lower() in smoke_http_hosts()
    except ValueError:
        return False


def _resolve_url(base: str, target: str) -> str:
    try:
        return _validate_url(urllib.parse.urljoin(base, target))
    except ValueError:
        raise SmokeError("Ungültige APEX-Weiterleitung.") from None


class SmokeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _validate_url(newurl)
        except SmokeError:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _hidden(page: str, element_id: str) -> str:
    m = (re.search(r'id="' + re.escape(element_id) + r'"[^>]*value="([^"]*)"', page)
         or re.search(r'value="([^"]*)"[^>]*id="' + re.escape(element_id) + '"', page))
    return html.unescape(m.group(1)) if m else ""


class Session:
    def __init__(self, base_url: str):
        parts = urllib.parse.urlsplit(_validate_url(base_url))
        if not _scheme_ok(base_url) or not parts.netloc or "/ords/" not in parts.path:
            raise SmokeError("Die Ziel-URL der Stage muss eine https-Adresse der App sein (…/ords/r/<workspace>/<app>/).")
        self.origin = f"{parts.scheme}://{parts.netloc}"
        path = parts.path if parts.path.endswith("/") else parts.path + "/"
        segs = [s for s in path.split("/") if s]
        try:
            i = segs.index("r")
            self.app_path = "/" + "/".join(segs[: i + 3]) + "/"
        except (ValueError, IndexError):
            raise SmokeError("Ziel-URL im Format …/ords/r/<workspace>/<app>/ erwartet.")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), SmokeRedirectHandler())
        self.opener.addheaders = [("User-Agent", USER_AGENT)]
        self.session_id = ""
        self.last_headers: Dict[str, str] = {}

    def get(self, url: str) -> Tuple[int, str, str]:
        url = _resolve_url(self.origin + self.app_path, url)
        try:
            r = self.opener.open(url, timeout=TIMEOUT)
            self.last_headers = {k.lower(): v for k, v in r.headers.items()}
            return r.status, r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                exc.close()
                raise SmokeError("APEX-Weiterleitung fehlgeschlagen oder nicht freigegeben.") from None
            self.last_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return exc.code, url, exc.read().decode("utf-8", "replace")

    def login(self, username: str, password: str) -> str:
        status, url, page = self.get(self.origin + self.app_path)
        if status != 200:
            raise SmokeError(f"Login-Seite nicht erreichbar (HTTP {status}).")
        form = re.search(r'<form[^>]*action="([^"]+)"', page)
        user_item = re.search(r'name="(P\d+_USERNAME)"|id="(P\d+_USERNAME)"', page)
        pass_item = re.search(r'id="(P\d+_PASSWORD)"', page)
        if not form or not user_item or not pass_item:
            raise SmokeError("Login-Formular nicht gefunden (Items P…_USERNAME/P…_PASSWORD).")
        u_item = user_item.group(1) or user_item.group(2)
        items = [{"n": u_item, "v": username}, {"n": pass_item.group(1), "v": password}]
        remember = re.search(r'id="(P\d+_REMEMBER)"', page)
        if remember:
            items.append({"n": remember.group(1), "v": "N"})
        p_json = {"pageItems": {"itemsToSubmit": items, "protected": _hidden(page, "pPageItemsProtected"),
                                "rowVersion": "", "formRegionChecksums": []}, "salt": _hidden(page, "pSalt")}
        data = urllib.parse.urlencode({
            "p_flow_id": _hidden(page, "pFlowId"), "p_flow_step_id": _hidden(page, "pFlowStepId"),
            "p_instance": _hidden(page, "pInstance"), "p_debug": "", "p_request": "LOGIN",
            "p_reload_on_submit": _hidden(page, "pReloadOnSubmit"),
            "p_page_submission_id": _hidden(page, "pPageSubmissionId"), "p_json": json.dumps(p_json),
        }).encode()
        action = html.unescape(form.group(1))
        base = self.origin + "/ords/"
        try:
            target = _resolve_url(base, action)
            r = self.opener.open(urllib.request.Request(target, data=data), timeout=TIMEOUT)
            body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise SmokeError(f"Login abgelehnt (HTTP {exc.code}).")
        m = re.search(r'"redirectURL":"([^"]+)"', body)
        if not m:
            raise SmokeError("Login fehlgeschlagen (Benutzer/Passwort prüfen).")
        target = _resolve_url(r.geturl(), m.group(1).replace("\\/", "/"))
        sess = re.search(r"session=(\d+)", target)
        self.session_id = sess.group(1) if sess else ""
        if "/login" in target.split("?")[0]:
            raise SmokeError("Login fehlgeschlagen (Benutzer/Passwort prüfen).")
        return target


def _links(sess: Session, page: str) -> List[str]:
    text = html.unescape(page)
    decoded = text.encode("utf-8", "ignore").decode("unicode_escape", errors="ignore")
    found = []
    for m in re.finditer(r'href="(' + re.escape(sess.app_path) + r'[^"#]*)"', text):
        found.append(m.group(1))
    for m in re.finditer(r"a-dialog-open\?url=([^&'\"]+)", decoded):
        found.append(urllib.parse.unquote(m.group(1)))
    out = []
    for link in found:
        if not link.startswith(sess.app_path) or SKIP_RE.search(link):
            continue
        out.append(link)
    return out


def _page_key(link: str) -> str:
    path, _, query = link.partition("?")
    params = urllib.parse.parse_qs(query)
    ids = sorted(k for k in params if k not in ("session", "cs", "clear", "dialogCs", "p_dialog_cs"))
    return path + ("?" + ",".join(ids) if ids else "")


def _check_page(name: str, status: int, page: str) -> List[Dict[str, str]]:
    findings = []
    if status >= 400:
        findings.append({"page": name, "kind": "http", "detail": f"HTTP {status}"})
    text = html.unescape(page)
    for err in sorted(set(ERROR_RE.findall(text)))[:3]:
        findings.append({"page": name, "kind": "ora", "detail": err.strip()})
    if "apex_error_code" in text and not ERROR_RE.search(text):
        code = re.search(r"apex_error_code[^A-Z]*([A-Z_.]+)", text)
        findings.append({"page": name, "kind": "apex", "detail": code.group(1) if code else "APEX-Fehlerseite"})
    if NO_COLUMNS_RE.search(text):
        findings.append({"page": name, "kind": "report", "detail": "Interactive Report ohne angezeigte Spalten"})
    for m in re.finditer(r'"executeOnPageInit":true', page):
        window = page[m.end():m.end() + 500].split('"executeOnPageInit"', 1)[0]
        if re.search(r"location\.reload|apex\.submit|NATIVE_SUBMIT_PAGE|apex\.navigation\.redirect", window):
            findings.append({"page": name, "kind": "reload", "detail": "Dynamische Aktion lädt/sendet beim Seitenaufbau (Reload-Schleife)"})
            break
    return findings


def _find_dummy_switches(page: str, headers: Optional[Dict[str, str]] = None) -> List[str]:
    found: List[str] = []
    seen: set = set()

    def add(label: str) -> None:
        if label and label not in seen:
            seen.add(label)
            found.append(label)

    for key, val in (headers or {}).items():
        low = key.lower()
        if low in ("x-tw-dummy-flags", "x-tw-dummy-mode"):
            clean = str(val or "").strip()
            if clean.lower() not in DUMMY_INACTIVE_VALUES:
                canon = "X-TW-Dummy-Flags" if low == "x-tw-dummy-flags" else "X-TW-Dummy-Mode"
                add(f"{canon}={clean}")
    for m in DUMMY_STORY_ATTR_RE.finditer(page or ""):
        val = m.group(1).strip()
        if val.lower() not in DUMMY_INACTIVE_VALUES:
            add(f"data-tw-story={val}")
    for m in DUMMY_STATIC_ID_RE.finditer(page or ""):
        add(m.group(0).lower())
    return found


def _browser_check(base_url: str, username: str, password: str, pages: List[str]) -> Tuple[bool, List[Dict[str, str]], str]:
    """TW-202: Headless-Browser (falls installiert). Rückgabe (lief, Befunde, Hinweis)."""
    if not (os.path.isfile(BROWSER_CHECK) and os.access(BROWSER_CHECK, os.X_OK)):
        return False, [], "Headless-Browser nicht installiert – nur HTTP-Prüfung."
    payload = json.dumps({"baseUrl": base_url, "username": username, "password": password, "pages": pages[:MAX_PAGES]})
    env = {**os.environ, "TW_SMOKE_ALLOWED_HOSTS": ",".join(sorted(smoke_allowed_hosts())),
           "TW_SMOKE_HTTP_HOSTS": ",".join(sorted(smoke_http_hosts()))}
    try:
        # Alte Browser-Installationen dürfen keine Zugangsdaten erhalten.
        probe = subprocess.run([BROWSER_CHECK, "--destination-policy"], input="", capture_output=True,
                               text=True, timeout=30, env=env)
        if probe.returncode != 0 or probe.stdout.strip() != "1":
            return True, [{"page": "-", "kind": "security", "detail": "Browser-Werkzeug ohne lokale Zielprüfung – Installation aktualisieren."}], ""
        res = subprocess.run([BROWSER_CHECK], input=payload, capture_output=True, text=True, timeout=600,
                             env=env)
    except subprocess.TimeoutExpired:
        return True, [{"page": "-", "kind": "browser", "detail": "Browser-Prüfung: Zeitüberschreitung"}], ""
    try:
        data = json.loads((res.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raw = (res.stderr or res.stdout or "").replace(password, "***") if password else (res.stderr or "")
        tail = _tail(raw, 300)
        return True, [{"page": "-", "kind": "browser", "detail": f"Browser-Prüfung nicht auswertbar: {tail}"}], ""
    return True, list(data.get("findings") or []), str(data.get("note") or "")


def run_smoke(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    base_url = str(body.get("base_url") or "").strip()
    username = str(body.get("username") or "")
    password = str(body.get("password") or "")
    if not base_url or not username or not password:
        return 400, {"supported": True, "success": False, "message": "Ziel-URL, Testbenutzer oder Passwort fehlen."}
    try:
        sess = Session(base_url)
        start = sess.login(username, password)
    except SmokeError as exc:
        return 200, {"supported": True, "success": False, "message": str(exc), "findings": [], "pages": []}
    queue: List[str] = [start]
    seen: Dict[str, str] = {}
    findings: List[Dict[str, str]] = []
    active_switches: List[str] = []
    forbid_dummy = bool(body.get("forbid_dummy"))
    while queue and len(seen) < MAX_PAGES:
        link = queue.pop(0)
        key = _page_key(link)
        if key in seen:
            continue
        try:
            status, url, page = sess.get(link)
        except SmokeError as exc:
            return 200, {"supported": True, "success": False, "message": str(exc), "findings": findings,
                         "pages": sorted(set(seen.values()))}
        name = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or key
        seen[key] = name
        findings.extend(_check_page(name, status, page))
        for sw in _find_dummy_switches(page, getattr(sess, "last_headers", None)):
            if sw not in active_switches:
                active_switches.append(sw)
        if status == 200:
            queue.extend(_links(sess, page))
    if forbid_dummy and active_switches:
        findings.append({
            "page": "-",
            "kind": "dummy",
            "detail": f"Aktiver Klick-Dummy-Schalter erkannt: {', '.join(active_switches)}",
        })
    page_urls = sorted({sess.origin + sess.app_path + n for n in seen.values() if n and "?" not in n})
    browser_ran, browser_findings, note = _browser_check(base_url, username, password, page_urls)
    findings.extend(browser_findings)
    pages = sorted(set(seen.values()))
    ok = not findings
    msg = (f"Smoke-Test ok: {len(pages)} Seiten geprüft" if ok
           else f"Smoke-Test: {len(findings)} Befund(e) auf {len(pages)} Seiten – " + "; ".join(
               f"{f['page']}: {f['detail']}" for f in findings[:5]))
    if browser_ran:
        msg += " (mit Browser)"
    elif note:
        msg += f" ({note})"
    return 200, {"supported": True, "success": ok, "message": msg[:1500], "findings": findings[:50], "pages": pages,
                 "active_dummy_switches": active_switches[:50], "browser": browser_ran}
