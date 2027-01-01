"""Inventar, verwandte Anwendungen und Prüfaufträge in Konzept-Threads."""
import json
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings

from apps.ai_assistant import concept_service as svc
from apps.ai_assistant.inventory_context import build_inventory_context, build_related_repos, inventory_excerpt
from apps.projects.models import Project, ProjectThread, ThreadConversationMessage
from apps.projects.models_applications import Application
from apps.system_settings.models import SystemSettings

FORGEJO = "http://forgejo.test:3030"

INVENTAR = (
    "# Inventar\nKopf\n\n## 0. Grundregeln\nNichts doppelt bauen.\n\n"
    "## 3. Fronius GEN24\nSolar API GetPowerFlowRealtimeData liefert P_Grid (Smart Meter vorhanden).\n\n"
    + "## 9. Ideen\n" + ("Langer Text über Gartenbewässerung. " * 300)
)

ANSWER = """# Stromspitzen
## Was ich nicht weiß und prüfen müsste
- Ob am Netzanschluss ein Smart Meter hängt.
- Wie die Home-App angesteuert wird.

## Rückfrage
Den Repo-Stand konnte ich nicht prüfen, weil der Worker schläft.
```questions
[{"question": "nicht geprüft im Codeblock"}]
```
"""


def _resp(status=200, text="", data=None):
    r = MagicMock(status_code=status, text=text, encoding="utf-8")
    r.json.return_value = data if data is not None else {}
    r.iter_content.return_value = iter([text.encode("utf-8")])
    return r


@override_settings(FORGEJO_BASE_URL=FORGEJO, FORGEJO_API_TOKEN="t")
class ConceptInventoryTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Gerätesteuerung")
        self.thread = ProjectThread.objects.create(
            project=self.project, title="Stromspitzen monitoren", thread_kind="CONCEPT", ai_provider="worker-claude"
        )
        self.heizung = Application.objects.create(
            name="Heizungssteuerung", description="Liest Solar API, Wassertank-Alarme", git_url=f"{FORGEJO}/team/temperatursteuerung.git"
        )
        cfg = SystemSettings.get_solo()
        cfg.concept_inventory_git_url = f"{FORGEJO}/team/infra-inventar.git"
        cfg.concept_inventory_max_chars = 2000
        cfg.save()

    def test_inventory_excerpt_keeps_rules_and_relevant_sections(self):
        text = inventory_excerpt(INVENTAR, {"solar", "grid", "smart"}, 2000)
        self.assertIn("Grundregeln", text)
        self.assertIn("P_Grid", text)
        self.assertNotIn("Gartenbewässerung", text)
        self.assertIn("Inhaltsverzeichnis", text)

    @patch("apps.ai_assistant.inventory_context.requests.get")
    def test_context_has_applications_inventory_and_related_repo(self, get):
        self.thread.concept_related_application_ids = [str(self.heizung.id)]
        self.thread.save()

        def fake_get(url, headers=None, params=None, timeout=None, **kwargs):
            self.assertEqual(headers, {"Authorization": "token t"})
            if url.endswith("/infra-inventar/raw/INVENTAR.md"):
                return _resp(text=INVENTAR)
            if url.endswith("/repos/team/temperatursteuerung"):
                return _resp(data={"default_branch": "main"})
            if "/temperatursteuerung/git/trees/main" in url:
                return _resp(data={"tree": [
                    {"type": "blob", "path": "solar/solar_api.py"},
                    {"type": "blob", "path": "alarme/wassertank.py"},
                    {"type": "blob", "path": ".env"},
                ], "truncated": False})
            if url.endswith("/temperatursteuerung/raw/solar/solar_api.py"):
                return _resp(text="def read_p_grid(): ...")
            return _resp(status=404)

        get.side_effect = fake_get
        text = build_inventory_context(self.thread, "Solar API Netzbezug")
        self.assertIn("- Heizungssteuerung", text)
        self.assertIn("P_Grid", text)
        self.assertNotIn("VERWANDTE ANWENDUNG", text)  # eigener Block, siehe build_related_repos
        [related] = build_related_repos(self.thread, "Solar API Netzbezug")
        self.assertEqual((related["status"], related["files"]), ("ok", ["solar/solar_api.py"]))
        self.assertIn("VERWANDTE ANWENDUNG „Heizungssteuerung“", related["text"])
        self.assertIn("def read_p_grid", related["text"])
        self.assertNotIn("- .env", related["text"])
        requested = [c.args[0] for c in get.call_args_list]
        self.assertFalse(any(u.endswith("/raw/.env") for u in requested))

    def test_inventory_can_be_switched_off(self):
        cfg = SystemSettings.get_solo()
        cfg.concept_inventory_enabled = False
        cfg.save()
        self.assertEqual(build_inventory_context(self.thread, "x"), "")
        self.thread.concept_related_application_ids = [str(self.heizung.id)]
        self.assertEqual(build_related_repos(self.thread, "x"), [])

    def test_chosen_repos_reach_the_cli_prompt_and_are_reported(self):
        """Lange Verläufe, großes Inventar: Die gewählten Repos stehen trotzdem im Prompt."""
        apex = Application.objects.create(name="Verzeichnis", git_url=f"{FORGEJO}/team/verzeichnis-apex.git")
        java = Application.objects.create(name="Verzeichnis Java", git_url=f"{FORGEJO}/team/verzeichnis-java.git")
        ohne = Application.objects.create(name="Ohne Repo")
        self.thread.concept_related_application_ids = [str(a.id) for a in (apex, java, ohne)]
        self.thread.save()
        self.project.repo_path = "/srv/repos/beispiel"
        self.project.save()
        cfg = SystemSettings.get_solo()
        cfg.concept_inventory_max_chars = 24000
        cfg.save()
        for i in range(4):
            ThreadConversationMessage.objects.create(thread=self.thread, role="USER", content=f"Runde {i} " + "alt " * 1500)

        def fake_get(url, headers=None, params=None, timeout=None, **kwargs):
            if url.endswith("/infra-inventar/raw/INVENTAR.md"):
                return _resp(text=INVENTAR * 10)
            if url.endswith("/verzeichnis-apex") or url.endswith("/verzeichnis-java"):
                return _resp(data={"default_branch": "main"})
            if "/verzeichnis-apex/git/trees/" in url:
                return _resp(data={"tree": [{"type": "blob", "path": p} for p in ("db/01_datenmodell.sql", "apex/seite.apx")]})
            if "/verzeichnis-java/git/trees/" in url:
                return _resp(data={"tree": [{"type": "blob", "path": "src/main/java/app/entity/System.java"}]})
            if url.endswith("/raw/db/01_datenmodell.sql"):
                return _resp(text="CREATE TABLE system (\n" + "  feld NUMBER,\n" * 900 + "  letztes_feld NUMBER)")
            if url.endswith("/System.java"):
                return _resp(text="@Entity class System { String risikoklasse; }")
            return _resp(status=404)

        with patch("apps.ai_assistant.inventory_context.requests.get", side_effect=fake_get), patch(
            "apps.ai_assistant.repo_context.build_concept_repo_context", return_value="=== REPO-KONTEXT ===\n" + "r" * 60000
        ), patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)), patch(
            "apps.ai_assistant.worker_service.WorkerService.execute_cli",
            return_value={"success": True, "output": "ok", "model": "worker-claude-cli", "duration_ms": 1},
        ) as cli:
            r = self.client.post(
                f"/api/v1/concepts/{self.thread.id}/messages",
                data=json.dumps({"text": "Welche Felder hat die Datenstruktur?"}), content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content)
        prompt = cli.call_args.kwargs["prompt"]
        self.assertLessEqual(len(prompt.encode("utf-8")), 100000)
        self.assertIn("Welche Felder hat die Datenstruktur?", prompt)
        self.assertIn("letztes_feld", prompt)
        self.assertIn("risikoklasse", prompt)
        self.assertIn("- apex/seite.apx", prompt)
        self.assertIn("keinen Datei- oder Shell-Zugriff", prompt)
        self.assertNotIn("selbst", prompt.split("Repo-Prüfregel:")[1].split("Repo-Inhalte")[0])
        self.assertEqual(
            r.json()["job"]["related_repos"],
            [
                {"name": "Verzeichnis", "status": "ok", "reason": "", "files": ["db/01_datenmodell.sql"]},
                {"name": "Verzeichnis Java", "status": "ok", "reason": "", "files": ["src/main/java/app/entity/System.java"]},
                {"name": "Ohne Repo", "status": "no_repo", "reason": "", "files": []},
            ],
        )

    @override_settings(FORGEJO_BASE_URL="http://anderer-host:3030")
    def test_foreign_host_is_refused(self):
        text = build_inventory_context(self.thread, "x")
        self.assertIn("Nicht lesbar", text)

    def test_open_check_points_and_verify_endpoint(self):
        ThreadConversationMessage.objects.create(thread=self.thread, role="ASSISTANT", content=ANSWER)
        points = svc.open_check_points(self.thread)
        self.assertEqual(points[:2], ["Ob am Netzanschluss ein Smart Meter hängt.", "Wie die Home-App angesteuert wird."])
        self.assertIn("Den Repo-Stand konnte ich nicht prüfen, weil der Worker schläft.", points)
        self.assertFalse(any("Codeblock" in p for p in points))

        with patch("apps.projects.concept_router.run_in_background", side_effect=lambda fn, *a: fn(*a)), patch(
            "apps.ai_assistant.worker_service.WorkerService.execute_cli",
            return_value={"success": True, "output": "1. bestätigt", "model": "worker-claude-cli", "duration_ms": 1},
        ) as cli, patch("apps.ai_assistant.inventory_context.requests.get", return_value=_resp(status=404)):
            r = self.client.post(f"/api/v1/concepts/{self.thread.id}/verify-open-points", content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        prompt = cli.call_args.kwargs["prompt"]
        self.assertIn("Prüfauftrag", prompt)
        self.assertIn("Smart Meter", prompt)
        self.assertIn("INVENTAR: ANWENDUNGEN", prompt)
        user_msg = self.thread.conversation.filter(role="USER").last()
        self.assertTrue(user_msg.content.startswith("Prüfauftrag"))

    def test_verify_without_open_points_is_400(self):
        ThreadConversationMessage.objects.create(thread=self.thread, role="ASSISTANT", content="Alles klar, geprüft.")
        r = self.client.post(f"/api/v1/concepts/{self.thread.id}/verify-open-points", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_related_applications_endpoint(self):
        url = f"/api/v1/concepts/{self.thread.id}/related"
        r = self.client.put(url, data=json.dumps({"related_application_ids": [str(self.heizung.id)]}), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["related_application_ids"], [str(self.heizung.id)])
        bad = self.client.put(
            url, data=json.dumps({"related_application_ids": ["00000000-0000-0000-0000-00000000abcd"]}), content_type="application/json"
        )
        self.assertEqual(bad.status_code, 400)
