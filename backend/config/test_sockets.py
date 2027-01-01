"""Capability check for tests that need a real local TCP server."""

import os
import socket


def sockets_available() -> bool:
    # CI and the independent worker verification must exercise the real servers.
    if os.environ.get("TW_REQUIRE_TEST_SOCKETS") == "1":
        return True
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
    except PermissionError:
        return False
    return True
