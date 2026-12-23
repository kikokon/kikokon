"""Lokale Zielfreigaben des Workers (systemd-Umgebung, unabhängig vom Backend)."""
import os
import re
from urllib.parse import urlsplit


def _url_parts(url, schemes):
    if re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise ValueError("Ungültige Ziel-URL.")
    parts = urlsplit(url)
    if (parts.scheme not in schemes or not parts.hostname or not url.startswith(parts.scheme + "://")
            or not re.fullmatch(r"[a-zA-Z0-9.:-]+", parts.hostname) or parts.port == 0):
        raise ValueError("Ungültiges Schema oder Host der Ziel-URL.")
    return parts


def _forgejo_host():
    url = os.getenv("FORGEJO_BASE_URL", "").strip()
    return _url_parts(url, ("http", "https", "ssh")).hostname if url else None


def _entries(name):
    return [entry.strip().lower() for entry in os.getenv(name, "").split(",") if entry.strip()]


def git_clone_args(url, target):
    parts = _url_parts(url, ("https", "ssh"))
    if parts.fragment or parts.query or not parts.path or parts.path == "/":
        raise ValueError("Ungültige Git-URL.")
    # Git/SSH dürfen aus dem URL-Benutzernamen keine Optionen ableiten.
    if parts.scheme == "ssh" and parts.username and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", parts.username):
        raise ValueError("Ungültiger SSH-Benutzer in Git-URL.")
    entries = _entries("TW_GIT_ALLOWED_HOSTS")
    if entries:
        allowed = set()
        for entry in entries:
            item = _url_parts(entry, ("https", "ssh"))
            if item.path or item.query or item.fragment or item.username is not None or item.password is not None or item.port is not None:
                raise ValueError("Ungültiger Eintrag in TW_GIT_ALLOWED_HOSTS.")
            allowed.add((item.scheme, item.hostname))
        approved = (parts.scheme, parts.hostname) in allowed
    else:
        approved = parts.hostname == _forgejo_host()
    if not approved:
        raise ValueError("Git-Ziel ist auf dem Worker nicht freigegeben.")
    args = ["-c", "protocol.allow=never", "-c", f"protocol.{parts.scheme}.allow=always",
            "-c", "http.followRedirects=false", "clone", "--", url, str(target)]
    return args, {"GIT_ALLOW_PROTOCOL": parts.scheme}


def smoke_allowed_hosts():
    entries = _entries("TW_SMOKE_ALLOWED_HOSTS")
    if entries:
        if any(not re.fullmatch(r"[a-zA-Z0-9.:-]+", entry) for entry in entries):
            raise ValueError("Ungültiger Eintrag in TW_SMOKE_ALLOWED_HOSTS.")
        return set(entries)
    host = _forgejo_host()
    return {host} if host else set()


def validate_smoke_url(url):
    parts = _url_parts(url, ("http", "https"))
    if parts.username is not None or parts.password is not None or parts.hostname not in smoke_allowed_hosts():
        raise ValueError("Smoke-Test-Ziel ist auf dem Worker nicht freigegeben.")
    return url
