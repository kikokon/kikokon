"""Lesende Diagnose für den Raspberry Pi (KIKokon, Phase 7.2).

Ein kleiner HTTP-Dienst mit fester Befehlsliste. Er nimmt keine Befehle und keine Parameter für
Befehle entgegen: Der Aufrufer wählt nur einen Namen aus der Liste. Jeder Aufruf braucht ein
Bearer-Token. Der Dienst ändert nichts am System.

    python3 pi_diagnose.py --config config.json --token-file ./token --port 8770
"""
import argparse
import hmac
import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import time

COMMAND_TIMEOUT_SECONDS = 10
MAX_OUTPUT_BYTES = 64 * 1024
MAX_FILE_BYTES = 64 * 1024
MIN_TOKEN_LENGTH = 32
NAME = re.compile(r"[a-z][a-z0-9_-]{0,40}")

# Die feste Befehlsliste: Name -> Argumentliste (nie über eine Shell, nie mit Angaben des Aufrufers).
# {docker} wird beim Start durch den konfigurierten Pfad ersetzt.
CHECKS = {
    "containers": ["{docker}", "ps", "--all", "--no-trunc", "--format", "{{json .}}"],
    # Stacks aus den Labels der Container: braucht kein Compose-Plugin auf dem Host (Portainer bringt sein eigenes mit)
    "stacks": ["{docker}", "ps", "--all", "--format", '{{.Label "com.docker.compose.project"}}\t{{.Names}}\t{{.State}}'],
    "images": ["{docker}", "images", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.CreatedSince}}\t{{.Size}}"],
    "ports": ["ss", "-H", "-tln"],
    "disk": ["df", "-h", "-x", "tmpfs", "-x", "devtmpfs", "-x", "overlay"],
    "memory": ["free", "-m"],
    "uptime": ["uptime"],
}
DESCRIPTIONS = {
    "containers": "Alle Container mit Image, Zustand und Ports (docker ps --all)",
    "stacks": "Compose-Stacks mit ihren Containern und deren Zustand (aus den Container-Labels)",
    "images": "Lokale Images",
    "ports": "Lauschende TCP-Ports (ss -tln)",
    "disk": "Belegung der Dateisysteme (df -h)",
    "memory": "Arbeitsspeicher (free -m)",
    "uptime": "Laufzeit und Last (uptime)",
}
# Reihenfolge und Auswahl für /snapshot (ohne „images“: lang und selten nötig)
SNAPSHOT = ("uptime", "containers", "stacks", "ports", "disk", "memory")


class ConfigError(Exception):
    pass


def load_config(path):
    """Liest die lokale Konfiguration: Pfad zu docker und die freigegebenen Dateien (Schlüssel -> absoluter Pfad)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Konfiguration nicht lesbar: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("Die Konfiguration muss ein JSON-Objekt sein.")
    docker = data.get("docker", "docker")
    files = data.get("files", {})
    if not isinstance(docker, str) or not docker or any(c.isspace() for c in docker):
        raise ConfigError("„docker“ muss ein Pfad ohne Leerzeichen sein.")
    if not isinstance(files, dict):
        raise ConfigError("„files“ muss ein Objekt aus Schlüssel und Pfad sein.")
    allowed = {}
    for key, value in files.items():
        if not isinstance(key, str) or not NAME.fullmatch(key):
            raise ConfigError(f"Ungültiger Dateischlüssel: {key!r}")
        if not isinstance(value, str) or not os.path.isabs(value) or ".." in Path(value).parts:
            raise ConfigError(f"Der Pfad zu {key!r} muss absolut sein und darf kein „..“ enthalten.")
        allowed[key] = value
    return {"docker": docker, "files": allowed}


def load_token(path):
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Token-Datei nicht lesbar: {exc}") from exc
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(f"Das Token braucht mindestens {MIN_TOKEN_LENGTH} Zeichen.")
    return token


def run_check(name, config, runner=subprocess.run):
    """Führt genau den hinterlegten Befehl aus. Der Aufrufer bestimmt nur den Namen."""
    args = [part.replace("{docker}", config["docker"]) for part in CHECKS[name]]
    started = time.monotonic()
    try:
        done = runner(
            args, capture_output=True, timeout=COMMAND_TIMEOUT_SECONDS, shell=False, stdin=subprocess.DEVNULL,
            # DOCKER_CONFIG zeigt bewusst ins Leere: Das Dienstkonto hat kein Home und braucht keine Docker-Konfiguration
            env={
                "PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"), "LC_ALL": "C",
                "DOCKER_CONFIG": "/nonexistent/tw-diagnose-docker",
            },
        )
        output = (done.stdout or b"")[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
        error = (done.stderr or b"")[:2000].decode("utf-8", errors="replace").strip()
        ok = done.returncode == 0
    except subprocess.TimeoutExpired:
        output, error, ok = "", f"Zeitlimit nach {COMMAND_TIMEOUT_SECONDS} s", False
    except OSError as exc:
        output, error, ok = "", f"Befehl nicht ausführbar: {exc.strerror or exc}", False
    result = {
        "name": name, "description": DESCRIPTIONS[name], "ok": ok, "output": output,
        "error": "" if ok else (error or "Befehl endete mit Fehler"),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    if name == "containers" and ok:
        result["items"] = _container_rows(output)
    if name == "stacks" and ok:
        result["output"] = _stack_summary(output)
    return result


def _stack_summary(output):
    """Fasst die Zeilen „Stack<TAB>Container<TAB>Zustand“ je Stack zusammen."""
    stacks = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        stacks.setdefault(parts[0].strip() or "(ohne Stack)", []).append((parts[1].strip(), parts[2].strip()))
    lines = []
    for stack in sorted(stacks):
        members = sorted(stacks[stack])
        running = sum(1 for _name, state in members if state == "running")
        detail = ", ".join(f"{name} ({state})" for name, state in members)
        lines.append(f"{stack}: {running} von {len(members)} laufen – {detail}")
    return "\n".join(lines)


def _container_rows(output):
    rows = []
    for line in output.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            rows.append({key: str(item.get(key, "")) for key in ("Names", "Image", "State", "Status", "Ports")})
    return rows


def read_file(key, config):
    path = config["files"][key]
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        return {"key": key, "path": path, "ok": False, "content": "", "truncated": False, "error": exc.strerror or str(exc)}
    return {
        "key": key, "path": path, "ok": True, "truncated": len(data) > MAX_FILE_BYTES,
        "content": data[:MAX_FILE_BYTES].decode("utf-8", errors="replace"), "error": "",
    }


def snapshot(config, runner=subprocess.run):
    return {"checks": [run_check(name, config, runner) for name in SNAPSHOT], "files": sorted(config["files"])}


def make_handler(config, token, runner=subprocess.run):
    class Handler(BaseHTTPRequestHandler):
        server_version = "KIKokonPiDiagnose/1"

        def log_message(self, *_args):  # keine Anfragen ins Log (auch keine Token-Fehlversuche mit Inhalt)
            return

        def _send(self, status, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self):
            header = self.headers.get("Authorization", "")
            given = header[7:].strip() if header.startswith("Bearer ") else ""
            return hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))

        def do_GET(self):  # noqa: N802 - Name von http.server vorgegeben
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            if path == "/checks":
                return self._send(200, {
                    "checks": [{"name": n, "description": DESCRIPTIONS[n]} for n in CHECKS],
                    "files": sorted(config["files"]),
                })
            if path == "/snapshot":
                return self._send(200, snapshot(config, runner))
            if path.startswith("/check/"):
                name = path[len("/check/"):]
                if name not in CHECKS:
                    return self._send(404, {"error": "unknown_check"})
                return self._send(200, run_check(name, config, runner))
            if path.startswith("/file/"):
                key = path[len("/file/"):]
                if key not in config["files"]:
                    return self._send(404, {"error": "unknown_file"})
                return self._send(200, read_file(key, config))
            return self._send(404, {"error": "not_found"})

        def _read_only(self):
            self._send(405, {"error": "read_only"})

        do_POST = do_PUT = do_DELETE = do_PATCH = _read_only  # noqa: N815

    return Handler


def make_server(config, token, port, bind="127.0.0.1", runner=subprocess.run):
    return ThreadingHTTPServer((bind, port), make_handler(config, token, runner))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lesende Diagnose für den Raspberry Pi (feste Befehlsliste, Token-geschützt)")
    parser.add_argument("--config", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--bind", default="127.0.0.1", help="Adresse, an die der Dienst bindet (Standard: nur lokal)")
    args = parser.parse_args(argv)
    try:
        config, token = load_config(args.config), load_token(args.token_file)
    except ConfigError as exc:
        parser.error(str(exc))
    server = make_server(config, token, args.port, args.bind)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
