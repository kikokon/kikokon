import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils.text import slugify

from apps.projects.models import ProjectThread

README = "README.md"
PLACEHOLDERS = {
    "Betriebshandbuch automatisch generiert.",
    "Schulungsunterlagen automatisch generiert.",
    "Dokumentation automatisch generiert.",
}
TASK_LINK = re.compile(r"\[(TW-\d+)\]\([^\n)]*\)", re.IGNORECASE)
INTERNAL_HEADERS = ("# Projekt:", "> Projekt:", "**Architektur-Freigabe:**", "**Code-Review:**")


def render_thread(thread, title):
    parts = [f"# {title}"]
    for heading, markdown in (
        ("Überblick", thread.documentation_markdown),
        ("Betrieb", thread.runbook_markdown),
        ("Schulung", thread.training_markdown),
    ):
        lines = (line for line in markdown.splitlines() if not line.strip().startswith(INTERNAL_HEADERS))
        content = "\n".join(lines).strip()
        if content and content not in PLACEHOLDERS:
            parts.extend((f"## {heading}", TASK_LINK.sub(r"\1", content)))
    return "\n\n".join(parts) + "\n"


def render_handbook():
    threads = (
        ProjectThread.objects.filter(public_handbook=True, status="COMPLETED")
        .exclude(project__status="ARCHIVED")
        .only("title", "documentation_markdown", "runbook_markdown", "training_markdown")
        .order_by("pk")
    )
    files = {}
    links = ["# Handbuch", ""]
    for thread in sorted(threads, key=lambda item: (item.title.casefold(), item.title)):
        title = " ".join(thread.title.split())
        slug = slugify(title) or "handbuch"
        filename = f"{slug}.md"
        suffix = 2
        while filename in files or filename == README.lower():
            filename = f"{slug}-{suffix}.md"
            suffix += 1
        files[filename] = render_thread(thread, title)
        label = re.sub(r"([\\\[\]])", r"\\\1", title)
        links.append(f"- [{label}]({filename})")
    files[README] = "\n".join(links).rstrip() + "\n"
    return files


def previous_files(index):
    if index.is_symlink():
        raise CommandError("README.md ist ein symbolischer Link.")
    if not index.exists():
        return set()
    lines = index.read_text(encoding="utf-8").splitlines()
    if lines == ["# Handbuch"]:
        return set()
    if lines[:2] != ["# Handbuch", ""]:
        raise CommandError("Die vorhandene README.md gehört nicht zum Handbuch.")
    names = set()
    for line in lines[2:]:
        link = re.fullmatch(r"- \[.*\]\(([a-z0-9_-]+\.md)\)", line)
        if not link:
            raise CommandError("Ungültiger Eintrag in README.md.")
        names.add(link[1])
    return names


class Command(BaseCommand):
    help = "Exportiert freigegebene, abgeschlossene Threads als öffentliches Handbuch."

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, required=True, help="Zielverzeichnis")

    def handle(self, *args, **options):
        output = options["output"]
        output.mkdir(parents=True, exist_ok=True)
        files = render_handbook()
        previous = previous_files(output / README)
        for name in files.keys() | previous:
            path = output / name
            if path.is_symlink() or (path.exists() and name != README and name not in previous):
                raise CommandError(f"Datei bereits vorhanden: {name}")
        for name in previous - files.keys():
            (output / name).unlink(missing_ok=True)
        for name, content in files.items():
            path = output / name
            data = content.encode("utf-8")
            if not path.exists() or path.read_bytes() != data:
                path.write_bytes(data)
