"""APEX-Stages: Zugangsdaten verschlüsselt ablegen und Bereitschaft melden (TW-177).

Die Zugangsdaten (DB-Passwort, Wallet-ZIP, Wallet-Passwort) liegen nur verschlüsselt an der Stage
(siehe `secret_box`). Nach außen gibt es ausschließlich „gesetzt ja/nein“.
"""
import base64
from typing import Any, Dict, Optional

from django.utils import timezone

from . import secret_box
from .apex_fields import inspect_wallet, is_ezconnect, preferred_alias
from .models import ProjectStage

PASSWORD_MAX_LENGTH = 256


def missing_settings(stage: ProjectStage) -> list:
    """Was für einen APEX-Deploy an der Stage noch fehlt (leer = bereit)."""
    missing = []
    if not stage.apex_tns_alias:
        missing.append("TNS-Alias")
    if not stage.apex_db_user:
        missing.append("DB-Benutzer")
    if not stage.apex_app_id:
        missing.append("App-ID")
    if not stage.apex_password_enc:
        missing.append("DB-Passwort")
    if not stage.apex_wallet_enc and not uses_ezconnect(stage):
        missing.append("Wallet")
    return missing


def uses_ezconnect(stage: ProjectStage) -> bool:
    """Verbindung ohne Wallet (host:port/service statt TNS-Alias), z. B. lokale Oracle Free auf dem Worker."""
    return is_ezconnect(stage.apex_tns_alias)


def stage_status(stage: ProjectStage) -> Dict[str, Any]:
    missing = missing_settings(stage)
    return {
        "stage_id": stage.id,
        "deploy_kind": stage.deploy_kind,
        "secrets_key_configured": secret_box.key_configured(),
        "password_set": bool(stage.apex_password_enc),
        "wallet_set": bool(stage.apex_wallet_enc),
        "wallet_password_set": bool(stage.apex_wallet_password_enc),
        "wallet_filename": stage.apex_wallet_filename,
        "wallet_aliases": list(stage.apex_wallet_aliases or []),
        "without_wallet": uses_ezconnect(stage),
        "credentials_updated_at": stage.apex_credentials_updated_at,
        "test_user": stage.apex_test_user,
        "test_password_set": bool(stage.apex_test_password_enc),
        "smoke_ready": bool(stage.apex_test_user and stage.apex_test_password_enc and stage.target_url),
        "missing": missing,
        "ready": stage.deploy_kind == "apex" and not missing,
    }


def store_credentials(
    stage: ProjectStage,
    *,
    db_password: Optional[str] = None,
    wallet_bytes: Optional[bytes] = None,
    wallet_filename: str = "",
    wallet_password: Optional[str] = None,
    test_user: Optional[str] = None,
    test_password: Optional[str] = None,
) -> ProjectStage:
    """Speichert die übergebenen Teile verschlüsselt; nicht übergebene bleiben unverändert.

    Wirft `secret_box.SecretsKeyMissing` (kein Schlüssel) oder `ValueError` (ungültige Eingabe).
    Es wird nichts geschrieben, bevor alle Teile geprüft und verschlüsselt sind.
    """
    if not secret_box.key_configured():
        raise secret_box.SecretsKeyMissing(secret_box.MISSING_KEY_MESSAGE)
    updates: Dict[str, Any] = {}
    for label, value in (("DB-Passwort", db_password), ("Wallet-Passwort", wallet_password), ("Test-Passwort", test_password)):
        if value is not None and len(value) > PASSWORD_MAX_LENGTH:
            raise ValueError(f"{label} ist zu lang.")
    if db_password:
        updates["apex_password_enc"] = secret_box.encrypt_text(db_password)
    if wallet_password:
        updates["apex_wallet_password_enc"] = secret_box.encrypt_text(wallet_password)
    if test_user is not None and test_user.strip():
        value = test_user.strip()
        if len(value) > 128 or any(c in value for c in "\r\n\x00"):
            raise ValueError("Testbenutzer ist ungültig.")
        updates["apex_test_user"] = value
    if test_password:
        updates["apex_test_password_enc"] = secret_box.encrypt_text(test_password)
    if wallet_bytes is not None:
        aliases = inspect_wallet(wallet_bytes)
        updates["apex_wallet_enc"] = secret_box.encrypt_bytes(wallet_bytes)
        updates["apex_wallet_filename"] = (wallet_filename or "wallet.zip").replace("/", "_").replace("\\", "_")[:255]
        updates["apex_wallet_aliases"] = aliases
        if not stage.apex_tns_alias or (stage.apex_tns_alias.lower() not in aliases and not uses_ezconnect(stage)):
            updates["apex_tns_alias"] = preferred_alias(aliases)
    if not updates:
        raise ValueError("Bitte Passwort und/oder Wallet angeben.")
    for field, value in updates.items():
        setattr(stage, field, value)
    stage.apex_credentials_updated_at = timezone.now()
    stage.save(update_fields=[*updates.keys(), "apex_credentials_updated_at", "updated_at"])
    return stage


def clear_credentials(stage: ProjectStage) -> ProjectStage:
    stage.apex_password_enc = ""
    stage.apex_wallet_enc = ""
    stage.apex_wallet_password_enc = ""
    stage.apex_wallet_filename = ""
    stage.apex_wallet_aliases = []
    stage.apex_test_user = ""
    stage.apex_test_password_enc = ""
    stage.apex_credentials_updated_at = timezone.now()
    stage.save(update_fields=[
        "apex_password_enc", "apex_wallet_enc", "apex_wallet_password_enc", "apex_wallet_filename",
        "apex_wallet_aliases", "apex_test_user", "apex_test_password_enc", "apex_credentials_updated_at", "updated_at",
    ])
    return stage


def connection_payload(stage: ProjectStage) -> Dict[str, Any]:
    """Entschlüsselte Zugangsdaten für genau einen Worker-Auftrag (nie loggen, nie speichern).

    Wirft `ValueError` mit Klartext, wenn etwas fehlt, oder `secret_box.SecretDecryptError`.
    """
    missing = [m for m in missing_settings(stage) if m != "App-ID"]
    if missing:
        raise ValueError("Für die Verbindung fehlt an der Stage noch: " + ", ".join(missing) + ".")
    payload = {
        "tns_alias": stage.apex_tns_alias,
        "db_user": stage.apex_db_user,
        "db_password": secret_box.decrypt_text(stage.apex_password_enc),
    }
    if uses_ezconnect(stage):
        return payload  # ohne Wallet: der Worker verbindet sich direkt per host:port/service
    payload["wallet_zip_b64"] = base64.b64encode(secret_box.decrypt_bytes(stage.apex_wallet_enc)).decode("ascii")
    payload["wallet_password"] = secret_box.decrypt_text(stage.apex_wallet_password_enc) if stage.apex_wallet_password_enc else ""
    return payload
