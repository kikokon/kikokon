import atexit
import logging
import os
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.exceptions import ImproperlyConfigured

from apps.projects.container_fields import normalize_registry_url, registry_token
from config.hosts import split_lan
from config.database_url import database_config
from config.profiles import (
    KNOWN_INSECURE_SECRET_KEYS,
    load_config,
    parse_proxy_group_roles,
    resolve_proxy_group_format,
    resolve_proxy_identity_headers,
    resolve_proxy_input,
    resolve_proxy_logout_url,
    resolve_proxy_organisations,
    resolve_proxy_role_source,
    resolve_proxy_secret,
    validate_startup_config,
)
from config.remote_logging import configure as configure_remote_logging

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
    DATA_DIR = Path(os.environ.get('KIKOKON_DATA_DIR') or BASE_DIR / 'data')
    DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR = DATA_DIR / 'logs'
LOGS_DIR.mkdir(exist_ok=True)

_config = load_config()
validate_startup_config(_config)
KIKOKON_PROFILE = _config.profile
KIKOKON_STAGE = _config.stage
KIKOKON_RUNBOOK_URL = _config.get_str("KIKOKON_RUNBOOK_URL")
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
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_TRUSTED_ORIGINS = _config.get_list('CSRF_TRUSTED_ORIGINS')
SECURE_HSTS_SECONDS = _config.get_int('SECURE_HSTS_SECONDS', 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _config.get_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS')
SECURE_HSTS_PRELOAD = _config.get_bool('SECURE_HSTS_PRELOAD')
if _config.get_bool('SECURE_PROXY_SSL_HEADER_ENABLED'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

DEBUG = _config.get_bool('DJANGO_DEBUG')

_env_secret = _config.get_str('DJANGO_SECRET_KEY')
SECRET_KEY_FROM_FILE = False
# Ein nicht ersetzter Platzhalter aus den Vorlagen (<…>) ist öffentlich bekannt und gilt als nicht gesetzt.
_env_secret_is_placeholder = _env_secret.startswith('<') and _env_secret.endswith('>')
if _env_secret and _env_secret not in KNOWN_INSECURE_SECRET_KEYS and not _env_secret_is_placeholder:
    SECRET_KEY = _env_secret
elif REQUIRE_SECRET_KEY and not DEBUG:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set to a secure random value when REQUIRE_SECRET_KEY is enabled.")
else:
    # Persist auto-generated secret key in DATA_DIR for Raspberry Pi / Home-Lab so sessions survive restarts
    SECRET_KEY_FROM_FILE = True
    _secret_file = DATA_DIR / '.django_secret_key'
    if _secret_file.exists():
        SECRET_KEY = _secret_file.read_text(encoding='utf-8').strip()
    else:
        SECRET_KEY = secrets.token_urlsafe(50)
        try:
            _secret_file.write_text(SECRET_KEY, encoding='utf-8')
        except OSError:
            pass

ALLOWED_HOSTS, LAN_HOSTS = split_lan(_config.get_list('DJANGO_ALLOWED_HOSTS'), CSRF_TRUSTED_ORIGINS)

# Meldungen des Browsers ans Log je Minute und Prozess (TW-876)
KIKOKON_CLIENT_LOG_PER_MINUTE = _config.get_int('KIKOKON_CLIENT_LOG_PER_MINUTE', 120)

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
    'apps.notifications',
    'apps.doctor',
]

MIDDLEWARE = [
    'config.hosts.LanHostMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'config.middleware.SecureCookiesMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'config.middleware.AdminSiteMiddleware',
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

DATABASES = {'default': database_config(_config.get_str('DATABASE_URL'), DATA_DIR / 'db.sqlite3')}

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
# Lese-Token nur für /api/v1/metrics (Prometheus). Leer = Adresse abgeschaltet.
KIKOKON_METRICS_TOKEN = _config.get_str('KIKOKON_METRICS_TOKEN')
# Lese-Token nur für /api/v1/worker-scaling (benötigte Worker für den Cluster). Leer = Adresse abgeschaltet.
KIKOKON_SCALING_TOKEN = _config.get_str('KIKOKON_SCALING_TOKEN')
# Vertraute Reverse-Proxy-Adressen (IP oder CIDR, kommagetrennt). Leer = Proxy-Identitäts-Header werden nie akzeptiert.
KIKOKON_TRUSTED_PROXIES = _config.get_list('KIKOKON_TRUSTED_PROXIES')
# Geheimnis aus KIKOKON_PROXY_SECRET_FILE, mit dem sich der Proxy zusätzlich ausweist (TW-794). Nie protokollieren.
KIKOKON_PROXY_SECRET = resolve_proxy_secret(_config)
# Kopfzeilen mit dem Benutzer: X-Forwarded-* oder X-PVP-* (TW-830)
KIKOKON_PROXY_INPUT = resolve_proxy_input(_config, KIKOKON_PROXY_SECRET)
# Optionale Gruppenzuordnung für X-Forwarded-Groups vertrauter Proxys (JSON oder "gruppe=ROLLE,...")
# Rollen mit Zusatz in Klammern und die Organisationen dieser Installation (TW-829)
KIKOKON_PROXY_GROUP_FORMAT = resolve_proxy_group_format(_config)
KIKOKON_PROXY_ORGANISATIONS = resolve_proxy_organisations(_config)
KIKOKON_PROXY_GROUP_ROLES, KIKOKON_PROXY_GROUP_ROLES_UNUSABLE = parse_proxy_group_roles(
    _config.get('KIKOKON_PROXY_GROUP_ROLES'), KIKOKON_PROXY_GROUP_FORMAT
)
# Vorrang bei Proxy-Anmeldung: 'group' oder 'profile' (Standard je Betriebsprofil).
KIKOKON_PROXY_ROLE_SOURCE = resolve_proxy_role_source(_config)
# Kennung, Name und E-Mail vom Proxy, Konto beim ersten Besuch und Abmeldeadresse (TW-797)
KIKOKON_PROXY_IDENTITY_HEADERS = resolve_proxy_identity_headers(_config, KIKOKON_PROXY_SECRET, KIKOKON_PROXY_INPUT)
KIKOKON_PROXY_CREATE_ACCOUNTS = _config.get_bool('KIKOKON_PROXY_CREATE_ACCOUNTS')
KIKOKON_PROXY_LOGOUT_URL = resolve_proxy_logout_url(_config)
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
# Nur diese Images lässt KIKokon auf Test-Stages mit eigenem Watchtower aktualisieren (leer = alle dort überwachten Container).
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

# TW-491/TW-505: Namenspräfix der eigenen Images (Promotion, Rollback). Einziger Wert: "kikokon".
SELF_IMAGE_NAME_PREFIX = _config.get_str('KIKOKON_IMAGE_NAME_PREFIX')

# Forgejo Integration (Issue-/PR-Synchronisation & Container-Registry Promotion)
GIT_SERVER = _config.get_str('GIT_SERVER')
GITHUB_API_BASE_URL = _config.get_str('GITHUB_API_BASE_URL').rstrip('/')
GITHUB_API_TOKEN = _config.get_str('GITHUB_API_TOKEN')
FORGEJO_BASE_URL = _config.get_str('FORGEJO_BASE_URL').rstrip('/')
FORGEJO_API_TOKEN = _config.get_str('FORGEJO_API_TOKEN')
REGISTRY_BASE_URL = normalize_registry_url(_config.get_str('REGISTRY_BASE_URL') or FORGEJO_BASE_URL)
REGISTRY_NAMESPACE = _config.get_str('REGISTRY_NAMESPACE')
REGISTRY_USERNAME = _config.get_str('REGISTRY_USERNAME') or REGISTRY_NAMESPACE
REGISTRY_TOKEN = registry_token(REGISTRY_BASE_URL, _config.get_str('REGISTRY_TOKEN'), FORGEJO_BASE_URL, FORGEJO_API_TOKEN)
# TW-458: Zusätzliche Registry-Origins (Schema, Host, Port); ohne Schema gilt HTTPS.
# Der Origin aus REGISTRY_BASE_URL ist immer erlaubt (SSRF-Schutz).
REGISTRY_ALLOWED_HOSTS = _config.get_list('REGISTRY_ALLOWED_HOSTS', lowercase=True)

# Persistentes Fehler- & System-Logging in DATA_DIR/logs/kikokon.log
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
configure_remote_logging(LOGGING, os.environ, KIKOKON_STAGE)

