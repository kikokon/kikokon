"""Schreibschutz für Ninja-Operationen nach Authentifizierung und vor der Payload-Auswertung."""
from inspect import signature
from urllib.parse import urlsplit

from django.conf import settings
from django.middleware.csrf import CsrfViewMiddleware
from ninja.errors import HttpError
from ninja.params.models import File

from config.write_protection import is_write


class CsrfFailed(Exception):
    pass


def multipart_upload(view):
    """Kennzeichnet Datei-Uploads, die den Request selbst lesen."""
    view.multipart_upload = True
    return view


def get_operation_multipart_policy(view):
    if getattr(view, "multipart_upload", False):
        return "raw"
    if any(isinstance(param.default, File) for param in signature(view).parameters.values()):
        return "file"
    return None


def _origin(request):
    if "Origin" in request.headers:
        return request.headers["Origin"]
    referer = request.headers.get("Referer")
    if referer is None:
        return None
    try:
        parts = urlsplit(referer)
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


def enforce_write_security(request, multipart_policy):
    if not is_write(request):
        return

    media_type = (request.content_type or "").lower()
    if media_type != "application/json":
        upload = media_type == "multipart/form-data" and multipart_policy
        empty_delete = request.method == "DELETE" and not media_type and not request.body
        if not upload and not empty_delete:
            raise HttpError(415, "Erwartet wird application/json oder ein zugelassener Datei-Upload.")

    # Nur die tatsächlich von KIKokonAuth bestätigte Token-Identität befreit von CSRF.
    via = getattr(request, "tw_authenticated", "")
    needs_csrf = via != "token" and (
        via in ("session", "proxy") or settings.SESSION_COOKIE_NAME in request.COOKIES
    )
    origin = _origin(request)
    if origin is not None:
        own = f"{request.scheme}://{request.get_host()}"
        if origin != own and origin not in settings.CSRF_TRUSTED_ORIGINS:
            raise HttpError(403, "Herkunft des Schreibzugriffs nicht erlaubt.")
    elif needs_csrf:
        raise HttpError(403, "Origin oder Referer erforderlich.")

    if needs_csrf:
        # Ninja markiert den gemeinsamen Dispatcher als csrf_exempt. Django prüft hier
        # die einzelne Operation nach der Auswahl des Authentifizierungswegs.
        csrf = CsrfViewMiddleware(lambda req: None)
        if csrf.process_view(request, enforce_write_security, (), {}) is not None:
            raise CsrfFailed
