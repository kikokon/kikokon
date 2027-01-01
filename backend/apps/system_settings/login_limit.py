"""TW-869: Prozessübergreifende Versuche in festen, nicht verlängerbaren Zeitfenstern."""
from ipaddress import IPv6Address, IPv6Network
from secrets import token_urlsafe
from time import time

from django.conf import settings
from django.contrib.auth.models import User
from django.core import signing
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.utils.crypto import salted_hmac

from config.auth import KIKokonAuth
from config.write_protection import _parse_ip
from .models import LoginAttempt, SystemSettings


_DEVICE_COOKIE = "kikokon_device"
_DEVICE_SALT = "kikokon.login.device"
_DEVICE_AGE = 365 * 86400


def remember_device(response, account_id):
    value = signing.dumps([account_id, token_urlsafe(24)], salt=_DEVICE_SALT)
    response.set_cookie(
        _DEVICE_COOKIE, value, max_age=_DEVICE_AGE, httponly=True, samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE, path=settings.SESSION_COOKIE_PATH,
    )


def _device(request, username):
    value = request.COOKIES.get(_DEVICE_COOKIE)
    if not value or username is None:
        return None
    try:
        account_id, device = signing.loads(value, salt=_DEVICE_SALT, max_age=_DEVICE_AGE)
    except signing.BadSignature:
        return None
    # Dieselbe Kontoauswahl wie bei der Passwortprüfung.
    current = User.objects.filter(username__iexact=username.strip()).values_list("pk", flat=True).first()
    return device if current == account_id else None


def _address(request):
    peer = None
    if KIKokonAuth._is_trusted_proxy(request):
        # Nur der vom letzten vertrauten Proxy angehängte Absender zählt.
        peer = _parse_ip(request.headers.get("X-Forwarded-For", "").rsplit(",", 1)[-1])
    if peer is None:
        peer = _parse_ip(request.META.get("REMOTE_ADDR", ""))
    if isinstance(peer, IPv6Address):
        return str(IPv6Network((peer, 64), strict=False))
    return str(peer)


def reserve(request, username=None):
    """Vor der teuren Prüfung reservieren, bei Erfolg wieder freigeben."""
    limits = SystemSettings.objects.filter(pk=1).values_list(
        "login_address_limit", "login_pair_limit", "login_window_seconds",
    ).first()
    address_limit, pair_limit, seconds = limits or (30, 5, 15)
    now = int(time())
    expires = now - now % seconds + seconds
    scope = "setup" if username is None else "login"
    prefix = f"{scope}:{expires}:"

    def key(suffix):
        return salted_hmac("login-limit", prefix + suffix, algorithm="sha256").hexdigest()

    device = _device(request, username)
    if device:
        bounds = {key("device/" + device): pair_limit}
    else:
        address = _address(request)
        bounds = {
            key(address + "/address"): address_limit,
            key(address + "/pair/" + (username or "").strip().casefold()): pair_limit,
        }
    keys = tuple(bounds)
    counters = LoginAttempt.objects.filter(pk__in=keys)
    # Bei einer Flut oberhalb der Grenze ohne Schreibsperre antworten.
    if any(count >= bounds[k] for k, count in counters.values_list("pk", "count")):
        return _blocked(expires - now)

    with transaction.atomic():
        LoginAttempt.objects.bulk_create(
            [LoginAttempt(key=k, expires=expires) for k in keys], ignore_conflicts=True,
        )
        for k, limit in bounds.items():
            if not counters.filter(pk=k, count__lt=limit).update(count=F("count") + 1):
                transaction.set_rollback(True)
                return _blocked(expires - now)
        old = list(LoginAttempt.objects.filter(expires__lte=now).values_list("pk", flat=True)[:20])
        LoginAttempt.objects.filter(pk__in=old).delete()
    return keys


def release(keys):
    LoginAttempt.objects.filter(pk__in=keys, count__gt=0).update(count=F("count") - 1)


def _blocked(seconds):
    unit = "Sekunde" if seconds == 1 else "Sekunden"
    return JsonResponse(
        {"detail": f"Zu viele Versuche. Bitte in {seconds} {unit} erneut versuchen."},
        status=429, headers={"Retry-After": str(seconds)},
    )
