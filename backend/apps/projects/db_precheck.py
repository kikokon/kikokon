"""TW-207: Verbindliche DB-Vorprüfung vor Flyway und Auslesen der erreichten Schema-Version.

Die Prüfung läuft als Einmal-Container (SQLcl, Oracle JDBC Thin) im internen Testnetz der Stage und meldet
sich mit dem Migrationsbenutzer über die konfigurierte JDBC-URL an – als Thin-URL //host:port/service oder
(TW-269, ATP) als TNS-Alias mit dem Wallet der Stage, read-only eingebunden unter TNS_ADMIN=/opt/tw-wallet. Das SQL-Skript – samt Passwort – geht nur
über stdin in den Container, nie über die Kommandozeile. Das Skript liest ausschließlich: es ändert keine
Berechtigungen und führt keine Migration aus (einzige Sitzungsänderung: CURRENT_SCHEMA, wie es Flyway selbst tut).

Ergebnisse erscheinen als Zeilen `TW|<SCHLÜSSEL>|<WERT>`; `evaluate()` vergleicht sie mit den Sollwerten der Stage
und liefert je Prüfpunkt einen bereinigten Befund.
"""
import re
from typing import Any, Dict, List, Tuple

from . import container_fields

# Rechte, die Flyway für Tabellen, Indizes, Sequenzen, Views und PL/SQL im eigenen Schema braucht
OWNER_PRIVILEGES = ["CREATE SESSION", "CREATE TABLE", "CREATE SEQUENCE", "CREATE VIEW", "CREATE PROCEDURE"]
# Migrationsbenutzer ≠ Schema-Eigentümer: Objekte und Historientabelle im fremden Schema anlegen und pflegen
PROXY_PRIVILEGES = [
    "CREATE SESSION", "CREATE ANY TABLE", "ALTER ANY TABLE", "CREATE ANY INDEX", "CREATE ANY SEQUENCE",
    "CREATE ANY VIEW", "CREATE ANY PROCEDURE", "SELECT ANY TABLE", "INSERT ANY TABLE", "UPDATE ANY TABLE",
    "DELETE ANY TABLE", "LOCK ANY TABLE",
]
HISTORY_TABLE = "flyway_schema_history"
CHECK_LABELS = {
    "settings": "Sollwerte", "lock": "Migrationssperre", "connect": "Anmeldung", "service": "Datenbank/Service", "user": "Migrationsbenutzer",
    "schema": "Schema vorhanden", "current_schema": "Effektives Schema", "privileges": "Berechtigungen", "quota": "Quota",
}
_LINE = re.compile(r"^TW\|([A-Z_]+)\|(.*)$")
_ORA = re.compile(r"\b(ORA|TNS|SP2|IO)-\d{4,5}\b[^\n]{0,160}")


class SettingsMissing(ValueError):
    """Sollwerte fehlen – Abbruch vor jedem Datenbankkontakt."""


def expected_values(config) -> Dict[str, Any]:
    """Sollwerte aus der Stage-Konfiguration; wirft SettingsMissing mit allen fehlenden Punkten."""
    from .container import WALLET_MOUNT, validate_db_image

    missing = []
    service = container_fields.jdbc_service(config.db_jdbc_url)
    alias = container_fields.jdbc_tns_alias(config.db_jdbc_url)
    if not config.db_jdbc_url:
        missing.append("JDBC-URL")
    elif not service and not alias:
        missing.append("JDBC-URL //host:port/service oder TNS-Alias mit Wallet")
    elif alias:
        if not config.db_wallet_enc:
            missing.append(f"Wallet zum TNS-Alias {alias}")
        admin = container_fields.jdbc_tns_admin(config.db_jdbc_url)
        if admin and admin.rstrip("/") != WALLET_MOUNT:
            missing.append(f"TNS_ADMIN={WALLET_MOUNT} in der JDBC-URL (dort bindet KIKokon das Wallet ein)")
    if not config.network:
        missing.append("internes Testnetz")
    if not config.db_migration_user:
        missing.append("Migrationsbenutzer")
    if not config.db_migration_password_enc:
        missing.append("Passwort des Migrationsbenutzers")
    if config.db_migration_user and config.db_user and config.db_migration_user.upper() == config.db_user.upper():
        missing.append("eigener Migrationsbenutzer (≠ Laufzeitbenutzer)")
    if not config.db_expected_service:
        missing.append("erwarteter DB-Service")
    if not config.db_schema:
        missing.append("erwartetes Schema")
    if not config.db_tool_image:
        missing.append("DB-Prüfwerkzeug (SQLcl-Image)")
    if missing:
        raise SettingsMissing("Für die DB-Vorprüfung fehlt: " + ", ".join(missing) + ".")
    try:
        validate_db_image(config.db_tool_image)
    except ValueError as exc:
        raise SettingsMissing(str(exc)) from exc
    host, port = container_fields.parse_jdbc(config.db_jdbc_url)
    user, schema = config.db_migration_user.upper(), config.db_schema.upper()
    privileges = list(config.db_required_privileges or []) or (OWNER_PRIVILEGES if user == schema else PROXY_PRIVILEGES)
    via = f"TNS-Alias {alias} (Wallet)" if alias else f"//{host}:{port}/{service}"
    return {"host": host, "port": port, "url_service": service, "tns_alias": alias, "via": via,
            "service": config.db_expected_service, "user": user, "schema": schema, "privileges": privileges}


def lock_target(expected: Dict[str, Any]) -> str:
    if expected.get("tns_alias"):
        return f"tns:{expected['tns_alias']}/{expected['service']}/{expected['schema']}".lower()
    return f"{expected['host']}:{expected['port']}/{expected['url_service']}/{expected['schema']}".lower()


def _connect_target(expected: Dict[str, Any]) -> str:
    """SQLcl-Verbindungsziel: TNS-Alias (aufgelöst über TNS_ADMIN im Prüfcontainer) oder EZConnect //host:port/service."""
    if expected.get("tns_alias"):
        return expected["tns_alias"]
    return f"//{expected['host']}:{expected['port']}/{expected['url_service']}"


def _header(expected: Dict[str, Any], password: str) -> str:
    if any(c in password for c in '"\r\n\x00'):
        raise ValueError('Das Passwort des Migrationsbenutzers darf keine " oder Zeilenumbrüche enthalten.')
    return "\n".join([
        "WHENEVER OSERROR EXIT 4",
        "SET DEFINE OFF",
        "SET HEADING OFF",
        "SET FEEDBACK OFF",
        "SET PAGESIZE 0",
        "SET LINESIZE 400",
        "SET TRIMOUT ON",
        "SET VERIFY OFF",
        "SET ECHO OFF",
        "WHENEVER SQLERROR EXIT 3",
        f'CONNECT {expected["user"]}/"{password}"@{_connect_target(expected)}',
        "SELECT 'TW|CONNECTED|1' FROM dual;",
        "WHENEVER SQLERROR CONTINUE",
        "SET SERVEROUTPUT ON",
    ]) + "\n"


def precheck_script(expected: Dict[str, Any], password: str) -> str:
    """Nur lesende Prüfabfragen. Schema-/Benutzernamen sind validiert ([A-Z][A-Z0-9_]*)."""
    schema = expected["schema"]
    return _header(expected, password) + f"""SELECT 'TW|DB_NAME|' || SYS_CONTEXT('USERENV','DB_NAME') FROM dual;
SELECT 'TW|SERVICE|' || SYS_CONTEXT('USERENV','SERVICE_NAME') FROM dual;
SELECT 'TW|CON_NAME|' || SYS_CONTEXT('USERENV','CON_NAME') FROM dual;
SELECT 'TW|SESSION_USER|' || SYS_CONTEXT('USERENV','SESSION_USER') FROM dual;
SELECT 'TW|SCHEMA_EXISTS|' || COUNT(*) FROM all_users WHERE username = '{schema}';
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM all_users WHERE username = '{schema}';
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER SESSION SET CURRENT_SCHEMA = {schema}';
  END IF;
END;
/
SELECT 'TW|CURRENT_SCHEMA|' || SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM dual;
SELECT 'TW|PRIV|' || privilege FROM session_privs;
DECLARE
  v_ts  VARCHAR2(128);
  v_max NUMBER := 0;
  v_unl NUMBER := 0;
BEGIN
  IF USER = '{schema}' THEN
    SELECT default_tablespace INTO v_ts FROM user_users;
    SELECT NVL(MAX(max_bytes), 0) INTO v_max FROM user_ts_quotas WHERE tablespace_name = v_ts;
  ELSE
    EXECUTE IMMEDIATE 'SELECT default_tablespace FROM dba_users WHERE username = :1' INTO v_ts USING '{schema}';
    EXECUTE IMMEDIATE 'SELECT NVL(MAX(max_bytes), 0) FROM dba_ts_quotas WHERE username = :1 AND tablespace_name = :2'
      INTO v_max USING '{schema}', v_ts;
    EXECUTE IMMEDIATE 'SELECT COUNT(*) FROM dba_sys_privs WHERE grantee = :1 AND privilege = ''UNLIMITED TABLESPACE'''
      INTO v_unl USING '{schema}';
    IF v_unl > 0 THEN v_max := -1; END IF;
  END IF;
  DBMS_OUTPUT.PUT_LINE('TW|QUOTA|' || v_ts || '|' || v_max);
EXCEPTION WHEN OTHERS THEN
  DBMS_OUTPUT.PUT_LINE('TW|QUOTA|?|ERR');
END;
/
EXIT 0
"""


def version_script(expected: Dict[str, Any], password: str) -> str:
    """Liest die zuletzt erfolgreich angewandte Version und einen fehlgeschlagenen Eintrag aus der Flyway-Historie."""
    table = f'{expected["schema"]}."{HISTORY_TABLE}"'
    return _header(expected, password) + f"""SELECT 'TW|SCHEMA_VERSION|' || version FROM (
  SELECT version FROM {table} WHERE success = 1 AND version IS NOT NULL ORDER BY installed_rank DESC
) WHERE ROWNUM = 1;
SELECT 'TW|FAILED_VERSION|' || version || '|' || description FROM (
  SELECT version, description FROM {table} WHERE success = 0 ORDER BY installed_rank DESC
) WHERE ROWNUM = 1;
EXIT 0
"""


def parse(output: str) -> Dict[str, Any]:
    facts: Dict[str, Any] = {"privileges": []}
    for raw in (output or "").splitlines():
        m = _LINE.match(raw.strip())
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key == "PRIV":
            facts["privileges"].append(value.upper())
        else:
            facts[key.lower()] = value
    return facts


def ora_errors(output: str) -> str:
    """Nur die Oracle-/SQLcl-Fehlerzeilen (bereinigte Diagnose ohne Skript-/Verbindungsdetails)."""
    seen: List[str] = []
    for m in _ORA.finditer(output or ""):
        line = m.group(0).strip()
        if line not in seen:
            seen.append(line)
    return "\n".join(seen[:5])


def _quota_ok(facts: Dict[str, Any], expected: Dict[str, Any]) -> Tuple[bool, str]:
    raw = str(facts.get("quota") or "")
    ts, _, max_bytes = raw.partition("|")
    if not raw or max_bytes == "ERR":
        return False, f"Quota des Schemas {expected['schema']} nicht prüfbar (als Fremdschema: Leserecht auf DBA_TS_QUOTAS/DBA_USERS nötig)."
    if facts.get("session_user", "").upper() == expected["schema"] and "UNLIMITED TABLESPACE" in facts["privileges"]:
        return True, f"UNLIMITED TABLESPACE ({ts})"
    try:
        value = int(float(max_bytes))
    except ValueError:
        return False, f"Quota unlesbar ({raw[:40]})."
    if value == -1:
        return True, f"unbegrenzt auf {ts}"
    if value > 0:
        return True, f"{value // (1024 * 1024)} MB auf {ts}"
    return False, f"Keine Quota für {expected['schema']} auf dem Standard-Tablespace {ts or '?'}."


def evaluate(output: str, code: int, expected: Dict[str, Any]) -> Dict[str, Any]:
    """Prüfpunkte gegen die Sollwerte. Rückgabe {ok, checks: [{check,label,ok,detail}], facts, failed}."""
    facts = parse(output)
    checks: List[Dict[str, Any]] = []

    def add(check: str, ok: bool, detail: str) -> None:
        checks.append({"check": check, "label": CHECK_LABELS[check], "ok": bool(ok), "detail": detail[:300]})

    if facts.get("connected") != "1":
        errors = ora_errors(output) or f"Rückgabecode {code}, keine Anmeldung bestätigt."
        add("connect", False, f"Anmeldung als {expected['user']} über {connect_label(expected)} fehlgeschlagen: {errors}")
    else:
        add("connect", True, f"angemeldet über {connect_label(expected)}")
        want = expected["service"].upper()
        seen = {str(facts.get(k) or "").upper() for k in ("service", "con_name", "db_name")} - {""}
        actual = f"Service {facts.get('service') or '–'}, PDB {facts.get('con_name') or '–'}, DB {facts.get('db_name') or '–'}"
        add("service", want in seen, actual if want in seen else f"Falsches Ziel: erwartet {expected['service']}, verbunden mit {actual}.")
        session_user = str(facts.get("session_user") or "").upper()
        add("user", session_user == expected["user"],
            session_user if session_user == expected["user"] else f"Angemeldet als {session_user or '–'}, erwartet {expected['user']}.")
        exists = facts.get("schema_exists") == "1"
        add("schema", exists, expected["schema"] if exists else f"Schema {expected['schema']} existiert nicht (oder ist nicht sichtbar).")
        current = str(facts.get("current_schema") or "").upper()
        add("current_schema", current == expected["schema"],
            current if current == expected["schema"] else f"Effektives Schema {current or '–'} ≠ erwartet {expected['schema']}.")
        missing = [p for p in expected["privileges"] if p not in facts["privileges"]]
        add("privileges", not missing, "alle vorhanden" if not missing else "Es fehlen: " + ", ".join(missing) + ".")
        ok, detail = _quota_ok(facts, expected)
        add("quota", ok, detail)
    failed = next((c for c in checks if not c["ok"]), None)
    clean_facts = {k: facts.get(k, "") for k in ("db_name", "service", "con_name", "session_user", "current_schema", "quota")}
    return {"ok": failed is None, "checks": checks, "facts": clean_facts, "failed": failed["check"] if failed else ""}


def connect_label(expected: Dict[str, Any]) -> str:
    return expected.get("via") or f"//{expected['host']}:{expected['port']}/{expected['url_service']}"


_VERSION_PATTERNS = (
    re.compile(r"now at version v?([0-9][0-9A-Za-z._]*)"),
    re.compile(r'Current version of schema [^:]*:\s*v?([0-9][0-9A-Za-z._]*)'),
    re.compile(r'"targetSchemaVersion"\s*:\s*"([0-9][0-9A-Za-z._]*)"'),
)


def version_from_flyway_output(output: str) -> str:
    """Erreichte Version aus der Flyway-Ausgabe (Text oder -outputType=json); "" wenn nicht erkennbar."""
    found = ""
    for pattern in _VERSION_PATTERNS:
        for m in pattern.finditer(output or ""):
            found = m.group(1).rstrip(".")
    return found[:50]
