"""Validierung der Daten aus dem Feedback-Knopf einer Vorschau."""
import json
from base64 import b64decode
from typing import Annotated

from ninja import Schema
from ninja.errors import HttpError
from pydantic import Field

from config.upload_validation import UploadValidationError, validate_upload

from .models_preview import PreviewFeedback

MAX_BODY = 16 * 1024
MAX_SCREENSHOT = 512 * 1024
MAX_SCREENSHOT_ENCODED = 4 * ((MAX_SCREENSHOT + 2) // 3)
MAX_MESSAGE = 4000

StoryKey = Annotated[str, Field(pattern=r"^TW-[1-9][0-9]{0,9}$")]
Dimension = Annotated[int, Field(strict=True, gt=0, le=65535)]
Coordinate = Annotated[int, Field(strict=True, ge=0, le=65535)]


class Viewport(Schema):
    width: Dimension
    height: Dimension


class Area(Viewport):
    x: Coordinate
    y: Coordinate


class FeedbackContext(Schema):
    page: str | None = Field(default=None, max_length=2048, pattern=r"^/([^/]|$)")
    target: str | None = Field(default=None, max_length=1024)
    markers: list[StoryKey] | None = Field(default=None, max_length=128)
    viewport: Viewport | None = None
    area: Area | None = None
    story: StoryKey | None = None


def _decode_screenshot(encoded):
    if encoded is None:
        return None
    if not isinstance(encoded, str):
        raise HttpError(422, "Der Screenshot muss als Base64 gesendet werden.")
    if len(encoded) > MAX_SCREENSHOT_ENCODED:
        raise HttpError(413, "Der Screenshot darf höchstens 512 KiB groß sein.")
    try:
        image = b64decode(encoded, validate=True)
    except ValueError as exc:
        raise HttpError(422, "Der Screenshot ist ungültig.") from exc
    if len(image) > MAX_SCREENSHOT:
        raise HttpError(413, "Der Screenshot darf höchstens 512 KiB groß sein.")
    is_png = image.startswith(b"\x89PNG\r\n\x1a\n") and image.endswith(b"IEND\xaeB\x60\x82")
    is_jpeg = image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9")
    if not (is_png or is_jpeg):
        raise HttpError(422, "Der Screenshot muss ein PNG oder JPEG sein.")
    try:
        validate_upload(image, {"image/png", "image/jpeg"})
    except UploadValidationError as exc:
        raise HttpError(422, str(exc)) from exc
    return image


def read_feedback(request, stories):
    if request.content_type != "application/json":
        raise HttpError(415, "Feedback muss als JSON gesendet werden.")
    limit = MAX_BODY + MAX_SCREENSHOT_ENCODED
    body = request.read(limit + 1)
    if len(body) > limit:
        raise HttpError(413, "Die Feedback-Anfrage ist zu groß.")
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        raise HttpError(422, "Feedback muss ein JSON-Objekt sein.")
    encoded = payload.pop("screenshot", None)
    encoded_size = len(encoded) if isinstance(encoded, str) else 0
    if len(body) - encoded_size > MAX_BODY:
        raise HttpError(413, "Die Feedback-Anfrage ist zu groß.")

    kind = payload.pop("kind", PreviewFeedback.Kind.NOTE)
    if kind not in PreviewFeedback.Kind.values:
        raise HttpError(422, "Unbekannte Feedback-Art.")
    recommendation = kind == PreviewFeedback.Kind.RECOMMENDATION
    message = payload.pop("message", "Passt so" if recommendation else None)
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= MAX_MESSAGE:
        raise HttpError(422, "Feedback muss zwischen 1 und 4000 Zeichen enthalten.")
    message = message.strip()
    try:
        context = FeedbackContext.model_validate(payload)
        for value in (message, context.page or "", context.target or ""):
            value.encode("utf-8")
            if "\x00" in value:
                raise ValueError("Nullzeichen")
    except ValueError as exc:
        raise HttpError(422, "Feedback enthält ungültige Zeichen oder Angaben.") from exc

    area, viewport = context.area, context.viewport
    if area and (not viewport or area.x + area.width > viewport.width or area.y + area.height > viewport.height):
        raise HttpError(422, "Der markierte Bereich liegt außerhalb des Fensters.")
    if recommendation:
        if not context.story or not stories.filter(task_number=int(context.story[3:])).exists():
            raise HttpError(422, "Die Story gehört nicht zu dieser Vorschau.")
    elif context.story:
        raise HttpError(422, "Die Story-Angabe ist für Empfehlungen vorgesehen.")
    return {
        "message": message,
        "kind": kind,
        "context": context.model_dump(exclude_none=True),
        "screenshot": _decode_screenshot(encoded),
    }
