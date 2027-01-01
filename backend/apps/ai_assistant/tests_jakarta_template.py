"""TW-206: Projektvorlage docs/vorlagen/jakarta-angular erfüllt den Vertrag des Prüf-Gates aus TW-204."""
import re
from pathlib import Path
from unittest import skipUnless

import yaml
from django.test import SimpleTestCase

TEMPLATE = Path(__file__).resolve().parents[3] / "docs" / "vorlagen" / "jakarta-angular"
VERIFY_CMD = "/home/runner/bin/tw-verify-jakarta-angular"


@skipUnless(TEMPLATE.is_dir(), "docs/ nicht im Image vorhanden")
class JakartaTemplateTests(SimpleTestCase):
    def _read(self, rel):
        return (TEMPLATE / rel).read_text(encoding="utf-8")

    def test_contains_everything_the_verify_script_requires(self):
        self.assertEqual(self._read(".kikokon/build-profile").strip(), "jakarta-angular")
        for rel in ("gradlew", "gradle/wrapper/gradle-wrapper.jar", "gradle/wrapper/gradle-wrapper.properties",
                    "frontend/package.json", "frontend/package-lock.json"):
            path = TEMPLATE / rel
            self.assertTrue(path.is_file() and not path.is_symlink(), rel)
        self.assertTrue((TEMPLATE / "gradlew").stat().st_mode & 0o111, "gradlew nicht ausführbar")
        props = self._read("gradle/wrapper/gradle-wrapper.properties")
        self.assertRegex(props, r"distributionUrl=https\\://services\.gradle\.org/distributions/gradle-\d+\.\d+(\.\d+)?-bin\.zip")
        self.assertRegex(props, r"distributionSha256Sum=[0-9a-f]{64}")
        self.assertIn('"test": "ng test --watch=false"', self._read("frontend/package.json"))

    def test_containerfile_pins_wildfly_42_patch_and_digest(self):
        text = self._read("Containerfile")
        bases = re.findall(r"^FROM (\S+)", text, re.M)
        # Temurin 21 auf Ubuntu statt UBI 10/RHEL 10: läuft auf dem Worker (x86-64-v2) und auf arm64
        self.assertTrue(bases)
        for base in bases:
            self.assertRegex(base, r"^docker\.io/library/eclipse-temurin:21-jre-noble@sha256:[0-9a-f]{64}$")
        self.assertNotIn("quay.io/wildfly/wildfly", "\n".join(bases))
        self.assertRegex(text, r"ADD --checksum=sha256:[0-9a-f]{64} \\\n\s+https://github\.com/wildfly/wildfly/releases/"
                               r"download/(42\.\d+\.\d+\.Final)/wildfly-\1\.tar\.gz ")
        self.assertIn("USER jboss", text)

    def test_workflow_runs_gate_on_worker_host_and_keeps_registry_access_in_secrets(self):
        text = self._read(".forgejo/workflows/build.yml")
        job = yaml.safe_load(text)["jobs"]["build"]
        self.assertEqual(job["runs-on"], "${{ vars.WORKER_RUNNER_LABEL || 'worker-host' }}")
        runs = [step.get("run", "") for step in job["steps"]]
        self.assertEqual(runs[1].strip(), VERIFY_CMD)
        self.assertNotIn("podman", "\n".join(runs))
        for command in ("build", "run", "port", "logs", "stop", "login", "push", "pull"):
            self.assertIn(f"docker {command} ", "\n".join(runs))
        self.assertIn("--password-stdin", text)
        self.assertIn("${{ secrets.REGISTRY_TOKEN }}", text)
        self.assertNotRegex(text, r"(?i)password\s*[:=]\s*['\"]?\w")
        publish = next(s for s in job["steps"] if s.get("name") == "Image veröffentlichen")
        for field in ('"commit"', '"platform"', '"image"', '"digest"', '"$IMAGE@$digest"'):
            self.assertIn(field, publish["run"])
        # Images entstehen nur auf main, Pull-Requests werden nur geprüft
        build = next(s for s in job["steps"] if s.get("name") == "Image bauen")
        self.assertIn("refs/heads/main", build["if"])

    def test_datasource_takes_credentials_only_from_runtime_environment(self):
        cli = self._read("src/main/wildfly/configure.cli")
        self.assertIn("java:jboss/datasources/AppDS", cli)
        for var in ("APP_DB_URL", "APP_DB_USER", "APP_DB_PASSWORD"):
            self.assertIn("${env.%s:" % var, cli)
        # WildFly lehnt leere user-name/password ab; ohne Platzhalter fehlten AppDS und ROOT.war beim Start ohne DB
        self.assertIn('--user-name="${env.APP_DB_USER:nicht-konfiguriert}"', cli)
        self.assertIn('--password="${env.APP_DB_PASSWORD:nicht-konfiguriert}"', cli)
        self.assertIn('ojdbcSha256 = \'', self._read("build.gradle"))
