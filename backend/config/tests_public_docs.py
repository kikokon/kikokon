"""TW-734: Die öffentliche Doku bleibt erreichbar, verlinkt und frei von internen Tasknummern.

Läuft im privaten Repository (ohne die Pfade der Ausschlussliste) und im öffentlichen Export.
"""
import ipaddress
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
EXCLUDE_LIST = REPO_ROOT / "scripts" / "public-exclude.txt"
START_PAGE = "docs/README.md"
DOC_FOLDERS = ("docs", "deploy", "openshift", "contracts", "worker", "tools", ".github")
SKIPPED_FOLDERS = {"node_modules", "target", "build", "dist"}
# Kopie des Runbooks, die ins Programm kompiliert wird: Ihre Verweise gelten vom Original aus.
RUNBOOK_COPY = "tools/kikokon-doctor/src/runbook.md"

FENCED_CODE = re.compile(r"^(?P<indent>[ \t]*)```.*?^(?P=indent)```[ \t]*$", re.DOTALL | re.MULTILINE)
INLINE_CODE = re.compile(r"`[^`\n]*`")
LINK = re.compile(r"\]\(([^)\s]+)\)")
# Dateinamen: klein, Wörter mit Bindestrich, Umlaute umschrieben, Sprache als .en/.de vor .md.
FILE_NAME = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")
UPPERCASE_NAMES = {
    "README", "CHANGELOG", "CONTRIBUTING", "CODE_OF_CONDUCT", "SECURITY", "TRADEMARKS", "THIRD_PARTY", "THIRD_PARTY_LICENSES",
    "CLAUDE", "AGENTS", "GEMINI", "SKILL",
}
# Feste Orte, die Werkzeuge oder der Export so erwarten
FIXED_PATHS = {".github/pull_request_template.md", ".forgejo/pull_request_template.md", "ROADMAP.md"}
TASK_NUMBER = re.compile(r"\b(?:TW|TH|DRAFT)-\d+")


def _excluded() -> list[str]:
    if not EXCLUDE_LIST.exists():
        return []
    lines = (line.strip() for line in EXCLUDE_LIST.read_text(encoding="utf-8").splitlines())
    return [line.rstrip("/") for line in lines if line and not line.startswith("#")]


def _is_public(path: str, excluded: list[str]) -> bool:
    return not any(path == entry or path.startswith(f"{entry}/") for entry in excluded)


def _doc_files() -> list[Path]:
    files = list(REPO_ROOT.glob("*.md"))
    for folder in DOC_FOLDERS:
        files += (REPO_ROOT / folder).rglob("*.md")
    return files


def markdown_paths() -> list[str]:
    """Alle versionierten Markdown-Dateien; ohne Git (öffentliches Archiv) die der Doku-Ordner."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md"], cwd=REPO_ROOT, capture_output=True, encoding="utf-8", timeout=30,
        )
    except OSError:
        listed = None
    if listed and listed.returncode == 0 and listed.stdout:
        return sorted(name for name in listed.stdout.split("\0") if name)
    return sorted(f.relative_to(REPO_ROOT).as_posix() for f in _doc_files() if SKIPPED_FOLDERS.isdisjoint(f.parts))


def _tidy(name: str) -> str:
    name = name.lower()
    for umlaut, letters in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        name = name.replace(umlaut, letters)
    return re.sub(r"[^a-z0-9.]+", "-", name).strip("-")


def suggested_path(path: str) -> str:
    """Pfad nach der Namensregel; gleich dem übergebenen Pfad, wenn er sie schon erfüllt."""
    if path in FIXED_PATHS:
        return path
    *folders, file = path.split("/")
    if folders and folders[0] == "docs":
        folders = [f if FILE_NAME.fullmatch(f) else _tidy(f) for f in folders]
    stem, language = re.fullmatch(r"(.+?)((?:\.(?:en|de))?)\.md", file).groups()
    if stem not in UPPERCASE_NAMES and not FILE_NAME.fullmatch(stem):
        stem = _tidy(stem)
    return "/".join([*folders, f"{stem}{language}.md"])


def public_pages() -> dict[str, str]:
    excluded = _excluded()
    pages = {}
    for file in _doc_files():
        name = file.relative_to(REPO_ROOT).as_posix()
        if SKIPPED_FOLDERS.isdisjoint(file.parts) and name != RUNBOOK_COPY and _is_public(name, excluded):
            pages[name] = file.read_text(encoding="utf-8")
    return pages


def _anchors(text: str) -> set[str]:
    """Sprungmarken wie auf GitHub und Forgejo, dazu ausdrücklich gesetzte ``id``/``name``."""
    anchors = set(re.findall(r"<a (?:id|name)=\"([^\"]+)\"", text))
    seen: dict[str, int] = {}
    for heading in re.findall(r"^#{1,6} +(.+?) *$", FENCED_CODE.sub("", text), re.MULTILINE):
        heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").lower()
        slug = re.sub(r"[^\w\- ]", "", heading).replace(" ", "-")
        repeated = seen.get(slug, 0)
        seen[slug] = repeated + 1
        anchors.add(f"{slug}-{repeated}" if repeated else slug)
    return anchors


def _local_links(name: str, text: str):
    prose = INLINE_CODE.sub("", FENCED_CODE.sub("", text))
    for target in LINK.findall(prose):
        if "://" in target or target.startswith("mailto:"):
            continue
        path, _, anchor = target.partition("#")
        file = (REPO_ROOT / name).parent / path if path else REPO_ROOT / name
        yield target, file.resolve(), anchor


class PublicDocsTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.excluded = _excluded()
        cls.pages = public_pages()

    def test_links_lead_to_public_files_and_existing_headings(self):
        broken = []
        for name, text in self.pages.items():
            for target, file, anchor in _local_links(name, text):
                relative = file.relative_to(REPO_ROOT).as_posix() if file.is_relative_to(REPO_ROOT) else ""
                if not relative or not file.exists():
                    broken.append(f"{name}: {target} fehlt")
                elif not _is_public(relative, self.excluded):
                    broken.append(f"{name}: {target} ist nicht öffentlich")
                elif anchor and file.suffix == ".md" and anchor not in _anchors(file.read_text(encoding="utf-8")):
                    broken.append(f"{name}: {target} ohne passende Überschrift")
        self.assertEqual(broken, [])

    def test_every_docs_page_is_reachable_from_the_start_page(self):
        reached, open_pages = {START_PAGE}, [START_PAGE]
        while open_pages:
            name = open_pages.pop()
            for _target, file, _anchor in _local_links(name, self.pages[name]):
                if not file.is_relative_to(REPO_ROOT):
                    continue
                relative = file.relative_to(REPO_ROOT).as_posix()
                if relative in self.pages and relative not in reached:
                    reached.add(relative)
                    open_pages.append(relative)
        unreachable = {n for n in self.pages if n.startswith(("docs/", "deploy/", "openshift/"))} - reached
        self.assertEqual(sorted(unreachable), [])

    def test_both_readmes_link_the_start_page(self):
        for name in ("README.md", "README.de.md"):
            with self.subTest(name=name):
                self.assertIn(f"]({START_PAGE})", self.pages[name])

    def test_pages_name_no_internal_task_numbers(self):
        # Beispiele in Code-Schreibweise (`TW-123`) bleiben erlaubt; der Changelog nennt Nummern bewusst.
        found = []
        for name, text in self.pages.items():
            if name.startswith(("docs/", "deploy/", "openshift/", "README")):
                prose = INLINE_CODE.sub("", FENCED_CODE.sub("", text))
                found += [f"{name}: {number}" for number in TASK_NUMBER.findall(prose)]
        self.assertEqual(found, [])


class MarkdownFileNamesTests(SimpleTestCase):
    """Einheitliche Dateinamen, siehe docs/mitentwickeln/entwicklung.md."""

    def test_public_markdown_files_follow_the_naming_rule(self):
        excluded = _excluded()
        wrong = [
            f"{path} bitte umbenennen in {suggested_path(path)}"
            for path in markdown_paths()
            if _is_public(path, excluded) and suggested_path(path) != path
        ]
        self.assertEqual(wrong, [], "Regel: klein, Wörter mit Bindestrich, keine Unterstriche oder Umlaute.")

    def test_rule_suggests_the_right_name(self):
        for path, expected in {
            "docs/betrieb/LOG_WEITERLEITUNG.md": "docs/betrieb/log-weiterleitung.md",
            "docs/INSTALLATION.en.md": "docs/installation.en.md",
            "docs/Über Uns/Größe.md": "docs/ueber-uns/groesse.md",
            "docs/README.md": "docs/README.md",
            "README.de.md": "README.de.md",
            "docs/ROADMAP.md": "docs/roadmap.md",
            "docs/betrieb/ci-fehler-melden.md": "docs/betrieb/ci-fehler-melden.md",
        }.items():
            with self.subTest(path=path):
                self.assertEqual(suggested_path(path), expected)


class InstallationLanguagesTests(SimpleTestCase):
    """Die englische Anleitung nennt dieselben Schritte, Befehle und Werte wie die deutsche."""

    def setUp(self):
        self.de = (REPO_ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
        self.en = (REPO_ROOT / "docs" / "installation.en.md").read_text(encoding="utf-8")

    @staticmethod
    def _commands(text: str) -> list[str]:
        lines = "\n".join(re.findall(r"```(?:bash|yaml|dotenv)\n(.*?)```", text, re.DOTALL)).splitlines()
        commands = (re.sub(r"\s+#.*|^\s*#.*", "", line) for line in lines)
        # Platzhalter und Meldungen sind übersetzt.
        commands = (re.sub(r"<[^>]+>|echo \".*\"", "…", line).strip() for line in commands)
        return [line for line in commands if line]

    def test_same_sections_and_commands(self):
        numbers = re.compile(r"^#{2,3} (\d[\w.]*)", re.MULTILINE)
        self.assertEqual(numbers.findall(self.en), numbers.findall(self.de))
        self.assertEqual(self._commands(self.en), self._commands(self.de))

    def test_same_variables(self):
        variable = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
        self.assertEqual(set(variable.findall(self.en)), set(variable.findall(self.de)))


class PodmanGuideTests(SimpleTestCase):
    """TW-877: Anleitung, Skript und Dockerfiles passen zusammen, auf Deutsch und Englisch."""

    def setUp(self):
        self.de = (REPO_ROOT / "docs" / "installation" / "podman.md").read_text(encoding="utf-8")
        self.en = (REPO_ROOT / "docs" / "installation" / "podman.en.md").read_text(encoding="utf-8")
        self.script_path = REPO_ROOT / "deploy" / "podman" / "kikokon.sh"
        self.script = self.script_path.read_text(encoding="utf-8")

    def test_same_sections_and_commands(self):
        def commands(text):
            return "\n".join(re.findall(r"```\w+\n(.*?)```", text, re.DOTALL)).replace("DATEI", "FILE")

        numbers = re.compile(r"^#{2,3} (\d|macOS|Windows|Linux)", re.MULTILINE)
        self.assertEqual(numbers.findall(self.en), numbers.findall(self.de))
        self.assertEqual(commands(self.en), commands(self.de))

    def test_guide_uses_exactly_the_commands_of_the_script(self):
        offered = set(re.findall(r"^    (\w+)\)", self.script, re.MULTILINE))
        self.assertEqual(set(re.findall(r"kikokon\.sh (\w+)", self.de)), offered)

    def test_script_needs_no_docker_and_publishes_ports_only_locally(self):
        self.assertNotIn("docker.sock", self.script)
        self.assertNotIn("watchtower", self.script.lower())
        self.assertEqual(
            re.findall(r" -p (\S+:\S+)", self.script), ['"${bind:-127.0.0.1}:${port:-8080}:8080"', "127.0.0.1:3000:3000"])
        self.assertIn("\nKIKOKON_BIND_HOST=127.0.0.1\n", self.script)

    def test_script_mounts_only_named_volumes(self):
        """Ordner des Rechners wären am Mac langsam und unter SELinux gesperrt."""
        for volume in re.findall(r" -v (\S+:\S+)", self.script):
            with self.subTest(volume=volume):
                self.assertRegex(volume, r"^kikokon_\w+:/")

    def test_backend_address_lies_in_the_network(self):
        subnet, address = (re.search(rf"^{key}=(\S+)$", self.script, re.MULTILINE)[1] for key in ("subnet", "backend_ip"))
        self.assertIn(ipaddress.ip_address(address), ipaddress.ip_network(subnet))

    def test_base_images_name_their_registry(self):
        """Podman kennt ohne eigene Einstellung keine Kurznamen wie „nginx“."""
        for name in ("docker/backend.Dockerfile", "docker/frontend.Dockerfile", "worker/Dockerfile", "worker/Dockerfile.werkzeuge"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            stages = set(re.findall(r"^FROM .* AS (\S+)$", text, re.MULTILINE))
            for image in re.findall(r"^FROM (?:--platform=\S+ )?(\S+)", text, re.MULTILINE):
                with self.subTest(name=name, image=image):
                    self.assertTrue(image in stages or "." in image.split("/")[0], image)

    @unittest.skipIf(os.name == "nt", "braucht sh und Unix-Rechte")
    def test_start_creates_private_values_once_and_passes_no_key_as_argument(self):
        with tempfile.TemporaryDirectory() as folder:
            podman = Path(folder, "podman")
            podman.write_text('#!/bin/sh\necho "$*" >> "$LOG"\n', encoding="utf-8")
            podman.chmod(0o755)
            config = Path(folder, "config")
            env = {"PATH": f"{folder}:{os.environ['PATH']}", "LOG": f"{folder}/log", "KIKOKON_CONFIG_DIR": str(config)}
            values = []
            for _ in range(2):
                subprocess.run(["sh", str(self.script_path), "start"], env=env, check=True, capture_output=True)
                values.append((config / "kikokon.env").read_text(encoding="utf-8"))
            self.assertEqual(values[0], values[1])
            self.assertEqual((config / "kikokon.env").stat().st_mode & 0o777, 0o600)
            key = re.search(r"^KIKOKON_SECRETS_KEY=(\w{64})$", values[0], re.MULTILINE)[1]
            self.assertNotIn(key, Path(folder, "log").read_text(encoding="utf-8"))


class PortainerGuideTests(SimpleTestCase):
    """TW-883: Anleitung und Portainer-Vorlage passen zusammen, auf Deutsch und Englisch."""

    def setUp(self):
        folder = REPO_ROOT / "docs" / "installation"
        self.de = (folder / "raspberry-pi-portainer.md").read_text(encoding="utf-8")
        self.en = (folder / "raspberry-pi-portainer.en.md").read_text(encoding="utf-8")
        self.template = (REPO_ROOT / "docker-compose.portainer.yml").read_text(encoding="utf-8")

    def _entered(self, text):
        block = re.search(r"<<EOF\n(.*?)\nEOF\n", text, re.DOTALL)[1]
        return {line.split("=", 1)[0] for line in block.splitlines()}

    def test_same_sections_and_commands(self):
        def commands(text):
            for german, english in (("sicherung", "backup"), ("vorher", "previous"), ("DATEI", "FILE"), ("DATUM", "DATE"), (".teil", ".part"), ("Fertig", "Done")):
                text = text.replace(german, english)
            return [block
                    for block in re.findall(r"```\w+\n(.*?)```", text, re.DOTALL)]

        numbers = re.compile(r"^## (\d+)\.", re.MULTILINE)
        self.assertEqual(numbers.findall(self.en), numbers.findall(self.de))
        self.assertEqual(commands(self.en), commands(self.de))
        self.assertEqual(len(re.findall(r"^\|", self.en, re.MULTILINE)), len(re.findall(r"^\|", self.de, re.MULTILINE)))

    def test_every_named_variable_exists_in_the_template(self):
        offered = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)", self.template))
        for text in (self.de, self.en):
            named = set(re.findall(r"`([A-Z][A-Z0-9]*_[A-Z0-9_]+)`", text)) | self._entered(text)
            self.assertEqual(named - offered, set())

    def test_every_required_variable_is_entered_and_explained(self):
        required = set(re.findall(r"\$\{([A-Z0-9_]+):\?", self.template))
        for text in (self.de, self.en):
            self.assertLessEqual(required, self._entered(text))
            self.assertEqual(set(re.findall(r"^\| `([A-Z0-9_]+)` \|", text, re.MULTILINE)), self._entered(text))

    def test_own_images_have_the_name_the_template_expects_and_never_come_from_the_internet(self):
        for text in (self.de, self.en):
            self.assertIn("\nKIKOKON_IMAGE_REGISTRY=localhost/kikokon\n", text)
            for part in ("backend", "frontend"):
                self.assertIn(f"}}/kikokon-{part}:${{KIKOKON_IMAGE_TAG:-latest}}", self.template)
                self.assertIn(f" -t localhost/kikokon/kikokon-{part}:latest ", text)

    def test_ports_and_volumes_match_the_template(self):
        for text in (self.de, self.en):
            for port in ("3080", "8008"):
                self.assertIn(port, self.template)
                self.assertIn(f"`{port}`", text)
            for volume in re.search(r"docker volume rm (.*)", text)[1].split():
                self.assertRegex(self.template, rf"(?m)^  {volume.removeprefix('kikokon_')}:|^  {volume}:")

    def test_volumes_are_created_before_the_stack_and_existing_ones_can_be_found(self):
        for text in (self.de, self.en):
            section = re.search(r"^## 3\..*?^## 4\.", text, re.DOTALL | re.MULTILINE)[0]
            for name in ("data", "docs"):
                self.assertIn(f"\nKIKOKON_{name.upper()}_VOLUME=kikokon_{name}\n", section)
            update = re.search(r"^## 6\..*?^## 7\.", text, re.DOTALL | re.MULTILINE)[0]
            self.assertLess(update.index("docker inspect kikokon-backend"), update.index("**Update the stack**"))

    def test_error_help_sends_existing_installations_to_their_own_volumes(self):
        for text, section in ((self.de, "Abschnitt 6"), (self.en, "section 6")):
            for error in ("is missing a value", "external volume"):
                (row,) = [line for line in text.splitlines() if line.startswith("| `") and error in line]
                self.assertIn(section, row)
        # Auch die Meldung von Compose selbst darf niemanden mit Daten zum Anlegen neuer Volumes schicken.
        for message in re.findall(r"\$\{KIKOKON_(?:DATA|DOCS)_VOLUME:\?([^}]+)\}", self.template):
            self.assertRegex(message, "bestehend.*Abschnitt 6")
        for name in ("installation.md", "installation.en.md"):
            text = (REPO_ROOT / "docs" / name).read_text(encoding="utf-8")
            self.assertNotIn("docker volume create", text)
            self.assertNotIn("KIKOKON_DATA_VOLUME=kikokon_data", text)

    @unittest.skipIf(os.name == "nt", "braucht sh und Unix-Rechte")
    def test_existing_volume_is_never_reported_as_new(self):
        """docker volume create meldet auch bei einem vorhandenen Volume Erfolg. Nur die eigene Kennung beweist, dass es neu ist."""
        names = ["kikokon_data", "kikokon_docs"]
        for text in (self.de, self.en):
            (block,) = [found for found in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) if "docker volume create" in found]
            for existing, failing, new in (
                ([], "", names), (["x_kikokon_data"], "", names), (["kikokon_data"], "", ["kikokon_docs"]), (["kikokon_docs"], "", ["kikokon_data"]),
                (names, "", []), ([], "create", []), ([], "inspect", []), (names, "inspect", []), (names, "openssl", []), ([], "openssl", []),
                ([], "inspect-late", []), ([], "create-late", []),
            ):
                with self.subTest(existing=existing, failing=failing), tempfile.TemporaryDirectory() as tmp:
                    volumes = Path(tmp) / "volumes"
                    volumes.mkdir()
                    for name in existing:
                        (volumes / name).write_text("", encoding="utf-8")
                    # Nachgestellt: create lässt ein vorhandenes Volume samt Kennung unverändert, inspect gibt die Kennung aus.
                    (Path(tmp) / "docker").write_text(f"""#!/bin/sh
[ "$2" != "{failing}" ] || exit 1
for last; do :; done
case "$2" in
  create) [ -e "{volumes}/$last" ] || printf '%s' "${{4#*=}}" > "{volumes}/$last"; echo "$last"; [ "{failing}" != create-late ] || exit 1;;
  inspect) cat "{volumes}/$last"; [ "{failing}" != inspect-late ] || exit 1;;
esac
""", encoding="utf-8")
                    (Path(tmp) / "openssl").write_text("#!/bin/sh\n" + ("exit 1\n" if failing == "openssl" else "echo abc123\n"), encoding="utf-8")
                    for name in ("docker", "openssl"):
                        (Path(tmp) / name).chmod(0o755)
                    run = subprocess.run(["sh", "-c", block], env={"PATH": f"{tmp}:{os.environ['PATH']}"}, capture_output=True, text=True)
                    self.assertEqual([line.removeprefix("OK: ") for line in run.stdout.splitlines() if line.startswith("OK")], new)
                    stopped = [] if failing == "openssl" else [name for name in names if name not in new]
                    self.assertEqual([line.removeprefix("STOP: ") for line in run.stdout.splitlines() if line.startswith("STOP")], stopped)
                    for name in existing:
                        self.assertEqual((volumes / name).read_text(encoding="utf-8"), "")

    def _run_guide(self, text, marker, folder, *, fail=""):
        """Führt den Befehlsblock mit `marker` mit einem nachgestellten docker aus und liefert dessen Aufrufe."""
        (block,) = [found for found in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) if marker in found]
        work = folder / "kikokon"
        work.mkdir(exist_ok=True)
        docker = folder / "docker"
        docker.write_text("""#!/bin/sh
echo "$1" >> "$LOG"
[ "$1" != "$FAIL" ] || exit 1
case "$1 $2" in "cp -") cat > "$COPIED";; "cp "*) tar -cf - -C "$SOURCE" data;; esac
""", encoding="utf-8")
        docker.chmod(0o755)
        log = folder / "log"
        log.write_text("", encoding="utf-8")
        env = {"PATH": f"{folder}:{os.environ['PATH']}", "LOG": str(log), "FAIL": fail, "SOURCE": str(folder / "quelle"), "COPIED": str(folder / "neu.tar")}
        subprocess.run(["sh", "-c", block], cwd=work, env=env, capture_output=True)
        return log.read_text(encoding="utf-8").split()

    @unittest.skipIf(os.name == "nt", "braucht sh und Unix-Rechte")
    def test_backup_counts_only_with_a_database_and_the_backend_always_starts_again(self):
        for text, name in ((self.de, "kikokon-sicherung-"), (self.en, "kikokon-backup-")):
            # Mit Sekunden: Die Sicherung direkt vor dem Zurückspielen darf die gewünschte nicht überschreiben.
            self.assertIn(f"=../{name}$(date +%F-%H%M%S).tar\n", text)
            for fail, database in (("", True), ("", False), ("cp", True), ("stop", True)):
                with self.subTest(name=name, fail=fail, database=database), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    (folder / "quelle" / "data").mkdir(parents=True)
                    if database:
                        (folder / "quelle" / "data" / "db.sqlite3").write_text("x", encoding="utf-8")
                    calls = self._run_guide(text, "docker cp kikokon-backend:/app/data -", folder, fail=fail)
                    self.assertEqual(calls[-1], "start")
                    self.assertEqual(len(list(folder.glob(f"{name}*.tar"))), int(database and not fail))

    @unittest.skipIf(os.name == "nt", "braucht sh und Unix-Rechte")
    def test_restore_deletes_nothing_without_a_usable_backup_and_never_starts_half_restored(self):
        for text, variable in ((self.de, "DATEI"), (self.en, "FILE")):
            for content, fail, expected in (
                (None, "", []), ("leer", "", []), ("gut", "stop", ["stop"]), ("gut", "run", ["stop", "run"]), ("gut", "cp", ["stop", "run", "cp"]),
                ("gut", "", ["stop", "run", "cp"]),
            ):
                with self.subTest(variable=variable, content=content, fail=fail), tempfile.TemporaryDirectory() as tmp:
                    folder = Path(tmp)
                    (folder / "data").mkdir()
                    (folder / "data" / ("db.sqlite3" if content == "gut" else "leer")).write_text("x", encoding="utf-8")
                    if content:
                        subprocess.run(["tar", "-cf", "sicherung.tar", "data"], cwd=folder, check=True)
                    fixed = re.sub(rf"(?m)^{variable}=\.\./\S*DATUM\S*$|^{variable}=\.\./\S*DATE\S*$", f"{variable}=../sicherung.tar", text)
                    self.assertNotEqual(fixed, text)
                    self.assertEqual(self._run_guide(fixed, "-mindepth 1 -delete", folder, fail=fail), expected)

    def test_way_back_keeps_the_old_template_and_restores_before_the_old_version_starts(self):
        for text, old in ((self.de, "vorher"), (self.en, "previous")):
            update, back = re.search(r"^## 6\..*?^## 7\.", text, re.DOTALL | re.MULTILINE)[0].split("**Zurück" if old == "vorher" else "**Back")
            self.assertLess(update.index(f"cp docker-compose.portainer.yml ../kikokon-stack-{old}.yml"), update.index("git pull"))
            self.assertIn(f"kikokon-stack-{old}.yml", back)
            self.assertLess(back.index("docker stop kikokon-backend"), back.index(f"kikokon-stack-{old}.yml"))


class WorkerGuideTests(SimpleTestCase):
    """Die Anleitung passt zur Compose-Vorlage: Sonst lässt sich der Worker nicht anbinden."""

    def test_compose_passes_the_documented_worker_values_to_the_backend(self):
        compose = yaml.safe_load((REPO_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))
        guide = (REPO_ROOT / "docs" / "installation" / "worker.md").read_text(encoding="utf-8")
        template = (REPO_ROOT / "deploy" / "compose.env.example").read_text(encoding="utf-8")
        for variable in ("WORKER_HOST", "WORKER_TOKEN"):
            with self.subTest(variable=variable):
                self.assertIn(f"{variable}=${{{variable}:-}}", compose["services"]["backend"]["environment"])
                self.assertIn(f"\n{variable}=", guide)
                self.assertIn(f"\n{variable}=", template)

    def test_worker_settings_in_the_guide_exist(self):
        guide = (REPO_ROOT / "docs" / "installation" / "worker.md").read_text(encoding="utf-8")
        readme = (REPO_ROOT / "worker" / "README.md").read_text(encoding="utf-8")
        for name in set(re.findall(r"KIKOKON_WORKER_(\w+)", guide)):
            with self.subTest(name=name):
                self.assertIn(f"`{name}`", readme)
