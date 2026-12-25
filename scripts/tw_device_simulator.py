#!/usr/bin/env python3
"""TW-314 (D2): Gerätesimulator für Klick-Dummy-Vorschauen (.kikokon/simulator/*.yml, bisher .threadweaver/simulator/*.yml).

Wird sowohl als Szenario-Loader/-Validator (durch `tw-dummy-check` und `imac_worker_preview_slots.py`)
als auch als HTTP-Server im Simulator-Container (`python:3.12-alpine`, reine Standardbibliothek) genutzt.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - auf dem Worker / in python:3.12-alpine nicht vorhanden
    yaml = None

SCENARIO_DIR_REL = Path(".kikokon") / "simulator"
# Bestandsdaten (TW-505, nur lesend): ältere Anwendungs-Repos tragen ihre Szenarien noch im alten
# Ordner; er gilt nur, solange es den neuen nicht gibt.
LEGACY_SCENARIO_DIR_REL = Path(".threadweaver") / "simulator"


def scenario_dir(root: Path) -> Path:
    """Szenario-Ordner im Repo: der neue, wenn vorhanden, sonst der alte."""
    current = root / SCENARIO_DIR_REL
    legacy = root / LEGACY_SCENARIO_DIR_REL
    return current if current.is_dir() or not legacy.is_dir() else legacy
SCENARIO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENDPOINT_KEY_RE = re.compile(r"^(?:(GET|POST|PUT|PATCH|DELETE)\s+)?(/[^\s]*)$", re.I)


# --------------------------------------------------------------------------- Reine Stdlib-YAML-Untermenge

def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _split_top_level(raw: str, sep: str = ",") -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    depth_sq = 0
    depth_cur = 0
    in_single = False
    in_double = False
    escaped = False
    for ch in raw:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq = max(0, depth_sq - 1)
            elif ch == "{":
                depth_cur += 1
            elif ch == "}":
                depth_cur = max(0, depth_cur - 1)
            elif ch == sep and depth_sq == 0 and depth_cur == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _find_colon_sep(text: str) -> int:
    in_single = False
    in_double = False
    escaped = False
    depth_sq = 0
    depth_cur = 0
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "[":
                depth_sq += 1
            elif ch == "]":
                depth_sq = max(0, depth_sq - 1)
            elif ch == "{":
                depth_cur += 1
            elif ch == "}":
                depth_cur = max(0, depth_cur - 1)
            elif ch == ":" and depth_sq == 0 and depth_cur == 0:
                if idx + 1 == len(text) or text[idx + 1].isspace():
                    return idx
    return -1


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"') and len(val) >= 2):
        inner = val[1:-1]
        return (
            inner.replace('\\"', '"')
            .replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace("\\\\", "\\")
        )
    if (val.startswith("'") and val.endswith("'") and len(val) >= 2):
        return val[1:-1].replace("''", "'")
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in _split_top_level(inner)]
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1].strip()
        if not inner:
            return {}
        out: Dict[str, Any] = {}
        for item in _split_top_level(inner):
            pos = _find_colon_sep(item)
            if pos < 0:
                raise ValueError(f"Ungültiges Flow-Mapping-Element: {item}")
            k = str(_parse_scalar(item[:pos]))
            v = _parse_scalar(item[pos + 1 :])
            out[k] = v
        return out
    low = val.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"[+-]?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", val):
        try:
            return float(val)
        except ValueError:
            pass
    return val


def _tokenize_yaml_lines(text: str) -> List[Tuple[int, str]]:
    tokens: List[Tuple[int, str]] = []
    for raw_line in text.splitlines():
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]:
            raise ValueError("Tabulatoren in YAML-Einrückung sind nicht erlaubt.")
        cleaned = _strip_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        stripped = cleaned.lstrip(" ")
        if stripped in ("---", "..."):
            continue
        indent = len(cleaned) - len(stripped)
        tokens.append((indent, stripped))
    return tokens


def _parse_block(tokens: List[Tuple[int, str]], pos: int, min_indent: int) -> Tuple[Any, int]:
    if pos >= len(tokens):
        return {}, pos
    indent, content = tokens[pos]
    if indent < min_indent:
        return {}, pos
    if content == "-" or content.startswith("- "):
        return _parse_seq(tokens, pos, indent)
    if _find_colon_sep(content) >= 0:
        return _parse_map(tokens, pos, indent)
    return _parse_scalar(content), pos + 1


def _parse_seq(tokens: List[Tuple[int, str]], pos: int, seq_indent: int) -> Tuple[List[Any], int]:
    items: List[Any] = []
    while pos < len(tokens):
        indent, content = tokens[pos]
        if indent < seq_indent:
            break
        if indent > seq_indent or not (content == "-" or content.startswith("- ")):
            break
        rest = content[1:].lstrip(" ")
        pos += 1
        if not rest:
            if pos < len(tokens) and tokens[pos][0] > seq_indent:
                child, pos = _parse_block(tokens, pos, seq_indent + 1)
                items.append(child)
            else:
                items.append(None)
            continue
        colon = _find_colon_sep(rest)
        if colon >= 0:
            # Inline-Mapping als Listeneintrag (z. B. - code: sensor_offline)
            key = str(_parse_scalar(rest[:colon]))
            val_raw = rest[colon + 1 :].strip()
            entry: Dict[str, Any] = {}
            if val_raw:
                entry[key] = _parse_scalar(val_raw)
            elif pos < len(tokens) and tokens[pos][0] > seq_indent + 1:
                child, pos = _parse_block(tokens, pos, seq_indent + 2)
                entry[key] = child
            else:
                entry[key] = None
            if pos < len(tokens) and tokens[pos][0] > seq_indent and _find_colon_sep(tokens[pos][1]) >= 0:
                extra, pos = _parse_map(tokens, pos, tokens[pos][0])
                entry.update(extra)
            items.append(entry)
        else:
            items.append(_parse_scalar(rest))
    return items, pos


def _parse_map(tokens: List[Tuple[int, str]], pos: int, map_indent: int) -> Tuple[Dict[str, Any], int]:
    result: Dict[str, Any] = {}
    while pos < len(tokens):
        indent, content = tokens[pos]
        if indent != map_indent:
            break
        if content == "-" or content.startswith("- "):
            break
        colon = _find_colon_sep(content)
        if colon < 0:
            raise ValueError(f"Ungültige YAML-Zeile (Schlüssel: Wert erwartet): {content}")
        key = str(_parse_scalar(content[:colon]))
        val_raw = content[colon + 1 :].strip()
        pos += 1
        if val_raw:
            result[key] = _parse_scalar(val_raw)
        elif pos < len(tokens) and (
            tokens[pos][0] > map_indent
            or (tokens[pos][0] == map_indent and (tokens[pos][1] == "-" or tokens[pos][1].startswith("- ")))
        ):
            child, pos = _parse_block(tokens, pos, tokens[pos][0])
            result[key] = child
        else:
            result[key] = None
    return result, pos


def parse_yaml_text(text: str) -> Any:
    """Parst ein YAML-Dokument (nutzt PyYAML falls vorhanden, sonst reine Stdlib)."""
    if yaml is not None:
        try:
            loaded = yaml.safe_load(text)
            return {} if loaded is None else loaded
        except yaml.YAMLError as exc:
            raise ValueError(str(exc)) from exc
    tokens = _tokenize_yaml_lines(text)
    if not tokens:
        return {}
    parsed, pos = _parse_block(tokens, 0, 0)
    if pos != len(tokens):
        raise ValueError(f"Unerwartete YAML-Struktur bei: {tokens[pos][1]}")
    return parsed


# --------------------------------------------------------------------------- Szenario-Validierung & Laden

def find_scenario_files(root: Path) -> List[Path]:
    sim_dir = scenario_dir(root)
    if not sim_dir.is_dir():
        return []
    files = [
        p for p in sorted(sim_dir.iterdir(), key=lambda x: x.name.lower())
        if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
    ]
    return files


def _first_present(mapping: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def normalize_scenario(
    path: Path,
    raw: Any,
    root: Optional[Path] = None,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    rel = path.relative_to(root).as_posix() if root and path.is_relative_to(root) else str(path)
    if not isinstance(raw, dict):
        return None, [f"{rel}: Szenario-Datei muss ein YAML-Objekt (Mapping) sein."]

    errors: List[str] = []
    raw_id = str(_first_present(raw, "id", "slug") or path.stem).strip()
    if not SCENARIO_ID_RE.fullmatch(raw_id):
        errors.append(f"{rel}: Ungültige Szenario-ID '{raw_id}' (erlaubt: A-Z, 0-9, ., _, -).")

    name = str(_first_present(raw, "name", "title", "titel") or raw_id).strip()
    description = str(_first_present(raw, "description", "beschreibung") or "").strip()
    provider = str(_first_present(raw, "provider", "adapter") or "simulator").strip().lower()
    if provider not in ("simulator", "home_assistant", "home-assistant"):
        errors.append(f"{rel}: Unbekannter provider '{provider}' (erlaubt: simulator, home_assistant).")

    measurements = _first_present(raw, "measurements", "messwerte")
    if measurements is None:
        measurements = {}
    elif not isinstance(measurements, (dict, list)):
        errors.append(f"{rel}: 'measurements'/'messwerte' muss ein Objekt oder eine Liste sein.")
        measurements = {}

    switches = _first_present(raw, "switches", "schaltzustaende", "schalter")
    if switches is None:
        switches = {}
    elif not isinstance(switches, (dict, list)):
        errors.append(f"{rel}: 'switches'/'schaltzustaende' muss ein Objekt oder eine Liste sein.")
        switches = {}

    faults = _first_present(raw, "faults", "stoerungen")
    if faults is None:
        faults = []
    elif not isinstance(faults, list):
        errors.append(f"{rel}: 'faults'/'stoerungen' muss eine Liste sein.")
        faults = []

    endpoints_raw = raw.get("endpoints")
    endpoints: Dict[str, Any] = {}
    if endpoints_raw is not None:
        if not isinstance(endpoints_raw, dict):
            errors.append(f"{rel}: 'endpoints' muss ein Objekt mit Pfad-Schlüsseln sein.")
        else:
            for ep_key, ep_val in endpoints_raw.items():
                ep_str = str(ep_key).strip()
                m = ENDPOINT_KEY_RE.fullmatch(ep_str)
                if not m:
                    errors.append(f"{rel}: Ungültiger Endpunkt-Schlüssel '{ep_str}' (muss mit '/' beginnen).")
                    continue
                method = (m.group(1) or "GET").upper()
                ep_path = m.group(2)
                norm_key = ep_path if method == "GET" else f"{method} {ep_path}"
                endpoints[norm_key] = ep_val

    actions_raw = raw.get("actions")
    actions: Dict[str, Any] = {}
    if actions_raw is not None:
        if not isinstance(actions_raw, dict):
            errors.append(f"{rel}: 'actions' muss ein Objekt sein.")
        else:
            for act_key, act_val in actions_raw.items():
                act_str = str(act_key).strip()
                m = ENDPOINT_KEY_RE.fullmatch(act_str)
                if not m:
                    errors.append(f"{rel}: Ungültiger Action-Schlüssel '{act_str}' (erwartet z. B. 'POST /strom/push/begrenzen').")
                    continue
                method = (m.group(1) or "POST").upper()
                act_path = m.group(2)
                actions[f"{method} {act_path}"] = act_val if isinstance(act_val, dict) else {"response": act_val}

    ha_demo = _first_present(raw, "home_assistant", "demo_devices")
    has_payload = any(
        key in raw and raw[key] is not None
        for key in (
            "measurements",
            "messwerte",
            "switches",
            "schaltzustaende",
            "schalter",
            "faults",
            "stoerungen",
            "endpoints",
            "home_assistant",
            "demo_devices",
        )
    )
    if not has_payload:
        errors.append(
            f"{rel}: Szenario muss mindestens eines von measurements/messwerte, switches/schaltzustaende, faults/stoerungen oder endpoints enthalten."
        )

    if errors:
        return None, errors

    return {
        "id": raw_id,
        "name": name,
        "description": description,
        "file": rel,
        "provider": "home_assistant" if provider in ("home_assistant", "home-assistant") else "simulator",
        "measurements": measurements,
        "switches": switches,
        "faults": faults,
        "endpoints": endpoints,
        "actions": actions,
        "home_assistant": ha_demo if isinstance(ha_demo, dict) else None,
    }, []


def load_scenarios(root: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    scenarios: List[Dict[str, Any]] = []
    errors: List[str] = []
    seen_ids: Dict[str, str] = {}
    for path in find_scenario_files(root):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            raw = parse_yaml_text(text)
        except (OSError, ValueError) as exc:
            errors.append(f"{rel}: YAML konnte nicht gelesen werden: {exc}")
            continue
        scenario, sc_errors = normalize_scenario(path, raw, root=root)
        if sc_errors or scenario is None:
            errors.extend(sc_errors)
            continue
        sid = scenario["id"]
        if sid in seen_ids:
            errors.append(f"{rel}: Doppelte Szenario-ID '{sid}' (bereits in {seen_ids[sid]}).")
            continue
        seen_ids[sid] = rel
        scenarios.append(scenario)
    return scenarios, errors


# --------------------------------------------------------------------------- Live-Simulator-Zustand & HTTP-Server

class SimulatorState:
    def __init__(self, scenarios: List[Dict[str, Any]]) -> None:
        self._lock = threading.Lock()
        self._scenarios: List[Dict[str, Any]] = copy.deepcopy(scenarios) or [
            {
                "id": "normal",
                "name": "Standard-Simulation",
                "description": "Automatischer Standardzustand (keine Szenario-Dateien hinterlegt)",
                "file": "",
                "provider": "simulator",
                "measurements": {},
                "switches": {},
                "faults": [],
                "endpoints": {},
                "actions": {},
                "home_assistant": None,
            }
        ]
        self._by_id: Dict[str, Dict[str, Any]] = {s["id"]: s for s in self._scenarios}
        default_id = "normal" if "normal" in self._by_id else self._scenarios[0]["id"]
        self._active_id = default_id
        self._live: Dict[str, Any] = {}
        self._reset_live_locked(default_id)

    def _reset_live_locked(self, scenario_id: str) -> Dict[str, Any]:
        sc = copy.deepcopy(self._by_id[scenario_id])
        self._active_id = scenario_id
        self._live = {
            "active_scenario": scenario_id,
            "name": sc["name"],
            "description": sc["description"],
            "measurements": sc.get("measurements") if sc.get("measurements") is not None else {},
            "switches": sc.get("switches") if sc.get("switches") is not None else {},
            "faults": sc.get("faults") if sc.get("faults") is not None else [],
            "endpoints": sc.get("endpoints") if sc.get("endpoints") is not None else {},
            "actions": sc.get("actions") if sc.get("actions") is not None else {},
        }
        return self.snapshot_locked()

    def snapshot_locked(self) -> Dict[str, Any]:
        return {
            "active_scenario": self._active_id,
            "name": self._live["name"],
            "description": self._live["description"],
            "measurements": copy.deepcopy(self._live["measurements"]),
            "switches": copy.deepcopy(self._live["switches"]),
            "faults": copy.deepcopy(self._live["faults"]),
            "scenarios": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "description": s["description"],
                    "file": s["file"],
                    "fault_count": len(s.get("faults") or []),
                }
                for s in self._scenarios
            ],
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return self.snapshot_locked()

    def select_scenario(self, scenario_id: str) -> Tuple[bool, Dict[str, Any]]:
        with self._lock:
            if scenario_id not in self._by_id:
                return False, {"error": f"Unbekanntes Szenario '{scenario_id}'."}
            return True, self._reset_live_locked(scenario_id)

    def update_state(self, patch_data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if isinstance(patch_data.get("measurements"), dict) and isinstance(self._live["measurements"], dict):
                self._live["measurements"].update(patch_data["measurements"])
            if isinstance(patch_data.get("switches"), dict) and isinstance(self._live["switches"], dict):
                self._live["switches"].update(patch_data["switches"])
            if isinstance(patch_data.get("faults"), list):
                self._live["faults"] = copy.deepcopy(patch_data["faults"])
            return self.snapshot_locked()

    def handle_app_request(self, method: str, path: str, body: Any) -> Tuple[int, Any]:
        with self._lock:
            upper_method = method.upper()
            endpoints = self._live["endpoints"]
            actions = self._live["actions"]

            action_key = f"{upper_method} {path}"
            if upper_method in ("POST", "PUT", "PATCH") and action_key in actions:
                action = actions[action_key]
                if isinstance(self._live["switches"], dict):
                    toggle_key = action.get("toggle_switch")
                    if isinstance(toggle_key, str) and toggle_key:
                        if isinstance(body, dict) and "an" in body:
                            self._live["switches"][toggle_key] = bool(body["an"])
                        elif isinstance(body, dict) and "state" in body:
                            self._live["switches"][toggle_key] = bool(body["state"])
                        else:
                            self._live["switches"][toggle_key] = not bool(self._live["switches"].get(toggle_key))
                    set_switches = action.get("set_switches")
                    if isinstance(set_switches, dict):
                        self._live["switches"].update(set_switches)
                response_payload = copy.deepcopy(action.get("response", {"ok": True}))
                if isinstance(response_payload, dict) and "switches" not in response_payload and isinstance(self._live["switches"], dict):
                    response_payload = {**response_payload, "switches": copy.deepcopy(self._live["switches"])}
                return 200, response_payload

            if upper_method == "GET":
                if path in endpoints:
                    return 200, copy.deepcopy(endpoints[path])
            elif action_key in endpoints:
                return 200, copy.deepcopy(endpoints[action_key])

            if upper_method == "GET" and path in ("/daten", "/api/daten", "/api/devices", "/api/simulator/state"):
                return 200, self.snapshot_locked()

            if upper_method in ("POST", "PUT") and (
                path.startswith("/api/switches/") or path.startswith("/api/simulator/switches/")
            ):
                sw_name = path.rsplit("/", 1)[-1]
                if sw_name and isinstance(self._live["switches"], dict):
                    if isinstance(body, dict) and ("state" in body or "value" in body or "an" in body):
                        raw_val = body.get("state", body.get("value", body.get("an")))
                        self._live["switches"][sw_name] = raw_val
                    else:
                        self._live["switches"][sw_name] = not bool(self._live["switches"].get(sw_name))
                    return 200, {"ok": True, "switch": sw_name, "value": self._live["switches"][sw_name], **self.snapshot_locked()}

            return 404, {"error": "not_found", "path": path, "active_scenario": self._active_id}


def make_handler(state: SimulatorState):
    class SimulatorHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Any:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return {}
            if length <= 0 or length > 1024 * 1024:
                return {}
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return {}

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send_json(204, {})

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path in ("/__tw/simulator/health", "/health"):
                snap = state.snapshot()
                self._send_json(
                    200,
                    {"ok": True, "active_scenario": snap["active_scenario"], "count": len(snap["scenarios"])},
                )
                return
            if path in ("/__tw/simulator/scenarios", "/__tw/simulator/state"):
                self._send_json(200, state.snapshot())
                return
            status, payload = state.handle_app_request("GET", path, None)
            self._send_json(status, payload)

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            body = self._read_json_body()
            if path == "/__tw/simulator/scenario":
                sid = str((body or {}).get("scenario") or (body or {}).get("id") or "").strip()
                ok, payload = state.select_scenario(sid)
                self._send_json(200 if ok else 404, payload)
                return
            if path == "/__tw/simulator/state":
                self._send_json(200, state.update_state(body if isinstance(body, dict) else {}))
                return
            status, payload = state.handle_app_request("POST", path, body)
            self._send_json(status, payload)

        def do_PUT(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            body = self._read_json_body()
            status, payload = state.handle_app_request("PUT", path, body)
            self._send_json(status, payload)

        def do_PATCH(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            body = self._read_json_body()
            if path == "/__tw/simulator/state":
                self._send_json(200, state.update_state(body if isinstance(body, dict) else {}))
                return
            status, payload = state.handle_app_request("PATCH", path, body)
            self._send_json(status, payload)

    return SimulatorHandler


def create_server(scenarios: List[Dict[str, Any]], host: str = "0.0.0.0", port: int = 8095) -> ThreadingHTTPServer:
    state = SimulatorState(scenarios)
    return ThreadingHTTPServer((host, port), make_handler(state))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="KIKokon Gerätesimulator (TW-314)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Prüft .kikokon/simulator/*.yml (oder .threadweaver/simulator/*.yml) im Repo")
    p_val.add_argument("--root", default=".")

    p_srv = sub.add_parser("serve", help="Startet den Simulator-HTTP-Server")
    p_srv.add_argument("--root", default=".")
    p_srv.add_argument("--scenarios-json", default="")
    p_srv.add_argument("--host", default="0.0.0.0")
    p_srv.add_argument("--port", type=int, default=int(os.getenv("TW_SIMULATOR_PORT", "8095")))

    args = parser.parse_args(argv)
    if args.cmd == "validate":
        scenarios, errors = load_scenarios(Path(args.root).resolve())
        if errors:
            for err in errors:
                print(err)
            return 1
        print(json.dumps({"scenarios": [s["id"] for s in scenarios]}, ensure_ascii=False))
        return 0

    if args.scenarios_json:
        raw = json.loads(Path(args.scenarios_json).read_text(encoding="utf-8"))
        scenarios = raw if isinstance(raw, list) else raw.get("scenarios", [])
    else:
        scenarios, errors = load_scenarios(Path(args.root).resolve())
        if errors:
            raise SystemExit("; ".join(errors))
    server = create_server(scenarios, host=args.host, port=args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
