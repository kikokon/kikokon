"""TW-177: APEX-Routen des Worker-Agenten (SQLcl).

Eingehängt über imac_worker_preview_routes.py (HANDLERS). Routen:
- POST /apex/ping      Verbindung zur Datenbank testen, DB- und APEX-Version melden
- POST /apex/validate  `apex validate -input <APEXlang-Ordner>` an einem Commit (ohne Datenbank)
- POST /apex/import    APEXlang eines Commits per `apex import` einspielen (ganze App), optional Version setzen
- POST /apex/preview/import und /apex/preview/delete  PR-App separat einspielen und anhand ihres Alias löschen
- POST /apex/export    App als APEXlang exportieren, in einen Branch committen und pushen
- POST /apex/dbscripts Nummerierte DB-Skripte (db/NN_*.sql) eines Commits einspielen und vermerken
- POST /apex/prepare-schema  Parsing-Schema vorbereiten: anlegen (falls nötig), Quota, Rechte, Zuordnung zum Workspace
- POST /apex/smoke     Smoke-Test der App nach dem Einspielen (Login mit Testbenutzer, alle Seiten, Browser)

Sicherheit:
- Zugangsdaten kommen je Auftrag vom Backend und werden nie gespeichert oder geloggt.
- Das Wallet liegt nur in einem eigenen tmp-Verzeichnis (0700), das danach gelöscht wird.
- Passwörter stehen nie auf der Kommandozeile: SQLcl bekommt das Skript über stdin; HOME zeigt auf das
  tmp-Verzeichnis, damit auch ein SQLcl-Verlauf mit gelöscht wird. Ausgaben werden um Passwörter bereinigt.
- Repos nur unterhalb der erlaubten Wurzeln; gearbeitet wird in einem eigenen, losgelösten Worktree.
"""
import base64
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterator, List, Optional, Tuple

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from imac_worker_text import tail as _tail
except ImportError:  # TW-236-Übergang: root-Installer vor TW-236 liefert das Modul nicht aus – harter Schnitt
    def _tail(text: Optional[str], limit: int, keep: Any = None) -> str:
        text = (text or "").strip()
        return text if len(text) <= limit else "… " + text[-(limit - 2):]

SQL_BIN = os.getenv("TW_SQL_BIN", "/home/runner/bin/tw-sql")
WORK_ROOT = Path(os.getenv("TW_APEX_WORK_DIR") or "/home/runner/.cache/kikokon/apex")
ALLOWED_REPO_ROOTS = tuple(
    Path(p).resolve()
    for p in (os.getenv("TW_ALLOWED_REPO_ROOTS", "/home/runner/repos:/home/runner/projects").split(":"))
    if p
)
GIT_ENV = {**os.environ, "HOME": "/home/runner", "GIT_TERMINAL_PROMPT": "0"}

IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}\Z")
ALIAS_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,99}\Z")
# Verbindung ohne Wallet: host:port/service (z. B. lokale Oracle Free). Erlaubte Hosts legt der Worker selbst fest
# (TW_APEX_DB_HOSTS, kommagetrennt); Standard nur die lokale Maschine.
EZCONNECT_RE = re.compile(r"^(?://)?([A-Za-z0-9][A-Za-z0-9.\-]{0,62}):([0-9]{1,5})/([A-Za-z0-9][A-Za-z0-9_.\-]{0,62})\Z")
DEFAULT_DB_HOSTS = ("127.0.0.1", "localhost")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}\Z")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}\Z")
VERSION_RE = re.compile(r"^[A-Za-z0-9._+\- ]{1,50}\Z")
SOURCE_PART_RE = re.compile(r"^[A-Za-z0-9_.\-]+\Z")
WALLET_MAX_BYTES = 1024 * 1024
OUTPUT_MAX_CHARS = 20000
PING_TIMEOUT = int(os.getenv("TW_APEX_PING_TIMEOUT", "180"))
IMPORT_TIMEOUT = int(os.getenv("TW_APEX_IMPORT_TIMEOUT", "1200"))
VERSION_CACHE: Dict[str, Any] = {"at": 0.0, "value": ""}


class ApexInputError(ValueError):
    pass


# --------------------------------------------------------------------------- Werkzeuge

def sqlcl_installed() -> bool:
    return os.path.isfile(SQL_BIN) and os.access(SQL_BIN, os.X_OK)


def sqlcl_version() -> str:
    """SQLcl-Version für /status (zwischengespeichert, Java-Start ist langsam)."""
    if not sqlcl_installed():
        return ""
    if time.time() - VERSION_CACHE["at"] < 3600:
        return VERSION_CACHE["value"]
    try:
        res = subprocess.run([SQL_BIN, "-V"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        value = (res.stdout or res.stderr).strip().splitlines()[0][:80] if (res.stdout or res.stderr).strip() else ""
    except Exception:
        value = ""
    VERSION_CACHE.update(at=time.time(), value=value)
    return value


def status_fields() -> Dict[str, Any]:
    return {"sqlcl_installed": sqlcl_installed(), "sqlcl_version": sqlcl_version()}


# --------------------------------------------------------------------------- Eingaben

def _connection(body: Dict[str, Any]) -> Dict[str, Any]:
    conn = body.get("connection") or {}
    alias = str(conn.get("tns_alias") or "")
    user = str(conn.get("db_user") or "")
    password = str(conn.get("db_password") or "")
    ez = EZCONNECT_RE.match(alias)
    if not ez and not ALIAS_RE.match(alias):
        raise ApexInputError("TNS-Alias fehlt oder ist ungültig.")
    if not IDENT_RE.match(user):
        raise ApexInputError("DB-Benutzer fehlt oder ist ungültig.")
    if not password or any(c in password for c in '"\r\n\x00'):
        raise ApexInputError("DB-Passwort fehlt oder enthält nicht erlaubte Zeichen (\" oder Zeilenumbruch).")
    if ez:
        host, port, service = ez.group(1).lower(), int(ez.group(2)), ez.group(3)
        if not 0 < port < 65536:
            raise ApexInputError("Port der DB-Verbindung ist ungültig.")
        if host not in _db_hosts():
            raise ApexInputError("DB-Host ohne Wallet ist auf dem Worker nicht freigegeben (TW_APEX_DB_HOSTS).")
        return {"alias": f"//{host}:{port}/{service}", "user": user, "password": password, "wallet": b""}
    try:
        wallet = base64.b64decode(str(conn.get("wallet_zip_b64") or ""), validate=True)
    except Exception as exc:
        raise ApexInputError("Wallet ist nicht lesbar.") from exc
    if not wallet or len(wallet) > WALLET_MAX_BYTES:
        raise ApexInputError("Wallet fehlt oder ist zu groß.")
    return {"alias": alias, "user": user, "password": password, "wallet": wallet}


def _db_hosts() -> set:
    entries = [e.strip().lower() for e in os.getenv("TW_APEX_DB_HOSTS", "").split(",") if e.strip()]
    return set(entries) if entries else set(DEFAULT_DB_HOSTS)


def _ident(body: Dict[str, Any], key: str, required: bool = False) -> str:
    value = str(body.get(key) or "").strip()
    if not value and not required:
        return ""
    if not IDENT_RE.match(value):
        raise ApexInputError(f"{key} fehlt oder ist ungültig.")
    return value.upper()


def _app_id(body: Dict[str, Any]) -> int:
    try:
        value = int(body.get("app_id") or 0)
    except (TypeError, ValueError):
        value = 0
    if not 1 <= value <= 2_147_483_647:
        raise ApexInputError("App-ID fehlt oder ist ungültig.")
    return value


def _source_dir(body: Dict[str, Any]) -> str:
    value = str(body.get("source_dir") or "apex").strip().rstrip("/") or "apex"
    parts = PurePosixPath(value).parts
    if value.startswith("/") or "\\" in value or any(p in ("..", ".") or not SOURCE_PART_RE.match(p) for p in parts):
        raise ApexInputError("APEXlang-Ordner ungültig.")
    return value


def _repo(body: Dict[str, Any]) -> Path:
    raw = str(body.get("repo_path") or "")
    try:
        path = Path(raw).resolve()
    except Exception as exc:
        raise ApexInputError("repo_path ungültig.") from exc
    if not raw or not any(path == r or r in path.parents for r in ALLOWED_REPO_ROOTS) or not (path / ".git").exists():
        raise ApexInputError(f"repo_path ungültig oder nicht erlaubt: {raw}")
    return path


def _inside(base: Path, rel: str) -> Path:
    target = (base / rel).resolve()
    if target != base.resolve() and base.resolve() not in target.parents:
        raise ApexInputError("APEXlang-Ordner liegt außerhalb des Repos.")
    return target


# --------------------------------------------------------------------------- Ausführung

def _git(cwd: Path, args: List[str], timeout: int = 120) -> Tuple[int, str]:
    try:
        res = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=timeout, env=GIT_ENV, stdin=subprocess.DEVNULL)
        return res.returncode, (res.stdout + res.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, f"Timeout: git {' '.join(args[:2])}"


@contextmanager
def _workdir() -> Iterator[Path]:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(WORK_ROOT, 0o700)
    path = Path(tempfile.mkdtemp(prefix="job-", dir=str(WORK_ROOT)))
    os.chmod(path, 0o700)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def _worktree(repo: Path, ref: str, work: Path, branch: str = "", *, pr_number: int = 0) -> Iterator[Path]:
    """Losgelöster (oder neuer Branch-)Worktree auf `ref`, danach wieder entfernt."""
    code, out = _git(repo, ["fetch", "--prune", "origin"], timeout=120)
    if code != 0:
        raise ApexInputError(f"git fetch fehlgeschlagen: {_tail(out, 300)}")
    if pr_number and _git(repo, ["cat-file", "-e", f"{ref}^{{commit}}"])[0] != 0:
        code, out = _git(repo, ["fetch", "--no-tags", "origin", f"refs/pull/{pr_number}/head"])
        if code != 0:
            raise ApexInputError(f"Forgejo-Stand für PR #{pr_number} nicht abrufbar: {_tail(out, 300)}")
    wt = work / "repo"
    args = ["worktree", "add", "-b", branch, str(wt), ref] if branch else ["worktree", "add", "--detach", str(wt), ref]
    code, out = _git(repo, args, timeout=120)
    if code != 0:
        raise ApexInputError(f"Commit/Branch {ref} nicht gefunden: {_tail(out, 300)}")
    try:
        yield wt
    finally:
        _git(repo, ["worktree", "remove", "--force", str(wt)], timeout=60)
        _git(repo, ["worktree", "prune"], timeout=30)


def _scrub(text: str, secrets: List[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[-OUTPUT_MAX_CHARS:]


def _run_sql(script: str, work: Path, cwd: Path, timeout: int, secrets: List[str]) -> Tuple[int, str]:
    if not sqlcl_installed():
        return 127, "SQLcl ist auf dem Worker noch nicht installiert (scripts/install-worker-sqlcl.sh läuft mit dem nächsten Self-Update)."
    env = {**os.environ, "HOME": str(work), "SQLPATH": "", "ORACLE_PATH": ""}
    try:
        res = subprocess.run([SQL_BIN, "-S", "-nohistory", "/nolog"], input=script, cwd=str(cwd), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        return res.returncode, _scrub((res.stdout or "") + (res.stderr or ""), secrets)
    except subprocess.TimeoutExpired as exc:
        partial = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return 124, _scrub(partial + f"\nTimeout nach {timeout}s.", secrets)


def _connect_lines(conn: Dict[str, Any], work: Path) -> List[str]:
    lines = ["whenever sqlerror exit failure"]
    if conn["wallet"]:
        wallet = work / "wallet.zip"
        wallet.write_bytes(conn["wallet"])
        os.chmod(wallet, 0o600)
        lines.append(f"set cloudconfig {wallet}")
    lines.append(f'connect {conn["user"]}/"{conn["password"]}"@{conn["alias"]}')
    return lines


def _marker(output: str, name: str) -> str:
    match = re.search(rf"{name}=([^\r\n]*)", output)
    return match.group(1).strip() if match else ""


def _fail(message: str, output: str = "", status: int = 200) -> Tuple[int, Dict[str, Any]]:
    return status, {"supported": True, "success": False, "message": message, "output": output}


# --------------------------------------------------------------------------- Routen

def apex_ping(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        conn = _connection(body)
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    with _workdir() as work:
        script = "\n".join(_connect_lines(conn, work) + [
            "set heading off feedback off pagesize 0 linesize 400",
            "select 'TW_DB_VERSION=' || version_full from product_component_version where rownum = 1;",
            "select 'TW_APEX_VERSION=' || version_no from apex_release;",
            "exit",
        ]) + "\n"
        code, out = _run_sql(script, work, work, PING_TIMEOUT, [conn["password"]])
    db_version, apex_version = _marker(out, "TW_DB_VERSION"), _marker(out, "TW_APEX_VERSION")
    if code != 0 or not db_version:
        return _fail("Verbindung fehlgeschlagen.", out)
    return 200, {"supported": True, "success": True, "message": f"Verbunden: DB {db_version}, APEX {apex_version or '?'}",
                 "db_version": db_version, "apex_version": apex_version, "output": out}


def apex_validate(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """`apex validate` ohne Datenbank – am Commit (`commit`) oder direkt in einem Worktree-Pfad (`cwd`)."""
    try:
        source = _source_dir(body)
        cwd_raw = str(body.get("cwd") or "")
        if cwd_raw:
            base = _repo({"repo_path": cwd_raw}) if (Path(cwd_raw) / ".git").exists() else None
            if base is None:
                raise ApexInputError("cwd ungültig.")
            return _validate_in(base, source)
        repo, commit = _repo(body), str(body.get("commit") or "")
        if not COMMIT_RE.match(commit):
            raise ApexInputError("Commit fehlt oder ist ungültig.")
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    with _workdir() as work:
        try:
            with _worktree(repo, commit, work) as wt:
                return _validate_in(wt, source)
        except ApexInputError as exc:
            return _fail(str(exc))


def _validate_in(base: Path, source: str) -> Tuple[int, Dict[str, Any]]:
    target = _inside(base, source)
    if not target.is_dir():
        return _fail(f"APEXlang-Ordner {source} fehlt im Repo.")
    with _workdir() as work:
        code, out = _run_sql(f"apex validate -input {target}\nexit\n", work, base, PING_TIMEOUT, [])
    ok = code == 0 and not re.search(r"\b(error|fehler)\b", out, re.IGNORECASE)
    return 200, {"supported": True, "success": ok, "message": "APEXlang gültig." if ok else "apex validate meldet Fehler.", "output": out}


def apex_import(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    return _import_application(body)


def _import_application(body: Dict[str, Any], preview_owner: str = "") -> Tuple[int, Dict[str, Any]]:
    """Spielt den APEXlang-Ordner eines Commits als ganze App ein; optional App-Version setzen und zurücklesen."""
    try:
        conn = _connection(body)
        repo, commit, source, app_id = _repo(body), str(body.get("commit") or ""), _source_dir(body), _app_id(body)
        workspace, schema = _ident(body, "workspace"), _ident(body, "parsing_schema")
        version = str(body.get("version") or "").strip()
        if not COMMIT_RE.match(commit):
            raise ApexInputError("Commit fehlt oder ist ungültig.")
        if version and not VERSION_RE.match(version):
            raise ApexInputError("Version ungültig.")
        options = _build_option_lines(app_id, workspace, body, pr_preview=bool(preview_owner))
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    preview_alias = f"{preview_owner}-{commit.upper()}" if preview_owner else ""
    with _workdir() as work:
        try:
            with _worktree(repo, commit, work, pr_number=body["pr_number"] if preview_alias else 0) as wt:
                target = _inside(wt, source)
                if not target.is_dir():
                    return _fail(f"APEXlang-Ordner {source} fehlt im Commit {commit[:12]}.")
                if preview_alias:
                    status, validation = _validate_in(wt, source)
                    if not validation["success"]:
                        return status, validation
                lines = _connect_lines(conn, work) + ["set serveroutput on"]
                if preview_alias:
                    lines += _preview_guard(app_id, workspace, preview_owner) + ["end;", "/"]
                lines.append("begin")
                if workspace:
                    lines.append(f"  apex_application_install.set_workspace('{workspace}');")
                lines.append(f"  apex_application_install.set_application_id({app_id});")
                if schema:
                    lines.append(f"  apex_application_install.set_schema('{schema}');")
                if preview_alias:
                    lines.append("  apex_application_install.generate_offset;")
                    lines.append("  apex_application_install.set_auto_install_sup_obj(false);")
                # Workspace/Schema der Stage ausdrücklich mitgeben: deployments/default.json im Repo nennt nur die
                # Test-Umgebung (z. B. TW_TEST); auf PROD muss derselbe Commit in TW_PROD landen.
                flags = f" -workspace {workspace}" if workspace else ""
                flags += f" -schema {schema}" if schema else ""
                flags += f" -alias {preview_alias}" if preview_alias else ""
                lines += ["end;", "/", f"apex import -input {target} -id {app_id}{flags}"]
                if preview_alias:
                    lines += _preview_guard(app_id, workspace, preview_owner)
                    lines += [f"  if installed_alias is null or installed_alias <> '{preview_alias}' then",
                              "    raise_application_error(-20002, 'Vorschau-Commit fehlt nach Import');",
                              "  end if;",
                              "end;", "/"]
                lines += options
                if preview_alias or options:
                    lines.append("prompt TW_APEX_IMPORT_DONE")
                lines += _version_lines(app_id, workspace, version)
                lines.append("exit")
                code, out = _run_sql("\n".join(lines) + "\n", work, wt, IMPORT_TIMEOUT, [conn["password"]])
        except ApexInputError as exc:
            return _fail(str(exc))
    readback = _marker(out, "TW_APP_VERSION")
    if code != 0:
        return _fail(f"Import fehlgeschlagen (Exit {code}).", out)
    if (preview_alias or options) and "TW_APEX_IMPORT_DONE" not in out.splitlines():
        return _fail("APEX-Import oder Build Options konnten nicht bestätigt werden.", out)
    payload = {"supported": True, "success": True, "commit": commit, "app_id": app_id, "app_version": readback,
               "version_set_error": _marker(out, "TW_VERSION_SET_FAILED"), "output": out}
    payload["message"] = f"App {app_id} aus {commit[:12]} eingespielt" + (f", Version {readback}" if readback else "") + "."
    return 200, payload


def _build_option_lines(app_id: int, workspace: str, body: Dict[str, Any], *, pr_preview: bool = False) -> List[str]:
    mode = body.get("dummy_mode")
    if mode is None:
        return []
    numbers = body.get("dummy_task_numbers", [])
    if mode not in ("all", "off", "list") or not isinstance(numbers, list) or any(
        type(n) is not int or not 1 <= n <= 2_147_483_647 for n in numbers
    ):
        raise ApexInputError("Ungültiger Klick-Dummy-Modus oder ungültige Task-Nummern.")
    if not workspace:
        raise ApexInputError("Build Options benötigen einen APEX-Workspace.")
    # TW-305 kennzeichnet Dummies über Namen oder Static ID. Andere Optionen behalten ihren Importstatus.
    markers = "option_names, '(dummy|tw[-_ ]?story|story[ -]+tw[-_ ]?[0-9])'"
    story = (
        "regexp_substr(option_names, '(^|[^a-z0-9])(tw[-_ ]?(story[-_ ]?)?|dummy[-_ ]?)([0-9]+)([^0-9]|$)',"
        " 1, 1, 'i', 4)"
    )
    condition = "true" if mode == "all" else "false"
    if mode == "list" and numbers:
        # Oracle begrenzt IN-Listen; die Werte sind positive Ganzzahlen aus der Stage-Konfiguration.
        unique = sorted(set(numbers))
        condition = " or ".join(
            "opt.story_number in (" + ", ".join(f"'{n}'" for n in unique[i:i + 1000]) + ")"
            for i in range(0, len(unique), 1000)
        )
    preview_status = "INCLUDE" if pr_preview or mode == "all" else "EXCLUDE"
    return [
        "begin",
        f"  apex_util.set_workspace(p_workspace => '{workspace}');",
        "  for opt in (",
        f"    select build_option_id, {story} story_number, is_preview",
        "    from (select build_option_id, lower(static_id || ' ' || build_option_name) option_names,",
        "          case when lower(static_id) = 'tw_preview' or lower(build_option_name) = 'tw_preview'",
        "               then 1 else 0 end is_preview",
        "          from (select build_option_id, build_option_name,",
        "                       coalesce(json_value(meta, '$.BUILD_OPTION_STATIC_ID'), json_value(meta, '$.STATIC_ID')) static_id",
        "          from (select b.build_option_id, b.build_option_name, json_object(b.* returning clob) meta",
        f"                from apex_application_build_options b where b.application_id = {app_id})))",
        f"    where is_preview = 1 or regexp_like({markers})",
        "  ) loop",
        f"    apex_application_admin.set_build_option_status(p_application_id => {app_id}, p_id => opt.build_option_id,",
        f"      p_build_status => case when opt.is_preview = 1 then '{preview_status}'",
        f"                            when {condition} then 'INCLUDE' else 'EXCLUDE' end);",
        "  end loop;",
        "  commit;",
        "end;",
        "/",
    ]


def _preview_guard(app_id: int, workspace: str, owner: str) -> List[str]:
    prefix = f"{owner}-"
    return [
        "declare",
        "  matching_apps number;",
        "  occupied_apps number;",
        "  installed_alias varchar2(255);",
        "begin",
        f"  apex_util.set_workspace(p_workspace => '{workspace}');",
        f"  select count(*), count(case when substr(upper(alias), 1, {len(prefix)}) = '{prefix}'",
        f"                              and upper(workspace) = '{workspace}' then 1 end), max(upper(alias))",
        f"    into occupied_apps, matching_apps, installed_alias from apex_applications where application_id = {app_id};",
        "  if occupied_apps <> matching_apps then",
        "    raise_application_error(-20001, 'App-ID bereits durch eine andere Anwendung belegt');",
        "  end if;",
    ]


def _preview_action(body: Dict[str, Any], delete: bool = False) -> Tuple[int, Dict[str, Any]]:
    try:
        app_id = _app_id(body)
        key = str(body.get("preview_key") or "")
        workspace = _ident(body, "workspace", required=True)
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            raise ApexInputError("Ungültige Vorschau-Kennung.")
        if not delete:
            number = body.get("pr_number")
            if (not re.fullmatch(r"[0-9a-f]{40}", str(body.get("commit") or "")) or body.get("dummy_mode") is None
                    or type(number) is not int or number < 1):
                raise ApexInputError("Vorschau benötigt PR-Nummer, vollständigen Commit und Klick-Dummy-Modus.")
        conn = _connection(body)
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    owner = "TWPR-" + key.upper()
    WORK_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (WORK_ROOT / f"preview-{app_id}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _fail("Diese APEX-Vorschau wird bereits bearbeitet.", status=409)
        if not delete:
            return _import_application(body, owner)
        with _workdir() as work:
            lines = _connect_lines(conn, work) + _preview_guard(app_id, workspace, owner) + [
                f"  if matching_apps = 1 then apex_instance_admin.remove_application({app_id}); end if;",
                "  commit;",
                "end;", "/", "prompt TW_PREVIEW_DELETED", "exit",
            ]
            code, out = _run_sql("\n".join(lines) + "\n", work, work, PING_TIMEOUT, [conn["password"]])
    if code != 0 or "TW_PREVIEW_DELETED" not in out.splitlines():
        return _fail("Löschen der APEX-Vorschau konnte nicht bestätigt werden.", out)
    return 200, {"success": True, "message": f"Vorschau-App {app_id} entfernt."}


def _version_lines(app_id: int, workspace: str, version: str) -> List[str]:
    """Version setzen (falls übergeben) und immer aus APEX_APPLICATIONS zurücklesen."""
    lines = ["set heading off feedback off pagesize 0 linesize 400", "whenever sqlerror continue"]
    if workspace:
        lines += ["begin", f"  apex_util.set_workspace(p_workspace => '{workspace}');", "end;", "/"]
    if version:
        escaped = version.replace("'", "''")
        lines += [
            "begin",
            f"  apex_application_admin.set_application_version(p_application_id => {app_id}, p_version => '{escaped}');",
            "  commit;",
            "exception when others then",
            "  dbms_output.put_line('TW_VERSION_SET_FAILED=' || substr(sqlerrm, 1, 300));",
            "end;",
            "/",
        ]
    lines.append(f"select 'TW_APP_VERSION=' || version from apex_applications where application_id = {app_id};")
    return lines


def apex_export(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Exportiert die App als APEXlang in einen neuen Branch (ab origin/<base>), committet und pusht ihn."""
    try:
        conn = _connection(body)
        repo, source, app_id = _repo(body), _source_dir(body), _app_id(body)
        branch, base = str(body.get("branch") or ""), str(body.get("base") or "main")
        workspace = _ident(body, "workspace")
        message = str(body.get("commit_message") or f"APEX-Export App {app_id}")[:200]
        for name in (branch, base):
            if not BRANCH_RE.match(name) or ".." in name:
                raise ApexInputError("Branch ungültig.")
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    with _workdir() as work:
        try:
            with _worktree(repo, f"origin/{base}", work, branch=branch) as wt:
                out_dir = work / "export"
                out_dir.mkdir()
                lines = _connect_lines(conn, work)
                if workspace:
                    lines += ["begin", f"  apex_util.set_workspace(p_workspace => '{workspace}');", "end;", "/"]
                lines += [f"apex export -applicationid {app_id} -exptype APEXLANG -dir {out_dir}", "exit"]
                code, out = _run_sql("\n".join(lines) + "\n", work, work, IMPORT_TIMEOUT, [conn["password"]])
                exported = _export_root(out_dir)
                if code != 0 or exported is None:
                    _git(repo, ["branch", "-D", branch], timeout=30)
                    return _fail(f"Export fehlgeschlagen (Exit {code}).", out)
                target = _inside(wt, source)
                shutil.rmtree(target, ignore_errors=True)
                shutil.copytree(exported, target)
                _git(wt, ["add", "-A", "--", source])
                code_diff, _ = _git(wt, ["diff", "--cached", "--quiet"])
                if code_diff == 0:
                    _git(repo, ["branch", "-D", branch], timeout=30)
                    return 200, {"supported": True, "success": True, "changed": False,
                                 "message": "Der Stand in der Datenbank entspricht schon dem Repo.", "output": out}
                code_c, out_c = _git(wt, ["-c", "user.name=KIKokon", "-c", "user.email=kikokon@localhost",
                                          "commit", "-m", message])
                if code_c != 0:
                    return _fail(f"Commit fehlgeschlagen: {_tail(out_c, 300)}", out)
                _, sha = _git(wt, ["rev-parse", "HEAD"])
                code_p, out_p = _git(wt, ["push", "-u", "origin", branch], timeout=180)
                if code_p != 0:
                    return _fail(f"Push fehlgeschlagen: {_tail(out_p, 300)}", out)
                _, files = _git(wt, ["diff", "--name-only", "HEAD~1", "HEAD"])
        except ApexInputError as exc:
            return _fail(str(exc))
    return 200, {"supported": True, "success": True, "changed": True, "branch": branch, "commit": sha.strip(),
                 "files": files.splitlines()[:500], "message": f"Export nach {branch} gepusht.", "output": out}


# --------------------------------------------------------------------------- DB-Skripte

SCRIPT_RE = re.compile(r"^[0-9]{2,4}_[A-Za-z0-9_.\-]{1,120}\.sql\Z")
TRACK_TABLE = "TW_SCHEMA_SCRIPTS"
DB_SCRIPT_MAX_BYTES = 2 * 1024 * 1024


def _db_scripts(base: Path, rel_dir: str) -> List[Path]:
    """Nummerierte Skripte im Ordner (nur db/NN_name.sql, aufsteigend; andere Dateien zählen nicht)."""
    folder = _inside(base, rel_dir)
    if not folder.is_dir():
        return []
    scripts = sorted((p for p in folder.iterdir() if p.is_file() and SCRIPT_RE.match(p.name)), key=lambda p: p.name)
    for script in scripts:
        if script.stat().st_size > DB_SCRIPT_MAX_BYTES:
            raise ApexInputError(f"{script.name} ist zu groß (höchstens 2 MB).")
    return scripts


def _checksum(path: Path) -> str:
    """SHA-256 ohne Unterschied zwischen CRLF und LF (Windows-Editoren sollen kein „geändert“ auslösen)."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _schema_lines(conn: Dict[str, Any], work: Path, schema: str) -> List[str]:
    return _connect_lines(conn, work) + [f"alter session set current_schema = {schema};"]


def _applied_scripts(conn: Dict[str, Any], work: Path, schema: str) -> Tuple[int, str, Dict[str, str]]:
    """Legt die Vermerk-Tabelle im Zielschema an (falls nötig) und liest die eingespielten Skripte."""
    lines = _schema_lines(conn, work, schema) + [
        "set serveroutput on heading off feedback off pagesize 0 linesize 400",
        "declare",
        "  l_count number;",
        "begin",
        f"  select count(*) into l_count from all_tables where owner = '{schema}' and table_name = '{TRACK_TABLE}';",
        "  if l_count = 0 then",
        f"    execute immediate 'create table {schema}.{TRACK_TABLE} (script_name varchar2(200) primary key, "
        "checksum varchar2(64) not null, commit_sha varchar2(64), applied_at timestamp default systimestamp not null, "
        "applied_by varchar2(128) default user not null)';",
        "  end if;",
        "end;",
        "/",
        f"select 'TW_APPLIED=' || script_name || ':' || checksum from {schema}.{TRACK_TABLE} order by script_name;",
        "exit",
    ]
    code, out = _run_sql("\n".join(lines) + "\n", work, work, PING_TIMEOUT, [conn["password"]])
    applied = {}
    for match in re.finditer(r"TW_APPLIED=([^:\r\n]+):([0-9a-f]{64})", out):
        applied[match.group(1).strip()] = match.group(2)
    return code, out, applied


def apex_dbscripts(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Spielt neue Skripte db/NN_*.sql eines Commits im Parsing-Schema ein – je Skript ein eigener SQLcl-Lauf.

    Eingespielte Skripte stehen mit Prüfsumme in TW_SCHEMA_SCRIPTS im Zielschema. Wurde ein schon
    eingespieltes Skript nachträglich geändert, bricht der Auftrag ab (Änderungen gehören in ein neues Skript).
    Beim ersten Fehler hält er an; das fehlerhafte Skript wird nicht vermerkt.
    """
    try:
        conn = _connection(body)
        repo, commit = _repo(body), str(body.get("commit") or "")
        schema = _ident(body, "parsing_schema", required=True)
        db_dir = _source_dir({"source_dir": body.get("db_dir") or "db"})
        if not COMMIT_RE.match(commit):
            raise ApexInputError("Commit fehlt oder ist ungültig.")
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    applied_now: List[str] = []
    outputs: List[str] = []
    with _workdir() as work:
        try:
            with _worktree(repo, commit, work) as wt:
                scripts = _db_scripts(wt, db_dir)
                if not scripts:
                    return 200, {"supported": True, "success": True, "applied": [], "skipped": [],
                                 "message": f"Keine DB-Skripte im Ordner {db_dir}.", "output": ""}
                code, out, applied = _applied_scripts(conn, work, schema)
                outputs.append(out)
                if code != 0:
                    return _fail(f"Vermerk-Tabelle {schema}.{TRACK_TABLE} nicht lesbar (Exit {code}).", out)
                changed = [s.name for s in scripts if s.name in applied and applied[s.name] != _checksum(s)]
                if changed:
                    return _fail(
                        "Bereits eingespielte Skripte wurden geändert: " + ", ".join(changed)
                        + ". Änderungen bitte als neues, höher nummeriertes Skript ablegen.", out)
                pending = [s for s in scripts if s.name not in applied]
                for script in pending:
                    lines = _schema_lines(conn, work, schema) + [
                        f"@{script}",
                        "whenever sqlerror exit failure",
                        f"insert into {schema}.{TRACK_TABLE} (script_name, checksum, commit_sha) "
                        f"values ('{script.name}', '{_checksum(script)}', '{commit.lower()}');",
                        "commit;",
                        "exit",
                    ]
                    code, out = _run_sql("\n".join(lines) + "\n", work, wt, IMPORT_TIMEOUT, [conn["password"]])
                    outputs.append(f"--- {script.name} ---\n{out}")
                    if code != 0:
                        return 200, {"supported": True, "success": False, "applied": applied_now, "failed": script.name,
                                     "message": f"{script.name} fehlgeschlagen (Exit {code}); eingespielt davor: "
                                                + (", ".join(applied_now) or "nichts") + ".",
                                     "output": "\n".join(outputs)[-OUTPUT_MAX_CHARS:]}
                    applied_now.append(script.name)
                skipped = [s.name for s in scripts if s.name in applied]
        except ApexInputError as exc:
            return _fail(str(exc), "\n".join(outputs)[-OUTPUT_MAX_CHARS:])
    message = (f"Eingespielt: {', '.join(applied_now)}." if applied_now else "Alle DB-Skripte waren schon eingespielt.")
    return 200, {"supported": True, "success": True, "applied": applied_now, "skipped": skipped,
                 "message": message, "output": "\n".join(outputs)[-OUTPUT_MAX_CHARS:]}


def _export_root(out_dir: Path) -> Optional[Path]:
    """Der Ordner mit dem APEXlang-Export (SQLcl legt ggf. einen Unterordner je App an)."""
    entries = [p for p in out_dir.iterdir()] if out_dir.is_dir() else []
    if not entries:
        return None
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return out_dir


# --------------------------------------------------------------------------- Schema vorbereiten (TW-197)

SCHEMA_PRIVILEGES = ("create session", "create table", "create view", "create sequence", "create procedure",
                     "create trigger", "create type", "create synonym", "create job")


def apex_prepare_schema(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Als DB-Benutzer der Stage (Cloud: ADMIN, lokal z. B. SYSTEM): Schema anlegen falls nötig, Quota auf dem
    Standard-Tablespace der DB (Cloud: DATA, Oracle Free: USERS), Grundrechte und Zuordnung zum APEX-Workspace
    (sonst parst die App im Workspace-Standardschema WKSP_<NAME>)."""
    try:
        conn = _connection(body)
        workspace, schema = _ident(body, "workspace", required=True), _ident(body, "parsing_schema", required=True)
    except ApexInputError as exc:
        return _fail(str(exc), status=400)
    grants = ", ".join(SCHEMA_PRIVILEGES)
    with _workdir() as work:
        lines = _connect_lines(conn, work) + [
            "set serveroutput on size unlimited",
            "declare",
            "    l_n pls_integer;",
            "    l_ts varchar2(128);",
            "begin",
            "    select property_value into l_ts from database_properties",
            "     where property_name = 'DEFAULT_PERMANENT_TABLESPACE';",
            "    l_ts := dbms_assert.simple_sql_name(l_ts);",
            f"    select count(*) into l_n from dba_users where username = '{schema}';",
            "    if l_n = 0 then",
            f"        execute immediate 'create user {schema} no authentication default tablespace ' || l_ts;",
            f"        dbms_output.put_line('TW_STEP=Schema {schema} angelegt');",
            "    end if;",
            f"    execute immediate 'alter user {schema} quota unlimited on ' || l_ts;",
            "    dbms_output.put_line('TW_STEP=Quota unlimited auf ' || l_ts);",
            f"    execute immediate 'grant {grants} to {schema}';",
            "    dbms_output.put_line('TW_STEP=Grundrechte vergeben');",
            "    select count(*) into l_n from apex_workspace_schemas",
            f"     where workspace_name = '{workspace}' and schema = '{schema}';",
            "    if l_n = 0 then",
            f"        apex_instance_admin.add_schema(p_workspace => '{workspace}', p_schema => '{schema}');",
            f"        dbms_output.put_line('TW_STEP=Schema {schema} dem Workspace {workspace} zugeordnet');",
            "    else",
            f"        dbms_output.put_line('TW_STEP=Schema {schema} war dem Workspace {workspace} schon zugeordnet');",
            "    end if;",
            "    commit;",
            "end;",
            "/",
            "exit",
        ]
        code, out = _run_sql("\n".join(lines) + "\n", work, work, PING_TIMEOUT, [conn["password"]])
    steps = re.findall(r"TW_STEP=([^\r\n]+)", out)
    if code != 0:
        return _fail(f"Schema vorbereiten fehlgeschlagen (Exit {code}).", out)
    return 200, {"supported": True, "success": True, "steps": steps,
                 "message": "Schema vorbereitet: " + "; ".join(steps) + ".", "output": out}


def _load_smoke():
    try:
        import imac_worker_apex_smoke as module  # installiert neben diesem Modul
        return module
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "imac_worker_apex_smoke", str(Path(__file__).resolve().parent / "imac_worker_apex_smoke.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module


def apex_smoke(body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    return _load_smoke().run_smoke(body)


HANDLERS = {
    "/apex/ping": apex_ping,
    "/apex/validate": apex_validate,
    "/apex/import": apex_import,
    "/apex/preview/import": _preview_action,
    "/apex/preview/delete": lambda body: _preview_action(body, delete=True),
    "/apex/export": apex_export,
    "/apex/dbscripts": apex_dbscripts,
    "/apex/prepare-schema": apex_prepare_schema,
    "/apex/smoke": apex_smoke,
}
