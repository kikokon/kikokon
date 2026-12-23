"""Management-Befehl zum idempotenten Import eines Prüfkatalogs (TW-429)."""
from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.compliance.catalog_import import (
    CatalogImportError,
    apply_check_catalog,
    fetch_catalog_from_repo,
    parse_check_catalog,
)


class Command(BaseCommand):
    help = "Importiert einen Prüfkatalog idempotent aus einer Datei (Markdown/YAML/JSON) oder Forgejo-Repo-URL."

    def add_arguments(self, parser):
        parser.add_argument(
            "source_path",
            nargs="?",
            type=str,
            default="",
            help="Pfad zur Prüfkatalog-Datei (z. B. docs/governance/pruefkatalog.example.md)",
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
        parser.add_argument("--slug", type=str, default="", help="Optionale eindeutige Kennung (Slug)")
        parser.add_argument("--name", type=str, default="", help="Optionaler Anzeigename des Prüfkatalogs")
        parser.add_argument("--catalog-version", type=str, default="", help="Optionale Versionsangabe des Prüfkatalogs")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Nur parsen und Zähler ausgeben, nichts in die Datenbank schreiben.",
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
                raw_text = fetch_catalog_from_repo(repo_url, file_path, ref=ref)
                source_type = "REPO"
                source_url = repo_url
                rel_path = file_path
                filename = file_path
            else:
                path = Path(source_path).expanduser()
                if not path.is_file():
                    raise CommandError(f"Datei nicht gefunden: {path}")
                raw_text = path.read_text(encoding="utf-8")
                source_type = "FILE"
                source_url = ""
                rel_path = path.name
                filename = path.name

            parsed = parse_check_catalog(
                raw_text,
                filename=filename,
                slug=options.get("slug") or "",
                name=options.get("name") or "",
                version=options.get("catalog_version") or "",
            )
            result = apply_check_catalog(
                parsed,
                source_type=source_type,
                source_url=source_url,
                source_path=rel_path,
                source_ref=ref,
                dry_run=dry_run,
            )
        except CatalogImportError as exc:
            raise CommandError(str(exc)) from exc

        prefix = "[DRY-RUN] " if dry_run else ""
        action = "neu angelegt" if result["created"] else "aktualisiert"
        msg = (
            f"{prefix}Prüfkatalog '{result['name']}' (slug={result['slug']}, v{result['version']}) {action}: "
            f"{result['section_count']} Kapitel, {result['item_count']} Prüfpunkte, "
            f"{result['mandatory_rule_count']} MUSS-Regeln."
        )
        style = self.style.WARNING if dry_run else self.style.SUCCESS
        self.stdout.write(style(msg))
