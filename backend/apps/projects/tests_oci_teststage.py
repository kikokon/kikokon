"""TW-211: Cloud-Init-Vorlage der OCI-Teststage ist gültiges YAML (safe_load) und hält die Leitplanken ein."""
import re
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

CLOUD_INIT = Path(__file__).resolve().parents[3] / "docs" / "vorlagen" / "oci-teststage" / "cloud-init.yaml"


@skipUnless(CLOUD_INIT.is_file(), "docs/ nicht im Image vorhanden")
class OciCloudInitTemplateTests(SimpleTestCase):
    def setUp(self):
        self.raw = CLOUD_INIT.read_text(encoding="utf-8")
        self.data = yaml.safe_load(self.raw)

    def _file(self, suffix):
        return next(f for f in self.data["write_files"] if f["path"].endswith(suffix))

    def test_is_cloud_config(self):
        self.assertTrue(self.raw.startswith("#cloud-config\n"))
        self.assertIsInstance(self.data, dict)

    def test_deploy_user_has_only_placeholder_key(self):
        user = next(u for u in self.data["users"] if isinstance(u, dict) and u.get("name") == "twdeploy")
        self.assertTrue(user["lock_passwd"])
        self.assertNotIn("sudo", user)
        self.assertEqual(user["ssh_authorized_keys"], ["TW_DEPLOY_PUBKEY_PLATZHALTER"])
        self.assertNotRegex(self.raw, r"(?:ssh-ed25519|ssh-rsa|ecdsa-sha2)\s+AAAA")
        self.assertNotIn("PRIVATE KEY", self.raw)

    def test_rootless_podman_setup(self):
        cmds = "\n".join(c if isinstance(c, str) else " ".join(c) for c in self.data["runcmd"])
        self.assertIn("podman", self.data["packages"])
        self.assertIn("--add-subuids", cmds)
        self.assertIn("--add-subgids", cmds)
        self.assertIn("loginctl enable-linger twdeploy", cmds)
        self.assertIn("systemctl disable --now podman.socket", cmds)
        self.assertNotRegex(self.raw, r"podman system service\s+tcp:")

    def test_firewall_only_ssh_and_https(self):
        cmds = [c for c in self.data["runcmd"] if isinstance(c, str)]
        added = [c for c in cmds if "--add-service" in c or "--add-port" in c]
        self.assertEqual(sorted(re.sub(r".*--add-service=", "", c) for c in added), ["https", "ssh"])

    def test_https_proxy_keeps_wildfly_management_internal(self):
        caddyfile = self._file("Caddyfile")["content"]
        self.assertIn("reverse_proxy 127.0.0.1:8080", caddyfile)
        self.assertIn("admin off", caddyfile)
        self.assertNotIn("9990", yaml.safe_dump(self.data))  # Kommentare zählen nicht
        quadlet = self._file("caddy.container")["content"]
        self.assertIn("Network=host", quadlet)
        self.assertNotIn("PublishPort", quadlet)
        sysctl = self._file("90-kikokon-https.conf")["content"]
        self.assertIn("ip_unprivileged_port_start = 443", sysctl)

    def test_sshd_hardened(self):
        sshd = self._file("90-kikokon.conf")["content"]
        for line in ("PasswordAuthentication no", "PermitRootLogin no", "AllowUsers twdeploy"):
            self.assertIn(line, sshd)
