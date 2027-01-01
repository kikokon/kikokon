"""TW-830: Vorlagen, Image und Skript der Portal-Brücke passen zusammen. Das Verhalten prüft docker/portal-bridge-probe.sh."""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = REPO_ROOT / "docker" / "portal-bridge.sh"
IDENTITY_HEADERS = (
    "X-Forwarded-User", "X-Forwarded-Role", "X-Forwarded-Groups", "X-Forwarded-Subject", "X-Forwarded-Name", "X-Forwarded-Email",
    "X-Forwarded-Participant",
)


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def _script_settings() -> set[str]:
    return set(re.findall(r"KIKOKON_PORTAL_[A-Z_]+", BRIDGE.read_text(encoding="utf-8"))) - {"KIKOKON_PORTAL_WORK_DIR"}


class BridgeScriptTests(SimpleTestCase):
    def test_bridge_drops_foreign_identity(self):
        source = BRIDGE.read_text(encoding="utf-8")
        for header in (*IDENTITY_HEADERS, "Authorization", "X-API-Key"):
            self.assertRegex(source, rf'proxy_set_header {header} "";')
        self.assertNotIn("underscores_in_headers on", source)

    def test_roles_sent_twice_are_rejected(self):
        """nginx verbindet doppelte Kopfzeilen mit Komma und Leerzeichen. Zwei unvollständige ergäben sonst eine gültige Rolle."""
        (pattern,) = re.findall(r'http_x_pvp_roles ~ "(.+?)"\)', BRIDGE.read_text(encoding="utf-8"))
        for first, second in (
            ("APP_ADMIN(OKZ=TEST-01", "OKZ=TEST-02)"), ("APP_LESEN(OKZ=TEST-01)", "APP_ADMIN(OKZ=TEST-01)"),
            ("APP_ADMIN(OKZ=TEST-01);\\", "X"), ("A;", ""),
        ):
            with self.subTest(first=first):
                self.assertRegex(f"{first}, {second}", pattern)
        for roles in ("APP_LESEN(OKZ=TEST-01);APP_ADMIN(OKZ=TEST-01,GKZ=1)", "A(OU=x\\,y)"):
            self.assertNotRegex(roles, pattern)

    def test_image_contains_the_script_but_never_starts_it_by_itself(self):
        dockerfile = _text("docker/frontend.Dockerfile")
        self.assertIn("COPY docker/portal-bridge.sh /portal-bridge.sh", dockerfile)
        self.assertRegex(dockerfile, r"chmod 755 [^\n]* /portal-bridge\.sh")
        self.assertNotRegex(dockerfile, r"/docker-entrypoint\.d/\S*portal-bridge")

    def test_probe_covers_every_required_check(self):
        probe = _text("docker/portal-bridge-probe.sh")
        for setting in _script_settings() - {"KIKOKON_PORTAL_LOGOUT_PATH"}:
            self.assertIn(setting, probe)


@skipUnless(shutil.which("sh"), "braucht eine Shell")
class BridgeBasePathTests(SimpleTestCase):
    """TW-847: Die Brücke unter einem Unterpfad. Ein Platzhalter ersetzt nginx, geprüft wird die erzeugte Konfiguration."""

    def start(self, value: str | None) -> tuple[subprocess.CompletedProcess, str]:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            # Aufbau wie im Image
            for source, target in (("portal-bridge.sh", "portal-bridge.sh"), ("nginx-base-path.sh", "docker-entrypoint.d/27-nginx-base-path.sh")):
                (folder / target).parent.mkdir(exist_ok=True)
                (folder / target).write_text(_text(f"docker/{source}"), encoding="utf-8", newline="\n")
            (folder / "bin").mkdir()
            (folder / "bin/nginx").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
            (folder / "bin/nginx").chmod(0o755)
            (folder / "secret").write_text("x" * 32, encoding="utf-8")
            env = {
                **os.environ, "MSYS2_ENV_CONV_EXCL": "KIKOKON_BASE_PATH", "KIKOKON_PORTAL_ADDRESSES": "192.0.2.7",
                "KIKOKON_PORTAL_UPSTREAM": "http://frontend:8080",
            }
            env.pop("KIKOKON_BASE_PATH", None)
            if value is not None:
                env["KIKOKON_BASE_PATH"] = value
            command = 'PATH="$PWD/bin:$PATH" KIKOKON_PORTAL_SECRET_FILE="$PWD/secret" KIKOKON_PORTAL_WORK_DIR=out exec sh ./portal-bridge.sh'
            result = subprocess.run([shutil.which("sh"), "-c", command], cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=30)
            config = folder / "out/nginx.conf"
            return result, config.read_text(encoding="utf-8") if config.exists() else ""

    def test_only_the_logout_page_moves_below_the_path(self):
        result, plain = self.start(None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("location = /portal-abmelden {", plain)
        for value in ("", "/"):
            self.assertEqual(self.start(value)[1], plain)
        for value in ("/org.example.kikokon-t", "/org.example.kikokon-t/"):
            result, below = self.start(value)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("location = /org.example.kikokon-t/portal-abmelden {", below)
            # Alles andere bleibt gleich: Prüfungen, Geheimnis und die Abmeldeadresse an der Wurzel des Portals
            self.assertEqual(below.replace("/org.example.kikokon-t/portal-abmelden", "/portal-abmelden"), plain)
        self.assertIn('action="/pvp/LOGOUT"', plain)

    def test_invalid_path_stops_the_start(self):
        for value in ('/a"; return 200;', "/a{", "/a$uri", "/a\nb", "ohne-schraegstrich", "/api", "/../a"):
            with self.subTest(value):
                result, config = self.start(value)
                self.assertEqual((result.returncode, config), (1, ""))
                self.assertIn("KIKOKON_BASE_PATH ist ungültig", result.stderr)


class BridgeTemplateTests(SimpleTestCase):
    def documents(self) -> list[dict]:
        return [doc for doc in yaml.safe_load_all(_text("openshift/portal-bridge.example.yaml")) if doc]

    def one(self, kind: str, name: str = "") -> dict:
        (document,) = [doc for doc in self.documents() if doc["kind"] == kind and name in doc["metadata"]["name"]]
        return document

    def test_published_port_is_the_one_the_bridge_listens_on(self):
        ports = set(re.findall(r"listen (\d+)", BRIDGE.read_text(encoding="utf-8")))
        self.assertEqual(ports, {"8443"})
        (published,) = yaml.safe_load(_text("docker/docker-compose.portal-bridge.yml"))["services"]["portal-bridge"]["ports"]
        self.assertTrue(published.endswith(":8443:8443"))
        self.assertEqual(self.one("Service")["spec"]["ports"][0]["targetPort"], 8443)

    def test_compose_passes_every_setting_and_the_secret_as_file(self):
        services = yaml.safe_load(_text("docker/docker-compose.portal-bridge.yml"))["services"]
        bridge = services["portal-bridge"]
        self.assertEqual({entry.split("=", 1)[0] for entry in bridge["environment"]}, _script_settings() | {"KIKOKON_BASE_PATH"})
        self.assertIn("KIKOKON_PORTAL_SECRET_FILE=/run/secrets/kikokon_proxy_secret", bridge["environment"])
        self.assertEqual(bridge["secrets"], ["kikokon_proxy_secret"])
        self.assertEqual(services["backend"]["environment"], ["KIKOKON_PROXY_INPUT=pvp"])
        example = _text("deploy/compose.env.example")
        for name in re.findall(r"\$\{(KIKOKON_PORTAL_[A-Z_]+)", _text("docker/docker-compose.portal-bridge.yml")):
            self.assertIn(f"\n{name}=\n", example)

    def test_openshift_files_are_mounted_where_the_bridge_reads_them(self):
        config = self.one("ConfigMap")["data"]
        self.assertLessEqual(set(config), _script_settings())
        self.assertTrue(config["KIKOKON_PORTAL_CLIENT_NAMES"])
        (container,) = self.one("Deployment")["spec"]["template"]["spec"]["containers"]
        mounts = [mount["mountPath"] for mount in container["volumeMounts"]]
        for name, path in config.items():
            if name.endswith("_FILE"):
                self.assertIn(str(Path(path).parent.as_posix()), mounts, name)
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])

    def test_openshift_portal_certificate_reaches_the_bridge(self):
        # Mit edge oder reencrypt sähe die Brücke nur den Router.
        self.assertEqual(self.one("Route")["spec"]["tls"], {"termination": "passthrough"})
        labels = self.one("Deployment")["spec"]["template"]["metadata"]["labels"]
        self.assertEqual(self.one("Service")["spec"]["selector"], labels)

    def test_openshift_frontend_accepts_only_the_bridge(self):
        policy = self.one("NetworkPolicy", "frontend")["spec"]
        frontend = [doc for doc in yaml.safe_load_all(_text("openshift/frontend-deployment.yaml")) if doc]
        (deployment,) = [doc for doc in frontend if doc["kind"] == "Deployment"]
        self.assertEqual(policy["podSelector"]["matchLabels"], deployment["spec"]["template"]["metadata"]["labels"])
        ((bridge, watcher),) = [rule["from"] for rule in policy["ingress"]]
        self.assertEqual(bridge["podSelector"]["matchLabels"], self.one("Deployment")["spec"]["template"]["metadata"]["labels"])
        # Der Wächter ruft die Startseite des Frontends ab.
        pods = [doc for doc in yaml.safe_load_all(_text("openshift/waechter.example.yaml")) if doc and doc["kind"] == "Deployment"]
        labels = pods[0]["spec"]["template"]["metadata"]["labels"]
        self.assertLessEqual(watcher["podSelector"]["matchLabels"].items(), labels.items())
        self.assertEqual(policy["policyTypes"], ["Ingress"])

    def test_guide_explains_every_setting(self):
        guide = _text("docs/installation/organisation.md")
        for setting in (*_script_settings(), "KIKOKON_PROXY_INPUT"):
            self.assertIn(f"`{setting}`", guide)
