"""TW-479: Schreibt die öffentliche ROADMAP.md (für scripts/export-public.sh, Variable ROADMAP_FILE)."""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.projects.roadmap import RoadmapError, render_roadmap


class Command(BaseCommand):
    help = "Erzeugt ROADMAP.md aus freigegebenen Tasks und Releases; bricht bei internen Angaben ab."

    def add_arguments(self, parser):
        parser.add_argument("--output", "-o", default="-", help="Zieldatei (Standard: Ausgabe auf stdout)")

    def handle(self, *args, **options):
        try:
            markdown = render_roadmap()
        except RoadmapError as exc:
            for finding in exc.findings:
                self.stderr.write(finding.describe())
            raise CommandError(str(exc).split(" – ")[0]) from exc
        target = options["output"]
        if target == "-":
            self.stdout.write(markdown, ending="")
            return
        Path(target).write_text(markdown, encoding="utf-8")
        self.stderr.write(f"ROADMAP.md geschrieben: {target}")
