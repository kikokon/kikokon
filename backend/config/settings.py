import atexit
import json
import logging
import os
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.exceptions import ImproperlyConfigured

from apps.projects.container_fields import normalize_registry_url
from config.profiles import KNOWN_INSECURE_SECRET_KEYS, load_config, validate_startup_config

BASE_DIR = Path(__file__).resolve().parent.parent

if sys.argv[1:2] == ['test']:
    # Keep file locks and other test data local to this test run.
    _test_data_dir = TemporaryDirectory(prefix='kikokon-test-')
    DATA_DIR = Path(_test_data_dir.name)
    # Parallele Testprozesse bekommen je ein eigenes Datenverzeichnis (config/test_runner.py)
    TEST_RUNNER = 'config.test_runner.TestRunner'
    # Close log files before temporary directory cleanup, including on Windows.
    atexit.register(logging.shutdown)
else:
    DATA_DIR = BASE_DIR / 'data'
    DATA_DIR.mkdir(exist_ok=True)
LOGS_DIR = DATA_DIR / 'logs'
LOGS_DIR.mkdir(exist_ok=True)

_config = load_config()
validate_startup_config(_config)
KIKOKON_PROFILE = _config.profile
KIKOKON_STAGE = _config.stage
INSTANCE_MODE = _config.instance_mode
REQUIRE_SECRET_KEY = _config.has_capability('REQUIRE_SECRET_KEY')
STRICT_AUTH = _config.has_capability('STRICT_AUTH')
ALLOW_HEADER_ROLES = _config.has_capability('ALLOW_HEADER_ROLES')
AUTO_MERGE_ENABLED = _config.has_capability('AUTO_MERGE_ENABLED')
CLI_WORKER_ENABLED = _config.has_capability('CLI_WORKER_ENABLED')
WOL_ENABLED = _config.has_capability('WOL_ENABLED')
SECRETS_KEY_FILE_ONLY = _config.has_capability('SECRETS_KEY_FILE_ONLY')
KIKOKON_SECRETS_KEY_FILE = _config.get_str('KIKOKON_SECRETS_KEY_FILE')
SELF_PROD_TRACKING = _config.has_capability('SELF_PROD_TRACKING')

SESSION_COOKIE_SECURE = _config.get_bool('SESSION_COOKIE_SECURE')
CSRF_COOKIE_SECURE = _config.get_bool('CSRF_COOKIE_SECURE')
SESSION_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = _config.get_int('SECURE_HSTS_SECONDS', 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _config.get_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS')
SECURE_HSTS_PRELOAD = _config.get_bool('SECURE_HSTS_PRELOAD')
if _config.get_bool('SECURE_PROXY_SSL_HEADER_ENABLED'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

DEBUG = _config.get_bool('DJANGO_DEBUG')

_env_secret = _config.get_str('DJANGO_SECRET_KEY')
if _env_secret and _env_secret not in KNOWN_INSECURE_SECRET_KEYS:
    SECRET_KEY = _env_secret
elif REQUIRE_SECRET_KEY and not DEBUG:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set to a secure random value when REQUIRE_SECRET_KEY is enabled.")
else:
    # Persist auto-generated secret key in DATA_DIR for Raspberry Pi / Home-Lab so sessions survive restarts
    _secret_file = DATA_DIR / '.django_secret_key'
    if _secret_file.exists():
        SECRET_KEY = _secret_file.read_text(encoding='utf-8').strip()
    else:
        SECRET_KEY = secrets.token_urlsafe(50)
        try:
            _secret_file.write_text(SECRET_KEY, encoding='utf-8')
        except OSError:
            pass

ALLOWED_HOSTS = _config.get_list('DJANGO_ALLOWED_HOSTS')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'corsheaders',
    # KIKokon Domain Apps
    'apps.tasks',
    'apps.ai_assistant',
    'apps.pulse',
    'apps.cicd',
    'apps.projects',
    'apps.collaboration',
    'apps.compliance',
    'apps.servicedesk',
    'apps.system_settings',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'config.middleware.ApiErrorLoggingMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

from urllib.parse import urlparse

_db_url = _config.get_str('DATABASE_URL')
if _db_url and _db_url.startswith(('postgres://', 'postgresql://')):
    _parsed_db = urlparse(_db_url)
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': _parsed_db.path.lstrip('/'),
            'USER': _parsed_db.username or '',
            'PASSWORD': _parsed_db.password or '',
            'HOST': _parsed_db.hostname or 'localhost',
            'PORT': str(_parsed_db.port or 5432),
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': DATA_DIR / 'db.sqlite3',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = _config.get_str('LANGUAGE_CODE')
TIME_ZONE = _config.get_str('TIME_ZONE')
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# CORS Settings (Explicit Origins, configurable via CORS_ALLOWED_ORIGINS)
CORS_ALLOW_ALL_ORIGINS = _config.get_bool('CORS_ALLOW_ALL_ORIGINS')
CORS_ALLOWED_ORIGINS = _config.get_list('CORS_ALLOWED_ORIGINS')
CORS_ALLOW_CREDENTIALS = True

# KIKokon API & Webhook Security
KIKOKON_API_TOKEN = _config.get_str('KIKOKON_API_TOKEN')
# Feste Rolle (und optionaler Benutzername) für den statischen KIKOKON_API_TOKEN (Standard: DEVELOPER, nie per Header).
KIKOKON_API_TOKEN_ROLE = _config.get_str('KIKOKON_API_TOKEN_ROLE').upper() or 'DEVELOPER'
KIKOKON_API_TOKEN_USER = _config.get_str('KIKOKON_API_TOKEN_USER') or 'api-token'
# Vertraute Reverse-Proxy-Adressen (IP oder CIDR, kommagetrennt). Leer = Proxy-Identitäts-Header werden nie akzeptiert.
KIKOKON_TRUSTED_PROXIES = _config.get_list('KIKOKON_TRUSTED_PROXIES')


def _parse_proxy_group_roles(raw: object) -> dict[str, str]:
    if isinstance(raw, dict):
        return {
            str(k).strip(): str(v).strip().upper()
            for k, v in raw.items()
            if str(k).strip() and str(v).strip()
        }
    text = (str(raw) if raw is not None else '').strip()
    if not text:
        return {}
    if text.startswith('{'):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return {
                    str(k).strip(): str(v).strip().upper()
                    for k, v in data.items()
                    if str(k).strip() and str(v).strip()
                }
        except Exception:
            return {}
    mapping: dict[str, str] = {}
    for entry in text.split(','):
        if '=' in entry:
            group, role = entry.split('=', 1)
            group, role = group.strip(), role.strip().upper()
            if group and role:
                mapping[group] = role
    return mapping


# Optionale Gruppenzuordnung für X-Forwarded-Groups vertrauter Proxys (JSON oder "gruppe=ROLLE,...")
KIKOKON_PROXY_GROUP_ROLES = _parse_proxy_group_roles(_config.get('KIKOKON_PROXY_GROUP_ROLES', ''))
WEBHOOK_SECRET = _config.get_str('WEBHOOK_SECRET')
# Nur für die lokale Entwicklung: erlaubt eingehende Webhooks ohne gesetztes WEBHOOK_SECRET (TW-394).
WEBHOOK_SECRET_OPTIONAL = _config.get_bool('WEBHOOK_SECRET_OPTIONAL')
# Worker-Konfiguration (neutral leer; konkrete Adressen über KIKOKON_CONFIG_FILE oder Env)
WORKER_HOST = _config.get_str('WORKER_HOST')
WORKER_PORT = _config.get_int('WORKER_PORT', 8099)
WORKER_MAC = _config.get_str('WORKER_MAC')
WORKER_BROADCAST = _config.get_str('WORKER_BROADCAST')
# Gemeinsames Bearer-Token für den Worker-Agenten (TW-392/TW-461). Für geschützte Worker-Aufrufe erforderlich.
WORKER_TOKEN = _config.get_str('WORKER_TOKEN')
WORKER_ALLOWED_URLS = _config.get_list('WORKER_ALLOWED_URLS')
LITELLM_BASE_URL = _config.get_str('LITELLM_BASE_URL')
LITELLM_ALLOWED_URLS = _config.get_list('LITELLM_ALLOWED_URLS')
LITELLM_DEFAULT_MODEL = _config.get_str('LITELLM_DEFAULT_MODEL')
LITELLM_AUDIT_MODEL = _config.get_str('LITELLM_AUDIT_MODEL') or LITELLM_DEFAULT_MODEL
CONCEPT_INVENTORY_GIT_URL = _config.get_str('CONCEPT_INVENTORY_GIT_URL')
OLLAMA_BASE_URL = _config.get_str('OLLAMA_BASE_URL')
OLLAMA_DEFAULT_MODEL = _config.get_str('OLLAMA_DEFAULT_MODEL')
# Deployment-Trigger: Watchtower im HTTP-API-Modus.
# (Portainer-Stack-Webhooks gibt es nur in der Business Edition, daher kein Portainer-Webhook mehr.)
WATCHTOWER_API_URL = _config.get_str('WATCHTOWER_API_URL')  # z. B. http://watchtower:8080
WATCHTOWER_API_TOKEN = _config.get_str('WATCHTOWER_API_TOKEN')
# Nur diese Images werden per Deploy-Knopf aktualisiert (leer = alle von Watchtower überwachten Container).
WATCHTOWER_IMAGES = _config.get_list('WATCHTOWER_IMAGES')
# Hosts, an die das Backend einen Deploy-Trigger (samt Token) senden darf.
DEPLOY_ALLOWED_HOSTS = _config.get_list('DEPLOY_ALLOWED_HOSTS', lowercase=True)
# JSON-Objekt, indiziert nach Stage-UUID: Rolle, Deploy-URL und Image-Quellen pro Komponente.
# Lesende Diagnose auf dem Pi (7.2): eigener kleiner Dienst mit fester Befehlsliste, siehe deploy/pi-diagnose
PI_DIAGNOSE_URL = _config.get_str('PI_DIAGNOSE_URL').rstrip('/')
PI_DIAGNOSE_TOKEN = _config.get_str('PI_DIAGNOSE_TOKEN')
RELEASE_DEPLOY_TARGETS = _config.get_json_str('RELEASE_DEPLOY_TARGETS')
RELEASE_DEPLOY_TOKEN = _config.get_str('RELEASE_DEPLOY_TOKEN')
# Explizit für reine Tests konfigurierte Legacy-Trigger (keine Release-Bestätigung).
TEST_DEPLOY_TRIGGER_URLS = _config.get_list('TEST_DEPLOY_TRIGGER_URLS')
# Wie lange der Deploy-Endpunkt auf eine Antwort von Watchtower wartet, bevor er
# "angestoßen" meldet (das Backend wird beim Update meist selbst neu gestartet).
DEPLOY_TRIGGER_WAIT_SECONDS = _config.get_float('DEPLOY_TRIGGER_WAIT_SECONDS')

# TW-491: Namenspräfix der eigenen Images (Promotion, Rollback). Erlaubt: "kikokon" oder der alte
# Name; erst zusammen mit der Umstellung des Portainer-Stacks auf die neuen Image-Namen ändern.
SELF_IMAGE_NAME_PREFIX = _config.get_str('KIKOKON_IMAGE_NAME_PREFIX')

# Forgejo Integration (Issue-/PR-Synchronisation & Container-Registry Promotion)
FORGEJO_BASE_URL = _config.get_str('FORGEJO_BASE_URL').rstrip('/')
FORGEJO_API_TOKEN = _config.get_str('FORGEJO_API_TOKEN')
REGISTRY_BASE_URL = normalize_registry_url(_config.get_str('REGISTRY_BASE_URL') or FORGEJO_BASE_URL)
REGISTRY_NAMESPACE = _config.get_str('REGISTRY_NAMESPACE')
REGISTRY_USERNAME = _config.get_str('REGISTRY_USERNAME') or REGISTRY_NAMESPACE
REGISTRY_TOKEN = _config.get_str('REGISTRY_TOKEN') or FORGEJO_API_TOKEN
# TW-458: Zusätzliche Registry-Origins (Schema, Host, Port); ohne Schema gilt HTTPS.
# Der Origin aus REGISTRY_BASE_URL ist immer erlaubt (SSRF-Schutz).
REGISTRY_ALLOWED_HOSTS = _config.get_list('REGISTRY_ALLOWED_HOSTS', lowercase=True)

# Persistentes Fehler- & System-Logging in DATA_DIR/logs/kikokon.log
# (TW-491: ältere Einträge bleiben in threadweaver.log liegen und werden nicht verschoben.)
LOG_FILE_PATH = LOGS_DIR / 'kikokon.log'
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'kikokon': {
            'format': '%(asctime)s [%(levelname)s] %(name)s: %(message)s',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'kikokon',
        },
        'file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(LOG_FILE_PATH),
            'maxBytes': 2 * 1024 * 1024,
            'backupCount': 3,
            'encoding': 'utf-8',
            'formatter': 'kikokon',
            'level': 'INFO',
        },
    },
    'root': {
        'handlers': ['console', 'file'],
        'level': 'INFO',
    },
    'loggers': {
        'django.request': {
            'handlers': ['console', 'file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'kikokon': {
            'handlers': ['console', 'file'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

