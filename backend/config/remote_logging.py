"""Optionale Log-Weiterleitung vor dem Datenbankstart."""

import json
import logging
import os
import queue
import re
import socket
import ssl
import threading
import traceback
from datetime import datetime, timezone
from ipaddress import ip_address


logger = logging.getLogger(__name__)
_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_HOST = re.compile(r"(?!-)[a-zA-Z0-9-]{1,63}(?<!-)(?:\.(?!-)[a-zA-Z0-9-]{1,63}(?<!-))*")
# Nur am Anfang eines Namens nach Geheimwörtern suchen. Der Lookahead prüft
# den Inhalt einmal, der possessive Quantifizierer liest den ganzen Namen.
_SECRET_NAME = r"(?=[\w-]*(?:token|password|passwort|passwd|secret|api[_-]?key|authorization|access[_-]?key))[\w-]++"
_CREDENTIALS = re.compile(
    rf"""(?ix)
    (?P<url>://)[^/\s?#]+@
    | (?P<key>(?:(?<![\w-]){_SECRET_NAME}|\b(?:key|pwd|signature))['"]?\s*[:=]\s*)
      (?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|(?:(?:basic|bearer|token)\s+)?[^\s&,;]+)
    | (?P<scheme>\b(?:bearer|basic|token)\s+)[^\s,;]+
    | \b(?:ghp|gho|github_pat|glpat|xox[abp]|sk|pk)[_-][\w-]{{10,}}
    """
)


def _valid_host(host):
    try:
        ip_address(host)
    except ValueError:
        return len(host) <= 253 and _HOST.fullmatch(host) is not None
    return True


def configure(config, env, stage):
    def option(name, default=""):
        return env.get("KIKOKON_LOG_" + name, "").strip() or default

    enabled = option("ENABLED", "false").lower()
    if enabled in {"false", "0", "no", "off"}:
        return
    host = option("HOST")
    port = option("PORT")
    fmt = option("FORMAT", "syslog").lower()
    transport = option("TRANSPORT", "udp").lower()
    level = option("LEVEL", "INFO").upper()
    if not (
        enabled in {"true", "1", "yes", "on"}
        and _valid_host(host)
        and re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535
        and fmt in {"syslog", "gelf"}
        and transport in {"udp", "tcp", "tls"}
        and level in _LEVELS
    ):
        logger.warning("Ungültige KIKOKON_LOG_* Konfiguration. Log-Weiterleitung deaktiviert.")
        return

    config["handlers"]["remote"] = {
        "()": RemoteHandler, "host": host, "port": int(port), "stage": stage,
        "fmt": fmt, "transport": transport, "minimum": level,
    }
    for target in (config["root"], *config["loggers"].values()):
        target["handlers"].append("remote")


def _severity(level):
    if level >= logging.CRITICAL:
        return 2
    if level >= logging.ERROR:
        return 3
    if level >= logging.WARNING:
        return 4
    if level >= logging.INFO:
        return 6
    return 7


class RemoteHandler(logging.Handler):
    """Ein Sender pro Prozess, auch bei vorab geladenen Gunicorn-Workern."""

    def __init__(self, host, port, stage, fmt, transport, minimum):
        super().__init__(minimum)
        self.address = (host, port)
        self.stage = stage
        self.fmt = fmt
        self.transport = transport
        self._secrets = sorted(
            (value for key, value in os.environ.items()
             if len(value) >= 4 and re.fullmatch(_SECRET_NAME, key, re.I)),
            key=len, reverse=True,
        )
        self.queue = queue.Queue(maxsize=256)
        self.dropped = 0
        self._sender = None
        self._stop = threading.Event()

    def emit(self, record):
        if record.name == logger.name or self._stop.is_set():
            return
        try:
            if self._sender is None:
                sender = threading.Thread(target=self._run, name="remote-logging", daemon=True)
                sender.start()
                self._sender = sender
            self.queue.put_nowait(record)
        except (queue.Full, RuntimeError):
            self.dropped += 1

    def close(self):
        self._stop.set()
        super().close()

    def _redact(self, text):
        for value in self._secrets:
            text = text.replace(value, "***")
        return _CREDENTIALS.sub(lambda m: (m["url"] or m["key"] or m["scheme"] or "") + "***", text)

    def _redact_and_limit(self, text, limit):
        redacted = self._redact(text)
        if len(redacted) <= limit:
            return redacted
        marker = "… [gekürzt]"
        return redacted[:limit - len(marker)] + marker

    def _encode(self, record):
        message = self._redact_and_limit(record.getMessage(), 8000)
        error = ""
        if record.exc_info:
            error = self._redact_and_limit("".join(traceback.format_exception(*record.exc_info)), 32000)
        module = self._redact(record.name)
        severity = _severity(record.levelno)
        if self.fmt == "gelf":
            data = {
                "version": "1.1", "host": self.stage, "timestamp": record.created,
                "level": severity, "_module": module, "_stage": self.stage,
                "short_message": message,
            }
            if error:
                data["full_message"] = error
            payload = json.dumps(data, ensure_ascii=False).encode()
            return payload if self.transport == "udp" else payload + b"\0"

        timestamp = datetime.fromtimestamp(record.created, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        header = f"<{8 + severity}>1 {timestamp} {self.stage} kikokon - - - "
        data = {"module": module, "stage": self.stage, "message": message, "error": error}
        payload = (header + "\ufeff" + json.dumps(data, ensure_ascii=False)).encode()
        if self.transport == "udp":
            return payload
        return str(len(payload)).encode() + b" " + payload

    def _connect(self):
        if self.transport == "udp":
            sock = socket.socket(socket.AF_INET6 if ":" in self.address[0] else socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2)
            return sock
        sock = socket.create_connection(self.address, timeout=2)
        if self.transport == "tls":
            try:
                return ssl.create_default_context().wrap_socket(sock, server_hostname=self.address[0])
            except Exception:
                sock.close()
                raise
        return sock

    def _run(self):
        sock = None
        try:
            while not self._stop.is_set():
                try:
                    record = self.queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    payload = self._encode(record)
                    if sock is None:
                        sock = self._connect()
                    if self.transport == "udp":
                        sock.sendto(payload, self.address)
                    else:
                        sock.sendall(payload)
                except Exception:
                    # Fehler aus Formatierung und Transport dürfen den Sender nicht beenden.
                    if sock is not None:
                        sock.close()
                        sock = None
                    with self.lock:
                        self.dropped += 1
                finally:
                    self.queue.task_done()
        finally:
            if sock is not None:
                sock.close()
