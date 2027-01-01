from django.test import TestCase, override_settings
from config.test_client import ApiReader, JsonTestClient
from config.api import api
from .models import RoleProfile, SystemSettings


class SystemSettingsApiTests(TestCase):
    def setUp(self):
        self.client = JsonTestClient.as_user(api, "admin-test", admin=True)

    def test_get_settings_creates_singleton_with_defaults(self):
        resp = self.client.get("/settings/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["max_context_tokens"], 60000)
        self.assertAlmostEqual(data["cost_per_1k_tokens_eur"], 0.012, places=4)
        self.assertEqual(data["default_budget_sp"], 25)
        self.assertEqual(data["ui_polling_seconds"], 30)
        self.assertEqual(data["default_task_category"], "HOME_ASSISTANT")
        self.assertEqual(SystemSettings.objects.count(), 1)

    def test_update_and_reset_settings(self):
        resp = self.client.put(
            "/settings/",
            json={
                "max_context_tokens": 90000,
                "ui_polling_seconds": 15,
                "default_task_category": "BACKEND_SERVICE",
                "default_username": "Admin",
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["max_context_tokens"], 90000)
        self.assertEqual(data["ui_polling_seconds"], 15)
        self.assertEqual(data["default_task_category"], "BACKEND_SERVICE")
        self.assertEqual(data["default_username"], "Admin")
        # Unchanged fields retain defaults
        self.assertEqual(data["default_budget_sp"], 25)

        reset_resp = self.client.post("/settings/reset")
        self.assertEqual(reset_resp.status_code, 200)
        reset_data = reset_resp.json()
        self.assertEqual(reset_data["max_context_tokens"], 60000)
        self.assertEqual(reset_data["ui_polling_seconds"], 30)
        self.assertEqual(reset_data["default_task_category"], "HOME_ASSISTANT")

    def test_update_rejects_out_of_bounds_values(self):
        resp = self.client.put("/settings/", json={"ui_polling_seconds": 1})
        self.assertEqual(resp.status_code, 422)

    def test_preview_slot_limits_defaults_update_bounds_and_reset(self):
        data = self.client.get("/settings/").json()
        self.assertEqual(data["preview_static_max_slots"], 6)
        self.assertEqual(data["preview_static_ttl_hours"], 48)
        self.assertEqual(data["preview_backend_max_slots"], 1)
        self.assertEqual(data["preview_backend_ttl_hours"], 4)

        resp = self.client.put(
            "/settings/",
            json={
                "preview_static_max_slots": 8,
                "preview_static_ttl_hours": 72,
                "preview_backend_max_slots": 2,
                "preview_backend_ttl_hours": 8,
            },
        )
        self.assertEqual(resp.status_code, 200)
        updated = resp.json()
        self.assertEqual(updated["preview_static_max_slots"], 8)
        self.assertEqual(updated["preview_static_ttl_hours"], 72)
        self.assertEqual(updated["preview_backend_max_slots"], 2)
        self.assertEqual(updated["preview_backend_ttl_hours"], 8)

        for bad in (
            {"preview_static_max_slots": 25},
            {"preview_static_ttl_hours": 0},
            {"preview_backend_max_slots": 10},
            {"preview_backend_ttl_hours": 0},
        ):
            self.assertEqual(self.client.put("/settings/", json=bad).status_code, 422)

        reset = self.client.post("/settings/reset").json()
        self.assertEqual(reset["preview_static_max_slots"], 6)
        self.assertEqual(reset["preview_static_ttl_hours"], 48)
        self.assertEqual(reset["preview_backend_max_slots"], 1)
        self.assertEqual(reset["preview_backend_ttl_hours"], 4)

    def test_worker_change_check_hours_default_update_bounds_and_reset(self):
        self.assertEqual(self.client.get("/settings/").json()["worker_change_check_hours"], 24)
        updated = self.client.put("/settings/", json={"worker_change_check_hours": 48})
        self.assertEqual(updated.json()["worker_change_check_hours"], 48)
        for value in (0, 169):
            self.assertEqual(
                self.client.put("/settings/", json={"worker_change_check_hours": value}).status_code, 422,
            )
        self.assertEqual(self.client.post("/settings/reset").json()["worker_change_check_hours"], 24)

    def test_release_auto_merge_enabled_default_update_and_reset(self):
        data = self.client.get("/settings/").json()
        self.assertTrue(data["release_auto_merge_enabled"])

        resp = self.client.put("/settings/", json={"release_auto_merge_enabled": False})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["release_auto_merge_enabled"])
        self.assertFalse(self.client.get("/settings/").json()["release_auto_merge_enabled"])

        reset = self.client.post("/settings/reset").json()
        self.assertTrue(reset["release_auto_merge_enabled"])

    def test_branding_defaults_update_and_reset(self):
        data = self.client.get("/settings/").json()
        self.assertEqual(data["brand_product_name"], "KIKokon")
        self.assertEqual(data["brand_primary_color"], "#603FC2")
        self.assertEqual(data["brand_accent_color"], "#E4A128")
        self.assertEqual(data["brand_logo_data_url"], "")
        self.assertEqual(data["brand_mark_data_url"], "")

        logo = "data:image/png;base64,iVBORw0KGgo="
        resp = self.client.put(
            "/settings/",
            json={
                "brand_product_name": "Mein Cockpit",
                "brand_primary_color": "#0a5c36",
                "brand_accent_color": "#FFCC00",
                "brand_logo_data_url": logo,
                "brand_mark_data_url": logo,
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["brand_product_name"], "Mein Cockpit")
        self.assertEqual(data["brand_primary_color"], "#0A5C36")
        self.assertEqual(data["brand_logo_data_url"], logo)

        # Leerer String setzt das Logo auf den Standard zurueck
        resp = self.client.put("/settings/", json={"brand_logo_data_url": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["brand_logo_data_url"], "")

        reset = self.client.post("/settings/reset").json()
        self.assertEqual(reset["brand_primary_color"], "#603FC2")
        self.assertEqual(reset["brand_mark_data_url"], "")

    def test_branding_rejects_invalid_values(self):
        self.assertEqual(self.client.put("/settings/", json={"brand_primary_color": "violett"}).status_code, 422)
        self.assertEqual(self.client.put("/settings/", json={"brand_accent_color": "#12345"}).status_code, 422)
        self.assertEqual(
            self.client.put("/settings/", json={"brand_logo_data_url": "https://example.com/logo.png"}).status_code,
            422,
        )
        self.assertEqual(
            self.client.put("/settings/", json={"brand_mark_data_url": "data:text/html;base64,PHNjcmlwdD4="}).status_code,
            422,
        )
        too_big = "data:image/png;base64," + "A" * 700_001
        self.assertEqual(self.client.put("/settings/", json={"brand_logo_data_url": too_big}).status_code, 422)

    def test_logs_endpoint_reads_and_clears(self):
        resp = self.client.get("/settings/logs")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("file_path", data)
        self.assertIsInstance(data["lines"], list)

        del_resp = self.client.delete("/settings/logs")
        self.assertEqual(del_resp.status_code, 200)
        self.assertTrue(del_resp.json()["success"])


class RoleProfileSeedTests(TestCase):
    def test_seed_contains_six_profiles(self):
        self.assertEqual(
            set(RoleProfile.objects.values_list("key", flat=True)),
            {"PRODUCT_OWNER", "DEVELOPER", "ARCHITECT", "ADMIN", "OPERATOR", "SECURITY"},
        )

    def test_development_roles_keep_todays_view(self):
        for key in ("PRODUCT_OWNER", "DEVELOPER", "ARCHITECT", "ADMIN"):
            p = RoleProfile.for_role(key)
            self.assertIsNotNone(p)
            self.assertEqual(p.start_route, "/")
            self.assertEqual(p.hidden_routes, [])
            self.assertEqual(p.extra_nav, [])

    def test_infra_profiles_get_applications_nav_and_start_routes(self):
        ops = RoleProfile.for_role("OPERATOR")
        self.assertIsNotNone(ops)
        self.assertEqual(ops.start_route, "/applications")
        self.assertIn("/applications", [e["to"] for e in ops.extra_nav])

        sec = RoleProfile.for_role("SECURITY")
        self.assertIsNotNone(sec)
        self.assertEqual(sec.start_route, "/schwachstellen")
        self.assertIn("/applications", [e["to"] for e in sec.extra_nav])

        self.assertEqual(RoleProfile.for_role("DEVELOPER").extra_nav, [])

    def test_infra_migration_preserves_custom_admin_overrides(self):
        from importlib import import_module

        mig = import_module("apps.system_settings.migrations.0015_roleprofile_infra_nav")
        custom_nav = [{"to": "/logs", "label": "Logs", "icon": "pi pi-file", "group": "BETRIEB"}]
        RoleProfile.objects.filter(key="OPERATOR").update(start_route="/inbox", extra_nav=custom_nav)
        RoleProfile.objects.filter(key="SECURITY").update(start_route="/tasks")

        mig.apply_infra_role_profiles_for_model(RoleProfile)

        ops = RoleProfile.for_role("OPERATOR")
        self.assertEqual(ops.start_route, "/inbox")
        self.assertEqual(ops.extra_nav, custom_nav)

        sec = RoleProfile.for_role("SECURITY")
        self.assertEqual(sec.start_route, "/tasks")

    def test_for_role_is_case_insensitive_and_none_for_unknown(self):
        p = RoleProfile.for_role("developer")
        self.assertIsNotNone(p)
        self.assertEqual(p.key, "DEVELOPER")
        self.assertIn("DEVELOPER", str(p))
        self.assertIsNone(RoleProfile.for_role("UNBEKANNT"))
        self.assertIsNone(RoleProfile.for_role(""))
        self.assertIsNone(RoleProfile.for_role(None))


class RoleProfileApiTests(TestCase):
    def setUp(self):
        self.client = JsonTestClient.as_user(api, "admin-test", admin=True)

    def test_health_endpoint_ok(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")
        self.assertEqual(resp.json()["service"], "KIKokon Backend")

    def test_list_and_get_profile(self):
        list_resp = self.client.get("/settings/role-profiles")
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(len(list_resp.json()), 6)

        dev_resp = self.client.get("/settings/role-profiles/developer")
        self.assertEqual(dev_resp.status_code, 200)
        self.assertEqual(dev_resp.json()["key"], "DEVELOPER")
        self.assertEqual(dev_resp.json()["label"], "Entwickler")

        missing_resp = self.client.get("/settings/role-profiles/NOPE")
        self.assertEqual(missing_resp.status_code, 404)

    def test_admin_cannot_hide_settings_for_admin(self):
        r = self.client.put(
            "/settings/role-profiles/ADMIN",
            json={
                "label": "Administrator",
                "start_route": "/",
                "hidden_routes": ["/settings"],
                "extra_nav": [],
            },
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("/settings", r.json()["detail"])

    def test_trailing_slash_routes_are_normalized(self):
        # Startseite „/tasks“ darf nicht über „/tasks/“ ausgeblendet werden
        r_conflict = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={"label": "Betrieb", "start_route": "/tasks", "hidden_routes": ["/tasks/"]},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_conflict.status_code, 400)

        # ADMIN-Aussperrschutz greift auch für „/settings/“
        r_admin = self.client.put(
            "/settings/role-profiles/ADMIN",
            json={"label": "Administrator", "start_route": "/", "hidden_routes": ["/settings/"]},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_admin.status_code, 400)

        # Gespeichert wird ohne abschließenden „/“ (Navigation vergleicht exakt), Duplikate entfallen
        r_ok = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={"label": "Betrieb", "start_route": "/pulse/", "hidden_routes": ["/specs/", "/specs", " /docs "]},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["start_route"], "/pulse")
        self.assertEqual(r_ok.json()["hidden_routes"], ["/specs", "/docs"])

    def test_start_route_validation(self):
        r_hidden = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={
                "label": "Infrastruktur/Betrieb",
                "start_route": "/pulse",
                "hidden_routes": ["/pulse"],
            },
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_hidden.status_code, 400)

        r_no_slash = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={
                "label": "Infrastruktur/Betrieb",
                "start_route": "pulse",
                "hidden_routes": [],
            },
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_no_slash.status_code, 400)

        r_blank_label = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={
                "label": "   ",
                "start_route": "/",
                "hidden_routes": [],
            },
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r_blank_label.status_code, 400)

    def test_hidden_settings_also_cover_their_subpages(self):
        def put(key, start_route, hidden_routes):
            return self.client.put(
                f"/settings/role-profiles/{key}",
                json={"label": "Rolle", "start_route": start_route, "hidden_routes": hidden_routes},
                headers={"X-KIKokon-Role": "ADMIN"},
            ).status_code

        self.assertEqual(put("OPERATOR", "/settings/meine/geraete", ["/settings"]), 400)
        self.assertEqual(put("OPERATOR", "/settings/meine/geraete/", ["/settings/"]), 400)
        self.assertEqual(put("ADMIN", "/", ["/settings/anwendung/allgemein"]), 400)
        # Ohne Ausblenden bleibt eine Unterseite als Startseite erlaubt, andere Seiten sind nicht betroffen.
        self.assertEqual(put("OPERATOR", "/settings/meine/geraete", ["/pulse"]), 200)
        self.assertEqual(put("OPERATOR", "/settings-hilfe", ["/settings"]), 200)

    def test_developer_may_not_edit_profiles(self):
        r = JsonTestClient.as_user(api).put(
            "/settings/role-profiles/OPERATOR",
            json={
                "label": "Betrieb",
                "start_route": "/",
                "hidden_routes": ["/pulse"],
            },
            headers={"X-KIKokon-Role": "DEVELOPER"},
        )
        self.assertEqual(r.status_code, 403)

    def test_update_profile_persists_and_preserves_extra_nav_when_omitted(self):
        existing_extra = [
            {
                "to": "/applications",
                "label": "Anwendungen",
                "icon": "pi pi-sitemap",
                "group": "WISSEN & QUALITÄT",
            }
        ]
        RoleProfile.objects.filter(key="OPERATOR").update(extra_nav=existing_extra)

        r = self.client.put(
            "/settings/role-profiles/OPERATOR",
            json={
                "label": "Betrieb & Infra",
                "start_route": "/logs",
                "hidden_routes": ["/pulse", "/pulse"],
            },
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["label"], "Betrieb & Infra")
        self.assertEqual(data["start_route"], "/logs")
        self.assertEqual(data["hidden_routes"], ["/pulse"])
        # extra_nav wurde beim Speichern ohne extra_nav-Feld nicht ueberschrieben
        self.assertEqual(data["extra_nav"], existing_extra)

        persisted = RoleProfile.for_role("OPERATOR")
        self.assertEqual(persisted.hidden_routes, ["/pulse"])
        self.assertEqual(persisted.extra_nav, existing_extra)

    def test_update_profile_replaces_extra_nav_and_keeps_badge(self):
        extra = [
            {"to": "/applications", "label": "Anwendungen", "icon": "pi pi-sitemap", "group": "WISSEN & QUALITÄT"},
            {"to": "/eigene", "label": "Eigene", "icon": "pi pi-star", "group": "EIGENE", "badge": "neu"},
        ]
        r = self.client.put(
            "/settings/role-profiles/DEVELOPER",
            json={"label": "Entwickler", "start_route": "/", "hidden_routes": [], "extra_nav": extra},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(RoleProfile.for_role("DEVELOPER").extra_nav, extra)

    def test_update_missing_profile_returns_404(self):
        r = self.client.put(
            "/settings/role-profiles/UNKNOWN",
            json={"label": "Test", "start_route": "/", "hidden_routes": []},
            headers={"X-KIKokon-Role": "ADMIN"},
        )
        self.assertEqual(r.status_code, 404)


class ClientLogTests(TestCase):
    def test_frontend_error_is_written_to_system_log(self):
        import json as _json

        with self.assertLogs("kikokon.frontend", level="WARNING") as captured:
            res = self.client.post(
                "/api/v1/settings/logs/client",
                data=_json.dumps({"level": "ERROR", "message": "Freigabe fehlgeschlagen:\nPush abgelehnt", "page": "/tasks"}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(captured.records), 1)
        line = captured.output[0]
        self.assertIn("ERROR:kikokon.frontend", line)
        self.assertIn("Freigabe fehlgeschlagen: Push abgelehnt", line)  # einzeilig
        self.assertIn("Seite: /tasks", line)

    def test_invalid_level_is_rejected(self):
        import json as _json

        res = self.client.post(
            "/api/v1/settings/logs/client",
            data=_json.dumps({"level": "DEBUG", "message": "x"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 422)

    @override_settings(KIKOKON_CLIENT_LOG_PER_MINUTE=3)
    def test_number_of_messages_is_limited_and_the_gap_is_noted_once(self):
        """TW-876: Ohne Anmeldung erreichbar, darf das Log also nicht füllen."""
        from unittest import mock

        from config import log_text

        def send():
            return self.client.post(
                "/api/v1/settings/logs/client", data='{"message": "Fehler\\u001b[31m"}', content_type="application/json").status_code

        with mock.patch.object(log_text, "_client_window", [0.0, 0]), mock.patch.object(log_text, "monotonic", return_value=1000.0) as now, \
                self.assertLogs("kikokon.frontend", level="WARNING") as captured:
            self.assertEqual([send() for _ in range(6)], [200] * 6)
            self.assertEqual(len(captured.records), 4)
            self.assertIn("Weitere Meldungen", captured.output[3])
            self.assertNotIn("\x1b", "".join(captured.output))
            now.return_value = 1060.0
            send()
            self.assertEqual(len(captured.records), 5)

    def test_failed_login_writes_the_name_without_line_breaks(self):
        with self.assertLogs("kikokon", level="WARNING") as captured:
            res = self.client.post(
                "/api/v1/auth/login", data='{"username": "gast\\nERROR gefälscht\\u001b[2J", "password": "falsch"}', content_type="application/json")
        self.assertEqual(res.status_code, 401)
        (line,) = [record.getMessage() for record in captured.records if "Fehlgeschlagene Anmeldung" in record.getMessage()]
        self.assertEqual(line, "Fehlgeschlagene Anmeldung für gast ERROR gefälscht [2J")


class OperatingProfileSettingsApiTests(TestCase):
    """TW-425: Betriebsprofil, Stufe und durch Profil festgelegte Werte in den Einstellungen."""

    client_class = ApiReader
    ORG_TOKEN = "org-settings-test-token-1234567890abcdef"

    def test_settings_exposes_configured_runbook_url(self):
        url = "https://example.org/betrieb/runbook"
        with override_settings(KIKOKON_RUNBOOK_URL=url):
            response = self.client.get("/api/v1/settings/", role="ADMIN")
        self.assertEqual(response.json()["runbook_url"], url)

    def test_settings_omits_invalid_runbook_targets(self):
        for url in ("", "javascript:alert(1)", "https://"):
            with self.subTest(url=url), override_settings(KIKOKON_RUNBOOK_URL=url):
                response = self.client.get("/api/v1/settings/", role="ADMIN")
                self.assertEqual(response.json()["runbook_url"], "")

    def test_settings_exposes_profile_and_stage_in_entwicklung_and_heimserver(self):
        with override_settings(KIKOKON_PROFILE="entwicklung", KIKOKON_STAGE="test"):
            resp = self.client.get("/api/v1/settings/", role="ADMIN")
        self.assertEqual(resp.status_code, 200)
        op = resp.json()["operating_profile"]
        self.assertEqual(op["profile"], "entwicklung")
        self.assertEqual(op["profile_label"], "Entwicklung")
        self.assertEqual(op["stage"], "test")
        self.assertEqual(op["stage_label"], "Test")
        self.assertEqual(op["locked_settings"], [])
        self.assertEqual(op["locked_fields"], {})

        with override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_STAGE="staging"):
            resp = self.client.get("/api/v1/settings/", role="ADMIN")
        self.assertEqual(resp.status_code, 200)
        op = resp.json()["operating_profile"]
        self.assertEqual(op["profile"], "heimserver")
        self.assertEqual(op["profile_label"], "Heimserver")
        self.assertEqual(op["stage"], "staging")
        self.assertEqual(op["stage_label"], "Staging")
        self.assertEqual(op["locked_settings"], [])
        self.assertEqual(op["locked_fields"], {})

    @override_settings(
        KIKOKON_PROFILE="organisation",
        KIKOKON_STAGE="produktion",
        KIKOKON_API_TOKEN=ORG_TOKEN,
        KIKOKON_API_TOKEN_ROLE="ADMIN",
        WEBHOOK_SECRET="top-secret-webhook-value-never-expose-12345",
        KIKOKON_SECRETS_KEY_FILE="/var/run/secrets/private/box.key",
    )
    def test_organisation_profile_exposes_locked_values_without_secrets(self):
        headers = {"Authorization": f"Bearer {self.ORG_TOKEN}"}
        resp = self.client.get("/api/v1/settings/", headers=headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        op = body["operating_profile"]
        self.assertEqual(op["profile"], "organisation")
        self.assertEqual(op["profile_label"], "Organisation")
        self.assertEqual(op["stage"], "produktion")
        self.assertEqual(op["stage_label"], "Produktion")

        keys = {item["key"] for item in op["locked_settings"]}
        for required_key in (
            "DJANGO_DEBUG",
            "STRICT_AUTH",
            "ALLOW_HEADER_ROLES",
            "AUTO_MERGE_ENABLED",
            "CLI_WORKER_ENABLED",
            "WOL_ENABLED",
            "SECRETS_KEY_FILE_ONLY",
            "SESSION_COOKIE_SECURE",
            "CORS_ALLOW_ALL_ORIGINS",
            "WEBHOOK_SECRET_OPTIONAL",
        ):
            self.assertIn(required_key, keys)

        for item in op["locked_settings"]:
            self.assertEqual(item["reason"], "durch Profil festgelegt")

        for field_name in (
            "release_auto_merge_enabled",
            "worker_host",
            "worker_idle_threshold_minutes",
            "ai_worker_profiles",
            "ai_worker_routes",
            "write_protection",
        ):
            self.assertEqual(op["locked_fields"].get(field_name), "durch Profil festgelegt")

        # Keine Secrets oder internen Dateipfade in der Antwort
        raw_text = resp.content.decode("utf-8")
        self.assertNotIn("top-secret-webhook-value-never-expose-12345", raw_text)
        self.assertNotIn("/var/run/secrets/private/box.key", raw_text)
        self.assertNotIn(self.ORG_TOKEN, raw_text)

    @override_settings(
        KIKOKON_PROFILE="organisation",
        KIKOKON_STAGE="produktion",
        KIKOKON_API_TOKEN=ORG_TOKEN,
        KIKOKON_API_TOKEN_ROLE="ADMIN",
    )
    def test_organisation_profile_prevents_loosening_locked_settings_and_allows_other_updates(self):
        headers = {"Authorization": f"Bearer {self.ORG_TOKEN}"}

        # Auto-Merge darf nicht aktiviert werden
        res_merge = self.client.put(
            "/api/v1/settings/",
            data='{"release_auto_merge_enabled": true}',
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(res_merge.status_code, 403)

        # CLI-Worker-Host darf im Profil organisation nicht gesetzt werden
        res_worker = self.client.put(
            "/api/v1/settings/",
            data='{"worker_host": "worker.example.org"}',
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(res_worker.status_code, 403)

        # Pflichtanmeldung (STRICT_AUTH) darf über Schreibschutz nicht gelockert werden
        auth_status = self.client.get("/api/v1/auth/status", headers=headers)
        self.assertEqual(auth_status.status_code, 200)
        self.assertTrue(auth_status.json()["strict_auth"])

        res_prot = self.client.post(
            "/api/v1/auth/protection",
            data='{"enabled": false}',
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(res_prot.status_code, 403)

        # Nicht gesperrte Einstellungen bleiben speicherbar
        res_ok = self.client.put(
            "/api/v1/settings/",
            data='{"max_context_tokens": 75000}',
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertEqual(res_ok.json()["max_context_tokens"], 75000)
        self.assertFalse(res_ok.json()["release_auto_merge_enabled"])
