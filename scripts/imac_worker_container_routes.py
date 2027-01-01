"""TW-205: Smoke-Test-Route des Worker-Agenten für Container-Stages.

Eingehängt über imac_worker_preview_routes.py (HANDLERS). Route:
- POST /container/smoke  {base_url, routes, expected_digest} → Playwright-Lauf über ~/bin/tw-container-smoke
- POST /container/e2e    {base_url, username, password, repo_path, commit} → e2e/smoke.sh aus dem Repo der Anwendung (TW-278)

Pflichttest: Fehlt der Headless-Browser, meldet die Route `not_run` – KIKokon wertet das als nicht
bestanden (Prod-Promotion bleibt gesperrt). /container/smoke bekommt keine Zugangsdaten. /container/e2e reicht den
Testbenutzer der Stage nur über die Umgebung an das Skript weiter und schwärzt das Passwort in der Ausgabe.
"""
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from imac_worker_destinations import smoke_allowed_hosts, validate_smoke_url

SMOKE_BIN = os.getenv("TW_CONTAINER_SMOKE", str(os.path.expanduser("~/bin/tw-container-smoke")))
TIMEOUT = int(os.getenv("TW_CONTAINER_SMOKE_TIMEOUT", "600"))
ROUTE_RE = re.compile(r"^/[A-Za-z0-9._~\-/]*(\?[A-Za-z0-9._~\-=&%]*)?$")
MAX_ROUTES = 20
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
REPO_ROOTS = [Path(p).resolve() for p in os.getenv("TW_ALLOWED_REPO_ROOTS", "/home/runner/repos:/home/runner/projects").split(":") if p]
# Nicht /tmp: Der Ordner wird in den Playwright-Container eingebunden
E2E_WORK_DIR = os.getenv("TW_E2E_WORK_DIR", os.path.expanduser("~/.cache/tw-e2e"))
E2E_SCRIPT = "e2e/smoke.sh"
NPM_CMD = ["npm", "ci", "--no-audit", "--no-fund"]
NPM_TIMEOUT = 240
OUTPUT_TAIL = 3000
CONTAINER_START_FAILED = 125  # docker/podman run: Fehler der Laufzeit, der Test lief nicht


def _base_url(body: Dict[str, Any]) -> str:
    base_url = str(body.get("base_url") or "").strip()
    return validate_smoke_url(base_url)


def _input(body: Dict[str, Any]) -> Tuple[str, List[str]]:
    base_url = _base_url(body)
    routes = [str(r).strip() for r in (body.get("routes") or ["/"]) if str(r).strip()][:MAX_ROUTES] or ["/"]
    for route in routes:
        if not ROUTE_RE.match(route) or route.startswith("//") or ".." in route:
            raise ValueError(f"Ungültige Smoke-Route: {route[:60]}")
    return base_url, routes


def run_smoke(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        base_url, routes = _input(body)
    except ValueError as exc:
        return 400, {"supported": True, "success": False, "not_run": True, "message": str(exc)}
    if not (os.path.isfile(SMOKE_BIN) and os.access(SMOKE_BIN, os.X_OK)):
        return 200, {"supported": True, "success": False, "not_run": True,
                     "message": "Headless-Browser (tw-container-smoke) ist auf dem Worker nicht installiert – Smoke-Test nicht gelaufen."}
    forbid_dummy = bool(body.get("forbid_dummy"))
    try:
        res = subprocess.run([SMOKE_BIN], input=json.dumps({"baseUrl": base_url, "routes": routes, "forbidDummy": forbid_dummy}),
                             capture_output=True, text=True, timeout=TIMEOUT,
                             env={**os.environ, "TW_SMOKE_ALLOWED_HOSTS": ",".join(sorted(smoke_allowed_hosts()))})
    except subprocess.TimeoutExpired:
        return 200, {"supported": True, "success": False, "not_run": True, "message": "Smoke-Test: Zeitüberschreitung."}
    try:
        data = json.loads((res.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return 200, {"supported": True, "success": False, "not_run": True,
                     "message": "Smoke-Test nicht auswertbar: " + (res.stderr or res.stdout or "")[-300:]}
    if data.get("destinationPolicy") != 1:
        return _not_run("Smoke-Test: Browser-Werkzeug ohne lokale Zielprüfung – Installation aktualisieren.")
    findings = list(data.get("findings") or [])[:50]
    active_switches = [str(s).strip() for s in (data.get("activeDummySwitches") or []) if str(s).strip()][:50]
    if forbid_dummy and active_switches and not any(f.get("kind") == "dummy" for f in findings):
        findings.append({
            "route": routes[0],
            "kind": "dummy",
            "detail": f"Aktiver Klick-Dummy-Schalter erkannt: {', '.join(active_switches)}",
        })
    ok = not findings
    msg = (f"Smoke-Test grün: {len(routes)} Route(n) im Browser geprüft" if ok
           else f"Smoke-Test: {len(findings)} Befund(e) – " + "; ".join(f"{f.get('route')}: {f.get('detail')}" for f in findings[:5]))
    out = {
        "supported": True, "success": ok, "message": msg[:1500], "findings": findings, "routes": routes,
        "console_errors": list(data.get("consoleErrors") or [])[:30],
        "network_errors": list(data.get("networkErrors") or [])[:30],
        "active_dummy_switches": active_switches,
        "expected_digest": str(body.get("expected_digest") or ""),
    }
    if not ok and data.get("screenshotB64"):
        out.update(screenshot_route=str(data.get("screenshotRoute") or ""), screenshot_b64=str(data["screenshotB64"]))
    return 200, out


def _not_run(message: str, status: int = 200) -> Tuple[int, Dict[str, Any]]:
    return status, {"supported": True, "success": False, "not_run": True, "message": message[:1500]}


def _repo(raw: str) -> Optional[Path]:
    path = Path(raw).resolve() if raw else None
    if path is None or not path.is_dir() or not any(root in path.parents for root in REPO_ROOTS):
        return None
    return path


def _exec(cmd: List[str], cwd, timeout: int, env: Optional[Dict[str, str]] = None) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL)


def run_e2e(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """TW-278: e2e/smoke.sh genau des ausgerollten Commits in einem eigenen Ordner ausführen (Repo bleibt unberührt)."""
    user, password = str(body.get("username") or ""), str(body.get("password") or "")
    commit = str(body.get("commit") or "")
    repo = _repo(str(body.get("repo_path") or ""))
    try:
        base_url = _base_url(body)
        if not user or not password:
            raise ValueError("Smoke-Zugang der Stage fehlt.")
        if not COMMIT_RE.match(commit):
            raise ValueError("Commit fehlt oder ist ungültig.")
        if repo is None:
            raise ValueError("Repo-Pfad ist ungültig oder nicht erlaubt.")
    except ValueError as exc:
        return _not_run(str(exc), 400)

    def clean(text: str) -> str:
        text = ANSI_RE.sub("", text or "")
        for value in (password, json.dumps(password)[1:-1]):
            text = text.replace(value, "***")
        return text.strip()[-OUTPUT_TAIL:]

    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    phase = "Vorbereitung"
    try:
        if _exec(["git", "cat-file", "-e", f"{commit}^{{commit}}"], repo, 30, git_env).returncode:
            _exec(["git", "fetch", "origin"], repo, 90, git_env)
            if _exec(["git", "cat-file", "-e", f"{commit}^{{commit}}"], repo, 30, git_env).returncode:
                return _not_run(f"Commit {commit[:12]} ist im Repo auf dem Worker nicht vorhanden.")
        if _exec(["git", "cat-file", "-e", f"{commit}:{E2E_SCRIPT}"], repo, 30, git_env).returncode:
            return _not_run(f"{E2E_SCRIPT} fehlt im Repo der Anwendung (Commit {commit[:12]}).")
        os.makedirs(E2E_WORK_DIR, mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=E2E_WORK_DIR, prefix="run-") as tmp:
            archive = os.path.join(tmp, "e2e.tar")
            res = _exec(["git", "archive", "--format=tar", "-o", archive, commit, "e2e"], repo, 60, git_env)
            if res.returncode:
                return _not_run("e2e/ ließ sich nicht auspacken: " + clean(res.stderr)[-300:])
            with tarfile.open(archive) as tar:
                tar.extractall(tmp)  # eigenes Repo, Inhalt von git archive
            phase = "npm ci"
            res = _exec(NPM_CMD, os.path.join(tmp, "e2e"), NPM_TIMEOUT)
            if res.returncode:
                return _not_run("npm ci in e2e/ fehlgeschlagen: " + clean(res.stderr or res.stdout)[-500:])
            phase = "Testlauf"
            env = {**os.environ}
            for prefix in ("KIV", "TW_SMOKE"):  # KIV_*: Namen im Pilot-Repo, TW_SMOKE_*: neutral für weitere Anwendungen
                env.update({f"{prefix}_BASE_URL": base_url, f"{prefix}_TEST_USER": user, f"{prefix}_TEST_PASSWORD": password})
            # Docker bringt die init-Hilfe mit; Podman braucht für --init das Paket catatonit, das auf dem Worker fehlt
            if not env.get("TW_CONTAINER_RUNTIME") and shutil.which("docker"):
                env["TW_CONTAINER_RUNTIME"] = "docker"
            res = _exec(["bash", E2E_SCRIPT], tmp, TIMEOUT, env)
    except subprocess.TimeoutExpired:
        return _not_run(f"Smoke-Test mit Anmeldung: Zeitüberschreitung ({phase}).")
    except (OSError, tarfile.TarError) as exc:
        return _not_run(f"Smoke-Test mit Anmeldung nicht gestartet ({phase}): {type(exc).__name__}")
    out = {"supported": True, "success": res.returncode == 0, "expected_digest": str(body.get("expected_digest") or "")}
    if res.returncode == 0:
        return 200, {**out, "message": f"Smoke-Test mit Anmeldung grün (Commit {commit[:12]})"}
    detail = clean((res.stdout or "") + "\n" + (res.stderr or "")) or f"Exit-Code {res.returncode}"
    if res.returncode == CONTAINER_START_FAILED:
        return _not_run("Smoke-Test mit Anmeldung: Testcontainer startet nicht – " + detail[-500:])
    return 200, {**out, "message": f"Smoke-Test mit Anmeldung rot (Exit-Code {res.returncode}, Commit {commit[:12]})",
                 "findings": [{"route": "e2e", "kind": "e2e", "detail": detail}]}


def status_fields() -> Dict[str, Any]:
    return {"container_smoke_installed": os.path.isfile(SMOKE_BIN) and os.access(SMOKE_BIN, os.X_OK)}


HANDLERS = {"/container/smoke": run_smoke, "/container/e2e": run_e2e}
