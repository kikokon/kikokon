import errno
import os
import re
import socket
from pathlib import Path
from unittest import TestCase, mock

from config.test_sockets import sockets_available


class SocketAvailabilityTests(TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"TW_REQUIRE_TEST_SOCKETS": "0"})
        env.start()
        self.addCleanup(env.stop)

    @mock.patch("config.test_sockets.socket.socket")
    def test_available_socket_is_bound_to_loopback_and_closed(self, factory):
        self.assertTrue(sockets_available())
        factory.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
        server = factory.return_value.__enter__.return_value
        server.bind.assert_called_once_with(("127.0.0.1", 0))
        server.listen.assert_called_once_with(1)
        factory.return_value.__exit__.assert_called_once()

    @mock.patch("config.test_sockets.socket.socket")
    def test_permission_denied_at_creation_or_bind_or_listen(self, factory):
        server = factory.return_value.__enter__.return_value
        for operation in (factory, server.bind, server.listen):
            with self.subTest(operation=operation):
                operation.side_effect = PermissionError(errno.EPERM, "Operation not permitted")
                self.assertFalse(sockets_available())
                operation.side_effect = None

    @mock.patch("config.test_sockets.socket.socket", side_effect=OSError(errno.EMFILE, "Too many open files"))
    def test_unexpected_socket_error_is_not_hidden(self, factory):
        with self.assertRaises(OSError):
            sockets_available()

    @mock.patch.dict(os.environ, {"TW_REQUIRE_TEST_SOCKETS": "1"})
    @mock.patch("config.test_sockets.socket.socket", side_effect=PermissionError(errno.EPERM, "Operation not permitted"))
    def test_full_verification_does_not_skip_on_permission_error(self, factory):
        self.assertTrue(sockets_available())
        factory.assert_not_called()

    def test_tests_with_a_local_server_check_for_sockets(self):
        """In der Sandbox der KI-Läufe sind Sockets gesperrt; ohne Prüfung meldet jeder Lauf falsche Fehler."""
        backend = Path(__file__).resolve().parents[1]
        missing = []
        for folder in ("apps", "config"):
            for path in [*(backend / folder).rglob("tests*.py"), *(backend / folder).rglob("test_*.py")]:
                source = path.read_text(encoding="utf-8")
                if re.search(r"^[^'\"#\n]*\b(?:\w*HTTPServer|LiveServerTestCase)\(", source, re.MULTILINE) and "sockets_available()" not in source:
                    missing.append(path.relative_to(backend).as_posix())
        self.assertEqual(missing, [])
