"""TW-759: Worker-Image für amd64 und arm64, geprüft vor dem Veröffentlichen; Claude Code wird nie veröffentlicht."""
import contextlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from unittest import mock

import yaml
from django.test import SimpleTestCase

from config.private_markers import private_only


ROOT = Path(__file__).resolve().parents[3]
RELEASE = ".github/workflows/release-images.yml"
WORKER = ".forgejo/workflows/worker-tests.yml"
SCRIPT = "scripts/ci_worker_image.sh"
PLATFORMS = "linux/amd64,linux/arm64"


def _jobs(path):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["jobs"]


def _dockerfile(name):
    return (ROOT / "worker" / name).read_text(encoding="utf-8")


class DockerfileTests(SimpleTestCase):
    def test_rust_is_built_without_emulation_for_both_architectures(self):
        text = _dockerfile("Dockerfile")
        self.assertRegex(text, r"FROM --platform=\$BUILDPLATFORM \S+cargo-zigbuild\S+ AS build")
        self.assertRegex(text, r"FROM --platform=\$BUILDPLATFORM \S+ AS tools")
        for target in ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl"):
            self.assertIn(target, text)
        # Gleiche gepinnte Übersetzungsumgebung wie bei kikokon doctor
        pin = re.search(r"cargo-zigbuild:\S+", text)[0]
        self.assertIn(pin, (ROOT / "deploy/waechter/Dockerfile").read_text(encoding="utf-8"))

    def test_unknown_user_ids_need_no_writable_passwd(self):
        for name in ("Dockerfile", "Dockerfile.werkzeuge"):
            with self.subTest(name=name):
                text = _dockerfile(name)
                self.assertIn("libnss-wrapper", text)
                self.assertNotRegex(text, r"chmod[^\n]*/etc/passwd")

    def test_only_listed_files_reach_the_build(self):
        rules = (ROOT / "worker/.dockerignore").read_text(encoding="utf-8").split()
        self.assertEqual(rules[0], "*")
        self.assertLessEqual(set(rules[1:]),
                             {"!Cargo.toml", "!Cargo.lock", "!src", "!LICENSE", "!THIRD_PARTY.md", "!sbom.cdx.json"})


class PinnedToolsTests(SimpleTestCase):
    """tools.py liest Versionen und Prüfsummen aus den Dockerfiles; die CI lädt damit die Programme für die Worker-Tests."""

    def test_every_tool_is_loaded_with_its_amd64_checksum(self):
        spec = importlib.util.spec_from_file_location("worker_tools", ROOT / "worker/tests/tools.py")
        tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tools)
        calls = {}

        def download(url, checksum):
            calls[url.rsplit("/", 1)[-1]] = checksum
            if url.endswith(".tar.gz"):
                buffer = io.BytesIO()
                with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                    for name in ("opencode", "gitleaks"):
                        archive.addfile(tarfile.TarInfo(name))
                return buffer.getvalue()
            return b""

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tools, "download", download), \
                mock.patch.object(sys, "argv", ["tools.py", folder]), contextlib.redirect_stdout(io.StringIO()):
            tools.main()
            self.assertEqual({path.name for path in Path(folder).iterdir()}, {"opencode", "gitleaks", "claude"})
        # Die erste Prüfsumme je Programm ist die für amd64, danach folgt arm64
        first = {name: re.search(rf"\b{key}=([0-9a-f]{{64}})", _dockerfile(file))[1] for name, key, file in (
            ("opencode", "opencode", "Dockerfile"), ("gitleaks", "gitleaks", "Dockerfile"), ("claude", "sum", "Dockerfile.claude"))}
        self.assertEqual({re.match("[a-z]+", name)[0]: checksum for name, checksum in calls.items()}, first)


class ClaudeVariantTests(SimpleTestCase):
    """Das Programm von Anthropic darf nicht weitergegeben werden."""

    def test_standard_images_contain_no_claude_code(self):
        for name in ("Dockerfile", "Dockerfile.werkzeuge"):
            self.assertNotIn("claude", _dockerfile(name).lower(), name)

    def test_no_workflow_or_script_builds_the_claude_variant(self):
        allowed = {"docker/backend.Dockerfile", "docker/frontend.Dockerfile", "deploy/waechter/Dockerfile", "worker/Dockerfile"}
        built = set()
        paths = [path for folder in (".forgejo/workflows", ".github/workflows") for path in sorted((ROOT / folder).glob("*.y*ml"))]
        self.assertTrue(paths)
        for path in paths:
            text = path.read_text(encoding="utf-8")
            built |= set(re.findall(r"(?i)^\s*(?:file|dockerfile):\s*([^\s$]+)\s*$", text, re.MULTILINE))
            built |= set(re.findall(r"\s-f\s+(\S*Dockerfile\S*)", text))
            for line in text.splitlines():
                if "Dockerfile.claude" in line:  # nur als Teil eines Cache-Schlüssels
                    self.assertIn("hashFiles(", line, path.name)
        self.assertIn("worker/Dockerfile", built)
        self.assertEqual(built - allowed, set())
        for path in sorted((ROOT / "scripts").glob("*.*")):
            if path.suffix in {".sh", ".mjs", ".py"}:
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?:-f|--file)\s+\S*Dockerfile\.claude", path.name)


class ReleaseWorkerImageTests(SimpleTestCase):
    def test_release_builds_the_worker_like_the_other_images(self):
        build = _jobs(RELEASE)["build"]
        worker = next(item for item in build["strategy"]["matrix"]["include"] if item["component"] == "worker")
        self.assertEqual((worker["context"], worker["dockerfile"]), ("worker", "worker/Dockerfile"))
        self.assertIn(f"ARG {worker['commit_arg']}", _dockerfile("Dockerfile"))
        # Ein Fehler beim Worker bricht Backend und Frontend nicht ab
        self.assertIs(build["strategy"]["fail-fast"], False)

    def test_release_checks_the_worker_before_the_push(self):
        steps = _jobs(RELEASE)["build"]["steps"]
        check = next(step for step in steps if step.get("run") == f"bash {SCRIPT} --reuse-scan-images")
        self.assertEqual(check["if"], "matrix.component == 'worker'")
        push = next(step for step in steps if step.get("with", {}).get("push") is True)
        scan = [step for step in steps if step.get("with", {}).get("load") is True]
        self.assertLess(steps.index(scan[-1]), steps.index(check))
        self.assertLess(steps.index(check), steps.index(push))


@private_only(WORKER)
class ForgejoWorkerImageTests(SimpleTestCase):
    def setUp(self):
        self.job = _jobs(WORKER)["worker-image"]
        self.steps = self.job["steps"]

    def test_failure_cannot_stop_the_other_images(self):
        self.assertNotIn("worker/Dockerfile", (ROOT / ".forgejo/workflows/ci-cd.yml").read_text(encoding="utf-8"))
        self.assertEqual(self.job["needs"], "worker-tests")
        self.assertEqual(self.job["runs-on"], "image-build")
        self.assertLessEqual(self.job["timeout-minutes"], 60)
        self.assertEqual(self.job["if"], "github.event_name != 'pull_request' && github.ref == 'refs/heads/main'")

    def test_both_architectures_are_checked_and_then_pushed(self):
        push = next(step for step in self.steps if step.get("run", "").strip().endswith("node scripts/ci_build_image.mjs"))
        check = next(step for step in self.steps if f"bash {SCRIPT}" in step.get("run", ""))
        self.assertLess(self.steps.index(check), self.steps.index(push))
        env = push["env"]
        self.assertEqual((env["BUILD_CONTEXT"], env["DOCKERFILE"], env["PLATFORMS"]), ("worker", "worker/Dockerfile", PLATFORMS))
        self.assertEqual(env["TAGS"].splitlines(), ["${{ env.WORKER_IMAGE }}:latest", "${{ env.WORKER_IMAGE }}:${{ github.sha }}"])

    def test_no_new_secrets_and_no_fixed_addresses(self):
        text = str(self.job)
        self.assertLessEqual(set(re.findall(r"secrets\.(\w+)", text)), {"REGISTRY_TOKEN", "WEBHOOK_SECRET"})
        self.assertNotRegex(text, r"\d+\.\d+\.\d+\.\d+")

    def test_registry_comes_from_the_git_server(self):
        step = next(step for step in self.steps if "WORKER_IMAGE=" in step.get("run", ""))
        for server, registry in (("http://git.example.org:3000", "git.example.org:3000"), ("https://git.example.org/", "git.example.org")):
            with self.subTest(server=server):
                script = 'GITHUB_ENV=$(mktemp)\nGITHUB_SERVER_URL=$1\nGITHUB_REPOSITORY_OWNER=Beispiel\n' + step["run"] + '\ncat "$GITHUB_ENV"; rm "$GITHUB_ENV"'
                result = subprocess.run([shutil.which("bash"), "-c", script, "bash", server], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.split(), [f"REGISTRY={registry}", f"WORKER_IMAGE={registry}/beispiel/kikokon-worker"])


class WorkerImageCheckTests(SimpleTestCase):
    """Ablauf der Prüfung mit einer Attrappe für Docker, ohne Daemon und Netz."""

    STUB = r"""
    sleep() { :; }
    timeout() { shift 3; "$@"; }
    docker() {
        printf '%s\n' "$*" >> "$log"
        case "$1 $2" in
            "buildx build"|"image rm"|"volume "*|"rm -f") ;;
            "create "*) printf 'inhalt' ;;
            "cp "*)
                local target="${@: -1}"
                case "$2" in
                    *:/usr/local/bin)
                        mkdir -p "$target/bin"
                        printf '\001\002WORKER-PROGRAMM %s\003' "$binary" > "$target/bin/kikokon-worker"
                        printf 'x' > "$target/bin/opencode"
                        [[ $failure != claude ]] || printf 'x' > "$target/bin/claude" ;;
                    *:/work)
                        mkdir -p "$target/work/home"
                        [[ $failure != laufzeitdatei ]] || printf 'x' > "$target/work/home/rest" ;;
                    *:/etc)
                        mkdir -p "$target/etc/security"
                        printf 'Beispiel geheimer-ort\n' > "$target/etc/security/access.conf"
                        [[ $failure != etc-eigen ]] || printf 'geheimer-ort\n' > "$target/etc/eigen.conf" ;;
                    *:/var/lib/dpkg/status)
                        local sum=$(printf 'Beispiel geheimer-ort\n' | md5sum | cut -d' ' -f1)
                        [[ $failure != etc-geaendert ]] || sum=00000000000000000000000000000000
                        printf 'Package: beispiel\nConffiles:\n /etc/security/access.conf %s\n /etc/fehlt.conf %s\n' "$sum" "$sum" > "$target" ;;
                    *) mkdir -p "$target/$(basename "${2#*:}")" ;;
                esac ;;
            "image inspect") printf '[{"Config": {}}]' ;;
            "history "*) printf 'RUN true\n' ;;
            "run --detach") printf 'lauf' ;;
            "logs lauf") printf 'Protokoll des Workers\n' ;;
            "exec lauf")
                [[ $failure != gesund || $* != *healthcheck* ]] || return 1
                [[ $failure != ordner || $* != *stat* ]] || return 1 ;;
            "run --rm")
                case "$*" in
                    *gitleaks*)
                        cat > /dev/null
                        [[ $* == *'--user 0'* ]] || return 90
                        case "$failure" in geheimnis) return 10 ;; entpacken) return 90 ;; esac ;;
                    *chmod*) ;;
                    *healthcheck*)
                        [[ $* == *'--platform linux/arm64'* ]] || return 9
                        [[ $failure != arm64 ]] || { printf 'exec format error\n' >&2; return 1; }
                        printf 'Fehler: Connection refused\n' >&2; return 2 ;;
                    *)
                        [[ $failure != schreibschutz ]] || return 0
                        printf 'Fehler: /work/repos ist nicht beschreibbar\n' >&2; return 2 ;;
                esac ;;
            *) printf 'Unerwartet: %s\n' "$*" >&2; return 9 ;;
        esac
    }
    python3() { "$python" "$@"; }
    source "$script" $arguments
    """

    def check(self, failure="", binary="", arguments="", patterns="geheimer-ort\n"):
        with tempfile.TemporaryDirectory() as folder:
            log, pattern_file = Path(folder) / "log", Path(folder) / "muster.txt"
            log.touch()
            if patterns:
                pattern_file.write_text(patterns, encoding="utf-8")
            values = {"log": log.as_posix(), "failure": failure, "binary": binary, "arguments": arguments, "script": SCRIPT,
                      "python": Path(sys.executable).as_posix(), "PRIVATE_PATTERNS": pattern_file.as_posix()}
            assign = "".join(f"{name}='{value}'\n" for name, value in values.items())
            result = subprocess.run([shutil.which("bash"), "-c", assign + self.STUB], cwd=ROOT, capture_output=True, encoding="utf-8")
            return result, log.read_text(encoding="utf-8")

    def test_a_good_image_passes_with_the_rules_of_openshift(self):
        result, log = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        for arch in ("amd64", "arm64"):
            self.assertIn(f"--platform linux/{arch}", log)
            self.assertIn(f"{arch}: Inhalt geprüft", result.stdout)
        start = next(line for line in log.splitlines() if line.startswith("run --detach"))
        for option in ("--user 1000680000:0", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", ":/work:nocopy"):
            self.assertIn(option, start)
        self.assertNotIn("Dockerfile.claude", log)
        self.assertIn("volume rm", log)

    def test_every_finding_stops_the_push(self):
        for failure, message in (
            ("claude", "Claude Code"), ("laufzeitdatei", "/work"), ("geheimnis", "gitleaks meldet Zugangsdaten"),
            ("entpacken", "nicht prüfen"), ("etc-eigen", "etc/eigen.conf"), ("etc-geaendert", "etc/security/access.conf"), ("gesund", "Protokoll des Workers"),
            ("ordner", "Ordner"), ("schreibschutz", "nicht beschreibbar"), ("arm64", "exec format error"),
        ):
            with self.subTest(failure=failure):
                result, log = self.check(failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertIn("volume rm", log)
                if failure == "entpacken":
                    self.assertNotIn("Zugangsdaten", result.stderr)

    def test_containers_and_their_volumes_are_removed_even_after_a_timeout(self):
        _, log = self.check("schreibschutz")
        name = re.search(r"^run --rm --name (\S+) .*--read-only", log, re.MULTILINE)[1]
        removed = [line for line in log.splitlines() if line.startswith("rm -f")]
        self.assertTrue(removed)
        for line in removed:
            self.assertTrue(line.startswith("rm -f -v "), line)
        self.assertIn(name, " ".join(removed))
        self.assertIn("inhalt", " ".join(removed))

    def test_private_references_in_the_program_are_found_without_printing_them(self):
        result, _ = self.check(binary="geheimer-ort")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Privater Bezug", result.stderr)
        self.assertNotIn("geheimer-ort", result.stdout + result.stderr)

    def test_public_repository_has_no_pattern_list(self):
        result, _ = self.check(patterns="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Musterliste", result.stdout)

    def test_release_reuses_the_scanned_images(self):
        result, log = self.check(arguments="--reuse-scan-images")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("buildx build", log)
        self.assertIn("kikokon-scan/worker:arm64", log)
