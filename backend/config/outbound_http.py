"""HTTP-Aufrufe an konfigurierte Ziele, bei denen Zugangsdaten gesendet werden."""
from collections.abc import Callable
from math import isfinite
from posixpath import normpath
from typing import Any
from urllib.parse import unquote, urlsplit

import requests
from django.conf import settings


class CredentialedRequestError(requests.RequestException):
    """Das Ziel oder eine HTTP-Weiterleitung ist nicht zulässig."""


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


def credentialed_request(
    method: Callable[..., requests.Response],
    url: str,
    *,
    timeout: float | tuple[float, float],
    base_url: str | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Sendet genau einen Aufruf an die konfigurierte Basis (standardmäßig Forgejo)."""
    timeouts = timeout if isinstance(timeout, tuple) else (timeout,)
    if not all(isinstance(value, (int, float)) and isfinite(value) and value > 0 for value in timeouts):
        raise CredentialedRequestError("Ein positiver HTTP-Timeout ist erforderlich.")

    base = (settings.FORGEJO_BASE_URL if base_url is None else base_url).strip().rstrip("/")
    try:
        allowed = urlsplit(base)
        target = urlsplit(url)
        base_path = normpath(unquote(allowed.path or "/"))
        target_path = normpath(unquote(target.path or "/"))
        valid = (
            allowed.scheme in ("http", "https")
            and allowed.hostname
            and allowed.port != 0
            and allowed.username is None
            and not allowed.query
            and not allowed.fragment
            and target.scheme == allowed.scheme
            and target.netloc.lower() == allowed.netloc.lower()
            and target.username is None
            and not target.fragment
            and (base_path == "/" or target_path == base_path or target_path.startswith(base_path + "/"))
            and not any(c.isspace() or c == "\\" for c in allowed.netloc + target.netloc)
            and not any(ord(c) < 32 or ord(c) == 127 for c in url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise CredentialedRequestError("HTTP-Ziel liegt außerhalb der konfigurierten Basis-URL.")

    response = method(url, timeout=timeout, allow_redirects=False, **kwargs)
    if 300 <= response.status_code < 400:
        response.close()
        raise CredentialedRequestError(f"HTTP-Weiterleitung (HTTP {response.status_code}) wurde blockiert.")
    return response


def download_forgejo_text(
    method: Callable[..., requests.Response],
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    headers: dict[str, str],
    params: dict[str, str] | None = None,
) -> str:
    """Liest eine Forgejo-Datei in begrenzten Chunks und schließt die Verbindung auch bei Fehlern."""
    response = credentialed_request(method, url, headers=headers, params=params, timeout=timeout, stream=True)
    try:
        if response.status_code != 200:
            raise requests.HTTPError(f"Repository-Datei nicht lesbar (HTTP {response.status_code}).")
        data = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if len(data) + len(chunk) > max_bytes:
                raise requests.RequestException(f"Die abgerufene Datei überschreitet die Größengrenze von {max_bytes} Bytes.")
            data.extend(chunk)
        try:
            text = data.decode(response.encoding or "utf-8", errors="replace")
        except LookupError:
            text = data.decode("utf-8", errors="replace")
        if len(text.encode("utf-8")) > max_bytes:
            raise requests.RequestException(f"Die abgerufene Datei überschreitet die Größengrenze von {max_bytes} Bytes.")
        return text
    finally:
        response.close()
