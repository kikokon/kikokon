import json
import logging
import os
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from config.remote_logging import configure


def tls_receiver(server, client, hostname):
    """Echter TLS-Handshake über zwei Speicherpuffer ohne Netzwerkzugriff."""
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    sender = client.wrap_bio(incoming, outgoing, server_hostname=hostname)
    receiver = server.wrap_bio(outgoing, incoming, server_side=True)
    for peer in (sender, receiver):
        try:
            peer.do_handshake()
        except ssl.SSLWantReadError:
            pass
    sender.do_handshake()
    receiver.do_handshake()
    return sender, receiver


class RemoteLoggingTests(SimpleTestCase):
    def setUp(self):
        self.env = {
            "KIKOKON_LOG_ENABLED": "true",
            "KIKOKON_LOG_HOST": "example.org",
            "KIKOKON_LOG_PORT": "12345",
            "KIKOKON_LOG_FORMAT": "syslog",
            "KIKOKON_LOG_TRANSPORT": "udp",
            "KIKOKON_LOG_LEVEL": "WARNING",
        }

    def config(self):
        return {
            "handlers": {},
            "root": {"handlers": ["console", "file"]},
            "loggers": {
                name: {"handlers": ["console", "file"]} for name in ("kikokon", "django.request")
            },
        }

    def handler(self, **overrides):
        config = self.config()
        configure(config, self.env | overrides, "test")
        for logger in [config["root"], *config["loggers"].values()]:
            self.assertEqual(logger["handlers"], ["console", "file", "remote"])
        options = config["handlers"]["remote"].copy()
        with patch.dict(os.environ, overrides):
            handler = options.pop("()")(**options)
        self.addCleanup(handler.close)
        return handler

    def record(self, message="Prüfung", exc_info=None):
        record = logging.LogRecord("apps.example", logging.ERROR, "", 1, message, (), exc_info)
        record.created = 1700000000.125
        return record

    def test_disabled_leaves_logging_unchanged(self):
        for env in ({}, self.env | {"KIKOKON_LOG_ENABLED": "false"}):
            config = self.config()
            configure(config, env, "test")
            self.assertEqual(config["handlers"], {})
            for logger in [config["root"], *config["loggers"].values()]:
                self.assertEqual(logger["handlers"], ["console", "file"])

    def test_empty_options_use_defaults(self):
        config = self.config()
        configure(config, dict.fromkeys(self.env, ""), "test")
        self.assertEqual(config["handlers"], {})
        handler = self.handler(KIKOKON_LOG_FORMAT="", KIKOKON_LOG_TRANSPORT="", KIKOKON_LOG_LEVEL="")
        self.assertEqual((handler.fmt, handler.transport, handler.level), ("syslog", "udp", logging.INFO))
        for key in ("KIKOKON_LOG_HOST", "KIKOKON_LOG_PORT"):
            with self.subTest(key=key), self.assertLogs("config.remote_logging", "WARNING"):
                config = self.config()
                configure(config, self.env | {key: ""}, "test")
                self.assertEqual(config["handlers"], {})

    def test_invalid_configuration_warns_locally_without_values(self):
        for key, value in [
            ("ENABLED", "maybe"), ("HOST", ""), ("HOST", "https://example.org"),
            ("PORT", "65536"), ("PORT", "abc"), ("FORMAT", "json"),
            ("TRANSPORT", "http"), ("LEVEL", "unknown"),
        ]:
            with self.subTest(key=key, value=value), self.assertLogs("config.remote_logging", "WARNING") as logs:
                config = self.config()
                configure(config, self.env | {"KIKOKON_LOG_" + key: value}, "test")
                self.assertEqual(config["handlers"], {})
                if value:
                    self.assertNotIn(value, logs.output[0])

    def test_blocked_sender_drops_on_overflow_and_health_stays_available(self):
        started = threading.Event()
        release = threading.Event()

        def blocked(*args, **kwargs):
            started.set()
            release.wait(5)
            raise TimeoutError

        with patch("socket.create_connection", side_effect=blocked):
            handler = self.handler(KIKOKON_LOG_TRANSPORT="tcp")
            try:
                handler.handle(self.record())
                self.assertTrue(started.wait(2))
                for _ in range(handler.queue.maxsize + 2):
                    handler.handle(self.record())
                self.assertEqual(handler.dropped, 2)
                self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
                self.assertFalse(release.is_set())
            finally:
                handler.close()
                release.set()

    def test_gelf_udp_filters_and_masks_credentials_without_modifying_local_record(self):
        value = secrets.token_hex(12)
        with patch("socket.socket") as sock:
            handler = self.handler(KIKOKON_LOG_FORMAT="gelf", FORGEJO_API_TOKEN=value)
            source = logging.Logger("apps.example", logging.INFO)
            source.addHandler(handler)
            local = Mock(spec=logging.Handler)
            local.level = logging.INFO
            source.addHandler(local)
            source.info("Unterhalb der Schwelle")
            source.warning("Prüfung %s https://example.org/?api_key=%s", value, value)
            handler.queue.join()
            self.assertEqual(local.handle.call_args.args[0].args, (value, value))
            sock.return_value.sendto.assert_called_once()
            packet, address = sock.return_value.sendto.call_args.args
        self.assertEqual(address, ("example.org", 12345))
        data = json.loads(packet)
        self.assertEqual(data["level"], 4)
        self.assertNotIn(value, data["short_message"])
        self.assertNotIn("full_message", data)

    def test_masks_quoted_and_prefixed_secrets(self):
        handler = self.handler()
        for pattern in (
            '"password": "mit Leerzeichen {}"', "FORGEJO_API_TOKEN={}", "Authorization: Basic {}",
            "https://{}@example.org/", "https://example.org/?key={}", "ghp_{}", "token={}",
        ):
            with self.subTest(pattern=pattern):
                value = secrets.token_hex(12)
                self.assertNotIn(value.encode(), handler._encode(self.record(pattern.format(value))))

    def test_redaction_of_long_names(self):
        handler = self.handler()
        samples = [
            (part * 100000)[:100000]
            for part in ("a-", "token-", "password", f"{uuid.uuid4()}-")
        ]
        start = time.perf_counter()
        self.assertEqual([handler._redact(sample) for sample in samples], samples)
        self.assertLess(time.perf_counter() - start, 2)

    def test_redaction_of_headers_and_quoted_values(self):
        handler = self.handler()
        value = secrets.token_hex(12)
        for pattern in (
            "x-api-token: {}", "Authorization: Bearer {}", "po_test_password={}",
            'x-api-token: "mit Leerzeichen {}"', "po_test_password='mit Leerzeichen {}'",
            'message="po_test_password={}"', "key={}", "pwd={}", "signature={}",
        ):
            with self.subTest(pattern=pattern):
                self.assertNotIn(value, handler._redact(pattern.format(value)))

    def test_limits_apply_after_redaction_to_message_and_traceback(self):
        handler = self.handler(KIKOKON_LOG_FORMAT="gelf")
        value = secrets.token_hex(20000)
        try:
            raise ValueError(f"password={value} " + "a" * 32000)
        except ValueError:
            record = self.record(f"token={value} " + "a" * 8000, sys.exc_info())
        data = json.loads(handler._encode(record))
        for field, limit in (("short_message", 8000), ("full_message", 32000)):
            with self.subTest(field=field):
                self.assertEqual(len(data[field]), limit)
                self.assertIn("*** a", data[field])
                self.assertTrue(data[field].endswith("… [gekürzt]"))

    def test_syslog_udp_fields_and_redaction(self):
        received = threading.Event()
        packets = []

        def receive(payload, address):
            packets.append((payload, address))
            received.set()

        with patch("socket.socket") as sock:
            sock.return_value.sendto.side_effect = receive
            handler = self.handler()
            self.assertEqual(handler.level, logging.WARNING)
            value = secrets.token_hex(12)
            try:
                raise ValueError(f'password="mit Leerzeichen {value}"')
            except ValueError:
                handler.handle(self.record(f"Prüfung https://{value}:{value}@example.org/?token={value}", sys.exc_info()))
            self.assertTrue(received.wait(2))
            handler.queue.join()
        [(packet, address)] = packets
        self.assertEqual(address, ("example.org", 12345))
        text = packet.decode()
        self.assertTrue(text.startswith("<11>1 2023-11-14T22:13:20.125000Z test kikokon - - "))
        data = json.loads(text.split("\ufeff", 1)[1])
        self.assertEqual(data["module"], "apps.example")
        self.assertEqual(data["stage"], "test")
        self.assertIn("Traceback", data["error"])
        self.assertIn("ValueError", data["error"])
        self.assertIn("Prüfung", data["message"])
        self.assertNotIn(value, text)

    def test_gelf_tcp_fields_and_redaction(self):
        received = threading.Event()
        receiver = Mock()
        receiver.sendall.side_effect = lambda payload: received.set()
        with patch("socket.create_connection", return_value=receiver) as connect:
            handler = self.handler(KIKOKON_LOG_FORMAT="gelf", KIKOKON_LOG_TRANSPORT="tcp")
            value = secrets.token_hex(12)
            try:
                raise ValueError(f"Authorization: Bearer {value}")
            except ValueError:
                handler.handle(self.record(f'Prüfung {{"access_token": "{value}"}}', sys.exc_info()))
            self.assertTrue(received.wait(2))
            connect.assert_called_once_with(("example.org", 12345), timeout=2)
            packet = receiver.sendall.call_args.args[0]
        self.assertTrue(packet.endswith(b"\0"))
        data = json.loads(packet[:-1])
        self.assertEqual(data["version"], "1.1")
        self.assertEqual(data["timestamp"], 1700000000.125)
        self.assertEqual(data["level"], 3)
        self.assertEqual(data["host"], "test")
        self.assertEqual(data["_stage"], "test")
        self.assertEqual(data["_module"], "apps.example")
        self.assertIn("Prüfung", data["short_message"])
        self.assertIn("Traceback", data["full_message"])
        self.assertNotIn(value, packet.decode())

    def test_tls_verifies_certificate_and_hostname(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "cert.pem"
            key = Path(directory) / "key.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=example.org", "-addext", "subjectAltName=DNS:example.org",
                "-keyout", key, "-out", cert,
            ], check=True, capture_output=True)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(cert, key)

            def wrap(context, sock, server_hostname):
                sender, receiver = tls_receiver(server, context, server_hostname)
                sock.sendall.side_effect = sender.write
                sock.receiver = receiver
                return sock

            for host, trusted in [("example.org", True), ("other.example.org", True), ("example.org", False)]:
                with (
                    self.subTest(host=host, trusted=trusted),
                    patch("socket.create_connection") as connect,
                    patch.object(ssl.SSLContext, "wrap_socket", wrap),
                    patch.dict(os.environ, SSL_CERT_FILE=str(cert) if trusted else ""),
                ):
                    handler = self.handler(KIKOKON_LOG_TRANSPORT="tls", KIKOKON_LOG_HOST=host)
                    if trusted and host == "example.org":
                        handler.handle(self.record())
                        handler.queue.join()
                        size, payload = connect.return_value.receiver.read(8192).split(b" ", 1)
                        self.assertEqual(int(size), len(payload))
                        self.assertIn(b"<11>1 ", payload)
                    else:
                        with self.assertRaises(ssl.SSLCertVerificationError):
                            handler._connect()
                        connect.return_value.close.assert_called_once()
