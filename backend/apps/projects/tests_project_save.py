"""Projekt anlegen und bearbeiten: erlaubte Werte und Teil-Aktualisierung."""
from typing import get_args

from django.test import TestCase

from apps.projects.models import Project
from apps.projects.schemas import PortfolioPrioType, ProjectStatusType


class ProjectChoicesTests(TestCase):
    def test_schema_values_match_model_choices(self):
        self.assertEqual(set(get_args(ProjectStatusType)), {v for v, _ in Project.STATUS_CHOICES})
        self.assertEqual(set(get_args(PortfolioPrioType)), {v for v, _ in Project.PORTFOLIO_PRIO_CHOICES})

    def test_create_accepts_every_model_value(self):
        cases = [("status", v) for v, _ in Project.STATUS_CHOICES]
        cases += [("portfolio_prio", v) for v, _ in Project.PORTFOLIO_PRIO_CHOICES]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                res = self.client.post(
                    "/api/v1/projects/", {"name": f"Test {value}", field: value}, content_type="application/json"
                )
                self.assertEqual(res.status_code, 200, res.content)
                self.assertEqual(res.json()[field], value)

    def test_unknown_values_are_rejected_with_field_name(self):
        for field, value in (("status", "PAUSED"), ("status", "COMPLETED"), ("portfolio_prio", "CRITICAL")):
            with self.subTest(field=field, value=value):
                res = self.client.post(
                    "/api/v1/projects/", {"name": "Test", field: value}, content_type="application/json"
                )
                self.assertEqual(res.status_code, 422)
                # Das Frontend liest den Feldnamen aus genau dieser Struktur (utils/apiErrorDetail.ts)
                self.assertEqual(res.json()["detail"][0]["loc"], ["body", "payload", field])


class ProjectPartialUpdateTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Kasse",
            short_key="KASSE",
            description="Alt",
            git_url="https://git.example.org/org/kasse.git",
            repo_path="/srv/repos/eigener-pfad",
            status="OPERATION",
            portfolio_prio="STRATEGIC",
            allocated_budget_sp=120,
            intake_customer_name="po-test",
            intake_needs_summary="Bedarf",
            target_objective="Ziel",
            verify_commands="npm test",
            is_paused=True,
        )

    def put(self, **body):
        res = self.client.put(f"/api/v1/projects/{self.project.id}", body, content_type="application/json")
        self.assertEqual(res.status_code, 200, res.content)
        self.project.refresh_from_db()
        return self.project

    def test_fields_not_sent_keep_their_values(self):
        fields = [
            "short_key", "git_url", "repo_path", "status", "portfolio_prio", "allocated_budget_sp",
            "intake_customer_name", "intake_needs_summary", "target_objective", "verify_commands", "is_paused",
        ]
        before = {f: getattr(self.project, f) for f in fields}
        project = self.put(name="Kasse neu", description="Neu")
        self.assertEqual((project.name, project.description), ("Kasse neu", "Neu"))
        self.assertEqual({f: getattr(project, f) for f in fields}, before)

    def test_sent_values_are_saved_even_if_they_equal_the_default(self):
        project = self.put(
            name="Kasse", status="ACTIVE", portfolio_prio="MEDIUM", allocated_budget_sp=50,
            intake_customer_name="", is_paused=False,
        )
        self.assertEqual(
            (project.status, project.portfolio_prio, project.allocated_budget_sp,
             project.intake_customer_name, project.is_paused),
            ("ACTIVE", "MEDIUM", 50, "", False),
        )

    def test_repo_path_is_derived_only_when_empty(self):
        self.assertEqual(
            self.put(name="Kasse", git_url="https://git.example.org/org/neu.git").repo_path,
            "/srv/repos/eigener-pfad",
        )
        self.assertTrue(self.put(name="Kasse", repo_path="").repo_path.endswith("/neu"))
        self.assertEqual(self.put(name="Kasse", git_url="", repo_path="").repo_path, "")
