"""Abhängigkeitskarte: alle Abhängigkeiten des Katalogs in einem Abruf."""
from django.db import connection
from config.test_client import ApiReader
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.projects.models_applications import Application, ApplicationDependency

URL = "/api/v1/projects/applications/dependencies"


class DependencyMapTests(TestCase):
    client_class = ApiReader

    def setUp(self):
        self.shop = Application.objects.create(name="Shop")
        self.idp = Application.objects.create(name="Keycloak")
        self.pi = Application.objects.create(name="Raspberry Pi")
        ApplicationDependency.objects.create(source=self.shop, target=self.idp, kind="AUTHENTICATES_VIA")
        ApplicationDependency.objects.create(source=self.shop, target=self.pi, kind="RUNS_ON", status="PROPOSED")
        ApplicationDependency.objects.create(source=self.idp, target=self.pi, kind="RUNS_ON", status="REJECTED")

    def test_lists_every_dependency_with_names(self):
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        rows = [(d["source_name"], d["target_name"], d["kind"], d["status"]) for d in res.json()]
        self.assertEqual(rows, [
            ("Keycloak", "Raspberry Pi", "RUNS_ON", "REJECTED"),
            ("Shop", "Keycloak", "AUTHENTICATES_VIA", "CONFIRMED"),
            ("Shop", "Raspberry Pi", "RUNS_ON", "PROPOSED"),
        ])

    def test_filters_by_status(self):
        self.assertEqual(len(self.client.get(f"{URL}?status=confirmed").json()), 1)
        self.assertEqual(self.client.get(f"{URL}?status=UNBEKANNT").json(), [])

    def test_static_route_does_not_shadow_the_detail_routes(self):
        self.assertEqual(self.client.get(f"/api/v1/projects/applications/{self.shop.id}").json()["name"], "Shop")
        self.assertEqual(len(self.client.get(f"/api/v1/projects/applications/{self.shop.id}/dependencies").json()["outgoing"]), 2)

    def test_query_count_does_not_grow_with_the_catalog(self):
        with CaptureQueriesContext(connection) as small:
            self.client.get(URL)
        for i in range(20):
            app = Application.objects.create(name=f"Dienst {i}")
            ApplicationDependency.objects.create(source=app, target=self.pi, kind="RUNS_ON")
        with CaptureQueriesContext(connection) as large:
            self.assertEqual(len(self.client.get(URL).json()), 23)
        self.assertEqual(len(large), len(small))
