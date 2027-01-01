"""Gemeinsame Inhaltsprüfung für Bild- und Dokument-Uploads."""
import io
import struct
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Set

MAX_IMAGE_PIXELS = 20_000_000  # Auch 4096 x 4096 große Entwurfsbilder sind zulässig.
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_COMPRESSION_RATIO = 100

IMAGE_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}
IMAGE_EXTENSIONS = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/webp": ".webp", "image/svg+xml": ".svg",
}
IMAGE_TYPES = frozenset(IMAGE_EXTENSIONS)
PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class UploadValidationError(ValueError):
    """Ungültiger Dateiinhalt oder überschrittenes Entpacklimit."""


class _SvgRootTarget:
    """Prüft XML vollständig, ohne den SVG-Elementbaum zu speichern."""

    def __init__(self):
        self.root_tag = None

    def start(self, tag, attrib):
        if self.root_tag is None:
            self.root_tag = tag

    def close(self):
        return self.root_tag

    def doctype(self, name, pubid, system):
        raise UploadValidationError("SVG-Dateien mit DTD sind nicht zulässig.")


def _validate_svg(raw: bytes) -> bool:
    try:
        root_tag = ET.fromstring(raw, parser=ET.XMLParser(target=_SvgRootTarget()))
    except UploadValidationError:
        raise
    except (ET.ParseError, ValueError, LookupError):
        return False
    return root_tag == "{http://www.w3.org/2000/svg}svg"


def _check_pixels(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise UploadValidationError("Das Bild hat ungültige Abmessungen.")
    if width * height > MAX_IMAGE_PIXELS:
        raise UploadValidationError(f"Bild überschreitet die Grenze von {MAX_IMAGE_PIXELS:,} Pixeln.")


def _validate_raster(raw: bytes, allowed_types: Set[str]) -> str:
    # PNG-Abmessungen stehen direkt im IHDR, noch vor eventuell komprimierten Metadaten.
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and raw[12:16] == b"IHDR" and len(raw) >= 24:
        mime = "image/png"
        _check_pixels(*struct.unpack_from(">II", raw, 16))
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise UploadValidationError("Die Datei ist kein gültiges Bild im unterstützten Format.")
    if mime not in allowed_types:
        raise UploadValidationError("Das Bildformat ist für diesen Upload nicht zulässig.")

    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(raw), formats=[IMAGE_FORMATS[mime]]) as image:
            _check_pixels(image.width, image.height)
            image.verify()
            return mime
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise UploadValidationError(f"Bild überschreitet die Grenze von {MAX_IMAGE_PIXELS:,} Pixeln.") from exc
    except UploadValidationError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, struct.error, IndexError, OverflowError) as exc:
        raise UploadValidationError("Die Datei ist kein gültiges Bild im unterstützten Format.") from exc


def _validate_docx(raw: bytes) -> None:
    if not raw.startswith(b"PK\x03\x04"):
        raise UploadValidationError("Die Datei ist kein gültiges DOCX-ZIP.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if sum(entry.file_size for entry in entries) > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise UploadValidationError("DOCX überschreitet entpackt die Grenze von 50 MiB.")
            for entry in entries:
                if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise UploadValidationError("DOCX verwendet ein nicht unterstütztes ZIP-Kompressionsverfahren.")
                if entry.file_size > MAX_DOCX_COMPRESSION_RATIO * max(1, entry.compress_size):
                    raise UploadValidationError("DOCX enthält einen Eintrag mit zu hohem Kompressionsverhältnis (max. 100:1).")
            if "word/document.xml" not in archive.namelist():
                raise UploadValidationError("DOCX enthält kein word/document.xml.")
    except zipfile.BadZipFile as exc:
        raise UploadValidationError("Die Datei ist kein gültiges DOCX-ZIP.") from exc


def validate_upload(raw: bytes, allowed_types: Set[str]) -> str:
    """Prüft Signatur und Entpackgrenzen, liefert den erkannten MIME-Typ."""
    if allowed_types == {PDF_TYPE}:
        if not raw.startswith(b"%PDF-"):
            raise UploadValidationError("Die Datei ist kein gültiges PDF.")
        return PDF_TYPE
    if allowed_types == {DOCX_TYPE}:
        _validate_docx(raw)
        return DOCX_TYPE
    if "image/svg+xml" in allowed_types and _validate_svg(raw):
        return "image/svg+xml"
    return _validate_raster(raw, allowed_types)
