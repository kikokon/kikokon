"""TW-479: Öffentliche Roadmap – Filter, Sichtbarkeit, Reihenfolge, Status, Rechte und KI-Vorschlag."""
import io
import json
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.management import CommandError, call_command
from config.test_client import ApiReader
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ai_assistant.models import AgentExecutionRun
from apps.projects import roadmap
from apps.projects.models import Project, ProjectRelease, ProjectStage
from apps.projects.models_applications import Application, ProjectApplication
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task

PO = {"HTTP_X_KIKOKON_USER": "po", "HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER"}
DEV = {"HTTP_X_KIKOKON_USER": "developer", "HTTP_X_KIKOKON_ROLE": "DEVELOPER"}
ADMIN = {"HTTP_X_KIKOKON_USER": "admin", "HTTP_X_KIKOKON_ROLE": "ADMIN"}


def _profile(*_args, **_kwargs):
    return {"id": "claude-sonnet"}, "claude", None


class RoadmapBase(TestCase):
    def setUp(self):
        self.app = Application.objects.create(name="Kokon", public_roadmap=True)
        self.other = Application.objects.create(name="Kundenportal")
        self.project = Project.objects.create(name="Kokon-Projekt")
        ProjectApplication.objects.create(project=self.project, application=self.app, is_primary=True)

    def release(self, version, app=None, **kwargs):
        kwargs.setdefault("is_public", True)
        kwargs.setdefault("public_summary", f"Inhalt {version}.")
        return ProjectRelease.objects.create(application=app or self.app, version=version, title=f"Intern {version}", **kwargs)

    def task(self, title, release=None, app=None, **kwargs):
        kwargs.setdefault("is_public", True)
        kwargs.setdefault("public_summary", f"Text {title}.")
        return Task.objects.create(title=title, application=app or self.app, release=release, **kwargs)


class FilterTests(RoadmapBase):
    def rules(self):
        return roadmap.FilterRules.load()

    def reasons(self, text):
        return [(f.match, f.reason) for f in roadmap.scan_text(text, self.rules())]

    def test_private_ips_are_found_public_ones_not(self):
        self.assertEqual(self.reasons("Läuft auf 172.31.1.20 und 10.0.0.1"), [
            ("172.31.1.20", "Private IP-Adresse"), ("10.0.0.1", "Private IP-Adresse"),
        ])
        self.assertEqual(self.reasons("Port 172.20.1.5:8000, Loopback 127.0.0.1, IPv6 fd00::1"), [
            ("172.20.1.5", "Private IP-Adresse"), ("127.0.0.1", "Private IP-Adresse"), ("fd00::1", "Private IP-Adresse"),
        ])
        self.assertEqual(self.reasons("Öffentlich 8.8.8.8, Version 1.2.3, Uhrzeit 12:30"), [])

    @override_settings(FORGEJO_BASE_URL="http://git.example.net:3030", DEPLOY_ALLOWED_HOSTS=["deploy-box"])
    def test_internal_hostnames_from_suffix_and_configuration(self):
        ProjectStage.objects.create(application=self.app, name="Test", target_url="https://stage.kunde.example/app")
        hits = self.reasons("nas.local, Router fritz.box, git.example.net, deploy-box, STAGE.kunde.example, localhost")
        self.assertEqual([m for m, _ in hits], [
            "nas.local", "fritz.box", "git.example.net", "deploy-box", "STAGE.kunde.example", "localhost",
        ])
        self.assertTrue(all(reason == "Interner Hostname" for _, reason in hits))
        self.assertEqual(self.reasons("Mehr Infos auf example.org"), [])

    def test_blocklist_from_settings_and_names_of_other_applications(self):
        cfg = SystemSettings.get_solo()
        cfg.public_roadmap_blocklist = "# Kommentar\nMusterfirma\nAnna Beispiel, Hofladen"
        cfg.save()
        hits = self.reasons("Für musterfirma und anna beispiel\nwie im Kundenportal")
        self.assertEqual(hits, [("musterfirma", "Sperrwort"), ("anna beispiel", "Sperrwort"), ("Kundenportal", "Sperrwort")])
        # Nur ganze Wörter; der Name der freigegebenen Anwendung ist erlaubt
        self.assertEqual(self.reasons("Hofladenkasse für Kokon"), [])

    def test_finding_shows_line_and_column(self):
        finding = roadmap.scan_text("Zeile eins\nIntern 10.9.8.7", self.rules(), "Kurzbeschreibung")[0]
        self.assertEqual((finding.line, finding.column, finding.match), (2, 8, "10.9.8.7"))
        self.assertIn("Zeile 2, Spalte 8 (Kurzbeschreibung): Private IP-Adresse „10.9.8.7“", finding.describe())


class BuildTests(RoadmapBase):
    def test_not_public_or_without_text_or_other_application_never_appears(self):
        rel = self.release("1.0")
        self.task("Sichtbar", rel)
        self.task("Nicht öffentlich", rel, is_public=False)
        self.task("Ohne Text", rel, public_summary="  ")
        self.task("Verworfen", rel, status="WONT_DO")
        foreign = self.release("9.0", app=self.other)
        self.task("Kundenfeature", foreign, app=self.other)
        self.release("2.0", is_public=False)
        md = roadmap.build_roadmap().markdown
        self.assertIn("**Sichtbar**: Text Sichtbar.", md)
        for hidden in ("Nicht öffentlich", "Ohne Text", "Verworfen", "Kundenfeature", "9.0", "2.0", "Intern"):
            self.assertNotIn(hidden, md)

    def test_task_of_other_application_is_excluded_even_inside_public_project(self):
        Task.objects.create(title="Fremd", project=self.project, application=self.other, is_public=True, public_summary="x")
        Task.objects.create(title="Projekt", project=self.project, is_public=True, public_summary="Über das Projekt.")
        md = roadmap.build_roadmap().markdown
        self.assertNotIn("Fremd", md)
        self.assertIn("**Projekt** _(Geplant)_: Über das Projekt.", md)

    def test_releases_in_planning_order_with_status_and_date(self):
        shipped = self.release("1.0", order=1, status="DEPLOYED_PROD",
                               deployed_prod_at=timezone.make_aware(datetime(2026, 11, 3, 12, 0)))
        later = self.release("3.0", order=3)
        running = self.release("2.0", order=2, status="DEPLOYED_TEST", public_title="Neue Suche")
        dated = self.release("4.0", target_date=date(2027, 1, 1))
        started = self.release("5.0")
        Task.objects.create(title="Intern läuft", application=self.app, release=started, status="IN_PROGRESS")
        md = roadmap.build_roadmap().markdown
        headings = [line for line in md.splitlines() if line.startswith("## ")]
        self.assertEqual(headings, ["## 1.0", "## 2.0 – Neue Suche", "## 3.0", "## 4.0", "## 5.0"])
        self.assertIn("## 1.0\n\n_Status: Ausgeliefert am 03.11.2026_", md)
        self.assertIn("## 2.0 – Neue Suche\n\n_Status: In Arbeit_", md)
        self.assertIn("## 3.0\n\n_Status: Geplant_", md)
        self.assertIn("## 5.0\n\n_Status: In Arbeit_", md)
        self.assertNotIn("Intern läuft", md)
        self.assertTrue(shipped and later and running and dated)

    def test_tasks_in_release_order_without_numbers_links_or_points(self):
        rel = self.release("1.0")
        b = self.task("Zweiter", rel, public_title="B öffentlich")
        a = self.task("Erster", rel, public_summary="Siehe <script>x</script> TW-1.")
        Task.objects.filter(pk=a.pk).update(release_position=1)
        Task.objects.filter(pk=b.pk).update(release_position=2)
        result = roadmap.build_roadmap()
        lines = [line for line in result.markdown.splitlines() if line.startswith("- ")]
        self.assertEqual(lines[0], "- **Erster**: Siehe &lt;script&gt;x&lt;/script&gt; TW-1.")
        self.assertEqual(lines[1], "- **B öffentlich**: Text Zweiter.")
        self.assertNotIn(a.task_key + "]", result.markdown)
        self.assertNotIn("http", result.markdown)
        self.assertNotIn("Story", result.markdown)
        self.assertEqual((result.release_count, result.task_count), (1, 2))

    def test_task_without_public_release_lands_in_further_section(self):
        hidden = self.release("1.0", is_public=False)
        self.task("Lose", hidden, status="REVIEW")
        md = roadmap.build_roadmap().markdown
        self.assertIn("## Weitere Vorhaben\n\n- **Lose** _(In Arbeit)_: Text Lose.", md)
        self.assertNotIn("1.0", md)

    def test_empty_roadmap_and_intro_from_settings(self):
        cfg = SystemSettings.get_solo()
        cfg.public_roadmap_intro = "Woran wir arbeiten."
        cfg.save()
        self.assertEqual(roadmap.build_roadmap().markdown,
                         "# Roadmap\n\nWoran wir arbeiten.\n\nDerzeit sind keine Vorhaben veröffentlicht.\n")

    def test_render_aborts_and_names_the_spot(self):
        rel = self.release("1.0")
        Task.objects.create(title="T", application=self.app, release=rel, is_public=True, public_summary="Server 10.1.2.3")
        result = roadmap.build_roadmap()
        self.assertFalse(result.ok)
        finding = result.findings[0]
        self.assertEqual((finding.match, finding.reason), ("10.1.2.3", "Private IP-Adresse"))
        self.assertTrue(finding.source.startswith("Task TW-"))
        self.assertEqual(result.markdown.splitlines()[finding.line - 1], finding.text)
        with self.assertRaises(roadmap.RoadmapError) as ctx:
            roadmap.render_roadmap()
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("10.1.2.3", str(ctx.exception))

    def test_export_command_writes_file_or_fails(self):
        self.task("Sauber", self.release("1.0"))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ROADMAP.md"
            call_command("export_roadmap", "--output", str(target), stderr=io.StringIO())
            self.assertIn("**Sauber**", target.read_text(encoding="utf-8"))
            self.task("Kaputt", public_summary="auf nas.local")
            err = io.StringIO()
            with self.assertRaises(CommandError):
                call_command("export_roadmap", "--output", str(Path(tmp) / "neu.md"), stderr=err)
            self.assertIn("nas.local", err.getvalue())
            self.assertFalse((Path(tmp) / "neu.md").exists())


class ApiTests(RoadmapBase):
    client_class = ApiReader

    def put(self, url, body, who=PO):
        return self.client.put(url, data=json.dumps(body), content_type="application/json", **who)

    def test_only_po_or_admin_may_set_public(self):
        task = self.task("T", is_public=False, public_summary="")
        url = f"/api/v1/roadmap/task/{task.id}"
        body = {"is_public": True, "public_title": "Titel", "public_summary": "Ein Satz."}
        self.assertEqual(self.put(url, body, DEV).status_code, 403)
        self.assertEqual(self.put(f"/api/v1/roadmap/applications/{self.other.id}", {"public_roadmap": True}, DEV).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/roadmap/preview").status_code, 403)
        res = self.put(url, body, ADMIN)
        self.assertEqual(res.status_code, 200, res.content)
        task.refresh_from_db()
        self.assertEqual((task.is_public, task.public_title, task.public_summary), (True, "Titel", "Ein Satz."))
        self.assertEqual(self.client.get(url, role="PRODUCT_OWNER").json()["enabled"], True)

    def test_other_application_cannot_be_made_public(self):
        task = self.task("Fremd", app=self.other, is_public=False, public_summary="")
        res = self.put(f"/api/v1/roadmap/task/{task.id}", {"is_public": True, "public_summary": "Text."})
        self.assertEqual(res.status_code, 400)
        self.assertIn("nicht für die öffentliche Roadmap freigegeben", res.json()["detail"])
        self.assertFalse(self.client.get(f"/api/v1/roadmap/task/{task.id}", role="PRODUCT_OWNER").json()["enabled"])

    def test_release_save_requires_text_and_passes_filter(self):
        rel = self.release("1.0", is_public=False, public_summary="")
        url = f"/api/v1/roadmap/release/{rel.id}"
        self.assertEqual(self.put(url, {"is_public": True, "public_summary": ""}).status_code, 400)
        res = self.put(url, {"is_public": True, "public_summary": "Neu im Kundenportal."})
        self.assertEqual(res.status_code, 400)
        self.assertIn("Sperrwort „Kundenportal“", res.json()["detail"])
        self.assertEqual(self.put(url, {"is_public": False, "public_summary": "Entwurf mit Kundenportal"}).status_code, 200)
        rel.refresh_from_db()
        self.assertEqual((rel.is_public, rel.public_summary), (False, "Entwurf mit Kundenportal"))

    def test_application_toggle_and_output(self):
        res = self.put(f"/api/v1/roadmap/applications/{self.other.id}", {"public_roadmap": True})
        self.assertEqual(res.json(), {"id": str(self.other.id), "public_roadmap": True})
        self.assertTrue(self.client.get(f"/api/v1/projects/applications/{self.other.id}", role="PRODUCT_OWNER").json()["public_roadmap"])

    def test_preview_and_download(self):
        self.task("Sichtbar", self.release("1.0"))
        data = self.client.get("/api/v1/roadmap/preview", role="PRODUCT_OWNER").json()
        self.assertTrue(data["ok"])
        self.assertIn("**Sichtbar**", data["markdown"])
        res = self.client.get("/api/v1/roadmap/markdown", role="PRODUCT_OWNER")
        self.assertEqual(res.status_code, 200)
        self.assertIn('filename="ROADMAP.md"', res["Content-Disposition"])
        self.task("Leck", public_summary="über 10.5.5.5")
        data = self.client.get("/api/v1/roadmap/preview", role="PRODUCT_OWNER").json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["findings"][0]["match"], "10.5.5.5")
        self.assertEqual(self.client.get("/api/v1/roadmap/markdown", role="PRODUCT_OWNER").status_code, 409)


@patch("apps.ai_assistant.worker_service.WorkerService.resolve_cli_profile", _profile)
@patch("apps.ai_assistant.router.run_in_background")
class SuggestionTests(RoadmapBase):
    client_class = ApiReader

    def setUp(self):
        super().setUp()
        self.task_obj = self.task("Interner Titel", project=self.project, is_public=False, public_summary="", description="Auf 10.0.0.5 umstellen")
        self.url = f"/api/v1/roadmap/task/{self.task_obj.id}/suggestion"

    def finish(self, status="SUCCESS", summary='{"title": "Schnellere Suche", "summary": "Die Suche reagiert schneller."}'):
        run = AgentExecutionRun.objects.get()
        self.assertEqual(run.queue_entry.project_id, self.project.id, "Sonst gilt die Projektzuordnung der Worker nicht.")
        run.status, run.summary = status, summary
        run.save()

    def state(self):
        return self.client.get(f"/api/v1/roadmap/task/{self.task_obj.id}", role="PRODUCT_OWNER").json()

    def test_runs_in_background_and_only_suggests(self, bg):
        self.assertEqual(self.client.post(self.url, content_type="application/json", **DEV).status_code, 403)
        res = self.client.post(self.url, content_type="application/json", **PO)
        self.assertEqual(res.status_code, 202, res.content)
        self.assertEqual(res.json()["status"], "RUNNING")
        bg.assert_called_once()
        prompt = bg.call_args.args[4]
        self.assertIn("Interner Titel", prompt)
        self.assertIn("Keine IP-Adressen", prompt)
        self.assertEqual(self.client.post(self.url, content_type="application/json", **PO).status_code, 409)
        self.finish()
        state = self.state()
        self.assertEqual(state["suggestion"]["status"], "DONE")
        self.assertEqual((state["suggestion"]["title"], state["suggestion"]["summary"]),
                         ("Schnellere Suche", "Die Suche reagiert schneller."))
        # Nichts wird von selbst übernommen oder freigegeben
        self.assertEqual((state["is_public"], state["public_summary"]), (False, ""))

    def test_suggestion_with_internal_text_shows_findings(self, bg):
        self.client.post(self.url, content_type="application/json", **PO)
        self.finish(summary='Hier: {"title": "Umzug", "summary": "Wechsel auf 10.0.0.5."}')
        suggestion = self.state()["suggestion"]
        self.assertEqual(suggestion["findings"][0]["match"], "10.0.0.5")

    def test_failed_unusable_and_orphaned_runs(self, bg):
        self.client.post(self.url, content_type="application/json", **PO)
        self.finish(summary="kein JSON")
        self.assertIn("keinen verwertbaren Vorschlag", self.state()["suggestion"]["error"])
        self.assertEqual(self.client.delete(self.url, **PO).json()["status"], "NONE")
        self.client.post(self.url, content_type="application/json", **PO)
        Task.objects.filter(pk=self.task_obj.pk).update(public_suggestion={
            **Task.objects.get(pk=self.task_obj.pk).public_suggestion,
            "started_at": (timezone.now() - timedelta(hours=3)).isoformat(),
        })
        self.assertIn("unterbrochen", self.state()["suggestion"]["error"])

    def test_other_application_gets_no_suggestion(self, bg):
        foreign = self.task("Fremd", app=self.other, is_public=False, public_summary="")
        res = self.client.post(f"/api/v1/roadmap/task/{foreign.id}/suggestion", content_type="application/json", **PO)
        self.assertEqual(res.status_code, 400)
        bg.assert_not_called()
