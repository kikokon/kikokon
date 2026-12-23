import json
import logging

logger = logging.getLogger("kikokon.api")


class ApiErrorLoggingMiddleware:
    """Protokolliert alle /api/-Antworten ab HTTP 400 samt Fehlerdetail ins RotatingFileHandler-Log."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/api/") and response.status_code >= 400:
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
        return response
