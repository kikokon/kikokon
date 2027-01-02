"""Tests für TW-430: Allgemeine Deployment-Vorlagen ohne Secrets, Hostnamen und Kontonamen."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase

from apps.ai_assistant.litellm_service import LiteLLMService
from apps.projects.container_fields import registry_token
from config.private_markers import find_private
from config.profiles import KNOWN_INSECURE_SECRET_KEYS, load_config

REPO_ROOT = Path(__file__).resolve().parents[2]

OPENSHIFT_DIR = REPO_ROOT / "openshift"
SECRETS_TEMPLATE = OPENSHIFT_DIR / "config-secrets.example.yaml"
OPENSHIFT_DEPLOYMENTS: tuple[Path, ...] = (
    OPENSHIFT_DIR / "backend-deployment.yaml",
    OPENSHIFT_DIR / "frontend-deployment.yaml",
    OPENSHIFT_DIR / "portal-bridge.example.yaml",
)
OPENSHIFT_WORKER: tuple[Path, ...] = (
    OPENSHIFT_DIR / "worker-config.example.yaml",
    OPENSHIFT_DIR / "worker-statefulset.yaml",
    OPENSHIFT_DIR / "worker-scaledobject.yaml",
    OPENSHIFT_DIR / "scaling-secret.example.yaml",
)
COMPOSE_TEMPLATES: tuple[Path, ...] = (
    REPO_ROOT / "docker-compose.portainer.yml",
    REPO_ROOT / "docker" / "docker-compose.yml",
    REPO_ROOT / "docker" / "docker-compose.dev.yml",
    REPO_ROOT / "docker" / "docker-compose.login-proxy.yml",
    REPO_ROOT / "docker" / "docker-compose.organisation.yml",
    REPO_ROOT / "docker" / "docker-compose.portal-bridge.yml",
)
COMPOSE_ENV_TEMPLATE = REPO_ROOT / "deploy" / "compose.env.example"
ALL_TEMPLATES: tuple[Path, ...] = (
    SECRETS_TEMPLATE,
    *OPENSHIFT_DEPLOYMENTS,
    *OPENSHIFT_WORKER,
    *COMPOSE_TEMPLATES,
    COMPOSE_ENV_TEMPLATE,
)

# Dienst mit dem Backend je Vorlage. Die übrigen Dateien ergänzen docker-compose.yml nur.
# Der Entwicklungs-Stack fehlt hier mit Absicht: Dieselbe .env-Datei darf ihm weder die Datenbank noch Zugangsdaten der echten
# Installation geben.
BACKENDS = {COMPOSE_TEMPLATES[0]: "backend", COMPOSE_TEMPLATES[1]: "backend"}
# Feste Werte einer Vorlage, die sich dort nicht ändern lassen sollen
FIXED = {
    "DJANGO_DEBUG", "DJANGO_SETTINGS_MODULE", "KIKOKON_IMAGE_NAME_PREFIX", "KIKOKON_INSTANCE_MODE", "OLLAMA_BASE_URL", "PORT",
    "WATCHTOWER_API_URL",
}
# Liest das Backend, kommt aber bewusst nicht aus den Compose-Vorlagen.
_PROFILE = "Schalter des Betriebsprofils, abweichend nur in der YAML-Datei"
_PROXY = "setzen docker-compose.login-proxy.yml und docker-compose.portal-bridge.yml"
_INTERNAL = "setzt das Image, die CI oder KIKokon selbst"
_TOOL = "nur für Hilfsskripte am Entwicklungsrechner"
NOT_FORWARDED = {
    **dict.fromkeys((
        "ALLOW_HEADER_ROLES", "AUTO_MERGE_ENABLED", "CLI_WORKER_ENABLED", "CORS_ALLOW_ALL_ORIGINS", "ORGANISATION_WORKER_ENABLED",
        "REQUIRE_SECRET_KEY", "SECRETS_KEY_FILE_ONLY", "SELF_PROD_TRACKING", "STRICT_AUTH", "WEBHOOK_SECRET_OPTIONAL", "WOL_ENABLED",
    ), _PROFILE),
    **dict.fromkeys((
        "KIKOKON_PROXY_CREATE_ACCOUNTS", "KIKOKON_PROXY_GROUP_FORMAT", "KIKOKON_PROXY_GROUP_ROLES", "KIKOKON_PROXY_IDENTITY_HEADERS",
        "KIKOKON_PROXY_INPUT", "KIKOKON_PROXY_ORGANISATIONS", "KIKOKON_PROXY_SECRET_FILE", "KIKOKON_PROXY_LOGOUT_URL", "KIKOKON_PROXY_ROLE_SOURCE", "KIKOKON_TRUSTED_PROXIES",
        "SECURE_HSTS_INCLUDE_SUBDOMAINS", "SECURE_HSTS_PRELOAD", "SECURE_HSTS_SECONDS",
    ), _PROXY),
    "KIKOKON_SECRETS_KEY_FILE": "setzt docker-compose.organisation.yml zusammen mit der eingebundenen Datei",
    **dict.fromkeys((
        "APP_BUILD_LABEL", "CI_COMMIT_SHA", "GITHUB_SHA", "KIKOKON_DATA_DIR", "KIKOKON_DOCTOR_START_DEADLINE_NS", "PATH",
        "PYTEST_CURRENT_TEST", "TW_GUARD_MODE", "TW_SSH_BIN",
    ), _INTERNAL),
    **dict.fromkeys(("KIKOKON_PDF_GUIDE_PATH", "KIKOKON_SCREENSHOT_DIR", "KIKOKON_SELF_GIT_URL"), _TOOL),
}
TEMPLATE_EXCEPTIONS = {"docker-compose.portainer.yml": {"DATABASE_URL": "Dieser Stack läuft immer mit SQLite."}}

# Konten-, Registry- und Firmennamen, die in allgemeinen Vorlagen nichts verloren haben.
# Private Konten- und Landesnamen prüft zusätzlich config.private_markers (TW-439).
FORBIDDEN_FRAGMENTS: tuple[str, ...] = (
    "ghcr.io/",
    "company.internal",
)
# Einzige erlaubte Registry-Angabe: die öffentlichen Projekt-Images (TW-500), Standard für Fremdinstallationen.
OFFICIAL_IMAGE_NAMESPACE = re.compile(r"ghcr\.io/kikokon(?![\w.-])")
# Erlaubte Adressen: Loopback, "alle Schnittstellen" und Broadcast.
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
IPV4_PATTERN = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?(?![\d.])")
HOST_PATTERN = re.compile(r"https?://([A-Za-z0-9.\-]+)")
# Hosts, die in Vorlagen vorkommen dürfen (Dokumentationsdomain, Dienstnamen im Stack/Cluster).
ALLOWED_HOSTS = {
    "localhost",
    "127.0.0.1",
    "backend",
    "watchtower",
    "host.docker.internal",
    "kikokon-backend",
    "frontend",
    "kikokon-frontend",
    "kikokon-worker-1",
}
SECRET_KEYS = (
    "DJANGO_SECRET_KEY",
    "KIKOKON_API_TOKEN",
    "LITELLM_API_KEY",
    "WEBHOOK_SECRET",
)


def _is_allowed_host(host: str) -> bool:
    host = host.lower().rstrip(".")  # Vor ${NAMESPACE} bleibt der Punkt stehen.
    return host in ALLOWED_HOSTS or host == "example.org" or host.endswith(".example.org")


class DeploymentTemplateNeutralityTests(SimpleTestCase):
    def test_real_secrets_file_is_replaced_by_template(self):
        self.assertFalse(
            (OPENSHIFT_DIR / "config-secrets.yaml").exists(),
            "openshift/config-secrets.yaml darf nicht im Repository liegen – nur die Vorlage *.example.yaml.",
        )
        self.assertTrue(SECRETS_TEMPLATE.is_file())
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("openshift/config-secrets.yaml", gitignore)
        self.assertIn("openshift/worker-config-*.yaml", gitignore)

    def test_templates_contain_no_account_or_registry_names(self):
        for path in ALL_TEMPLATES:
            source = OFFICIAL_IMAGE_NAMESPACE.sub("", path.read_text(encoding="utf-8").lower())
            for fragment in FORBIDDEN_FRAGMENTS:
                with self.subTest(path=path.name, fragment=fragment):
                    self.assertNotIn(fragment, source)
            self.assertEqual(find_private(source), [], path.name)

    def test_templates_contain_no_network_addresses(self):
        for path in ALL_TEMPLATES:
            source = path.read_text(encoding="utf-8")
            for match in IPV4_PATTERN.finditer(source):
                address = match.group(1)
                try:
                    ipaddress.IPv4Address(address)
                except ValueError:
                    continue  # z. B. Versionsnummern
                with self.subTest(path=path.name, address=match.group(0)):
                    self.assertIn(address, ALLOWED_IPS)

    def test_templates_contain_only_placeholder_hostnames(self):
        for path in ALL_TEMPLATES:
            source = path.read_text(encoding="utf-8")
            for host in HOST_PATTERN.findall(source):
                with self.subTest(path=path.name, host=host):
                    self.assertTrue(_is_allowed_host(host), f"Nicht neutraler Host {host!r} in {path.name}")

    def test_secret_template_values_are_placeholders(self):
        documents = [doc for doc in yaml.safe_load_all(SECRETS_TEMPLATE.read_text(encoding="utf-8")) if doc]
        secrets = [doc for doc in documents if doc.get("kind") == "Secret"]
        self.assertEqual(
            {doc["metadata"]["name"] for doc in secrets},
            {"kikokon-secrets", "kikokon-box-key", "kikokon-proxy-secret"},
        )
        values: dict[str, str] = {}
        for doc in secrets:
            values.update(doc.get("stringData") or {})
        for key in (*SECRET_KEYS, "secrets.key", "proxy-secret"):
            with self.subTest(key=key):
                value = values[key]
                self.assertTrue(
                    value.startswith("<") and value.endswith(">"),
                    f"{key} muss ein Platzhalter <...> sein, nicht {value!r}",
                )
        self.assertEqual(values.get("DATABASE_URL"), "")

    def test_openshift_images_come_from_variables(self):
        for path in OPENSHIFT_DEPLOYMENTS:
            documents = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]
            images = [
                container["image"]
                for doc in documents
                if doc.get("kind") == "Deployment"
                for container in doc["spec"]["template"]["spec"]["containers"]
            ]
            self.assertTrue(images, path.name)
            for image in images:
                with self.subTest(path=path.name, image=image):
                    self.assertTrue(image.startswith("${KIKOKON_IMAGE_REGISTRY}/"))
                    self.assertTrue(image.endswith(":${KIKOKON_IMAGE_TAG}"))

    def test_compose_kikokon_images_come_from_variables(self):
        for path in COMPOSE_TEMPLATES:
            compose = yaml.safe_load(path.read_text(encoding="utf-8"))
            for name, service in compose["services"].items():
                image = service.get("image")
                if not image or "/kikokon-" not in image:
                    continue
                with self.subTest(path=path.name, service=name):
                    # TW-500: ohne eigene Registry die öffentlichen Images aus ghcr.io/kikokon
                    # TW-505: keine Rückfälle auf frühere Stack-Variablen mehr
                    self.assertTrue(image.startswith("${KIKOKON_IMAGE_REGISTRY:-ghcr.io/kikokon}/"))
                    self.assertIn("${KIKOKON_IMAGE_TAG:-latest}", image)
                    self.assertNotIn("ai-taskmanager", image)

    def test_compose_templates_have_no_nested_required_fallback(self):
        """TW-438: Docker Compose prüft ``${A:-${B:?...}}`` auch bei gesetztem A und bricht dann ab."""
        nested_required = re.compile(r"\$\{[A-Z0-9_]+:-\$\{[A-Z0-9_]+:\?")
        for path in COMPOSE_TEMPLATES:
            with self.subTest(path=path.name):
                self.assertIsNone(nested_required.search(path.read_text(encoding="utf-8")))

    def test_compose_forwards_backend_log_options(self):
        defaults = _env_template_values()
        keys = {"KIKOKON_LOG_" + option for option in ("ENABLED", "FORMAT", "HOST", "PORT", "TRANSPORT", "LEVEL")}
        self.assertLessEqual(keys, defaults.keys())
        self.assertEqual(defaults["KIKOKON_LOG_ENABLED"], "false")
        for path in COMPOSE_TEMPLATES[:2]:
            compose = yaml.safe_load(path.read_text(encoding="utf-8"))
            environment = compose["services"]["backend"]["environment"]
            for key in keys:
                self.assertIn(f"{key}=${{{key}:-}}", environment, path.name)

    def test_compose_forwards_allowed_worker_urls(self):
        self.assertEqual(_env_template_values().get("WORKER_ALLOWED_URLS"), "")
        backends = 0
        for path in COMPOSE_TEMPLATES:
            compose = yaml.safe_load(path.read_text(encoding="utf-8"))
            for name in {"backend", "backend-dev"} & compose["services"].keys():
                if not {"image", "build"} & compose["services"][name].keys():
                    continue  # Ergänzungsdatei: Der Wert kommt aus der Vorlage, die sie erweitert
                backends += 1
                self.assertIn(
                    "WORKER_ALLOWED_URLS=${WORKER_ALLOWED_URLS:-}", compose["services"][name]["environment"], path.name,
                )
        self.assertEqual(backends, 3)

    def test_empty_allowed_worker_urls_behave_like_a_missing_variable(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "config.yaml"
            file.write_text("WORKER_ALLOWED_URLS: [http://datei.example.org:8099]\n", encoding="utf-8")
            legacy = {"IMAC_WORKER_ALLOWED_URLS": "http://alt.example.org:8099"}
            for env, expected in (
                ({}, []),
                ({"KIKOKON_CONFIG_FILE": str(file)}, ["http://datei.example.org:8099"]),
                (legacy, ["http://alt.example.org:8099"]),
            ):
                for profile in ("heimserver", "entwicklung", "organisation"):
                    base = {"KIKOKON_PROFILE": profile, **env}
                    for extra in ({}, {"WORKER_ALLOWED_URLS": ""}, {"WORKER_ALLOWED_URLS": "  "}):
                        with self.subTest(env=env, profile=profile, extra=extra):
                            config = load_config(environ={**base, **extra})
                            self.assertEqual(config.get_list("WORKER_ALLOWED_URLS"), expected)
            urls = "http://a.example.org:8099, http://b.example.org:8100"
            config = load_config(environ={"KIKOKON_CONFIG_FILE": str(file), "WORKER_ALLOWED_URLS": urls})
            self.assertEqual(config.get_list("WORKER_ALLOWED_URLS"), urls.split(", "))

    def test_backend_gets_every_variable_it_reads(self):
        """Was das Backend liest, reichen die Vorlagen durch, sonst steht es mit Grund in NOT_FORWARDED (TW-896)."""
        read = _backend_variables()
        self.assertGreater(len(read), 90)
        # Die Hilfsskripte fehlen im öffentlichen Export.
        self.assertLessEqual({key for key, reason in NOT_FORWARDED.items() if reason != _TOOL}, read, "Ausnahme ohne Verwendung")
        documented = _env_template_values().keys()
        for path, service in BACKENDS.items():
            compose = yaml.safe_load(path.read_text(encoding="utf-8"))
            values = dict(item.split("=", 1) for item in compose["services"][service]["environment"])
            missing = read - NOT_FORWARDED.keys() - TEMPLATE_EXCEPTIONS.get(path.name, {}).keys() - values.keys()
            with self.subTest(path.name):
                self.assertEqual(missing, set())
                self.assertLessEqual({key for key, value in values.items() if "${" + key + ":-" not in value}, FIXED)
                forwarded = {key for key, value in values.items() if re.fullmatch(r"\$\{" + key + r":-\}", value)}
                self.assertEqual(forwarded & NOT_FORWARDED.keys(), set())
                self.assertEqual({key for key in forwarded - documented if not key.startswith("IMAC_")}, set(), COMPOSE_ENV_TEMPLATE.name)

    def test_empty_forwarded_variables_change_nothing(self):
        """Ein leerer Wert ist wie keiner: YAML-Datei, Profil und Vorgaben gelten weiter."""
        compose = yaml.safe_load(COMPOSE_TEMPLATES[1].read_text(encoding="utf-8"))
        empty = {key: "" for key, value in (item.split("=", 1) for item in compose["services"]["backend"]["environment"]) if value.startswith("${")}
        program = (
            "import json; from config import settings; "
            "print(json.dumps({k: repr(v) for k, v in vars(settings).items() if k.isupper() and k != 'SECRET_KEY'}))"
        )
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "config.yaml"
            file.write_text(
                "WORKER_MAC: '00:00:5e:00:53:01'\nWORKER_PORT: 8100\nREGISTRY_BASE_URL: https://registry.example.org\n"
                "CORS_ALLOWED_ORIGINS: [https://kikokon.example.org]\nDEPLOY_ALLOWED_HOSTS: [stage.example.org]\n", encoding="utf-8",
            )
            base = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ} | {
                "KIKOKON_DATA_DIR": folder, "DJANGO_SECRET_KEY": "nur-fuer-den-test-" * 4, "PYTHONIOENCODING": "utf-8", "PYTHONHASHSEED": "0",
            }
            fixed = {"KIKOKON_CONFIG_FILE": str(file), "KIKOKON_PROFILE": "heimserver"}
            unset, blank = (
                json.loads(subprocess.run(
                    [sys.executable, "-c", program], env={**extra, **base, **fixed}, cwd=REPO_ROOT / "backend",
                    capture_output=True, text=True, encoding="utf-8", check=True, timeout=60,
                ).stdout.splitlines()[-1]) for extra in ({}, empty)
            )
        self.assertEqual(blank, unset)
        self.assertEqual((unset["WORKER_PORT"], unset["REGISTRY_BASE_URL"]), ("8100", "'https://registry.example.org'"))

    def test_empty_model_names_keep_the_defaults(self):
        names = ("LITELLM_DEFAULT_MODEL", "LITELLM_AUDIT_MODEL", "LITELLM_API_KEY")
        unset = {key: value for key, value in os.environ.items() if key not in names}
        models = []
        for extra in ({}, dict.fromkeys(names, "")):
            with patch.dict(os.environ, {**unset, **extra}, clear=True), \
                    patch("apps.system_settings.models.SystemSettings.get_solo", side_effect=LookupError):
                service = LiteLLMService()
                models.append((service.default_model, service.audit_model))
        self.assertEqual(models[1], models[0])
        self.assertTrue(all(models[0]))

    def test_forgejo_token_stays_with_its_own_server(self):
        """Ohne REGISTRY_TOKEN gilt das Token von Forgejo nur für dessen eigene Registry."""
        for registry, own, expected in (
            ("https://git.example.org", "", "forgejo-token"), ("git.example.org:443", "", "forgejo-token"), ("", "", "forgejo-token"),
            ("https://registry.example.org", "", ""), ("http://git.example.org", "", ""), ("https://git.example.org:5000", "", ""),
            ("https://registry.example.org", "eigenes", "eigenes"),
        ):
            with self.subTest(registry):
                self.assertEqual(registry_token(registry, own, "https://git.example.org", "forgejo-token"), expected)

    def test_watchtower_can_sign_in_to_a_private_registry(self):
        for path in COMPOSE_TEMPLATES[:2]:
            environment = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["watchtower"]["environment"]
            for key in ("REPO_USER", "REPO_PASS"):
                self.assertIn(f"{key}=${{{key}:-}}", environment, path.name)

    def test_guides_explain_allowed_worker_urls(self):
        for name in ("installation.md", "installation.en.md", "installation/worker.md"):
            source = (REPO_ROOT / "docs" / name).read_text(encoding="utf-8")
            with self.subTest(guide=name):
                self.assertTrue(re.search(r"WORKER_ALLOWED_URLS.*http://\S+\.example\.org:8100", source))

    def test_compose_env_template_documents_all_required_variables(self):
        source = COMPOSE_ENV_TEMPLATE.read_text(encoding="utf-8")
        keys = {
            line.split("=", 1)[0].strip()
            for line in source.splitlines()
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        }
        required = set()
        for path in COMPOSE_TEMPLATES:
            required.update(re.findall(r"\$\{([A-Z0-9_]+):\?", path.read_text(encoding="utf-8")))
        # Registry ist Pflicht, auch wenn sie wegen des Rückfalls nicht als ${...:?} markiert ist (TW-438).
        required.add("KIKOKON_IMAGE_REGISTRY")
        self.assertTrue(required)
        self.assertLessEqual(required, keys)

    def test_official_namespace_is_the_only_allowed_registry(self):
        self.assertEqual(OFFICIAL_IMAGE_NAMESPACE.sub("", "ghcr.io/kikokon}}/kikokon-backend"), "}}/kikokon-backend")
        self.assertIn("ghcr.io/", OFFICIAL_IMAGE_NAMESPACE.sub("", "ghcr.io/kikokon-fork/kikokon-backend"))
        self.assertIn("ghcr.io/", OFFICIAL_IMAGE_NAMESPACE.sub("", "ghcr.io/example/backend"))
        self.assertEqual(_env_template_values()["KIKOKON_IMAGE_REGISTRY"], "ghcr.io/kikokon")

    def test_install_guide_names_public_images_as_default(self):
        guide = INSTALL_GUIDE.read_text(encoding="utf-8")
        for image in ("ghcr.io/kikokon/kikokon-backend", "ghcr.io/kikokon/kikokon-frontend"):
            self.assertIn(image, guide)
        self.assertIn("linux/arm64", guide)
        self.assertIn(".github/workflows/release-images.yml", guide)

    def test_openshift_readme_explains_where_own_values_live(self):
        readme = (OPENSHIFT_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn("config-secrets.example.yaml", readme)
        self.assertIn("KIKOKON_IMAGE_REGISTRY", readme)
        self.assertIn("Eigene Werte", readme)
        self.assertNotIn("oc apply -f openshift/config-secrets.yaml", readme)


INSTALL_GUIDE = REPO_ROOT / "docs" / "installation.md"
MARKDOWN_LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


class InstallationGuideTests(SimpleTestCase):
    """TW-438: Öffentliche Installationsanleitung bleibt vollständig, gültig und neutral."""

    def setUp(self):
        self.source = INSTALL_GUIDE.read_text(encoding="utf-8")

    def test_guide_covers_all_profiles_and_templates(self):
        for fragment in (
            "`entwicklung`",
            "`heimserver`",
            "`organisation`",
            "deploy/config.example.yaml",
            "deploy/compose.env.example",
            "docker/docker-compose.yml",
            "KIKOKON_CONFIG_FILE",
            "requirements.lock",
            "/api/v1/health",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, self.source)

    def test_relative_links_point_to_existing_files(self):
        links = [link for link in MARKDOWN_LINK.findall(self.source) if "://" not in link]
        self.assertTrue(links)
        for link in links:
            with self.subTest(link=link):
                self.assertTrue((INSTALL_GUIDE.parent / link).resolve().exists())

    def test_readme_links_guide(self):
        self.assertIn("docs/installation.md", (REPO_ROOT / "README.md").read_text(encoding="utf-8"))

    def test_guide_uses_only_neutral_hosts_and_addresses(self):
        lowered = OFFICIAL_IMAGE_NAMESPACE.sub("", self.source.lower())
        for fragment in FORBIDDEN_FRAGMENTS:
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, lowered)
        self.assertEqual(find_private(self.source), [])
        for host in HOST_PATTERN.findall(self.source):
            with self.subTest(host=host):
                self.assertTrue(_is_allowed_host(host), host)
        for match in IPV4_PATTERN.finditer(self.source):
            with self.subTest(address=match.group(0)):
                self.assertIn(match.group(1), ALLOWED_IPS)


COMPOSE_FILE = REPO_ROOT / "docker" / "docker-compose.yml"
PORTAINER_FILE = REPO_ROOT / "docker-compose.portainer.yml"
ENTRYPOINT = REPO_ROOT / "backend" / "entrypoint.sh"


def _backend_variables() -> set[str]:
    """Namen aller Umgebungsvariablen und Einstellungen, die der Code des Backends liest"""
    name = r"""\(\s*["']([A-Z][A-Z0-9_]{2,})["']"""
    reads = re.compile(
        r"(?:\bgetenv|environ\.get|\benv\.get|\.get_(?:str|bool|int|float|list|json_str)|_config\.get|_setting_or_env|has_capability|worker_env)"
        + name + r"""|environ\[["']([A-Z][A-Z0-9_]{2,})["']\]""")
    found = set()
    backend = REPO_ROOT / "backend"
    for path in backend.rglob("*.py"):
        parts = path.relative_to(backend).parts
        if parts[0] not in {"venv", ".venv"} and "migrations" not in parts and not any(part.startswith("test") for part in parts):
            source = path.read_text(encoding="utf-8")
            found |= {first or second for first, second in reads.findall(source)}
            # Namen, die der Code zusammensetzt oder in einer Variablen hält
            found |= set(re.findall(r"""["'](KIKOKON_[A-Z0-9_]*[A-Z0-9])["']""", source))
    # Keine Umgebungsvariablen: Meldung des Doctors und zwei abgeleitete Einstellungen
    found -= {"KIKOKON_LOG_", "KIKOKON_DOCTOR_READY", "KIKOKON_PROXY_GROUP_ROLES_UNUSABLE", "KIKOKON_PROXY_SECRET"}
    return found | {"KIKOKON_LOG_" + option for option in ("ENABLED", "FORMAT", "HOST", "PORT", "TRANSPORT", "LEVEL")}


def _env_template_values() -> dict[str, str]:
    values = {}
    for line in COMPOSE_ENV_TEMPLATE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


class DatabaseChoiceComposeTests(SimpleTestCase):
    """TW-497: SQLite bleibt Standard, PostgreSQL ist über das Compose-Profil ``postgres`` zuschaltbar."""

    def setUp(self):
        self.source = COMPOSE_FILE.read_text(encoding="utf-8")
        self.compose = yaml.safe_load(self.source)
        self.services = self.compose["services"]
        self.postgres = self.services["postgres"]

    def test_optional_services_are_behind_a_profile(self):
        self.assertEqual(self.postgres["profiles"], ["postgres"])
        self.assertEqual(self.services["forgejo"]["profiles"], ["forgejo"])
        unprofiled = {name for name, service in self.services.items() if "profiles" not in service}
        self.assertEqual(unprofiled, {"backend", "frontend"})

    def test_postgres_image_is_pinned_by_digest(self):
        self.assertRegex(self.postgres["image"], r"^postgres:16@sha256:[0-9a-f]{64}$")

    def test_postgres_has_own_neutral_volume_and_no_published_port(self):
        self.assertIn("kikokon_pgdata:/var/lib/postgresql/data", self.postgres["volumes"])
        self.assertEqual(
            self.compose["volumes"]["kikokon_pgdata"]["name"], "${KIKOKON_PGDATA_VOLUME:-kikokon_pgdata}"
        )
        self.assertNotIn("ports", self.postgres)
        self.assertNotIn("labels", self.postgres)  # keine automatischen Updates durch Watchtower

    def test_postgres_password_is_required_without_default(self):
        env = self.postgres["environment"]
        self.assertIn("POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-}", env)
        self.assertNotRegex(self.source, r"POSTGRES_PASSWORD:-[^}]")
        # Pflichtprüfung beim Start statt ${...:?}: Compose prüft :? auch in inaktiven Profilen.
        guard = " ".join(self.postgres["entrypoint"])
        self.assertIn('[ -n "$$POSTGRES_PASSWORD" ] ||', guard)
        self.assertIn("exit 1", guard)
        self.assertTrue(guard.endswith("exec docker-entrypoint.sh postgres"))
        self.assertNotRegex(self.source, r"\$\{POSTGRES_PASSWORD:\?")

    def test_postgres_healthcheck_and_backend_waits_optionally(self):
        self.assertIn("pg_isready -U kikokon -d kikokon", self.postgres["healthcheck"]["test"][1])
        backend = self.services["backend"]
        self.assertEqual(
            backend["depends_on"]["postgres"], {"condition": "service_healthy", "required": False}
        )
        self.assertIn("DATABASE_URL=${DATABASE_URL:-}", backend["environment"])

    def test_env_template_documents_database_variables_as_empty_placeholders(self):
        values = _env_template_values()
        for key in ("COMPOSE_PROFILES", "POSTGRES_PASSWORD", "DATABASE_URL", "KIKOKON_PGDATA_VOLUME"):
            with self.subTest(key=key):
                self.assertEqual(values.get(key), "")
        source = COMPOSE_ENV_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("postgresql://kikokon:<postgres-passwort>@postgres:5432/kikokon", source)

    def test_portainer_stack_stays_without_postgres(self):
        portainer = yaml.safe_load(PORTAINER_FILE.read_text(encoding="utf-8"))
        self.assertNotIn("postgres", portainer["services"])
        self.assertNotIn("postgres", PORTAINER_FILE.read_text(encoding="utf-8").lower())


class ForgejoComposeTests(SimpleTestCase):
    """TW-661: Forgejo ist über das Compose-Profil ``forgejo`` zuschaltbar."""

    def setUp(self):
        self.source = COMPOSE_FILE.read_text(encoding="utf-8")
        self.compose = yaml.safe_load(self.source)
        self.forgejo = self.compose["services"]["forgejo"]
        self.env = dict(entry.split("=", 1) for entry in self.forgejo["environment"])

    def test_image_tag_comes_only_from_the_environment(self):
        # Ohne Wert entsteht ein Tag, das es nicht gibt. Der Fehler nennt dann die fehlende Variable.
        self.assertEqual(
            self.forgejo["image"], "codeberg.org/forgejo/forgejo:${FORGEJO_IMAGE_TAG:-FORGEJO_IMAGE_TAG-fehlt}-rootless"
        )
        self.assertEqual(_env_template_values()["FORGEJO_IMAGE_TAG"], "15")

    def test_own_volume_and_port_without_a_default(self):
        self.assertEqual(self.forgejo["volumes"], ["kikokon_forgejo:/var/lib/gitea"])
        self.assertEqual(
            self.compose["volumes"]["kikokon_forgejo"]["name"], "${KIKOKON_FORGEJO_VOLUME:-kikokon_forgejo}"
        )
        self.assertEqual(self.forgejo["ports"], ["${FORGEJO_BIND_HOST:-127.0.0.1}:${FORGEJO_HTTP_PORT:-}:3000"])

    def test_watchtower_never_updates_forgejo(self):
        self.assertNotIn("labels", self.forgejo)

    def test_setup_page_registration_and_ssh_are_off(self):
        self.assertEqual(self.env["FORGEJO__security__INSTALL_LOCK"], "true")
        self.assertEqual(self.env["FORGEJO__service__DISABLE_REGISTRATION"], "true")
        self.assertEqual(self.env["FORGEJO__server__DISABLE_SSH"], "true")
        self.assertEqual(self.env["FORGEJO__database__DB_TYPE"], "${FORGEJO_DB_TYPE:-sqlite3}")
        # Die Datenbank bleibt am Standardort im Volume.
        self.assertNotIn("FORGEJO__database__PATH", self.env)

    def test_postgres_is_optional_and_its_password_has_no_fallback(self):
        names = {"HOST": "HOST", "NAME": "NAME", "USER": "USER", "PASSWD": "PASSWORD"}
        for setting, name in names.items():
            self.assertEqual(self.env[f"FORGEJO__database__{setting}"], f"${{FORGEJO_DB_{name}:-}}")
        self.assertEqual(self.env["FORGEJO__database__SSL_MODE"], "${FORGEJO_DB_SSL_MODE:-disable}")
        self.assertEqual(self.forgejo["depends_on"], {"postgres": {"condition": "service_healthy", "required": False}})
        for name in ("FORGEJO_DB_TYPE", "FORGEJO_DB_HOST", "FORGEJO_DB_NAME", "FORGEJO_DB_USER", "FORGEJO_DB_PASSWORD", "FORGEJO_DB_SSL_MODE"):
            self.assertEqual(_env_template_values()[name], "")

    def test_secret_key_has_no_fallback(self):
        self.assertEqual(self.env["FORGEJO__security__SECRET_KEY"], "${FORGEJO_SECRET_KEY:-}")

    def test_webhooks_may_reach_the_backend_but_no_other_internal_host(self):
        self.assertEqual(self.env["FORGEJO__webhook__ALLOWED_HOST_LIST"], "external,backend")

    def test_kikokon_and_forgejo_use_the_same_address(self):
        self.assertEqual(self.env["FORGEJO__server__ROOT_URL"], "${FORGEJO_BASE_URL:-}")
        self.assertIn("FORGEJO_BASE_URL=${FORGEJO_BASE_URL:-}", self.compose["services"]["backend"]["environment"])

    def test_missing_values_only_stop_the_forgejo_container(self):
        # ${...:?} würde auch Installationen ohne das Profil abbrechen.
        self.assertNotRegex(self.source, r"\$\{(?:KIKOKON_)?FORGEJO_[A-Z_]+:\?")
        self.assertNotIn("forgejo", self.compose["services"]["backend"]["depends_on"])
        # YAML-Entrypoint: Compose macht aus $$ ein $.
        shell, option, guard = self.forgejo["entrypoint"]
        self.assertEqual((shell, option), ("sh", "-c"))
        start = "exec /usr/bin/dumb-init -- /usr/local/bin/docker-entrypoint.sh"
        self.assertTrue(guard.endswith(start))
        script = guard.replace("$$", "$").replace(start, "echo gestartet")
        complete = {
            "FORGEJO__server__ROOT_URL": "https://git.example.org", "FORGEJO__security__SECRET_KEY": "x" * 40,
            "FORGEJO_HTTP_PORT": "3000", "FORGEJO__database__DB_TYPE": "postgres", "FORGEJO__database__PASSWD": "y",
        }
        shell_path = shutil.which("sh")
        if shell_path is None:
            self.skipTest("Keine POSIX-Shell vorhanden.")
        for missing, name in ((None, ""), ("FORGEJO__server__ROOT_URL", "FORGEJO_BASE_URL"),
                              ("FORGEJO__security__SECRET_KEY", "FORGEJO_SECRET_KEY"), ("FORGEJO_HTTP_PORT", "FORGEJO_HTTP_PORT"),
                              ("FORGEJO__database__PASSWD", "FORGEJO_DB_PASSWORD")):
            with self.subTest(missing=missing):
                env = {key: "" if key == missing else value for key, value in complete.items()}
                result = subprocess.run([shell_path, "-c", script], env=env, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(result.returncode, 1 if missing else 0, result.stderr)
                self.assertEqual("gestartet" in result.stdout, not missing)
                self.assertIn(name, result.stderr)
                self.assertNotIn("x" * 40, result.stdout + result.stderr)

    def test_healthcheck_uses_the_forgejo_endpoint(self):
        self.assertIn("http://127.0.0.1:3000/api/healthz", self.forgejo["healthcheck"]["test"])

    def test_env_template_has_no_address_port_or_secret(self):
        values = _env_template_values()
        for key in ("FORGEJO_HTTP_PORT", "FORGEJO_BIND_HOST", "FORGEJO_SECRET_KEY", "KIKOKON_FORGEJO_VOLUME"):
            with self.subTest(key=key):
                self.assertEqual(values.get(key), "")

    def test_portainer_stack_stays_without_forgejo_service(self):
        self.assertNotIn("forgejo", yaml.safe_load(PORTAINER_FILE.read_text(encoding="utf-8"))["services"])


class EntrypointDatabaseBackupTests(SimpleTestCase):
    """TW-497: Das SQLite-Backup vor Migrationen läuft nur bei SQLite."""

    def setUp(self):
        self.source = ENTRYPOINT.read_text(encoding="utf-8")

    def test_engine_is_read_from_django_settings_with_sqlite_fallback(self):
        self.assertIn("settings.DATABASES['default']['ENGINE']", self.source)
        self.assertIn('|| DB_ENGINE=""', self.source)

    def test_sqlite_backup_and_restore_are_skipped_for_postgresql(self):
        pg_branch = self.source.index('if [ "$DB_ENGINE" = "django.db.backends.postgresql" ]; then')
        sqlite_branch = self.source.index('elif [ -f "$DB_FILE" ]; then')
        self.assertLess(pg_branch, sqlite_branch)
        self.assertLess(sqlite_branch, self.source.index('cp "$DB_FILE" "$BACKUP_TARGET"'))
        self.assertIn('cp -f "$BACKUP_TARGET" "$DB_FILE"', self.source)
        self.assertIn("pg_dump", self.source)


class InstallationGuideDatabaseTests(SimpleTestCase):
    """TW-497: Anleitung beschreibt Wahl, Sicherung und Umzug beider Datenbanken."""

    def setUp(self):
        self.source = INSTALL_GUIDE.read_text(encoding="utf-8")

    def _section(self, heading: str) -> str:
        start = self.source.index(heading)
        end = self.source.find("\n## ", start)
        following = self.source.find("\n### ", start + len(heading))
        ends = [pos for pos in (end, following) if pos != -1]
        return self.source[start: min(ends) if ends else len(self.source)]

    def test_database_choice_section(self):
        section = self._section("### 3.3 Datenbank wählen")
        for fragment in (
            "| **SQLite** (Standard) | **PostgreSQL** |",
            "COMPOSE_PROFILES=postgres",
            "POSTGRES_PASSWORD=<postgres-passwort>",
            "DATABASE_URL=postgresql://kikokon:<postgres-passwort>@postgres:5432/kikokon",
            "--profile postgres",
            "token_urlsafe",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, section)

    def test_backup_section_covers_both_databases(self):
        section = self._section("### 3.7 Datenbank sichern")
        for fragment in ("db.sqlite3", "docker exec kikokon-postgres pg_dump", "pg_restore", "Transaktion"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, section)

    def test_migration_section_has_backup_export_import_and_checks(self):
        section = self._section("### 3.8 Umzug von SQLite nach PostgreSQL")
        steps = [
            "docker cp kikokon-backend:/app/data",
            "manage.py dumpdata",
            "--exclude contenttypes --exclude auth.permission --exclude sessions",
            "up -d --wait postgres",
            "manage.py migrate --noinput",
            "manage.py loaddata /app/data/umzug-sqlite.json",
            "diff zaehlung-sqlite.txt zaehlung-postgres.txt",
            "/api/v1/health",
            "rm /app/data/umzug-sqlite.json",
        ]
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions), "Reihenfolge der Umzugsschritte")
        self.assertIn("--natural-foreign --natural-primary", section)
        self.assertIn("Rückweg", section)
        # Der Entrypoint wertet keine Argumente aus; Verwaltungsbefehle brauchen --entrypoint python.
        for line in section.splitlines():
            if "$KIKOKON_COMPOSE run" in line:
                with self.subTest(line=line):
                    self.assertIn("--entrypoint python backend manage.py", line)

    def test_sections_are_numbered_consecutively(self):
        numbers = re.findall(r"(?m)^### 3\.(\d+) ", self.source)
        self.assertEqual([int(n) for n in numbers], list(range(1, len(numbers) + 1)))
        for ref in re.findall(r"Abschnitt (3\.\d+)", self.source):
            with self.subTest(ref=ref):
                self.assertIn(f"### {ref} ", self.source)


class RustWorkerComposeTests(SimpleTestCase):
    def test_worker_binding_and_credentials_come_from_environment(self):
        directory = REPO_ROOT / "deploy" / "worker"
        compose = yaml.safe_load((directory / "docker-compose.example.yml").read_text())
        worker = compose["services"]["worker"]
        self.assertEqual(worker["ports"], [
            "${WORKER_PUBLISH_IP:?}:${WORKER_PUBLISH_PORT:?}:${WORKER_LISTEN_PORT:?}",
        ])
        self.assertIn("KIKOKON_WORKER_BIND=${WORKER_LISTEN_IP:?}:${WORKER_LISTEN_PORT:?}", worker["environment"])
        self.assertIn("KIKOKON_WORKER_REPO_ROOTS=${KIKOKON_WORKER_REPO_ROOTS:?}", worker["environment"])
        self.assertIn("KIKOKON_WORKER_TOKEN=${KIKOKON_WORKER_TOKEN:?}", worker["environment"])
        self.assertIn("MODELL_SCHLUESSEL", worker["environment"])

        example = dict(
            line.split("=", 1) for line in (directory / "compose.env.example").read_text().splitlines()
            if line and not line.startswith("#")
        )
        self.assertTrue(ipaddress.ip_address(example["WORKER_PUBLISH_IP"]).is_loopback)
        self.assertNotEqual(example["WORKER_PUBLISH_PORT"], "8099")
        self.assertEqual(example["KIKOKON_WORKER_TOKEN"], "")
        self.assertNotIn("MODELL_SCHLUESSEL", example)


class LeastPrivilegeTests(SimpleTestCase):
    """TW-871: Container ohne root, Zugriff auf den Docker-Socket nur auf Wunsch."""

    def test_docker_socket_needs_the_updates_profile(self):
        for path in (COMPOSE_FILE, PORTAINER_FILE):
            services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
            with self.subTest(path=path.name):
                with_socket = {name for name, service in services.items() if "docker.sock" in str(service.get("volumes"))}
                self.assertEqual(with_socket, {"watchtower"})
                self.assertEqual(services["watchtower"]["profiles"], ["updates"])

    def test_token_is_not_required_without_the_profile(self):
        # Compose prüft ${...:?} auch in inaktiven Profilen.
        for path in (COMPOSE_FILE, PORTAINER_FILE):
            with self.subTest(path=path.name):
                self.assertNotIn("WATCHTOWER_API_TOKEN:?", path.read_text(encoding="utf-8"))

    def test_guides_and_template_name_the_profile(self):
        for name in ("docs/installation.md", "docs/installation.en.md", "deploy/compose.env.example"):
            with self.subTest(name=name):
                source = (REPO_ROOT / name).read_text(encoding="utf-8")
                self.assertIn("COMPOSE_PROFILES=updates", source)
                self.assertIn("COMPOSE_PROFILES=postgres,updates", source)

    def test_images_do_not_run_as_root(self):
        frontend = (REPO_ROOT / "docker" / "frontend.Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^USER (\S+)", frontend, re.MULTILINE), ["101:0"])
        backend = (REPO_ROOT / "docker" / "backend.Dockerfile").read_text(encoding="utf-8")
        uid = re.search(r"^APP_UID=(\d+)", ENTRYPOINT.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertRegex(backend, rf"useradd [^\n]*--uid {uid[1]} --gid 0 ")
        # Sonst könnte KIKokon sein eigenes Startskript ändern, das beim nächsten Start als root läuft.
        self.assertNotRegex(backend, r"chmod -R g=u /app(\s|$)")
        self.assertIn("chmod -R g=u /app/data /app/staticfiles", backend)
        # Kein USER: Nur root kann die Rechte vorhandener Volumes anpassen, das Startskript gibt root danach ab.
        self.assertNotRegex(backend, r"(?m)^USER ")

    def test_frontend_is_reached_on_the_port_that_needs_no_root(self):
        for path, service in ((COMPOSE_FILE, "frontend"), (PORTAINER_FILE, "frontend")):
            with self.subTest(path=path.name):
                (port,) = yaml.safe_load(path.read_text(encoding="utf-8"))["services"][service]["ports"]
                self.assertTrue(port.endswith(":8080"), port)

    def test_updates_profile_checks_for_new_images_by_itself(self):
        for path in (COMPOSE_FILE, PORTAINER_FILE):
            with self.subTest(path=path.name):
                watchtower = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]["watchtower"]
                self.assertIn("--http-api-periodic-polls", watchtower["command"])
                self.assertTrue(any(value.startswith("WATCHTOWER_POLL_INTERVAL=300") for value in watchtower["environment"]))

    def test_podman_uses_the_port_open_to_everyone(self):
        script = (REPO_ROOT / "deploy" / "podman" / "kikokon.sh").read_text(encoding="utf-8")
        self.assertIn(':${port:-8080}:8080"', script)

    def test_portal_bridge_can_still_read_private_keys(self):
        source = (REPO_ROOT / "docker" / "docker-compose.portal-bridge.yml").read_text(encoding="utf-8")
        self.assertEqual(yaml.safe_load(source)["services"]["portal-bridge"]["user"], "0:0")


@unittest.skipUnless(shutil.which("sh"), "Keine POSIX-Shell vorhanden")
class EntrypointUserTests(SimpleTestCase):
    """Das echte Startskript bis zur Übergabe, mit nachgestellten Systembefehlen."""

    def _run(self, *, uid="0", setpriv_works=True, writable=True, secret_readable=True, copy_works=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data" / "backups").mkdir(parents=True)
            (root / "data" / "db.sqlite3").write_text("alt", encoding="utf-8")
            secret = root / "secret"
            secret.write_text("wert", encoding="utf-8")
            tools = {
                "id": f"echo {uid}",
                "find": 'echo "FIND $*" >> "$LOG"',
                "install": f'echo "INSTALL $*" >> "$LOG"; exit {int(not copy_works)}',
                "mkdir": ":",
                "python": 'echo "PYTHON als root" >> "$LOG"; exit 1',
                "setpriv": (
                    f'[ {int(setpriv_works)} = 1 ] || exit 1\n'
                    'while [ "${1#--}" != "$1" ]; do case "$1" in --reuid|--regid) shift ;; esac; shift; done\n'
                    f'case "$1 $2" in "true "*) exit 0 ;; "sh -c") exit {int(not writable)} ;; "test -r") exit {int(not secret_readable)} ;; esac\n'
                    'echo "APP $* secret=$KIKOKON_PROXY_SECRET_FILE home=$HOME" >> "$LOG"'
                ),
            }
            for name, body in tools.items():
                (root / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
                (root / name).chmod(0o755)
            script = root / "entrypoint.sh"
            source = ENTRYPOINT.read_text(encoding="utf-8").replace("/app/data", (root / "data").as_posix())
            script.write_text(source, encoding="utf-8", newline="\n")
            result = subprocess.run(
                [shutil.which("sh"), script.as_posix()], capture_output=True, encoding="utf-8", timeout=60,
                env={**os.environ, "PATH": f"{root}{os.pathsep}{os.environ['PATH']}", "LOG": (root / "log").as_posix(),
                     "KIKOKON_PROXY_SECRET_FILE": secret.as_posix()},
            )
            log = (root / "log").read_text(encoding="utf-8") if (root / "log").exists() else ""
            return log, result.stdout + result.stderr, secret.as_posix()

    def test_root_adjusts_the_volume_and_hands_over(self):
        log, _, secret = self._run()
        self.assertIn("-exec chown -h 10001:0", log)
        self.assertRegex(log, rf"APP \S*entrypoint\.sh secret={re.escape(secret)} home=/tmp")
        self.assertNotIn("PYTHON als root", log)
        self.assertNotIn("INSTALL", log)

    def test_secret_only_root_can_read_is_passed_on_as_private_copy(self):
        log, _, _ = self._run(secret_readable=False)
        self.assertRegex(log, r"INSTALL -m 0400 -o 10001 -g 0 \S+ /run/kikokon/KIKOKON_PROXY_SECRET_FILE")
        self.assertIn("secret=/run/kikokon/KIKOKON_PROXY_SECRET_FILE", log)

    def test_start_continues_as_root_with_a_warning_if_the_change_is_impossible(self):
        for options in ({"setpriv_works": False}, {"writable": False}, {"secret_readable": False, "copy_works": False}):
            with self.subTest(options=options):
                log, output, _ = self._run(**options)
                self.assertNotIn("APP ", log)
                self.assertIn("PYTHON als root", log)
                self.assertIn("läuft weiter als root", output)

    def test_any_other_user_changes_nothing(self):
        log, output, _ = self._run(uid="1000650000")
        self.assertNotIn("FIND", log)
        self.assertNotIn("APP ", log)
        self.assertNotIn("root", output.replace("als root", ""))


class FirstRunSecurityComposeTests(SimpleTestCase):
    """TW-565: Öffentliches Compose ohne Port 8000, Standard-Bindung 127.0.0.1:80, Portainer & Zugang."""

    def test_public_compose_hides_backend_port_and_binds_frontend_to_loopback_by_default(self):
        compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
        services = compose["services"]
        self.assertNotIn("ports", services["backend"])
        self.assertEqual(services["frontend"]["ports"], ["${KIKOKON_BIND_HOST:-127.0.0.1}:80:8080"])

    def test_compose_env_template_documents_bind_host_default_loopback(self):
        values = _env_template_values()
        self.assertEqual(values.get("KIKOKON_BIND_HOST"), "127.0.0.1")

    def test_portainer_compose_remains_valid_and_functional(self):
        portainer = yaml.safe_load(PORTAINER_FILE.read_text(encoding="utf-8"))
        services = portainer["services"]
        self.assertEqual(services["backend"]["network_mode"], "host")
        self.assertIn("3080:8080", services["frontend"]["ports"])
        self.assertIn("127.0.0.1:8085:8080", services["watchtower"]["ports"])

    def test_entrypoint_ensures_one_time_setup_code_after_migrations(self):
        source = ENTRYPOINT.read_text(encoding="utf-8")
        migrate_pos = source.index("python manage.py migrate --noinput")
        setup_pos = source.index("python manage.py write_protection --ensure-setup-code")
        gunicorn_pos = source.index("exec gunicorn")
        self.assertLess(migrate_pos, setup_pos)
        self.assertLess(setup_pos, gunicorn_pos)

    def test_installation_guide_documents_bind_host_and_first_run_setup(self):
        guide = INSTALL_GUIDE.read_text(encoding="utf-8")
        self.assertIn("KIKOKON_BIND_HOST", guide)
        self.assertIn("127.0.0.1", guide)
        self.assertIn("Einrichtungscode", guide)
        self.assertNotIn("curl http://localhost:8000/api/v1/health", guide)

    def test_installation_guide_covers_proxy_scripts_and_lost_access(self):
        """Die Anleitung braucht keine eigene Umstiegsseite für alte Versionen."""
        self.assertFalse((REPO_ROOT / "docs" / "installation" / "umstieg-0.2.1.md").exists())
        for name in ("installation.md", "installation.en.md"):
            source = (REPO_ROOT / "docs" / name).read_text(encoding="utf-8")
            for required in (
                "/api/v1/health/ready",
                "/api/v1/health/operations",
                "/api/v1/auth/status",
                "CSRF_TRUSTED_ORIGINS",
                "SESSION_COOKIE_SECURE",
                "CSRF_COOKIE_SECURE",
                "SECURE_PROXY_SSL_HEADER_ENABLED",
                "Authorization: Bearer",
                "Content-Type: application/json",
                "write_protection --unlock",
                "changepassword",
                "KIKOKON_WRITE_PROTECTION=off",
            ):
                with self.subTest(name=name, required=required):
                    self.assertIn(required, source)

    def test_development_stack_is_local_and_has_no_known_key(self):
        compose = yaml.safe_load((REPO_ROOT / "docker" / "docker-compose.dev.yml").read_text(encoding="utf-8"))
        ports = [port for service in compose["services"].values() for port in service.get("ports", [])]
        self.assertEqual(len(ports), 2)
        for port in ports:
            self.assertTrue(port.startswith("127.0.0.1:"), port)
        environment = compose["services"]["backend-dev"]["environment"]
        self.assertFalse([value for value in environment if value.startswith("DJANGO_SECRET_KEY=")])
        self.assertIn("DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1", environment)
        self.assertIn("dev-key-for-local-pc", KNOWN_INSECURE_SECRET_KEYS)
