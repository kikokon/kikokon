import subprocess
import sys
from pathlib import Path

import yaml
from django.test import SimpleTestCase

from config.private_markers import private_only


ROOT = Path(__file__).resolve().parents[3]


class BackendDoctorTests(SimpleTestCase):
    def test_build_pins_only_accept_previously_declared_stages(self):
        from runpy import run_path

        violations = run_path(str(ROOT / "scripts/ci_build_pins.py"))["violations"]
        dockerfile = Path("docker/backend.Dockerfile")
        base = f"FROM python@sha256:{'a' * 64} AS backend-base\n"
        self.assertEqual(violations(dockerfile, base + "FROM backend-base"), [])
        self.assertEqual(len(violations(dockerfile, "FROM backend-base\n" + base)), 1)

    def test_compose_uses_the_configured_protocol_and_doctor_source(self):
        for path in ("docker/docker-compose.yml", "docker/docker-compose.dev.yml", "docker-compose.portainer.yml"):
            compose = yaml.safe_load((ROOT / path).read_text())
            backend = compose["services"]["backend-dev" if ".dev." in path else "backend"]
            with self.subTest(path=path):
                self.assertIn("KIKOKON_DOCTOR_LOG=${KIKOKON_DOCTOR_LOG:-}", backend["environment"])
                self.assertIn("kikokon_doctor:/protokoll", backend["volumes"])
                self.assertEqual(
                    compose["volumes"]["kikokon_doctor"]["name"],
                    "${KIKOKON_DOCTOR_LOG_VOLUME:-kikokon_doctor}",
                )
                if "build" in backend:
                    self.assertEqual(backend["build"]["additional_contexts"]["doctor"], "../tools/kikokon-doctor")

    def test_only_the_binary_distinguishes_the_measured_images(self):
        dockerfile = (ROOT / "docker/backend.Dockerfile").read_text()
        self.assertIn("AS backend-base", dockerfile)
        final = dockerfile.split("FROM backend-base\n", 1)[1]
        self.assertEqual(final.strip(), "COPY --from=doctor-build /kikokon /usr/local/bin/kikokon")

    def test_builds_use_the_cache_only_when_it_is_configured(self):
        script = (ROOT / "scripts/ci_backend_doctor.sh").read_text()
        start = script.index("build() {")
        build = script[start:script.index("\n}\n", start) + 3]
        first, second = (f"type=registry,ref=registry.example.org/backend:{tag}" for tag in ("buildcache", "staging"))
        for cache, expected in ((f"{first}\n{second}\n", [first, second]), (first, [first]), ("", [])):
            with self.subTest(cache=cache):
                result = subprocess.run(
                    ["bash", "-euc", 'docker() { printf "%s\\n" "$@"; }\nimages=(); arch=arm64\n' + build + "\nbuild test-image"],
                    env={"PATH": "/usr/bin:/bin", "BACKEND_CACHE_FROM": cache}, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                args = result.stdout.splitlines()
                self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--cache-from"], expected)
                self.assertNotIn("", args)

    @private_only(".forgejo/workflows/ci-cd.yml")
    def test_forgejo_checks_each_backend_before_push(self):
        jobs = yaml.safe_load((ROOT / ".forgejo/workflows/ci-cd.yml").read_text())["jobs"]
        for job in ("build-and-push", "build-hotfix"):
            steps = jobs[job]["steps"]
            push = next(
                i for i, step in enumerate(steps)
                if step.get("env", {}).get("DOCKERFILE") == "docker/backend.Dockerfile"
            )
            self.assertEqual(steps[push]["env"].get("BUILD_CONTEXTS"), "doctor=tools/kikokon-doctor")
            check = steps[push - 1]
            self.assertEqual(check.get("run"), "bash scripts/ci_backend_doctor.sh")
            self.assertEqual(check.get("if"), steps[push].get("if"))
            # Sonst installiert jeder Lauf die arm64-Pakete unter QEMU neu
            probe = steps[push - 2]
            self.assertEqual(probe["run"], "node scripts/ci_build_image.mjs cache")
            self.assertEqual(probe["id"], "backend-cache")
            self.assertEqual(probe.get("if"), check.get("if"))
            self.assertEqual(probe["env"]["CACHE_FROM"], "${{ env.BACKEND_CACHE_FROM }}")
            self.assertEqual(steps[push]["env"]["CACHE_FROM"], probe["env"]["CACHE_FROM"])
            self.assertEqual(steps[push]["env"]["CACHE_READY"], "${{ steps.backend-cache.outputs.ready }}")
            self.assertEqual(check["env"]["BACKEND_CACHE_FROM"],
                             "${{ steps.backend-cache.outputs.ready == 'true' && env.BACKEND_CACHE_FROM || '' }}")
            if job == "build-and-push":
                # Nur mode=max sichert auch die Rust-Stufe, die nicht im fertigen Image landet
                target, _, options = steps[push]["env"]["CACHE_TO"].partition(",mode=max")
                self.assertTrue(options)
                self.assertIn(target, jobs[job]["env"]["BACKEND_CACHE_FROM"].splitlines())

    def test_github_reuses_the_scanned_backend_images(self):
        job = yaml.safe_load((ROOT / ".github/workflows/release-images.yml").read_text())["jobs"]["build"]
        backend = next(item for item in job["strategy"]["matrix"]["include"] if item["component"] == "backend")
        self.assertEqual(backend["build_contexts"], "doctor=tools/kikokon-doctor")
        steps = job["steps"]
        builds = [step for step in steps if "docker/build-push-action@" in step.get("uses", "")]
        for build in builds:
            self.assertEqual(build["with"]["build-contexts"], "${{ matrix.build_contexts }}")
        check = next(step for step in steps if step.get("run") == "bash scripts/ci_backend_doctor.sh --reuse-scan-images")
        self.assertEqual(check["if"], "matrix.component == 'backend'")
        self.assertLess(steps.index(builds[1]), steps.index(check))
        self.assertLess(steps.index(check), steps.index(builds[2]))

    def test_smoke_test_measures_both_architectures_and_stops_on_failure(self):
        # Docker als Shell-Funktion simulieren, ohne Daemon, Netzwerk oder Dateien.
        probe = """
import json
import subprocess
import sys
from unittest.mock import patch

arch, failure, code, target = sys.argv[1:]
sys.argv = ["-c", target]
machine = "aarch64" if arch == "arm64" and failure != "machine" else "x86_64"
tool = "cargo" if arch == "arm64" and failure == "tool" else None
backend = "ok" if arch == "amd64" and failure != "backend" else "nicht_pruefbar"
status = 2 if failure == "doctor" else 3
report = {"exit_code": status, "punkte": [{"id": "backend", "stufe": backend}]}

def run(args, **kwargs):
    if args == ["kikokon", "--version"]:
        if failure == "version":
            raise subprocess.CalledProcessError(1, args)
        print("kikokon version")
    elif args == ["kikokon", "doctor", "check", "--json"]:
        output = "invalid" if arch == "arm64" and failure == "json" else json.dumps(report)
        return subprocess.CompletedProcess(args, status, stdout=output)
    else:
        raise AssertionError(args)

with patch("platform.machine", return_value=machine), patch("shutil.which", return_value=tool), \\
        patch("subprocess.run", side_effect=run):
    exec(code)
"""
        stub = """
        docker() {
            case "$1 $2" in
                "image inspect")
                    case "$5" in
                        *-base) printf '10485760' ;;
                        *) printf '12058624' ;;
                    esac ;;
                "run --detach")
                    [[ $* == *'--platform linux/amd64'* ]] || return 1
                    printf 'container-id' ;;
                "save "*) printf 'archiv' ;;
                "run --rm")
                    if [[ $* == *--interactive* ]]; then
                        [[ $* == *'--platform linux/amd64'* && $* == *KEY_FILE* && $(cat) == archiv ]] || return 1
                        printf 'Image-Pruefung\n'
                        [[ $failure != schluessel ]] || { printf 'Laufzeitdatei im Image\n' >&2; return 1; }
                        return
                    fi
                    [[ $* == *'--platform linux/arm64'* && $* == *'--entrypoint python'* ]] || return 1
                    [[ ${@: -3:1} == -c ]] || return 1
                    "$python" -c "$probe" arm64 "$failure" "${@: -2}" ;;
                "exec container-id")
                    if [[ $3 == curl ]]; then
                        if [[ $failure == http ]]; then printf 503; else printf 200; fi
                    else
                        [[ $3 == python && $4 == -c ]] || return 1
                        "$python" -c "$probe" amd64 "$failure" "$5" "$6"
                    fi ;;
                "rm -f") printf 'cleanup\n' >&2 ;;
            esac
        }
        source scripts/ci_backend_doctor.sh
        """
        for failure, error in (
            ("", ""), ("http", "503"), ("backend", "doctor check fehlgeschlagen"),
            ("doctor", "doctor check fehlgeschlagen"), ("machine", "aarch64 erwartet"),
            ("version", "--version"), ("json", "JSONDecodeError"), ("tool", "Build-Werkzeug"),
            ("schluessel", "Laufzeitdatei im Image"),
        ):
            with self.subTest(failure=failure):
                result = subprocess.run(
                    ["bash", "-c", "python=$1\nprobe=$2\nfailure=$3\n" + stub,
                     "bash", sys.executable, probe, failure],
                    cwd=ROOT, capture_output=True, text=True,
                )
                if failure != "schluessel":  # bricht ab, bevor ein Container läuft
                    self.assertIn("cleanup", result.stderr)
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count("HTTP 200"), 1)
                    self.assertEqual(result.stdout.count("Image-Pruefung"), 2)
                    self.assertIn("amd64: /api/v1/health liefert HTTP 200", result.stdout)
                    self.assertEqual(result.stdout.count("Backend OK"), 1)
                    self.assertIn("kikokon version", result.stdout)
                    self.assertIn("arm64: aarch64, kikokon doctor check liefert gültiges JSON", result.stdout)
                    for arch in ("amd64", "arm64"):
                        self.assertIn(f"{arch}: Zusatzgröße 1.50 MiB", result.stdout)
