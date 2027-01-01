from pathlib import Path
from django.core.management.base import BaseCommand, CommandError

from apps.projects.inventory_import import apply_inventory, parse_inventory_markdown


class Command(BaseCommand):
    help = "Importiert Geräte, Dienste, Platinen und Web-Apps idempotent aus einer INVENTAR.md-Datei."

    def add_arguments(self, parser):
        parser.add_argument("markdown_path", type=str, help="Pfad zur INVENTAR.md-Datei")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Nur parsen und Zähler ausgeben, nichts in die Datenbank schreiben.",
        )

    def handle(self, *args, **options):
        md_path = Path(options["markdown_path"]).expanduser()
        if not md_path.is_file():
            raise CommandError(f"Datei nicht gefunden: {md_path}")

        text = md_path.read_text(encoding="utf-8")
        parsed = parse_inventory_markdown(text)

        if options.get("dry_run"):
            self.stdout.write(
                self.style.WARNING(
                    f"[DRY-RUN] Erkannt: {len(parsed.applications)} Anwendungen/Komponenten, "
                    f"{len(parsed.dependencies)} Abhängigkeiten. Nichts gespeichert."
                )
            )
            return

        result = apply_inventory(parsed)
        self.stdout.write(
            self.style.SUCCESS(
                f"Inventar importiert: {result['created']} neu, "
                f"{result['updated']} abgeglichen, "
                f"{result['dependencies']} neue Abhängigkeiten."
            )
        )
