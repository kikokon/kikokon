"""TW-510: Entwurf für docs/ROADMAP.md und docs/ROADMAP.de.md aus offenen Releases, Backlog-Themen und Konzepten."""
from datetime import date
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from apps.projects.models import Project
from apps.projects.roadmap import RoadmapError
from apps.projects.roadmap_draft import build_draft, propose_pull_request, require_clean


def _project(value: str) -> Project:
    if not value:
        project = Project.objects.filter(is_self=True).order_by("created_at").first()
        if project is None:
            raise CommandError("Kein Projekt angegeben und keine eigene Instanz gefunden (--project NAME oder ID).")
        return project
    try:
        project = Project.objects.filter(pk=UUID(value)).first()
    except ValueError:
        project = None
    project = project or Project.objects.filter(name=value).first()
    if project is None:
        raise CommandError(f"Projekt nicht gefunden: {value}")
    return project


class Command(BaseCommand):
    help = (
        "Erzeugt einen Entwurf für docs/ROADMAP.md und docs/ROADMAP.de.md (nur Titel und öffentliche "
        "Kurzbeschreibungen) und schreibt ihn in ein Verzeichnis oder schlägt ihn als Pull-Request vor."
    )

    def add_arguments(self, parser):
        parser.add_argument("--project", default="", help="Projektname oder ID (Standard: eigene Instanz)")
        parser.add_argument("--output-dir", default="", help="Zielverzeichnis, z. B. die Wurzel eines Arbeitsstands")
        parser.add_argument("--date", default="", help="Stand-Datum JJJJ-MM-TT (Standard: heute)")
        parser.add_argument(
            "--pull-request", action="store_true",
            help="Entwurf als Commit auf eigenem Zweig mit Pull-Request nach main vorschlagen (mergt nie)",
        )

    def handle(self, *args, **options):
        project = _project(options["project"])
        try:
            today = date.fromisoformat(options["date"]) if options["date"] else None
        except ValueError as exc:
            raise CommandError("--date erwartet JJJJ-MM-TT.") from exc
        try:
            if options["pull_request"]:
                result = propose_pull_request(project, today=today, actor="roadmap_entwurf")
                self.stdout.write(f"Pull-Request #{result['number']} auf Zweig {result['branch']}: {result['url']}")
                return
            draft = build_draft(project, today=today)
            require_clean(draft)
        except RoadmapError as exc:
            for finding in exc.findings:
                self.stderr.write(finding.describe())
            raise CommandError(str(exc).split(" – ")[0]) from exc
        target = options["output_dir"]
        if not target:
            for path, content in draft.files.items():
                self.stdout.write(f"==> {path} <==\n{content}")
            return
        for path, content in draft.files.items():
            file = Path(target) / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf-8")
            self.stderr.write(f"Geschrieben: {file}")
        self.stderr.write(f"Einträge: {draft.counts}. Bitte prüfen, übersetzen und per Pull-Request einreichen.")
