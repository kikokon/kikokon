"""TW-205: Konfiguration und verschlüsselte Secrets einer Container-Stage.

Nach außen gibt es Secrets ausschließlich als „gesetzt ja/nein“ bzw. als Liste der Variablennamen.
"""
import base64
import json
from typing import Any, Dict, Optional

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import container_fields as f
from . import secret_box
from .apex_fields import inspect_wallet
from .dummy_stage import effective_dummy_flags, effective_dummy_mode, stage_dummy_env
from .models import ProjectStage
from .models_container import ContainerStageConfig

SECRET_MAX_LENGTH = 2000
SMOKE_PASSWORD_MIN_LENGTH = 4  # kürzere Werte lassen sich in Ausgaben nicht sinnvoll schwärzen

PLAIN_FIELDS = (
    "runtime", "ssh_host", "ssh_port", "ssh_user", "ssh_host_key", "image_repository", "platform", "container_name",
    "network", "host_port", "container_port", "health_path", "db_health_path", "env_vars", "db_jdbc_url", "db_user",
    "migrate_command", "smoke_routes", "health_timeout_seconds",
    "db_migration_user", "db_expected_service", "db_schema", "db_required_privileges", "db_tool_image", "db_schema_version",
    "registry_base_url", "registry_username", "publish_localhost_only", "smoke_rollback",
)


def get_config(stage: ProjectStage) -> ContainerStageConfig:
    config, _ = ContainerStageConfig.objects.get_or_create(stage=stage)
    return config


def allowed_host(host: str) -> bool:
    return bool(host) and host.lower() in getattr(settings, "DEPLOY_ALLOWED_HOSTS", [])


def _registry_bases() -> list:
    return [getattr(settings, "REGISTRY_BASE_URL", ""), *getattr(settings, "REGISTRY_ALLOWED_HOSTS", [])]


def allowed_registry(url: str) -> bool:
    """TW-458: Nur freigegebene Registry-Origins (Schema, Host und effektiver Port)."""
    origin = f.registry_origin(url)
    if origin is None:
        return False
    return any(origin == f.registry_origin(base) for base in _registry_bases())


def validate_db_image(value: str) -> str:
    """TW-459: DB-Container erhalten Verbindungsdaten nur mit Digest und freigegebener Registry.

    Image-Referenzen enthalten kein URL-Schema; Host und expliziter Port müssen exakt passen.
    """
    value = f.validate_tool_image(value)
    if not value:
        raise ValueError("DB-Prüf- und Migrationsimage fehlt.")
    registry = value.split("/", 1)[0].lower()
    if not any(f.registry_origin(base) and f.registry_netloc(base) == registry for base in _registry_bases()):
        raise ValueError("Registry für DB-Prüf- und Migrationsimage ist nicht freigegeben (REGISTRY_ALLOWED_HOSTS bzw. REGISTRY_BASE_URL).")
    return value


def registry_base(config: ContainerStageConfig) -> str:
    """Wirksame Registry-Basis der Stage (eigene oder global REGISTRY_BASE_URL)."""
    return f.normalize_registry_url(config.registry_base_url or getattr(settings, "REGISTRY_BASE_URL", ""))


def registry_credentials(config: ContainerStageConfig):
    """(Benutzer, Token) für die Manifest-Abfrage. Globale Zugangsdaten gehen nur an den Origin der globalen Registry,
    nie an eine fremde Stage-Registry; dort gilt ausschließlich das (verschlüsselte) Token der Stage."""
    base = registry_base(config)
    if not allowed_registry(base):
        return "", ""
    if config.registry_token_enc:
        if config.registry_token_target != base:
            return "", ""
        return config.registry_username, secret_box.decrypt_text(config.registry_token_enc)
    if f.registry_origin(base) == f.registry_origin(getattr(settings, "REGISTRY_BASE_URL", "")):
        return None
    return "", ""


def ssh_target(config: ContainerStageConfig) -> list:
    return [config.ssh_host, config.ssh_port, config.ssh_user, config.ssh_host_key]


def credential_targets_missing(stage: ProjectStage, config: ContainerStageConfig) -> list:
    missing = []
    if config.ssh_private_key_enc and config.ssh_credentials_target != ssh_target(config):
        missing.append("ADMIN-Bestätigung des SSH-Ziels")
    if config.registry_token_enc and config.registry_token_target != registry_base(config):
        missing.append("ADMIN-Bestätigung der Registry")
    if config.smoke_password_enc and config.smoke_password_target != stage.target_url:
        missing.append("ADMIN-Bestätigung der Smoke-Ziel-URL")
    return missing


def missing_settings(stage: ProjectStage, config: ContainerStageConfig) -> list:
    """Was für einen Deploy noch fehlt (leer = bereit)."""
    missing = credential_targets_missing(stage, config)
    for label, ok in (
        ("SSH-Host", config.ssh_host), ("SSH-Benutzer", config.ssh_user), ("Hostschlüssel", config.ssh_host_key),
        ("SSH-Schlüssel", config.ssh_private_key_enc), ("Image-Repository", config.image_repository),
        ("Container-Name", config.container_name), ("Health-Pfad", config.health_path),
    ):
        if not ok:
            missing.append(label)
    if config.ssh_host and config.ssh_host_key and not f.host_key_covers(config.ssh_host_key, config.ssh_host, config.ssh_port):
        missing.append("Hostschlüssel für genau diesen Host/Port")
    if config.ssh_host and not allowed_host(config.ssh_host):
        missing.append("SSH-Host in DEPLOY_ALLOWED_HOSTS")
    if config.registry_base_url and not allowed_registry(config.registry_base_url):
        missing.append("Registry-Origin in REGISTRY_ALLOWED_HOSTS")
    if config.db_jdbc_url and not (config.db_user and config.db_password_enc):
        missing.append("DB-Benutzer und DB-Passwort zur JDBC-URL")
    if stage.role == "TEST" and not stage.target_url:
        missing.append("Ziel-URL (für den Pflicht-Smoke-Test)")
    return missing


def db_check_missing(config: ContainerStageConfig) -> str:
    """TW-207: Fehlende Sollwerte für Flyway (blockiert nicht den Start, sondern meldet den Prüfpunkt im Lauf)."""
    from .db_precheck import SettingsMissing, expected_values

    if not config.migrate_command:
        return ""
    try:
        expected_values(config)
    except SettingsMissing as exc:
        return str(exc)
    return ""


def stage_status(stage: ProjectStage) -> Dict[str, Any]:
    config = get_config(stage)
    missing = missing_settings(stage, config)
    data = {field: getattr(config, field) for field in PLAIN_FIELDS}
    data.update(
        stage_id=stage.id, deploy_kind=stage.deploy_kind, role=stage.role, target_url=stage.target_url,
        secrets_key_configured=secret_box.key_configured(),
        private_key_set=bool(config.ssh_private_key_enc), db_password_set=bool(config.db_password_enc),
        db_migration_password_set=bool(config.db_migration_password_enc), db_check_missing=db_check_missing(config),
        db_required_privileges_effective=_effective_privileges(config),
        db_wallet_set=bool(config.db_wallet_enc), registry_token_set=bool(config.registry_token_enc),
        smoke_user=config.smoke_user, smoke_password_set=bool(config.smoke_password_enc),
        registry_effective=registry_base(config), db_wallet_filename=config.db_wallet_filename,
        secret_env_keys=list(config.secret_env_keys or []), secrets_updated_at=config.secrets_updated_at,
        current_image_ref=config.current_image_ref, previous_image_ref=config.previous_image_ref,
        health_status=config.health_status, health_checked_at=config.health_checked_at,
        smoke_routes=list(config.smoke_routes or []) or ["/"],
        dummy_mode=effective_dummy_mode(stage),
        dummy_task_numbers=list(stage.dummy_task_numbers or []),
        dummy_flags=effective_dummy_flags(stage),
        missing=missing, ready=stage.deploy_kind == "container" and not missing,
    )
    return data


def _effective_privileges(config: ContainerStageConfig) -> list:
    from .db_precheck import OWNER_PRIVILEGES, PROXY_PRIVILEGES

    if config.db_required_privileges:
        return list(config.db_required_privileges)
    owner = not config.db_schema or config.db_migration_user.upper() == config.db_schema.upper()
    return list(OWNER_PRIVILEGES if owner else PROXY_PRIVILEGES)


def _validate_runtime(value: str) -> str:
    if value not in ("docker", "podman"):
        raise ValueError("Laufzeit: docker oder podman.")
    return value


def _validate_registry_user(value: str) -> str:
    value = (value or "").strip()
    if len(value) > 255 or any(c.isspace() or c in "\x00:" for c in value):
        raise ValueError("Registry-Benutzer: ohne Leerzeichen und Doppelpunkt (z. B. <namespace>/<benutzer> bei OCIR).")
    return value


@transaction.atomic
def update_config(stage: ProjectStage, values: Dict[str, Any]) -> ContainerStageConfig:
    """Nicht geheime Angaben prüfen und speichern (nur übergebene Felder). Wirft ValueError mit Klartext."""
    config = ContainerStageConfig.objects.select_for_update().get(pk=get_config(stage).pk)
    clean: Dict[str, Any] = {}
    validators = {
        "runtime": _validate_runtime,
        "ssh_host": f.validate_host,
        "ssh_port": lambda v: f.validate_port(v, "SSH-Port"),
        "ssh_user": f.validate_user,
        "ssh_host_key": f.validate_host_key,
        "image_repository": f.validate_repository,
        "platform": f.validate_platform,
        "container_name": lambda v: f.validate_name(v, "Container-Name"),
        "network": lambda v: f.validate_name(v, "Netzwerk"),
        "host_port": lambda v: f.validate_port(v, "Host-Port"),
        "container_port": lambda v: f.validate_port(v, "Container-Port"),
        "health_path": lambda v: f.validate_path(v, "Health-Pfad"),
        "db_health_path": lambda v: f.validate_path(v, "DB-Health-Pfad", allow_empty=True),
        "env_vars": f.validate_env,
        "db_jdbc_url": f.validate_jdbc,
        "db_user": lambda v: f.validate_name(v, "DB-Benutzer"),
        "migrate_command": f.validate_migrate_command,
        "smoke_routes": f.validate_routes,
        "health_timeout_seconds": lambda v: max(10, min(int(v), 900)),
        "db_migration_user": lambda v: f.validate_ora_ident(v, "Migrationsbenutzer"),
        "db_expected_service": f.validate_ora_service,
        "db_schema": lambda v: f.validate_ora_ident(v, "Erwartetes Schema"),
        "db_required_privileges": f.validate_privileges,
        "db_tool_image": lambda v: validate_db_image(v) if (v or "").strip() else "",
        "registry_base_url": f.validate_registry_url,
        "registry_username": _validate_registry_user,
        "publish_localhost_only": bool,
        "smoke_rollback": bool,
    }
    for key, value in values.items():
        if key in validators and value is not None:
            clean[key] = validators[key](value)
    if clean.get("registry_base_url") and not allowed_registry(clean["registry_base_url"]):
        raise ValueError(f"Registry-Origin {clean['registry_base_url']} ist nicht freigegeben "
                         "(REGISTRY_ALLOWED_HOSTS bzw. globale REGISTRY_BASE_URL).")
    if clean.get("container_name") and clean["container_name"].endswith("-prev"):
        raise ValueError("Container-Name darf nicht auf -prev enden (reserviert für den vorherigen Stand).")
    for key, value in clean.items():
        setattr(config, key, value)
    if values.get("confirm_credential_targets"):
        if config.ssh_private_key_enc:
            if not allowed_host(config.ssh_host):
                raise ValueError("SSH-Host ist nicht freigegeben.")
            config.ssh_credentials_target = ssh_target(config)
        if config.registry_token_enc:
            if not allowed_registry(registry_base(config)):
                raise ValueError("Registry-Origin ist nicht freigegeben.")
            config.registry_token_target = registry_base(config)
        if config.smoke_password_enc:
            from apps.cicd.services import validate_deploy_url
            try:
                validate_deploy_url(stage.target_url)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            config.smoke_password_target = stage.target_url
    config.save(update_fields=[*clean, "ssh_credentials_target", "registry_token_target", "smoke_password_target", "updated_at"])
    return config


@transaction.atomic
def store_secrets(
    stage: ProjectStage,
    *,
    private_key: Optional[str] = None,
    db_password: Optional[str] = None,
    migration_password: Optional[str] = None,
    secret_env: Optional[Dict[str, str]] = None,
    wallet_bytes: Optional[bytes] = None,
    wallet_filename: str = "",
    registry_token: Optional[str] = None,
    smoke_user: Optional[str] = None,
    smoke_password: Optional[str] = None,
    smoke_clear: bool = False,
) -> ContainerStageConfig:
    """Speichert übergebene Secrets verschlüsselt; nicht übergebene bleiben. Secret-Env ersetzt Werte je Name."""
    if not secret_box.key_configured():
        raise secret_box.SecretsKeyMissing(secret_box.MISSING_KEY_MESSAGE)
    config = ContainerStageConfig.objects.select_for_update().get(pk=get_config(stage).pk)
    updates: Dict[str, Any] = {}
    if private_key:
        updates["ssh_private_key_enc"] = secret_box.encrypt_text(f.validate_private_key(private_key))
        updates["ssh_credentials_target"] = ssh_target(config)
    if db_password:
        if len(db_password) > SECRET_MAX_LENGTH or any(c in db_password for c in "\r\n\x00"):
            raise ValueError("DB-Passwort ist zu lang oder enthält Zeilenumbrüche.")
        updates["db_password_enc"] = secret_box.encrypt_text(db_password)
    if migration_password:
        if len(migration_password) > SECRET_MAX_LENGTH or any(c in migration_password for c in '"\r\n\x00'):
            raise ValueError('Passwort des Migrationsbenutzers ist zu lang oder enthält " bzw. Zeilenumbrüche.')
        updates["db_migration_password_enc"] = secret_box.encrypt_text(migration_password)
    if secret_env:
        clean = f.validate_env(secret_env, "Secret-Variablen")
        merged = {**_decrypt_env(config), **clean}
        merged = {k: v for k, v in merged.items() if v != ""}
        updates["secret_env_enc"] = secret_box.encrypt_text(json.dumps(merged)) if merged else ""
        updates["secret_env_keys"] = sorted(merged)
    if registry_token:
        if len(registry_token) > SECRET_MAX_LENGTH or any(c in registry_token for c in "\r\n\x00"):
            raise ValueError("Registry-Token ist zu lang oder enthält Zeilenumbrüche.")
        base = registry_base(config)
        updates["registry_token_enc"] = secret_box.encrypt_text(registry_token)
        updates["registry_token_target"] = base if allowed_registry(base) else ""
    if smoke_clear:
        updates.update(smoke_user="", smoke_password_enc="", smoke_password_target="")
    elif smoke_user or smoke_password:
        updates.update(_smoke_updates(config, (smoke_user or "").strip(), smoke_password or ""))
        if smoke_password:
            updates["smoke_password_target"] = stage.target_url
    if wallet_bytes is not None:
        inspect_wallet(wallet_bytes)
        updates["db_wallet_enc"] = secret_box.encrypt_bytes(wallet_bytes)
        updates["db_wallet_filename"] = (wallet_filename or "wallet.zip").replace("/", "_").replace("\\", "_")[:255]
    if not updates:
        raise ValueError("Bitte mindestens ein Secret angeben.")
    for field, value in updates.items():
        setattr(config, field, value)
    config.secrets_updated_at = timezone.now()
    config.save(update_fields=[*updates, "secrets_updated_at", "updated_at"])
    return config


def _smoke_updates(config: ContainerStageConfig, user: str, password: str) -> Dict[str, Any]:
    """TW-278: Smoke-Zugang prüfen; Benutzer und Passwort müssen danach beide vorhanden sein."""
    if len(user) > 128 or any(c in user for c in "\r\n\x00"):
        raise ValueError("Smoke-Benutzer ist ungültig.")
    if password and (not SMOKE_PASSWORD_MIN_LENGTH <= len(password) <= SECRET_MAX_LENGTH or any(c in password for c in "\r\n\x00")):
        raise ValueError(f"Smoke-Passwort: {SMOKE_PASSWORD_MIN_LENGTH} bis {SECRET_MAX_LENGTH} Zeichen ohne Zeilenumbrüche.")
    if not (user or config.smoke_user) or not (password or config.smoke_password_enc):
        raise ValueError("Der Smoke-Zugang braucht Benutzer und Passwort.")
    updates: Dict[str, Any] = {}
    if user:
        updates["smoke_user"] = user
    if password:
        updates["smoke_password_enc"] = secret_box.encrypt_text(password)
    return updates


@transaction.atomic
def clear_secrets(stage: ProjectStage) -> ContainerStageConfig:
    config = ContainerStageConfig.objects.select_for_update().get(pk=get_config(stage).pk)
    config.ssh_private_key_enc = ""
    config.db_password_enc = ""
    config.db_migration_password_enc = ""
    config.secret_env_enc = ""
    config.secret_env_keys = []
    config.db_wallet_enc = ""
    config.db_wallet_filename = ""
    config.registry_token_enc = ""
    config.registry_token_target = ""
    config.ssh_credentials_target = []
    config.smoke_password_target = ""
    config.smoke_user = ""
    config.smoke_password_enc = ""
    config.secrets_updated_at = timezone.now()
    config.save()
    return config


def _decrypt_env(config: ContainerStageConfig) -> Dict[str, str]:
    if not config.secret_env_enc:
        return {}
    data = json.loads(secret_box.decrypt_text(config.secret_env_enc))
    return {str(k): str(v) for k, v in (data or {}).items()}


def private_key(config: ContainerStageConfig) -> str:
    return secret_box.decrypt_text(config.ssh_private_key_enc)


def runtime_env(config: ContainerStageConfig) -> Dict[str, str]:
    """Vollständige Container-Umgebung (entschlüsselt, nur für einen Lauf, nie loggen)."""
    env = dict(config.env_vars or {})
    env.update(_decrypt_env(config))
    if config.db_jdbc_url:
        env["APP_DB_URL"] = config.db_jdbc_url
        env["APP_DB_USER"] = config.db_user
        env["APP_DB_PASSWORD"] = secret_box.decrypt_text(config.db_password_enc) if config.db_password_enc else ""
    if config.db_wallet_enc:
        env["TNS_ADMIN"] = WALLET_MOUNT
    env.update(stage_dummy_env(config.stage))
    return env


def secret_values(config: ContainerStageConfig) -> list:
    """Alle Klartext-Secrets dieses Laufs – zum Schwärzen von Ausgaben."""
    values = list(_decrypt_env(config).values())
    if config.db_password_enc:
        values.append(secret_box.decrypt_text(config.db_password_enc))
    if config.db_migration_password_enc:
        values.append(migration_password(config))
    if config.registry_token_enc:
        values.append(secret_box.decrypt_text(config.registry_token_enc))
    if config.smoke_password_enc:
        values.append(smoke_password(config))
    if config.ssh_private_key_enc:
        values += [ln for ln in private_key(config).splitlines() if len(ln) >= 16 and "-----" not in ln]
    return [v for v in values if v and len(v) >= 4]


def smoke_password(config: ContainerStageConfig) -> str:
    return secret_box.decrypt_text(config.smoke_password_enc) if config.smoke_password_enc else ""


def migration_password(config: ContainerStageConfig) -> str:
    return secret_box.decrypt_text(config.db_migration_password_enc) if config.db_migration_password_enc else ""


def migration_env(config: ContainerStageConfig) -> Dict[str, str]:
    """Umgebung nur für den Flyway-Lauf: Migrationsbenutzer statt Laufzeitbenutzer (nie an den App-Container)."""
    env = dict(config.env_vars or {})
    env.update(
        FLYWAY_URL=config.db_jdbc_url, FLYWAY_USER=config.db_migration_user, FLYWAY_PASSWORD=migration_password(config),
        FLYWAY_DEFAULT_SCHEMA=config.db_schema, FLYWAY_SCHEMAS=config.db_schema,
    )
    if config.db_wallet_enc:
        env["TNS_ADMIN"] = WALLET_MOUNT
    env.update(stage_dummy_env(config.stage))
    return env


def wallet_b64(config: ContainerStageConfig) -> str:
    return base64.b64encode(secret_box.decrypt_bytes(config.db_wallet_enc)).decode("ascii") if config.db_wallet_enc else ""


WALLET_MOUNT = "/opt/tw-wallet"
