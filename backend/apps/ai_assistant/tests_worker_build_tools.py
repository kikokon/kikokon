import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase

INSTALL = Path(__file__).resolve().parents[3] / "scripts/install-worker-build-tools.sh"


@skipUnless(INSTALL.exists(), "Worker-Skripte fehlen im Image")
class WorkerBuildToolsTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tools = self.root / "opt"
        for java in (21, 17, 11):
            self.executable(self.tools / f"jdk-{java}/bin/javac", "true")
        self.executable(self.tools / "node-22.24.0/bin/node", "true")
        self.executable(self.tools / "node-22.24.0/bin/npm", "true")

    def executable(self, path, command):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + command + "\n")
        path.chmod(0o755)

    def install_with_download(self, javac_command):
        """Führt das Skript aus. Nur JDK 8 fehlt, curl liefert ein lokales Paket statt eines Downloads."""
        jdk = self.root / "package/jdk"
        self.executable(jdk / "bin/java", "true")
        self.executable(jdk / "bin/javac", javac_command)
        package = self.root / "jdk.tgz"
        with tarfile.open(package, "w:gz") as archive:
            archive.add(jdk, "jdk")
        checksum = hashlib.sha256(package.read_bytes()).hexdigest()
        (self.root / "jdk.json").write_text(json.dumps(
            [{"binary": {"package": {"link": "https://example.org/jdk.tgz", "checksum": checksum}}}]
        ))
        self.executable(self.root / "stubs/curl", (
            'while [ $# -gt 1 ]; do if [ "$1" = -o ]; then target="$2"; fi; shift; done\n'
            f'case "$1" in *.tgz) cp "{package}" "$target";; *) cp "{self.root}/jdk.json" "$target";; esac'
        ))
        return subprocess.run(["bash", INSTALL], capture_output=True, text=True, env={
            **os.environ, "PATH": f"{self.root}/stubs:{os.environ['PATH']}",
            "TW_TOOLS_DIR": str(self.tools), "TW_BIN_DIR": str(self.root / "bin"),
        })

    def test_installs_java_8_whose_javac_reports_its_version_on_stderr(self):
        result = self.install_with_download("echo 'javac 1.8.0_472' >&2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.tools / "jdk-8/bin/javac").is_file())
        self.assertTrue((self.root / "bin/tw-verify-bestand-eap").is_file())

    def test_rejects_package_with_another_java_version(self):
        result = self.install_with_download("echo 'javac 17.0.1'")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.tools / "jdk-8").exists())
