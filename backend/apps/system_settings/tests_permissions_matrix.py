"""TW-391: Rechte-Matrix als automatischer Test für alle registrierten API-Endpunkte.

Zählt alle Endpunkte dynamisch aus `config.api` auf (keine handgepflegte Endpunktliste),
erzwingt eine ausdrückliche Ausnahmeliste mit Begründung für jeden Endpunkt mit `auth=None`
(sowie Schreibschutz-Ausnahmen in `config.write_protection.EXEMPT_SUFFIXES`) und prüft
bei eingeschaltetem Schreibschutz die Fälle:
- ohne Anmeldung (anonym)
- Token DEVELOPER
- Token ADMIN

Ein neuer Endpunkt ohne Auth-Prüfung bzw. ohne begründeten Eintrag in der Ausnahmeliste
macht den Test automatisch rot.
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple
from unittest.mock import patch

from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import Resolver404, resolve
from django.utils import timezone
from ninja import NinjaAPI
from ninja.operation import Operation
from ninja.utils import normalize_path

from apps.projects.models import Project, ProjectThread
from apps.system_settings.models import RoleProfile
from apps.tasks.models import Task
from config import write_protection
from config.api import api as threadweaver_api
from config.auth import KIKokonAuth

EndpointKey = Tuple[str, str]

PASSWORD = "sicheres-passwort"
DUMMY_UUID = str(uuid.UUID("00000000-0000-0000-0000-000000000001"))
PATH_PARAM_RE = re.compile(r"\{([^}]+)\}")
KNOWN_HTTP_METHODS: Set[str] = {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}

SPOOFED_ADMIN_HEADERS = {
    "X-KIKokon-User": "admin",
    "X-KIKokon-Role": "ADMIN",
    "X-Forwarded-User": "admin",
    "X-Forwarded-Role": "ADMIN",
    "X-Forwarded-Groups": "tw-admins",
}
SPOOFED_DEV_HEADERS = {
    "X-KIKokon-User": "guest",
    "X-KIKokon-Role": "DEVELOPER",
}


@dataclass(frozen=True)
class RegisteredEndpoint:
    method: str
    path: str
    operation: Operation
    expected_url_names: Tuple[str, ...]
    view_name: str
    has_auth: bool

    @property
    def key(self) -> EndpointKey:
        return (self.method, self.path)

    @property
    def is_write(self) -> bool:
        return self.method not in write_protection.SAFE_METHODS

    @property
    def api_path(self) -> str:
        return f"/api/v1{self.path}"


# ---------------------------------------------------------------------------
# Ausdrückliche Ausnahmeliste für Endpunkte mit auth=None (mit Begründung)
# ---------------------------------------------------------------------------
AUTH_NONE_EXCEPTIONS: Dict[EndpointKey, str] = {
    # Health
    ("GET", "/health"): (
        "Health-Check für Container-Healthchecks, Monitoring und Reverse-Proxy "
        "(liefert nur minimale Statusinfos ohne Geheimnisse)."
    ),
    # Login / Anmeldung
    ("GET", "/auth/status"): (
        "Anmelde- und Schreibschutz-Status für die Weboberfläche vor dem Login "
        "(enthält keine Geheimnisse oder Tokens)."
    ),
    ("POST", "/auth/login"): (
        "Anmeldung mit dem Schreib-Passwort; muss ohne bestehende Sitzung aufrufbar sein."
    ),
    ("POST", "/auth/logout"): (
        "Abmeldung zum Beenden einer Browser-Sitzung; muss auch ohne aktiven API-Token funktionieren."
    ),
    # Webhooks (eigene Authentifizierung per verify_webhook_secret / X-Webhook-Secret)
    ("POST", "/cicd/forgejo-webhook"): (
        "Eingehender Forgejo-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret)."
    ),
    ("POST", "/cicd/webhook"): (
        "Eingehender CI/CD-Build-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret)."
    ),
    ("POST", "/projects/test-metrics"): (
        "Eingehender CI-Testmetrik-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret)."
    ),
    ("POST", "/projects/sbom-metrics"): (
        "Eingehender CI-SBOM-Metrik-Webhook; geschützt durch verify_webhook_secret (X-Webhook-Secret)."
    ),
    ("POST", "/projects/sbom-upload"): (
        "Eingehender CI-Upload einer CycloneDX-SBOM-Datei (TW-470); geschützt durch verify_webhook_secret, Größe begrenzt."
    ),
    ("POST", "/compliance/security-alerts/resolve-missing"): (
        "CI-Audit löst nicht mehr auftretende CVE-Einträge auf (TW-504); geschützt durch verify_webhook_secret."
    ),
    ("POST", "/servicedesk/webhook/{adapter_id}"): (
        "Allgemeiner Service-Desk-Webhook für Ticketsystem-Adapter; geschützt durch verify_webhook_secret (X-Webhook-Secret)."
    ),
    # Vorschau-Freigaben (eigene Token-Authentifizierung per _authorized_share)
    ("GET", "/preview-shares/tw-stories.json"): (
        "Story-Manifest für externe Vorschau-Freigaben; geschützt durch eigenen Bearer-Freigabetoken (_authorized_share)."
    ),
    ("POST", "/preview-shares/feedback"): (
        "Kunden-Feedback aus externen Vorschau-Freigaben; geschützt durch eigenen Bearer-Freigabetoken (_authorized_share)."
    ),
}

# Ausdrückliche Ausnahmeliste für Schreib-Endpunkte mit KIKokonAuth, die über
# config.write_protection.EXEMPT_SUFFIXES vom Schreibschutz ausgenommen sind.
WRITE_PROTECTION_EXEMPTIONS: Dict[EndpointKey, str] = {
    ("POST", "/settings/logs/client"): (
        "Client-Fehlerprotokollierung (EXEMPT_SUFFIXES in config.write_protection); "
        "ändert keine Fachdaten und muss auch beim Anmeldevorgang erreichbar bleiben."
    ),
}


def collect_registered_endpoints(ninja_api: NinjaAPI) -> List[RegisteredEndpoint]:
    """Zählt alle registrierten HTTP-Endpunkte dynamisch aus `config.api` auf."""
    endpoints: List[RegisteredEndpoint] = []
    seen: Set[EndpointKey] = set()
    for bound_router in ninja_api._get_bound_routers():
        for raw_path, path_view in bound_router.path_operations.items():
            route = normalize_path(
                "/".join(part for part in (bound_router.prefix, raw_path) if part)
            ).lstrip("/")
            canonical_path = f"/{route}"
            expected_names = tuple(
                sorted(
                    {
                        getattr(op, "url_name", "") or ninja_api.get_operation_url_name(op, router=bound_router)
                        for op in path_view.operations
                    }
                )
            )
            for operation in path_view.operations:
                view_name = f"{operation.view_func.__module__}.{operation.view_func.__name__}"
                has_auth = bool(operation.auth_callbacks)
                for method in operation.methods:
                    upper_method = method.upper()
                    key = (upper_method, canonical_path)
                    if key in seen:
                        raise AssertionError(f"Doppelt registrierter API-Endpunkt gefunden: {key}")
                    seen.add(key)
                    endpoints.append(
                        RegisteredEndpoint(
                            method=upper_method,
                            path=canonical_path,
                            operation=operation,
                            expected_url_names=expected_names,
                            view_name=view_name,
                            has_auth=has_auth,
                        )
                    )
    endpoints.sort(key=lambda ep: (ep.path, ep.method))
    return endpoints


def concrete_api_url(endpoint: RegisteredEndpoint) -> str:
    """Ersetzt Pfadparameter durch typpassende Platzhalter für echte URL-Auflösung und HTTP-Aufrufe."""
    sig = inspect.signature(endpoint.operation.view_func)

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(1)
        if ":" in raw:
            converter, _ = raw.split(":", 1)
            if converter == "int":
                return "1"
            if converter == "uuid":
                return DUMMY_UUID
            if converter == "path":
                return "dummy/path"
            return "dummy"
        param = sig.parameters.get(raw)
        annotation = str(param.annotation) if param else ""
        if "UUID" in annotation:
            return DUMMY_UUID
        if "int" in annotation:
            return "1"
        if raw == "action":
            return "approve"
        return "dummy"

    resolved_path = PATH_PARAM_RE.sub(_replace, endpoint.path)
    return f"/api/v1{resolved_path}"


def build_factory_request(
    factory: RequestFactory,
    method: str,
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
):
    """Erstellt ein WSGIRequest-Objekt für eine beliebige HTTP-Methode inkl. Header."""
    extra = {
        f"HTTP_{name.upper().replace('-', '_')}": value
        for name, value in (headers or {}).items()
    }
    return factory.generic(
        method,
        url,
        data="{}" if method not in write_protection.SAFE_METHODS else "",
        content_type="application/json",
        **extra,
    )


def assert_auth_configuration(
    endpoints: Iterable[RegisteredEndpoint],
    auth_none_exceptions: Mapping[EndpointKey, str],
    write_exemptions: Mapping[EndpointKey, str],
) -> None:
    """Prüft Ausnahmelisten (auth=None & EXEMPT_SUFFIXES), Begründungen und KIKokonAuth-Bindung."""
    all_endpoints = list(endpoints)
    if not all_endpoints:
        raise AssertionError("Es wurden keine API-Endpunkte aus config.api gefunden.")

    unknown_methods = sorted({ep.key for ep in all_endpoints if ep.method not in KNOWN_HTTP_METHODS})
    if unknown_methods:
        raise AssertionError(f"Unbekannte HTTP-Methoden in config.api gefunden: {unknown_methods}")

    discovered_auth_none = {ep.key for ep in all_endpoints if not ep.has_auth}
    documented_auth_none = set(auth_none_exceptions.keys())

    undocumented = sorted(discovered_auth_none - documented_auth_none)
    if undocumented:
        raise AssertionError(
            "Undokumentierte Endpunkte mit auth=None gefunden (Ausnahme mit Begründung oder Auth fehlt): "
            f"{undocumented}"
        )

    stale = sorted(documented_auth_none - discovered_auth_none)
    if stale:
        raise AssertionError(
            f"Veraltete Einträge in AUTH_NONE_EXCEPTIONS (Endpunkt hat Auth oder existiert nicht mehr): {stale}"
        )

    missing_reasons = sorted(
        key for key, reason in auth_none_exceptions.items() if not isinstance(reason, str) or not reason.strip()
    )
    if missing_reasons:
        raise AssertionError(f"Ausnahmen ohne Begründung in AUTH_NONE_EXCEPTIONS: {missing_reasons}")

    non_standard_auth = [
        (ep.key, [type(cb).__name__ for cb in ep.operation.auth_callbacks])
        for ep in all_endpoints
        if ep.has_auth and not any(isinstance(cb, KIKokonAuth) for cb in ep.operation.auth_callbacks)
    ]
    if non_standard_auth:
        raise AssertionError(
            f"Endpunkte mit abweichender Auth-Implementierung statt KIKokonAuth: {non_standard_auth}"
        )

    # Auch Schreibschutz-Ausnahmen (EXEMPT_SUFFIXES) müssen vollständig und begründet erfasst sein.
    factory = RequestFactory()
    discovered_write_exempt: Set[EndpointKey] = set()
    for ep in all_endpoints:
        if not ep.has_auth or not ep.is_write:
            continue
        req = build_factory_request(factory, ep.method, concrete_api_url(ep))
        if write_protection.is_exempt(req):
            discovered_write_exempt.add(ep.key)

    documented_write_exempt = set(write_exemptions.keys())
    undocumented_exempt = sorted(discovered_write_exempt - documented_write_exempt)
    if undocumented_exempt:
        raise AssertionError(
            "Undokumentierte Schreibschutz-Ausnahmen (EXEMPT_SUFFIXES) gefunden: "
            f"{undocumented_exempt}"
        )

    stale_exempt = sorted(documented_write_exempt - discovered_write_exempt)
    if stale_exempt:
        raise AssertionError(
            f"Veraltete Einträge in WRITE_PROTECTION_EXEMPTIONS: {stale_exempt}"
        )

    missing_exempt_reasons = sorted(
        key for key, reason in write_exemptions.items() if not isinstance(reason, str) or not reason.strip()
    )
    if missing_exempt_reasons:
        raise AssertionError(f"Ausnahmen ohne Begründung in WRITE_PROTECTION_EXEMPTIONS: {missing_exempt_reasons}")


def assert_write_protection_for_endpoints(
    endpoints: Iterable[RegisteredEndpoint],
    auth_none_exceptions: Mapping[EndpointKey, str],
    write_exemptions: Mapping[EndpointKey, str],
    *,
    headers: Optional[Mapping[str, str]] = None,
) -> int:
    """Prüft für alle geschützten Schreib-Endpunkte, dass anonyme Aufrufe mit HTTP 401 abgelehnt werden."""
    factory = RequestFactory()
    failures: List[str] = []
    checked = 0

    for ep in endpoints:
        if not ep.is_write:
            continue
        if ep.key in auth_none_exceptions or ep.key in write_exemptions:
            continue
        checked += 1
        req = build_factory_request(factory, ep.method, concrete_api_url(ep), headers=headers)
        response = ep.operation._run_checks(req)
        status = getattr(response, "status_code", None)
        if status != 401:
            failures.append(f"{ep.method} {ep.path} ({ep.view_name}): erwartet 401, erhalten {status}")

    if failures:
        raise AssertionError(
            "Schreibende Endpunkte lehnen anonyme Aufrufe bei aktivem Schreibschutz nicht mit 401 ab:\n"
            + "\n".join(failures)
        )
    return checked


@contextmanager
def _silence_expected_auth_warnings():
    """Unterdrückt erwartete 401-Warnlogs während des Massenlaufs über >200 Schreib-Endpunkte."""
    loggers = (logging.getLogger("threadweaver.api"), logging.getLogger("django.request"))
    previous_levels = [(lg, lg.level) for lg in loggers]
    try:
        for lg in loggers:
            lg.setLevel(logging.ERROR)
        yield
    finally:
        for lg, level in previous_levels:
            lg.setLevel(level)


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="", KIKOKON_TRUSTED_PROXIES=[])
@patch("apps.system_settings.auth_router.FAILED_LOGIN_DELAY_SECONDS", 0)
class ApiPermissionsMatrixTests(TestCase):
    """Automatische Rechte-Matrix über alle registrierten Endpunkte aus `config.api`."""

    @classmethod
    def setUpTestData(cls):
        cls.endpoints = collect_registered_endpoints(threadweaver_api)
        write_protection.set_password(PASSWORD)
        write_protection.set_enabled(True)
        cls.dev_token = write_protection.create_token(
            "Matrix-Dev", created_by="admin", role="DEVELOPER"
        )["token"]
        cls.admin_token = write_protection.create_token(
            "Matrix-Admin", created_by="admin", role="ADMIN"
        )["token"]

    def setUp(self):
        self.factory = RequestFactory()

    def _call(
        self,
        client: Client,
        method: str,
        path: str,
        body: Optional[dict] = None,
        headers: Optional[Mapping[str, str]] = None,
    ):
        payload = json.dumps(body) if body is not None else ("{}" if method not in write_protection.SAFE_METHODS else "")
        return client.generic(
            method,
            path,
            data=payload,
            content_type="application/json",
            headers=dict(headers or {}),
        )

    # -- 1. Vollständige dynamische Erfassung & Ausnahmelisten --------------------------------

    def test_auth_exceptions_and_standard_auth_match_registered_api_endpoints(self):
        self.assertGreater(len(self.endpoints), 100)
        assert_auth_configuration(
            self.endpoints,
            AUTH_NONE_EXCEPTIONS,
            WRITE_PROTECTION_EXEMPTIONS,
        )

    # -- 2. Fall „ohne Anmeldung“ bei eingeschaltetem Schreibschutz ---------------------------

    def test_anonymous_writes_are_rejected_across_all_registered_protected_endpoints(self):
        checked_ops = assert_write_protection_for_endpoints(
            self.endpoints,
            AUTH_NONE_EXCEPTIONS,
            WRITE_PROTECTION_EXEMPTIONS,
            headers=SPOOFED_ADMIN_HEADERS,
        )
        self.assertGreater(checked_ops, 100)

        # Zusätzlich End-to-End über Django Client + URL-Routing für alle auflösbaren Schreib-Endpunkte
        anon_client = Client()
        http_failures: List[str] = []
        unexpected_shadowed: List[str] = []
        http_checked = 0

        with _silence_expected_auth_warnings():
            for ep in self.endpoints:
                if not ep.is_write or ep.key in AUTH_NONE_EXCEPTIONS or ep.key in WRITE_PROTECTION_EXEMPTIONS:
                    continue
                url = concrete_api_url(ep)
                try:
                    resolved = resolve(url)
                except Resolver404 as exc:
                    http_failures.append(f"{ep.method} {ep.path} -> URL {url} nicht auflösbar: {exc}")
                    continue

                if resolved.url_name not in ep.expected_url_names:
                    unexpected_shadowed.append(
                        f"{ep.method} {ep.path} -> aufgelöst auf {resolved.url_name} statt {ep.expected_url_names}"
                    )
                    continue

                http_checked += 1
                res = self._call(anon_client, ep.method, url, headers=SPOOFED_ADMIN_HEADERS)
                if res.status_code != 401:
                    http_failures.append(f"{ep.method} {url} ({ep.view_name}): erwartet 401, erhalten {res.status_code}")

        self.assertEqual(unexpected_shadowed, [], f"Unerwartet verschattete Routen: {unexpected_shadowed}")
        self.assertEqual(http_failures, [], "\n".join(http_failures))
        self.assertGreater(http_checked, 100)

        # Dokumentierte Schreibschutz-Ausnahme bleibt erreichbar (nicht 401)
        exempt_res = self._call(
            anon_client,
            "POST",
            "/api/v1/settings/logs/client",
            {"level": "WARNING", "message": "Matrix-Test", "page": "/login", "source": "matrix"},
        )
        self.assertEqual(exempt_res.status_code, 200)

    def test_anonymous_reads_use_minimal_identity_in_homelab_and_401_in_strict_modes(self):
        protected_reads = [ep for ep in self.endpoints if ep.has_auth and not ep.is_write]
        self.assertGreater(len(protected_reads), 50)

        # Heimnetz mit aktivem Schreibschutz: Lesen bleibt offen, aber ohne Header-Vertrauen
        for ep in protected_reads:
            req = build_factory_request(
                self.factory, ep.method, concrete_api_url(ep), headers=SPOOFED_ADMIN_HEADERS
            )
            error = ep.operation._run_checks(req)
            self.assertIsNone(error, f"Lesender Endpunkt {ep.key} sollte im Heimnetz offen bleiben.")
            self.assertEqual(req.tw_username, "anonymous", ep.key)
            self.assertEqual(req.tw_role, "DEVELOPER", ep.key)
            self.assertEqual(req.tw_authenticated, "", ep.key)

        # Strikte Betriebsarten (OpenShift / fester KIKOKON_API_TOKEN): alle geschützten Endpunkte -> 401
        for strict_settings in (
            {"INSTANCE_MODE": "openshift", "KIKOKON_API_TOKEN": ""},
            {"INSTANCE_MODE": "raspberry-pi", "KIKOKON_API_TOKEN": "fest-secret"},
        ):
            with override_settings(**strict_settings):
                for ep in self.endpoints:
                    if not ep.has_auth:
                        continue
                    req = build_factory_request(
                        self.factory, ep.method, concrete_api_url(ep), headers=SPOOFED_ADMIN_HEADERS
                    )
                    error = ep.operation._run_checks(req)
                    self.assertIsNotNone(error, f"{ep.key} muss unter {strict_settings} 401 liefern.")
                    self.assertEqual(error.status_code, 401, f"{ep.key} unter {strict_settings}")

    # -- 3. Fall „Token DEVELOPER“ über alle geschützten Endpunkte ----------------------------

    def test_developer_token_authenticates_all_protected_endpoints_with_fixed_developer_role(self):
        protected = [ep for ep in self.endpoints if ep.has_auth]
        self.assertGreater(len(protected), 200)
        headers = {
            "Authorization": f"Bearer {self.dev_token}",
            **SPOOFED_ADMIN_HEADERS,
        }

        for ep in protected:
            req = build_factory_request(self.factory, ep.method, concrete_api_url(ep), headers=headers)
            error = ep.operation._run_checks(req)
            self.assertIsNone(error, f"DEVELOPER-Token wurde bei {ep.key} fälschlich abgelehnt.")
            self.assertEqual(req.tw_authenticated, "token", ep.key)
            self.assertEqual(req.tw_role, "DEVELOPER", f"Rollen-Eskalation bei {ep.key}")

    # -- 4. Fall „Token ADMIN“ über alle geschützten Endpunkte --------------------------------

    def test_admin_token_authenticates_all_protected_endpoints_with_fixed_admin_role(self):
        protected = [ep for ep in self.endpoints if ep.has_auth]
        self.assertGreater(len(protected), 200)
        headers = {
            "Authorization": f"Bearer {self.admin_token}",
            **SPOOFED_DEV_HEADERS,
        }

        for ep in protected:
            req = build_factory_request(self.factory, ep.method, concrete_api_url(ep), headers=headers)
            error = ep.operation._run_checks(req)
            self.assertIsNone(error, f"ADMIN-Token wurde bei {ep.key} fälschlich abgelehnt.")
            self.assertEqual(req.tw_authenticated, "token", ep.key)
            self.assertEqual(req.tw_role, "ADMIN", f"Rolle für ADMIN-Token bei {ep.key} falsch")

    # -- 5. End-to-End HTTP-Matrix: Standard-Schreibzugriffe & alle rollenbeschränkten Routen -

    def test_http_matrix_standard_write_endpoints_anonymous_vs_developer_vs_admin(self):
        client = Client()
        dev_headers = {"Authorization": f"Bearer {self.dev_token}", **SPOOFED_ADMIN_HEADERS}
        admin_headers = {"Authorization": f"Bearer {self.admin_token}"}

        # Ohne Anmeldung -> 401
        self.assertEqual(
            self._call(client, "POST", "/api/v1/tasks", {"title": "Anonym"}, headers=SPOOFED_ADMIN_HEADERS).status_code,
            401,
        )
        self.assertEqual(Task.objects.count(), 0)

        # Token DEVELOPER -> 201 (normale Schreiboperation erlaubt)
        dev_res = self._call(client, "POST", "/api/v1/tasks", {"title": "Dev-Task"}, headers=dev_headers)
        self.assertEqual(dev_res.status_code, 201, dev_res.content)
        dev_task_id = dev_res.json()["id"]

        # Token ADMIN -> 201
        admin_res = self._call(client, "POST", "/api/v1/tasks", {"title": "Admin-Task"}, headers=admin_headers)
        self.assertEqual(admin_res.status_code, 201, admin_res.content)
        admin_task_id = admin_res.json()["id"]
        self.assertEqual(Task.objects.count(), 2)

        # PUT & DELETE: ohne Anmeldung -> 401; Token DEVELOPER & ADMIN -> 200
        self.assertEqual(
            self._call(
                client, "PUT", f"/api/v1/tasks/{dev_task_id}", {"title": "Blockiert"}, headers=SPOOFED_ADMIN_HEADERS
            ).status_code,
            401,
        )
        self.assertEqual(
            self._call(client, "PUT", f"/api/v1/tasks/{dev_task_id}", {"title": "Dev-Update"}, headers=dev_headers).status_code,
            200,
        )
        self.assertEqual(
            self._call(client, "PUT", f"/api/v1/tasks/{admin_task_id}", {"title": "Admin-Update"}, headers=admin_headers).status_code,
            200,
        )
        self.assertEqual(
            self._call(client, "DELETE", f"/api/v1/tasks/{dev_task_id}", headers=SPOOFED_ADMIN_HEADERS).status_code,
            401,
        )
        self.assertEqual(
            self._call(client, "DELETE", f"/api/v1/tasks/{dev_task_id}", headers=dev_headers).status_code,
            200,
        )
        self.assertEqual(
            self._call(client, "DELETE", f"/api/v1/tasks/{admin_task_id}", headers=admin_headers).status_code,
            200,
        )
        self.assertEqual(Task.objects.count(), 0)

    def test_http_matrix_role_restricted_endpoints_enforce_developer_403_and_allow_admin(self):
        project = Project.objects.create(name="Matrix-Projekt")
        thread = ProjectThread.objects.create(
            project=project, title="Architektur-Gate", phase="ARCH_APPROVAL"
        )
        review_task = Task.objects.create(project=project, title="Review-Task", status="REVIEW")
        RoleProfile.objects.get_or_create(
            key="OPERATOR",
            defaults={"label": "Infrastruktur/Betrieb", "start_route": "/", "hidden_routes": []},
        )

        future_iso = (timezone.now() + timedelta(days=2)).isoformat()
        dev_headers = {"Authorization": f"Bearer {self.dev_token}", **SPOOFED_ADMIN_HEADERS}
        admin_headers = {"Authorization": f"Bearer {self.admin_token}"}

        # Alle rollengeschützten Endpunkte: (method, url, payload, expected_anon_status)
        role_matrix = [
            ("PUT", "/api/v1/settings/", {"ui_polling_seconds": 30}, 401),
            ("POST", "/api/v1/settings/reset", {}, 401),
            ("DELETE", "/api/v1/settings/logs", None, 401),
            ("PUT", f"/api/v1/container/stages/{DUMMY_UUID}", {}, 401),
            ("POST", f"/api/v1/container/stages/{DUMMY_UUID}/secrets", {}, 401),
            ("DELETE", f"/api/v1/container/stages/{DUMMY_UUID}/secrets", None, 401),
            (
                "POST",
                "/api/v1/auth/protection",
                {"enabled": True},
                401,
            ),
            (
                "POST",
                "/api/v1/auth/tokens",
                {"name": "Matrix-Admin-Probe", "role": "ADMIN"},
                401,
            ),
            (
                "DELETE",
                "/api/v1/auth/tokens/matrix-nonexistent",
                None,
                401,
            ),
            (
                "PUT",
                "/api/v1/settings/role-profiles/OPERATOR",
                {"label": "Betrieb", "start_route": "/", "hidden_routes": []},
                401,
            ),
            (
                "POST",
                f"/api/v1/projects/{project.id}/threads/{thread.id}/approve-architecture",
                {},
                401,
            ),
            (
                "POST",
                f"/api/v1/tasks/{DUMMY_UUID}/dummy/summary/apply",
                {"text": "Zusammenfassung"},
                401,
            ),
            ("POST", f"/api/v1/tasks/{DUMMY_UUID}/dummy/summary/retry", {}, 401),
            ("DELETE", f"/api/v1/tasks/{DUMMY_UUID}/dummy/summary", None, 401),
            ("POST", f"/api/v1/tasks/{DUMMY_UUID}/dummy/approve", {}, 401),
            (
                "POST",
                f"/api/v1/tasks/{DUMMY_UUID}/pr/approve",
                {"release_id": DUMMY_UUID, "pr_number": 1, "head_sha": "a" * 40, "base": "main"},
                401,
            ),
            ("POST", f"/api/v1/automation/releases/{DUMMY_UUID}/start", {}, 401),
            ("POST", f"/api/v1/automation/release-runs/{DUMMY_UUID}/pause", {}, 401),
            (
                "POST",
                f"/api/v1/automation/release-runs/{DUMMY_UUID}/action",
                {"action": "cancel"},
                401,
            ),
            ("GET", f"/api/v1/preview-shares/stage/{DUMMY_UUID}", None, 403),
            (
                "POST",
                f"/api/v1/preview-shares/stage/{DUMMY_UUID}",
                {"customer_label": "Kunde", "expires_at": future_iso},
                401,
            ),
            ("GET", f"/api/v1/preview-shares/pr/{DUMMY_UUID}", None, 403),
            (
                "POST",
                f"/api/v1/preview-shares/pr/{DUMMY_UUID}",
                {"customer_label": "Kunde", "expires_at": future_iso},
                401,
            ),
            ("POST", f"/api/v1/preview-shares/{DUMMY_UUID}/revoke", {}, 401),
            (
                "POST",
                "/api/v1/preview-shares/feedback/999999/assign",
                {"task_id": DUMMY_UUID, "task_ids": []},
                401,
            ),
            ("POST", "/api/v1/preview-shares/feedback/999999/create-task", {"title": "Neu"}, 401),
            ("POST", "/api/v1/preview-shares/feedback/999999/suggest", {}, 401),
            (
                "POST",
                f"/api/v1/concepts/{DUMMY_UUID}/actions",
                {"message_id": DUMMY_UUID, "index": 0},
                401,
            ),
            (
                "POST",
                "/api/v1/collaboration/inbox/transition",
                {"item_id": f"review-{review_task.id}", "target_status": "DONE", "action": "APPROVE"},
                401,
            ),
            (
                "POST",
                "/api/v1/cicd/main-build/restart",
                {},
                401,
            ),
        ]

        for method, url, payload, expected_anon in role_matrix:
            with self.subTest(endpoint=f"{method} {url}"):
                # 1. Ohne Anmeldung (+ gefälschte Admin-Header) -> 401 (bzw. 403 bei PO-only-GET)
                anon_res = self._call(Client(), method, url, payload, headers=SPOOFED_ADMIN_HEADERS)
                self.assertEqual(anon_res.status_code, expected_anon, anon_res.content)

                # 2. Token DEVELOPER (+ gefälschte Admin-Header) -> 403 Forbidden
                dev_res = self._call(Client(), method, url, payload, headers=dev_headers)
                self.assertEqual(dev_res.status_code, 403, dev_res.content)

                # 3. Token ADMIN -> passiert Auth und Rollenprüfung (weder 401 noch 403)
                admin_res = self._call(Client(), method, url, payload, headers=admin_headers)
                self.assertNotIn(admin_res.status_code, (401, 403), admin_res.content)

    # -- 6. Eigenschutz der dokumentierten auth=None-Ausnahmen --------------------------------

    def test_auth_none_exceptions_keep_their_expected_security_gates(self):
        client = Client()

        # Health & Auth-Status bleiben öffentlich lesbar
        self.assertEqual(client.get("/api/v1/health").status_code, 200)
        self.assertEqual(client.get("/api/v1/auth/status").status_code, 200)

        # Login prüft Passwort; falsches Passwort -> 401, korrektes -> 200; Logout -> 200
        self.assertEqual(
            self._call(client, "POST", "/api/v1/auth/login", {"username": "morgan", "password": "falsch"}).status_code,
            401,
        )
        self.assertEqual(
            self._call(client, "POST", "/api/v1/auth/login", {"username": "morgan", "password": PASSWORD}).status_code,
            200,
        )
        self.assertEqual(self._call(client, "POST", "/api/v1/auth/logout", {}).status_code, 200)

        # Webhooks lehnen Anfragen ohne konfiguriertes WEBHOOK_SECRET sowie ohne passendes X-Webhook-Secret ab
        webhook_calls = [
            ("POST", "/api/v1/cicd/forgejo-webhook", {"action": "opened"}),
            ("POST", "/api/v1/cicd/webhook", {"commit_sha": "a" * 40, "status": "SUCCESS"}),
            ("POST", "/api/v1/projects/test-metrics", {"backend_tests_total": 1}),
            ("POST", "/api/v1/projects/sbom-metrics", {"scanner": "trivy"}),
            ("POST", "/api/v1/projects/sbom-upload", {"bomFormat": "CycloneDX"}),
            ("POST", "/api/v1/compliance/security-alerts/resolve-missing", {"source": "CI_AUDIT", "active": []}),
            (
                "POST",
                "/api/v1/servicedesk/webhook/generic",
                {"external_ticket_id": "GEN-1", "title": "Test", "description": "Desc"},
            ),
        ]
        with override_settings(WEBHOOK_SECRET="", WEBHOOK_SECRET_OPTIONAL=False):
            for method, url, payload in webhook_calls:
                with self.subTest(webhook=url, mode="missing_secret"):
                    res = self._call(client, method, url, payload)
                    self.assertEqual(res.status_code, 401, res.content)
        with override_settings(WEBHOOK_SECRET="matrix-webhook-secret"):
            for method, url, payload in webhook_calls:
                with self.subTest(webhook=url):
                    res = self._call(client, method, url, payload)
                    self.assertEqual(res.status_code, 401, res.content)
                    wrong = self._call(client, method, url, payload, headers={"X-Webhook-Secret": "falsch"})
                    self.assertEqual(wrong.status_code, 401, wrong.content)

        # Öffentliche Vorschau-Freigabe-Endpunkte verlangen einen gültigen Freigabe-Bearer-Token
        self.assertEqual(client.get("/api/v1/preview-shares/tw-stories.json").status_code, 401)
        self.assertEqual(self._call(client, "POST", "/api/v1/preview-shares/feedback", {}).status_code, 401)


@override_settings(INSTANCE_MODE="raspberry-pi", KIKOKON_API_TOKEN="")
class PermissionsMatrixGuardrailTests(TestCase):
    """Beweist, dass ein neuer Endpunkt ohne Prüfung oder Ausnahme den Matrix-Test rot macht."""

    @classmethod
    def setUpTestData(cls):
        write_protection.set_password(PASSWORD)
        write_protection.set_enabled(True)

    def _sample_api(self) -> NinjaAPI:
        sample = NinjaAPI(urls_namespace="matrix_guardrail", auth=KIKokonAuth())

        @sample.get("/items")
        def list_items(request):
            return []

        @sample.post("/items")
        def create_item(request):
            return {"ok": True}

        return sample

    def test_new_undocumented_auth_none_endpoint_fails_matrix(self):
        sample = self._sample_api()

        @sample.post("/new-unprotected", auth=None)
        def new_unprotected(request):
            return {"ok": True}

        endpoints = collect_registered_endpoints(sample)
        with self.assertRaisesRegex(AssertionError, "/new-unprotected"):
            assert_auth_configuration(endpoints, {}, {})

    def test_auth_none_exception_without_reason_fails_matrix(self):
        sample = self._sample_api()

        @sample.get("/public-ping", auth=None)
        def public_ping(request):
            return {"ok": True}

        endpoints = collect_registered_endpoints(sample)
        with self.assertRaisesRegex(AssertionError, "Begründung"):
            assert_auth_configuration(endpoints, {("GET", "/public-ping"): "   "}, {})

    def test_stale_auth_none_exception_fails_matrix(self):
        sample = self._sample_api()
        endpoints = collect_registered_endpoints(sample)
        with self.assertRaisesRegex(AssertionError, "Veraltete"):
            assert_auth_configuration(
                endpoints,
                {("GET", "/already-protected-or-removed"): "Veralteter Eintrag"},
                {},
            )

    def test_custom_non_standard_auth_endpoint_fails_matrix(self):
        sample = self._sample_api()

        def permissive_auth(request):
            return {"username": "bypass", "role": "ADMIN"}

        @sample.post("/custom-auth", auth=permissive_auth)
        def custom_auth_endpoint(request):
            return {"ok": True}

        endpoints = collect_registered_endpoints(sample)
        with self.assertRaisesRegex(AssertionError, "KIKokonAuth"):
            assert_auth_configuration(endpoints, {}, {})

        with self.assertRaisesRegex(AssertionError, "/custom-auth"):
            assert_write_protection_for_endpoints(endpoints, {}, {})

    def test_new_undocumented_write_protection_exemption_fails_matrix(self):
        sample = self._sample_api()

        @sample.post("/settings/logs/client")
        def exempt_endpoint(request):
            return {"ok": True}

        endpoints = collect_registered_endpoints(sample)
        with self.assertRaisesRegex(AssertionError, "/settings/logs/client"):
            assert_auth_configuration(endpoints, {}, {})
