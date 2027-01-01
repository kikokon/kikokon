import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[3]
VERIFY = ROOT / "scripts/tw-verify-bestand-eap"
TEMPLATE = ROOT / "docs/vorlagen/bestand-eap"


@skipUnless((ROOT / "scripts").exists(), "Worker-Skripte fehlen im Image")
class BestandEapBuildTests(SimpleTestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tools = self.repo / "tools"
        self.config = self.repo / ".kikokon"
        self.config.mkdir()
        (self.config / "build-profile").write_text("bestand-eap\n")
        (self.config / "eap.json").write_text(json.dumps({
            "tool": "gradle", "java": 17, "server": "eap", "version": "8.0",
        }))
        self.executable(self.tools / "jdk-17/bin/javac", "printf 'javac 17.0.1\\n'")
        self.executable(self.repo / "gradlew", "printf '%s\\n' \"$@\" > arguments")
        wrapper = self.repo / "gradle/wrapper"
        wrapper.mkdir(parents=True)
        (wrapper / "gradle-wrapper.jar").touch()
        (wrapper / "gradle-wrapper.properties").write_bytes(
            (TEMPLATE.parent / "jakarta-angular/gradle/wrapper/gradle-wrapper.properties").read_bytes()
        )
        (self.repo / "build.gradle").write_text("plugins { id 'war' }")
        self.archive = self.repo / "build/libs/app.war"
        self.archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("index.html", "OK")

    def executable(self, path, command):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + command + "\n")
        path.chmod(0o755)

    def verify(self, *args):
        return subprocess.run([sys.executable, "-I", VERIFY, *args], cwd=self.repo, capture_output=True,
                              text=True, env={**os.environ, "TW_TOOLS_DIR": str(self.tools)})

    def test_java_and_server_must_match_before_running_gradle(self):
        result = self.verify("gradle", "17", "eap", "8.1")
        self.assertIn("abweichend", result.stderr)
        self.assertFalse((self.repo / "arguments").exists())
        result = self.verify("gradle", "17", "eap", "8.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("check\nwar", (self.repo / "arguments").read_text())

    def test_server_implementation_in_war_fails(self):
        with zipfile.ZipFile(self.archive, "a") as archive:
            archive.writestr("WEB-INF/lib/jakarta.faces-4.0.jar", "")
        result = self.verify("gradle", "17", "eap", "8.0")
        self.assertIn("Serverbibliothek", result.stderr)
        self.assertNotIn("TW_EAP_VERIFIED", result.stdout)

    def test_rejects_java_bytecode_for_newer_jdk(self):
        with zipfile.ZipFile(self.archive, "a") as archive:
            archive.writestr("WEB-INF/classes/Test.class", bytes.fromhex("cafebabe00000041"))
        result = self.verify("gradle", "17", "eap", "8.0")
        self.assertIn("Bytecode", result.stderr)

    def test_workflow_smokes_before_publishing_and_only_logs_in_on_main(self):
        steps = yaml.safe_load((TEMPLATE / ".forgejo/workflows/build.yml").read_text())["jobs"]["build"]["steps"]
        build, image, smoke, publish = steps[1:5]
        self.assertIn("tw-verify-bestand-eap", build["run"])
        self.assertIn("refs/heads/main", image["if"])
        self.assertIn("FROM %s", image["run"])
        self.assertIn("sha256:[0-9a-f]{64}", image["run"])
        self.assertIn("podman image inspect", image["run"])
        self.assertIn("secrets.REDHAT_REGISTRY_TOKEN", image["env"]["REDHAT_REGISTRY_TOKEN"])
        self.assertIn("podman run", smoke["run"])
        self.assertIn("podman push", publish["run"])
        self.assertNotIn("secrets.", str(build))
        self.assertNotIn("secrets.", str(smoke))
        for step in (image, smoke, publish):
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)

    def test_examples_use_pinned_wrapper_and_correct_namespace(self):
        wrapper = TEMPLATE / "gradle/wrapper"
        self.assertTrue((TEMPLATE / "gradlew").stat().st_mode & 0o111)
        self.assertEqual((wrapper / "gradle-wrapper.jar").read_bytes(),
                         (TEMPLATE.parent / "jakarta-angular/gradle/wrapper/gradle-wrapper.jar").read_bytes())
        for name, namespace in (("tomcat", "javax"), ("eap74", "javax"), ("eap8", "jakarta")):
            config = json.loads((TEMPLATE / "examples" / f"{name}.json").read_text())
            self.assertEqual(config["tool"], "gradle")
            self.assertIn(namespace + ".faces.webapp.FacesServlet",
                          (TEMPLATE / f"src/{namespace}/webapp/WEB-INF/web.xml").read_text())
            self.assertIn(f"{namespace}.servlet", (TEMPLATE / f"src/{namespace}/java/org/example/Health.java").read_text())

    def test_maven_ear_and_ci_context(self):
        (self.config / "eap.json").write_text(json.dumps({
            "tool": "maven", "java": 17, "server": "eap", "version": "8.0",
        }))
        (self.repo / "pom.xml").write_text("<project><packaging>ear</packaging></project>")
        self.executable(self.repo / "mvnw", "printf '%s\\n' \"$@\" > arguments")
        (self.repo / "target").mkdir()
        self.archive.rename(self.repo / "target/app.ear")
        cli = self.repo / "src/main/eap/configure.cli"
        cli.parent.mkdir(parents=True)
        cli.write_text("embed-server\nstop-embedded-server\n")
        output = self.repo / "output"
        result = subprocess.run([sys.executable, "-I", VERIFY, "--ci"], cwd=self.repo, capture_output=True,
                                text=True, env={**os.environ, "TW_TOOLS_DIR": str(self.tools), "GITHUB_OUTPUT": str(output)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verify", (self.repo / "arguments").read_text())
        self.assertIn("archive=ROOT.ear", output.read_text())
        self.assertEqual((self.repo / "build/eap-container/configure.cli").read_text(), cli.read_text())
        self.assertTrue((self.repo / "build/eap-container/ROOT.ear").exists())
