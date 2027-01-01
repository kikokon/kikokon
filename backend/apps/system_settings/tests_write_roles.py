"""TW-567 (Befund S3): Explizite Rollenprüfung mit Default-Deny (403) an jedem schreibenden Endpunkt."""
from __future__ import annotations

import json
import uuid
from typing import Dict, Iterable, List, Mapping, Optional
from unittest.mock import patch

from django.test import Client, RequestFactory, TestCase, override_settings
from ninja import Router

from apps.projects.models import Application, Project, ProjectRelease, ProjectStage, ProjectThread
from apps.system_settings.models import RoleProfile
from apps.system_settings.tests_permissions_matrix import (
    AUTH_NONE_EXCEPTIONS,
    DUMMY_UUID,
    EndpointKey,
    RegisteredEndpoint,
    SPOOFED_ADMIN_HEADERS,
    WRITE_PROTECTION_EXEMPTIONS,
    collect_registered_endpoints,
    concrete_api_url,
)
from apps.tasks.models import Task
from config import write_protection
from config.api import RoleEnforcingNinjaAPI, api as kikokon_api
from config.auth import (
    KIKokonAuth,
    ROLE_ADMIN,
    ROLES_PO_ADMIN,
    VALID_ROLES,
    allow_roles,
    get_operation_role_policy,
    role_exempt,
)

PASSWORD = "-".join(("sicheres", "passwort"))

# Ausdrückliche Ausnahmeliste für schreibende Endpunkte ohne Rollenbindung (nur mit Begründung).
ROLE_EXEMPT_WRITE_ENDPOINTS: Dict[EndpointKey, str] = {
    **{k: v for k, v in AUTH_NONE_EXCEPTIONS.items() if k[0] not in write_protection.SAFE_METHODS},
    **WRITE_PROTECTION_EXEMPTIONS,
}


def assert_all_write_endpoints_declare_roles(
    endpoints: Iterable[RegisteredEndpoint],
    exempt_writes: Mapping[EndpointKey, str],
) -> int:
    """Prüft, dass jeder schreibende Endpunkt entweder erlaubte Rollen oder eine begründete Ausnahme trägt."""
    missing_roles: List[str] = []
    invalid_roles: List[str] = []
    unexpected_exempt: List[str] = []
    missing_exempt_marker: List[str] = []
    missing_reasons: List[str] = []
    discovered_exempt = set()
    checked_writes = 0

    for ep in endpoints:
        if not ep.is_write:
            continue
        checked_writes += 1
        allowed, exempt_reason = get_operation_role_policy(ep.operation.view_func)

        if exempt_reason is not None:
            discovered_exempt.add(ep.key)
            if ep.key not in exempt_writes:
                unexpected_exempt.append(f"{ep.method} {ep.path} ({ep.view_name}): @role_exempt ohne Eintrag in Ausnahmeliste")
            elif not str(exempt_writes[ep.key]).strip() or not exempt_reason.strip():
                missing_reasons.append(f"{ep.method} {ep.path} ({ep.view_name})")
            continue

        if ep.key in exempt_writes:
            missing_exempt_marker.append(f"{ep.method} {ep.path} ({ep.view_name}): in Ausnahmeliste, aber kein @role_exempt")
            continue

        if not allowed:
            missing_roles.append(f"{ep.method} {ep.path} ({ep.view_name})")
            continue

        unknown = set(allowed) - VALID_ROLES
        if unknown:
            invalid_roles.append(f"{ep.method} {ep.path}: ungültige Rollen {sorted(unknown)}")

    stale_exempt = sorted(set(exempt_writes.keys()) - discovered_exempt)

    errors: List[str] = []
    if missing_roles:
        errors.append("Schreibende Endpunkte ohne ausdrückliche Rollenangabe (@allow_roles):\n  " + "\n  ".join(missing_roles))
    if invalid_roles:
        errors.append("Schreibende Endpunkte mit ungültigen Rollen:\n  " + "\n  ".join(invalid_roles))
    if unexpected_exempt:
        errors.append("Undokumentierte @role_exempt-Endpunkte:\n  " + "\n  ".join(unexpected_exempt))
    if missing_exempt_marker:
        errors.append("Ausnahmen ohne @role_exempt-Markierung am Endpunkt:\n  " + "\n  ".join(missing_exempt_marker))
    if missing_reasons:
        errors.append("Ausnahmen ohne Begründung:\n  " + "\n  ".join(missing_reasons))
    if stale_exempt:
        errors.append(f"Veraltete Einträge in ROLE_EXEMPT_WRITE_ENDPOINTS: {stale_exempt}")

    if errors:
        raise AssertionError("\n".join(errors))
    return checked_writes


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
class WriteRoleDefaultDenyAndAuditTests(TestCase):
    """Prüft Default-Deny (403 ohne Rollenangabe) sowie die vollständige Routen-Abdeckung."""

    @classmethod
    def setUpTestData(cls):
        write_protection.complete_initial_setup("admin", PASSWORD)
        write_protection.set_enabled(True)
        cls.admin_token = write_protection.create_token("Audit-Admin", created_by="admin", role="ADMIN")["token"]
        cls.dev_token = write_protection.create_token("Audit-Dev", created_by="admin", role="DEVELOPER")["token"]

    def test_all_registered_write_endpoints_declare_explicit_roles_or_documented_exemption(self):
        endpoints = collect_registered_endpoints(kikokon_api)
        checked = assert_all_write_endpoints_declare_roles(endpoints, ROLE_EXEMPT_WRITE_ENDPOINTS)
        self.assertGreater(checked, 200)

    def test_write_endpoint_without_roles_is_denied_403_even_for_admin_and_fails_audit(self):
        sample = RoleEnforcingNinjaAPI(urls_namespace="s3_default_deny", auth=KIKokonAuth())
        sub = Router()

        @sub.post("/undeclared")
        def undeclared_write(request):
            return {"ok": True}

        @sub.post("/admin-only")
        @allow_roles(ROLE_ADMIN)
        def admin_only_write(request):
            return {"ok": True}

        @sub.post("/exempt-hook", auth=None)
        @role_exempt("Test-Webhook mit eigener Signaturprüfung")
        def exempt_hook(request):
            return {"ok": True}

        sample.add_router("/demo", sub)
        endpoints = collect_registered_endpoints(sample)

        # 1. Audit-Test muss wegen /demo/undeclared rot werden
        with self.assertRaisesRegex(AssertionError, "/demo/undeclared"):
            assert_all_write_endpoints_declare_roles(
                endpoints,
                {("POST", "/demo/exempt-hook"): "Test-Webhook mit eigener Signaturprüfung"},
            )

        # 2. Laufzeit-Default-Deny: Selbst ADMIN bekommt 403 auf /demo/undeclared!
        factory = RequestFactory()
        by_key = {ep.key: ep for ep in endpoints}

        undeclared_op = by_key[("POST", "/demo/undeclared")].operation
        req_admin = factory.post(
            "/demo/undeclared",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_token}",
        )
        res_undeclared = undeclared_op.run(req_admin)
        self.assertEqual(res_undeclared.status_code, 403, res_undeclared.content)

        # 3. Deklarierter ADMIN-Endpunkt: DEVELOPER -> 403, ADMIN -> 200
        admin_op = by_key[("POST", "/demo/admin-only")].operation
        req_dev = factory.post(
            "/demo/admin-only",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.dev_token}",
        )
        self.assertEqual(admin_op.run(req_dev).status_code, 403)
        req_admin_ok = factory.post(
            "/demo/admin-only",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_token}",
        )
        self.assertEqual(admin_op.run(req_admin_ok).status_code, 200)

        # 4. Explizit ausgenommener Endpunkt (@role_exempt) läuft ohne 403 durch
        exempt_op = by_key[("POST", "/demo/exempt-hook")].operation
        req_hook = factory.post("/demo/exempt-hook", data="{}", content_type="application/json")
        self.assertEqual(exempt_op.run(req_hook).status_code, 200)


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class S3SensitiveEndpointRoleEnforcementTests(TestCase):
    """End-to-End HTTP-Tests für alle in Befund S3 genannten kritischen Endpunkte."""

    @classmethod
    def setUpTestData(cls):
        write_protection.complete_initial_setup("admin", PASSWORD)
        write_protection.set_enabled(True)
        cls.tokens = {
            role: write_protection.create_token(f"S3-{role}", created_by="admin", role=role)["token"]
            for role in ("ADMIN", "PRODUCT_OWNER", "ARCHITECT", "OPERATOR", "SECURITY", "DEVELOPER")
        }
        RoleProfile.objects.get_or_create(
            key="OPERATOR",
            defaults={"label": "Infrastruktur/Betrieb", "start_route": "/", "hidden_routes": []},
        )

    def _headers(self, role: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.tokens[role]}",
            **SPOOFED_ADMIN_HEADERS,
        }

    def _call(self, method: str, url: str, role: str, body: Optional[dict] = None):
        payload = json.dumps(body if body is not None else {}) if method not in write_protection.SAFE_METHODS else ""
        return Client().generic(
            method,
            url,
            data=payload,
            content_type="application/json",
            headers=self._headers(role),
        )

    def test_developer_and_non_po_cannot_delete_project_or_thread(self):
        project = Project.objects.create(name="S3-Delete-Projekt")
        thread = ProjectThread.objects.create(project=project, title="S3-Delete-Thread")

        for forbidden in ("DEVELOPER", "ARCHITECT", "OPERATOR", "SECURITY"):
            with self.subTest(role=forbidden):
                res_thread = self._call("DELETE", f"/api/v1/projects/{project.id}/threads/{thread.id}", forbidden)
                self.assertEqual(res_thread.status_code, 403, res_thread.content)
                res_proj = self._call("DELETE", f"/api/v1/projects/{project.id}", forbidden)
                self.assertEqual(res_proj.status_code, 403, res_proj.content)

        self.assertTrue(Project.objects.filter(id=project.id).exists())
        self.assertTrue(ProjectThread.objects.filter(id=thread.id).exists())

        # PRODUCT_OWNER darf Thread und Projekt löschen
        self.assertEqual(
            self._call("DELETE", f"/api/v1/projects/{project.id}/threads/{thread.id}", "PRODUCT_OWNER").status_code,
            200,
        )
        self.assertEqual(
            self._call("DELETE", f"/api/v1/projects/{project.id}", "PRODUCT_OWNER").status_code,
            200,
        )
        self.assertFalse(Project.objects.filter(id=project.id).exists())

    def test_deploy_promote_merge_and_rollback_require_admin_or_product_owner(self):
        project = Project.objects.create(name="S3-Release-Projekt")
        app = Application.objects.create(name="S3-App")
        stage = ProjectStage.objects.create(project=project, name="prod", stage_type="production", role="PROD")
        app_stage = ProjectStage.objects.create(application=app, name="app-prod", stage_type="production", role="PROD")
        release = ProjectRelease.objects.create(project=project, version="1.0.0", title="Release 1")
        app_release = ProjectRelease.objects.create(application=app, version="1.0.1", title="App-Release 1")
        task = Task.objects.create(project=project, release=release, title="S3-Task", status="REVIEW")

        po_or_admin_cases = [
            ("POST", f"/api/v1/projects/{project.id}/releases/{release.id}/deploy", {"stage_id": str(stage.id)}),
            ("POST", f"/api/v1/projects/{project.id}/stages/{stage.id}/deploy", {}),
            ("POST", f"/api/v1/projects/applications/{app.id}/releases/{app_release.id}/deploy", {"stage_id": str(app_stage.id)}),
            ("POST", f"/api/v1/projects/applications/{app.id}/stages/{app_stage.id}/deploy", {}),
            ("POST", "/api/v1/cicd/deploy", {}),
            ("POST", f"/api/v1/projects/{project.id}/releases/{release.id}/merge", {}),
            ("POST", f"/api/v1/projects/applications/{app.id}/releases/{app_release.id}/merge", {}),
            ("POST", f"/api/v1/ai/worker/worktree/{task.id}/pr/merge", {}),
            ("POST", f"/api/v1/projects/{project.id}/releases/{release.id}/rollback", {"confirm": True}),
            ("POST", f"/api/v1/container/stages/{stage.id}/rollback", {}),
            ("DELETE", f"/api/v1/projects/{project.id}/releases/{release.id}", None),
            ("DELETE", f"/api/v1/projects/{project.id}/stages/{stage.id}", None),
        ]

        for method, url, body in po_or_admin_cases:
            for forbidden in ("DEVELOPER", "ARCHITECT", "OPERATOR", "SECURITY"):
                with self.subTest(endpoint=f"{method} {url}", role=forbidden):
                    res = self._call(method, url, forbidden, body)
                    self.assertEqual(res.status_code, 403, f"{method} {url} als {forbidden}: {res.content}")

        # PRODUCT_OWNER und ADMIN passieren die Rollenprüfung (kein 401/403)
        for allowed in ("PRODUCT_OWNER", "ADMIN"):
            for method, url, body in (
                ("POST", "/api/v1/cicd/deploy", {}),
                ("POST", f"/api/v1/projects/{project.id}/releases/{release.id}/merge", {}),
                ("POST", f"/api/v1/projects/{project.id}/releases/{release.id}/deploy", {"stage_id": str(stage.id)}),
            ):
                with self.subTest(endpoint=f"{method} {url}", role=allowed):
                    res = self._call(method, url, allowed, body)
                    self.assertNotIn(res.status_code, (401, 403), f"{method} {url} als {allowed}: {res.content}")

    def test_credentials_tokens_and_settings_are_admin_only(self):
        project = Project.objects.create(name="S3-Creds-Projekt")
        stage = ProjectStage.objects.create(project=project, name="apex-test", stage_type="staging", deploy_kind="apex")

        admin_only_cases = [
            ("POST", f"/api/v1/apex/stages/{stage.id}/credentials", {}),
            ("DELETE", f"/api/v1/apex/stages/{stage.id}/credentials", None),
            ("POST", f"/api/v1/container/stages/{stage.id}/secrets", {}),
            ("DELETE", f"/api/v1/container/stages/{stage.id}/secrets", None),
            ("PUT", f"/api/v1/container/stages/{stage.id}", {}),
            ("POST", "/api/v1/auth/tokens", {"name": "Probe", "role": "DEVELOPER"}),
            ("DELETE", "/api/v1/auth/tokens/nonexistent", None),
            ("POST", "/api/v1/auth/protection", {"enabled": True}),
            ("PUT", "/api/v1/settings/", {"ui_polling_seconds": 30}),
            ("POST", "/api/v1/settings/reset", {}),
            ("DELETE", "/api/v1/settings/logs", None),
            ("PUT", "/api/v1/settings/role-profiles/OPERATOR", {"label": "Betrieb", "start_route": "/", "hidden_routes": []}),
        ]

        for method, url, body in admin_only_cases:
            for forbidden in ("DEVELOPER", "ARCHITECT", "PRODUCT_OWNER", "OPERATOR", "SECURITY"):
                with self.subTest(endpoint=f"{method} {url}", role=forbidden):
                    res = self._call(method, url, forbidden, body)
                    self.assertEqual(res.status_code, 403, f"{method} {url} als {forbidden}: {res.content}")

        # ADMIN passiert die Rollenprüfung (kein 401/403)
        for method, url, body in admin_only_cases:
            with self.subTest(endpoint=f"{method} {url}", role="ADMIN"):
                res = self._call(method, url, "ADMIN", body)
                self.assertNotIn(res.status_code, (401, 403), f"{method} {url} als ADMIN: {res.content}")

    def test_existing_developer_token_can_still_perform_normal_task_writes(self):
        created = self._call("POST", "/api/v1/tasks", "DEVELOPER", {"title": "S3-Dev-Task"})
        self.assertEqual(created.status_code, 201, created.content)
        task_id = created.json()["id"]
        updated = self._call("PUT", f"/api/v1/tasks/{task_id}", "DEVELOPER", {"title": "S3-Dev-Task-2"})
        self.assertEqual(updated.status_code, 200, updated.content)
        deleted = self._call("DELETE", f"/api/v1/tasks/{task_id}", "DEVELOPER")
        self.assertEqual(deleted.status_code, 200, deleted.content)
