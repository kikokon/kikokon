"""Tests für den idempotenten Markdown-Inventar-Import (`INVENTAR.md`)."""
import json
from pathlib import Path
import tempfile
from django.core.management import call_command
from django.test import TestCase

from apps.projects.inventory_import import apply_inventory, parse_inventory_markdown
from apps.projects.models_applications import Application, ApplicationDependency

# Beispiel-Inventar mit Hardwarenamen (u. a. „iMac“), um die Geräteerkennung zu prüfen.
SAMPLE_INVENTORY_MD = """# Hof-Notfall Inventar

## 1. Geräte im Heimnetz

| Gerät | Adresse | Zweck |
| --- | --- | --- |
| **Raspberry Pi 5** (Prod-Host) | `192.0.2.221` | Zentraler Docker-Host |
| iMac Worker | `192.0.2.183` | KI-Worker & Build-Host |
| FRITZ!Box 7590 | `192.0.2.1` | Router & Firewall |
| USV Keller | – | Notstromversorgung |

## 2. Dienste auf dem Pi 5 (192.0.2.221)

| Dienst | Port | Hinweise |
| --- | --- | --- |
| **Node-RED** | 1880 | Automatisierung |
| **Forgejo** (Git-Server) | 3030 | Git & CI |

## 3. ESP-Platinen & Sensoren

| IP | Ort (MQTT) | Funktion |
| --- | --- | --- |
| 192.0.2.61 | `esp32-heizraum` | Vorlauf-/Rücklauftemperatur |

## 4. Eigene Web-Apps

| Pfad | App | Beschreibung |
| --- | --- | --- |
| `/opt/hof-notfall` | Hof-Notfallportal | Checklisten im Ernstfall |

## 10. Wo Zugangsdaten liegen

| Gerät | Adresse | Zweck |
| --- | --- | --- |
| Vaultwarden-Eintrag | geheim | Darf niemals importiert werden! |
"""


class InventoryImportTests(TestCase):
    def test_parses_devices_services_boards_webapps_and_runs_on(self):
        parsed = parse_inventory_markdown(SAMPLE_INVENTORY_MD)
        names = {a["name"]: a["service_type"] for a in parsed.applications}
        self.assertEqual(names["Raspberry Pi 5"], "SERVER")
        self.assertEqual(names["iMac Worker"], "SERVER")
        self.assertEqual(names["FRITZ!Box 7590"], "NETWORK")
        self.assertEqual(names["USV Keller"], "DEVICE")
        self.assertEqual(names["Node-RED"], "APPLICATION")
        self.assertEqual(names["esp32-heizraum"], "DEVICE")
        self.assertEqual(names["Hof-Notfallportal"], "APPLICATION")
        self.assertIn(("Node-RED", "Raspberry Pi 5", "RUNS_ON"), parsed.dependencies)
        self.assertIn(("Forgejo", "Raspberry Pi 5", "RUNS_ON"), parsed.dependencies)

    def test_skips_credentials_section(self):
        parsed = parse_inventory_markdown(SAMPLE_INVENTORY_MD)
        self.assertNotIn("Vaultwarden-Eintrag", {a["name"] for a in parsed.applications})

    def test_import_twice_is_idempotent_and_keeps_manual_fields(self):
        first = apply_inventory(parse_inventory_markdown(SAMPLE_INVENTORY_MD))
        self.assertGreater(first["created"], 0)
        self.assertEqual(first["dependencies"], 2)

        Application.objects.filter(name="Node-RED").update(
            technical_owner="morgan",
            lifecycle_status="PHASE_OUT",
            criticality="HIGH",
        )
        second = apply_inventory(parse_inventory_markdown(SAMPLE_INVENTORY_MD))
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["dependencies"], 0)

        app = Application.objects.get(name="Node-RED")
        self.assertEqual(app.technical_owner, "morgan")
        self.assertEqual(app.lifecycle_status, "PHASE_OUT")
        self.assertEqual(app.criticality, "HIGH")
        self.assertEqual(Application.objects.filter(name="Node-RED").count(), 1)
        self.assertEqual(ApplicationDependency.objects.count(), 2)

    def test_dry_run_command_and_api_endpoint_write_nothing(self):
        initial_count = Application.objects.count()
        # 1) API-Endpunkt mit dry_run=True
        api_dry = self.client.post(
            "/api/v1/projects/applications/import-markdown",
            data=json.dumps({"markdown_text": SAMPLE_INVENTORY_MD, "dry_run": True}),
            content_type="application/json",
        )
        self.assertEqual(api_dry.status_code, 200)
        self.assertTrue(api_dry.json()["dry_run"])
        self.assertEqual(Application.objects.count(), initial_count)

        # 2) Management-Command mit --dry-run (Datei im Workspace-Temp bzw. data/)
        tmp_dir = Path(__file__).resolve().parents[2] / "data"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".md",
            dir=str(tmp_dir),
            encoding="utf-8",
            delete=False,
        ) as fh:
            fh.write(SAMPLE_INVENTORY_MD)
            tmp_path = Path(fh.name)
        try:
            call_command("import_inventory_markdown", str(tmp_path), dry_run=True)
            self.assertEqual(Application.objects.count(), initial_count)
            call_command("import_inventory_markdown", str(tmp_path))
            self.assertEqual(Application.objects.count(), initial_count + 8)
        finally:
            tmp_path.unlink(missing_ok=True)
