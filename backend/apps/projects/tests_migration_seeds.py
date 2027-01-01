"""Tests für TW-427: Startdaten aus Migrationen lösen und neutrales `seed_demo`."""
from __future__ import annotations

import io
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from apps.compliance.models import DataProcessingRecord, SecurityAlert
from apps.projects.models import (
    Application,
    DesignGuide,
    ImplementationTemplate,
    Project,
    ProjectApplication,
    ProjectStage,
    ProjectThread,
)
from apps.servicedesk.models import ServiceDeskTicket
from apps.system_settings.models import RoleProfile, SystemSettings
from apps.tasks.models import Task
from config.private_markers import find_private

# Landes-, Personen- und Heimnetz-Begriffe kommen zusätzlich aus config.private_markers (TW-439).
MIGRATION_SEED_FORBIDDEN_MARKERS: tuple[str, ...] = (
    "landesdesign",
    "192.168.",
    "raspberrypi",
    "raspberry-pi",
    "home-lab",
    "homelab",
    "antigravity",
    "id austria",
)

FORBIDDEN_MARKERS: tuple[str, ...] = MIGRATION_SEED_FORBIDDEN_MARKERS + ("imac",)


def _assert_no_forbidden_markers(
    test_case: TestCase | TransactionTestCase,
    values: list[str],
    context: str,
    markers: tuple[str, ...] = FORBIDDEN_MARKERS,
) -> None:
    combined = "\n".join(str(v or "") for v in values).lower()
    for marker in markers:
        test_case.assertNotIn(
            marker,
            combined,
            f"Verbotener Landes-/Heimnetz-Begriff {marker!r} gefunden in {context}.",
        )
    test_case.assertEqual(find_private(combined), [], f"Privater Bezug gefunden in {context}.")


@contextmanager
def _isolated_sqlite_db():
    """Lenkt die Default-Verbindung temporär auf eine frische SQLite-Datei um.

    Die bisherige Verbindung bleibt dabei offen: Die Testdatenbank liegt im Speicher und verschwindet
    mit ihrer letzten Verbindung. Spätere Tests im selben Prozess fänden sonst keine Tabellen mehr.
    """
    original_name = connection.settings_dict["NAME"]
    original_connection, connection.connection = connection.connection, None
    try:
        with tempfile.TemporaryDirectory(prefix="tw-427-mig-") as tmpdir:
            db_path = str(Path(tmpdir) / "test_migrations.sqlite3")
            connection.settings_dict["NAME"] = db_path
            try:
                yield db_path
            finally:
                connection.close()
    finally:
        connection.settings_dict["NAME"] = original_name
        connection.connection = original_connection


class FreshMigrationNeutralityTests(TestCase):
    def test_fresh_migrated_test_database_contains_no_seeded_content(self):
        self.assertEqual(Project.objects.count(), 0)
        self.assertEqual(ProjectStage.objects.count(), 0)
        self.assertEqual(Application.objects.count(), 0)
        self.assertEqual(DesignGuide.objects.count(), 0)
        self.assertEqual(ImplementationTemplate.objects.count(), 0)
        self.assertEqual(ProjectThread.objects.count(), 0)
        self.assertEqual(Task.objects.count(), 0)
        self.assertEqual(ServiceDeskTicket.objects.count(), 0)
        self.assertEqual(DataProcessingRecord.objects.count(), 0)
        self.assertEqual(SecurityAlert.objects.count(), 0)

    def test_seed_migration_files_contain_no_region_or_homelab_content(self):
        migrations_dir = Path(__file__).resolve().parent / "migrations"
        for filename in ("0002_seed_antigravity.py", "0050_design_guides_and_templates.py"):
            content = (migrations_dir / filename).read_text(encoding="utf-8")
            _assert_no_forbidden_markers(
                self,
                [content],
                f"Migration {filename}",
                markers=MIGRATION_SEED_FORBIDDEN_MARKERS,
            )


class MigrationExecutionTests(TransactionTestCase):
    def test_fresh_database_after_migrate_has_no_region_or_homelab_content(self):
        with _isolated_sqlite_db():
            call_command("migrate", verbosity=0, interactive=False)

            self.assertEqual(Project.objects.count(), 0)
            self.assertEqual(ProjectStage.objects.count(), 0)
            self.assertEqual(Application.objects.count(), 0)
            self.assertEqual(DesignGuide.objects.count(), 0)
            self.assertEqual(ImplementationTemplate.objects.count(), 0)
            self.assertEqual(ProjectThread.objects.count(), 0)
            self.assertEqual(Task.objects.count(), 0)
            self.assertEqual(ServiceDeskTicket.objects.count(), 0)
            self.assertEqual(DataProcessingRecord.objects.count(), 0)
            self.assertEqual(SecurityAlert.objects.count(), 0)

            system_values: list[str] = []
            for rp in RoleProfile.objects.all():
                system_values.extend([rp.key, rp.label, rp.start_route, str(rp.extra_nav)])
            for cfg in SystemSettings.objects.all():
                system_values.extend([cfg.app_name, cfg.worker_host, cfg.concept_inventory_git_url])
            _assert_no_forbidden_markers(self, system_values, "frisch migrierte Systemtabellen")

    def test_existing_database_before_0002_keeps_its_data_on_migrate(self):
        with _isolated_sqlite_db():
            executor = MigrationExecutor(connection)
            target_before = [("projects", "0001_initial")]
            executor.migrate(target_before)

            old_apps = executor.loader.project_state(target_before).apps
            OldProject = old_apps.get_model("projects", "Project")
            OldStage = old_apps.get_model("projects", "ProjectStage")

            existing_id = uuid.uuid4()
            existing_project = OldProject.objects.create(
                id=existing_id,
                name="Bestandsprojekt Alt",
                description="Bestehende Daten vor Migration 0002",
                git_url="https://git.example.org/org/bestand.git",
                status="ACTIVE",
                is_self=False,
            )
            OldStage.objects.create(
                project=existing_project,
                name="bestand-prod",
                stage_type="production",
                target_url="https://bestand.example.org",
                order=1,
            )

            call_command("migrate", verbosity=0, interactive=False)

            self.assertEqual(Project.objects.count(), 1)
            preserved = Project.objects.get(id=existing_id)
            self.assertEqual(preserved.name, "Bestandsprojekt Alt")
            self.assertEqual(preserved.description, "Bestehende Daten vor Migration 0002")
            self.assertEqual(ProjectStage.objects.filter(project=preserved, name="bestand-prod").count(), 1)
            self.assertEqual(DesignGuide.objects.count(), 0)
            self.assertEqual(ImplementationTemplate.objects.count(), 0)

    def test_existing_database_before_0050_keeps_its_data_on_migrate(self):
        with _isolated_sqlite_db():
            executor = MigrationExecutor(connection)
            target_before = [("projects", "0049_dummy_configuration")]
            executor.migrate(target_before)

            old_apps = executor.loader.project_state(target_before).apps
            OldProject = old_apps.get_model("projects", "Project")
            OldApplication = old_apps.get_model("projects", "Application")
            OldProjectApplication = old_apps.get_model("projects", "ProjectApplication")
            OldStage = old_apps.get_model("projects", "ProjectStage")

            existing_project = OldProject.objects.create(
                name="Bestandsprojekt vor 0050",
                description="Bleibt bei Upgrade auf 0050 unverändert",
                git_url="https://git.example.org/org/bestand-0049.git",
                status="ACTIVE",
            )
            existing_app = OldApplication.objects.create(
                name="Bestands-App vor 0050",
                git_url="https://git.example.org/org/bestand-0049.git",
            )
            OldProjectApplication.objects.create(
                project=existing_project,
                application=existing_app,
                is_primary=True,
            )
            OldStage.objects.create(
                project=existing_project,
                application=existing_app,
                name="prod",
                stage_type="production",
                target_url="https://bestand-0049.example.org",
            )

            call_command("migrate", verbosity=0, interactive=False)

            self.assertEqual(Project.objects.count(), 1)
            self.assertEqual(Project.objects.get(id=existing_project.id).name, "Bestandsprojekt vor 0050")
            self.assertEqual(Application.objects.count(), 1)
            self.assertEqual(Application.objects.get(id=existing_app.id).name, "Bestands-App vor 0050")
            self.assertEqual(ProjectStage.objects.filter(project_id=existing_project.id, name="prod").count(), 1)
            self.assertEqual(DesignGuide.objects.count(), 0)
            self.assertEqual(ImplementationTemplate.objects.count(), 0)

    def test_existing_database_with_legacy_seeded_records_stays_untouched_on_migrate(self):
        with _isolated_sqlite_db():
            call_command("migrate", verbosity=0, interactive=False)

            legacy_project = Project.objects.create(
                id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
                name="Bestehendes Systemprojekt",
                description="Bereits auf bestehender Instanz vorhanden",
                is_self=True,
            )
            legacy_guide = DesignGuide.objects.create(
                name="Bestehender Design Guide",
                description="Aus früherem Migrationsstand erhalten",
                penpot_ref="https://design.example.org/existing",
            )
            legacy_template = ImplementationTemplate.objects.create(
                name="Bestehende Umsetzungsvorlage",
                design_guide=legacy_guide,
                status=ImplementationTemplate.Status.APPROVED,
            )

            call_command("migrate", verbosity=0, interactive=False)

            self.assertTrue(Project.objects.filter(id=legacy_project.id, name="Bestehendes Systemprojekt").exists())
            self.assertTrue(DesignGuide.objects.filter(id=legacy_guide.id, name="Bestehender Design Guide").exists())
            self.assertTrue(
                ImplementationTemplate.objects.filter(
                    id=legacy_template.id,
                    name="Bestehende Umsetzungsvorlage",
                ).exists()
            )


class SeedDemoCommandTests(TestCase):
    def test_seed_demo_creates_neutral_example_project(self):
        out = io.StringIO()
        call_command("seed_demo", stdout=out)

        self.assertEqual(Project.objects.count(), 1)
        project = Project.objects.first()
        self.assertIsNotNone(project)
        self.assertFalse(project.is_self)
        self.assertEqual(project.status, "ACTIVE")
        self.assertIn("example.org", project.git_url)

        primary_app = project.primary_application
        self.assertIsNotNone(primary_app)
        self.assertTrue(
            ProjectApplication.objects.filter(project=project, application=primary_app, is_primary=True).exists()
        )

        stages = list(ProjectStage.objects.filter(project=project).order_by("order"))
        self.assertGreaterEqual(len(stages), 2)
        for stage in stages:
            self.assertIn("example.org", stage.target_url)
            self.assertIn("example.org", stage.docker_image)

        threads = list(ProjectThread.objects.filter(project=project))
        self.assertGreaterEqual(len(threads), 1)
        tasks = list(Task.objects.filter(project=project))
        self.assertGreaterEqual(len(tasks), 2)

        all_texts: list[str] = [
            out.getvalue(),
            project.name,
            project.description,
            project.git_url,
            project.target_objective,
            project.architectural_rules,
            primary_app.name,
            primary_app.description,
            primary_app.git_url,
        ]
        for stage in stages:
            all_texts.extend([stage.name, stage.target_url, stage.docker_image])
        for thread in threads:
            all_texts.extend([thread.title, thread.description, thread.objective, thread.arch_approved_by, thread.peer_reviewed_by])
        for task in tasks:
            all_texts.extend([task.title, task.description])
        for guide in DesignGuide.objects.all():
            all_texts.extend([guide.name, guide.description, guide.penpot_ref])
        for tpl in ImplementationTemplate.objects.all():
            all_texts.extend([tpl.name, tpl.description, tpl.git_url, tpl.repo_path, tpl.template_path])

        _assert_no_forbidden_markers(self, all_texts, "seed_demo Ausgabe und Datensätze")

    def test_seed_demo_is_idempotent(self):
        call_command("seed_demo", stdout=io.StringIO())
        snapshot_first = (
            Project.objects.count(),
            Application.objects.count(),
            ProjectStage.objects.count(),
            ProjectThread.objects.count(),
            Task.objects.count(),
            DesignGuide.objects.count(),
        )

        call_command("seed_demo", stdout=io.StringIO())
        snapshot_second = (
            Project.objects.count(),
            Application.objects.count(),
            ProjectStage.objects.count(),
            ProjectThread.objects.count(),
            Task.objects.count(),
            DesignGuide.objects.count(),
        )

        self.assertEqual(snapshot_first, snapshot_second)


class IsolatedDatabaseTests(TransactionTestCase):
    def test_isolated_database_keeps_the_test_database(self):
        Project.objects.create(name="bleibt", repo_path="/repos/bleibt")
        with _isolated_sqlite_db():
            self.assertNotIn("projects_project", connection.introspection.table_names())
        self.assertTrue(Project.objects.filter(name="bleibt").exists())
