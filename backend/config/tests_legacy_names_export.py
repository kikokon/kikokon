"""TW-501: Interne Altnamen threadweaver, antigravity und imac im Exportbaum.

Der Test prüft den Baum, der öffentlich exportiert wird (ohne die Pfade aus
``scripts/public-exclude.txt``), außerhalb von Tests und Migrationen. Erlaubt sind nur
die unten aufgeführten, dokumentierten Ausnahmen:

- Rückfälle aus TW-493 (alte Worker-Umgebungsvariablen, Profil-IDs, Unit- und Skriptnamen auf
  dem Worker-Host) bis zum Ende der Übergangsphase; die TW-491-Rückfälle sind seit TW-505 entfernt,
- dauerhafte Ausnahmen aus TW-491 (Volumes, Stack-Name, Labels, Worktree-Ordner),
- Bestandsdaten, die sich nicht umbenennen lassen (z. B. Schlüsselableitung der Secret-Box),
- Fremdmarken (Google Antigravity CLI, Mention ``@antigravity``, Apple iMac als Gerätename).

Läuft im privaten Repository und im Exportbaum (dort ohne Git und ohne Ausschlussliste).
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path

from django.test import SimpleTestCase, TestCase

REPO_ROOT = Path(__file__).resolve().parents[2]
EXCLUDE_FILE = REPO_ROOT / "scripts" / "public-exclude.txt"

LEGACY_NAME = re.compile(r"threadweaver|antigravity|imac|ai[-_]?taskmanager", re.IGNORECASE)

# Nur ohne Git (Exportbaum): lokale Artefakte wie Abhängigkeiten, Builds, Daten und Logs überspringen.
SKIP_DIRS = {
    ".git", "node_modules", "dist", "build", "__pycache__", "venv", ".venv", "coverage",
    "data", "media", "staticfiles", "htmlcov", ".pytest_cache",
}

# Ausnahmen, die überall gelten: genau benannte Bestandsdaten, Rückfälle und Fremdmarken.
# TW-505: Die TW-491-Übergänge (THREADWEAVER_*-Variablen, X-ThreadWeaver-Header, Local-Storage-Präfix,
# Worker-Pfade, alter Installer, Seed- und Skill-Alias, Image-Name ai-taskmanager) sind entfernt und
# dürfen nicht zurückkommen. Übrig bleiben nur die dauerhaften Ausnahmen.
GLOBAL_ALLOWED: tuple[tuple[str, str], ...] = (
    # Dauerhafte Ausnahmen aus TW-491 (docs/TW-491_TECHNISCHE_BEZEICHNER.md Abschnitt 3)
    (r"\.threadweaver-worktrees\b", "TW-505: Worktree-Ordner mit laufenden Task-Worktrees, wird nicht verschoben"),
    (r"\.threadweaver\b(?!-)", "Bestandsdaten: Repo-Metadaten-Ordner älterer Anwendungs-Repos (nur lesend)"),
    (r"/(?:opt|etc)/threadweaver\b", "Bestandsdaten: bestehende Pi-Diagnose-Installation (Schritt D optional)"),
    (r"\bthreadweaver-(?:data(?:-pvc)?|docs|pi(?:_default)?)\b", "TW-491: Volumes, PVC, Stack-Name und Stack-Netz bleiben dauerhaft"),
    (r"\bio\.threadweaver\.digest-[a-z-]*", "TW-491: Container-Labels des Digest-Dienstes bleiben dauerhaft"),
    (r"\bthreadweaver-concept-plan\b", "Bestandsdaten: Konzept-Exportdateien älterer Versionen bleiben importierbar"),
    (r"\bantigravity-dev-insecure-key[\w-]*", "TW-491: alter Dev-Schlüssel bleibt als unsicher erkannt"),
    # TW-493-Übergang (entfernen ab 2027-06-30)
    (r"\bIMAC_(?:WORKER_[A-Z_*]*|\b)", "TW-493: alte Worker-Umgebungsvariablen als Rückfall"),
    (r"\bimac-(?:claude|agy|gemini|codex)\b", "TW-493: alte Standard-Profil-IDs (Alias)"),
    (r"\bimac-\*", "TW-493: alte Standard-Profil-IDs (Alias)"),
    (r"\bimac_(?:worker_host|idle_threshold_minutes)\b", "TW-493: Datenbankspalten und alte API-Feldnamen"),
    (r"\bimac_worker_[a-z_]+(?:\.py)?\b", "TW-493: Worker-Skripte behalten den Namen bis zur Host-Umstellung"),
    (r"\bimac-(?:worker[\w.-]*|autosuspend[\w.*-]*|preview-stage\.sh|trigger-suspend\.sh|\*\.sh|host)", "TW-493: Units, Skripte und Runner-Label auf dem Worker-Host"),
    (r"\bimac-(?:sandbox-worker|teststage)\b", "TW-493: bestehende Startdaten-Stages"),
    (r"/run/imac_idle_minutes|/tmp/imac_idle_counter", "TW-493: Zustandsdateien auf dem Worker-Host"),
    # Fremdmarken (Google)
    (r"\bGoogle Antigravity(?: CLI| IDE)?\b", "Fremdmarke: Produktname der Google Antigravity CLI"),
    (r"@antigravity\b", "Fremdmarke: Mention der Google Antigravity CLI in Kommentaren"),
    (r"\bANTIGRAVITY_(?:LS_ADDRESS|CSRF_TOKEN)\b", "Fremdmarke: Variablen der Google Antigravity CLI"),
    (r"\.gemini/antigravity-cli\b|\bantigravity-cli-daemon\b", "Fremdmarke: Pfade/Dienste der Google Antigravity CLI"),
)

# Ausnahmen, die nur in einzelnen Dateien gelten (Glob relativ zum Repo).
FILE_ALLOWED: tuple[tuple[str, str, str], ...] = (
    ("docs/brand/README.md", r"ThreadWeaver Studio", "Herkunft des Brandkits"),
    ("TRADEMARKS.md", r"\bAntigravity\b", "Fremdmarke Google Antigravity"),
    ("backend/config/legacy_names.py", r"``imac-``", "TW-493: Doku der alten Profil-IDs"),
    ("backend/apps/collaboration/services.py", r"[\"']antigravity[\"']", "Fremdmarke: Mention-Alias der Google Antigravity CLI"),
    ("frontend/src/components/CommentStream.tsx", r"'antigravity'", "Fremdmarke: Mention-Alias der Google Antigravity CLI"),
    ("backend/config/cli_adapters.py", r"[\"']antigravity[\"']", "Fremdmarke: Mention- und Adapter-Alias der Google Antigravity CLI"),
    ("backend/apps/ai_assistant/task_comments.py", r"ThreadWeaver Guard", "Bestandsdaten: Autor alter Systemkommentare"),
    ("backend/apps/projects/secret_box.py", r"threadweaver/secret-box/(?:enc|mac)/v1", "Bestandsdaten: Schlüsselableitung gespeicherter Secrets"),
    ("deploy/digest-service/prod_runtime.py", r"threadweaver-\{name\}|ThreadWeaver Backend", "Bestandsdaten: Container-/Health-Namen älterer Prod-Stände"),
    ("backend/config/legacy_names.py", r"HISTORIC_IMAGE_NAME_PREFIX = \"ai-taskmanager\"|HISTORIC_REPO_META_DIR = \"\.threadweaver\"",
     "Bestandsdaten: historische Image-Tags (Rollback vor DRAFT-31) und Repo-Metadaten"),
    ("backend/apps/servicedesk/router.py", r"LEGACY_ANALYSIS_MARKER = \"Antigravity CLI", "Bestandsdaten: Marker laufender Analysen aus der Zeit vor TW-492"),
    ("backend/apps/projects/inventory_import.py", r"\"imac\"", "Fremdmarke: Apple-Gerätename in fremden Inventarlisten"),
    ("docs/installation/raspberry-pi-portainer.md", r"\bkikokon_threadweaver-(?:data|docs)\b",
     "TW-491: Volumes bleiben dauerhaft, hier mit dem Stack-Namen, den Docker voranstellt"),
    ("docs/installation/raspberry-pi-portainer.en.md", r"\bkikokon_threadweaver-(?:data|docs)\b",
     "TW-491: Volumes bleiben dauerhaft, hier mit dem Stack-Namen, den Docker voranstellt"),
)


def _is_test_or_migration(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    if "migrations" in parts[:-1] or any(p in {"tests", "__tests__", "test"} for p in parts[:-1]):
        return True
    if name.endswith(".py") and (name.startswith(("test_", "tests_")) or name in {"tests.py", "test.py"} or name.endswith("_test.py")):
        return True
    return bool(re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", name))


def _excluded_entries() -> list[str]:
    if not EXCLUDE_FILE.is_file():
        return []
    entries = []
    for line in EXCLUDE_FILE.read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if entry and not entry.startswith("#"):
            entries.append(entry.rstrip("/"))
    return entries


def _candidate_files() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
            check=True, capture_output=True, timeout=60,
        ).stdout.decode("utf-8")
        files = [f for f in out.split("\0") if f]
    except (OSError, subprocess.SubprocessError):
        files = []
        for path in REPO_ROOT.rglob("*"):
            rel = path.relative_to(REPO_ROOT)
            if any(part in SKIP_DIRS for part in rel.parts) or path.suffix == ".log" or not path.is_file():
                continue
            files.append(rel.as_posix())
    excluded = _excluded_entries()
    return sorted(
        f for f in files
        if not any(f == e or f.startswith(e + "/") for e in excluded)
        and not _is_test_or_migration(f)
    )


def _allowed_patterns(rel: str) -> list[re.Pattern[str]]:
    patterns = [p for p, _ in GLOBAL_ALLOWED]
    patterns += [p for glob, p, _ in FILE_ALLOWED if fnmatch.fnmatch(rel, glob)]
    return [re.compile(p) for p in patterns]


def find_legacy_names() -> list[str]:
    """Liefert ``pfad:zeile: text`` für jede nicht dokumentierte Verwendung eines Altnamens."""
    hits: list[str] = []
    for rel in _candidate_files():
        allowed = _allowed_patterns(rel)
        # Dateinamen (z. B. docs/roadmap-threadweaver-2.0.md) zählen genauso wie Inhalte.
        remaining = rel
        for pattern in allowed:
            remaining = pattern.sub("", remaining)
        if LEGACY_NAME.search(remaining):
            hits.append(f"{rel}: Dateiname")
        path = REPO_ROOT / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        if not LEGACY_NAME.search(text):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if not LEGACY_NAME.search(line):
                continue
            rest = line
            for pattern in allowed:
                rest = pattern.sub("", rest)
            if LEGACY_NAME.search(rest):
                hits.append(f"{rel}:{number}: {line.strip()[:160]}")
    return hits


class LegacyNamesExportTreeTests(SimpleTestCase):
    def test_no_undocumented_legacy_names_outside_tests_and_migrations(self):
        hits = find_legacy_names()
        self.assertEqual(hits, [], "Undokumentierte Altnamen (TW-501):\n" + "\n".join(hits))

    def test_scan_detects_new_internal_use(self):
        allowed = _allowed_patterns("backend/apps/beispiel.py")
        for line in ("def threadweaver_helper():", "imac_host = 1", "# Antigravity Task Manager"):
            rest = line
            for pattern in allowed:
                rest = pattern.sub("", rest)
            self.assertRegex(rest, LEGACY_NAME, line)

    def test_portainer_guide_may_only_name_the_two_existing_volumes(self):
        def rest(rel: str, line: str) -> str:
            for pattern in _allowed_patterns(rel):
                line = pattern.sub("", line)
            return line

        volumes = "docker volume rm kikokon_threadweaver-data kikokon_threadweaver-docs"
        for guide in ("docs/installation/raspberry-pi-portainer.md", "docs/installation/raspberry-pi-portainer.en.md"):
            self.assertNotRegex(rest(guide, volumes), LEGACY_NAME)
            for line in ("kikokon_threadweaver-cache", "kikokon_threadweaver_data", "ThreadWeaver"):
                self.assertRegex(rest(guide, line), LEGACY_NAME, line)
        self.assertRegex(rest("docs/installation.md", volumes), LEGACY_NAME)

    def test_documented_fallbacks_are_allowed(self):
        allowed = _allowed_patterns("backend/apps/beispiel.py")
        for line in (
            '"imac-claude": "worker-claude",',
            "- threadweaver-data:/app/data",
            "label: 'Google Antigravity CLI'",
        ):
            rest = line
            for pattern in allowed:
                rest = pattern.sub("", rest)
            self.assertNotRegex(rest, LEGACY_NAME, line)

    def test_removed_tw491_fallbacks_are_no_longer_allowed(self):
        """TW-505: Die entfernten Übergänge gelten wieder als undokumentierte Altnamen."""
        allowed = _allowed_patterns("backend/apps/beispiel.py")
        for line in (
            'os.getenv("THREADWEAVER_PROFILE")',
            "Header X-ThreadWeaver-User",
            "localStorage.getItem('threadweaver_current_user')",
            "/usr/local/sbin/threadweaver-install-worker",
            "~/.config/threadweaver/worker-token",
            "manage.py seed_threadweaver_self",
            "skill threadweaver-help",
            "registry/ns/ai-taskmanager-backend:staging",
        ):
            rest = line
            for pattern in allowed:
                rest = pattern.sub("", rest)
            self.assertRegex(rest, LEGACY_NAME, line)

    def test_tests_and_migrations_are_out_of_scope(self):
        for rel in (
            "backend/apps/projects/migrations/0062_remove_antigravity_product_name.py",
            "backend/apps/tasks/tests_stage3_merge_order.py",
            "backend/apps/projects/tests.py",
            "frontend/src/utils/legacyNames.test.ts",
        ):
            self.assertTrue(_is_test_or_migration(rel), rel)
        self.assertFalse(_is_test_or_migration("backend/apps/ai_assistant/worker_service.py"))


class StoredLegacyNamesStillWorkTests(TestCase):
    """TW-501: Gespeicherte Profil-IDs und Einstellungswerte aus der Zeit vor TW-493 bleiben gültig."""

    def setUp(self):
        from apps.system_settings.models import SystemSettings

        cfg = SystemSettings.get_solo()
        cfg.ai_worker_profiles = [
            {"id": "imac-claude", "name": "Claude Code CLI", "kind": "CLI", "target": "Worker",
             "adapter": "claude", "enabled": True, "purposes": ["IMPLEMENTATION", "CUSTOM"]},
            {"id": "imac-agy", "name": "Google Antigravity CLI", "kind": "CLI", "target": "Worker",
             "adapter": "agy", "enabled": True, "purposes": ["ANALYSIS"]},
        ]
        cfg.ai_worker_routes = {"IMPLEMENTATION": "imac-claude", "ANALYSIS": "imac-agy"}
        cfg.save()

    def test_stored_legacy_profile_ids_resolve_with_old_and_new_id(self):
        from apps.ai_assistant.worker_service import WorkerService

        service = WorkerService()
        for requested in ("imac-claude", "worker-claude", "default"):
            profile, adapter, error = service.resolve_cli_profile(requested, "IMPLEMENTATION")
            self.assertIsNone(error, requested)
            self.assertEqual((profile["id"], adapter), ("imac-claude", "claude"), requested)
        profile, adapter, error = service.resolve_cli_profile("default", "ANALYSIS")
        self.assertEqual((profile["id"], adapter, error), ("imac-agy", "agy", None))

    def test_settings_input_accepts_old_field_names(self):
        from apps.system_settings.schemas import SystemSettingsIn

        data = SystemSettingsIn.model_validate(
            {"imac_worker_host": "worker.example.org", "imac_idle_threshold_minutes": 20}
        )
        self.assertEqual(data.worker_host, "worker.example.org")
        self.assertEqual(data.worker_idle_threshold_minutes, 20)
