"""Tests für [TW-393] Erreichbarkeit des Workers eingrenzen.

Deckt ab:
- Konfigurierbare Bind-Adresse des Worker-Agenten via WORKER_BIND (Standard: 0.0.0.0).
- Interne Job-Aufrufe in imac_worker_preview_routes.py nutzen passende lokale Zieladresse.
- Manuelles Firewall-Skript scripts/imac-worker/setup-worker-firewall.sh:
  - gültige Bash-Syntax, keine konkreten IP-Adressen im Skript (nur Platzhalter),
  - Dry-Run als Standard (führt ohne --apply keine Firewall-Befehle aus),
  - deckt Port 8099 und die Vorschau-Ports (Host + Docker DOCKER-USER) nur für die übergebene Quelle ab,
  - lehnt fehlende/ungültige Quellen und Platzhalter ab.
- Dokumentation (TEIL 8 in docs/worker-setup.md) und systemd-Unit dokumentieren
  WORKER_BIND sowie manuelle Firewall-Regeln ohne konkrete LAN-Adressen.
- Kein automatisches Ändern der Firewall durch ThreadWeaver-Backend, Worker-Agent oder Installer.
"""
import importlib.util
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest import mock, skipUnless
from urllib.request import urlopen

from django.test import SimpleTestCase
from config.test_sockets import sockets_available

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENT_PATH = REPO_ROOT / "scripts" / "imac-worker" / "imac-worker-agent.py"
SERVICE_UNIT_PATH = REPO_ROOT / "scripts" / "imac-worker" / "imac-worker-agent.service"
FIREWALL_SCRIPT_PATH = REPO_ROOT / "scripts" / "imac-worker" / "setup-worker-firewall.sh"
PREVIEW_ROUTES_PATH = REPO_ROOT / "scripts" / "imac_worker_preview_routes.py"
PREVIEW_SLOTS_PATH = REPO_ROOT / "scripts" / "imac_worker_preview_slots.py"
INSTALL_AGENT_SCRIPT = REPO_ROOT / "scripts" / "install-worker-agent.sh"
INSTALL_PREVIEW_SCRIPT = REPO_ROOT / "scripts" / "install-worker-preview-routes.sh"
SELF_UPDATE_SCRIPT = REPO_ROOT / "scripts" / "imac-worker-self-update.sh"
BACKEND_WORKER_SERVICE = REPO_ROOT / "backend" / "apps" / "ai_assistant" / "worker_service.py"
SETUP_DOC_PATH = REPO_ROOT / "docs" / "worker-setup.md"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@skipUnless(AGENT_PATH.exists() and PREVIEW_ROUTES_PATH.exists(), "scripts/ nicht vorhanden")
class WorkerAgentBindAddressTests(SimpleTestCase):
    """Prüft WORKER_BIND im Worker-Agenten und in den eingebundenen Preview-Routen."""

    def setUp(self):
        self.agent = _load_module("worker_agent_bind_test", AGENT_PATH)
        self.preview = _load_module("imac_worker_preview_routes_bind_test", PREVIEW_ROUTES_PATH)

    def test_default_bind_host_is_all_interfaces(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKER_BIND", None)
            self.assertEqual(self.agent.resolve_bind_host(), "0.0.0.0")
        with mock.patch.dict(os.environ, {"WORKER_BIND": "   "}, clear=False):
            self.assertEqual(self.agent.resolve_bind_host(), "0.0.0.0")

    def test_bind_host_reads_imac_worker_bind_env(self):
        with mock.patch.dict(os.environ, {"WORKER_BIND": " 127.0.0.1 "}, clear=False):
            self.assertEqual(self.agent.resolve_bind_host(), "127.0.0.1")

    @skipUnless(sockets_available(), "Lokale TCP-Server in der Sandbox gesperrt")
    def test_create_http_server_binds_to_configured_address(self):
        with mock.patch.dict(os.environ, {"WORKER_BIND": "127.0.0.1"}, clear=False):
            server = self.agent.create_http_server(port=0)
        try:
            host, port = server.server_address[:2]
            self.assertEqual(host, "127.0.0.1")
            self.assertGreater(port, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            with urlopen(f"http://127.0.0.1:{port}/status", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(payload["is_awake"])
        finally:
            server.shutdown()
            server.server_close()

    def test_main_block_uses_configurable_bind_not_hardcoded_zero(self):
        source = AGENT_PATH.read_text(encoding="utf-8")
        self.assertNotIn('ThreadingHTTPServer(("0.0.0.0"', source)
        self.assertIn("WORKER_BIND", source)
        self.assertIn("create_http_server", source)

    def test_preview_routes_local_agent_host_follows_imac_worker_bind(self):
        with mock.patch.dict(os.environ, {"WORKER_BIND": ""}, clear=False):
            self.assertEqual(self.preview._local_agent_host(), "127.0.0.1")
        with mock.patch.dict(os.environ, {"WORKER_BIND": "0.0.0.0"}, clear=False):
            self.assertEqual(self.preview._local_agent_host(), "127.0.0.1")
        with mock.patch.dict(os.environ, {"WORKER_BIND": "::"}, clear=False):
            self.assertEqual(self.preview._local_agent_host(), "127.0.0.1")
        with mock.patch.dict(os.environ, {"WORKER_BIND": "127.0.0.2"}, clear=False):
            self.assertEqual(self.preview._local_agent_host(), "127.0.0.2")
        with mock.patch.dict(os.environ, {"WORKER_BIND": "::1"}, clear=False):
            self.assertEqual(self.preview._local_agent_host(), "[::1]")

        captured_urls = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"state":"RUNNING"}'

        def fake_urlopen(req, timeout=5):
            captured_urls.append(req.full_url)
            return _Resp()

        env = {"WORKER_BIND": "127.0.0.2", "WORKER_PORT": "8099", "WORKER_TOKEN": ""}
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(self.preview.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            self.preview._build_job("a" * 32)
        self.assertEqual(captured_urls, ["http://127.0.0.2:8099/jobs/" + "a" * 32])


@skipUnless(AGENT_PATH.exists(), "scripts/ nicht vorhanden")
class WorkerFirewallScriptTests(SimpleTestCase):
    """Prüft das manuelle Firewall-Skript scripts/imac-worker/setup-worker-firewall.sh."""

    def test_firewall_script_exists_and_passes_bash_syntax_check(self):
        self.assertTrue(FIREWALL_SCRIPT_PATH.is_file(), "Firewall-Skript fehlt")
        res = subprocess.run(["bash", "-n", str(FIREWALL_SCRIPT_PATH)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"Syntaxfehler: {res.stderr}")

    def test_firewall_script_contains_no_concrete_ip_addresses(self):
        text = FIREWALL_SCRIPT_PATH.read_text(encoding="utf-8")
        # Keine konkreten IPv4-Adressen (weder LAN noch Beispiel-IPs) im Skript – nur Platzhalter
        found_ips = re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)
        self.assertEqual(found_ips, [], f"Konkrete IP-Adressen im Firewall-Skript gefunden: {found_ips}")
        self.assertIn("<KIKOKON_SERVER_IP>", text)
        self.assertIn("<LAN_INTERFACE>", text)

    def test_firewall_script_requires_source_ip_and_rejects_placeholders_and_invalid_values(self):
        # Ohne Argumente -> Abbruch mit Hilfe und Platzhalter
        res_empty = subprocess.run(["bash", str(FIREWALL_SCRIPT_PATH)], capture_output=True, text=True, check=False)
        self.assertNotEqual(res_empty.returncode, 0)
        combined = res_empty.stdout + res_empty.stderr
        self.assertIn("<KIKOKON_SERVER_IP>", combined)

        # Wörtlicher Platzhalter -> abgelehnt
        res_ph = subprocess.run(
            ["bash", str(FIREWALL_SCRIPT_PATH), "<KIKOKON_SERVER_IP>", "<LAN_INTERFACE>"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(res_ph.returncode, 0)

        # Ungültige IP / Shell-Injection -> abgelehnt
        res_bad = subprocess.run(
            ["bash", str(FIREWALL_SCRIPT_PATH), "not-an-ip;id", "eth0"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(res_bad.returncode, 0)

        # Ungültiger Interface-Name -> abgelehnt
        res_iface = subprocess.run(
            ["bash", str(FIREWALL_SCRIPT_PATH), "198.51.100.10", "eth0;id"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(res_iface.returncode, 0)

    def test_firewall_script_defaults_to_dry_run_without_executing_firewall_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "invoked.log"
            for tool in ("ufw", "iptables"):
                stub = Path(tmp) / tool
                stub.write_text(f"#!/usr/bin/env bash\necho {tool} \"$@\" >> \"{log_file}\"\n", encoding="utf-8")
                os.chmod(stub, stat.S_IRWXU)

            env = {**os.environ, "PATH": f"{tmp}:{os.environ.get('PATH', '')}"}
            res = subprocess.run(
                ["bash", str(FIREWALL_SCRIPT_PATH), "198.51.100.10", "enp3s0"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr} stdout={res.stdout}")
            self.assertFalse(log_file.exists(), "Dry-Run darf ufw/iptables nicht ausführen!")

            out = res.stdout
            self.assertIn("DRY-RUN", out.upper())
            self.assertIn("198.51.100.10", out)
            self.assertIn("8099", out)
            # Vorschau-Ports abgedeckt (Backend-FE, Backend-BE, Static-FE, Simulator)
            for port_range in ("3090:3094", "8090:8094", "3101:3120", "3201:3220"):
                self.assertIn(port_range, out, f"Portbereich {port_range} fehlt in der Ausgabe")
            # Sowohl ufw (Host-Schicht) als auch DOCKER-USER (Docker-Container-Ports) mit ctorigdstport
            self.assertIn("ufw", out)
            self.assertIn("DOCKER-USER", out)
            self.assertIn("ctorigdstport", out)
            self.assertIn("22/tcp", out)
            self.assertNotIn("3088", out)
            self.assertNotIn("8088", out)

    def test_firewall_script_supports_cidr_custom_port_and_optional_staging_ports(self):
        env = {**os.environ, "WORKER_PORT": "8199"}
        res = subprocess.run(
            ["bash", str(FIREWALL_SCRIPT_PATH), "198.51.100.0/24", "eth0", "--include-staging"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"stderr={res.stderr} stdout={res.stdout}")
        self.assertIn("198.51.100.0/24", res.stdout)
        self.assertIn("8199", res.stdout)
        self.assertIn("3088", res.stdout)
        self.assertIn("8088", res.stdout)

    def test_firewall_script_apply_requires_root(self):
        if os.geteuid() == 0:
            self.skipTest("Test läuft bereits als root")
        res = subprocess.run(
            ["bash", str(FIREWALL_SCRIPT_PATH), "198.51.100.10", "eth0", "--apply"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("root", (res.stdout + res.stderr).lower())


@skipUnless(SETUP_DOC_PATH.exists() and SERVICE_UNIT_PATH.exists(), "docs/ oder scripts/ nicht vorhanden")
class WorkerReachabilityDocsAndNoAutoFirewallTests(SimpleTestCase):
    """Prüft Doku, systemd-Unit und dass ThreadWeaver die Firewall niemals automatisch ändert."""

    def test_systemd_unit_and_install_scripts_support_imac_worker_bind(self):
        unit = SERVICE_UNIT_PATH.read_text(encoding="utf-8")
        self.assertIn("WORKER_BIND=0.0.0.0", unit)

        install_agent = INSTALL_AGENT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("WORKER_BIND", install_agent)
        res = subprocess.run(["bash", "-n", str(INSTALL_AGENT_SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)

        install_preview = INSTALL_PREVIEW_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("WORKER_BIND", install_preview)
        res2 = subprocess.run(["bash", "-n", str(INSTALL_PREVIEW_SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(res2.returncode, 0, res2.stderr)

    def test_docs_cover_bind_address_and_firewall_without_concrete_lan_addresses(self):
        doc = SETUP_DOC_PATH.read_text(encoding="utf-8")
        marker = "## TEIL 8:"
        self.assertIn(marker, doc, "Abschnitt TEIL 8 zur Worker-Erreichbarkeit fehlt in docs/worker-setup.md")
        section = doc.split(marker, 1)[1]

        self.assertIn("WORKER_BIND", section)
        self.assertIn("0.0.0.0", section)
        self.assertIn("8099", section)
        for port_hint in ("3090", "8090", "3101", "3201"):
            self.assertIn(port_hint, section, f"Vorschau-Port {port_hint} fehlt in TEIL 8")
        self.assertIn("setup-worker-firewall.sh", section)
        self.assertIn("<KIKOKON_SERVER_IP>", section)
        self.assertIn("DOCKER-USER", section)
        # Expliziter Hinweis: keine automatische Änderung durch ThreadWeaver
        self.assertRegex(section, r"nicht automatisch|niemals automatisch|kein automatisches")

        # Keine konkreten privaten/LAN-IP-Adressen im neuen Abschnitt (nur 0.0.0.0 / 127.0.0.1 erlaubt)
        ips_in_section = set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", section))
        disallowed = ips_in_section - {"0.0.0.0", "127.0.0.1"}
        self.assertEqual(disallowed, set(), f"Konkrete Adressen in TEIL 8 gefunden: {disallowed}")

    def test_no_automatic_firewall_changes_in_threadweaver_or_worker_scripts(self):
        checked_files = [
            AGENT_PATH,
            PREVIEW_ROUTES_PATH,
            PREVIEW_SLOTS_PATH,
            INSTALL_AGENT_SCRIPT,
            INSTALL_PREVIEW_SCRIPT,
            SELF_UPDATE_SCRIPT,
            BACKEND_WORKER_SERVICE,
        ]
        forbidden = re.compile(r"\b(?:ufw|iptables|ip6tables|nft|firewall-cmd)\b|setup-worker-firewall\.sh")
        for path in checked_files:
            content = path.read_text(encoding="utf-8")
            match = forbidden.search(content)
            self.assertIsNone(
                match,
                f"{path.name} darf keine Firewall-Änderungen aufrufen (Treffer: {match.group(0) if match else ''})",
            )
