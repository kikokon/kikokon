"""Repo-Verknüpfungen nach einer Umbenennung in Forgejo umstellen (TW-491).

Ändert ausschließlich ``git_url`` und ``repo_path`` von Projekten, Katalog-Anwendungen und
Umsetzungsvorlagen, deren Wert exakt dem alten Wert entspricht (``.git``-Endung und
abschließender Schrägstrich sind egal). IDs, Verknüpfungen, Zeitstempel und historische
Issue-/PR-Links bleiben unverändert. Ohne ``--apply`` wird nur angezeigt, was sich ändern würde.

Aufruf (erst nach der Umbenennung in Forgejo):
    python manage.py rename_repo_reference --old-git-url <alt> --new-git-url <neu> \\
        [--old-repo-path <alt> --new-repo-path <neu>] [--apply]

Rückweg: denselben Befehl mit vertauschten Werten aufrufen.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.projects.models import Project
from apps.projects.models_applications import Application, ImplementationTemplate

MODELS = (("Projekt", Project), ("Anwendung", Application), ("Vorlage", ImplementationTemplate))


def _url_key(value: str) -> str:
    cleaned = (value or "").strip().rstrip("/")
    return cleaned[:-4] if cleaned.endswith(".git") else cleaned


def _path_key(value: str) -> str:
    return (value or "").strip().rstrip("/")


def plan_changes(old_url: str, new_url: str, old_path: str = "", new_path: str = "") -> list[dict]:
    """Liste der Änderungen (Modell, ID, Feld, alt, neu), ohne etwas zu speichern."""
    changes: list[dict] = []
    for label, model in MODELS:
        for obj in model.objects.all().only("pk", "git_url", "repo_path"):
            if old_url and _url_key(obj.git_url) == _url_key(old_url):
                target = new_url.strip()
                if obj.git_url.strip().endswith(".git") and not target.endswith(".git"):
                    target += ".git"
                if target != obj.git_url:
                    changes.append({"label": label, "model": model, "pk": obj.pk, "field": "git_url",
                                    "old": obj.git_url, "new": target})
            if old_path and _path_key(obj.repo_path) == _path_key(old_path) and new_path.strip() != obj.repo_path:
                changes.append({"label": label, "model": model, "pk": obj.pk, "field": "repo_path",
                                "old": obj.repo_path, "new": new_path.strip()})
    return changes


class Command(BaseCommand):
    help = "Stellt git_url/repo_path nach einer Repo-Umbenennung um (Standard: nur anzeigen)."

    def add_arguments(self, parser):
        parser.add_argument("--old-git-url", default="")
        parser.add_argument("--new-git-url", default="")
        parser.add_argument("--old-repo-path", default="")
        parser.add_argument("--new-repo-path", default="")
        parser.add_argument("--apply", action="store_true", help="Änderungen tatsächlich speichern.")

    def handle(self, *args, **options):
        old_url, new_url = options["old_git_url"].strip(), options["new_git_url"].strip()
        old_path, new_path = options["old_repo_path"].strip(), options["new_repo_path"].strip()
        if bool(old_url) != bool(new_url) or bool(old_path) != bool(new_path) or not (old_url or old_path):
            raise CommandError("Bitte alte und neue Git-URL und/oder alten und neuen Repo-Pfad paarweise angeben.")
        if new_url and not new_url.startswith(("http://", "https://")):
            raise CommandError("Die neue Git-URL muss mit http:// oder https:// beginnen.")
        if new_path and not new_path.startswith("/"):
            raise CommandError("Der neue Repo-Pfad muss absolut sein.")

        changes = plan_changes(old_url, new_url, old_path, new_path)
        for change in changes:
            self.stdout.write(f"{change['label']} {change['pk']}: {change['field']} {change['old']} -> {change['new']}")
        if not changes:
            self.stdout.write("Keine passenden Einträge gefunden.")
            return
        if not options["apply"]:
            self.stdout.write(f"Probelauf: {len(changes)} Änderung(en). Zum Speichern --apply ergänzen.")
            return
        with transaction.atomic():
            for change in changes:
                change["model"].objects.filter(pk=change["pk"]).update(**{change["field"]: change["new"]})
        self.stdout.write(self.style.SUCCESS(f"{len(changes)} Änderung(en) gespeichert."))
