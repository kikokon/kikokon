import os
import subprocess
from pathlib import Path

import yaml
from django.test import SimpleTestCase

from config.private_markers import private_only


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ".forgejo/workflows/waechter-image.yml"


@private_only(WORKFLOW)
class WaechterImageTests(SimpleTestCase):
    def setUp(self):
        self.jobs = yaml.safe_load((ROOT / WORKFLOW).read_text())["jobs"]

    def test_compose_checks_each_example_and_stops_on_error(self):
        steps = self.jobs["doctor-tests"]["steps"]
        checks = [step for step in steps if "docker compose" in step.get("run", "")]
        self.assertEqual(len(checks), 1)
        check = checks[0]
        self.assertNotIn("if", check)
        self.assertFalse(check.get("continue-on-error"))
        directory = ROOT / "deploy/waechter"
        examples = sorted(path.name for path in directory.glob("docker-compose*.example.yml"))
        stub = """
        docker() {
            [[ "$1 $2 $4 $5" == "compose -f config --quiet" ]] || return 1
            printf '%s\n' "$3"
            [[ "$3" != "$INVALID" ]]
        }
        """
        for invalid in ["", *examples]:
            with self.subTest(invalid=invalid):
                result = subprocess.run(
                    ["bash", "-c", stub + check["run"]], cwd=directory,
                    env={**check["env"], "INVALID": invalid}, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, int(bool(invalid)), result.stderr)
                if not invalid:
                    self.assertEqual(sorted(result.stdout.splitlines()), examples)

    def test_image_size_in_mib_for_each_platform_before_push(self):
        steps = self.jobs["waechter-image"]["steps"]
        push = next(i for i, step in enumerate(steps) if step.get("with", {}).get("push"))
        check = steps[push - 1]
        self.assertIn("docker image inspect", check.get("run", ""))
        stub = """
        docker() {
            case "$1 $2" in
                "buildx build") printf '%s\n' "$*" ;;
                "image rm") return 0 ;;
                "image inspect")
                    case "${@: -1}" in
                        *amd64) printf '1572864\n' ;;
                        *arm64) printf '2621440\n' ;;
                        *) return 1 ;;
                    esac ;;
                *) return 1 ;;
            esac
        }
        """
        # Beide Baue bekommen denselben Commit, sonst wird ein anderes Image gemessen als veröffentlicht.
        self.assertEqual(steps[push]["with"]["build-args"].strip(), "CI_COMMIT_SHA=${{ github.sha }}")
        result = subprocess.run(["bash", "-c", stub + check["run"]], capture_output=True, text=True,
                                env={**os.environ, "GITHUB_SHA": "a" * 40})
        self.assertEqual(result.returncode, 0, result.stderr)
        builds = [line for line in result.stdout.splitlines() if line.startswith("buildx build ")]
        self.assertEqual(len(builds), 2)
        for arch in ("amd64", "arm64"):
            self.assertTrue(any(f"--platform linux/{arch} " in line for line in builds))
        for build in builds:
            self.assertIn("--load", build)
            self.assertIn("deploy/waechter/Dockerfile", build)
            self.assertIn(f"--build-arg CI_COMMIT_SHA={'a' * 40} ", build)
        self.assertIn("amd64: 1.50 MiB", result.stdout)
        self.assertIn("arm64: 2.50 MiB", result.stdout)
