"""TW-510: Entwurf für docs/roadmap.md und docs/roadmap.de.md aus Releases, Backlog-Themen und Konzept-Threads."""
import io
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.management import CommandError, call_command
from config.test_client import ApiReader
from django.test import TestCase, override_settings

from apps.projects import roadmap_draft
from apps.projects.models import Project, ProjectRelease, ProjectThread
from apps.tasks.models import Task

PO = {"HTTP_X_KIKOKON_USER": "po", "HTTP_X_KIKOKON_ROLE": "PRODUCT_OWNER"}
DEV = {"HTTP_X_KIKOKON_USER": "developer", "HTTP_X_KIKOKON_ROLE": "DEVELOPER"}
SECRET = "INTERN-GEHEIM"
TODAY = date(2026, 12, 24)


class DraftBase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Kokon", git_url="https://forgejo.example.org/team/kokon.git", description=SECRET
        )

    def task(self, title, **kwargs):
        kwargs.setdefault("description", f"{SECRET} Beschreibung")
        return Task.objects.create(project=self.project, title=title, **kwargs)

    def thread(self, title, **kwargs):
        kwargs.setdefault("description", f"{SECRET} Thread")
        kwargs.setdefault("objective", f"{SECRET} Ziel")
        return ProjectThread.objects.create(project=self.project, title=title, **kwargs)

    def release(self, version, title, **kwargs):
        kwargs.setdefault("goal", f"{SECRET} Ziel")
        kwargs.setdefault("release_notes_user", f"{SECRET} Bericht")
        kwargs.setdefault("constraints", f"{SECRET} Einschränkung")
        return ProjectRelease.objects.create(project=self.project, version=version, title=title, **kwargs)


class DraftContentTests(DraftBase):
    def fixture(self):
        rel = self.release("v2.0.0", "Benachrichtigungen", public_summary="Hinweise per E-Mail und aufs Handy.")
        self.task("Mail-Kanal", release=rel)
        shipped = self.release("v1.0.0", "Ausgeliefert", status="DEPLOYED_PROD")
        self.task("Alt", release=shipped, status="CLOSED")
        teams = self.thread("Teams und Boards", priority="HIGH", public_summary="Mehrere Teams planen gemeinsam.")
        self.task("Team-Modell", thread=teams)
        self.task("Team-Board", thread=teams, public_summary="NICHT-ALS-THEMA")
        later = self.thread("Mandantenfähigkeit", priority="LOW")
        self.task("Mandant", thread=later)
        self.thread("Plattform-Profile", status="PLANNING", priority="MEDIUM")  # noch ohne Tasks
        done = self.thread("Fertiges Thema", status="COMPLETED")
        self.task("Erledigt", thread=done, status="DONE")
        self.task("Einzelaufgabe", public_title="Zweite Oberflächensprache", public_summary="Englisch als Option.")
        self.task("Verworfen", status="WONT_DO")
        self.task("Bereits fertig", status="CLOSED")
        self.thread("Community-Beiträge", thread_kind="CONCEPT", status="ACTIVE",
                    public_summary="Beiträge senden und empfangen.")
        self.thread("Altes Konzept", thread_kind="CONCEPT", status="ARCHIVED")
        return roadmap_draft.build_draft(self.project, today=TODAY)

    def test_uses_only_titles_and_public_summaries(self):
        draft = self.fixture()
        for text in draft.files.values():
            self.assertNotIn(SECRET, text)
            self.assertNotIn("TW-", text)
            self.assertNotIn("v2.0.0", text)
        self.assertTrue(draft.ok, draft.findings)

    def test_sections_and_items(self):
        de = self.fixture().files["docs/roadmap.de.md"]
        now, rest = de.split("## Jetzt", 1)[1].split("## Als Nächstes", 1)
        nxt, rest = rest.split("## Später", 1)
        later, ideas = rest.split("## Ideen und Konzepte", 1)
        self.assertIn("**Benachrichtigungen**: Hinweise per E-Mail und aufs Handy.", now)
        self.assertNotIn("Ausgeliefert", de)
        self.assertIn("**Teams und Boards**: Mehrere Teams planen gemeinsam.", nxt)
        self.assertNotIn("Team-Board", de)
        self.assertNotIn("NICHT-ALS-THEMA", de)
        self.assertIn("**Mandantenfähigkeit**", later)
        self.assertIn("**Plattform-Profile**", later)
        self.assertIn("**Zweite Oberflächensprache**: Englisch als Option.", later)
        self.assertIn("**Community-Beiträge**: Beiträge senden und empfangen.", ideas)
        for gone in ("Fertiges Thema", "Erledigt", "Verworfen", "Bereits fertig", "Altes Konzept", "Mail-Kanal"):
            self.assertNotIn(gone, de)

    def test_header_has_date_and_disclaimer_in_both_languages(self):
        draft = self.fixture()
        en, de = draft.files["docs/roadmap.md"], draft.files["docs/roadmap.de.md"]
        self.assertIn("**Last updated:** 2026-12-24", en)
        self.assertIn("intentions, not commitments", en)
        self.assertIn("**Stand:** 2026-12-24", de)
        self.assertIn("Absichten, keine Zusagen", de)
        for heading in ("## Now", "## Next", "## Later", "## Ideas / Concepts"):
            self.assertIn(heading, en)
        # Gleiche Einträge in beiden Sprachen
        self.assertEqual([l for l in en.splitlines() if l.startswith("- ")], [l for l in de.splitlines() if l.startswith("- ")])

    def test_markdown_is_neutralised(self):
        self.thread("<script>x</script> ## Kopf\nZweite Zeile", priority="HIGH")
        de = roadmap_draft.build_draft(self.project, today=TODAY).files["docs/roadmap.de.md"]
        self.assertIn("&lt;script&gt;", de)
        self.assertNotIn("\nZweite Zeile", de)

    @override_settings(FORGEJO_BASE_URL="https://forgejo.example.org")
    def test_internal_details_are_findings(self):
        self.thread("Dienst auf 10.0.0.5 umziehen", priority="HIGH")
        draft = roadmap_draft.build_draft(self.project, today=TODAY)
        self.assertFalse(draft.ok)
        self.assertEqual(draft.findings[0].reason, "Private IP-Adresse")


class DraftCommandTests(DraftBase):
    def test_writes_both_files(self):
        self.thread("Teams und Boards", priority="HIGH")
        with tempfile.TemporaryDirectory() as tmp:
            call_command("roadmap_entwurf", "--project", "Kokon", "--output-dir", tmp, "--date", "2026-12-24",
                         stderr=io.StringIO())
            en = Path(tmp, "docs/roadmap.md").read_text(encoding="utf-8")
            de = Path(tmp, "docs/roadmap.de.md").read_text(encoding="utf-8")
        self.assertIn("**Teams und Boards**", en)
        self.assertIn("**Stand:** 2026-12-24", de)

    def test_findings_abort_without_writing(self):
        self.thread("Server unter 10.0.0.5", priority="HIGH")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CommandError):
                call_command("roadmap_entwurf", "--project", str(self.project.id), "--output-dir", tmp,
                             stderr=io.StringIO())
            self.assertFalse(Path(tmp, "docs").exists())

    def test_unknown_project(self):
        with self.assertRaises(CommandError):
            call_command("roadmap_entwurf", "--project", "Gibt es nicht", stderr=io.StringIO())


def _response(status, payload):
    resp = MagicMock(status_code=status, text=json.dumps(payload))
    resp.json.return_value = payload
    return resp


@override_settings(FORGEJO_BASE_URL="https://forgejo.example.org", FORGEJO_API_TOKEN="token")
class DraftPullRequestTests(DraftBase):
    client_class = ApiReader

    def test_proposes_branch_and_pull_request_without_merging(self):
        self.thread("Teams und Boards", priority="HIGH")
        calls = []

        def fake(method, url, **kwargs):
            calls.append((method.__name__, url, kwargs.get("json")))
            if method.__name__ == "get":
                if url.endswith("docs/roadmap.md"):
                    return _response(200, {"sha": "abc"})
                return _response(404, {})
            if url.endswith("/contents"):
                return _response(201, {"commit": {"sha": "def"}})
            return _response(201, {"number": 7, "html_url": "https://forgejo.example.org/team/kokon/pulls/7"})

        with patch("apps.git_server.forgejo.pulls.credentialed_request", side_effect=fake):
            result = self.client.post(
                "/api/v1/roadmap/draft/pull-request", json.dumps({"project_id": str(self.project.id)}),
                content_type="application/json", **PO,
            )
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["number"], 7)
        change = next(body for name, url, body in calls if url.endswith("/contents"))
        self.assertEqual(change["branch"], "main")
        self.assertTrue(change["new_branch"].startswith("roadmap-entwurf-"))
        ops = {f["path"]: f for f in change["files"]}
        self.assertEqual(ops["docs/roadmap.md"]["operation"], "update")
        self.assertEqual(ops["docs/roadmap.md"]["sha"], "abc")
        self.assertEqual(ops["docs/roadmap.de.md"]["operation"], "create")
        pr = next(body for name, url, body in calls if url.endswith("/pulls"))
        self.assertEqual((pr["head"], pr["base"]), (change["new_branch"], "main"))
        self.assertFalse(any("/merge" in url for _, url, _ in calls))

    def test_findings_block_pull_request(self):
        self.thread("Server unter 10.0.0.5", priority="HIGH")
        with patch("apps.git_server.forgejo.pulls.credentialed_request") as req:
            result = self.client.post(
                "/api/v1/roadmap/draft/pull-request", json.dumps({"project_id": str(self.project.id)}),
                content_type="application/json", **PO,
            )
        self.assertEqual(result.status_code, 409)
        req.assert_not_called()

    def test_only_po_or_admin(self):
        body = json.dumps({"project_id": str(self.project.id)})
        self.assertEqual(self.client.post("/api/v1/roadmap/draft/pull-request", body,
                                          content_type="application/json", **DEV).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/roadmap/draft?project_id={self.project.id}").status_code, 403)

    def test_preview_endpoint(self):
        self.thread("Teams und Boards", priority="HIGH")
        data = self.client.get(f"/api/v1/roadmap/draft?project_id={self.project.id}", role="PRODUCT_OWNER").json()
        self.assertTrue(data["ok"])
        self.assertIn("**Teams und Boards**", data["files"]["docs/roadmap.md"])


class ThreadPublicSummaryTests(DraftBase):
    def test_saved_via_api_and_kept_when_omitted(self):
        th = self.thread("Thema")
        url = f"/api/v1/projects/{self.project.id}/threads/{th.id}"
        res = self.client.put(url, json.dumps({"title": "Thema", "public_summary": "Kurz und öffentlich."}),
                              content_type="application/json", **PO)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["public_summary"], "Kurz und öffentlich.")
        self.client.put(url, json.dumps({"title": "Thema neu"}), content_type="application/json", **PO)
        th.refresh_from_db()
        self.assertEqual(th.public_summary, "Kurz und öffentlich.")

    def test_too_long_is_rejected(self):
        th = self.thread("Thema")
        res = self.client.put(f"/api/v1/projects/{self.project.id}/threads/{th.id}",
                              json.dumps({"title": "Thema", "public_summary": "x" * 601}),
                              content_type="application/json", **PO)
        self.assertEqual(res.status_code, 422)
