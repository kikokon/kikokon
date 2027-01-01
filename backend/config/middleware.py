import json
import logging

from django.conf import settings
from django.http import HttpResponseNotFound
from django.utils.cache import patch_cache_control

from apps.doctor import api_errors

logger = logging.getLogger("kikokon.api")


class SecureCookiesMiddleware:
    """Ergänzt Secure für HTTPS, auch bei gemischtem HTTP-/HTTPS-Betrieb."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.is_secure():
            for name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
                if name in response.cookies:
                    response.cookies[name]["secure"] = True
        return response


class AdminSiteMiddleware:
    """Sperrt Djangos /admin im Profil 'organisation': Es fragt nur nach dem Passwort und geht am Anmeldedienst vorbei."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        from config.profiles import has_capability

        if "admin" in request.resolver_match.app_names and has_capability("strict_auth"):
            return HttpResponseNotFound()
        return None


def _mark_own_denial(response):
    """Kennzeichnet eine 403 mit Begründung als Antwort von KIKokon (TW-863).

    Ein Portal davor kann ebenso mit JSON und `detail` ablehnen. Im Inhalt statt in einer Kopfzeile, denn die könnte es entfernen.
    Ausgewertet wird das in frontend/src/utils/blockedRequest.ts.
    """
    if response.status_code != 403 or response.streaming or "json" not in response.get("Content-Type", ""):
        return
    try:
        body = json.loads(response.content)
    except ValueError:
        return
    if isinstance(body, dict):
        response.content = json.dumps({**body, "app": "kikokon"})


class ApiErrorLoggingMiddleware:
    """Schützt personenbezogene API-Antworten vor Caching, protokolliert Fehler und kennzeichnet eigene Absagen."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # Der Endpunkt meldet seinen Grund selbst gedrosselt, weil ihn ein Automat ständig abfragt.
        self_reported = getattr(response, "self_reported", False)
        if request.path.startswith("/api/v1/"):
            if not self_reported and request.path != "/api/v1/health" and not request.path.startswith("/api/v1/health/"):
                api_errors.record(response.status_code)
            if request.method in {"GET", "HEAD"}:
                patch_cache_control(response, private=True, no_store=True)
        if request.path.startswith("/api/") and response.status_code >= 400 and not self_reported:
            detail = ""
            try:
                body = response.content.decode("utf-8", errors="replace").strip()
                if body.startswith("{"):
                    parsed = json.loads(body)
                    detail = str(parsed.get("detail") or parsed.get("message") or body)[:400]
                else:
                    detail = body[:400]
            except Exception:
                detail = ""

            msg = f"{request.method} {request.path} -> HTTP {response.status_code}"
            if detail:
                msg = f"{msg} | {detail}"

            if response.status_code >= 500:
                logger.error(msg)
            else:
                logger.warning(msg)
        if request.path.startswith("/api/"):
            _mark_own_denial(response)
        return response
