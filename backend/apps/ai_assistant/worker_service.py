import os
import socket
import time
import uuid
from typing import Any, Callable, Dict, Optional
import requests

from apps.ai_assistant.check_tasks import is_check_task
from apps.ai_assistant.models import PromptLog
from apps.ai_assistant.services import check_ai_execution_guard
from apps.ai_assistant.skills_registry import build_augmented_system_prompt
from config.legacy_names import LEGACY_WORKER_ENV_ALIASES, canonical_profile_id, same_profile_id, worker_env


WORKER_PROTOCOL_VERSION = "1"
WORKER_PROTOCOL_HEADER = "X-KIKokon-Worker-Protocol"
WORKER_PROTOCOL_MISMATCH = "Worker und Backend haben unterschiedliche Stände"


def worker_protocol_error(status: dict) -> str:
    # Agenten vor dem Versionsheader sprechen das bisherige Protokoll 1.
    version = str(status.get("protocol_version") or "1")
    if version != WORKER_PROTOCOL_VERSION:
        return f"{WORKER_PROTOCOL_MISMATCH} (Worker-Protokoll {version}, Backend {WORKER_PROTOCOL_VERSION})."
    return ""


JOB_POLL_SECONDS = 5
# So lange darf der Agent während eines Laufs unerreichbar sein (Neustart, kurzer Netzausfall), bevor der Lauf als verloren gilt.
JOB_UNREACHABLE_GRACE_SECONDS = 300
# Reserve über das Zeitlimit der CLI hinaus: Der Agent beendet den Lauf selbst und meldet dann das Ergebnis.
JOB_RESULT_GRACE_SECONDS = 120
DEFAULT_IDLE_EXIT_SECONDS = 90

# Ausgang eines CLI-Laufs, wie er am Lauf gespeichert wird
OUTCOME_LABELS = {
    "OK": "OK",
    "TIMEOUT": "ZEITLIMIT",
    "HUNG": "HING",
    "ERROR": "FEHLER",
    "INTERRUPTED": "UNTERBROCHEN",
    "CANCELLED": "ABGEBROCHEN",
    "LOST": "UNTERBROCHEN",
}


MODELS_CACHE_SECONDS = 3600
SUPPORTED_CLI_ADAPTERS = ("agy", "claude", "gemini", "codex")
PURPOSE_LABELS = {
    "IMPLEMENTATION": "Umsetzung",
    "CODE_REVIEW": "Code-Review",
    "TROUBLESHOOT": "Fehleranalyse",
    "YAML_GEN": "YAML-Generierung",
    "ANALYSIS": "Überschneidungsanalyse",
    "CUSTOM": "Allgemein",
}


def cli_model_name(cli: Any) -> str:
    """Modellbezeichnung eines Worker-CLI-Laufs ohne eigene Modellangabe, z. B. ``worker-claude-cli``."""
    name = canonical_profile_id(cli) or "cli"
    return f"{name}-cli" if name.startswith("worker-") else f"worker-{name}-cli"


def profile_model_fields(profile: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Modell, Ausweichmodell und Denkaufwand eines Profils (nur gesetzte Felder).

    Leer heißt: Es gilt die Config-Datei der CLI auf dem Worker, wie vor der Modellwahl.
    """
    fields: Dict[str, str] = {}
    for key in ("model", "fallback_model", "reasoning_effort"):
        value = str((profile or {}).get(key) or "").strip()
        if value:
            fields[key] = value
    return fields


# TW-506: Gilt für alle Worker-Profile mit Schreibrechten. Ein kaputter Heredoc hat Zeilen eines README-Textes
# als Befehle ausgeführt; Dateiinhalte deshalb nie über die Shell erzeugen.
WORKER_SHELL_RULE = (
    "Shell-Regel (Schutzgeländer): Dateiinhalte immer mit dem Editier-/Schreibwerkzeug erzeugen, nie per Heredoc, "
    "`echo` oder `cat <<` in der Shell. Keine Befehle gegen fremde Container, Compose-Projekte, Datenbanken oder "
    "Dateien außerhalb des eigenen Task-Worktrees; gesperrte Befehle nicht umgehen, sondern im Bericht nennen. "
    # TW-514: Der Secret-Scan (gitleaks) prüft jeden Commit des PRs; ein Fund lässt sich danach nur durch
    # Umschreiben der Historie beheben.
    "Keine Zugangsdaten im Klartext, auch nicht in Tests; Testwerte zur Laufzeit zusammensetzen."
)
MAX_INCIDENTS = 50


def with_worker_shell_rule(prompt: str) -> str:
    return prompt if WORKER_SHELL_RULE in prompt else f"{prompt.rstrip()}\n\n{WORKER_SHELL_RULE}"


def _setting_lines(value: str) -> list:
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def command_guard_config() -> Dict[str, Any]:
    """Schutzgeländer-Konfiguration für den Worker-Agenten (SystemSettings, TW-506). Im Zweifel aktiv."""
    try:
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        return {
            "enabled": bool(cfg.worker_command_guard_enabled),
            "allowed_containers": _setting_lines(cfg.worker_command_guard_allowed_containers),
            "write_paths": _setting_lines(cfg.worker_command_guard_write_paths),
        }
    except Exception:
        return {"enabled": True, "allowed_containers": [], "write_paths": []}


def clean_incidents(raw) -> list:
    """Zwischenfälle aus der Worker-Antwort (nur wohlgeformte Einträge, gekürzt)."""
    incidents = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not item.get("kind"):
            continue
        incidents.append({
            key: (str(item.get(key) or "")[:2000] if key != "at" else item.get("at"))
            for key in ("kind", "rule", "reason", "tool", "command", "at")
        })
    return incidents[:MAX_INCIDENTS]


def incident_steps(incidents: list) -> list:
    """Lauf-Schritte für gesperrte Befehle. Format für den Folgetask „Zwischenfälle sichtbar machen“:
    type=WARNING, code=<kind>, incident={kind, rule, reason, tool, command, at}."""
    steps = []
    for incident in clean_incidents(incidents):
        detail = f"{incident['reason']}\nBefehl: {incident['command']}".strip()
        steps.append({
            "type": "WARNING", "code": incident["kind"],
            "title": "Zwischenfall: Befehl vom Schutzgeländer gesperrt", "detail": detail[:500],
            "incident": incident,
        })
    return steps


def idle_exit_seconds() -> int:
    """Leerlauf-Abbruch für hängende CLIs in Sekunden (SystemSettings, 0 = aus)."""
    try:
        from apps.system_settings.models import SystemSettings

        return max(0, min(3600, int(SystemSettings.get_solo().ai_cli_idle_exit_seconds)))
    except Exception:
        return DEFAULT_IDLE_EXIT_SECONDS


def outcome_from_error(error: str) -> str:
    """Ausgang eines Laufs über den alten /execute-Weg, der nur einen Fehlertext liefert."""
    text = (error or "").lower()
    if "zeitüberschreitung" in text or "zeitlimit" in text or "timed out" in text or "timeout" in text:
        return "ZEITLIMIT"
    return "FEHLER" if text else "OK"


def is_agent_reachable(status: Optional[Dict[str, Any]]) -> bool:
    """True, wenn der Worker-Agent (nicht nur der Host) erreichbar ist."""
    if not isinstance(status, dict):
        return False
    return bool(status.get("is_awake") and status.get("agent_reachable", True))


def get_worker_token() -> str:
    """Gemeinsames Bearer-Token für den Worker-Agenten (Settings oder Umgebung)."""
    try:
        from django.conf import settings

        configured = getattr(settings, "WORKER_TOKEN", None)
        if configured is not None:
            token = str(configured).strip()
            if token:
                return token
    except Exception:
        pass
    return worker_env("WORKER_TOKEN")


def worker_target_is_approved(base_url: str) -> bool:
    """Prüft die konkrete Worker-Adresse vor der Weitergabe von Zugangsdaten."""
    from apps.system_settings.credential_targets import allowed_target, approved_target, default_target
    from apps.system_settings.models import SystemSettings

    if not allowed_target("worker_host", base_url):
        return False
    if base_url == default_target("worker_host"):
        return True
    try:
        approvals = SystemSettings.objects.filter(pk=1).values_list("approved_credential_targets", flat=True).first() or {}
    except Exception:
        return False
    return approved_target("worker_host", base_url, approvals)


def worker_auth_headers(extra: Optional[Dict[str, str]] = None, *, base_url: str = "") -> Dict[str, str]:
    """Authorization-Header für Aufrufe an den Worker-Agenten (TW-392)."""
    headers: Dict[str, str] = {
        **(extra or {}),
        WORKER_PROTOCOL_HEADER: WORKER_PROTOCOL_VERSION,
    }
    token = get_worker_token()
    if token and worker_target_is_approved(base_url):
        headers["Authorization"] = f"Bearer {token}"
    return headers


CLI_WORKER_DISABLED_MESSAGE = "CLI-Worker ist im aktuellen Betriebsprofil deaktiviert."
WOL_DISABLED_MESSAGE = "Wake-on-LAN ist im aktuellen Betriebsprofil deaktiviert."


def is_cli_worker_enabled() -> bool:
    """True, wenn das aktive Betriebsprofil entfernte CLI-Worker zulässt (TW-424)."""
    from config.profiles import has_capability

    return has_capability("cli_worker_enabled")


def is_wol_enabled() -> bool:
    """True, wenn das aktive Betriebsprofil Wake-on-LAN zulässt (TW-424)."""
    from config.profiles import has_capability

    return has_capability("wol_enabled")


def _worker_setting(name: str, default: str = "") -> str:
    """Liest Worker-Konfiguration nach Vorrangregel: Umgebung > Settings/YAML > neutraler Standard.

    TW-493-Übergang: In der Umgebung wird auch der alte Name ``IMAC_WORKER_*`` gelesen.
    """
    env_val = worker_env(name) if name in LEGACY_WORKER_ENV_ALIASES else os.getenv(name, "").strip()
    if env_val:
        return env_val
    try:
        from django.conf import settings

        configured = getattr(settings, name, None)
        if configured is not None:
            text = str(configured).strip()
            if text:
                return text
    except Exception:
        pass
    return default


class WorkerService:
    """
    Steuert den entfernten Sandbox- & CLI-Worker (Host, MAC und Broadcast per Konfiguration):
    - Prüft Wach-/Schlafstatus (ACPI S3 Deep Sleep), CPU-Temperatur und Idle-Timer (15 Min.)
    - Weckt den Worker automatisch per Wake-on-LAN (Magic Packet an WORKER_MAC)
    - Versetzt den Worker gezielt in den S3 Deep Sleep (z. B. vom Smartphone aus)
    - Führt Claude Code CLI (`claude -p`) über das Claude Pro Abo sowie
      Google Gemini CLI (`gemini -p`) über das Google-Konto ohne API-Keys aus.
    """

    def __init__(self):
        self.cli_enabled = is_cli_worker_enabled()
        self.wol_enabled = is_wol_enabled()
        if self.cli_enabled:
            default_host = _worker_setting("WORKER_HOST", "")
            try:
                from apps.system_settings.models import SystemSettings
                configured_host = SystemSettings.objects.filter(pk=1).values_list("worker_host", flat=True).first()
                default_host = (configured_host or "").strip() or default_host
            except Exception:
                pass
            self.host = default_host
            self.port = int(_worker_setting("WORKER_PORT", "8099") or "8099")
            self.base_url = f"http://{self.host}:{self.port}" if self.host else ""
        else:
            self.host = ""
            self.port = int(_worker_setting("WORKER_PORT", "8099") or "8099")
            self.base_url = ""
        self.mac = _worker_setting("WORKER_MAC", "") if self.wol_enabled else ""
        self.broadcast_ip = _worker_setting("WORKER_BROADCAST", "") if self.wol_enabled else ""

    def auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        return worker_auth_headers(extra, base_url=self.base_url)

    @staticmethod
    def _profile_supports_purpose(profile: Dict[str, Any], purpose: str) -> bool:
        if not purpose or purpose == "CUSTOM" or purpose not in PURPOSE_LABELS:
            return True
        if "purposes" not in profile or profile.get("purposes") is None:
            return True
        return purpose in {str(item).strip().upper() for item in (profile.get("purposes") or [])}

    def resolve_cli_profile(self, cli: str, purpose: str = "CUSTOM") -> tuple[Optional[dict[str, Any]], str, Optional[str]]:
        """Resolve a configured profile id or legacy adapter name to an installed Worker adapter."""
        try:
            from apps.system_settings.models import SystemSettings

            cfg = SystemSettings.get_solo()
            profiles = cfg.ai_worker_profiles or []
            routes = cfg.ai_worker_routes or {}
        except Exception:
            profiles, routes = [], {}

        purpose_key = (purpose or "CUSTOM").strip().upper()
        requested = (cli or "default").strip().lower()
        # TW-493: alte Profil-IDs (imac-*) und neue (worker-*) meinen dasselbe Profil.
        profile = next((p for p in profiles if same_profile_id(p.get("id"), requested)), None)
        if requested in ("", "default"):
            profile_id = routes.get(purpose_key) or routes.get("CUSTOM")
            profile = next((p for p in profiles if same_profile_id(p.get("id"), profile_id)), None)
        elif profile is None:
            matches = [p for p in profiles if str(p.get("adapter", "")).lower() == requested]
            profile = next(
                (
                    p for p in matches
                    if p.get("kind") == "CLI" and p.get("enabled", False) and self._profile_supports_purpose(p, purpose_key)
                ),
                matches[0] if matches else None,
            )

        if profile:
            label = str(profile.get("name") or profile.get("id") or cli)
            if profile.get("kind") != "CLI":
                return profile, "", "Dieses Profil ist kein lokaler CLI-Worker."
            if not profile.get("enabled", False):
                return profile, "", f"Worker-Profil „{label}“ ist deaktiviert."
            adapter = str(profile.get("adapter", "")).lower()
            if adapter not in SUPPORTED_CLI_ADAPTERS:
                return profile, adapter, f"Der Worker-Agent unterstützt den Adapter „{adapter}“ noch nicht."
            if not self._profile_supports_purpose(profile, purpose_key):
                purpose_label = PURPOSE_LABELS.get(purpose_key, purpose_key)
                return profile, "", f"Worker-Profil „{label}“ ist für „{purpose_label}“ nicht geeignet."
            return profile, adapter, None

        # Preserve the old built-in defaults if settings have not been initialized.
        if not profiles and requested in {"agy", "antigravity", "claude", "gemini"}:
            return None, "agy" if requested == "antigravity" else requested, None
        if requested in ("", "default"):
            purpose_label = PURPOSE_LABELS.get(purpose_key, purpose_key)
            return None, "", f"Kein geeignetes CLI-Worker-Profil für „{purpose_label}“ konfiguriert."
        return None, "", f"Unbekanntes Worker-Profil oder CLI: {cli}."

    def validate_cli_profile(self, profile_id: str = "", purpose: str = "IMPLEMENTATION") -> tuple[str, str, str]:
        """Prüft `profile_id` ("" = Route für `purpose`). Liefert (gespeicherte_id, aufgelöste_id, name)."""
        wanted = (profile_id or "").strip()
        profile, adapter, error = self.resolve_cli_profile(wanted or "default", purpose)
        if error:
            raise ValueError(error)
        resolved_id = str((profile or {}).get("id") or adapter or wanted)
        name = str((profile or {}).get("name") or adapter or resolved_id)
        if not wanted:
            purpose_label = PURPOSE_LABELS.get((purpose or "IMPLEMENTATION").upper(), purpose)
            return "", resolved_id, f"Route „{purpose_label}“ ({name})"
        return resolved_id, resolved_id, name

    def describe_cli_profile(self, profile_id: str = "", purpose: str = "IMPLEMENTATION") -> str:
        """Anzeigename eines Profils (auch wenn es inzwischen deaktiviert oder entfernt wurde)."""
        wanted = (profile_id or "").strip()
        try:
            return self.validate_cli_profile(wanted, purpose)[2]
        except ValueError:
            if not wanted:
                purpose_label = PURPOSE_LABELS.get((purpose or "IMPLEMENTATION").upper(), purpose)
                return f"Route „{purpose_label}“"
            try:
                from apps.system_settings.models import SystemSettings

                for profile in SystemSettings.get_solo().ai_worker_profiles or []:
                    if same_profile_id(profile.get("id"), wanted):
                        return str(profile.get("name") or wanted)
            except Exception:
                pass
            return wanted

    def list_cli_profiles(self, purpose: str = "IMPLEMENTATION") -> list[dict[str, Any]]:
        """Alle geeigneten und verfügbaren (aktivierten) CLI-Workerprofile für `purpose`."""
        try:
            from apps.system_settings.models import SystemSettings

            profiles = SystemSettings.get_solo().ai_worker_profiles or []
        except Exception:
            profiles = []
        purpose_key = (purpose or "IMPLEMENTATION").strip().upper()
        result: list[dict[str, Any]] = []
        for profile in profiles:
            adapter = str(profile.get("adapter", "")).lower()
            if (
                profile.get("kind") == "CLI"
                and profile.get("enabled", False)
                and adapter in SUPPORTED_CLI_ADAPTERS
                and self._profile_supports_purpose(profile, purpose_key)
            ):
                result.append({
                    "id": str(profile.get("id") or ""),
                    "name": str(profile.get("name") or profile.get("id") or adapter),
                    "adapter": adapter,
                    "model": str(profile.get("model") or ""),
                })
        return result

    def _probe_host_reachable(self, timeout: float = 0.4) -> bool:
        """Prüft schnell per TCP-Handshake (SSH Port 22), ob der Worker-Host im LAN wach ist."""
        import errno

        if not self.host:
            return False

        for port in (22, self.port):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(timeout)
                    err = sock.connect_ex((self.host, port))
                    # 0 = Port offen, ECONNREFUSED = Host-Stack wach, aber Dienst auf Port aus
                    if err in (0, errno.ECONNREFUSED, 10061, 111):
                        return True
            except Exception:
                continue
        return False

    def ensure_repo(self, git_url: str, repo_path: str, timeout: float = 5.0) -> Dict[str, Any]:
        """Stellt (best-effort) sicher, dass ein Projekt-Repository auf dem Worker geklont ist."""
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"success": False, "skipped": True, "message": CLI_WORKER_DISABLED_MESSAGE}
        if not git_url or not repo_path:
            return {"success": False, "skipped": True, "message": "git_url oder repo_path fehlt."}
        try:
            resp = requests.post(
                f"{self.base_url}/repo/ensure",
                json={"git_url": git_url, "repo_path": repo_path},
                headers=self.auth_headers(),
                allow_redirects=False,
                timeout=timeout,
            )
            if resp.status_code == 404:
                return {
                    "success": False,
                    "supported": False,
                    "message": "Worker stellt /repo/ensure noch nicht bereit (Auto-Clone erfolgt beim ersten prepare).",
                }
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            return {
                "success": False,
                "reachable": False,
                "message": f"Worker aktuell nicht erreichbar (Repo wird beim ersten KI-Start geklont): {exc}",
            }

    def get_status(self, timeout: float = 1.2) -> Dict[str, Any]:
        """Prüft in ~1 Sekunde, ob der Worker wach ist und wie der Status der CLIs lautet."""
        if not self.cli_enabled or not is_cli_worker_enabled() or not self.base_url:
            detail = (
                CLI_WORKER_DISABLED_MESSAGE
                if (not self.cli_enabled or not is_cli_worker_enabled())
                else "Kein Worker-Host konfiguriert (WORKER_HOST)."
            )
            return {
                "is_awake": False,
                "host_reachable": False,
                "agent_reachable": False,
                "status_detail": detail,
                "host": "",
                "mac": self.mac,
                "cpu_temp_c": 0.0,
                "idle_minutes": 0,
                "idle_threshold_minutes": 15,
                "claude_installed": False,
                "claude_version": "",
                "claude_authenticated": False,
                "claude_auth_info": detail,
                "gemini_installed": False,
                "gemini_version": "",
                "gemini_authenticated": False,
                "gemini_auth_info": detail,
            }

        try:
            resp = requests.get(f"{self.base_url}/status", headers=self.auth_headers(), allow_redirects=False, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                data["is_awake"] = True
                data["host_reachable"] = True
                data["agent_reachable"] = True
                data.setdefault("status_detail", f"Worker-Agent ({self.host}:{self.port}) aktiv")
                if error := worker_protocol_error(data):
                    data["status_detail"] = error
                return data
        except Exception:
            pass

        host_up = self._probe_host_reachable(timeout=min(0.4, timeout))
        detail = (
            f"Worker-Host ({self.host}) ist im LAN wach, aber Worker-Agent auf Port {self.port} antwortet nicht."
            if host_up
            else f"Worker ({self.host}) im Ruhezustand (S3 Sleep)"
        )

        return {
            "is_awake": False,
            "host_reachable": host_up,
            "agent_reachable": False,
            "status_detail": detail,
            "host": self.host,
            "mac": self.mac,
            "cpu_temp_c": 0.0,
            "idle_minutes": 0,
            "idle_threshold_minutes": 15,
            "claude_installed": True,
            "claude_version": "",
            "claude_authenticated": False,
            "claude_auth_info": detail,
            "gemini_installed": True,
            "gemini_version": "",
            "gemini_authenticated": False,
            "gemini_auth_info": detail,
        }

    def send_magic_packet(self) -> None:
        """Sendet UDP Wake-on-LAN Magic Packets (Unicast + Directed Broadcast + Local Broadcast)."""
        if not self.wol_enabled or not is_wol_enabled():
            raise ValueError(WOL_DISABLED_MESSAGE)
        mac_clean = self.mac.replace(":", "").replace("-", "").strip()
        if len(mac_clean) != 12:
            raise ValueError("Keine gültige Worker-MAC-Adresse konfiguriert (WORKER_MAC).")
        try:
            mac_bytes = bytes.fromhex(mac_clean)
        except ValueError as exc:
            raise ValueError("Keine gültige Worker-MAC-Adresse konfiguriert (WORKER_MAC).") from exc
        magic = b"\xff" * 6 + mac_bytes * 16

        targets: list[tuple[str, int]] = []
        if self.host:
            targets.extend([(self.host, 9), (self.host, 7)])
        if self.broadcast_ip:
            targets.extend([(self.broadcast_ip, 9), (self.broadcast_ip, 7)])
        targets.append(("255.255.255.255", 9))
        for _ in range(3):
            for ip, port in targets:
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sock.settimeout(0.3)
                        sock.sendto(magic, (ip, port))
                except Exception:
                    continue
            time.sleep(0.1)

    is_agent_reachable = staticmethod(is_agent_reachable)

    def wake(self, wait_for_online: bool = True, max_wait_sec: int = 18) -> Dict[str, Any]:
        """Weckt den Worker per Wake-on-LAN auf und wartet optional, bis der Worker-Agent antwortet."""
        if not self.wol_enabled or not is_wol_enabled():
            return {
                "success": False,
                "is_awake": False,
                "agent_reachable": False,
                "message": WOL_DISABLED_MESSAGE,
                "status": self.get_status(timeout=0.5),
            }
        current = self.get_status(timeout=0.8)
        if self.is_agent_reachable(current):
            return {
                "success": True,
                "is_awake": True,
                "agent_reachable": True,
                "message": f"Worker ({self.host}) ist bereits wach ({current.get('cpu_temp_c', 0)} °C).",
                "status": current,
            }

        try:
            self.send_magic_packet()
        except ValueError as exc:
            return {
                "success": False,
                "is_awake": False,
                "agent_reachable": False,
                "message": str(exc),
                "status": current,
            }

        if not wait_for_online:
            return {
                "success": True,
                "is_awake": False,
                "agent_reachable": False,
                "message": f"Wake-on-LAN Magic Packet an {self.mac} ({self.host}) gesendet.",
                "status": current,
            }

        deadline = time.time() + max_wait_sec
        while time.time() < deadline:
            time.sleep(1.0)
            st = self.get_status(timeout=1.0)
            if self.is_agent_reachable(st):
                return {
                    "success": True,
                    "is_awake": True,
                    "agent_reachable": True,
                    "message": f"Worker ({self.host}) erfolgreich aus dem S3-Ruhezustand geweckt!",
                    "status": st,
                }
            # Nach der Hälfte der Zeit noch einmal ein Magic Packet nachsenden
            if int(deadline - time.time()) == max_wait_sec // 2:
                self.send_magic_packet()

        final_st = self.get_status(timeout=1.0)
        reachable = self.is_agent_reachable(final_st)
        return {
            "success": reachable,
            "is_awake": reachable,
            "agent_reachable": reachable,
            "message": (
                f"Worker ({self.host}) erfolgreich geweckt."
                if reachable
                else f"Wake-on-LAN Signal an {self.mac} gesendet, aber Worker antwortet noch nicht."
            ),
            "status": final_st,
        }

    @classmethod
    def _resolve_wake_result(cls, wake_res: Any, fallback_status: Dict[str, Any]) -> Dict[str, Any]:
        """Normalisiert die Rückgabe von ``wake()`` inklusive ``agent_reachable``."""
        wake_status = (
            wake_res.get("status")
            if isinstance(wake_res, dict) and isinstance(wake_res.get("status"), dict)
            else None
        )
        if wake_status is not None:
            reachable = cls.is_agent_reachable(wake_status)
        elif isinstance(wake_res, dict):
            reachable = cls.is_agent_reachable(wake_res)
        else:
            reachable = bool(getattr(wake_res, "get", lambda *_: False)("is_awake"))
        return {
            **(wake_res if isinstance(wake_res, dict) else {}),
            "success": bool(reachable),
            "is_awake": bool(reachable),
            "agent_reachable": bool(reachable),
            "status": wake_status if wake_status is not None else fallback_status,
        }

    def ensure_awake(self, max_wait_sec: int = 25, status_timeout: float = 1.2) -> Dict[str, Any]:
        """Weckt einen schlafenden Worker vor einem Schritt und wartet auf agent_reachable."""
        status = self.get_status(timeout=status_timeout)
        if self.is_agent_reachable(status):
            return {
                "success": True,
                "is_awake": True,
                "agent_reachable": True,
                "message": status.get("status_detail") or f"Worker ({self.host}) ist erreichbar.",
                "status": status,
            }
        return self._resolve_wake_result(self.wake(wait_for_online=True, max_wait_sec=max_wait_sec), status)

    def sleep(self) -> Dict[str, Any]:
        """Versetzt den Worker sofort (mit 2s Verzögerung) in den ACPI S3 Deep Sleep."""
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {
                "success": False,
                "is_awake": False,
                "message": CLI_WORKER_DISABLED_MESSAGE,
                "status": self.get_status(timeout=0.5),
            }
        current = self.get_status(timeout=1.0)
        if not current.get("is_awake"):
            return {
                "success": True,
                "is_awake": False,
                "message": f"Worker ({self.host}) befindet sich bereits im S3 Deep Sleep.",
                "status": current,
            }

        try:
            resp = requests.post(f"{self.base_url}/sleep", json={}, headers=self.auth_headers(), allow_redirects=False, timeout=3.0)
            if resp.status_code == 200:
                current["is_awake"] = False
                return {
                    "success": True,
                    "is_awake": False,
                    "message": "Worker wechselt jetzt in den ACPI S3 Deep Sleep.",
                    "status": current,
                }
            return {
                "success": False,
                "is_awake": True,
                "message": f"Sleep-Befehl fehlgeschlagen (HTTP {resp.status_code}).",
                "status": current,
            }
        except Exception as e:
            return {
                "success": False,
                "is_awake": False,
                "message": f"Sleep-Signal gesendet ({str(e)}).",
                "status": current,
            }

    def execute_cli(
        self,
        cli: str = "default",
        prompt: str = "",
        timeout_sec: int = 180,
        auto_wake: bool = True,
        task=None,
        purpose: str = "CUSTOM",
        cwd: Optional[str] = None,
        thread=None,
        ticket=None,
        extra_attachments: Optional[list] = None,
        job_id: Optional[str] = None,
        on_job_started: Optional[Callable[[str, Any], None]] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        project=None,
    ) -> Dict[str, Any]:
        """
        Weckt bei Bedarf den Worker auf und führt `claude -p` (Claude Pro Abo)
        oder `gemini -p` (Google Account) lokal auf dem Worker aus.

        Kann der Agent Jobs (`capabilities` in /status), läuft der Aufruf als Job: Start,
        dann Abfragen. `on_job_started(job_id, prompt_log_id)` meldet den Start, damit ein
        Lauf nach einem Backend-Neustart wieder aufgenommen werden kann; `on_progress(view)`
        meldet jeden Zwischenstand.

        Bildanhänge (im Prompt verlinkt, am Task/Thread/Ticket) gehen als Dateien mit
        (Feld ``attachments``, siehe apps/ai_assistant/attachments.py).
        """
        guard = check_ai_execution_guard(task)
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {
                "success": False,
                "cli": cli,
                "model": "",
                "output": "",
                "duration_ms": 0,
                "error": CLI_WORKER_DISABLED_MESSAGE,
            }
        if guard:
            status_code, guard_msg = guard
            return {
                "success": False,
                "cli": cli,
                "model": cli_model_name(cli),
                "output": guard_msg,
                "duration_ms": 0,
                "status": status_code,
                "error": guard_msg,
            }

        profile, cli, profile_error = self.resolve_cli_profile(cli, purpose)
        if profile_error:
            return {
                "success": False,
                "cli": profile.get("adapter", "") if profile else cli,
                "model": cli_model_name(profile.get('adapter', cli)) if profile else "",
                "output": "",
                "duration_ms": 0,
                "error": profile_error,
            }

        status = self.get_status(timeout=1.0)
        if not self.is_agent_reachable(status):
            if not auto_wake:
                return {
                    "success": False,
                    "cli": cli,
                    "model": cli_model_name(cli),
                    "output": "",
                    "duration_ms": 0,
                    "error": "Worker schläft (S3) und auto_wake ist deaktiviert.",
                }
            wake_res = self._resolve_wake_result(self.wake(wait_for_online=True, max_wait_sec=18), status)
            if not wake_res["is_awake"]:
                return {
                    "success": False,
                    "cli": cli,
                    "model": cli_model_name(cli),
                    "output": "",
                    "duration_ms": 0,
                    "error": wake_res.get("message", "Worker konnte nicht geweckt werden."),
                }
            status = wake_res["status"]

        try:
            if not self.is_agent_reachable(status):
                status = self.get_status(timeout=1.5)  # nach dem Aufwecken: Fähigkeiten des Agenten lesen
            if error := worker_protocol_error(status):
                raise ValueError(error)
            read_only = is_check_task(task)
            if not read_only:
                prompt = with_worker_shell_rule(prompt)
                if cwd:  # TW-507: fester Abschnitt „Zwischenfälle“ im Ergebnis aller Worker-Profile
                    from apps.ai_assistant.incidents import with_incident_report_rule

                    prompt = with_incident_report_rule(prompt)
            body: Dict[str, Any] = {"cli": cli, "prompt": prompt, "timeout_sec": timeout_sec, "read_only": read_only, "repo_path": ""}
            if cwd:
                from apps.projects.models_applications import task_repo

                context_project = project or getattr(thread or ticket, "project", None)
                allowed_repo = task_repo(task)[1] if task is not None else (
                    (context_project.repo_path or "").strip() if context_project is not None else ""
                )
                if not allowed_repo:
                    raise ValueError("Für diesen Lauf ist kein Repository hinterlegt.")
                body["cwd"] = cwd
                body["repo_path"] = allowed_repo
            from apps.ai_assistant.attachments import collect_ai_attachments

            attachments = collect_ai_attachments(
                prompt, task=task, thread=thread, ticket=ticket, extra=extra_attachments, project=project
            )
            if attachments:
                body["attachments"] = attachments
            system_prompt = f"Worker CLI ({cli})" + (
                f", {len(attachments)} Bildanhang/-hänge" if attachments else ""
            )
            log_purpose = purpose if purpose in ("YAML_GEN", "CODE_REVIEW", "TROUBLESHOOT", "CUSTOM") else "CUSTOM"
            capabilities = status.get("capabilities") or []
            if read_only and "read_only" not in capabilities:
                raise ValueError("Der Worker-Agent unterstützt noch keinen Nur-Lese-Modus für Prüfaufgaben. Bitte den Agenten aktualisieren.")
            if "command_guard" in capabilities:
                body["command_guard"] = command_guard_config()
            model_fields = profile_model_fields(profile)
            if model_fields and "model" in capabilities:
                body.update(model_fields)
            prompt_log = None
            if "jobs" in capabilities:
                body["job_id"] = job_id or uuid.uuid4().hex
                if "idle_exit" in capabilities:
                    body["idle_exit_sec"] = idle_exit_seconds()
                try:
                    # Vor dem Start anlegen: So steht der Lauf auch dann in der Prompt-Historie,
                    # wenn das Backend währenddessen neu startet.
                    prompt_log = PromptLog.objects.create(
                        task=task,
                        model_name=cli_model_name(cli),
                        prompt_purpose=log_purpose,
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        response_text="",
                    )
                except Exception:
                    prompt_log = None
                data = self.start_job(body)
                if data.get("state") and on_job_started:
                    on_job_started(body["job_id"], prompt_log.id if prompt_log else None)
                if data.get("state") == "RUNNING":
                    data = self.wait_for_job(body["job_id"], timeout_sec, on_progress=on_progress)
            else:
                resp = requests.post(
                    f"{self.base_url}/execute",
                    json=body,
                    headers=self.auth_headers(),
                    allow_redirects=False,
                    timeout=timeout_sec + 10,
                )
                data = resp.json()
            result = self.job_result(data, cli)
            result["attachments_sent"] = len(attachments)
            try:
                if prompt_log is not None:
                    complete_prompt_log(prompt_log.id, result)
                else:
                    PromptLog.objects.create(
                        task=task,
                        model_name=result["model"][:100],
                        prompt_purpose=log_purpose,
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        response_text=result["output"],
                        duration_ms=result["duration_ms"],
                    )
            except Exception:
                pass
            return result
        except Exception as e:
            return {
                "success": False,
                "cli": cli,
                "model": cli_model_name(cli),
                "output": "",
                "duration_ms": 0,
                "error": f"Worker CLI Fehler: {str(e)}",
            }

    def list_models(self, cli: str, refresh: bool = False) -> Dict[str, Any]:
        """Modelle, die eine CLI auf dem Worker anbietet (1 h gecacht). Weckt den Worker nicht auf."""
        from django.core.cache import cache

        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"cli": (cli or "").strip().lower(), "models": [], "default": "", "error": CLI_WORKER_DISABLED_MESSAGE, "supported": False}

        cli = (cli or "").strip().lower()
        if cli not in ("claude", "codex", "agy", "gemini"):
            return {"cli": cli, "models": [], "default": "", "error": "Unbekannte CLI.", "supported": False}
        key = f"worker_models:{self.base_url}:{cli}"
        if not refresh:
            cached = cache.get(key)
            if cached:
                return cached
        status = self.get_status(timeout=1.5)
        if not status.get("is_awake"):
            return {
                "cli": cli, "models": [], "default": "", "supported": False,
                "error": "Der Worker schläft. Die Modellliste wird geladen, sobald er wach ist.",
            }
        if "model" not in (status.get("capabilities") or []):
            return {
                "cli": cli, "models": [], "default": "", "supported": False,
                "error": "Der Worker-Agent kann noch keine Modellwahl. Bitte den Agenten aktualisieren.",
            }
        try:
            resp = requests.get(f"{self.base_url}/models", params={"cli": cli}, headers=self.auth_headers(), allow_redirects=False, timeout=60)
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            return {"cli": cli, "models": [], "default": "", "supported": True, "error": f"Modellliste nicht abrufbar: {exc}"}
        models = [
            {"id": str(m.get("id") or "")[:80], "label": str(m.get("label") or m.get("id") or "")[:120]}
            for m in (data.get("models") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        result = {
            "cli": cli, "models": models, "default": str(data.get("default") or "")[:80], "supported": True,
            "error": str(data.get("error") or "")[:300],
        }
        if models:
            cache.set(key, result, MODELS_CACHE_SECONDS)
        return result

    def start_job(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Startet einen Job auf dem Agenten. Dieselbe job_id startet dort nie zweimal."""
        resp = requests.post(f"{self.base_url}/jobs", json=body, headers=self.auth_headers(), allow_redirects=False, timeout=60)
        data = resp.json()
        if resp.status_code >= 400 or not isinstance(data, dict):
            return {"success": False, "error": (data or {}).get("error") or f"Job nicht gestartet ({resp.status_code})."}
        return data

    def wait_for_job(
        self,
        job_id: str,
        timeout_sec: int,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Fragt den Job ab, bis er fertig ist. Kurze Ausfälle des Agenten übersteht der Lauf."""
        deadline = time.monotonic() + timeout_sec + JOB_RESULT_GRACE_SECONDS
        unreachable_since: Optional[float] = None
        woke = False
        while True:
            try:
                resp = requests.get(f"{self.base_url}/jobs/{job_id}", headers=self.auth_headers(), allow_redirects=False, timeout=10)
                if resp.status_code == 401:
                    return {
                        "state": "DONE", "outcome": "ERROR", "success": False,
                        "error": "Der Worker hat das Token abgelehnt (HTTP 401).",
                    }
                if resp.status_code == 404:
                    return {
                        "state": "DONE", "outcome": "LOST", "success": False,
                        "error": "Der Worker kennt diesen Lauf nicht mehr (Zustand verloren).",
                    }
                view = resp.json()
                unreachable_since = None
                if view.get("state") == "DONE":
                    return view
                if on_progress:
                    try:
                        on_progress(view)
                    except Exception:  # Fortschrittsanzeige darf den Lauf nie stören
                        pass
            except (requests.RequestException, ValueError):
                now = time.monotonic()
                unreachable_since = unreachable_since or now
                if now - unreachable_since > 30 and not woke:
                    woke = True
                    try:
                        self.send_magic_packet()  # der Worker ist mitten im Lauf eingeschlafen
                    except Exception:
                        pass
                if now - unreachable_since > JOB_UNREACHABLE_GRACE_SECONDS:
                    return {
                        "state": "DONE", "outcome": "LOST", "success": False,
                        "error": f"Worker seit {JOB_UNREACHABLE_GRACE_SECONDS} s nicht erreichbar; der Lauf kann dort noch laufen.",
                    }
            if time.monotonic() > deadline:
                return {
                    "state": "DONE", "outcome": "TIMEOUT", "success": False,
                    "error": f"Zeitüberschreitung nach {timeout_sec}s (keine Abschlussmeldung des Workers).",
                }
            time.sleep(JOB_POLL_SECONDS)

    @staticmethod
    def job_result(data: Dict[str, Any], cli: str) -> Dict[str, Any]:
        """Einheitliches Ergebnis für beide Wege (/jobs und /execute)."""
        ok = bool(data.get("success"))
        error = None if ok else (data.get("error") or data.get("output") or "Unbekannter CLI-Fehler")
        output_text = data.get("output", "") or (data.get("error", "") if not ok else "")
        outcome = OUTCOME_LABELS.get(str(data.get("outcome") or ""), "") or outcome_from_error("" if ok else error)
        duration_ms = int(data.get("duration_ms") or 0)
        started_at = data.get("started_at")
        finished_at = data.get("finished_at")
        if finished_at is None and isinstance(started_at, (int, float)) and data.get("duration_ms") is not None:
            finished_at = started_at + duration_ms / 1000  # ältere Worker melden Start und Dauer
        return {
            "success": ok,
            "cli": cli,
            "model": data.get("model") or cli_model_name(cli),
            "output": output_text,
            "duration_ms": duration_ms,
            "error": error,
            "stderr": data.get("stderr") or "",
            "finished_at": finished_at,
            "cli_outcome": outcome,
            "exit_code": data.get("exit_code"),
            "changed_files_count": data.get("changed_files_count"),
            "job_id": data.get("job_id"),
            "incidents": clean_incidents(data.get("incidents")),
        }

    def audit_changes_via_cli(
        self,
        cli: str,
        target_name: str,
        code_content: str,
        context_description: str = "",
        task=None,
    ) -> Dict[str, Any]:
        """Führt ein Vier-Augen-Prinzip Code-Audit über die Claude oder Gemini CLI auf dem Worker aus."""
        guard = check_ai_execution_guard(task)
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {
                "success": False,
                "cli": cli,
                "model": "",
                "output": "",
                "duration_ms": 0,
                "error": CLI_WORKER_DISABLED_MESSAGE,
            }
        if guard:
            status_code, guard_msg = guard
            return {
                "configured": True,
                "auditor": f"Worker {cli.capitalize()} CLI",
                "model": cli_model_name(cli),
                "verdict": "BLOCKED",
                "risk_score": 1 if status_code == "HUMAN_RESERVED" else 5,
                "summary": guard_msg,
                "findings": [guard_msg],
                "raw_response": guard_msg,
                "status": status_code,
            }

        base_system_prompt = (
            "Du agierst als unabhängiger Sicherheits- und Architektur-Auditor für KIKokon (Vier-Augen-Prinzip). "
            "Prüfe den Code strikt auf Sicherheitslücken, Self-Destruction-Risiken, Datenbank-/Migrationssicherheit und Endlosschleifen. "
            "Antworte exakt in diesem Format:\n"
            "VERDICT: [APPROVED | WARNING | BLOCKED]\n"
            "RISK_SCORE: [1 bis 5]\n"
            "SUMMARY: [Kurze Zusammenfassung auf Deutsch]\n"
            "- [Befund oder Empfehlung 1]"
        )
        project = getattr(task, "project", None) if task else None
        thread = getattr(task, "thread", None) if task else None
        required_skill = getattr(task, "required_skill", "verification-audit") if task else "verification-audit"
        system_prompt = build_augmented_system_prompt(
            base_system_prompt, project=project, thread=thread, skill_id=required_skill
        )

        full_prompt = (
            f"{system_prompt}\n\n"
            f"Zu prüfende Komponente: {target_name}\n"
            f"Kontext: {context_description or 'Allgemeines Review'}\n\n"
            f"Code / Konfiguration:\n```\n{code_content}\n```"
        )

        res = self.execute_cli(
            cli=cli,
            prompt=full_prompt,
            timeout_sec=120,
            auto_wake=True,
            task=task,
            purpose="CODE_REVIEW",
        )
        if not res.get("success"):
            return {
                "configured": False,
                "auditor": f"Worker {cli.capitalize()} CLI",
                "model": res.get("model", cli_model_name(cli)),
                "verdict": "WARNING",
                "risk_score": 3,
                "summary": f"Worker-CLI Audit nicht abgeschlossen: {res.get('error') or res.get('output')}",
                "findings": [res.get("error") or "CLI noch nicht per OAuth angemeldet oder nicht erreichbar."],
                "raw_response": res.get("output", ""),
                "duration_ms": res.get("duration_ms", 0),
            }

        text = res.get("output", "")
        verdict = "WARNING"
        if "VERDICT: BLOCKED" in text:
            verdict = "BLOCKED"
        elif "VERDICT: APPROVED" in text:
            verdict = "APPROVED"

        risk_score = 1 if verdict == "APPROVED" else 3 if verdict == "WARNING" else 5
        findings = [
            line.strip().lstrip("-* ").strip()
            for line in text.splitlines()
            if line.strip().startswith(("- ", "* "))
        ]
        auditor_label = (
            "Google Antigravity CLI (Worker)"
            if cli in ("agy", "antigravity")
            else "Codex CLI (Worker, ChatGPT-Abo)"
            if cli == "codex"
            else "Claude Code CLI (Worker, Pro-Abo)"
            if cli == "claude"
            else "Google Gemini CLI (Worker, OAuth)"
        )
        return {
            "configured": True,
            "auditor": auditor_label,
            "model": res.get("model", auditor_label),
            "verdict": verdict,
            "risk_score": risk_score,
            "summary": text[:300],
            "findings": findings,
            "raw_response": text,
            "duration_ms": res.get("duration_ms", 0),
        }

    def render_design_html(
        self,
        *,
        html: str,
        width: int = 800,
        height: int = 480,
        grayscale: bool = False,
        device_scale_factor: float = 1.0,
        full_page: bool = False,
        auto_wake: bool = True,
    ) -> Dict[str, Any]:
        """TW-313: Rendert eine HTML-Seite auf dem Worker via Headless-Browser (TW-202) als PNG."""
        if not self.cli_enabled or not is_cli_worker_enabled():
            return {"success": False, "error": CLI_WORKER_DISABLED_MESSAGE}
        if not self.base_url:
            return {"success": False, "error": "WORKER_URL ist nicht konfiguriert."}
        status = self.get_status(timeout=1.5)
        if not self.is_agent_reachable(status):
            if not auto_wake:
                return {"success": False, "error": "Worker schläft und auto_wake ist deaktiviert."}
            wake_res = self._resolve_wake_result(self.wake(wait_for_online=True, max_wait_sec=18), status)
            if not wake_res.get("is_awake"):
                return {"success": False, "error": wake_res.get("message") or "Worker nicht erreichbar."}
        try:
            resp = requests.post(
                f"{self.base_url}/design/render",
                json={
                    "html": html,
                    "width": int(width),
                    "height": int(height),
                    "grayscale": bool(grayscale),
                    "device_scale_factor": float(device_scale_factor),
                    "full_page": bool(full_page),
                },
                headers=self.auth_headers(),
                allow_redirects=False,
                timeout=95,
            )
            data = resp.json()
        except Exception as exc:
            return {"success": False, "error": f"Worker-Render-Aufruf fehlgeschlagen: {exc}"}
        if resp.status_code >= 400 or not isinstance(data, dict) or not data.get("success"):
            msg = (data.get("message") or data.get("error")) if isinstance(data, dict) else ""
            return {"success": False, "error": msg or f"Render fehlgeschlagen (HTTP {resp.status_code})."}
        return data


def complete_prompt_log(prompt_log_id, result: Dict[str, Any]) -> None:
    """Trägt das Ergebnis in den vor dem Lauf angelegten Prompt-Eintrag ein."""
    if not prompt_log_id:
        return
    PromptLog.objects.filter(id=prompt_log_id).update(
        model_name=str(result.get("model") or "")[:100] or "worker-cli",
        response_text=result.get("output") or result.get("error") or "",
        duration_ms=int(result.get("duration_ms") or 0),
    )
