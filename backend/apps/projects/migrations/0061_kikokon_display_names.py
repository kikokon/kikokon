import re

from django.db import migrations, models


OLD_NAME = re.compile(r"(?<!\w)(?:thread[ _-]*weaver|ai[ _-]*task[ _-]*manager)(?!\w)", re.I)
SELF_PROJECT_ID = "00000000-0000-0000-0000-000000000001"
# Der ursprüngliche Seed-Text nannte an dieser Stelle ein konkretes Ticketsystem (TW-508).
# Erkannt wird er weiterhin vollständig über festen Anfang und festes Ende.
OLD_SEED_PREFIX = (
    "Die Weiterentwicklung von ThreadWeaver selbst – direkt gemanagt in ThreadWeaver! "
    "Umfasst CI/CD-Runner-Orchestrierung auf dem iMac-Worker, automatische Docker-Builds, "
)
OLD_SEED_SUFFIX = " Ticket-Synchronisation und Sovereign AI-Agenten-Steuerung (Ollama / Claude Code)."
OLD_SEED_DESCRIPTION = re.compile(re.escape(OLD_SEED_PREFIX) + r"[^,\n]{1,40}" + re.escape(OLD_SEED_SUFFIX))
OLD_SEED_RULES = (
    "Django 5 + Django Ninja Backend, React 19 + TypeScript + PrimeReact Frontend, "
    "eigene ThreadWeaver-Design-Token, Pytest & Playwright E2E Tests, Docker Compose."
)


def update_display_names(apps, schema_editor):
    alias = schema_editor.connection.alias
    projects = apps.get_model("projects", "Project").objects.using(alias)
    applications = apps.get_model("projects", "Application").objects.using(alias)
    links = apps.get_model("projects", "ProjectApplication").objects.using(alias)
    own_projects = projects.filter(models.Q(is_self=True) | models.Q(pk=SELF_PROJECT_ID))
    own_apps = set(links.filter(project__in=own_projects, is_primary=True).values_list("application_id", flat=True))
    for project in own_projects:
        # The primary application and independently catalogued entries for the same repository
        # belong to this product. Empty URLs/paths must never select unrelated entries.
        if project.git_url:
            own_apps.update(applications.filter(git_url=project.git_url).values_list("pk", flat=True))
        if project.repo_path:
            own_apps.update(applications.filter(repo_path=project.repo_path).values_list("pk", flat=True))
        name = OLD_NAME.sub("KIKokon", project.name)
        updates = {}
        if name != project.name:
            updates["name"] = name
        # Only exact original seed text qualifies for a change in descriptive
        # fields. Authored and historical content must remain intact.
        if OLD_SEED_DESCRIPTION.fullmatch(project.description or ""):
            updates["description"] = OLD_NAME.sub("KIKokon", project.description)
        if project.architectural_rules == OLD_SEED_RULES:
            updates["architectural_rules"] = OLD_NAME.sub("KIKokon", OLD_SEED_RULES)
        if updates:
            projects.filter(pk=project.pk).update(**updates)

    for application in applications.filter(pk__in=own_apps).order_by("pk"):
        name = OLD_NAME.sub("KIKokon", application.name)
        updates = {}
        if name != application.name:
            # Application.name is unique. Preserve both records, even when the new name is taken.
            candidate = name
            number = 2
            while applications.exclude(pk=application.pk).filter(name=candidate).exists():
                suffix = f" ({number})"
                candidate = name[:150 - len(suffix)] + suffix
                number += 1
            updates["name"] = candidate
        if OLD_SEED_DESCRIPTION.fullmatch(application.description or ""):
            updates["description"] = OLD_NAME.sub("KIKokon", application.description)
        if updates:
            applications.filter(pk=application.pk).update(**updates)


class Migration(migrations.Migration):
    dependencies = [("projects", "0060_release_worker_update")]
    operations = [
        migrations.AlterField(
            model_name="project", name="is_self",
            field=models.BooleanField(
                default=False, verbose_name="Ist KIKokon selbst",
                help_text="Schutzflag: KIKokon-eigenes Projekt darf nicht gelöscht werden.",
            ),
        ),
        migrations.RunPython(update_display_names, migrations.RunPython.noop),
    ]
