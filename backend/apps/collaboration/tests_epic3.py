from django.test import TestCase, Client
from config.test_client import ApiReader
from apps.collaboration.models import CollaborationWidget, RoleDocPool, SharedInterfaceMockup


class Epic3CollaborationTests(TestCase):
    def setUp(self):
        self.client = ApiReader()

    def test_widget_creation_and_update(self):
        payload = {
            "widget_type": "CHECKLIST",
            "title": "Abnahme-Kriterien MQTT",
            "content_data": {"items": [{"id": 1, "text": "TLS aktiv", "checked": True}]},
            "author_name": "Morgan",
        }
        import json
        resp = self.client.post("/api/v1/collaboration/widgets", json.dumps(payload), content_type="application/json")
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual(data["title"], "Abnahme-Kriterien MQTT")

    def test_role_doc_pool_and_mockup_simulation(self):
        # Create role doc
        doc = RoleDocPool.objects.create(
            role_type="SOFTWARE_ARCHITECT",
            title="Architekturleitplanken 2026",
            guidelines_markdown="Strikte Schichtenarchitektur, Pydantic V2",
        )
        resp = self.client.get("/api/v1/collaboration/role-docs")
        self.assertEqual(resp.status_code, 200)

        # Create interface mockup
        mock = SharedInterfaceMockup.objects.create(
            name="Inverter Telemetry API",
            endpoint_path="/api/v1/inverter/metrics",
            mock_response_data={"power_w": 4200, "battery_soc": 98},
        )
        resp_mock = self.client.get("/api/v1/collaboration/mockups/simulate/api/v1/inverter/metrics")
        self.assertEqual(resp_mock.status_code, 200)
        self.assertEqual(resp_mock.json()["power_w"], 4200)
