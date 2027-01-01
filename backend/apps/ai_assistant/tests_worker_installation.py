"""TW-451: Der privilegierte Installationspfad vertraut keinem runner-Checkout."""
import importlib.util
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from config.private_markers import private_only

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER = REPO_ROOT / "scripts/imac-worker/install-worker-files.py"


@private_only("scripts/imac-worker", "scripts/install-worker-agent.sh", "scripts/install-worker-preview-routes.sh")
class ProtectedWorkerInstallTests(SimpleTestCase):
    def test_health_check_rejects_agent_without_routes(self):
        spec = importlib.util.spec_from_file_location("worker_files", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with mock.patch.object(installer, "run") as run, \
                mock.patch.object(installer.time, "sleep"), \
                mock.patch.object(installer.http.client, "HTTPConnection") as http:
            run.return_value.stdout = ""
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"agent_version":"1", "sqlcl_installed":false, "sqlcl_version":""}'
            with self.assertRaisesRegex(RuntimeError, "Preview-Routen"):
                installer.restart_and_check()
            response.read.return_value = b'{"agent_version":"1", "node_version":""}'
            installer.restart_and_check()

    def test_agent_imports_routes_from_protected_directory(self):
        source = (REPO_ROOT / "scripts/imac-worker/imac-worker-agent.py").read_text()
        self.assertIn('LIB_DIR = "/usr/local/lib/kikokon"', source)
        self.assertNotIn("/home/runner/lib/", source)

    def test_both_installers_use_only_the_fixed_privileged_command(self):
        for name in ("install-worker-agent.sh", "install-worker-preview-routes.sh"):
            with self.subTest(name=name):
                source = (REPO_ROOT / "scripts" / name).read_text()
                self.assertIn('sudo -n "$INSTALLER"', source)
                self.assertIn("INSTALLER=/usr/local/sbin/kikokon-install-worker\n", source)
                self.assertNotIn("compat_path", source)  # TW-505: keine Rückfälle auf alte Pfade
                self.assertNotIn("chown runner:runner", source)
                self.assertNotIn("$SUDO", source)

    def test_sudoers_and_watchdog_use_protected_entrypoints(self):
        sudoers = (INSTALLER.parent / "kikokon-worker-install.sudoers").read_text()
        self.assertIn("runner ALL=(root) NOPASSWD: /usr/local/sbin/kikokon-install-worker ^[0-9a-f]{40}$", sudoers)
        # TW-505: die alte Vorlage ist entfernt, es gibt nur noch eine sudoers-Regel.
        self.assertEqual(sorted(p.name for p in INSTALLER.parent.glob("*.sudoers")), ["kikokon-worker-install.sudoers"])
        watchdog = (INSTALLER.parent / "auto-suspend-watchdog.sh").read_text()
        self.assertIn("runuser -u runner -- /usr/local/bin/imac-preview-stage.sh", watchdog)
        self.assertNotIn("/home/runner/bin/imac-preview-stage.sh", watchdog)

    def test_installer_uses_only_kikokon_directories(self):
        spec = importlib.util.spec_from_file_location("worker_files", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        self.assertEqual(installer.STATE, Path("/var/lib/kikokon-worker-install"))
        self.assertEqual(installer.LIB, Path("/usr/local/lib/kikokon"))
        self.assertFalse(hasattr(installer, "_compat_dir"))

    def test_atomic_install_replaces_symlink_and_insecure_mode(self):
        self.assertTrue(INSTALLER.is_file(), "privilegierter Installer fehlt")
        spec = importlib.util.spec_from_file_location("worker_files", INSTALLER)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "agent.py"
            victim = Path(tmp) / "victim"
            victim.write_bytes(b"outside")
            target.symlink_to(victim)
            with mock.patch.object(installer, "OWNER", os.getuid()), mock.patch.object(installer, "GROUP", os.getgid()):
                installer.install_file(target, b"verified", 0o755)
                self.assertFalse(target.is_symlink())
                self.assertEqual(target.read_bytes(), b"verified")
                self.assertEqual(victim.read_bytes(), b"outside")
                target.chmod(0o777)
                installer.install_file(target, b"verified", 0o755)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)


# Andere Länge als alle späteren Inhalte: git vergleicht Größe und Änderungszeit nur auf die Sekunde genau. Springt die Uhr
# zurück, bliebe eine gleich lange Änderung sonst unbemerkt.
INITIAL = "# initial version\n"


@private_only("scripts/imac-worker/install-worker-files.py")
class VerifiedWorkerInstallTests(SimpleTestCase):
    """Echte Git-Blobs aus einem separaten Repository, simulierte Dienststeuerung."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("worker_files", INSTALLER)
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.work = root / "source"
        self.work.mkdir()
        self.state = root / "state"
        self.state.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.lib = root / "lib"
        for name, value in {"STATE": self.state, "BIN": self.bin, "LIB": self.lib,
                            "OWNER": os.getuid(), "GROUP": os.getgid(),
                            "ENV": {**self.installer.ENV, "HOME": str(root)}}.items():
            patcher = mock.patch.object(self.installer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        for source in (*self.installer.BIN_FILES.values(), *("scripts/" + name for name in self.installer.LIB_FILES)):
            path = self.work / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(INITIAL)
        self.minimum = self.commit()
        self.installer.git("init", "--bare", "-b", "main")
        self.installer.git("remote", "add", "origin", str(self.work))
        self.installer.git("config", "kikokon.minimumCommit", self.minimum)
        restart = mock.patch.object(self.installer, "restart_and_check")
        permissions = mock.patch.object(self.installer, "check_runner_permissions")
        self.restart = restart.start()
        self.permissions = permissions.start()
        self.addCleanup(restart.stop)
        self.addCleanup(permissions.stop)

    def git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.work, capture_output=True, text=True)
        if result.returncode:
            # Als AssertionError: CalledProcessError nennt den Grund nicht und lässt sich zwischen Testprozessen nicht übertragen
            self.fail(f"git {' '.join(args)} endete mit Code {result.returncode}: {result.stdout}{result.stderr}")
        return result.stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-m", "test commit")
        return self.git("rev-parse", "HEAD")

    def test_installation_uses_exact_verified_blobs_and_repairs_permissions(self):
        self.installer.update(self.minimum)
        agent = self.bin / "imac-worker-agent.py"
        routes = self.lib / "imac_worker_preview_routes.py"
        self.assertEqual(agent.read_bytes(), INITIAL.encode())
        self.assertEqual(stat.S_IMODE(agent.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(routes.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(self.lib.stat().st_mode), 0o755)
        self.permissions.assert_called_once()
        self.restart.assert_called_once()
        self.installer.update(self.minimum)
        self.restart.assert_called_once()
        # Ein lokaler, nicht freigegebener Arbeitsstand wird niemals kopiert.
        (self.work / self.installer.BIN_FILES[agent.name]).write_text("# tampered\n")
        routes.chmod(0o666)
        (self.lib / "imac_worker_preview_routes.pyc").write_bytes(b"old bytecode")
        self.installer.update(self.minimum)
        self.assertEqual(agent.read_bytes(), INITIAL.encode())
        self.assertEqual(stat.S_IMODE(routes.stat().st_mode), 0o644)
        self.assertFalse((self.lib / "imac_worker_preview_routes.pyc").exists())
        self.assertEqual(self.restart.call_count, 2)

    def test_agent_and_each_route_asset_change_trigger_installation(self):
        self.installer.update(self.minimum)
        sources = [self.installer.BIN_FILES["imac-worker-agent.py"],
                   *["scripts/" + name for name in self.installer.LIB_FILES]]
        for source in sources:
            with self.subTest(source=source):
                (self.work / source).write_text("# changed\n")
                commit = self.commit()
                self.restart.reset_mock()
                self.installer.update(commit)
                self.restart.assert_called_once()
                destination = self.bin / Path(source).name if source.startswith("scripts/imac-worker/") else self.lib / Path(source).name
                self.assertEqual(destination.read_bytes(), b"# changed\n")

    def test_rejects_unmerged_commit_and_invalid_argument(self):
        self.git("checkout", "-b", "unmerged")
        (self.work / "scripts/imac_worker_preview_routes.py").write_text("# unmerged\n")
        commit = self.commit()
        with self.assertRaises(subprocess.CalledProcessError):
            self.installer.update(commit)
        with self.assertRaises(ValueError):
            self.installer.update("--help")
        self.assertFalse(self.lib.exists())
        self.restart.assert_not_called()

    def test_rejects_downgrade_to_older_main_commit(self):
        self.installer.update(self.minimum)
        (self.work / "scripts/imac_worker_preview_routes.py").write_text("# changed\n")
        commit = self.commit()
        self.installer.update(commit)
        self.restart.reset_mock()
        with self.assertRaises(subprocess.CalledProcessError):
            self.installer.update(self.minimum)
        self.assertEqual((self.lib / "imac_worker_preview_routes.py").read_bytes(), b"# changed\n")
        self.assertEqual((self.state / "installed-commit").read_text().strip(), commit)
        self.restart.assert_not_called()

    def test_failed_restart_restores_previously_verified_files(self):
        self.installer.update(self.minimum)
        (self.work / "scripts/imac_worker_preview_routes.py").write_text("# changed\n")
        commit = self.commit()
        self.restart.side_effect = [RuntimeError("health check failed"), None]
        with self.assertRaises(RuntimeError):
            self.installer.update(commit)
        self.assertEqual((self.lib / "imac_worker_preview_routes.py").read_bytes(), INITIAL.encode())
        self.assertEqual((self.state / "installed-commit").read_text().strip(), self.minimum)

    def test_interrupted_install_is_restarted_before_recording_commit(self):
        self.installer.update(self.minimum)
        (self.work / "scripts/imac_worker_preview_routes.py").write_text("# changed\n")
        commit = self.commit()
        self.installer.verify_commit(commit)
        # Simuliert einen Abbruch nach dem Austausch, vor dem Neustart.
        self.installer.install_files(self.installer.read_files(commit))
        self.restart.reset_mock()
        self.installer.update(commit)
        self.restart.assert_called_once()
        self.assertEqual((self.state / "installed-commit").read_text().strip(), commit)

    def test_update_from_pre_destination_policy_commit_and_rollback(self):
        name = "imac_worker_destinations.py"
        source = self.work / "scripts" / name
        source.unlink()
        previous = self.commit()
        old_lib_files = tuple(file for file in self.installer.LIB_FILES if file != name)
        with mock.patch.object(self.installer, "LIB_FILES", old_lib_files):
            self.installer.update(previous)
        source.write_text("# destination policy\n")
        commit = self.commit()
        self.restart.side_effect = [RuntimeError("health check failed"), None]
        with self.assertRaisesRegex(RuntimeError, "health check failed"):
            self.installer.update(commit)
        self.assertFalse((self.lib / name).exists())
        self.assertEqual((self.state / "installed-commit").read_text().strip(), previous)
        self.restart.side_effect = None
        self.installer.update(commit)
        self.assertEqual((self.lib / name).read_text(), "# destination policy\n")
        self.assertEqual((self.state / "installed-commit").read_text().strip(), commit)

    def test_rollback_state_from_commit_without_later_bin_file_does_not_block_update(self):
        # TW-506 brachte command-guard.py; ein älterer installed-commit darf das Update nicht verhindern.
        name = "tw-command-guard.py"
        source = self.work / self.installer.BIN_FILES[name]
        content = source.read_text()
        source.unlink()
        old_bin_files = {key: value for key, value in self.installer.BIN_FILES.items() if key != name}
        with mock.patch.object(self.installer, "BIN_FILES", old_bin_files):
            previous = self.commit()
            self.installer.update(previous)
        source.write_text(content)
        commit = self.commit()
        self.installer.update(commit)
        self.assertEqual((self.bin / name).read_text(), content)
        self.assertEqual((self.state / "installed-commit").read_text().strip(), commit)

    def test_new_commit_must_still_be_complete(self):
        name = "tw-command-guard.py"
        self.installer.update(self.minimum)
        (self.work / self.installer.BIN_FILES[name]).unlink()
        with self.assertRaises(subprocess.CalledProcessError):
            self.installer.update(self.commit())
