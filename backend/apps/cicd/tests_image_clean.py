"""Backend-Images enthalten keinen Django-Schlüssel und keine Protokolle; der Schlüssel entsteht je Installation."""
import gzip
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml
from django.test import SimpleTestCase, override_settings

from config.auth import warn_if_secret_key_from_file
from config.private_markers import private_only


ROOT = Path(__file__).resolve().parents[3]
CHECK_SCRIPT = ROOT / "scripts" / "ci_image_clean.py"


def _tar(entries: dict[str, bytes | None]) -> bytes:
    """Baut ein Tar-Archiv; der Wert None steht für ein Verzeichnis."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in entries.items():
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


CLEAN_LAYER = {"app/data/backups": None, "app/manage.py": b"x", "app/staticfiles/admin/base.css": b"x"}


class ImageCleanTests(SimpleTestCase):
    def _check(self, *layers: bytes) -> subprocess.CompletedProcess:
        blobs = {f"blobs/sha256/{number}": layer for number, layer in enumerate(layers)}
        image = _tar({"manifest.json": b"[]", **blobs, "index.json": b"{}"})
        # So ruft es die CI auf: Skript als Argument, Archiv über die Standardeingabe.
        return subprocess.run(
            [sys.executable, "-c", CHECK_SCRIPT.read_text(encoding="utf-8")], input=image, capture_output=True,
        )

    def test_clean_image_passes_with_plain_and_compressed_layers(self):
        layer = _tar(CLEAN_LAYER)
        for name, content in (("tar", layer), ("gzip", gzip.compress(layer))):
            with self.subTest(name=name):
                result = self._check(content)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_files_stop_the_build_without_printing_their_content(self):
        for path in (
            "app/data/.django_secret_key", "app/data/logs/kikokon.log", "app/data/db.sqlite3",
            "./app/data/.django_secret_key", "tmp/abc/.django_secret_key",
        ):
            with self.subTest(path=path):
                result = self._check(_tar({**CLEAN_LAYER, path: b"streng-geheim"}))
                self.assertEqual(result.returncode, 1)
                self.assertIn(path.removeprefix("./").encode(), result.stderr)
                self.assertNotIn(b"streng-geheim", result.stdout + result.stderr)

    def test_a_file_deleted_in_a_later_layer_is_still_found(self):
        dirty = _tar({**CLEAN_LAYER, "app/data/.django_secret_key": b"x"})
        result = self._check(dirty, _tar({"app/data/.wh..django_secret_key": b""}))
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"/app/data/.django_secret_key", result.stderr)

    def test_missing_static_files_or_unreadable_archive_stop_the_build(self):
        self.assertEqual(self._check(_tar({"app/manage.py": b"x"})).returncode, 1)
        result = subprocess.run([sys.executable, str(CHECK_SCRIPT)], input=b"", capture_output=True)
        self.assertEqual(result.returncode, 1)

    def test_an_unreadable_layer_is_never_skipped(self):
        # Beginn einer zstd-Datei; ältere Python-Versionen können sie nicht entpacken.
        result = self._check(_tar(CLEAN_LAYER), b"\x28\xb5\x2f\xfd" + b"x" * 600)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"blobs/sha256/1 nicht lesbar", result.stderr)

    def test_a_data_folder_replaced_by_a_file_is_found(self):
        self.assertEqual(self._check(_tar({"app/data": b"x", "app/staticfiles/a.css": b"x"})).returncode, 1)

    def test_dockerfile_collects_static_files_outside_the_data_folder_and_stops_on_errors(self):
        dockerfile = (ROOT / "docker" / "backend.Dockerfile").read_text(encoding="utf-8")
        step = next(part for part in dockerfile.split("\nRUN ") if "collectstatic" in part.split("\n\n")[0])
        step = step.split("\n\n")[0]
        self.assertTrue(step.startswith("set -eu;"))
        self.assertIn('KIKOKON_DATA_DIR="$build_data" DJANGO_SECRET_KEY=', step)
        self.assertNotIn("|| true", step)
        self.assertNotIn("2>/dev/null", step)
        self.assertLess(step.index("collectstatic"), step.index("find /app/data"))


class SecretKeySourceTests(SimpleTestCase):
    def _start(self, data_dir: str, **env) -> tuple[str, bool]:
        """Lädt die Einstellungen in einem eigenen Prozess: Prüfsumme des Schlüssels und ob er aus der Datei kommt."""
        base = {k: v for k, v in os.environ.items() if k not in ("DJANGO_SECRET_KEY", "KIKOKON_PROFILE", "KIKOKON_CONFIG_FILE")}
        code = (
            "import hashlib; from django.conf import settings as s; "
            "print(hashlib.sha256(s.SECRET_KEY.encode()).hexdigest(), s.SECRET_KEY_FROM_FILE)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT / "backend", capture_output=True, text=True, check=True,
            env={**base, "DJANGO_SETTINGS_MODULE": "config.settings", "KIKOKON_DATA_DIR": data_dir, **env},
        )
        digest, from_file = result.stdout.split()
        return digest, from_file == "True"

    def test_each_empty_data_folder_gets_its_own_key_and_keeps_it(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            key, from_file = self._start(first)
            self.assertTrue(from_file)
            self.assertEqual(self._start(first), (key, True))
            self.assertNotEqual(self._start(second)[0], key)

    def test_own_key_wins_and_removing_it_restores_the_file_key(self):
        own = "nur-fuer-den-test-" * 4
        with tempfile.TemporaryDirectory() as folder:
            before = self._start(folder)
            self.assertEqual(
                self._start(folder, DJANGO_SECRET_KEY=own), (hashlib.sha256(own.encode()).hexdigest(), False),
            )
            self.assertEqual(self._start(folder), before)

    def test_a_placeholder_from_the_example_file_counts_as_not_set(self):
        with tempfile.TemporaryDirectory() as folder:
            before = self._start(folder)
            for value in ("<zufallswert-mind-50-zeichen>", "<random-value-at-least-50-characters>"):
                with self.subTest(value=value):
                    self.assertEqual(self._start(folder, DJANGO_SECRET_KEY=value), before)

    def test_stored_credentials_stay_readable_after_changing_the_django_key(self):
        from unittest.mock import patch

        from apps.projects import secret_box

        with patch.dict(os.environ, {"KIKOKON_SECRETS_KEY": "nur-fuer-den-test-" * 2}):
            with override_settings(SECRET_KEY="alt-" * 13):
                token = secret_box.encrypt_text("po-test")
            with override_settings(SECRET_KEY="neu-" * 13):
                self.assertEqual(secret_box.decrypt_text(token), "po-test")

    def test_startup_note_names_the_file_but_never_the_key(self):
        key = "nur-fuer-den-test-" * 4
        with override_settings(SECRET_KEY=key, SECRET_KEY_FROM_FILE=True, DEBUG=False):
            with self.assertLogs("config.auth", "WARNING") as logs:
                self.assertTrue(warn_if_secret_key_from_file())
        self.assertIn(".django_secret_key", logs.output[0])
        self.assertNotIn(key, logs.output[0])
        for quiet in ({"SECRET_KEY_FROM_FILE": False, "DEBUG": False}, {"SECRET_KEY_FROM_FILE": True, "DEBUG": True}):
            with self.subTest(quiet=quiet), override_settings(**quiet), self.assertNoLogs("config.auth", "WARNING"):
                self.assertFalse(warn_if_secret_key_from_file())

    def test_compose_templates_pass_the_key_to_the_backend(self):
        for path in ("docker/docker-compose.yml", "docker-compose.portainer.yml"):
            compose = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
            with self.subTest(path=path):
                self.assertIn("DJANGO_SECRET_KEY=${DJANGO_SECRET_KEY:-}", compose["services"]["backend"]["environment"])


@private_only("scripts/imac-preview-stage.sh")
class StagingKeyTests(SimpleTestCase):
    """Die Teststage bekommt einen eigenen Schlüssel, der Neustarts und neue Images übersteht."""

    STUB = """
    docker() {
        printf '%s\\n' "$*" >> "$log"
        case "$1 $2" in
            "run --rm") printf '%s' "$key" ;;
            "run -d") printf 'schluessel=%s\\n' "$(printf '%s' "${DJANGO_SECRET_KEY:-}" | wc -c)" >> "$log" ;;
        esac
    }
    source scripts/imac-preview-stage.sh staging-up registry.example.org/test
    """

    def _rollout(self, key: str) -> tuple[subprocess.CompletedProcess, str]:
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "log"
            result = subprocess.run(
                ["bash", "-c", "log=$1; key=$2; set -- staging-up registry.example.org/test\n" + self.STUB, "bash", str(log), key],
                cwd=ROOT, capture_output=True, text=True,
            )
            return result, log.read_text(encoding="utf-8")

    def test_key_reaches_only_the_environment(self):
        key = "k" * 67
        result, log = self._rollout(key)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tw-staging-secret:/secret", log)
        self.assertIn("-e DJANGO_SECRET_KEY -e DJANGO_DEBUG=False", log)
        self.assertIn("schluessel=67", log)
        self.assertNotIn(key, log + result.stdout + result.stderr)

    def test_unreadable_key_keeps_the_running_stage(self):
        result, log = self._rollout("")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("rm -f", log)
