from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase

from apps.collaboration.models import Comment
from apps.projects.models import Project
from apps.projects.models_applications import Application, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task


class KikokonBrandingMigrationTests(TestCase):
    def test_self_project_names_change_without_rewriting_history_or_references(self):
        own = Project.objects.create(name="AI Task Manager (Dieses System)", is_self=True, repo_path="/repos/ai-taskmanager")
        app = Application.objects.create(name="Thread Weaver", repo_path=own.repo_path)
        link = ProjectApplication.objects.create(project=own, application=app, is_primary=True)
        other = Project.objects.create(name="ThreadWeaver Kundenprojekt")
        unrelated = Application.objects.create(name="AI-Taskmanager")
        occupied = Application.objects.create(name="KIKokon")
        task = Task.objects.create(project=own, application=app, title="ThreadWeaver Altdaten")
        comment = Comment.objects.create(task=task, author_name="ThreadWeaver Guard", content="Historischer Hinweis")

        migration = import_module("apps.projects.migrations.0061_kikokon_display_names")
        own.description = migration.OLD_SEED_PREFIX + "Ticketsystem" + migration.OLD_SEED_SUFFIX
        own.architectural_rules = migration.OLD_SEED_RULES
        own.save(update_fields=["description", "architectural_rules"])
        app.description = "Bearbeitete Beschreibung mit ThreadWeaver"
        app.save(update_fields=["description"])
        editor = SimpleNamespace(connection=connection)
        migration.update_display_names(apps, editor)
        migration.update_display_names(apps, editor)  # safe on retry

        for obj in (own, app, link, other, unrelated, occupied, task, comment):
            obj.refresh_from_db()
        self.assertEqual(own.name, "KIKokon (Dieses System)")
        self.assertEqual(app.name, "KIKokon (2)")
        self.assertIn("KIKokon selbst", own.description)
        self.assertIn("KIKokon-Design-Token", own.architectural_rules)
        self.assertEqual(app.description, "Bearbeitete Beschreibung mit ThreadWeaver")
        self.assertEqual(link.application_id, app.pk)
        self.assertEqual(task.application_id, app.pk)
        self.assertEqual(own.repo_path, "/repos/ai-taskmanager")
        self.assertEqual(other.name, "ThreadWeaver Kundenprojekt")
        self.assertEqual(unrelated.name, "AI-Taskmanager")
        self.assertEqual(occupied.name, "KIKokon")
        self.assertEqual(task.title, "ThreadWeaver Altdaten")
        self.assertEqual(comment.author_name, "ThreadWeaver Guard")

    def test_old_defaults_are_migrated_and_custom_values_preserved(self):
        migrate = import_module("apps.system_settings.migrations.0047_kikokon_branding").update_brand_defaults
        settings = SystemSettings.get_solo()
        settings.brand_product_name = "ai_taskmanager"
        settings.brand_primary_color = "#6142C4"
        settings.brand_accent_color = "#FFCC00"
        settings.brand_logo_data_url = "data:image/png;base64,AAAA"
        settings.save()
        migrate(apps, SimpleNamespace(connection=connection))
        settings.refresh_from_db()
        self.assertEqual(settings.brand_product_name, "KIKokon")
        self.assertEqual(settings.brand_primary_color, "#603FC2")
        self.assertEqual(settings.brand_accent_color, "#FFCC00")
        self.assertEqual(settings.brand_logo_data_url, "data:image/png;base64,AAAA")
        settings.brand_product_name = "Mein Cockpit"
        settings.brand_primary_color = "#0A5C36"
        settings.save()
        migrate(apps, SimpleNamespace(connection=connection))
        settings.refresh_from_db()
        self.assertEqual(settings.brand_product_name, "Mein Cockpit")
        self.assertEqual(settings.brand_primary_color, "#0A5C36")



class RemoveAntigravityProductNameTests(TestCase):
    """TW-492: Antigravity als eigener Produktname verschwindet, die Google Antigravity CLI bleibt."""

    def _run(self):
        migration = import_module("apps.projects.migrations.0062_remove_antigravity_product_name")
        editor = SimpleNamespace(connection=connection)
        migration.remove_antigravity_product_name(apps, editor)
        migration.remove_antigravity_product_name(apps, editor)  # wiederholbar

    def test_self_project_and_threads_renamed_cli_mentions_kept(self):
        from apps.projects.models import ProjectThread

        own = Project.objects.create(
            name="KIKokon", is_self=True,
            description="ThreadWeaver (Antigravity Task & Code Manager): PO-Plattform mit agy/claude.",
        )
        other = Project.objects.create(name="Fremdprojekt", description="Antigravity Task & Code Manager bleibt hier")
        hub = ProjectThread.objects.create(
            project=own, title="Knowledge-Hub",
            documentation_markdown="# Antigravity – Knowledge-Hub\nEine Sektion innerhalb von Antigravity.",
            runbook_markdown="URL `https://<antigravity-host>/webhooks/forgejo`, Post-Build-Step \"Notify Antigravity\"",
            training_markdown="1. Öffne in Antigravity den Menüpunkt.",
        )
        worker = ProjectThread.objects.create(
            project=own, title="KI-Worker absichern",
            documentation_markdown="Lokale CLIs (Claude Code, Antigravity, Codex).",
        )
        foreign = ProjectThread.objects.create(
            project=other, title="Fremd", documentation_markdown="Öffne in Antigravity den Menüpunkt.",
        )
        updated_before = hub.updated_at if hasattr(hub, "updated_at") else None

        self._run()

        for obj in (own, other, hub, worker, foreign):
            obj.refresh_from_db()
        self.assertEqual(own.description, "KIKokon: PO-Plattform mit agy/claude.")
        self.assertEqual(other.description, "Antigravity Task & Code Manager bleibt hier")
        self.assertEqual(hub.documentation_markdown, "# KIKokon – Knowledge-Hub\nEine Sektion innerhalb von KIKokon.")
        self.assertIn("<kikokon-host>", hub.runbook_markdown)
        self.assertIn("Notify KIKokon", hub.runbook_markdown)
        self.assertEqual(hub.training_markdown, "1. Öffne in KIKokon den Menüpunkt.")
        self.assertEqual(worker.documentation_markdown, "Lokale CLIs (Claude Code, Antigravity, Codex).")
        self.assertEqual(foreign.documentation_markdown, "Öffne in Antigravity den Menüpunkt.")
        if updated_before is not None:
            self.assertEqual(hub.updated_at, updated_before)

    def test_default_agy_profile_label_renamed_custom_names_kept(self):
        migrate = import_module("apps.system_settings.migrations.0048_google_antigravity_cli_label").rename_default_agy_profile
        settings = SystemSettings.get_solo()
        settings.ai_worker_profiles = [
            {"id": "worker-agy", "name": "Antigravity CLI", "adapter": "agy"},
            {"id": "cli-custom", "name": "Antigravity Claude", "adapter": "claude"},
            {"id": "worker-claude", "name": "Claude Code CLI", "adapter": "claude"},
        ]
        settings.save()
        migrate(apps, SimpleNamespace(connection=connection))
        migrate(apps, SimpleNamespace(connection=connection))
        settings.refresh_from_db()
        self.assertEqual(
            [p["name"] for p in settings.ai_worker_profiles],
            ["Google Antigravity CLI", "Antigravity Claude", "Claude Code CLI"],
        )
        self.assertEqual(settings.ai_worker_profiles[0]["id"], "worker-agy")
