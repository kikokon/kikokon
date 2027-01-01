"""Verschlüsselte Ablage von Zugangsdaten in der Datenbank (TW-177, TW-424).

Der Hauptschlüssel hat mindestens 32 Zeichen und liegt damit nicht im Daten-Volume neben der
Datenbank. Fehlt er, wird nichts gespeichert – auch nicht im Klartext.

Quellen:
- Im Profil ``organisation`` (``SECRETS_KEY_FILE_ONLY=True``) wird der Schlüssel **ausschließlich**
  aus einer Datei gelesen (``KIKOKON_SECRETS_KEY_FILE``, z. B. eingebundenes Secret oder
  Vault-Agent). Eine gesetzte Umgebungsvariable ``KIKOKON_SECRETS_KEY`` wird ausdrücklich
  abgelehnt.
- In den Profilen ``entwicklung`` und ``heimserver`` darf der Schlüssel aus
  ``KIKOKON_SECRETS_KEY_FILE`` oder aus ``KIKOKON_SECRETS_KEY`` stammen.
- Für eine unterbrechungsfreie Schlüsselrotation darf die Schlüsseldatei mehrere Zeilen enthalten:
  Zeile 1 ist der aktive Primärschlüssel (Verschlüsselung & erster Entschlüsselungsversuch),
  weitere Zeilen dienen ausschließlich zur Entschlüsselung älterer Einträge während der Rotation.

Bewusst nur Standardbibliothek (keine C-/Rust-Erweiterung im Pi-Image): Verschlüsselung mit
HMAC-SHA256 als Pseudozufallsfunktion im Zählermodus, danach Encrypt-then-MAC mit HMAC-SHA256.
Verschlüsselungs- und MAC-Schlüssel werden getrennt aus dem Hauptschlüssel abgeleitet; jede Nachricht
bekommt eine zufällige 16-Byte-Nonce. Format: ``tw1:`` + Base64url(nonce ‖ geheimtext ‖ tag).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from config.legacy_names import get_env

KEY_ENV = "KIKOKON_SECRETS_KEY"
KEY_FILE_ENV = "KIKOKON_SECRETS_KEY_FILE"
MIN_KEY_LENGTH = 32
PREFIX = "tw1:"
_NONCE = 16
_TAG = 32


class SecretsKeyMissing(RuntimeError):
    """Kein (ausreichend langer) Schlüssel verfügbar."""


class SecretsKeyEnvForbidden(SecretsKeyMissing):
    """Im Profil „organisation“ ist KIKOKON_SECRETS_KEY als Umgebungsvariable verboten."""


class SecretDecryptError(RuntimeError):
    """Geheimtext beschädigt oder mit einem anderen Schlüssel verschlüsselt."""


MISSING_KEY_MESSAGE = (
    f"Zugangsdaten können nicht gespeichert werden: Es ist kein gültiger Schlüssel konfiguriert "
    f"({KEY_FILE_ENV} oder {KEY_ENV}, mindestens {MIN_KEY_LENGTH} Zeichen)."
)
MISSING_KEY_FILE_MESSAGE = (
    f"Zugangsdaten können nicht gespeichert werden: Im Betriebsprofil 'organisation' muss "
    f"{KEY_FILE_ENV} auf eine lesbare Schlüsseldatei (mindestens {MIN_KEY_LENGTH} Zeichen) zeigen."
)
ENV_KEY_FORBIDDEN_MESSAGE = (
    f"Im Betriebsprofil 'organisation' wird die Umgebungsvariable {KEY_ENV} abgelehnt. "
    f"Bitte den Schlüssel ausschließlich über eine Datei ({KEY_FILE_ENV}) bereitstellen."
)
WRONG_KEY_MESSAGE = (
    "Gespeicherte Zugangsdaten lassen sich nicht entschlüsseln (Schlüssel geändert?). "
    "Bitte Passwort und Wallet an der Stage neu hinterlegen."
)


def _file_only_mode() -> bool:
    try:
        from config.profiles import has_capability

        return bool(has_capability("secrets_key_file_only"))
    except Exception:
        return False


def _configured_key_file() -> str:
    env_path = get_env(KEY_FILE_ENV).strip()
    if env_path:
        return env_path
    try:
        from django.conf import settings as django_settings

        return str(getattr(django_settings, KEY_FILE_ENV, "") or "").strip()
    except Exception:
        return ""


def _read_keys_from_file(raw_path: str) -> list[bytes]:
    path = Path(raw_path)
    if not path.is_file():
        raise SecretsKeyMissing(f"Schlüsseldatei {KEY_FILE_ENV} nicht gefunden: {raw_path}")
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SecretsKeyMissing(f"Schlüsseldatei {KEY_FILE_ENV} nicht lesbar: {exc}") from exc

    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines:
        raise SecretsKeyMissing(
            f"Schlüsseldatei {KEY_FILE_ENV} ist leer (mindestens {MIN_KEY_LENGTH} Zeichen erforderlich)."
        )
    keys: list[bytes] = []
    for idx, line in enumerate(lines, start=1):
        if len(line) < MIN_KEY_LENGTH:
            raise SecretsKeyMissing(
                f"Schlüssel in {KEY_FILE_ENV} (Zeile {idx}) ist zu kurz (mindestens {MIN_KEY_LENGTH} Zeichen)."
            )
        keys.append(line.encode("utf-8"))
    return keys


def _load_keys() -> list[bytes]:
    file_only = _file_only_mode()
    env_key = get_env(KEY_ENV).strip()
    key_file = _configured_key_file()

    if file_only:
        if env_key:
            raise SecretsKeyEnvForbidden(ENV_KEY_FORBIDDEN_MESSAGE)
        if not key_file:
            raise SecretsKeyMissing(MISSING_KEY_FILE_MESSAGE)
        return _read_keys_from_file(key_file)

    if key_file:
        return _read_keys_from_file(key_file)

    if len(env_key) < MIN_KEY_LENGTH:
        raise SecretsKeyMissing(MISSING_KEY_MESSAGE)
    return [env_key.encode("utf-8")]


def _master_key() -> bytes:
    return _load_keys()[0]


def key_configured() -> bool:
    try:
        _load_keys()
        return True
    except SecretsKeyMissing:
        return False


def _subkeys_for(master: bytes) -> tuple[bytes, bytes]:
    # Feste Ableitungs-Kennungen des Formats tw1: (TW-491: bewusst NICHT umbenannt, sonst wären
    # gespeicherte Zugangsdaten nicht mehr lesbar; ein neuer Name nur mit neuem Format-Präfix).
    enc = hmac.new(master, b"threadweaver/secret-box/enc/v1", hashlib.sha256).digest()
    mac = hmac.new(master, b"threadweaver/secret-box/mac/v1", hashlib.sha256).digest()
    return enc, mac


def _keystream_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    for block, offset in enumerate(range(0, len(data), 32)):
        pad = hmac.new(enc_key, nonce + block.to_bytes(8, "big"), hashlib.sha256).digest()
        chunk = data[offset:offset + 32]
        out[offset:offset + len(chunk)] = bytes(a ^ b for a, b in zip(chunk, pad))
    return bytes(out)


def encrypt_bytes(data: bytes, *, key: bytes | None = None) -> str:
    enc_key, mac_key = _subkeys_for(_master_key() if key is None else key)
    nonce = secrets.token_bytes(_NONCE)
    body = _keystream_xor(enc_key, nonce, data)
    tag = hmac.new(mac_key, PREFIX.encode() + nonce + body, hashlib.sha256).digest()
    return PREFIX + base64.urlsafe_b64encode(nonce + body + tag).decode("ascii")


def _parse_token(token: str) -> tuple[bytes, bytes, bytes]:
    if not token or not token.startswith(PREFIX):
        raise SecretDecryptError(WRONG_KEY_MESSAGE)
    try:
        raw = base64.urlsafe_b64decode(token[len(PREFIX):].encode("ascii"))
    except Exception as exc:
        raise SecretDecryptError(WRONG_KEY_MESSAGE) from exc
    if len(raw) < _NONCE + _TAG:
        raise SecretDecryptError(WRONG_KEY_MESSAGE)
    return raw[:_NONCE], raw[_NONCE:-_TAG], raw[-_TAG:]


def _decrypt_with_key(master: bytes, nonce: bytes, body: bytes, tag: bytes) -> bytes | None:
    enc_key, mac_key = _subkeys_for(master)
    expected = hmac.new(mac_key, PREFIX.encode() + nonce + body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    return _keystream_xor(enc_key, nonce, body)


def decrypt_bytes(token: str, *, key: bytes | None = None) -> bytes:
    nonce, body, tag = _parse_token(token)
    keys = _load_keys() if key is None else [key]
    for master in keys:
        plain = _decrypt_with_key(master, nonce, body, tag)
        if plain is not None:
            return plain
    raise SecretDecryptError(WRONG_KEY_MESSAGE)


def encrypt_text(text: str) -> str:
    return encrypt_bytes(text.encode("utf-8"))


def decrypt_text(token: str) -> str:
    return decrypt_bytes(token).decode("utf-8")


def needs_reencrypt(token: str) -> bool:
    """True, wenn ``token`` nicht mit dem aktiven Primärschlüssel (Zeile 1), sondern mit einem Altschlüssel entschlüsselt wird."""
    nonce, body, tag = _parse_token(token)
    keys = _load_keys()
    if _decrypt_with_key(keys[0], nonce, body, tag) is not None:
        return False
    for fallback in keys[1:]:
        if _decrypt_with_key(fallback, nonce, body, tag) is not None:
            return True
    raise SecretDecryptError(WRONG_KEY_MESSAGE)


def reencrypt_token(token: str) -> tuple[str, bool]:
    """Verschlüsselt ``token`` bei Bedarf mit dem aktiven Primärschlüssel neu. Liefert ``(neuer_token, geaendert)``."""
    nonce, body, tag = _parse_token(token)
    keys = _load_keys()
    if _decrypt_with_key(keys[0], nonce, body, tag) is not None:
        return token, False
    for fallback in keys[1:]:
        plain = _decrypt_with_key(fallback, nonce, body, tag)
        if plain is not None:
            return encrypt_bytes(plain), True
    raise SecretDecryptError(WRONG_KEY_MESSAGE)
