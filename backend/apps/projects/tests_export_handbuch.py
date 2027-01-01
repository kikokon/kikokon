from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import TestCase

from apps.projects.models import Project, ProjectThread


class ExportHandbuchTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="projekt-intern")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "handbuch"

    def thread(self, title, **fields):
        fields.setdefault("project", self.project)
        fields.setdefault("status", "COMPLETED")
        fields.setdefault("public_handbook", True)
        return ProjectThread.objects.create(title=title, **fields)

    def export(self):
        call_command("export_handbuch", "--output", str(self.output))
        return {file.name: file.read_text(encoding="utf-8") for file in self.output.iterdir()}

    def test_only_released_completed_threads_from_unarchived_projects(self):
        self.thread("Sichtbar")
        self.thread("Intern", public_handbook=False)
        self.thread("Entwurf", status="ACTIVE", phase="COMPLETED")
        archived = Project.objects.create(name="archiv-intern", status="ARCHIVED")
        self.thread("Archiv", project=archived)

        files = self.export()
        self.assertEqual(set(files), {"README.md", "sichtbar.md"})
        self.assertEqual(files["README.md"], "# Handbuch\n\n- [Sichtbar](sichtbar.md)\n")

    def test_public_sections_and_no_internal_metadata(self):
        thread = self.thread(
            "Daten exportieren",
            arch_approved_by="architektur-test",
            peer_reviewed_by="review-test",
            description="interne Beschreibung",
            documentation_markdown="  Übersicht\r\n\r\n- Eintrag  \n",
            runbook_markdown="Dienst starten.",
            training_markdown="Datei öffnen.",
        )
        files = self.export()
        self.assertEqual(
            files["daten-exportieren.md"],
            "# Daten exportieren\n\n## Überblick\n\nÜbersicht\n\n- Eintrag\n\n"
            "## Betrieb\n\nDienst starten.\n\n## Schulung\n\nDatei öffnen.\n",
        )
        for value in (
            self.project.name, thread.arch_approved_by, thread.peer_reviewed_by,
            thread.description, str(thread.pk), str(self.project.pk), thread.thread_key,
        ):
            self.assertNotIn(value, "".join(files.values()))

    def test_remove_generated_metadata_lines_from_markdown(self):
        self.thread(
            "Betrieb prüfen",
            documentation_markdown=(
                "# Projekt: projekt-intern\n"
                "**Architektur-Freigabe:** Durch architektur-test\n"
                "**Code-Review:** Durch review-test\n"
                "Prüfung starten."
            ),
            runbook_markdown="> Projekt: **projekt-intern** | Freigegeben durch: po-test\nDienst prüfen.",
        )
        self.assertEqual(
            self.export()["betrieb-prufen.md"],
            "# Betrieb prüfen\n\n## Überblick\n\nPrüfung starten.\n\n## Betrieb\n\nDienst prüfen.\n",
        )

    def test_empty_sections_and_placeholders_are_omitted(self):
        self.thread(
            "Einstieg",
            documentation_markdown="  ",
            runbook_markdown=" Betriebshandbuch automatisch generiert.\n",
            training_markdown="Schulungsunterlagen automatisch generiert.",
        )
        self.assertEqual(self.export()["einstieg.md"], "# Einstieg\n")

    def test_remove_internal_task_links_keep_public_links(self):
        self.thread(
            "Hilfe",
            documentation_markdown="Siehe [TW-12](https://example.org/TW-12) und [TW-13](/tasks?task=123).",
            training_markdown="Weiter mit [Übung](https://example.org/guide).",
        )
        self.assertEqual(
            self.export()["hilfe.md"],
            "# Hilfe\n\n## Überblick\n\nSiehe TW-12 und TW-13.\n\n"
            "## Schulung\n\nWeiter mit [Übung](https://example.org/guide).\n",
        )

    def test_alphabetical_and_deterministic_with_colliding_slugs(self):
        self.thread("Zugriff")
        self.thread("Anleitung!", documentation_markdown="Zweite Anleitung.")
        self.thread("Anleitung", documentation_markdown="Erste Anleitung.")
        self.thread("README")
        files = self.export()
        self.assertEqual(
            files["README.md"],
            "# Handbuch\n\n- [Anleitung](anleitung.md)\n- [Anleitung!](anleitung-2.md)\n"
            "- [README](readme-2.md)\n- [Zugriff](zugriff.md)\n",
        )
        self.assertIn("Erste Anleitung.", files["anleitung.md"])
        self.assertIn("Zweite Anleitung.", files["anleitung-2.md"])
        ProjectThread.objects.update(position=5)
        self.assertEqual(self.export(), files)

    def test_revoke_and_rename_remove_only_previously_exported_files(self):
        revoked = self.thread("Alt")
        renamed = self.thread("Vorher")
        self.export()
        (self.output / "eigene.md").write_text("Eigener Text", encoding="utf-8")
        revoked.public_handbook = False
        revoked.save()
        renamed.title = "Nachher"
        renamed.save()
        files = self.export()
        self.assertEqual(set(files), {"README.md", "eigene.md", "nachher.md"})
        self.assertEqual(files["eigene.md"], "Eigener Text")
        self.assertEqual(files["README.md"], "# Handbuch\n\n- [Nachher](nachher.md)\n")

        self.project.status = "ARCHIVED"
        self.project.save()
        self.assertEqual(self.export(), {"README.md": "# Handbuch\n", "eigene.md": "Eigener Text"})
