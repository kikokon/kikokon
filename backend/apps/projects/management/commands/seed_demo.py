"""Neutraler Management-Befehl für Beispiel-Startdaten (TW-427).

Legt idempotent ein neutrales Beispielprojekt (inkl. Hauptanwendung, Stages,
Feature-Threads, Beispiel-Aufgaben und Beispiel-Designsystem) ohne private
Adressen, Konten oder Landesinhalte an.

Aufruf:
    python manage.py seed_demo
"""
from __future__ import annotations

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.collaboration.models import UserProfile
from apps.projects.models import (
    Application,
    DesignGuide,
    Project,
    ProjectApplication,
    ProjectStage,
    ProjectThread,
)
from apps.tasks.models import Task

DEMO_PROJECT_NAME = "Beispielprojekt: Serviceportal"
DEMO_APPLICATION_NAME = "Serviceportal"
DEMO_DESIGN_GUIDE_NAME = "Beispiel-Designsystem"

DEMO_USERS: tuple[tuple[str, str, str, str], ...] = (
    ("product_owner", "Product Owner", "PRODUCT_OWNER", "#0d9488"),
    ("architekt", "Architektur", "ARCHITECT", "#dc2626"),
    ("lead_dev", "Entwicklung", "DEVELOPER", "#16a34a"),
    ("admin", "Administrator", "ADMIN", "#4b5563"),
    ("operator", "Infrastruktur / Betrieb", "OPERATOR", "#d97706"),
    ("security", "Security / Schwachstellen", "SECURITY", "#9333ea"),
)


def _seed_demo_users() -> None:
    """Legt idempotent die sechs neutralen Demo-Rollenbenutzer ohne Passwort an."""
    for username, display_name, role, avatar_color in DEMO_USERS:
        user, created = User.objects.get_or_create(username=username)
        if created:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        UserProfile.objects.get_or_create(
            user=user,
            defaults={
                "display_name": display_name,
                "role": role,
                "avatar_color": avatar_color,
            },
        )


class Command(BaseCommand):
    help = "Legt idempotent ein neutrales Beispielprojekt für Demo- und Entwicklungszwecke an."

    @transaction.atomic
    def handle(self, *args, **options):
        _seed_demo_users()
        guide, _ = DesignGuide.objects.get_or_create(
            name=DEMO_DESIGN_GUIDE_NAME,
            defaults={
                "description": (
                    "Neutrales Beispiel-Designsystem mit Basisfarben, Typografie und "
                    "Komponentenregeln für neue Installationen."
                ),
                "penpot_ref": "https://design.example.org/example-system",
                "tokens_version": "1.0.0",
                "tokens_json": {
                    "color": {
                        "primary": {"$value": "#1d4ed8"},
                        "surface": {"$value": "#ffffff"},
                    }
                },
            },
        )

        project, created = Project.objects.get_or_create(
            name=DEMO_PROJECT_NAME,
            defaults={
                "description": (
                    "Neutrales Beispielprojekt zum Kennenlernen von Feature-Threads, "
                    "Aufgaben, Stages und nachvollziehbaren Freigaben."
                ),
                "git_url": "https://git.example.org/example-org/serviceportal.git",
                "status": "ACTIVE",
                "is_self": False,
                "target_objective": (
                    "Strukturierte Planung, Umsetzung und Freigabe eines Beispiel-Webportals "
                    "ohne projektspezifische Infrastruktur."
                ),
                "architectural_rules": (
                    "Klare API-Verträge, automatisierte Tests vor jedem Merge, "
                    "getrennte Test- und Produktions-Stages."
                ),
            },
        )

        application, _ = Application.objects.get_or_create(
            name=DEMO_APPLICATION_NAME,
            defaults={
                "description": "Beispiel-Webanwendung für das neutrale Demo-Projekt.",
                "service_type": "APPLICATION",
                "lifecycle_status": "IN_DEVELOPMENT",
                "criticality": "MEDIUM",
                "git_url": "https://git.example.org/example-org/serviceportal.git",
                "design_guide": guide,
            },
        )

        ProjectApplication.objects.get_or_create(
            project=project,
            application=application,
            defaults={"is_primary": True},
        )

        ProjectStage.objects.get_or_create(
            project=project,
            name="test",
            defaults={
                "application": application,
                "stage_type": "staging",
                "role": "TEST",
                "target_url": "https://test.example.org",
                "docker_image": "registry.example.org/example-org/serviceportal:test",
                "is_active": True,
                "is_current": True,
                "order": 1,
            },
        )

        ProjectStage.objects.get_or_create(
            project=project,
            name="produktion",
            defaults={
                "application": application,
                "stage_type": "production",
                "role": "PROD",
                "target_url": "https://app.example.org",
                "docker_image": "registry.example.org/example-org/serviceportal:1.0.0",
                "is_active": True,
                "is_current": False,
                "order": 2,
            },
        )

        thread_auth, _ = ProjectThread.objects.get_or_create(
            project=project,
            title="Basis-Anmeldung und Benutzerprofil",
            defaults={
                "description": "Sichere Anmeldung, Sitzungsverwaltung und Profilansicht für Portalnutzer.",
                "objective": "Anmeldefluss mit klaren Fehlerhinweisen und automatisierten Tests bereitstellen.",
                "phase": "COMPLETED",
                "status": "COMPLETED",
                "priority": "HIGH",
            },
        )

        thread_overview, _ = ProjectThread.objects.get_or_create(
            project=project,
            title="Antragsübersicht und Statusfilter",
            defaults={
                "description": "Tabellarische Übersicht offener Vorgänge mit Filterung und Export.",
                "objective": "Schnelles Auffinden und Auswerten von Vorgängen nach Status und Suchbegriff.",
                "phase": "IN_DEVELOPMENT",
                "status": "ACTIVE",
                "priority": "MEDIUM",
            },
        )

        Task.objects.get_or_create(
            project=project,
            thread=thread_auth,
            title="Anmeldeformular und Sitzungsprüfung umsetzen",
            defaults={
                "application": application,
                "description": "Formularvalidierung, Sitzungsprüfung und zugehörige Tests implementieren.",
                "status": "DONE",
                "priority": "HIGH",
                "category": "GENERAL",
                "story_points": 3,
            },
        )

        Task.objects.get_or_create(
            project=project,
            thread=thread_overview,
            title="Filterleiste nach Status und Suchbegriff ergänzen",
            defaults={
                "application": application,
                "description": "Kombinierbare Filter für Status und Freitextsuche in der Vorgangsliste umsetzen.",
                "status": "IN_PROGRESS",
                "priority": "MEDIUM",
                "category": "GENERAL",
                "story_points": 5,
            },
        )

        Task.objects.get_or_create(
            project=project,
            thread=thread_overview,
            title="CSV-Export der gefilterten Übersicht bereitstellen",
            defaults={
                "application": application,
                "description": "Exportiert die aktuell gefilterten Vorgänge als UTF-8-CSV-Datei.",
                "status": "TODO",
                "priority": "LOW",
                "category": "GENERAL",
                "story_points": 2,
            },
        )

        verb = "angelegt" if created else "bereits vorhanden (aktualisiert/bestätigt)"
        self.stdout.write(
            self.style.SUCCESS(f"Neutrales Beispielprojekt '{project.name}' {verb}.")
        )
