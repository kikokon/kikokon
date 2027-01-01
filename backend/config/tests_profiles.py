"""Tests für den Betriebsprofil-Mechanismus mit Vorrangregel (TW-420).

Prüft:
- Vorrangregel: Umgebung > Datei > Profil > neutraler Standard (jede Ebene)
- Zuordnung alter Instanzmodi (local-pc, raspberry-pi, openshift)
- Sicheres YAML-Laden über KIKOKON_CONFIG_FILE (yaml.safe_load)
- Health-Endpunkt meldet das aktive Profil, aber keinerlei Konfigurationswerte
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, SimpleTestCase, override_settings

from config.private_markers import find_private
from config.profiles import (
    DEFAULT_PROFILE,
    DEFAULT_STAGE,
    INSTANCE_MODE_TO_PROFILE,
    INSTANCE_MODE_TO_STAGE,
    NEUTRAL_DEFAULTS,
    PROFILES,
    VALID_PROFILES,
    VALID_STAGES,
    active_stage,
    has_capability,
    load_config,
    resolve_profile,
    resolve_stage,
    tracks_running_prod_commit,
)
from config.private_markers import private_only


class ProfilePrecedenceTests(SimpleTestCase):
    def test_check_writes_logs_only_to_job_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = Path(tmp) / "backend"
            for name in ("config", "apps"):
                shutil.copytree(Path(settings.BASE_DIR) / name, backend / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(Path(settings.BASE_DIR) / "manage.py", backend)
            data = Path(tmp) / "job" / "data"
            result = subprocess.run(
                [sys.executable, "-B", "manage.py", "check"], cwd=backend,
                env={**os.environ, "KIKOKON_DATA_DIR": str(data)}, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((backend / "data").exists())
            self.assertTrue((data / "logs" / "kikokon.log").is_file())

    def _write_yaml(self, content: str) -> str:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8")
        tmp.write(content)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return tmp.name

    def test_three_profiles_exist_as_neutral_data(self):
        self.assertEqual(set(VALID_PROFILES), {"entwicklung", "heimserver", "organisation"})
        self.assertEqual(set(PROFILES.keys()), set(VALID_PROFILES))
        serialized = repr((NEUTRAL_DEFAULTS, PROFILES))
        self.assertNotIn("192.168.", serialized)
        self.assertEqual(find_private(serialized), [])

    def test_level_4_neutral_default_applies_when_nothing_else_sets_key(self):
        cfg = load_config(environ={"KIKOKON_PROFILE": "heimserver"})
        self.assertEqual(cfg.source_of("OLLAMA_DEFAULT_MODEL"), "default")
        self.assertEqual(cfg.get_str("OLLAMA_DEFAULT_MODEL"), NEUTRAL_DEFAULTS["OLLAMA_DEFAULT_MODEL"])
        self.assertEqual(cfg.source_of("FORGEJO_BASE_URL"), "default")
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "")
        self.assertEqual(cfg.source_of("DEPLOY_TRIGGER_WAIT_SECONDS"), "default")
        self.assertEqual(cfg.get_float("DEPLOY_TRIGGER_WAIT_SECONDS"), 4.0)
        self.assertFalse(cfg.get_bool("WEBHOOK_SECRET_OPTIONAL"))

    def test_level_3_profile_overrides_neutral_default(self):
        dev = load_config(environ={"KIKOKON_PROFILE": "entwicklung"})
        home = load_config(environ={"KIKOKON_PROFILE": "heimserver"})
        org = load_config(environ={"KIKOKON_PROFILE": "organisation"})

        # OLLAMA_BASE_URL: neutral "" -> entwicklung "http://127.0.0.1:11434"
        self.assertEqual(dev.source_of("OLLAMA_BASE_URL"), "profile")
        self.assertEqual(dev.get_str("OLLAMA_BASE_URL"), "http://127.0.0.1:11434")

        # DEPLOY_ALLOWED_HOSTS: neutral [] -> heimserver ["watchtower"], organisation []
        self.assertEqual(home.source_of("DEPLOY_ALLOWED_HOSTS"), "profile")
        self.assertEqual(home.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True), ["watchtower"])
        self.assertEqual(org.source_of("DEPLOY_ALLOWED_HOSTS"), "profile")
        self.assertEqual(org.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True), [])

        # REQUIRE_SECRET_KEY / STRICT_AUTH: neutral False -> organisation True
        self.assertFalse(dev.get_bool("REQUIRE_SECRET_KEY"))
        self.assertFalse(home.get_bool("REQUIRE_SECRET_KEY"))
        self.assertEqual(org.source_of("REQUIRE_SECRET_KEY"), "profile")
        self.assertTrue(org.get_bool("REQUIRE_SECRET_KEY"))
        self.assertTrue(org.get_bool("STRICT_AUTH"))

    def test_level_2_yaml_file_overrides_profile_and_neutral_default(self):
        yaml_path = self._write_yaml(
            "OLLAMA_BASE_URL: https://ollama.example.org\n"
            "FORGEJO_BASE_URL: https://git.example.org/\n"
            "DEPLOY_ALLOWED_HOSTS:\n"
            "  - deploy.example.org\n"
            "  - watchtower\n"
            "DEPLOY_TRIGGER_WAIT_SECONDS: 9.5\n"
            "REQUIRE_SECRET_KEY: false\n"
            "CORS_ALLOWED_ORIGINS: []\n"
        )
        cfg = load_config(
            environ={
                "KIKOKON_PROFILE": "organisation",
                "KIKOKON_CONFIG_FILE": yaml_path,
            }
        )
        self.assertEqual(cfg.source_of("OLLAMA_BASE_URL"), "file")
        self.assertEqual(cfg.get_str("OLLAMA_BASE_URL"), "https://ollama.example.org")
        self.assertEqual(cfg.source_of("FORGEJO_BASE_URL"), "file")
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "https://git.example.org/")
        self.assertEqual(cfg.source_of("DEPLOY_ALLOWED_HOSTS"), "file")
        self.assertEqual(
            cfg.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True),
            ["deploy.example.org", "watchtower"],
        )
        self.assertEqual(cfg.source_of("DEPLOY_TRIGGER_WAIT_SECONDS"), "file")
        self.assertEqual(cfg.get_float("DEPLOY_TRIGGER_WAIT_SECONDS"), 9.5)
        # Explizites false in Datei überschreibt Profilwert true
        self.assertEqual(cfg.source_of("REQUIRE_SECRET_KEY"), "file")
        self.assertFalse(cfg.get_bool("REQUIRE_SECRET_KEY"))
        # Explizite leere Liste in Datei bleibt erhalten
        self.assertEqual(cfg.source_of("CORS_ALLOWED_ORIGINS"), "file")
        self.assertEqual(cfg.get_list("CORS_ALLOWED_ORIGINS"), [])

    def test_level_1_env_overrides_file_profile_and_neutral_default(self):
        yaml_path = self._write_yaml(
            "OLLAMA_BASE_URL: https://ollama-file.example.org\n"
            "FORGEJO_BASE_URL: https://git-file.example.org\n"
            "DEPLOY_ALLOWED_HOSTS:\n"
            "  - file-host.example.org\n"
            "DJANGO_DEBUG: false\n"
        )
        cfg = load_config(
            environ={
                "KIKOKON_PROFILE": "entwicklung",
                "KIKOKON_CONFIG_FILE": yaml_path,
                "OLLAMA_BASE_URL": "https://ollama-env.example.org",
                "FORGEJO_BASE_URL": "https://git-env.example.org",
                "DEPLOY_ALLOWED_HOSTS": "env-host.example.org, second.example.org",
                "DJANGO_DEBUG": "true",
            }
        )
        self.assertEqual(cfg.source_of("OLLAMA_BASE_URL"), "env")
        self.assertEqual(cfg.get_str("OLLAMA_BASE_URL"), "https://ollama-env.example.org")
        self.assertEqual(cfg.source_of("FORGEJO_BASE_URL"), "env")
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "https://git-env.example.org")
        self.assertEqual(cfg.source_of("DEPLOY_ALLOWED_HOSTS"), "env")
        self.assertEqual(
            cfg.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True),
            ["env-host.example.org", "second.example.org"],
        )
        self.assertEqual(cfg.source_of("DJANGO_DEBUG"), "env")
        self.assertTrue(cfg.get_bool("DJANGO_DEBUG"))

    def test_full_precedence_ladder_on_same_setting(self):
        """Schrittweiser Abbau auf demselben Schlüssel: Umgebung > Datei > Profil > neutraler Standard."""
        yaml_path = self._write_yaml("OLLAMA_BASE_URL: https://from-file.example.org\n")

        # 1. Umgebung schlägt Datei, Profil und neutralen Standard
        c_env = load_config(
            environ={
                "KIKOKON_PROFILE": "entwicklung",
                "KIKOKON_CONFIG_FILE": yaml_path,
                "OLLAMA_BASE_URL": "https://from-env.example.org",
            }
        )
        self.assertEqual(c_env.source_of("OLLAMA_BASE_URL"), "env")
        self.assertEqual(c_env.get_str("OLLAMA_BASE_URL"), "https://from-env.example.org")

        # 2. Datei schlägt Profil und neutralen Standard
        c_file = load_config(
            environ={
                "KIKOKON_PROFILE": "entwicklung",
                "KIKOKON_CONFIG_FILE": yaml_path,
            }
        )
        self.assertEqual(c_file.source_of("OLLAMA_BASE_URL"), "file")
        self.assertEqual(c_file.get_str("OLLAMA_BASE_URL"), "https://from-file.example.org")

        # 3. Profil schlägt neutralen Standard
        c_profile = load_config(environ={"KIKOKON_PROFILE": "entwicklung"})
        self.assertEqual(c_profile.source_of("OLLAMA_BASE_URL"), "profile")
        self.assertEqual(c_profile.get_str("OLLAMA_BASE_URL"), "http://127.0.0.1:11434")

        # 4. Neutraler Standard greift, wenn weder Umgebung, Datei noch Profil den Schlüssel setzen
        c_default = load_config(environ={"KIKOKON_PROFILE": "heimserver"})
        self.assertEqual(c_default.source_of("FORGEJO_BASE_URL"), "default")
        self.assertEqual(c_default.get_str("FORGEJO_BASE_URL"), NEUTRAL_DEFAULTS["FORGEJO_BASE_URL"])

    def test_empty_env_and_yaml_null_fall_through(self):
        yaml_path = self._write_yaml(
            "OLLAMA_BASE_URL:\n"
            "forgejo_base_url: https://lowercase-key.example.org\n"
        )
        cfg = load_config(
            environ={
                "KIKOKON_PROFILE": "entwicklung",
                "KIKOKON_CONFIG_FILE": yaml_path,
                "FORGEJO_BASE_URL": "   ",
            }
        )
        # YAML null fällt aufs Profil zurück
        self.assertEqual(cfg.source_of("OLLAMA_BASE_URL"), "profile")
        self.assertEqual(cfg.get_str("OLLAMA_BASE_URL"), "http://127.0.0.1:11434")
        # Leere Env-Variable überschreibt Datei nicht; Kleinschreibung in YAML wird akzeptiert
        self.assertEqual(cfg.source_of("FORGEJO_BASE_URL"), "file")
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "https://lowercase-key.example.org")

    def test_yaml_safe_load_rejects_unsafe_tags_and_invalid_files(self):
        unsafe_path = self._write_yaml("FORGEJO_BASE_URL: !!python/object/apply:os.system ['echo pwned']\n")
        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_CONFIG_FILE": unsafe_path})

        list_path = self._write_yaml("- eintrag1\n- eintrag2\n")
        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_CONFIG_FILE": list_path})

        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_CONFIG_FILE": "/nicht/vorhanden/config.yaml"})

        empty_path = self._write_yaml("# nur kommentar\n")
        cfg = load_config(environ={"KIKOKON_CONFIG_FILE": empty_path})
        self.assertEqual(cfg.profile, DEFAULT_PROFILE)

    def test_yaml_dict_values_for_proxy_roles_and_release_targets(self):
        yaml_path = self._write_yaml(
            "KIKOKON_PROXY_GROUP_ROLES:\n"
            "  tw-admins: admin\n"
            "RELEASE_DEPLOY_TARGETS:\n"
            "  stage-1:\n"
            "    role: test\n"
        )
        cfg = load_config(environ={"KIKOKON_CONFIG_FILE": yaml_path})
        self.assertEqual(cfg.get("KIKOKON_PROXY_GROUP_ROLES"), {"tw-admins": "admin"})
        self.assertEqual(cfg.get_json_str("RELEASE_DEPLOY_TARGETS"), '{"stage-1": {"role": "test"}}')


class LegacyInstanceModeMappingTests(SimpleTestCase):
    def test_legacy_instance_modes_map_to_profiles(self):
        expected = {
            "local-pc": "entwicklung",
            "raspberry-pi": "heimserver",
            "openshift": "organisation",
        }
        self.assertEqual(INSTANCE_MODE_TO_PROFILE, expected)

        for legacy_mode, expected_profile in expected.items():
            with self.subTest(env_var="KIKOKON_INSTANCE_MODE", mode=legacy_mode):
                cfg = load_config(environ={"KIKOKON_INSTANCE_MODE": legacy_mode})
                self.assertEqual(cfg.profile, expected_profile)
                self.assertEqual(cfg.instance_mode, legacy_mode)

    def test_plain_instance_mode_alias_and_removed_tw491_aliases(self):
        self.assertEqual(
            resolve_profile({"KIKOKON_INSTANCE_MODE": "raspberry-pi"}),
            "heimserver",
        )
        # TW-505: die früheren Namen aus TW-491/TW-492 werden nicht mehr gelesen.
        for old in ("THREADWEAVER_INSTANCE_MODE", "ANTIGRAVITY_INSTANCE_MODE"):
            with self.subTest(old=old):
                self.assertEqual(resolve_profile({old: "raspberry-pi"}), DEFAULT_PROFILE)
                self.assertEqual(load_config(environ={old: "raspberry-pi"}).profile, DEFAULT_PROFILE)
        self.assertEqual(
            resolve_profile({"INSTANCE_MODE": "openshift"}),
            "organisation",
        )
        self.assertEqual(resolve_profile({}), DEFAULT_PROFILE)

    def test_legacy_custom_mode_preserves_instance_mode_and_uses_default_profile(self):
        cfg = load_config(environ={"KIKOKON_INSTANCE_MODE": "staging"})
        self.assertEqual(cfg.profile, DEFAULT_PROFILE)
        self.assertEqual(cfg.instance_mode, "staging")

    def test_explicit_profile_overrides_legacy_instance_mode(self):
        cfg = load_config(
            environ={
                "KIKOKON_PROFILE": "organisation",
                "KIKOKON_INSTANCE_MODE": "local-pc",
            }
        )
        self.assertEqual(cfg.profile, "organisation")
        self.assertEqual(cfg.instance_mode, "openshift")
        self.assertTrue(cfg.explicit_profile)

    def test_legacy_instance_mode_marks_explicit_profile_false(self):
        cfg = load_config(environ={"KIKOKON_INSTANCE_MODE": "raspberry-pi"})
        self.assertEqual(cfg.profile, "heimserver")
        self.assertFalse(cfg.explicit_profile)

    def test_unknown_profile_raises_improperly_configured(self):
        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_PROFILE": "unbekannt"})

    def test_profile_from_yaml_file_and_env_precedence(self):
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8")
        tmp.write("KIKOKON_PROFILE: heimserver\n")
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))

        cfg_file = load_config(environ={"KIKOKON_CONFIG_FILE": tmp.name})
        self.assertEqual(cfg_file.profile, "heimserver")
        self.assertEqual(cfg_file.instance_mode, "raspberry-pi")

        cfg_env = load_config(
            environ={
                "KIKOKON_CONFIG_FILE": tmp.name,
                "KIKOKON_PROFILE": "organisation",
            }
        )
        self.assertEqual(cfg_env.profile, "organisation")
        self.assertEqual(cfg_env.instance_mode, "openshift")


class HealthEndpointProfileTests(SimpleTestCase):
    def setUp(self):
        self.client = Client()

    def test_settings_expose_active_profile(self):
        self.assertIn(settings.KIKOKON_PROFILE, VALID_PROFILES)

    def test_health_reports_active_profile_without_leaking_values(self):
        secret_sentinel = "geheimer-token-tw420"
        url_sentinel = "https://intern.example.org:8443"
        host_sentinel = "secret-deploy-host.example.org"

        for profile in VALID_PROFILES:
            with self.subTest(profile=profile), override_settings(
                KIKOKON_PROFILE=profile,
                FORGEJO_BASE_URL=url_sentinel,
                FORGEJO_API_TOKEN=secret_sentinel,
                OLLAMA_BASE_URL=url_sentinel,
                DEPLOY_ALLOWED_HOSTS=[host_sentinel],
                WEBHOOK_SECRET=secret_sentinel,
                KIKOKON_API_TOKEN=secret_sentinel,
            ):
                resp = self.client.get("/api/v1/health")
                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertEqual(data["status"], "ok")
                self.assertEqual(data["profile"], profile)
                # Nur minimale Statusfelder, keinerlei Konfigurationswerte oder Dateipfade
                self.assertEqual(
                    set(data.keys()),
                    {"status", "service", "instance_mode", "profile", "stage", "gemini_configured", "time_zone"},
                )
                self.assertIn(data["stage"], VALID_STAGES)
                raw_body = resp.content.decode("utf-8")
                self.assertNotIn(secret_sentinel, raw_body)
                self.assertNotIn(url_sentinel, raw_body)
                self.assertNotIn(host_sentinel, raw_body)
                self.assertNotIn("config_file", raw_body.lower())

    def test_health_reports_instance_time_zone(self):
        for tz in ("Europe/Vienna", "UTC", "America/New_York"):
            with self.subTest(tz=tz), override_settings(TIME_ZONE=tz):
                resp = self.client.get("/api/v1/health")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["time_zone"], tz)

    def test_health_reports_explicit_stage(self):
        for stage in VALID_STAGES:
            with self.subTest(stage=stage), override_settings(KIKOKON_STAGE=stage):
                resp = self.client.get("/api/v1/health")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["stage"], stage)


class StageSwitchAndCapabilitiesTests(SimpleTestCase):
    def _write_yaml(self, content: str) -> str:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8")
        tmp.write(content)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return tmp.name

    def test_valid_stages_and_default_stage(self):
        self.assertEqual(VALID_STAGES, ("test", "staging", "produktion"))
        self.assertEqual(DEFAULT_STAGE, "test")

    def test_stage_precedence_env_over_file_over_legacy_over_profile(self):
        yaml_path = self._write_yaml("KIKOKON_STAGE: staging\n")

        # 1. Env schlägt YAML-Datei, Legacy-Modus und Profil
        cfg_env = load_config(
            environ={
                "KIKOKON_PROFILE": "heimserver",
                "KIKOKON_CONFIG_FILE": yaml_path,
                "KIKOKON_STAGE": "test",
            }
        )
        self.assertEqual(cfg_env.stage, "test")

        # 2. YAML-Datei schlägt Profil
        cfg_file = load_config(
            environ={
                "KIKOKON_PROFILE": "heimserver",
                "KIKOKON_CONFIG_FILE": yaml_path,
            }
        )
        self.assertEqual(cfg_file.stage, "staging")

        # 3. Profil-Standard greift ohne Env/Datei
        self.assertEqual(load_config(environ={"KIKOKON_PROFILE": "entwicklung"}).stage, "test")
        self.assertEqual(load_config(environ={"KIKOKON_PROFILE": "heimserver"}).stage, "produktion")
        self.assertEqual(load_config(environ={"KIKOKON_PROFILE": "organisation"}).stage, "produktion")

        # 4. Neutraler Standard ohne alles
        self.assertEqual(load_config(environ={}).stage, DEFAULT_STAGE)

    def test_legacy_instance_mode_stage_values_map_to_stages(self):
        self.assertEqual(INSTANCE_MODE_TO_STAGE["staging"], "staging")
        self.assertEqual(INSTANCE_MODE_TO_STAGE["preview-stage"], "test")
        self.assertEqual(INSTANCE_MODE_TO_STAGE["raspberry-pi"], "produktion")
        self.assertEqual(INSTANCE_MODE_TO_STAGE["openshift"], "produktion")
        self.assertEqual(INSTANCE_MODE_TO_STAGE["local-pc"], "test")

        self.assertEqual(resolve_stage({"KIKOKON_INSTANCE_MODE": "staging"}), "staging")
        self.assertEqual(resolve_stage({"KIKOKON_INSTANCE_MODE": "preview-stage"}), "test")
        self.assertEqual(resolve_stage({"KIKOKON_INSTANCE_MODE": "raspberry-pi"}), "produktion")

        # Explizites KIKOKON_STAGE schlägt alten Instanzmodus
        cfg = load_config(
            environ={
                "KIKOKON_INSTANCE_MODE": "raspberry-pi",
                "KIKOKON_STAGE": "staging",
            }
        )
        self.assertEqual(cfg.profile, "heimserver")
        self.assertEqual(cfg.stage, "staging")

    def test_unknown_stage_raises_improperly_configured(self):
        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_STAGE": "preview-stage"})
        with self.assertRaises(ImproperlyConfigured):
            load_config(environ={"KIKOKON_STAGE": "unbekannt"})

    def test_profile_capabilities_and_prod_commit_tracking(self):
        with override_settings(KIKOKON_PROFILE="entwicklung", KIKOKON_STAGE="test"):
            self.assertFalse(has_capability("strict_auth"))
            self.assertFalse(has_capability("self_prod_tracking"))
            self.assertFalse(tracks_running_prod_commit())

        with override_settings(KIKOKON_PROFILE="entwicklung", KIKOKON_STAGE="produktion"):
            self.assertFalse(has_capability("self_prod_tracking"))
            self.assertFalse(tracks_running_prod_commit())

        with override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_STAGE="produktion"):
            self.assertFalse(has_capability("strict_auth"))
            self.assertTrue(has_capability("self_prod_tracking"))
            self.assertTrue(tracks_running_prod_commit())

        with override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_STAGE="staging"):
            self.assertTrue(has_capability("self_prod_tracking"))
            self.assertEqual(active_stage(), "staging")
            self.assertFalse(tracks_running_prod_commit())

        with override_settings(KIKOKON_PROFILE="heimserver", KIKOKON_STAGE="test"):
            self.assertFalse(tracks_running_prod_commit())

        with override_settings(KIKOKON_PROFILE="organisation", KIKOKON_STAGE="produktion"):
            self.assertTrue(has_capability("strict_auth"))
            self.assertTrue(has_capability("require_secret_key"))
            self.assertFalse(has_capability("self_prod_tracking"))
            self.assertFalse(tracks_running_prod_commit())


class NoInstanceModeCheckOutsideProfilesTests(SimpleTestCase):
    """TW-421 Akzeptanzkriterien: keine Instanzmodus-String-Prüfung außerhalb von profiles.py,
    und Vorschau-/Staging-Skripte setzen KIKOKON_STAGE statt ANTIGRAVITY_INSTANCE_MODE."""

    REPO_ROOT = Path(__file__).resolve().parents[2]

    def test_no_instance_mode_string_checks_outside_profiles_py(self):
        import re

        mode_check_re = re.compile(
            r"""(?:INSTANCE_MODE|instance_mode|instanceMode)\s*(?:===?|!==?)\s*['"](?:raspberry-pi|local-pc|openshift|staging|preview-stage)['"]"""
            r"""|['"](?:raspberry-pi|local-pc|openshift|staging|preview-stage)['"]\s*(?:===?|!==?)\s*(?:INSTANCE_MODE|instance_mode|instanceMode)"""
            r"""|getattr\(\s*settings\s*,\s*['"]INSTANCE_MODE['"][^)]*\)\s*(?:==|!=)\s*['"](?:raspberry-pi|local-pc|openshift|staging|preview-stage)['"]"""
        )

        offenders: list[str] = []
        scan_roots = [
            (self.REPO_ROOT / "backend", ".py"),
            (self.REPO_ROOT / "frontend" / "src", ".ts"),
            (self.REPO_ROOT / "frontend" / "src", ".tsx"),
        ]
        profiles_path = (self.REPO_ROOT / "backend" / "config" / "profiles.py").resolve()

        for root, suffix in scan_roots:
            for path in sorted(root.rglob(f"*{suffix}")):
                resolved = path.resolve()
                if resolved == profiles_path:
                    continue
                rel = resolved.relative_to(self.REPO_ROOT).as_posix()
                # Testdateien und historische Migrationen ausnehmen
                if (
                    "/migrations/" in rel
                    or path.name.startswith("tests")
                    or path.name.endswith(".test.ts")
                    or path.name.endswith(".test.tsx")
                ):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                for lineno, line in enumerate(text.splitlines(), start=1):
                    if mode_check_re.search(line):
                        offenders.append(f"{rel}:{lineno}: {line.strip()}")

        self.assertEqual(
            offenders,
            [],
            "Instanzmodus-String-Prüfung außerhalb von backend/config/profiles.py gefunden:\n"
            + "\n".join(offenders),
        )

    @private_only("scripts/imac-preview-stage.sh", "scripts/imac_worker_preview_slots.py")
    def test_preview_and_staging_scripts_set_kikokon_stage(self):
        staging_script = (self.REPO_ROOT / "scripts" / "imac-preview-stage.sh").read_text(encoding="utf-8")
        preview_script = (self.REPO_ROOT / "scripts" / "imac_worker_preview_slots.py").read_text(encoding="utf-8")

        self.assertIn("KIKOKON_STAGE=staging", staging_script)
        self.assertNotIn("ANTIGRAVITY_INSTANCE_MODE=staging", staging_script)
        self.assertNotIn("THREADWEAVER_STAGE", staging_script)

        self.assertIn("KIKOKON_STAGE=test", preview_script)
        self.assertNotIn("ANTIGRAVITY_INSTANCE_MODE=preview-stage", preview_script)
        self.assertNotIn("THREADWEAVER_STAGE", preview_script)


class NeutralBackendDefaultsTests(SimpleTestCase):
    """TW-422 Akzeptanzkriterien:
    - Keine privaten Adressen, MAC-Adressen oder Kontonamen im Backend-Code (außer Tests & alten Migrationen).
    - Mit heimserver-Konfiguration verhält sich die Installation wie vorher.
    - Anleitung nennt den Schritt „Konfiguration auf den Pi legen“ vor dem Update.
    """

    REPO_ROOT = Path(__file__).resolve().parents[2]
    HAS_GIT = shutil.which("git") is not None

    def _write_yaml(self, content: str) -> str:
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False, encoding="utf-8")
        tmp.write(content)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return tmp.name

    def _backend_files(self, repo_root: Path = REPO_ROOT):
        if not self.HAS_GIT or not (repo_root / ".git").exists():
            return (repo_root / "backend").rglob("*")
        # Git berücksichtigt auch verschachtelte Ignore-Regeln und neue Dateien.
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "backend"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            timeout=60,
        )
        return (repo_root / os.fsdecode(name) for name in result.stdout.split(b"\0") if name)

    def test_neutrality_scan_respects_gitignore(self):
        if not self.HAS_GIT:
            self.skipTest("Git für die Prüfung der Ignore-Regeln erforderlich")
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            subprocess.run(["git", "init", "--quiet"], cwd=repo_root, check=True, timeout=60)
            (repo_root / ".gitignore").write_text("venv/\n", encoding="utf-8")
            backend = repo_root / "backend"
            certificate = backend / "venv" / "certifi" / "cacert.pem"
            certificate.parent.mkdir(parents=True)
            certificate.touch()
            (backend / ".gitignore").write_text("*.local\n", encoding="utf-8")
            local_settings = backend / "settings.local"
            local_settings.touch()
            module = backend / "module.py"
            module.touch()

            files = set(self._backend_files(repo_root))
            self.assertNotIn(certificate, files)
            self.assertNotIn(local_settings, files)
            self.assertIn(module, files)

    def test_no_private_addresses_or_account_names_in_backend_code(self):
        import re

        forbidden = {
            "private_ipv4": re.compile(r"\b(?:192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)\b"),
            "mac_address": re.compile(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}"),
            "account_name": re.compile(r"\b[a-z]:[/\\]+Users[/\\]+\w", re.IGNORECASE),
        }

        offenders: list[str] = []
        exclude_file = self.REPO_ROOT / "scripts" / "public-exclude.txt"
        private_only = {
            line.strip()
            for line in (exclude_file.read_text(encoding="utf-8").splitlines() if exclude_file.is_file() else [])
            if line.strip() and not line.startswith("#")
        }
        for path in sorted(self._backend_files()):
            if not path.is_file():
                continue
            rel = path.relative_to(self.REPO_ROOT).as_posix()
            if (
                "/migrations/" in rel
                or "/__pycache__/" in rel
                or "/data/" in rel
                or "/staticfiles/" in rel
                or path.name.startswith("test")
                or "tests_" in path.name
                or path.suffix in {".pyc", ".sqlite3", ".png", ".pdf"}
            ):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (FileNotFoundError, UnicodeDecodeError):
                continue
            # Private Konten-/Landesnamen (TW-439) gelten nur für Dateien, die exportiert werden.
            check_private = rel not in private_only
            for lineno, line in enumerate(text.splitlines(), start=1):
                for kind, pattern in forbidden.items():
                    if pattern.search(line):
                        offenders.append(f"{rel}:{lineno} [{kind}]: {line.strip()}")
                if check_private and find_private(line):
                    offenders.append(f"{rel}:{lineno} [private_reference]: {line.strip()}")

        self.assertEqual(
            offenders,
            [],
            "Private Adressen, MAC-Adressen oder Kontonamen im Backend-Code gefunden:\n"
            + "\n".join(offenders),
        )

    def test_example_config_file_loads_and_contains_only_neutral_placeholders(self):
        example_path = self.REPO_ROOT / "deploy" / "config.example.yaml"
        self.assertTrue(example_path.is_file(), "deploy/config.example.yaml fehlt.")
        raw_text = example_path.read_text(encoding="utf-8")
        self.assertNotIn("192.168.", raw_text)
        self.assertEqual(find_private(raw_text), [])
        self.assertNotIn("00:23:df", raw_text.lower())
        self.assertIn("example.org", raw_text)

        cfg = load_config(environ={}, config_file=example_path)
        self.assertEqual(cfg.profile, "heimserver")
        self.assertEqual(cfg.stage, "produktion")
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "https://git.example.org")
        self.assertEqual(cfg.get_str("REGISTRY_NAMESPACE"), "example-org")
        self.assertEqual(cfg.get_str("WORKER_HOST"), "worker.example.org")
        self.assertEqual(cfg.get_int("WORKER_PORT"), 8099)

    def test_heimserver_config_file_restores_previous_runtime_behavior(self):
        from unittest.mock import MagicMock, patch

        from apps.ai_assistant.worker_service import WorkerService
        from apps.cicd import services as cicd_services
        from apps.projects import services_rollback
        from apps.system_settings.models import SystemSettings

        yaml_path = self._write_yaml(
            "KIKOKON_PROFILE: heimserver\n"
            "KIKOKON_STAGE: produktion\n"
            "DJANGO_ALLOWED_HOSTS:\n"
            "  - localhost\n"
            "  - 127.0.0.1\n"
            "  - pi.example.org\n"
            "  - testserver\n"
            "CORS_ALLOWED_ORIGINS:\n"
            "  - http://localhost:3000\n"
            "  - http://pi.example.org:3080\n"
            "  - http://worker.example.org:3088\n"
            "FORGEJO_BASE_URL: http://pi.example.org:3030\n"
            "REGISTRY_BASE_URL: http://pi.example.org:3030\n"
            "REGISTRY_NAMESPACE: home-org\n"
            "OLLAMA_BASE_URL: http://worker.example.org:11434\n"
            "DEPLOY_ALLOWED_HOSTS:\n"
            "  - worker.example.org\n"
            "  - watchtower\n"
            "WORKER_HOST: worker.example.org\n"
            "WORKER_PORT: 8099\n"
            'WORKER_MAC: "00:00:5e:00:53:01"\n'
            "WORKER_BROADCAST: 192.0.2.255\n"
        )

        cfg = load_config(environ={"KIKOKON_CONFIG_FILE": yaml_path})
        self.assertEqual(cfg.profile, "heimserver")
        self.assertEqual(cfg.stage, "produktion")
        self.assertEqual(cfg.get_list("DJANGO_ALLOWED_HOSTS"), ["localhost", "127.0.0.1", "pi.example.org", "testserver"])
        self.assertEqual(cfg.get_str("FORGEJO_BASE_URL"), "http://pi.example.org:3030")
        self.assertEqual(cfg.get_str("REGISTRY_NAMESPACE"), "home-org")
        self.assertEqual(cfg.get_str("OLLAMA_BASE_URL"), "http://worker.example.org:11434")
        self.assertEqual(cfg.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True), ["worker.example.org", "watchtower"])
        self.assertEqual(cfg.get_str("WORKER_HOST"), "worker.example.org")
        self.assertEqual(cfg.get_int("WORKER_PORT"), 8099)
        self.assertEqual(cfg.get_str("WORKER_MAC"), "00:00:5e:00:53:01")
        self.assertEqual(cfg.get_str("WORKER_BROADCAST"), "192.0.2.255")

        with override_settings(
            FORGEJO_BASE_URL=cfg.get_str("FORGEJO_BASE_URL"),
            REGISTRY_BASE_URL=cfg.get_str("REGISTRY_BASE_URL"),
            REGISTRY_NAMESPACE=cfg.get_str("REGISTRY_NAMESPACE"),
            DEPLOY_ALLOWED_HOSTS=cfg.get_list("DEPLOY_ALLOWED_HOSTS", lowercase=True),
            WORKER_HOST=cfg.get_str("WORKER_HOST"),
            WORKER_PORT=cfg.get_int("WORKER_PORT"),
            WORKER_MAC=cfg.get_str("WORKER_MAC"),
            WORKER_BROADCAST=cfg.get_str("WORKER_BROADCAST"),
        ):
            defaults = SystemSettings.default_values()
            self.assertEqual(defaults["worker_host"], "worker.example.org")
            self.assertEqual(defaults["forgejo_base_url"], "http://pi.example.org:3030")

            worker = WorkerService()
            self.assertEqual(worker.host, "worker.example.org")
            self.assertEqual(worker.port, 8099)
            self.assertEqual(worker.mac, "00:00:5e:00:53:01")
            self.assertEqual(worker.broadcast_ip, "192.0.2.255")
            self.assertEqual(worker.base_url, "http://worker.example.org:8099")

            self.assertEqual(cicd_services._registry_prefix(), "pi.example.org:3030/home-org")
            self.assertTrue(
                cicd_services._is_self_backend_image("pi.example.org:3030/home-org/kikokon-backend:staging")
            )

            with patch("apps.projects.services_rollback.requests.head", return_value=MagicMock(status_code=200)) as head:
                self.assertTrue(services_rollback.image_exists("staging"))
                self.assertEqual(head.call_count, 2)
                self.assertEqual(
                    head.call_args_list[0].args[0],
                    "http://pi.example.org:3030/v2/home-org/kikokon-backend/manifests/staging",
                )

    def test_neutral_defaults_fail_safely_without_private_config(self):
        from unittest.mock import patch

        from apps.ai_assistant.worker_service import WorkerService
        from apps.cicd import services as cicd_services
        from apps.projects import services_rollback
        from apps.system_settings.models import SystemSettings

        with override_settings(
            FORGEJO_BASE_URL="",
            REGISTRY_BASE_URL="",
            REGISTRY_NAMESPACE="",
            DEPLOY_ALLOWED_HOSTS=[],
            WORKER_HOST="",
            WORKER_MAC="",
            WORKER_BROADCAST="",
        ):
            defaults = SystemSettings.default_values()
            self.assertEqual(defaults["worker_host"], "")
            self.assertEqual(defaults["forgejo_base_url"], "")

            worker = WorkerService()
            self.assertEqual(worker.host, "")
            self.assertEqual(worker.mac, "")
            self.assertEqual(worker.broadcast_ip, "")
            self.assertEqual(worker.base_url, "")

            with patch("apps.ai_assistant.worker_service.requests.get") as req_get:
                status = worker.get_status()
                self.assertFalse(status["is_awake"])
                self.assertFalse(status["agent_reachable"])
                req_get.assert_not_called()

            wake_res = worker.wake(wait_for_online=False)
            self.assertFalse(wake_res["success"])
            self.assertIn("WORKER_MAC", wake_res["message"])

            self.assertEqual(cicd_services._registry_prefix(), "")
            self.assertFalse(
                cicd_services._is_self_backend_image("registry.example.org/org/kikokon-backend:staging")
            )

            with patch("apps.projects.services_rollback.requests.head") as head:
                self.assertIsNone(services_rollback.image_exists("staging"))
                head.assert_not_called()

    def test_installation_guide_documents_config_step_before_update(self):
        # TW-734: Der Betriebsteil steht in der Installationsanleitung statt im README.
        guide = (self.REPO_ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
        section = guide.split("### 3.5 ", 1)[1].split("\n### ", 1)[0]
        self.assertIn("vor einem Update", section)
        self.assertIn("KIKOKON_CONFIG_FILE", section)
        self.assertIn("deploy/config.example.yaml", guide)
