"""TW-854: HTTPS-Angabe, Platz für lange Rollenlisten und OpenShift-Vorlage der Brücke.

Das Verhalten am echten nginx prüfen docker/login-proxy-probe.sh, docker/portal-bridge-probe.sh und tests/login/pruefen.py.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

from config import portal_roles

try:  # gunicorn braucht Unix
    from gunicorn.config import Config
    from gunicorn.http.errors import LimitRequestHeaders
    from gunicorn.http.parser import RequestParser
except ImportError:
    RequestParser = None

REPO_ROOT = Path(__file__).resolve().parents[2]
SWITCH_SCRIPT = "docker/nginx-login-proxy.sh"
BRIDGE_SCRIPT = "docker/portal-bridge.sh"
BRIDGE, OAUTH2_PROXY = "openshift/portal-bridge.example.yaml", "openshift/oauth2-proxy.example.yaml"
GUNICORN_DEFAULT = 8190
needs_shell = skipUnless(shutil.which("sh"), "braucht eine Shell")


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def _large_buffers(source: str) -> tuple[int, int]:
    """Anzahl und Größe in Byte aus der einzigen Angabe large_client_header_buffers."""
    ((number, kilobytes),) = re.findall(r"^\s*large_client_header_buffers (\d+) (\d+)k;$", source, re.MULTILINE)
    return int(number), int(kilobytes) * 1024


def _switch(value: str) -> dict[str, str]:
    """Dateien, die das Startskript des Frontends anlegt. Beide lagen vorher schon da."""
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        (folder / "switch.sh").write_text(_text(SWITCH_SCRIPT), encoding="utf-8", newline="\n")
        for name in ("login-proxy.inc", "login-proxy.conf"):
            (folder / name).write_text("alt", encoding="utf-8")
        subprocess.run(
            [shutil.which("sh"), "switch.sh", "login-proxy.inc"], cwd=folder, check=True, capture_output=True, timeout=30,
            env={**os.environ, "KIKOKON_LOGIN_PROXY_ENABLED": value},
        )
        return {path.name: path.read_text(encoding="utf-8") for path in folder.glob("login-proxy*")}


class ForwardedProtoTests(SimpleTestCase):
    def test_nginx_sets_the_value_itself_for_every_path_to_the_backend(self):
        blocks = [block for block in re.split(r"\n    location ", _text("docker/nginx.conf")) if "proxy_pass" in block]
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            with self.subTest(block[:10]):
                self.assertEqual(re.findall(r"X-Forwarded-Proto (\S+);", block), ["$forwarded_proto"])
                own, switch = block.index("set $forwarded_proto $scheme;"), block.index("include /etc/nginx/conf.d/login-proxy*.inc;")
                self.assertLess(own, switch)
        self.assertNotIn("http_x_forwarded_proto", _text("docker/nginx.conf"))

    @needs_shell
    def test_only_the_switch_passes_http_and_https_on(self):
        self.assertEqual(_switch("false"), {})
        files = _switch("true")
        self.assertIn("set $forwarded_proto $login_proxy_proto;", files["login-proxy.inc"])
        (rules,) = re.findall(r"map \$http_x_forwarded_proto \$login_proxy_proto \{(.*?)\}", files["login-proxy.conf"], re.DOTALL)
        self.assertEqual(dict(re.findall(r"(\S+) (\S+);", rules)), {"default": "$scheme", "http": "http", "https": "https"})

    def test_bridge_sets_https_itself(self):
        self.assertEqual(re.findall(r"X-Forwarded-Proto (\S+);", _text(BRIDGE_SCRIPT)), ["https"])


class HstsTests(SimpleTestCase):
    def test_compose_passes_the_values_on(self):
        environment = yaml.safe_load(_text("docker/docker-compose.login-proxy.yml"))["services"]["backend"]["environment"]
        for name in ("SECURE_HSTS_SECONDS", "SECURE_HSTS_INCLUDE_SUBDOMAINS"):
            self.assertIn(f"{name}=${{{name}:-}}", environment)
            self.assertIn(f"\n{name}=\n", _text("deploy/compose.env.example"))


class HeaderSizeTests(SimpleTestCase):
    def test_home_use_keeps_the_limits_of_nginx(self):
        self.assertNotRegex(_text("docker/nginx.conf"), r"client_header_buffer|error_page")

    @needs_shell
    def test_longest_roles_fit_through_every_station(self):
        _, bridge = _large_buffers(_text(BRIDGE_SCRIPT))
        _, frontend = _large_buffers(_switch("true")["login-proxy.conf"])
        # Auch wenn jedes Zeichen der Rollen zwei Byte braucht, bis auf wenige Zeichen für den Namen der Kopfzeile
        self.assertGreaterEqual(bridge, 2 * portal_roles.MAX_LENGTH)
        self.assertGreaterEqual(frontend, bridge)
        self.assertGreaterEqual(self.gunicorn_limit("192.0.2.0/24"), frontend)

    @needs_shell
    def test_backend_keeps_the_default_without_a_login_proxy(self):
        self.assertEqual(self.gunicorn_limit(""), GUNICORN_DEFAULT)

    def gunicorn_limit(self, trusted_proxies: str) -> int:
        """Startet das echte entrypoint.sh. Ersetzt sind nur manage.py, gunicorn und id, die Einstellungen sind echt."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name, script in {
                "python": 'if [ "$1" = "manage.py" ]; then exit 0; fi\nexec "$REAL_PYTHON" "$@"\n',
                "gunicorn": 'echo "GUNICORN $*"\n',
                # Hier geht es nur um die Grenze. Ohne Benutzerwechsel gilt der Test auch dort, wo nur root an das Python der CI kommt.
                "id": "echo 1000\n",
            }.items():
                (folder / name).write_text("#!/bin/sh\n" + script, encoding="utf-8", newline="\n")
                (folder / name).chmod(0o755)
            start = folder / "entrypoint.sh"
            start.write_text(_text("backend/entrypoint.sh").replace("/app/data", folder.as_posix()), encoding="utf-8", newline="\n")
            env = {
                **os.environ, "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}", "REAL_PYTHON": sys.executable, "DATABASE_URL": "",
                "KIKOKON_PROFILE": "entwicklung", "KIKOKON_DATA_DIR": str(folder), "KIKOKON_TRUSTED_PROXIES": trusted_proxies,
            }
            env.pop("KIKOKON_CONFIG_FILE", None)
            result = subprocess.run(
                [shutil.which("sh"), start.as_posix()], cwd=REPO_ROOT / "backend", env=env, capture_output=True, encoding="utf-8", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        # Der Name mit Unterstrich ist kein Tippfehler, so heißt die Option in gunicorn.
        limit = re.search(r"^GUNICORN .*--limit-request-field_size (\d+)", result.stdout, re.MULTILINE)
        self.assertIsNotNone(limit, result.stdout)
        return int(limit[1])

    @skipUnless(RequestParser, "gunicorn läuft nur unter Unix")
    def test_gunicorn_accepts_long_roles_only_with_the_larger_limit(self):
        def roles(limit):
            config = Config()
            config.set("limit_request_field_size", limit)
            raw = f"GET / HTTP/1.1\r\nHost: testserver\r\nX-PVP-ROLES: {'x' * portal_roles.MAX_LENGTH}\r\n\r\n".encode()
            return dict(next(RequestParser(config, iter([raw]), ("192.0.2.1", 1234))).headers)["X-PVP-ROLES"]

        self.assertEqual(len(roles(self.gunicorn_limit("192.0.2.0/24"))), portal_roles.MAX_LENGTH)
        with self.assertRaises(LimitRequestHeaders):
            roles(GUNICORN_DEFAULT)

    @needs_shell
    def test_too_large_request_gets_a_message_and_never_reaches_the_log(self):
        for source, rule in (
            (_text("docker/nginx.conf"), _switch("true")["login-proxy.conf"]), (_text(BRIDGE_SCRIPT), _text(BRIDGE_SCRIPT)),
        ):
            self.assertIn("error_page 494 = @angaben_zu_gross;", rule)
            self.assertRegex(source, r'location @angaben_zu_gross \{[^}]*(types \{ \}[^}]*)?return 431 "[^"$]+zu groß[^"$]+";')
        # nginx nennt den Anfang einer zu langen Kopfzeile erst ab der Stufe „info“.
        self.assertRegex(_text(BRIDGE_SCRIPT), r"error_log /dev/stderr warn;")


class BridgeMatchesOauth2ProxyTests(SimpleTestCase):
    """Beide Vorlagen stehen an derselben Stelle vor KIKokon und sind gleich abgesichert."""

    def one(self, file: str, kind: str, name: str = "") -> dict:
        documents = [doc for doc in yaml.safe_load_all(_text(file)) if doc]
        (document,) = [doc for doc in documents if doc["kind"] == kind and name in doc["metadata"]["name"]]
        return document

    def test_backend_accepts_only_known_services(self):
        policy = self.one(BRIDGE, "NetworkPolicy", "backend")
        self.assertEqual(policy, self.one(OAUTH2_PROXY, "NetworkPolicy", "backend"))
        backend = self.one("openshift/backend-deployment.yaml", "Deployment")["spec"]["template"]["metadata"]["labels"]
        self.assertEqual(policy["spec"]["podSelector"]["matchLabels"], backend)

    def test_frontend_is_restricted_in_the_same_way(self):
        rules = []
        for file in (BRIDGE, OAUTH2_PROXY):
            spec = self.one(file, "NetworkPolicy", "frontend")["spec"]
            own = self.one(file, "Deployment")["spec"]["template"]["metadata"]["labels"]
            self.assertEqual(spec["ingress"][0]["from"].pop(0), {"podSelector": {"matchLabels": own}})
            rules.append(spec)
        self.assertEqual(*rules)

    def test_pod_gets_no_service_account_token(self):
        for file in (BRIDGE, OAUTH2_PROXY):
            self.assertIs(self.one(file, "Deployment")["spec"]["template"]["spec"].get("automountServiceAccountToken"), False, file)

    def test_route_waits_as_long_as_nginx(self):
        for file in (BRIDGE, OAUTH2_PROXY):
            annotations = self.one(file, "Route")["metadata"].get("annotations")
            self.assertEqual(annotations, {"haproxy.router.openshift.io/timeout": "180s"}, file)
        self.assertIn("proxy_read_timeout 180s;", _text(BRIDGE_SCRIPT))
