"""TW-876: „lan“ in DJANGO_ALLOWED_HOSTS erlaubt Adressen, die keine fremde Website im Browser vortäuschen kann."""
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http.request import split_domain_port, validate_host

LAN = "lan"
# Nicht öffentlich vergebene Endungen. Ein Name wie pi.fritz.box gehört nicht dazu, .box ist öffentlich.
_LAN_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa")


def split_lan(hosts: list[str], trusted_origins: list[str]) -> tuple[list[str], list[str] | None]:
    """Werte für ALLOWED_HOSTS und LAN_HOSTS. Ohne „lan“ bleibt alles wie konfiguriert.

    Mit „lan“ prüft LanHostMiddleware. Die Adressen aus CSRF_TRUSTED_ORIGINS gelten dann mit, denn dort steht schon die Adresse
    eines HTTPS-Proxys.
    """
    if LAN not in (host.lower() for host in hosts):
        return hosts, None
    origins = [(urlsplit(origin).hostname or "").removeprefix("*") for origin in trusted_origins]
    # Auch der Name aus der Anfrage kommt ohne Punkt am Ende an.
    return ["*"], [host.removesuffix(".") for host in hosts + origins if host and host.lower() != LAN]


def _is_lan(domain: str) -> bool:
    if domain.endswith(_LAN_SUFFIXES) or "." not in domain and ":" not in domain:
        return True
    try:
        ip_address(domain.strip("[]"))
    except ValueError:
        return False
    return True


class LanHostMiddleware:
    """Lehnt mit „lan“ fremde Rechnernamen ab, wie Django es mit ALLOWED_HOSTS täte."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        hosts = settings.LAN_HOSTS
        if hosts is not None:
            domain, _ = split_domain_port(request.get_host())
            if not _is_lan(domain) and not validate_host(domain, hosts):
                raise DisallowedHost(f"Rechnername {domain!r} ist nicht erlaubt. Bei Bedarf in DJANGO_ALLOWED_HOSTS eintragen.")
        return self.get_response(request)
