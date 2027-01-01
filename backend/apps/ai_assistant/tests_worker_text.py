"""TW-236: gemeinsames Text-Hilfsmodul scripts/imac_worker_text.py für die Worker-Routen."""
import importlib.util
import subprocess
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from config.private_markers import private_only

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@private_only("scripts/imac_worker_text.py")
class WorkerTextTailTests(SimpleTestCase):
    def setUp(self):
        self.text = _load("imac_worker_text_test", "imac_worker_text.py")

    def test_short_text_is_only_stripped(self):
        self.assertEqual(self.text.tail("  kurz \n", 300), "kurz")
        self.assertEqual(self.text.tail(None, 300), "")

    def test_keeps_whole_lines_and_marks_cut(self):
        out = "\n".join(f"Zeile {i} mit etwas Text" for i in range(50))
        cut = self.text.tail(out, 120)
        self.assertLessEqual(len(cut), 120)
        self.assertTrue(cut.startswith("…\n"))
        self.assertTrue(cut.endswith("Zeile 49 mit etwas Text"))
        self.assertTrue(all(line in out.splitlines() for line in cut.splitlines()[1:]))

    def test_long_last_line_starts_at_word(self):
        cut = self.text.tail("wort " * 40, 50)
        self.assertLessEqual(len(cut), 50)
        self.assertTrue(cut.startswith("… wort"))

    def test_keep_line_survives(self):
        out = "Staging aktualisiert auf abc\n" + "\n".join(f"log {i}" for i in range(100))
        cut = self.text.tail(out, 80, keep=self.text.re.compile(r"^Staging aktualisiert\b"))
        self.assertLessEqual(len(cut), 80)
        self.assertIn("Staging aktualisiert auf abc", cut)


@private_only("scripts/imac_worker_text.py", "scripts/imac_worker_preview_routes.py",
              "scripts/imac_worker_apex_routes.py", "scripts/imac_worker_apex_smoke.py")
class WorkerModulesUseSharedTailTests(SimpleTestCase):
    def test_modules_import_shared_tail_instead_of_copies(self):
        for filename in ("imac_worker_preview_routes.py", "imac_worker_apex_routes.py", "imac_worker_apex_smoke.py"):
            source = (SCRIPTS / filename).read_text(encoding="utf-8")
            self.assertIn("from imac_worker_text import tail", source, filename)
            self.assertNotIn("def _cut_line", source, filename)
        apex = _load("imac_worker_apex_routes_text_test", "imac_worker_apex_routes.py")
        self.assertEqual(apex._tail.__module__, "imac_worker_text")

    def test_modules_still_load_without_text_module(self):
        """Ein root-Installer vor TW-236 liefert imac_worker_text.py nicht aus – die Routen dürfen nicht ausfallen."""
        with mock.patch.dict("sys.modules", {"imac_worker_text": None}):
            for filename in ("imac_worker_apex_routes.py", "imac_worker_apex_smoke.py"):
                mod = _load(f"{filename[:-3]}_legacy_test", filename)
                cut = mod._tail("x" * 500, 300)
                self.assertEqual(len(cut), 300)
                self.assertTrue(cut.startswith("… "))
                self.assertEqual(mod._tail(" kurz ", 300), "kurz")

    def test_smoke_browser_message_is_cut_at_line_and_masks_password(self):
        smoke = _load("imac_worker_apex_smoke_text_test", "imac_worker_apex_smoke.py")
        password = "pw-" + "x" * 6
        stderr = "\n".join(f"Fehlerzeile {i} mit {password}" for i in range(60))

        def fake_run(cmd, **kwargs):
            if "--destination-policy" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "1\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", stderr)

        with mock.patch.object(smoke.os.path, "isfile", return_value=True), \
                mock.patch.object(smoke.os, "access", return_value=True), \
                mock.patch.object(smoke.subprocess, "run", side_effect=fake_run):
            ran, findings, _note = smoke._browser_check("https://example.org/ords/r/a/b/", "u", password, ["home"])
        self.assertTrue(ran)
        detail = findings[0]["detail"]
        self.assertNotIn(password, detail)
        tail = detail.split(": ", 1)[1]
        self.assertTrue(tail.startswith("…\n"), detail)
        self.assertTrue(tail.endswith("Fehlerzeile 59 mit ***"), detail)
        self.assertLessEqual(len(tail), 300)


@private_only("scripts/imac-worker/install-worker-files.py")
class WorkerTextInstalledTests(SimpleTestCase):
    def test_installer_rolls_out_text_module(self):
        installer = _load("worker_files_text_test", "imac-worker/install-worker-files.py")
        self.assertIn("imac_worker_text.py", installer.LIB_FILES)
