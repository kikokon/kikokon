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


def _check_http_clone(parts):
    """http ist unverschlüsselt: nur der eigene Forgejo, und nur mit Freigabe des Administrators.

    TW_GIT_HTTP_HOSTS (kommagetrennt, je Eintrag host:port) muss Host und Port der Adresse nennen, und beide
    müssen zur lokalen FORGEJO_BASE_URL gehören. Standard: leer, also kein http.
    """
    approved = set()
    for entry in _entries("TW_GIT_HTTP_HOSTS"):
        try:
            item = _url_parts(f"http://{entry}", ("http",))
        except ValueError:
            item = None
        if item is None or item.port is None or item.netloc != entry or item.username is not None or item.path or item.query or item.fragment:
            raise ValueError("Ungültiger Eintrag in TW_GIT_HTTP_HOSTS (erwartet: host:port).")
        approved.add((item.hostname, item.port))
    base = os.getenv("FORGEJO_BASE_URL", "").strip()
    forgejo = _url_parts(base, ("http", "https", "ssh")) if base else None
    target = (parts.hostname, parts.port or 80)
    if (forgejo is None or forgejo.scheme != "http" or target != (forgejo.hostname, forgejo.port or 80)
            or target not in approved):
        raise ValueError("Git über http ist auf dem Worker nur für den eigenen Forgejo und nur mit Freigabe "
                         "in TW_GIT_HTTP_HOSTS erlaubt.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Zugangsdaten gehören nicht in die Git-URL.")
    if not re.fullmatch(r"(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)+/?", parts.path):
        raise ValueError("Ungültiger Pfad in der Git-URL.")


def git_clone_args(url, target):
    parts = _url_parts(url, ("https", "ssh", "http"))
    if parts.password is not None or (parts.username is not None and parts.scheme != "ssh"):
        raise ValueError("Zugangsdaten gehören nicht in die Git-URL.")
    if parts.fragment or parts.query or not parts.path or parts.path == "/":
        raise ValueError("Ungültige Git-URL.")
    # Git/SSH dürfen aus dem URL-Benutzernamen keine Optionen ableiten.
    if parts.scheme == "ssh" and parts.username and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", parts.username):
        raise ValueError("Ungültiger SSH-Benutzer in Git-URL.")
    entries = _entries("TW_GIT_ALLOWED_HOSTS")
    if parts.scheme == "http":
        _check_http_clone(parts)
        approved = True
    elif entries:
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


def smoke_http_hosts():
    """Hosts, die der APEX-Smoke-Test ausnahmsweise über http prüfen darf (z. B. lokales APEX im LAN).

    Liste TW_SMOKE_HTTP_HOSTS (kommagetrennt); jeder Eintrag muss zusätzlich in den Smoke-Freigaben stehen.
    Standard: leer, also nur https.
    """
    entries = _entries("TW_SMOKE_HTTP_HOSTS")
    if any(not re.fullmatch(r"[a-zA-Z0-9.:-]+", entry) for entry in entries):
        raise ValueError("Ungültiger Eintrag in TW_SMOKE_HTTP_HOSTS.")
    return set(entries) & smoke_allowed_hosts()
