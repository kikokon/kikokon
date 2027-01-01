"""Tests für [TW-500] Öffentliche Multi-Arch-Images mit Trivy-Scan und SBOM.

Prüft `.github/workflows/release-images.yml`:
- Trigger nur Versions-Tags und manuell, nie `pull_request`/`pull_request_target` (keine Fork-PRs).
- Läuft nur im öffentlichen Repository, nur auf GitHub-gehosteten Runnern, ohne Secrets außer GITHUB_TOKEN.
- Rechte minimal: `packages: write` nur im Build-Job.
- Backend, Frontend und Worker für linux/amd64 und linux/arm64 nach ghcr.io/kikokon, mit SBOM.
- Trivy scannt beide Architekturen vor dem Push und bricht bei Secrets bzw. CRITICAL mit Fix ab.
"""
import re
from pathlib import Path

import yaml
from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release-images.yml"
PUBLIC_REPOSITORY = "github.repository == 'kikokon/kikokon'"


class ReleaseImagesWorkflowTests(SimpleTestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        self.workflow = yaml.safe_load(self.text)
        self.jobs = self.workflow["jobs"]
        self.build = self.jobs["build"]
        self.steps = self.build["steps"]

    def _uses(self, action):
        return [step for step in self.steps if step.get("uses", "").startswith(f"{action}@")]

    def test_never_runs_for_pull_requests_from_forks(self):
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"push", "workflow_dispatch"})
        self.assertEqual(set(triggers["push"]), {"tags"})
        self.assertEqual(triggers["push"]["tags"], ["v*"])
        self.assertNotRegex(self.code, r"\bpull_request(_target)?\b")
        self.assertNotIn("workflow_run", self.code)

    def test_runs_only_in_public_repository_on_github_hosted_runners(self):
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertIn(PUBLIC_REPOSITORY, str(job.get("if", "")))
                self.assertEqual(job["runs-on"], "ubuntu-latest")
        self.assertNotRegex(self.code.lower(), r"self-hosted|192\.168\.|webhook|curl|wget")

    def test_no_secrets_besides_github_token(self):
        self.assertEqual(set(re.findall(r"secrets\.(\w+)", self.code)), {"GITHUB_TOKEN"})
        login = self._uses("docker/login-action")
        self.assertEqual(len(login), 1)
        self.assertEqual(login[0]["with"]["registry"], "ghcr.io")
        # Kontextwerte gehen nur über env in Shell-Code
        for step in self.steps:
            self.assertNotIn("${{", step.get("run", ""), step.get("name"))

    def test_permissions_are_minimal(self):
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(self.build["permissions"], {"contents": "read", "packages": "write"})
        for name, job in self.jobs.items():
            if name != "build":
                with self.subTest(job=name):
                    self.assertNotEqual(job["permissions"].get("packages"), "write")
                    self.assertNotIn("write-all", str(job["permissions"]))

    def test_actions_are_pinned_by_commit_sha(self):
        uses = [step["uses"] for job in self.jobs.values() for step in job["steps"] if "uses" in step]
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"^[a-z0-9-]+/[a-z0-9/-]+@[0-9a-f]{40}$")
        for step in self._uses("actions/checkout"):
            self.assertIs(step["with"]["persist-credentials"], False)
        self.assertRegex(self.workflow["env"]["TRIVY_IMAGE"], r"^aquasec/trivy:[\d.]+@sha256:[0-9a-f]{64}$")

    def test_builds_all_images_for_both_architectures_with_sbom(self):
        self.assertEqual(self.workflow["env"]["IMAGE_NAMESPACE"], "ghcr.io/kikokon")
        components = {entry["component"]: entry for entry in self.build["strategy"]["matrix"]["include"]}
        self.assertEqual(set(components), {"backend", "frontend", "worker"})
        self.assertEqual(components["backend"]["dockerfile"], "docker/backend.Dockerfile")
        self.assertEqual(components["frontend"]["dockerfile"], "docker/frontend.Dockerfile")
        tag_step = "\n".join(step.get("run", "") for step in self.steps)
        self.assertIn('image="${IMAGE_NAMESPACE}/kikokon-${COMPONENT}"', tag_step)

        builds = self._uses("docker/build-push-action")
        pushed = [step for step in builds if step["with"].get("push") is True]
        self.assertEqual(len(pushed), 1)
        self.assertEqual(pushed[0]["with"]["platforms"], "linux/amd64,linux/arm64")
        self.assertIs(pushed[0]["with"]["sbom"], True)
        scan_builds = {step["with"]["platforms"] for step in builds if step["with"].get("load") is True}
        self.assertEqual(scan_builds, {"linux/amd64", "linux/arm64"})
        self.assertTrue(self._uses("docker/setup-qemu-action"))

    def test_trivy_scans_both_architectures_before_push(self):
        names = [step.get("name", "") for step in self.steps]
        trivy = [index for index, name in enumerate(names) if name.startswith("Trivy-Scan")]
        self.assertEqual(len(trivy), 1)
        push = next(index for index, step in enumerate(self.steps) if step.get("with", {}).get("push") is True)
        login = names.index("Log in to GitHub Container Registry")
        self.assertLess(trivy[0], login)
        self.assertLess(login, push)

        script = self.steps[trivy[0]]["run"]
        self.assertIn("set -euo pipefail", script)
        self.assertIn("for arch in amd64 arm64", script)
        self.assertIn("--severity HIGH,CRITICAL", script)
        self.assertRegex(script, r"--scanners secret\s+\\?\s*--exit-code 1")
        self.assertRegex(script, r"--severity CRITICAL --ignore-unfixed --exit-code 1")
        self.assertIn("--format sarif", script)
        self.assertIn('exit "$status"', script)

    def test_reports_are_kept_as_artifact_and_sarif(self):
        artifact = self._uses("actions/upload-artifact")
        self.assertEqual(len(artifact), 1)
        self.assertEqual(artifact[0]["if"], "always()")
        sarif = self.jobs["sarif"]
        self.assertIn("always()", sarif["if"])
        self.assertEqual(sarif["permissions"]["security-events"], "write")
        uploads = [step for step in sarif["steps"] if "codeql-action/upload-sarif@" in step.get("uses", "")]
        self.assertEqual(
            {step["with"]["category"] for step in uploads},
            {f"trivy-{c}-{a}" for c in ("backend", "frontend", "worker") for a in ("amd64", "arm64")},
        )

    def test_sarif_upload_only_in_public_repository(self):
        """TW-502: Privates Repo ohne Advanced Security überspringt den SARIF-Job statt rot zu werden."""
        self.assertIn("github.event.repository.private == false", self.jobs["sarif"]["if"])
        notes = [step for step in self.steps if "github.event.repository.private == true" in str(step.get("if", ""))]
        self.assertEqual(len(notes), 1)
        self.assertIn("always()", notes[0]["if"])
        self.assertIn("GITHUB_STEP_SUMMARY", notes[0]["run"])
        self.assertIn("trivy-${COMPONENT}", notes[0]["run"])


class BackendImageTests(SimpleTestCase):
    """TW-502: Keine Compiler-Pakete im Backend-Image (pip installiert nur Wheels)."""

    def setUp(self):
        self.dockerfile = (REPO_ROOT / "docker" / "backend.Dockerfile").read_text(encoding="utf-8")
        self.code = "\n".join(
            line for line in self.dockerfile.splitlines() if not line.lstrip().startswith("#")
        )

    def test_no_compiler_packages_and_wheels_only(self):
        self.assertNotRegex(self.code, r"\b(gcc|g\+\+|libc6-dev|linux-libc-dev|build-essential)\b")
        self.assertIn("--only-binary=:all:", self.code)
        self.assertRegex(self.code, r"openssh-client=\S+")
