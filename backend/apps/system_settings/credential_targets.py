"""Freigaben für veränderbare Ziele mit Backend-Zugangsdaten."""
from urllib.parse import urlsplit

from django.conf import settings

from .models import _setting_or_env


def worker_url(host: str) -> str:
    if not host or any(c in host for c in "/\\@?#") or any(c.isspace() for c in host):
        return ""
    return f"http://{host}:{_setting_or_env('WORKER_PORT', '8099')}"


def valid_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        return bool(
            parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
            and parts.username is None and not parts.query and not parts.fragment
            and not any(c.isspace() or c == "\\" for c in value)
        )
    except ValueError:
        return False


def default_target(field: str) -> str:
    if field == "worker_host":
        return worker_url(_setting_or_env("WORKER_HOST"))
    return _setting_or_env("LITELLM_BASE_URL", "http://litellm:4000/v1").rstrip("/")


def target_for(field: str, value: str) -> str:
    if not value:
        return default_target(field)
    return worker_url(value) if field == "worker_host" else value.rstrip("/")


def allowed_target(field: str, url: str) -> bool:
    setting = "WORKER_ALLOWED_URLS" if field == "worker_host" else "LITELLM_ALLOWED_URLS"
    allowed = {default_target(field)} | {value.rstrip("/") for value in getattr(settings, setting, [])}
    return valid_url(url) and url in allowed


def approved_target(field: str, url: str, approvals: dict) -> bool:
    return allowed_target(field, url) and (
        url == default_target(field) or approvals.get(field) == url
    )
