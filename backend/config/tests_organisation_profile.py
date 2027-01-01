"""Tests für die Absicherung des Betriebsprofils „organisation“ (TW-424).

Prüft alle Pflichtwerte beim Start, die Laufzeit-Schutzregeln (Pflichtanmeldung, keine Rolle
aus Headern, sichere Cookies & HSTS, automatischer Merge aus, CLI-Worker & Wake-on-LAN aus),
das dateibasierte Laden des Zugangsdatenschlüssels (inkl. Ablehnung der Umgebungsvariablen im
Profil organisation), die Schlüsselrotation sowie die Dokumentation.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from apps.ai_assistant import release_automation
from apps.ai_assistant.worker_service import WorkerService
from apps.collaboration.models import UserProfile
from apps.projects import apex, container, secret_box
from apps.projects.models import Application, Project, ProjectApplication, ProjectRelease, ProjectStage
from apps.system_settings.models import SystemSettings
from apps.tasks.models import Task
from config.auth import KIKokonAuth
from config.profiles import PROFILES, load_config, validate_startup_config

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"

VALID_SECRET_KEY = "org-django-secret-key-with-at-least-32-random-chars-2026"
VALID_WEBHOOK_SECRET = "org-webhook-secret-with-at-least-32-random-chars-2026"
VALID_API_TOKEN = "org-api-token-with-at-least-32-random-chars-2026"
VALID_PROXY_SECRET = "org-proxy-secret-with-at-least-32-random-chars-2026"
VALID_BOX_KEY_1 = "org-box-master-key-v1-with-at-least-32-random-chars"
VALID_BOX_KEY_2 = "org-box-master-key-v2-with-at-least-32-random-chars"


def _write_temp_file(testcase, content: str, suffix: str = ".key") -> str:
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False, encoding="utf-8")
    tmp.write(content)
    tmp.close()
    testcase.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
    return tmp.name


def _valid_org_env(testcase, **overrides: str) -> dict[str, str]:
    key_file = overrides.pop("KIKOKON_SECRETS_KEY_FILE", None)
    if key_file is None:
        key_file = _write_temp_file(testcase, VALID_BOX_KEY_1 + "\n")
    proxy_file = overrides.pop("KIKOKON_PROXY_SECRET_FILE", None) or _write_temp_file(testcase, VALID_PROXY_SECRET + "\n")
    env = {
        "KIKOKON_PROFILE": "organisation",
        "DJANGO_DEBUG": "False",
        "DJANGO_SECRET_KEY": VALID_SECRET_KEY,
        "DJANGO_ALLOWED_HOSTS": "threadweaver.example.org,threadweaver-backend",
        "CORS_ALLOWED_ORIGINS": "https://threadweaver.example.org",
        "KIKOKON_TRUSTED_PROXIES": "10.128.0.0/14",
        "WEBHOOK_SECRET": VALID_WEBHOOK_SECRET,
        "KIKOKON_SECRETS_KEY_FILE": key_file,
        "KIKOKON_PROXY_SECRET_FILE": proxy_file,
    }
    for k, v in overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


class OrganisationProfileDefaultsTests(SimpleTestCase):
    """Prüft die harten Daten-Vorgaben im Profil „organisation“."""

    def test_organisation_profile_data_sets_all_hardening_flags(self):
        org = PROFILES["organisation"]
        self.assertTrue(org["REQUIRE_SECRET_KEY"])
        self.assertTrue(org["STRICT_AUTH"])
        self.assertFalse(org["ALLOW_HEADER_ROLES"])
        self.assertTrue(org["SESSION_COOKIE_SECURE"])
        self.assertTrue(org["CSRF_COOKIE_SECURE"])
        # Der Header gilt für den ganzen Host, hinter einem Portal also auch für fremde Anwendungen: nur bewusst einschalten
        self.assertEqual(org["SECURE_HSTS_SECONDS"], 0)
        self.assertFalse(org["SECURE_HSTS_INCLUDE_SUBDOMAINS"])
        self.assertTrue(org["SECURE_PROXY_SSL_HEADER_ENABLED"])
        self.assertFalse(org["AUTO_MERGE_ENABLED"])
        self.assertFalse(org["CLI_WORKER_ENABLED"])
        self.assertFalse(org["WOL_ENABLED"])
        self.assertTrue(org["SECRETS_KEY_FILE_ONLY"])
        self.assertEqual(org["DJANGO_ALLOWED_HOSTS"], [])


class OrganisationPostgreSQLTests(SimpleTestCase):
    def test_doctor_db_check_postgresql(self):
        database_url = os.environ.get("TW_POSTGRES_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("Keine PostgreSQL-Probedatenbank konfiguriert")
        self.assertTrue(database_url.startswith(("postgres://", "postgresql://")))
        env = {
            "PATH": os.environ.get("PATH", ""),
            **_valid_org_env(self, DATABASE_URL=database_url),
        }
        result = subprocess.run(
            [sys.executable, "manage.py", "doctor_db", "check", "--json"],
            cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"version": 1, "stufe": "ok", "exit_code": 0})

    def test_startup_with_postgresql(self):
        database_url = os.environ.get("TW_POSTGRES_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("Keine PostgreSQL-Probedatenbank konfiguriert")
        self.assertTrue(database_url.startswith(("postgres://", "postgresql://")))
        env = {
            "PATH": os.environ.get("PATH", ""),
            **_valid_org_env(self, DATABASE_URL=database_url),
        }
        # Ausschließlich eine eigens für diesen Probelauf bereitgestellte Datenbank verwenden.
        commands = [
            ["migrate", "--noinput"],
            ["shell", "-c", (
                "from config.wsgi import application; "
                "from django.db import connection; "
                "from django.contrib.auth.models import User; "
                "from django.test import Client; "
                "assert connection.vendor == 'postgresql'; "
                "User.objects.count(); "
                "response = Client().get('/api/v1/health', HTTP_HOST='threadweaver.example.org', secure=True); "
                "assert response.status_code == 200, response.status_code; "
                "assert response.json()['profile'] == 'organisation'; "
                "ready = Client().get('/api/v1/health/ready', HTTP_HOST='threadweaver.example.org', secure=True); "
                "assert ready.status_code == 200 and ready.json() == {'database': 'ok'}"
            )],
        ]
        for command in commands:
            result = subprocess.run(
                [sys.executable, "manage.py", *command],
                cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=180,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_overlap_locking_with_postgresql(self):
        database_url = os.environ.get("TW_POSTGRES_TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("Keine PostgreSQL-Probedatenbank konfiguriert")
        self.assertTrue(database_url.startswith(("postgres://", "postgresql://")))
        env = {
            "PATH": os.environ.get("PATH", ""),
            **_valid_org_env(self, DATABASE_URL=database_url),
        }
        script = (
            "import json\n"
            "from django.db import connection\n"
            "from apps.ai_assistant.models import AgentExecutionRun\n"
            "from apps.projects.models import Project\n"
            "from apps.tasks.models import Task\n"
            "from apps.tasks.overlap import refresh_running_state, store_analysis_result\n"
            "assert connection.vendor == 'postgresql'\n"
            "project = Project.objects.create(name='PG-Overlap-Test')\n"
            "tasks = []\n"
            "try:\n"
            "    for proj in (project, None):\n"
            "        task = Task.objects.create(title='PG-Overlap', project=proj, status='TODO')\n"
            "        tasks.append(task)\n"
            "        out1 = '```json\\n' + json.dumps({'files': ['backend/apps/tasks/overlap.py'], 'symbols': []}) + '\\n```'\n"
            "        r1 = AgentExecutionRun.objects.create(\n"
            "            task=task, title='a1', status='SUCCESS', model_name='worker-claude', skill_used='none', summary=out1\n"
            "        )\n"
            "        task.touch_surface = {'status': 'RUNNING', 'run_id': str(r1.id), 'profile_id': 'worker-claude'}\n"
            "        task.save(update_fields=['touch_surface', 'updated_at'])\n"
            "        s1 = refresh_running_state(task)\n"
            "        assert s1['status'] == 'DONE' and s1['files'] == ['backend/apps/tasks/overlap.py'], s1\n"
            "        task.refresh_from_db()\n"
            "        assert task.touch_surface['status'] == 'DONE' and task.touch_surface['files'] == ['backend/apps/tasks/overlap.py'], task.touch_surface\n"
            "        out2 = '```json\\n' + json.dumps({'files': ['backend/apps/tasks/models.py'], 'symbols': []}) + '\\n```'\n"
            "        r2 = AgentExecutionRun.objects.create(\n"
            "            task=task, title='a2', status='PENDING', model_name='worker-claude', skill_used='none'\n"
            "        )\n"
            "        task.touch_surface = {'status': 'RUNNING', 'run_id': str(r2.id), 'profile_id': 'worker-claude'}\n"
            "        task.save(update_fields=['touch_surface', 'updated_at'])\n"
            "        store_analysis_result(task, {'success': True, 'output': out2, 'run_id': str(r2.id)})\n"
            "        task.refresh_from_db()\n"
            "        assert task.touch_surface['status'] == 'DONE' and task.touch_surface['files'] == ['backend/apps/tasks/models.py'], task.touch_surface\n"
            "finally:\n"
            "    for task in tasks:\n"
            "        task.delete()\n"
            "    project.delete()\n"
        )
        commands = [
            ["migrate", "--noinput"],
            ["shell", "-c", script],
        ]
        for command in commands:
            result = subprocess.run(
                [sys.executable, "manage.py", *command],
                cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=180,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class OrganisationStartupValidationTests(SimpleTestCase):
    """TW-424 Akzeptanzkriterium: Startprüfung mit Tests für jeden Pflichtwert."""

    def test_valid_organisation_config_passes_startup_validation(self):
        env = _valid_org_env(self)
        cfg = load_config(environ=env)
        validate_startup_config(cfg, environ=env)

    def test_valid_organisation_config_with_api_token_instead_of_trusted_proxy_passes(self):
        env = _valid_org_env(
            self,
            KIKOKON_TRUSTED_PROXIES=None,
            KIKOKON_API_TOKEN=VALID_API_TOKEN,
        )
        cfg = load_config(environ=env)
        validate_startup_config(cfg, environ=env)

    def test_non_organisation_profiles_do_not_fail_minimal_startup(self):
        for profile in ("entwicklung", "heimserver"):
            with self.subTest(profile=profile):
                env = {"KIKOKON_PROFILE": profile}
                cfg = load_config(environ=env)
                validate_startup_config(cfg, environ=env)

    def test_rejects_debug_enabled(self):
        env = _valid_org_env(self, DJANGO_DEBUG="true")
        cfg = load_config(environ=env)
        with self.assertRaisesRegex(ImproperlyConfigured, "DJANGO_DEBUG"):
            validate_startup_config(cfg, environ=env)

    def test_rejects_missing_short_or_placeholder_django_secret_key(self):
        bad_keys = [
            None,
            "",
            "zu-kurzer-schluessel",
            "antigravity-dev-insecure-key-for-home-lab-pi-2026",
            "change-me-in-production-vault-secret",
            "bitte-durch-64-zeichen-zufallswert-ersetzen-openssl-rand-base64-48",
            "django-insecure-012345678901234567890123456789012345",
        ]
        for bad in bad_keys:
            with self.subTest(secret_key=bad):
                env = _valid_org_env(self, DJANGO_SECRET_KEY=bad)
                cfg = load_config(environ=env)
                with self.assertRaisesRegex(ImproperlyConfigured, "DJANGO_SECRET_KEY"):
                    validate_startup_config(cfg, environ=env)

    def test_rejects_missing_wildcard_or_localhost_only_allowed_hosts(self):
        bad_hosts = [
            None,
            "",
            "*",
            "threadweaver.example.org,*",
            "localhost,127.0.0.1,testserver",
        ]
        for bad in bad_hosts:
            with self.subTest(allowed_hosts=bad):
                env = _valid_org_env(self, DJANGO_ALLOWED_HOSTS=bad)
                cfg = load_config(environ=env)
                with self.assertRaisesRegex(ImproperlyConfigured, "DJANGO_ALLOWED_HOSTS"):
                    validate_startup_config(cfg, environ=env)

    def test_rejects_disabled_strict_auth(self):
        env = _valid_org_env(self, STRICT_AUTH="false")
        cfg = load_config(environ=env)
        with self.assertRaisesRegex(ImproperlyConfigured, "STRICT_AUTH"):
            validate_startup_config(cfg, environ=env)

    def test_rejects_proxy_without_secret_together_with_all_other_errors(self):
        env = _valid_org_env(self, ALLOW_HEADER_ROLES="true")
        for path in ("", "/fehlt/geheimer-pfad"):
            env["KIKOKON_PROXY_SECRET_FILE"] = path
            with self.subTest(path=path), self.assertRaises(ImproperlyConfigured) as raised:
                validate_startup_config(load_config(environ=env), environ=env)
            self.assertIn("KIKOKON_PROXY_SECRET_FILE", str(raised.exception))
            self.assertIn("ALLOW_HEADER_ROLES", str(raised.exception))
            self.assertNotIn("geheimer-pfad", str(raised.exception))

    def test_rejects_enabled_allow_header_roles(self):
        env = _valid_org_env(self, ALLOW_HEADER_ROLES="true")
        cfg = load_config(environ=env)
        with self.assertRaisesRegex(ImproperlyConfigured, "ALLOW_HEADER_ROLES"):
            validate_startup_config(cfg, environ=env)

    def test_unknown_role_of_the_api_token_stops_the_start(self):
        for role in ("DEVELOPR", "ADMIN,DEVELOPER", "keine"):
            env = _valid_org_env(self, KIKOKON_API_TOKEN=VALID_API_TOKEN, KIKOKON_API_TOKEN_ROLE=role)
            with self.subTest(role), self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_API_TOKEN_ROLE.*DEVELOPER"):
                validate_startup_config(load_config(environ=env), environ=env)
        # Auch ohne Token: Er kommt oft erst im Notfall dazu, dann soll die Rolle schon stimmen
        env = _valid_org_env(self, KIKOKON_API_TOKEN_ROLE="DEVELOPR")
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_API_TOKEN_ROLE"):
            validate_startup_config(load_config(environ=env), environ=env)
        for role in ("admin", " OPERATOR ", ""):
            env = _valid_org_env(self, KIKOKON_API_TOKEN=VALID_API_TOKEN, KIKOKON_API_TOKEN_ROLE=role)
            validate_startup_config(load_config(environ=env), environ=env)

    def test_rejects_missing_auth_source_or_unsafe_proxies_or_weak_api_token(self):
        # Weder Trusted Proxy noch API-Token gesetzt
        env_none = _valid_org_env(self, KIKOKON_TRUSTED_PROXIES=None, KIKOKON_API_TOKEN=None)
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_TRUSTED_PROXIES|KIKOKON_API_TOKEN"):
            validate_startup_config(load_config(environ=env_none), environ=env_none)

        # Unsichere Proxy-CIDRs (alle Netze oder ungültig)
        for bad_proxy in ("0.0.0.0/0", "::/0", "nicht-eine-ip"):
            with self.subTest(trusted_proxies=bad_proxy):
                env_proxy = _valid_org_env(self, KIKOKON_TRUSTED_PROXIES=bad_proxy)
                with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_TRUSTED_PROXIES"):
                    validate_startup_config(load_config(environ=env_proxy), environ=env_proxy)

        # Kurzer oder Platzhalter-API-Token
        for bad_token in ("kurz", "bitte-durch-enterprise-bearer-token-ersetzen"):
            with self.subTest(api_token=bad_token):
                env_tok = _valid_org_env(
                    self,
                    KIKOKON_TRUSTED_PROXIES=None,
                    KIKOKON_API_TOKEN=bad_token,
                )
                with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_API_TOKEN"):
                    validate_startup_config(load_config(environ=env_tok), environ=env_tok)

    def test_rejects_insecure_cookies_and_hsts(self):
        cases = [
            ("SESSION_COOKIE_SECURE", "false"),
            ("CSRF_COOKIE_SECURE", "false"),
            ("SECURE_HSTS_SECONDS", "-1"),
            ("SECURE_HSTS_SECONDS", "ein Jahr"),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                env = _valid_org_env(self, **{key: value})
                cfg = load_config(environ=env)
                with self.assertRaisesRegex(ImproperlyConfigured, key):
                    validate_startup_config(cfg, environ=env)

    def test_hsts_is_off_until_someone_chooses_a_duration(self):
        for value, expected in ((None, 0), ("", 0), ("0", 0), ("300", 300), ("31536000", 31536000)):
            with self.subTest(value=value):
                env = _valid_org_env(self, SECURE_HSTS_SECONDS=value)
                cfg = load_config(environ=env)
                validate_startup_config(cfg, environ=env)
                self.assertEqual(cfg.get_int("SECURE_HSTS_SECONDS"), expected)
                self.assertFalse(cfg.get_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS"))

    def test_rejects_unsafe_cors_settings(self):
        env_all = _valid_org_env(self, CORS_ALLOW_ALL_ORIGINS="true")
        with self.assertRaisesRegex(ImproperlyConfigured, "CORS_ALLOW_ALL_ORIGINS"):
            validate_startup_config(load_config(environ=env_all), environ=env_all)

        env_http = _valid_org_env(self, CORS_ALLOWED_ORIGINS="http://threadweaver.example.org")
        with self.assertRaisesRegex(ImproperlyConfigured, "CORS_ALLOWED_ORIGINS"):
            validate_startup_config(load_config(environ=env_http), environ=env_http)

    def test_rejects_missing_weak_or_optional_webhook_secret(self):
        for bad_secret in (None, "", "kurz", "bitte-durch-zufaelliges-webhook-secret-fuer-cicd-und-ticketsysteme-ersetzen"):
            with self.subTest(webhook_secret=bad_secret):
                env = _valid_org_env(self, WEBHOOK_SECRET=bad_secret)
                with self.assertRaisesRegex(ImproperlyConfigured, "WEBHOOK_SECRET"):
                    validate_startup_config(load_config(environ=env), environ=env)

        env_opt = _valid_org_env(self, WEBHOOK_SECRET_OPTIONAL="true")
        with self.assertRaisesRegex(ImproperlyConfigured, "WEBHOOK_SECRET_OPTIONAL"):
            validate_startup_config(load_config(environ=env_opt), environ=env_opt)

    def test_rejects_enabled_auto_merge_cli_worker_or_wol(self):
        for key in ("AUTO_MERGE_ENABLED", "CLI_WORKER_ENABLED", "WOL_ENABLED"):
            with self.subTest(key=key):
                env = _valid_org_env(self, **{key: "true"})
                cfg = load_config(environ=env)
                with self.assertRaisesRegex(ImproperlyConfigured, key):
                    validate_startup_config(cfg, environ=env)

    def test_rejects_secrets_key_env_var_and_invalid_key_file(self):
        # Umgebungsvariable KIKOKON_SECRETS_KEY muss im Profil organisation abgelehnt werden
        env_with_var = _valid_org_env(self, KIKOKON_SECRETS_KEY=VALID_BOX_KEY_1)
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY"):
            validate_startup_config(load_config(environ=env_with_var), environ=env_with_var)

        # SECRETS_KEY_FILE_ONLY darf nicht abgeschaltet werden
        env_file_only_off = _valid_org_env(self, SECRETS_KEY_FILE_ONLY="false")
        with self.assertRaisesRegex(ImproperlyConfigured, "SECRETS_KEY_FILE_ONLY"):
            validate_startup_config(load_config(environ=env_file_only_off), environ=env_file_only_off)

        # Fehlende Pfadangabe
        env_missing = _valid_org_env(self, KIKOKON_SECRETS_KEY_FILE="")
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY_FILE"):
            validate_startup_config(load_config(environ=env_missing), environ=env_missing)

        # Nicht vorhandene Datei
        env_nonexistent = _valid_org_env(self, KIKOKON_SECRETS_KEY_FILE="/nicht/vorhanden/secrets.key")
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY_FILE"):
            validate_startup_config(load_config(environ=env_nonexistent), environ=env_nonexistent)

        # Leere Datei
        empty_file = _write_temp_file(self, "\n   \n")
        env_empty = _valid_org_env(self, KIKOKON_SECRETS_KEY_FILE=empty_file)
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY_FILE"):
            validate_startup_config(load_config(environ=env_empty), environ=env_empty)

        # Zu kurzer Schlüssel in der Datei
        short_file = _write_temp_file(self, "zu-kurz\n")
        env_short = _valid_org_env(self, KIKOKON_SECRETS_KEY_FILE=short_file)
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY_FILE"):
            validate_startup_config(load_config(environ=env_short), environ=env_short)

        # Platzhalter-Schlüssel in der Datei
        placeholder_file = _write_temp_file(self, "change-me-in-production-secrets-box-key-123456\n")
        env_placeholder = _valid_org_env(self, KIKOKON_SECRETS_KEY_FILE=placeholder_file)
        with self.assertRaisesRegex(ImproperlyConfigured, "KIKOKON_SECRETS_KEY_FILE"):
            validate_startup_config(load_config(environ=env_placeholder), environ=env_placeholder)

    def test_django_process_startup_aborts_on_missing_value_and_succeeds_when_complete(self):
        # 1. Start mit fehlendem Pflichtwert bricht mit klarer Meldung ab
        incomplete_env = {
            "PATH": os.environ.get("PATH", ""),
            "KIKOKON_PROFILE": "organisation",
        }
        proc_fail = subprocess.run(
            [sys.executable, "manage.py", "check"],
            cwd=str(BACKEND_DIR),
            env=incomplete_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc_fail.returncode, 0)
        combined_err = proc_fail.stdout + proc_fail.stderr
        self.assertIn("ImproperlyConfigured", combined_err)
        self.assertIn("DJANGO_SECRET_KEY", combined_err)
        self.assertIn("KIKOKON_SECRETS_KEY_FILE", combined_err)

        # 2. Start mit vollständiger, sicherer Konfiguration gelingt und setzt sichere Cookies, aber kein HSTS
        complete_env = {"PATH": os.environ.get("PATH", ""), **_valid_org_env(self)}
        proc_ok = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
                    "django.setup(); from django.conf import settings; "
                    "assert settings.SESSION_COOKIE_SECURE is True; "
                    "assert settings.CSRF_COOKIE_SECURE is True; "
                    "assert settings.SECURE_HSTS_SECONDS == 0; "
                    "assert settings.SECURE_HSTS_INCLUDE_SUBDOMAINS is False; "
                    "assert settings.STRICT_AUTH is True; "
                    "assert settings.AUTO_MERGE_ENABLED is False; "
                    "assert settings.CLI_WORKER_ENABLED is False; "
                    "assert settings.WOL_ENABLED is False; "
                    "assert settings.SECRETS_KEY_FILE_ONLY is True; "
                    "print('ORG_SETTINGS_OK')"
                ),
            ],
            cwd=str(BACKEND_DIR),
            env=complete_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertIn("ORG_SETTINGS_OK", proc_ok.stdout)


class OrganisationSecretsKeyFileAndRotationTests(TestCase):
    """TW-424: Schlüssel aus Datei, Umgebungsvariable im Profil organisation abgelehnt, Rotation."""

    def test_organisation_reads_key_from_file_and_rejects_env_variable(self):
        key_file = _write_temp_file(self, VALID_BOX_KEY_1 + "\n")

        # Ohne Datei, nur mit Umgebungsvariable -> abgelehnt
        with override_settings(KIKOKON_PROFILE="organisation", KIKOKON_SECRETS_KEY_FILE=""):
            with patch.dict(os.environ, {secret_box.KEY_ENV: VALID_BOX_KEY_1}, clear=False):
                os.environ.pop(secret_box.KEY_FILE_ENV, None)
                self.assertFalse(secret_box.key_configured())
                with self.assertRaises(secret_box.SecretsKeyEnvForbidden):
                    secret_box.encrypt_text("geheim")

        # Auch wenn Datei gesetzt ist, wird zusätzlich gesetzte Umgebungsvariable abgelehnt
        with override_settings(KIKOKON_PROFILE="organisation", KIKOKON_SECRETS_KEY_FILE=key_file):
            with patch.dict(os.environ, {secret_box.KEY_ENV: VALID_BOX_KEY_1}, clear=False):
                self.assertFalse(secret_box.key_configured())
                with self.assertRaises(secret_box.SecretsKeyEnvForbidden):
                    secret_box.encrypt_text("geheim")

        # Ausschließlich aus Datei (Umgebungsvariable leer/nicht gesetzt) -> funktioniert
        with override_settings(KIKOKON_PROFILE="organisation", KIKOKON_SECRETS_KEY_FILE=key_file):
            with patch.dict(os.environ, {secret_box.KEY_ENV: ""}, clear=False):
                self.assertTrue(secret_box.key_configured())
                token = secret_box.encrypt_text("nur-aus-datei")
                self.assertEqual(secret_box.decrypt_text(token), "nur-aus-datei")

    def test_multi_key_file_and_rotate_secrets_key_command(self):
        key_file = _write_temp_file(self, VALID_BOX_KEY_1 + "\n")
        project = Project.objects.create(name="Org-Portal")
        apex_stage = ProjectStage.objects.create(project=project, name="apexprod", deploy_kind="apex")
        container_stage = ProjectStage.objects.create(project=project, name="appprod", deploy_kind="container")

        with override_settings(KIKOKON_PROFILE="organisation", KIKOKON_SECRETS_KEY_FILE=key_file):
            with patch.dict(os.environ, {secret_box.KEY_ENV: ""}, clear=False):
                apex.store_credentials(apex_stage, db_password="apex-db-password", test_user="tester", test_password="smoke-password")
                container.store_secrets(container_stage, db_password="container-db-password", registry_token="reg-token-123")

                # Schritt 1 der Rotation: neuen Schlüssel in Zeile 1, alten in Zeile 2 schreiben
                Path(key_file).write_text(f"{VALID_BOX_KEY_2}\n{VALID_BOX_KEY_1}\n", encoding="utf-8")

                # Alte Geheimnisse bleiben während der Rotation lesbar
                apex_stage.refresh_from_db()
                self.assertEqual(secret_box.decrypt_text(apex_stage.apex_password_enc), "apex-db-password")
                self.assertTrue(secret_box.needs_reencrypt(apex_stage.apex_password_enc))

                # Dry-Run ändert nichts, meldet aber die betroffenen Felder
                dry_out = StringIO()
                call_command("rotate_secrets_key", "--dry-run", stdout=dry_out)
                apex_stage.refresh_from_db()
                self.assertTrue(secret_box.needs_reencrypt(apex_stage.apex_password_enc))
                self.assertIn("4", dry_out.getvalue())

                # Echte Rotation verschlüsselt alle gespeicherten Zugangsdaten mit dem neuen Schlüssel neu
                rot_out = StringIO()
                call_command("rotate_secrets_key", stdout=rot_out)

                # Schritt 2: alten Schlüssel entfernen -> alle Daten bleiben entschlüsselbar
                Path(key_file).write_text(f"{VALID_BOX_KEY_2}\n", encoding="utf-8")

                apex_stage.refresh_from_db()
                cfg = container.get_config(container_stage)
                self.assertEqual(secret_box.decrypt_text(apex_stage.apex_password_enc), "apex-db-password")
                self.assertEqual(secret_box.decrypt_text(apex_stage.apex_test_password_enc), "smoke-password")
                self.assertEqual(secret_box.decrypt_text(cfg.db_password_enc), "container-db-password")
                self.assertEqual(secret_box.decrypt_text(cfg.registry_token_enc), "reg-token-123")

                # Verifikation bestätigt, dass alle Felder mit dem Primärschlüssel verschlüsselt sind
                verify_out = StringIO()
                call_command("rotate_secrets_key", "--verify", stdout=verify_out)
                self.assertIn("OK", verify_out.getvalue())


class OrganisationRuntimeHardeningTests(TestCase):
    """Prüft Laufzeit-Absicherung im Profil „organisation“: Auth, Header, Auto-Merge, CLI-Worker, WoL."""

    def setUp(self):
        self.factory = RequestFactory()
        self.auth = KIKokonAuth()
        self.project = Project.objects.create(name="Org-App", repo_path="/srv/repos/org-app")
        app = Application.objects.create(name="Org-App", git_url="https://git.example.org/org/app.git")
        ProjectApplication.objects.create(project=self.project, application=app, is_primary=True)
        self.release = ProjectRelease.objects.create(project=self.project, title="Release 1.0", version="1.0.0")
        self.task = Task.objects.create(project=self.project, release=self.release, title="Task 1", status="TODO")
        self.user = User.objects.create(username="anna")
        UserProfile.objects.create(user=self.user, display_name="Anna", role="DEVELOPER")

    @override_settings(
        KIKOKON_PROFILE="organisation",
        KIKOKON_API_TOKEN=VALID_API_TOKEN,
        KIKOKON_API_TOKEN_ROLE="DEVELOPER",
        KIKOKON_TRUSTED_PROXIES=["10.0.0.10"],
        KIKOKON_PROXY_SECRET=VALID_PROXY_SECRET,
    )
    def test_requires_auth_and_never_accepts_role_from_headers(self):
        # Anonyme Anfrage mit Rollen-Headern -> 401
        res_anon = self.client.get(
            "/api/v1/tasks",
            headers={
                "X-KIKokon-User": "admin",
                "X-KIKokon-Role": "ADMIN",
                "X-Forwarded-User": "admin",
                "X-Forwarded-Role": "ADMIN",
            },
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(res_anon.status_code, 401)

        # Authentifiziert per Token (DEVELOPER) + X-KIKokon-Role: ADMIN -> bleibt DEVELOPER
        req_token = self.factory.get(
            "/api/v1/tasks",
            HTTP_AUTHORIZATION=f"Bearer {VALID_API_TOKEN}",
            HTTP_X_KIKOKON_ROLE="ADMIN",
            HTTP_X_FORWARDED_ROLE="ADMIN",
        )
        identity_token = self.auth(req_token)
        self.assertIsNotNone(identity_token)
        self.assertEqual(identity_token["role"], "DEVELOPER")

        # Authentifiziert per Trusted Proxy (anna = DEVELOPER) + X-Forwarded-Role/X-KIKokon-Role: ADMIN -> bleibt DEVELOPER
        req_proxy = self.factory.get(
            "/api/v1/tasks",
            REMOTE_ADDR="10.0.0.10",
            HTTP_X_KIKOKON_PROXY_SECRET=VALID_PROXY_SECRET,
            HTTP_X_FORWARDED_USER="anna",
            HTTP_X_FORWARDED_ROLE="ADMIN",
            HTTP_X_KIKOKON_ROLE="ADMIN",
        )
        identity_proxy = self.auth(req_proxy)
        self.assertIsNotNone(identity_proxy)
        self.assertEqual(identity_proxy["role"], "DEVELOPER")

        # Die gemeinsame Funktion und der Posteingang lesen X-KIKokon-Role ebenfalls nicht
        from apps.collaboration.inbox_service import _resolve_actor
        from config.actor import actor_role

        bare_req = self.factory.get("/api/v1/concepts", HTTP_X_KIKOKON_ROLE="ADMIN", HTTP_X_KIKOKON_USER="admin")
        self.assertEqual(actor_role(bare_req), "")
        _, inbox_role = _resolve_actor(bare_req)
        self.assertEqual(inbox_role, "DEVELOPER")

    @override_settings(
        KIKOKON_PROFILE="organisation",
        KIKOKON_API_TOKEN=VALID_API_TOKEN,
        KIKOKON_API_TOKEN_ROLE="ADMIN",
    )
    def test_auto_merge_is_disabled_in_organisation_profile(self):
        # Selbst wenn DB-Feld auf True steht, ist Auto-Merge im Profil organisation aus
        cfg = SystemSettings.get_solo()
        cfg.release_auto_merge_enabled = True
        cfg.save(update_fields=["release_auto_merge_enabled"])

        self.assertFalse(release_automation._auto_merge_allowed())
        self.assertFalse(SystemSettings.default_values()["release_auto_merge_enabled"])

        # API-Status meldet nur MANUAL
        status_resp = self.client.get(
            f"/api/v1/automation/releases/{self.release.id}",
            headers={"Authorization": f"Bearer {VALID_API_TOKEN}"},
        )
        self.assertEqual(status_resp.status_code, 200)
        self.assertFalse(status_resp.json()["auto_merge_enabled"])
        self.assertEqual(status_resp.json()["available_merge_rules"], ["MANUAL"])

        # Start mit AUTO_AFTER_CI wird abgelehnt
        start_resp = self.client.post(
            f"/api/v1/automation/releases/{self.release.id}/start",
            data='{"merge_rule": "AUTO_AFTER_CI"}',
            content_type="application/json",
            headers={"Authorization": f"Bearer {VALID_API_TOKEN}"},
        )
        self.assertEqual(start_resp.status_code, 409)

        # Einstellungen lassen Einschalten von release_auto_merge_enabled nicht zu
        put_resp = self.client.put(
            "/api/v1/settings/",
            data='{"release_auto_merge_enabled": true}',
            content_type="application/json",
            headers={"Authorization": f"Bearer {VALID_API_TOKEN}"},
        )
        self.assertEqual(put_resp.status_code, 403)

        # GET /settings/ meldet effektiv False
        get_resp = self.client.get(
            "/api/v1/settings/",
            headers={"Authorization": f"Bearer {VALID_API_TOKEN}"},
        )
        self.assertEqual(get_resp.status_code, 200)
        self.assertFalse(get_resp.json()["release_auto_merge_enabled"])

    @override_settings(
        KIKOKON_PROFILE="organisation",
        KIKOKON_API_TOKEN=VALID_API_TOKEN,
        KIKOKON_API_TOKEN_ROLE="ADMIN",
        WORKER_HOST="worker.example.org",
        WORKER_MAC="00:00:5e:00:53:01",
        WORKER_BROADCAST="192.0.2.255",
    )
    def test_cli_worker_and_wol_are_disabled_in_organisation_profile(self):
        worker = WorkerService()
        self.assertEqual(worker.base_url, "")
        self.assertEqual(worker.mac, "")

        with patch("apps.ai_assistant.worker_service.requests.get") as req_get, \
                patch("apps.ai_assistant.worker_service.socket.socket") as sock_mock:
            status = worker.get_status()
            self.assertFalse(status["is_awake"])
            self.assertFalse(status["agent_reachable"])
            self.assertIn("deaktiviert", status["status_detail"].lower())
            req_get.assert_not_called()

            wake_res = worker.wake(wait_for_online=False)
            self.assertFalse(wake_res["success"])
            self.assertIn("deaktiviert", wake_res["message"].lower())
            sock_mock.assert_not_called()

            with self.assertRaisesRegex(ValueError, "deaktiviert"):
                worker.send_magic_packet()
            sock_mock.assert_not_called()

            exec_res = worker.execute_cli(cli="claude", prompt="Hallo")
            self.assertFalse(exec_res["success"])
            self.assertIn("deaktiviert", (exec_res.get("error") or "").lower())

        auth_headers = {"Authorization": f"Bearer {VALID_API_TOKEN}"}
        wake_http = self.client.post("/api/v1/ai/worker/wake", content_type="application/json", headers=auth_headers)
        self.assertEqual(wake_http.status_code, 403)

        sleep_http = self.client.post("/api/v1/ai/worker/sleep", content_type="application/json", headers=auth_headers)
        self.assertEqual(sleep_http.status_code, 403)

        exec_http = self.client.post(
            "/api/v1/ai/worker/execute",
            data='{"cli": "claude", "prompt": "Hallo"}',
            content_type="application/json",
            headers=auth_headers,
        )
        self.assertEqual(exec_http.status_code, 403)

    @override_settings(
        SECURE_HSTS_SECONDS=31536000,
        SECURE_HSTS_INCLUDE_SUBDOMAINS=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_hsts_header_sent_over_https_proxy(self):
        resp = self.client.get("/api/v1/health", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(resp.status_code, 200)
        hsts = resp.headers.get("Strict-Transport-Security", "")
        self.assertIn("max-age=31536000", hsts)
        self.assertIn("includeSubDomains", hsts)

    @override_settings(SECURE_HSTS_SECONDS=0, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    def test_no_hsts_header_by_default(self):
        resp = self.client.get("/api/v1/health", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual((resp.status_code, resp.headers.get("Strict-Transport-Security")), (200, None))


class OrganisationKeyRotationDocsTests(SimpleTestCase):
    """TW-424 Akzeptanzkriterium: Dokumentierte Rotation des Schlüssels."""

    def test_key_rotation_is_documented(self):
        doc_path = REPO_ROOT / "docs" / "installation" / "organisation.md"
        self.assertTrue(doc_path.is_file(), "docs/installation/organisation.md fehlt.")
        text = doc_path.read_text(encoding="utf-8")
        self.assertIn("KIKOKON_SECRETS_KEY_FILE", text)
        self.assertIn("KIKOKON_SECRETS_KEY", text)
        self.assertIn("rotate_secrets_key", text)
        self.assertIn("Rotation", text)
        self.assertNotIn("192.168.", text)
        self.assertNotIn("team", text.lower())


class ComposeGuideTests(SimpleTestCase):
    """Jeder Compose-Aufruf aus der Anleitung startet mit der ausgefüllten Vorlage deploy/compose.env.example."""

    filled = {
        "KIKOKON_CONFIG_FILE": "",  # sonst muss die Datei schon im Volume liegen (docs/installation.md, Abschnitt 3.4a)
        "DJANGO_ALLOWED_HOSTS": "kikokon.example.org",
        "CSRF_TRUSTED_ORIGINS": "https://portal.example.org",
        "KIKOKON_TRUSTED_PROXIES": "10.128.0.0/14",
        "KIKOKON_PROXY_GROUP_ROLES": "tw-admins=ADMIN",
    }

    def text(self, path: str) -> str:
        return (REPO_ROOT / path).read_text(encoding="utf-8")

    def calls(self) -> list[list[str]]:
        guide = re.sub(r"\\\n\s*", "", self.text("docs/installation/organisation.md"))
        return [re.findall(r"-f (\S+)", line) for line in guide.splitlines() if "docker compose" in line and " -f " in line]

    def backend_environment(self, files: list[str], **values: str) -> dict[str, str]:
        template = dict(line.split("=", 1) for line in self.text("deploy/compose.env.example").splitlines() if re.match(r"[A-Z_0-9]+=", line))
        template = {name: re.sub(r"<.*>", VALID_SECRET_KEY, value) for name, value in template.items()} | self.filled | values

        def resolve(value: str) -> str:
            return re.sub(r"\$\{(\w+)(?::([-?])([^}]*))?\}", lambda m: template.get(m[1]) or (m[3] if m[2] == "-" else ""), value)

        environment, secrets = {}, {}
        for file in files:
            compose = yaml.safe_load(self.text(file))
            backend = compose["services"].get("backend", {})
            environment |= dict(entry.split("=", 1) for entry in backend.get("environment", []))
            # Nur was der Dienst auch einbindet, gibt es im Container
            secrets |= {f"/run/secrets/{name}": resolve(compose["secrets"][name]["file"]) for name in backend.get("secrets", [])}
        return {name: secrets.get(value, value) for name, value in ((name, resolve(value)) for name, value in environment.items())}

    def test_every_call_in_the_guide_starts(self):
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        sources = {
            "KIKOKON_SECRETS_KEY_SOURCE": _write_temp_file(self, VALID_BOX_KEY_1 + "\n"),
            "KIKOKON_PROXY_SECRET_SOURCE": _write_temp_file(self, VALID_PROXY_SECRET + "\n"),
        }
        for files in calls:
            with self.subTest(files=files):
                env = self.backend_environment(files, **sources)
                self.assertEqual(env["KIKOKON_PROFILE"], "organisation")
                validate_startup_config(load_config(environ=env), environ=env)

    def test_emergency_token_reaches_the_backend(self):
        for files in self.calls():
            env = self.backend_environment(files, KIKOKON_API_TOKEN=VALID_API_TOKEN, KIKOKON_API_TOKEN_ROLE="ADMIN")
            self.assertEqual((env.get("KIKOKON_API_TOKEN"), env.get("KIKOKON_API_TOKEN_ROLE")), (VALID_API_TOKEN, "ADMIN"), files)
