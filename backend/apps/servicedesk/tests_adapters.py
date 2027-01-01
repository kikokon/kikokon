"""TW-426: Tests für die allgemeine Ticketsystem-Schnittstelle, Adapter und Zustands-Migration."""
from __future__ import annotations

import importlib
import io
import json
from typing import Any, Dict, Mapping, Optional

from django.core.management import call_command
from config.test_client import ApiReader
from django.db import migrations
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings

from apps.projects.models import Project
from apps.servicedesk.adapters import (
    GenericJsonTicketAdapter,
    IncomingTicketData,
    InvalidTicketPayloadError,
    TicketSystemAdapter,
    UnknownTicketAdapterError,
    get_ticket_adapter,
    list_ticket_adapters,
)
from apps.servicedesk.adapters.optional import discover_optional_adapters
from apps.servicedesk.models import ServiceDeskTicket
from apps.tasks.models import Task


class TicketAdapterUnitTests(SimpleTestCase):
    def test_registry_exposes_generic_adapter_first_and_aliases(self):
        adapters = list_ticket_adapters()
        ids = [a.adapter_id for a in adapters]
        self.assertEqual(ids[0], "generic")

        self.assertIsInstance(get_ticket_adapter("generic"), GenericJsonTicketAdapter)
        self.assertIsInstance(get_ticket_adapter("generic-json"), GenericJsonTicketAdapter)
        self.assertIsInstance(get_ticket_adapter("JSON"), GenericJsonTicketAdapter)

        with self.assertRaises(UnknownTicketAdapterError):
            get_ticket_adapter("unbekanntes-system")

    def test_generic_json_adapter_parses_canonical_and_alternate_keys(self):
        adapter = GenericJsonTicketAdapter()

        canonical = adapter.parse_webhook(
            {
                "external_ticket_id": "SUP-100",
                "title": "Export bricht ab",
                "description": "Fehler 500 beim CSV-Export.",
                "submitter_email": "alice@example.org",
                "ticket_type": "CHANGE_REQUEST",
                "severity": "1_CRITICAL",
                "target_route": "/projects",
                "prefilled_state": {"tab": "export"},
                "auto_reproduce_with_ai": False,
            }
        )
        self.assertEqual(canonical.external_ticket_id, "SUP-100")
        self.assertEqual(canonical.submitter_email, "alice@example.org")
        self.assertEqual(canonical.ticket_type, "CHANGE_REQUEST")
        self.assertEqual(canonical.severity, "1_CRITICAL")
        self.assertEqual(canonical.target_route, "/projects")
        self.assertEqual(canonical.prefilled_state, {"tab": "export"})
        self.assertFalse(canonical.auto_reproduce_with_ai)

        alternate = adapter.parse_webhook(
            {
                "ticket_id": "ZAM-2026-9",
                "subject": "Anmeldung hängt",
                "body": "Timeout nach 30 Sekunden.",
                "reporter": {"email": "bob@example.org"},
                "type": "bug",
                "priority": "high",
                "url": "/settings",
                "metadata": {"queue": "first-level"},
            }
        )
        self.assertEqual(alternate.external_ticket_id, "ZAM-2026-9")
        self.assertEqual(alternate.title, "Anmeldung hängt")
        self.assertEqual(alternate.description, "Timeout nach 30 Sekunden.")
        self.assertEqual(alternate.submitter_email, "bob@example.org")
        self.assertEqual(alternate.ticket_type, "INCIDENT")
        self.assertEqual(alternate.severity, "2_HIGH")
        self.assertEqual(alternate.target_route, "/settings")
        self.assertEqual(alternate.prefilled_state, {"queue": "first-level"})
        self.assertTrue(alternate.auto_reproduce_with_ai)

    def test_generic_json_adapter_rejects_invalid_payloads(self):
        adapter = GenericJsonTicketAdapter()

        with self.assertRaises(InvalidTicketPayloadError):
            adapter.parse_webhook({"title": "Ohne ID", "description": "Text"})

        with self.assertRaises(InvalidTicketPayloadError):
            adapter.parse_webhook({"external_ticket_id": "T-1", "title": "Ohne Beschreibung"})

        with self.assertRaises(InvalidTicketPayloadError):
            adapter.parse_webhook(
                {
                    "external_ticket_id": "T-2",
                    "title": "Ungültige Projekt-UUID",
                    "description": "Text",
                    "project_id": "keine-uuid",
                }
            )

        with self.assertRaises(InvalidTicketPayloadError):
            adapter.parse_webhook(
                {
                    "external_ticket_id": "T-3",
                    "title": "Falscher Kontexttyp",
                    "description": "Text",
                    "metadata": ["keine-map"],
                }
            )

    def test_adapters_provide_neutral_examples_and_status_notifications(self):
        for adapter in list_ticket_adapters():
            example = adapter.example_payload()
            parsed = adapter.parse_webhook(example)
            self.assertTrue(parsed.external_ticket_id)
            self.assertIn("example.org", json.dumps(example))

            note = adapter.build_status_notification(parsed.external_ticket_id, "RESOLVED", "Behoben")
            self.assertEqual(note["external_ticket_id"], parsed.external_ticket_id)
            self.assertEqual(note["status"], "RESOLVED")
            self.assertEqual(note["adapter"], adapter.adapter_id)

    def test_custom_adapter_can_implement_interface(self):
        class MinimalCustomAdapter(TicketSystemAdapter):
            adapter_id = "custom-demo"
            display_name = "Custom Demo"
            description = "Minimaler Test-Adapter"

            def parse_webhook(
                self,
                payload: Mapping[str, Any],
                headers: Optional[Mapping[str, str]] = None,
            ) -> IncomingTicketData:
                return IncomingTicketData(
                    external_ticket_id=str(payload["key"]),
                    title=str(payload["summary"]),
                    description=str(payload["details"]),
                    source_system=self.adapter_id,
                )

            def example_payload(self) -> Dict[str, Any]:
                return {"key": "CUST-1", "summary": "Demo", "details": "Beschreibung"}

        custom = MinimalCustomAdapter()
        parsed = custom.parse_webhook(custom.example_payload())
        self.assertEqual(parsed.external_ticket_id, "CUST-1")
        self.assertEqual(custom.format_task_title(parsed), "🎫 CUST-1: Demo")
        self.assertEqual(custom.webhook_path(), "/api/v1/servicedesk/webhook/custom-demo")


class TicketModelAndStateOnlyMigrationTests(TestCase):
    def test_external_ticket_id_keeps_existing_db_column_and_legacy_alias(self):
        field = ServiceDeskTicket._meta.get_field("external_ticket_id")
        self.assertEqual(field.column, "helix_ticket_id")

        ticket = ServiceDeskTicket.objects.create(
            external_ticket_id="GEN-DB-1",
            title="Allgemeines Ticket",
            description="Speichert in bestehender Spalte.",
        )
        self.assertEqual(ticket.external_ticket_id, "GEN-DB-1")
        self.assertEqual(ticket.helix_ticket_id, "GEN-DB-1")

        # Legacy-Filter & get_or_create funktionieren weiter
        found = ServiceDeskTicket.objects.get(helix_ticket_id="GEN-DB-1")
        self.assertEqual(found.id, ticket.id)

        got, created = ServiceDeskTicket.objects.get_or_create(
            helix_ticket_id="GEN-DB-1",
            defaults={"title": "Ignoriert", "description": "Ignoriert"},
        )
        self.assertFalse(created)
        self.assertEqual(got.id, ticket.id)

        ticket.helix_ticket_id = "GEN-DB-2"
        ticket.save(update_fields=["helix_ticket_id"])
        ticket.refresh_from_db()
        self.assertEqual(ticket.external_ticket_id, "GEN-DB-2")

    def test_no_pending_migrations_for_servicedesk(self):
        out = io.StringIO()
        call_command("makemigrations", "servicedesk", "--check", "--dry-run", stdout=out)
        self.assertIn("No changes detected", out.getvalue())


class StateOnlyMigrationSqlTests(TransactionTestCase):
    def test_state_only_migration_performs_no_database_schema_changes(self):
        mig_module = importlib.import_module(
            "apps.servicedesk.migrations.0003_external_ticket_id_state_only"
        )
        ops = mig_module.Migration.operations
        self.assertEqual(len(ops), 1)
        self.assertIsInstance(ops[0], migrations.SeparateDatabaseAndState)
        self.assertEqual(ops[0].database_operations, [])

        out = io.StringIO()
        call_command("sqlmigrate", "servicedesk", "0003", stdout=out)
        sql_lines = [
            line.strip()
            for line in out.getvalue().splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        # Nur Transaktionsrahmen (BEGIN/COMMIT), keinerlei ALTER/CREATE/DROP DDL
        self.assertFalse(
            any(
                line.upper().startswith(("ALTER ", "CREATE ", "DROP ", "RENAME "))
                for line in sql_lines
            ),
            f"Unerwartete DDL-Anweisungen in Zustands-Migration 0003: {sql_lines}",
        )


class GenericAdapterWebhookApiTests(TestCase):
    def setUp(self):
        self.client = ApiReader()
        self.project = Project.objects.create(name="Portal", is_self=True)

    def test_list_adapters_endpoint_returns_generic_with_webhook_path(self):
        resp = self.client.get("/api/v1/servicedesk/adapters")
        self.assertEqual(resp.status_code, 200)
        adapters = {item["id"]: item for item in resp.json()}
        self.assertIn("generic", adapters)
        self.assertEqual(adapters["generic"]["webhook_path"], "/api/v1/servicedesk/webhook/generic")
        for adapter_id, item in adapters.items():
            self.assertEqual(item["webhook_path"], f"/api/v1/servicedesk/webhook/{adapter_id}")

    def test_generic_json_webhook_creates_ticket_and_task_idempotently(self):
        payload = {
            "ticket_id": "SUP-2026-77",
            "subject": "PDF-Export liefert leere Seite",
            "body": "Beim Drucken der Übersicht entsteht eine leere PDF-Datei.",
            "reporter": {"email": "melder@example.org"},
            "type": "incident",
            "priority": "high",
            "project_id": str(self.project.id),
            "url": "/projects",
            "metadata": {"origin": "webform"},
            "auto_reproduce_with_ai": False,
        }
        with override_settings(WEBHOOK_SECRET="generic-test-secret"):
            first = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps(payload),
                content_type="application/json",
                headers={"X-Webhook-Secret": "generic-test-secret"},
            )
            self.assertEqual(first.status_code, 201, first.content)
            data = first.json()
            self.assertEqual(data["external_ticket_id"], "SUP-2026-77")
            self.assertEqual(data["helix_ticket_id"], "SUP-2026-77")
            self.assertEqual(data["submitter_email"], "melder@example.org")
            self.assertEqual(data["severity"], "2_HIGH")
            self.assertEqual(data["deep_link_target_route"], "/projects")
            self.assertEqual(data["deep_link_prefilled_state"], {"origin": "webform"})
            self.assertIsNotNone(data["created_task_id"])

            task = Task.objects.get(id=data["created_task_id"])
            self.assertEqual(task.priority, "HIGH")
            self.assertIn("SUP-2026-77", task.title)
            self.assertIn("generic", task.tags)
            self.assertIn("sup-2026-77", task.tags)

            # Zweite Zustellung (auch über Alias generic-json) bleibt idempotent
            second = self.client.post(
                "/api/v1/servicedesk/webhook/generic-json",
                json.dumps({**payload, "subject": "PDF-Export liefert leere Seite (Update)"}),
                content_type="application/json",
                headers={"X-Webhook-Secret": "generic-test-secret"},
            )
            self.assertEqual(second.status_code, 201, second.content)
            self.assertEqual(second.json()["id"], data["id"])
            self.assertEqual(second.json()["created_task_id"], data["created_task_id"])
            self.assertEqual(ServiceDeskTicket.objects.count(), 1)
            self.assertEqual(Task.objects.count(), 1)

    def test_generic_webhook_returns_404_for_unknown_adapter_and_422_for_invalid_payload(self):
        with override_settings(WEBHOOK_SECRET="generic-test-secret"):
            unknown = self.client.post(
                "/api/v1/servicedesk/webhook/unknown-system",
                json.dumps({"external_ticket_id": "X-1", "title": "T", "description": "D"}),
                content_type="application/json",
                headers={"X-Webhook-Secret": "generic-test-secret"},
            )
            self.assertEqual(unknown.status_code, 404)

            invalid = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps({"title": "Ohne Ticket-ID"}),
                content_type="application/json",
                headers={"X-Webhook-Secret": "generic-test-secret"},
            )
            self.assertEqual(invalid.status_code, 422)

    def test_generic_endpoint_requires_secret_and_accepts_flat_payload(self):
        """TW-508: Jedes Ticketsystem spricht über /webhook/{adapter} mit KIKokon."""
        payload = {
            "external_ticket_id": "INC000778899",
            "title": "Anmeldung schlägt fehl",
            "description": "HTTP 502 nach Timeout",
            "severity": "2_HIGH",
            "ticket_type": "CHANGE_REQUEST",
            "prefilled_state": {"tab": "login"},
            "auto_reproduce_with_ai": False,
        }
        with override_settings(WEBHOOK_SECRET="generic-flat-secret"):
            denied = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps(payload),
                content_type="application/json",
                headers={"X-Webhook-Secret": "falsch"},
            )
            self.assertEqual(denied.status_code, 401)
            self.assertEqual(ServiceDeskTicket.objects.count(), 0)
            resp = self.client.post(
                "/api/v1/servicedesk/webhook/generic",
                json.dumps(payload),
                content_type="application/json",
                headers={"X-Webhook-Secret": "generic-flat-secret"},
            )
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.json()
        self.assertEqual(data["external_ticket_id"], "INC000778899")
        # Abwärtskompatibles Antwortfeld für bestehende Clients
        self.assertEqual(data["helix_ticket_id"], "INC000778899")
        self.assertEqual(data["ticket_type"], "CHANGE_REQUEST")
        self.assertEqual(data["severity"], "2_HIGH")
        self.assertEqual(data["deep_link_prefilled_state"], {"tab": "login"})


class OptionalAdapterDiscoveryTests(SimpleTestCase):
    """TW-508: Produktspezifische Adapter liegen optional im Paket ``adapters.optional``."""

    def _package(self, tmp, files):
        import sys
        import types
        from pathlib import Path

        root = Path(tmp) / "tw508_optional_pkg"
        root.mkdir()
        (root / "__init__.py").write_text("", encoding="utf-8")
        for name, content in files.items():
            (root / name).write_text(content, encoding="utf-8")
        sys.path.insert(0, tmp)
        self.addCleanup(sys.path.remove, tmp)
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules) if k.startswith("tw508_optional_pkg")])
        return importlib.import_module("tw508_optional_pkg")

    def test_discovers_adapters_and_skips_broken_or_private_modules(self):
        import tempfile

        adapter_module = (
            "from apps.servicedesk.adapters.generic_json import GenericJsonTicketAdapter\n"
            "class Demo(GenericJsonTicketAdapter):\n"
            "    adapter_id = 'demo-desk'\n"
            "    aliases = ()\n"
            "ADAPTERS = [Demo()]\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            package = self._package(tmp, {
                "demo.py": adapter_module,
                "broken.py": "raise RuntimeError('kaputt')\n",
                "_hidden.py": "raise RuntimeError('nicht laden')\n",
                "tests_demo.py": "raise RuntimeError('nicht laden')\n",
            })
            with self.assertLogs("apps.servicedesk.adapters.optional", level="ERROR") as logs:
                found = discover_optional_adapters(package)
        self.assertEqual([a.adapter_id for a in found], ["demo-desk"])
        self.assertIn("broken", "\n".join(logs.output))

    def test_missing_optional_modules_leave_only_neutral_adapters(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            package = self._package(tmp, {})
            self.assertEqual(discover_optional_adapters(package), [])


class ExternalTaskTagTests(TestCase):
    """TW-508: Tags registrierter Adapter markieren Tasks als externe Inhalte für den KI-Prompt."""

    def test_adapter_ids_aliases_and_service_desk_tags_count_as_external(self):
        from apps.ai_assistant.prompt_data import is_external_task

        project = Project.objects.create(name="Tags")
        for tags, expected in (
            (["generic"], True),
            (["generic-json"], True),
            (["service-desk"], True),
            (["vorschau-feedback"], True),
            (["feature"], False),
        ):
            with self.subTest(tags=tags):
                task = Task.objects.create(project=project, title=f"T {tags}", tags=tags)
                self.assertEqual(is_external_task(task), expected)


class TicketWebhookReadmeTests(SimpleTestCase):
    """TW-508: Die Doku beschreibt die Anbindung beliebiger Ticketsysteme, beide READMEs führen hin."""

    def test_readmes_document_generic_ticket_webhook(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        for name in ("README.de.md", "README.md"):
            with self.subTest(readme=name):
                self.assertIn("](docs/bedienung/ticketsysteme.md)", (root / name).read_text(encoding="utf-8"))
        guide = (root / "docs" / "bedienung" / "ticketsysteme.md").read_text(encoding="utf-8")
        for fragment in (
            "/api/v1/servicedesk/webhook/<kennung>",
            "/api/v1/servicedesk/webhook/generic",
            "X-Webhook-Secret",
            '"external_ticket_id"',
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, guide)
