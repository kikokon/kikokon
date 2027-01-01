"""TW-758: Die OpenShift-Vorlagen sind startfähig. Probe, Ports und Konfiguration kommen aus den Vorlagen selbst."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
OPENSHIFT_DIR = REPO_ROOT / "openshift"
PORT_SCRIPT = REPO_ROOT / "docker" / "nginx-port-80.sh"
CONTAINER_PROBE = OPENSHIFT_DIR / "container-probe.sh"
PROBES = ("startupProbe", "livenessProbe", "readinessProbe")
POD_ADDRESS = "192.0.2.10:8000"

# Startet Django mit der Umgebung aus der Vorlage und führt die übergebenen Anfragen wie das kubelet per HTTP aus.
REQUEST_RUNNER = """
import json, os, sys
import django
django.setup()
from django.test import Client
calls = json.loads(sys.stdin.read())
print("ERGEBNIS " + json.dumps([Client().get(c["path"], headers=c["headers"]).status_code for c in calls]))
"""


def _documents(name: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all((OPENSHIFT_DIR / name).read_text(encoding="utf-8")) if doc]


def _one(name: str, kind: str) -> dict:
    (document,) = [doc for doc in _documents(name) if doc["kind"] == kind]
    return document


def _container(name: str) -> dict:
    (container,) = _one(name, "Deployment")["spec"]["template"]["spec"]["containers"]
    return container


def _config_map() -> dict[str, str]:
    return _one("config-secrets.example.yaml", "ConfigMap")["data"]


def _allowed_hosts() -> list[str]:
    return _config_map()["DJANGO_ALLOWED_HOSTS"].split(",")


def _probe_headers(probe: dict) -> dict[str, str]:
    """Ohne eigenen Host-Header schickt das kubelet die Adresse des Pods."""
    headers = {header["name"]: header["value"] for header in probe["httpGet"].get("httpHeaders", [])}
    return {"Host": POD_ADDRESS, **headers}


class BackendProbeTests(SimpleTestCase):
    def setUp(self):
        self.container = _container("backend-deployment.yaml")

    def _environment(self, directory: str) -> dict[str, str]:
        """ConfigMap und Secrets der Vorlage, nur die Platzhalter <…> sind durch Testwerte ersetzt."""
        values = dict(_config_map())
        for document in _documents("config-secrets.example.yaml"):
            if document["metadata"]["name"] == "kikokon-secrets":
                values.update(document["stringData"])
        for key, value in values.items():
            if value.startswith("<"):
                values[key] = f"testwert-{key.lower()}-" + "x" * 32
        values["KIKOKON_TRUSTED_PROXIES"] = "192.0.2.0/24"
        proxy_file = Path(directory, "proxy-secret")
        proxy_file.write_text("testwert-" + "z" * 40, encoding="utf-8")
        values["KIKOKON_PROXY_SECRET_FILE"] = str(proxy_file)
        key_file = Path(directory, "secrets.key")
        key_file.write_text("testwert-" + "y" * 40, encoding="utf-8")
        values["KIKOKON_SECRETS_KEY_FILE"] = str(key_file)
        with closing(sqlite3.connect(Path(directory, "db.sqlite3"))) as db:
            db.execute("CREATE TABLE probe (id INTEGER)")
            db.commit()
        # SYSTEMROOT und TEMP braucht Python nur unter Windows.
        system = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "TEMP") if key in os.environ}
        return {**system, **values, "KIKOKON_DATA_DIR": directory, "PYTHONIOENCODING": "utf-8"}

    def _statuses(self, calls: list[dict]) -> list[int]:
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-c", REQUEST_RUNNER], cwd=BACKEND_DIR, env=self._environment(directory),
                input=json.dumps(calls), capture_output=True, encoding="utf-8", timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        (line,) = [line for line in result.stdout.splitlines() if line.startswith("ERGEBNIS ")]
        return json.loads(line.removeprefix("ERGEBNIS "))

    def test_probes_succeed_and_foreign_hosts_are_rejected(self):
        probes = [self.container[name] for name in PROBES]
        calls = [{"path": p["httpGet"]["path"], "headers": _probe_headers(p)} for p in probes]
        calls += [
            {"path": p["httpGet"]["path"], "headers": {"Host": host}}
            for p in probes for host in (POD_ADDRESS, "fremd.example.com")
        ]
        self.assertEqual(self._statuses(calls), [200] * 3 + [400] * 6)

    def test_probe_host_is_the_service_name_from_the_example_configuration(self):
        service = _one("backend-deployment.yaml", "Service")["metadata"]["name"]
        self.assertNotIn("*", _allowed_hosts())
        self.assertIn(service, _allowed_hosts())
        for name in PROBES:
            with self.subTest(probe=name):
                self.assertEqual(_probe_headers(self.container[name])["Host"], service)

    def test_first_start_has_ten_minutes_for_migrations(self):
        startup = self.container["startupProbe"]
        self.assertGreaterEqual(startup["periodSeconds"] * startup["failureThreshold"], 600)

    def test_sqlite_runs_in_exactly_one_pod(self):
        spec = _one("backend-deployment.yaml", "Deployment")["spec"]
        self.assertEqual((spec["replicas"], spec["strategy"]["type"]), (1, "Recreate"))

    def test_browser_origin_is_trusted_behind_the_tls_route(self):
        # Die Route beendet TLS, nginx meldet dem Backend http: Ohne diesen Wert scheitert jedes Speichern im Browser.
        config = _config_map()
        self.assertEqual(config["CSRF_TRUSTED_ORIGINS"], f"https://{_allowed_hosts()[0]}")


class FrontendPortTests(SimpleTestCase):
    def _listen_ports(self, *, uid: int, first_free_port: str | None) -> list[str]:
        """Führt das Startskript des Images auf der echten nginx.conf aus; `id` und der Kernelwert sind vorgegeben."""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name, source in (("port.sh", PORT_SCRIPT), ("default.conf", REPO_ROOT / "docker" / "nginx.conf")):
                (folder / name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            if first_free_port is not None:
                (folder / "limit").write_text(first_free_port + "\n", encoding="utf-8", newline="\n")
            subprocess.run(
                ["sh", "-c", f"id() {{ echo {uid}; }}; set -- default.conf limit; . ./port.sh"],
                cwd=folder, check=True, capture_output=True, timeout=30,
            )
            return re.findall(r"^\s*listen (\d+);", (folder / "default.conf").read_text(encoding="utf-8"), re.MULTILINE)

    @skipUnless(shutil.which("sh"), "braucht eine Shell")
    def test_only_8080_where_port_80_is_forbidden(self):
        self.assertEqual(self._listen_ports(uid=1000680000, first_free_port="1024"), ["8080"])
        self.assertEqual(self._listen_ports(uid=1000680000, first_free_port=None), ["8080"])

    @skipUnless(shutil.which("sh"), "braucht eine Shell")
    def test_port_80_stays_where_it_works(self):
        # Compose und Portainer: root, oder ein anderer Benutzer mit der Vorgabe von Docker (Ports ab 0 frei).
        self.assertEqual(self._listen_ports(uid=0, first_free_port="1024"), ["80", "8080"])
        self.assertEqual(self._listen_ports(uid=1000, first_free_port="0"), ["80", "8080"])

    def test_image_runs_the_script_after_rendering_the_template(self):
        dockerfile = (REPO_ROOT / "docker" / "frontend.Dockerfile").read_text(encoding="utf-8")
        # Das nginx-Image führt die Skripte nach Nummern aus; 20 erzeugt default.conf aus der Vorlage.
        self.assertIn("COPY docker/nginx-port-80.sh /docker-entrypoint.d/25-nginx-port-80.sh", dockerfile)
        self.assertIn("chmod 755 /docker-entrypoint.d/25-nginx-port-80.sh", dockerfile)
        self.assertIn("grep -q '^pid /tmp/nginx.pid;' /etc/nginx/nginx.conf", dockerfile)

    def test_manifest_uses_only_port_8080(self):
        container = _container("frontend-deployment.yaml")
        service = _one("frontend-deployment.yaml", "Service")
        ports = {port["containerPort"] for port in container["ports"]}
        ports |= {container[name]["httpGet"]["port"] for name in ("livenessProbe", "readinessProbe")}
        ports |= {port["targetPort"] for port in service["spec"]["ports"]}
        self.assertEqual(ports, {8080})


class RestrictedSecurityTests(SimpleTestCase):
    def test_pods_leave_the_user_id_to_the_cluster_and_drop_all_rights(self):
        for name in ("backend-deployment.yaml", "frontend-deployment.yaml"):
            with self.subTest(name=name):
                pod = _one(name, "Deployment")["spec"]["template"]["spec"]
                context = _container(name)["securityContext"]
                self.assertNotIn("runAsUser", {**pod.get("securityContext", {}), **context})
                self.assertTrue(context["runAsNonRoot"])
                self.assertFalse(context["allowPrivilegeEscalation"])
                self.assertEqual(context["capabilities"], {"drop": ["ALL"]})

    def test_container_probe_uses_the_example_hosts_and_the_same_limits(self):
        script = CONTAINER_PROBE.read_text(encoding="utf-8")
        for fragment in (
            f"DJANGO_ALLOWED_HOSTS={_config_map()['DJANGO_ALLOWED_HOSTS']}\n",
            "KIKOKON_PROFILE=organisation\n",
            "--cap-drop ALL",
            "no-new-privileges",
            # Docker gibt sonst alle Ports frei und verdeckt den Fehler, den OpenShift zeigt.
            "net.ipv4.ip_unprivileged_port_start=1024",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, script)


class OpenShiftGuideTests(SimpleTestCase):
    def test_guide_names_order_shared_host_and_untested_parts(self):
        guide = (OPENSHIFT_DIR / "README.md").read_text(encoding="utf-8")
        steps = ["config-secrets.yaml\n", "rollout status deployment/kikokon-backend", "frontend-deployment.yaml |", "oc get route"]
        section = guide[guide.index("## 3."):]
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        for fragment in ("httpHeaders", "DJANGO_ALLOWED_HOSTS", "container-probe.sh", "Nicht auf einem echten Cluster geprüft"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, guide)


class DataVolumeNameTests(SimpleTestCase):
    def test_claim_and_mount_use_the_same_name(self):
        self.assertEqual(_one("backend-deployment.yaml", "PersistentVolumeClaim")["metadata"]["name"], "kikokon-data")
        volumes = _one("backend-deployment.yaml", "Deployment")["spec"]["template"]["spec"]["volumes"]
        self.assertIn("kikokon-data", [v["persistentVolumeClaim"]["claimName"] for v in volumes if "persistentVolumeClaim" in v])

    def test_guide_warns_existing_installations_about_the_name(self):
        guide = (OPENSHIFT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("`kikokon-data`", guide)
        self.assertIn("oc get pvc", guide)
