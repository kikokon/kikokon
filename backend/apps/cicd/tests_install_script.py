"""TW-748, TW-662, TW-663: deploy/install.sh ohne echten Docker-Dienst. `docker` und `sleep` sind Attrappen im PATH."""
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import skipIf

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[3]
VERSION = (ROOT / "backend/VERSION").read_text().strip()
TOOLS = ("sh", "cat", "chmod", "dirname", "env", "grep", "mkdir", "mktemp", "mv", "openssl", "rm", "rmdir", "sed", "sort", "stty", "tr")
SECRETS = ("DJANGO_SECRET_KEY", "KIKOKON_SECRETS_KEY", "WEBHOOK_SECRET")

# Steht für den Server aus `SERVER`; Abfragen gelingen nur lesend.
FAKE_PSYCOPG = '''
import json, os
from types import SimpleNamespace
server = json.loads(os.environ["SERVER"])
class Error(Exception): pass
class Connection:
    read_only = False
    info = SimpleNamespace(server_version=server.get("version", 140000), parameter_status=lambda name: server.get("encoding", "UTF8"))
    pgconn = SimpleNamespace(ssl_in_use=server.get("ssl", False))
    def execute(self, sql):
        assert self.read_only
        return SimpleNamespace(fetchone=lambda: (server.get("create", True) if "privilege" in sql else server.get("tables", 0),))
def connect(**given):
    assert given == dict(host="db.example.org", port="5432", dbname="kiko_db", user="kiko_user", password="Pw-1", connect_timeout=10)
    if "error" in server: raise Error(server["error"])
    return Connection()
'''

FAKE_DOCKER = r"""#!/bin/sh
echo "$*" >> "$FAKE/aufrufe"
drop() { sed "/$1/d" "$2" > "$2.tmp" && mv "$2.tmp" "$2"; }
case "$*" in
  "compose version --short") [ -e "$FAKE/ohne-compose" ] && exit 1; cat "$FAKE/version" ;;
  "volume ls"*) [ -e "$FAKE/kein-dienst" ] && exit 1; cat "$FAKE/volumes" ;;
  "ps -a"*) sed "s/$/ \//; s/ \(.*\) \/$/ \1/" "$FAKE/container" ;;
  *" pull "*)
    [ -e "$FAKE/zweiter-aufruf" ] && echo kikokon_data >> "$FAKE/volumes"
    [ -e "$FAKE/pull-fehler" ] && exit 1; exit 0 ;;
  *" up -d postgres")
    echo kikokon_pgdata >> "$FAKE/volumes"; echo "kikokon-postgres docker/postgres" >> "$FAKE/container"
    [ -e "$FAKE/postgres-start" ] && exit 1; exit 0 ;;
  "exec kikokon-postgres pg_isready "*) [ -e "$FAKE/postgres-ungesund" ] && exit 1; exit 0 ;;
  "exec -i kikokon-postgres psql "*) cat >> "$FAKE/sql"; [ -e "$FAKE/postgres-sql" ] && exit 3; exit 0 ;;
  "rm -f -v kikokon-postgres") drop kikokon-postgres "$FAKE/container" ;;
  "volume rm kikokon_pgdata") drop kikokon_pgdata "$FAKE/volumes" ;;
  "run --rm -i --entrypoint python "*)
    cat >> "$FAKE/pruefung"
    [ -e "$FAKE/datenbank" ] && { echo "Keine Verbindung: timeout" >&2; exit 1; }
    cat "$FAKE/tls" ;;
  *" up -d forgejo")
    echo kikokon_forgejo >> "$FAKE/volumes"; echo "kikokon-forgejo docker/forgejo" >> "$FAKE/container"
    [ -e "$FAKE/forgejo-start" ] && exit 1; exit 0 ;;
  "network ls"*) [ -e "$FAKE/netz" ] && echo docker_default; exit 0 ;;
  "network rm docker_default") echo weg > "$FAKE/netz-entfernt" ;;
  "logs --tail"*) echo "Meldung aus dem Forgejo-Log" ;;
  "exec kikokon-forgejo curl "*127.0.0.1*) [ -e "$FAKE/forgejo-ungesund" ] && exit 1; exit 0 ;;
  "exec kikokon-forgejo curl "*) [ -e "$FAKE/forgejo-adresse" ] && exit 6; exit 0 ;;
  "exec kikokon-forgejo forgejo admin user create "*)
    [ -e "$FAKE/forgejo-konto" ] && { echo "name is reserved [name: admin]" >&2; exit 1; }
    echo "generated random password is '$(cat "$FAKE/passwort")'"; echo "New user has been successfully created!" ;;
  "exec kikokon-forgejo forgejo admin user generate-access-token "*)
    [ -e "$FAKE/forgejo-token" ] && exit 1; cat "$FAKE/token" ;;
  "exec -i kikokon-forgejo curl "*)
    cat > "$FAKE/api-eingabe"; [ -e "$FAKE/forgejo-organisation" ] && exit 22; exit 0 ;;
  "rm -f -v kikokon-forgejo") drop kikokon-forgejo "$FAKE/container" ;;
  "volume rm kikokon_forgejo") drop kikokon_forgejo "$FAKE/volumes" ;;
  *" up -d"*)
    env > "$FAKE/umgebung"
    echo kikokon_data >> "$FAKE/volumes"; echo kikokon-backend >> "$FAKE/container"
    [ -e "$FAKE/up-fehler" ] && exit 1; : > "$FAKE/gestartet" ;;
  "exec kikokon-frontend "*) [ -e "$FAKE/ungesund" ] || [ ! -e "$FAKE/gestartet" ] && exit 1; echo '{"status": "ok"}' ;;
esac
"""


@skipIf(os.name == "nt", "Das Skript läuft nur unter Linux.")
class InstallScriptTests(SimpleTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clone = self.base / "kikokon"
        for name in ("deploy/install.sh", "docker/docker-compose.yml", "backend/VERSION"):
            (self.clone / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.clone / name)
        self.env_file = self.base / "kikokon.env"
        self.fake = self.base / "fake"
        self.bin = self.base / "bin"
        self.fake.mkdir()
        self.bin.mkdir()
        for name, text in (("aufrufe", ""), ("volumes", "andere_daten\n"), ("container", ""), ("version", "2.29.1\n"),
                           ("token", os.urandom(20).hex() + "\n"), ("passwort", os.urandom(6).hex()), ("tls", "disable\n")):
            (self.fake / name).write_text(text)
        for tool in TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))
        self.program("docker", FAKE_DOCKER)
        self.program("sleep", "#!/bin/sh\nexit 0\n")

    def program(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def flag(self, name, active=True):
        (self.fake / name).touch() if active else (self.fake / name).unlink()

    def install(self, *args, answers="\n", **env):
        return subprocess.run(
            [str(self.bin / "sh"), str(self.clone / "deploy/install.sh"), *args], input=answers, text=True, encoding="utf-8",
            capture_output=True, timeout=60, env={"PATH": str(self.bin), "HOME": str(self.base), "FAKE": str(self.fake), **env},
        )

    def values(self):
        lines = [line for line in self.env_file.read_text().splitlines() if line and not line.startswith("#")]
        return dict(line.split("=", 1) for line in lines)

    def calls(self):
        return (self.fake / "aufrufe").read_text()

    def assert_untouched(self, result, reason):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)
        self.assertEqual({path.name for path in self.base.iterdir()} - {"kikokon", "fake", "bin"}, set())
        self.assertNotRegex(self.calls(), r" (pull|up) ")

    def test_missing_requirement_stops_before_any_change(self):
        cases = {
            "docker": lambda: (self.bin / "docker").unlink(),
            "openssl": lambda: (self.bin / "openssl").unlink(),
            "Compose": lambda: self.flag("ohne-compose"),
            "2.20": lambda: (self.fake / "version").write_text("2.19.9\n"),
            "Docker-Dienst": lambda: self.flag("kein-dienst"),
        }
        for reason, prepare in cases.items():
            with self.subTest(missing=reason):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                prepare()
                self.assert_untouched(self.install(), reason)

    def test_newer_compose_versions_are_accepted(self):
        for version in ("v2.20.0", "2.40.3-desktop.1", "5.0.1"):
            with self.subTest(version=version):
                self.doCleanups()
                self.setUp()
                (self.fake / "version").write_text(version + "\n")
                self.assertEqual(self.install().returncode, 0)

    def test_existing_env_file_stays_unchanged(self):
        self.env_file.write_text("EIGENER=wert\n")
        before = self.env_file.stat()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bestehende Installation", result.stderr)
        self.assertEqual(self.env_file.read_text(), "EIGENER=wert\n")
        self.assertEqual((self.env_file.stat().st_mtime_ns, self.env_file.stat().st_mode), (before.st_mtime_ns, before.st_mode))
        self.assertNotRegex(self.calls(), r" (pull|up) ")

    def test_existing_volume_or_container_stays_unchanged(self):
        for kind, name in (("volumes", "kikokon_data"), ("volumes", "kikokon_pgdata"), ("volumes", "kikokon_doctor"), ("volumes", "kikokon_forgejo"), ("container", "kikokon-forgejo"),
                           ("container", "kikokon-backend"), ("container", "kikokon-frontend"),
                           ("container", "kikokon-postgres"), ("container", "kikokon-watchtower"),
                           # Anders benannt, aber derselbe Compose-Dienst: `up` würde ihn ersetzen.
                           ("container", "frueherer-name docker/backend")):
            with self.subTest(name=name):
                self.doCleanups()
                self.setUp()
                (self.fake / kind).write_text(f"andere\n{name}\n")
                self.assert_untouched(self.install(), "bestehende Installation")

    def test_similar_names_are_no_existing_installation(self):
        (self.fake / "volumes").write_text("alt_kikokon_data\nkikokon_data_kopie\n")
        (self.fake / "container").write_text("anderes-backend anderes/backend\nmein-kikokon-backend\n")
        self.assertEqual(self.install().returncode, 0)

    def test_env_file_is_private_and_complete_without_secrets_in_the_output(self):
        token = "geheim-" + os.urandom(8).hex()
        result = self.install(answers=f"\nhttps://git.example.org/\n{token}\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)
        values = self.values()
        self.assertEqual(values["KIKOKON_IMAGE_TAG"], VERSION)
        self.assertEqual(values["GIT_SERVER"], "forgejo")
        self.assertEqual((values["FORGEJO_BASE_URL"], values["FORGEJO_API_TOKEN"]), ("https://git.example.org", token))
        self.assertEqual((values["KIKOKON_PROFILE"], values["KIKOKON_BIND_HOST"]), ("heimserver", "127.0.0.1"))
        self.assertEqual(len({values[name] for name in SECRETS}), len(SECRETS))
        # Ohne das Profil updates läuft kein Watchtower, ein Token meldete nur einen fehlenden Dienst.
        self.assertNotIn("WATCHTOWER_API_TOKEN", values)
        # Port 80 kann im Container ohne root fehlen (docker/nginx-port-80.sh), 8080 ist immer offen.
        self.assertIn("http://127.0.0.1:8080/api/v1/health", self.calls())
        for name in (*SECRETS, "FORGEJO_API_TOKEN"):
            self.assertGreaterEqual(len(values[name]), 20)
            self.assertNotIn(values[name], result.stdout + result.stderr + self.calls())
        self.assertGreaterEqual(len(values["DJANGO_SECRET_KEY"]), 50)
        self.assertIn("http://localhost/", result.stdout)
        self.assertIn("write_protection --setup-code", result.stdout)
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin", "kikokon.env"})

    def test_written_names_are_known_to_the_compose_file(self):
        self.install()
        known = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "docker/docker-compose.yml").read_text(encoding="utf-8")))
        self.assertLessEqual(set(self.values()), known)

    def test_defaults_without_answers_have_no_address(self):
        result = self.install(answers="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.values()["FORGEJO_BASE_URL"], self.values()["FORGEJO_API_TOKEN"]), ("", ""))

    def test_unsafe_answers_are_refused_without_echo(self):
        for answers in ("ftp://git.example.org\n", "https://user:pw-geheim@git.example.org\n", "https://git.example.org/$X\n",
                        "https://git.example.org\nwert mit-geheim\n"):
            with self.subTest(answers=answers):
                self.doCleanups()
                self.setUp()
                result = self.install(answers="\n" + answers)
                self.assert_untouched(result, "ungültig")
                self.assertNotIn("geheim", result.stdout + result.stderr)

    def test_failed_download_leaves_nothing_behind(self):
        self.flag("pull-fehler")
        result = self.install()
        self.assertIn(VERSION, result.stderr)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})
        self.assertNotIn(" up -d", self.calls())
        self.flag("pull-fehler", False)
        self.assertEqual(self.install().returncode, 0)

    def test_failed_start_can_be_continued_with_the_same_secrets(self):
        for failure in ("up-fehler", "ungesund"):
            with self.subTest(failure=failure):
                self.doCleanups()
                self.setUp()
                self.flag(failure)
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("erneut", result.stderr)
                first = self.env_file.read_text()
                self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)
                self.flag(failure, False)
                result = self.install()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.env_file.read_text(), first)
                # Danach gilt die Installation als fertig.
                self.assertIn("bestehende Installation", self.install().stderr)
                self.assertNotRegex(self.calls(), r"\b(down|rm|prune)\b")

    def test_running_installation_with_a_left_over_marker_is_not_updated(self):
        self.flag("ungesund")
        self.install()
        self.flag("ungesund", False)
        (self.fake / "aufrufe").write_text("")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(self.calls(), r" (pull|up) ")
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin", "kikokon.env"})

    def test_marker_without_env_file_does_not_skip_the_checks(self):
        (self.base / "kikokon.env.unvollstaendig").touch()
        (self.fake / "volumes").write_text("kikokon_data\n")
        result = self.install()
        self.assertIn("bestehende Installation", result.stderr)
        self.assertNotRegex(self.calls(), r" (pull|up) ")

    def test_installation_finished_meanwhile_by_a_second_call_is_kept(self):
        self.flag("zweiter-aufruf")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bestehende Installation", result.stderr)
        self.assertNotIn(" up -d", self.calls())
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})

    def test_dangling_link_as_env_file_is_not_replaced(self):
        self.env_file.symlink_to(self.base / "nicht-eingehaengt" / "kikokon.env")
        result = self.install()
        self.assertIn("bestehende Installation", result.stderr)
        self.assertTrue(self.env_file.is_symlink())

    def test_cdpath_does_not_change_the_clone(self):
        result = subprocess.run(
            [str(self.bin / "sh"), "deploy/install.sh"], input="\n", text=True, encoding="utf-8", capture_output=True, timeout=60,
            cwd=self.clone, env={"PATH": str(self.bin), "HOME": str(self.base), "FAKE": str(self.fake), "CDPATH": ".:/tmp"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def wait_for(self, condition):
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "Zeit abgelaufen")
            time.sleep(0.02)

    def test_interrupt_at_the_hidden_token_prompt_stops_and_restores_the_terminal(self):
        import pty
        import termios

        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            with self.subTest(signal=number.name):
                self.doCleanups()
                self.setUp()
                terminal, stdin = pty.openpty()
                self.addCleanup(os.close, terminal)
                self.addCleanup(os.close, stdin)
                process = subprocess.Popen(
                    [str(self.bin / "sh"), str(self.clone / "deploy/install.sh")], stdin=stdin,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={"PATH": str(self.bin), "HOME": str(self.base), "FAKE": str(self.fake)},
                )
                self.addCleanup(process.wait)
                self.addCleanup(process.kill)
                echo = lambda: bool(termios.tcgetattr(stdin)[3] & termios.ECHO)  # noqa: E731
                os.write(terminal, b"n\nhttps://git.example.org\n")
                self.wait_for(lambda: not echo())
                process.send_signal(number)
                # dash wertet das Signal erst nach dem Ende der Eingabe aus.
                os.write(terminal, b"\n")
                self.assertEqual(process.wait(timeout=10), 130)
                self.assertTrue(echo())
                self.assertNotRegex(self.calls(), r" (pull|up) ")
                self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})

    def test_interrupt_during_the_download_removes_the_temporary_file(self):
        self.program("docker", FAKE_DOCKER.replace('*" pull "*)', '*" pull "*) touch "$FAKE/laedt"; while [ -e "$FAKE/laedt" ]; do :; done'))
        (self.bin / "touch").symlink_to(shutil.which("touch"))
        for number in (signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=number.name):
                process = subprocess.Popen(
                    [str(self.bin / "sh"), str(self.clone / "deploy/install.sh")], stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={"PATH": str(self.bin), "HOME": str(self.base), "FAKE": str(self.fake)},
                )
                self.addCleanup(process.kill)
                process.stdin.write(b"n\nhttps://git.example.org\ntoken-1234567890\n")
                process.stdin.close()
                self.wait_for((self.fake / "laedt").exists)
                process.send_signal(number)
                (self.fake / "laedt").unlink()
                self.assertEqual(process.wait(timeout=10), 130)
                self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})

    def test_image_source_can_be_chosen(self):
        result = self.install("--registry", "registry.example.org/team", "--tag", "1.2.3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.values()["KIKOKON_IMAGE_REGISTRY"], "registry.example.org/team")
        self.assertEqual(self.values()["KIKOKON_IMAGE_TAG"], "1.2.3")

    def test_env_file_location_can_be_chosen(self):
        target = self.base / "eigener ordner"
        target.mkdir()
        self.env_file = target / "stack.env"
        self.assertEqual(self.install("--env-file", str(self.env_file)).returncode, 0)
        self.assertEqual(self.values()["GIT_SERVER"], "forgejo")

    def test_shell_variables_do_not_override_the_env_file(self):
        self.assertEqual(self.install(KIKOKON_BIND_HOST="0.0.0.0", COMPOSE_PROFILES="postgres").returncode, 0)
        environment = (self.fake / "umgebung").read_text()
        self.assertNotIn("KIKOKON_BIND_HOST", environment)
        self.assertNotIn("COMPOSE_PROFILES", environment)

    BUNDLED = "j\ngit.example.org\n3999\npo-test\norg-test\n"

    def secret(self, name):
        return (self.fake / name).read_text().strip()

    def test_existing_installation_is_not_asked_about_forgejo(self):
        self.env_file.write_text("EIGENER=wert\n")
        result = self.install(answers=self.BUNDLED)
        self.assertIn("bestehende Installation", result.stderr)
        self.assertNotIn("Forgejo", result.stdout)
        self.assertEqual(self.env_file.read_text(), "EIGENER=wert\n")

    def test_bundled_forgejo_is_off_without_an_answer(self):
        for answers in ("", "\n", "n\n", "Nein\n"):
            with self.subTest(answers=answers):
                self.doCleanups()
                self.setUp()
                result = self.install(answers=answers)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.values()["GIT_SERVER"], "forgejo")
                self.assertNotIn("COMPOSE_PROFILES", self.values())
                self.assertNotIn("kikokon-forgejo", self.calls())

    def test_bundled_forgejo_needs_a_newer_compose(self):
        # Ältere Versionen legen beim Start von Forgejo auch kikokon_data an, das nach einem Fehler liegen bliebe.
        (self.fake / "version").write_text("2.28.9\n")
        self.assert_untouched(self.install(answers=self.BUNDLED), "2.29")
        self.assertEqual(self.install().returncode, 0)

    def test_unclear_choice_is_refused(self):
        self.assert_untouched(self.install(answers="https://git.example.org\n"), "j oder n")

    def test_bundled_forgejo_is_set_up_and_connected(self):
        result = self.install(answers=self.BUNDLED)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)
        values = self.values()
        self.assertEqual(
            {name: values[name] for name in ("GIT_SERVER", "COMPOSE_PROFILES", "FORGEJO_BASE_URL", "FORGEJO_HTTP_PORT", "FORGEJO_BIND_HOST")},
            {"GIT_SERVER": "forgejo", "COMPOSE_PROFILES": "forgejo", "FORGEJO_BASE_URL": "http://git.example.org:3999",
             "FORGEJO_HTTP_PORT": "3999", "FORGEJO_BIND_HOST": "0.0.0.0"},
        )
        self.assertRegex(values["FORGEJO_IMAGE_TAG"], r"^\d+$")
        self.assertIn(f"\nFORGEJO_IMAGE_TAG={values['FORGEJO_IMAGE_TAG']}\n", (ROOT / "deploy/compose.env.example").read_text(encoding="utf-8"))
        self.assertEqual(values["FORGEJO_API_TOKEN"], self.secret("token"))
        self.assertEqual(self.env_file.read_text().count("FORGEJO_API_TOKEN="), 1)
        self.assertGreaterEqual(len(values["WEBHOOK_SECRET"]), 32)
        self.assertGreaterEqual(len(values["FORGEJO_SECRET_KEY"]), 32)
        known = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "docker/docker-compose.yml").read_text(encoding="utf-8")))
        self.assertLessEqual(set(values) - {"COMPOSE_PROFILES"}, known)
        calls = self.calls()
        for part in ("--admin", "--username po-test", "--random-password", '{"username":"org-test"', "/api/v1/orgs"):
            self.assertIn(part, calls)
        # Erst Forgejo mit Konto, Token und Organisation, dann KIKokon mit den fertigen Werten.
        self.assertLess(calls.index("/api/v1/orgs"), calls.rindex(" up -d"))
        self.assertIn('"visibility":"private"', calls)
        self.assertIn("--scopes write:repository,write:issue,write:organization ", calls)
        self.assertRegex(calls, r" pull -q backend frontend forgejo\n")
        self.assertIn("http://git.example.org:3999/api/healthz", calls)
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin", "kikokon.env"})

    def test_forgejo_secrets_are_neither_printed_nor_passed_as_arguments(self):
        result = self.install(answers=self.BUNDLED)
        self.assertIn(self.secret("token"), (self.fake / "api-eingabe").read_text())
        for name in ("FORGEJO_API_TOKEN", "WEBHOOK_SECRET", "FORGEJO_SECRET_KEY"):
            self.assertNotIn(self.values()[name], result.stdout + result.stderr + self.calls())
        clone = "".join(path.read_text(encoding="utf-8") for path in self.clone.rglob("*") if path.is_file())
        self.assertNotIn(self.secret("token"), clone)
        # Das Startpasswort steht genau einmal am Bildschirm und nirgends sonst.
        self.assertEqual(result.stdout.count(self.secret("passwort")), 1)
        self.assertNotIn(self.secret("passwort"), self.env_file.read_text() + self.calls())

    def test_forgejo_answers_have_no_default(self):
        lines = self.BUNDLED.splitlines()
        for index in range(1, len(lines)):
            with self.subTest(empty=index):
                self.doCleanups()
                self.setUp()
                answers = "\n".join([*lines[:index], "", *lines[index + 1:]]) + "\n"
                result = self.install(answers=answers)
                self.assert_untouched(result, "ungültig")
                self.assertNotIn("[", result.stdout.split("[j/N]", 1)[1])

    def test_unusable_forgejo_answers_are_refused(self):
        lines = self.BUNDLED.splitlines()
        cases = [(1, value) for value in ("localhost", "LocalHost", "127.0.0.1", "0.0.0.0", "http://git.example.org", "a b", "-x", "$X")]
        cases += [(2, value) for value in ("0", "80", "65536", "99999999999999999999", "-1", "abc", "3999x", "08")]
        cases += [(3, value) for value in ("po test", "-po", "po\"x", "po;x")] + [(4, value) for value in ("org test", "Po-Test", 'o"x')]
        for index, value in cases:
            with self.subTest(index=index, value=value):
                self.doCleanups()
                self.setUp()
                self.assert_untouched(self.install(answers="\n".join([*lines[:index], value, *lines[index + 1:]]) + "\n"), "ungültig")

    def test_failed_forgejo_step_leaves_nothing_behind_and_can_be_repeated(self):
        for step, reason in (("start", "Port 3999"), ("ungesund", "Meldung aus dem Forgejo-Log"), ("adresse", "git.example.org"), ("konto", "name is reserved"),
                             ("token", "Zugangstoken"), ("organisation", "org-test")):
            with self.subTest(step=step):
                self.doCleanups()
                self.setUp()
                self.flag(f"forgejo-{step}")
                result = self.install(answers=self.BUNDLED)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
                self.assertNotIn(self.secret("passwort"), result.stdout + result.stderr)
                self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})
                self.assertEqual((self.fake / "volumes").read_text(), "andere_daten\n")
                self.assertEqual((self.fake / "container").read_text(), "")
                self.assertTrue((self.fake / "netz-entfernt").exists())
                self.flag(f"forgejo-{step}", False)
                self.assertEqual(self.install(answers=self.BUNDLED).returncode, 0)

    def test_missing_initial_password_stops_the_setup(self):
        (self.fake / "passwort").write_text("")
        result = self.install(answers=self.BUNDLED)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Startpasswort", result.stderr)
        self.assertEqual((self.fake / "volumes").read_text(), "andere_daten\n")

    def test_existing_network_is_kept_after_a_failure(self):
        self.flag("netz")
        self.flag("forgejo-konto")
        self.assertNotEqual(self.install(answers=self.BUNDLED).returncode, 0)
        self.assertFalse((self.fake / "netz-entfernt").exists())

    def test_foreign_forgejo_in_the_same_compose_project_is_not_replaced(self):
        (self.fake / "container").write_text("mein-git docker/forgejo\n")
        result = self.install(answers=self.BUNDLED)
        self.assertIn("docker/forgejo", result.stderr)
        self.assertNotRegex(self.calls(), r" up |(?m:^rm )")
        # Ohne mitgeliefertes Forgejo stört es nicht.
        self.assertEqual(self.install().returncode, 0)

    def test_installation_finished_during_the_forgejo_setup_is_kept(self):
        self.program("docker", FAKE_DOCKER.replace('cat > "$FAKE/api-eingabe";', 'cat > "$FAKE/api-eingabe"; echo kikokon_data >> "$FAKE/volumes";'))
        result = self.install(answers=self.BUNDLED)
        self.assertIn("bestehende Installation", result.stderr)
        self.assertIn("kikokon_data", (self.fake / "volumes").read_text())
        self.assertFalse(self.env_file.exists())

    def test_second_call_waits_for_no_one_and_changes_nothing(self):
        lock = self.base / "kikokon.env.sperre"
        lock.mkdir()
        for answers in ("", self.BUNDLED):
            with self.subTest(answers=answers):
                result = self.install(answers=answers)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(str(lock), result.stderr)
                self.assertNotRegex(self.calls(), r" up |(?m:^(rm|volume rm) )")
                self.assertTrue(lock.exists())

    def signal_during(self, tool, script, number=signal.SIGTERM):
        """Ersetzt ein Programm durch eines, das dem Installer währenddessen ein Signal schickt."""
        target = self.bin / tool
        target.unlink()
        self.program(tool, script.replace("SIGNAL", f"kill -{int(number)} $PPID"))
        return self.install(answers=self.BUNDLED)

    def test_signal_while_saving_keeps_env_file_and_forgejo_together(self):
        result = self.signal_during("mv", f'#!/bin/sh\n{shutil.which("mv")} "$@"\nSIGNAL\n')
        saved = self.env_file.exists()
        self.assertTrue(saved, result.stderr)
        self.assertIn("kikokon_forgejo", (self.fake / "volumes").read_text())
        self.assertNotRegex(self.calls(), r"(?m)^(rm|volume rm) ")

    def test_second_signal_does_not_stop_the_cleanup(self):
        self.flag("forgejo-konto")
        result = self.signal_during(
            "docker", FAKE_DOCKER.replace('"rm -f -v kikokon-forgejo")', '"rm -f -v kikokon-forgejo") SIGNAL;'), signal.SIGINT,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.fake / "volumes").read_text(), "andere_daten\n")
        self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})

    def test_foreign_forgejo_started_meanwhile_is_not_removed(self):
        self.program("docker", FAKE_DOCKER.replace('echo kikokon_data >> "$FAKE/volumes"', 'echo kikokon_forgejo >> "$FAKE/volumes"', 1))
        self.flag("zweiter-aufruf")
        result = self.install(answers=self.BUNDLED)
        self.assertIn("bestehende Installation", result.stderr)
        self.assertNotRegex(self.calls(), r"(?m)^(rm|volume rm) ")

    def test_failed_kikokon_start_keeps_the_connected_forgejo_for_the_next_call(self):
        self.flag("up-fehler")
        result = self.install(answers=self.BUNDLED)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(self.secret("passwort"), result.stdout)
        first = self.env_file.read_text()
        self.flag("up-fehler", False)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.env_file.read_text(), first)
        self.assertEqual(self.calls().count("user create"), 1)
        self.assertNotRegex(self.calls(), r"(?m)^(rm|volume rm) ")

    EXTERN = "3\ndb.example.org\n5432\nkiko_db\nkiko_user\nPw-kiko.1!\n"
    EXTERN_FORGEJO = "git_db\ngit_user\nPw-git.2!\n"

    def test_sqlite_is_the_default_and_asks_nothing_about_a_server(self):
        for answers in ("n\n\n", "n\n\n\n", "n\n\n1\n", self.BUNDLED, self.BUNDLED + "1\n"):
            with self.subTest(answers=answers):
                self.doCleanups()
                self.setUp()
                result = self.install(answers=answers)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotRegex(result.stdout, "Datenbankserver|Passwort des Datenbank")
                self.assertFalse({"DATABASE_URL", "POSTGRES_PASSWORD", "FORGEJO_DB_TYPE"} & set(self.values()))
                self.assertNotIn("postgres", self.calls().replace("kikokon-postgres ", ""))

    def test_unknown_database_choice_is_refused(self):
        self.assert_untouched(self.install(answers="n\n\npostgres\n"), "1, 2 oder 3")

    def test_bundled_postgres_without_forgejo(self):
        result = self.install(answers="n\n\n2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        values = self.values()
        self.assertEqual(values["COMPOSE_PROFILES"], "postgres")
        self.assertGreaterEqual(len(values["POSTGRES_PASSWORD"]), 32)
        self.assertEqual(values["DATABASE_URL"], f"postgresql://kikokon:{values['POSTGRES_PASSWORD']}@postgres:5432/kikokon")
        self.assertRegex(self.calls(), r" pull -q backend frontend postgres\n")
        self.assertNotIn(values["POSTGRES_PASSWORD"], result.stdout + result.stderr + self.calls())

    def test_bundled_forgejo_gets_its_own_database_in_the_bundled_postgres(self):
        result = self.install(answers=self.BUNDLED + "2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Keine eigene Frage zur Datenbank von Forgejo.
        self.assertNotRegex(result.stdout, "Datenbank für Forgejo:|Benutzer für die Datenbank")
        values = self.values()
        self.assertEqual(
            {name: values[name] for name in ("COMPOSE_PROFILES", "FORGEJO_DB_TYPE", "FORGEJO_DB_HOST", "FORGEJO_DB_NAME", "FORGEJO_DB_USER")},
            {"COMPOSE_PROFILES": "postgres,forgejo", "FORGEJO_DB_TYPE": "postgres", "FORGEJO_DB_HOST": "postgres:5432",
             "FORGEJO_DB_NAME": "forgejo", "FORGEJO_DB_USER": "forgejo"},
        )
        password = values["FORGEJO_DB_PASSWORD"]
        self.assertGreaterEqual(len(password), 32)
        self.assertNotEqual(password, values["POSTGRES_PASSWORD"])
        sql = (self.fake / "sql").read_text()
        self.assertIn(f"CREATE ROLE forgejo LOGIN PASSWORD '{password}'", sql)
        self.assertRegex(sql, r"CREATE DATABASE forgejo OWNER forgejo ENCODING 'UTF8'")
        self.assertNotRegex(sql, "(?i)superuser|createdb|createrole")
        for database in ("forgejo", "kikokon"):
            self.assertIn(f"REVOKE ALL ON DATABASE {database} FROM PUBLIC", sql)
        self.assertNotIn(password, result.stdout + result.stderr + self.calls())
        calls = self.calls()
        self.assertLess(calls.index("psql"), calls.index(" up -d forgejo"))
        # Am Socket antwortet PostgreSQL schon während der ersten Einrichtung, über TCP erst danach.
        self.assertIn("pg_isready -q -h 127.0.0.1", calls)
        self.assertIn("psql -q -v ON_ERROR_STOP=1", calls)
        known = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "docker/docker-compose.yml").read_text(encoding="utf-8")))
        self.assertLessEqual(set(values) - {"COMPOSE_PROFILES"}, known)

    def test_failed_postgres_step_leaves_nothing_behind_and_can_be_repeated(self):
        for step in ("postgres-start", "postgres-ungesund", "postgres-sql", "forgejo-start", "forgejo-organisation"):
            with self.subTest(step=step):
                self.doCleanups()
                self.setUp()
                self.flag(step)
                result = self.install(answers=self.BUNDLED + "2\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("nichts eingerichtet", result.stderr)
                self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})
                self.assertEqual((self.fake / "volumes").read_text(), "andere_daten\n")
                self.assertEqual((self.fake / "container").read_text(), "")
                self.flag(step, False)
                self.assertEqual(self.install(answers=self.BUNDLED + "2\n").returncode, 0)

    def test_external_server_is_checked_before_anything_is_set_up(self):
        for bundled, checks in ((False, 1), (True, 2)):
            with self.subTest(bundled=bundled):
                self.doCleanups()
                self.setUp()
                answers = self.BUNDLED + self.EXTERN + self.EXTERN_FORGEJO if bundled else "n\n\n" + self.EXTERN
                self.flag("datenbank")
                result = self.install(answers=answers)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Keine Verbindung: timeout", result.stderr)
                self.assertIn("nichts eingerichtet", result.stderr)
                self.assertNotIn(" up ", self.calls())
                self.assertEqual({path.name for path in self.base.iterdir()}, {"kikokon", "fake", "bin"})
                self.flag("datenbank", False)
                (self.fake / "aufrufe").write_text("")
                (self.fake / "tls").write_text("require\n")
                result = self.install(answers=answers)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.calls()
                self.assertEqual(calls.count(f"run --rm -i --entrypoint python ghcr.io/kikokon/kikokon-backend:{VERSION}"), checks)
                self.assertLess(calls.rindex("--entrypoint python"), calls.index(" up -d"))
                self.assertNotRegex(calls, "psql| up -d postgres|(?i:create (?:role|database)|grant |alter |drop )")
                values = self.values()
                self.assertEqual(values["DATABASE_URL"], "postgresql://kiko_user:Pw-kiko.1!@db.example.org:5432/kiko_db")
                self.assertNotIn("POSTGRES_PASSWORD", values)
                self.assertNotIn("Pw-", result.stdout + result.stderr + calls)
                if bundled:
                    self.assertEqual(
                        [values[f"FORGEJO_DB_{name}"] for name in ("TYPE", "HOST", "NAME", "USER", "PASSWORD", "SSL_MODE")],
                        ["postgres", "db.example.org:5432", "git_db", "git_user", "Pw-git.2!", "require"],
                    )
                    self.assertEqual(values["COMPOSE_PROFILES"], "forgejo")
                else:
                    self.assertFalse([name for name in values if name.startswith("FORGEJO_DB_")])

    def test_only_own_database_is_removed_after_a_failure(self):
        for answers, hint in ((self.BUNDLED, False), (self.BUNDLED + self.EXTERN + self.EXTERN_FORGEJO, True)):
            with self.subTest(external=hint):
                self.doCleanups()
                self.setUp()
                self.flag("forgejo-start")
                result = self.install(answers=answers)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotRegex(self.calls(), "volume rm kikokon_pgdata|rm -f -v kikokon-postgres")
                self.assertEqual("Datenbank git_db können jetzt Tabellen von Forgejo liegen" in result.stderr, hint)

    def test_check_of_an_external_database(self):
        script = re.search(r"--entrypoint python [^']*-c '\n(.*?)\n' \|\|", (ROOT / "deploy/install.sh").read_text(encoding="utf-8"), re.S).group(1)
        (self.fake / "psycopg.py").write_text(FAKE_PSYCOPG, encoding="utf-8")

        def check(**server):
            return subprocess.run(
                [sys.executable, "-c", script], input="db.example.org\n5432\nkiko_db\nkiko_user\nPw-1\n", text=True,
                capture_output=True, env={**os.environ, "PYTHONPATH": str(self.fake), "SERVER": json.dumps(server)},
            )

        for ssl, mode in ((True, "require"), (False, "disable")):
            result = check(ssl=ssl)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, mode + "\n", ""))
        for server, message in (
            ({"version": 130009}, "zu alt"), ({"encoding": "LATIN1"}, "UTF8"), ({"create": False}, "keine Tabellen anlegen"),
            ({"tables": 1}, "nicht leer"), ({"error": "timeout\nweitere Zeile"}, "Keine Verbindung: timeout\n"),
        ):
            with self.subTest(server=server):
                result = check(**server)
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertIn(message, result.stderr)
                self.assertNotIn("Pw-1", result.stderr)

    def test_external_answers_have_no_default_and_are_checked(self):
        lines = (self.BUNDLED + self.EXTERN + self.EXTERN_FORGEJO).splitlines()
        first = len(self.BUNDLED.splitlines()) + 1
        cases = [(index, "") for index in range(first, len(lines))]
        cases += [(first, value) for value in ("localhost", "127.0.0.1", "db:5432", "-x")] + [(first + 1, "0"), (first + 1, "x")]
        cases += [(first + 2, "a/b"), (first + 3, "a@b"), (first + 5, "kiko_db"), (first + 6, "a b")]
        cases += [(index, value) for index in (first + 4, first + 7) for value in ("a@b", "a:b", "a/b", "a%b", "a#b", "a$b", "a'b", "a b", "a?b")]
        for index, value in cases:
            with self.subTest(index=index - first, value=value):
                self.doCleanups()
                self.setUp()
                result = self.install(answers="\n".join([*lines[:index], value, *lines[index + 1:]]) + "\n")
                self.assert_untouched(result, "ungültig")
                self.assertNotIn("Pw-", result.stdout + result.stderr)
                self.assertNotRegex(result.stdout.split("Datenbankserver", 1)[1], r"\[|z\. B\.")

    def test_unknown_option_is_refused(self):
        self.assert_untouched(self.install("--unbekannt"), "Unbekannte Option")
