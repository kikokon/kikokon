"""Management-Befehl zum idempotenten Import von Design Guides und Umsetzungsvorlagen (TW-429)."""
from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.projects.design_import import (
    DesignImportError,
    apply_design_bundle,
    fetch_design_file_from_repo,
    parse_design_bundle,
)


class Command(BaseCommand):
    help = "Importiert Design Guides und Umsetzungsvorlagen idempotent aus einer Datei (YAML/JSON) oder Repo-URL."

    def add_arguments(self, parser):
        parser.add_argument(
            "source_path",
            nargs="?",
            type=str,
            default="",
            help="Pfad zu einer YAML- oder JSON-Importdatei (z. B. docs/vorlagen/design-guides.example.yaml)",
        )
        parser.add_argument(
            "--repo-url",
            type=str,
            default="",
            help="Forgejo-Repository-URL für den Import aus einem Git-Repository",
        )
        parser.add_argument(
            "--file-path",
            type=str,
            default="",
            help="Relativer Dateipfad innerhalb des Repositories (bei --repo-url)",
        )
        parser.add_argument(
            "--ref",
            type=str,
            default="",
            help="Optionaler Branch, Tag oder Commit-Hash im Repository",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Nur prüfen und Zähler ausgeben, nichts in die Datenbank schreiben.",
        )

    def handle(self, *args, **options):
        source_path = (options.get("source_path") or "").strip()
        repo_url = (options.get("repo_url") or "").strip()
        file_path = (options.get("file_path") or "").strip()
        ref = (options.get("ref") or "").strip()
        dry_run = bool(options.get("dry_run"))

        if bool(source_path) == bool(repo_url):
            raise CommandError("Bitte genau eine Quelle angeben: entweder <source_path> oder --repo-url.")

        try:
            if repo_url:
                if not file_path:
                    raise CommandError("Bei --repo-url muss --file-path angegeben werden.")
                raw_text = fetch_design_file_from_repo(repo_url, file_path, ref=ref)
                filename = file_path
            else:
                path = Path(source_path).expanduser()
                if not path.is_file():
                    raise CommandError(f"Datei nicht gefunden: {path}")
                raw_text = path.read_text(encoding="utf-8")
                filename = path.name

            parsed = parse_design_bundle(raw_text, filename=filename)
            result = apply_design_bundle(parsed, dry_run=dry_run)
        except DesignImportError as exc:
            raise CommandError(str(exc)) from exc

        prefix = "[DRY-RUN] " if dry_run else ""
        msg = (
            f"{prefix}Design-Import abgeschlossen: "
            f"{result['guides_created']} Guides neu, {result['guides_updated']} aktualisiert; "
            f"{result['templates_created']} Vorlagen neu, {result['templates_updated']} aktualisiert."
        )
        style = self.style.WARNING if dry_run else self.style.SUCCESS
        self.stdout.write(style(msg))
