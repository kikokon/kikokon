"""TW-313 (D1): Entwurfsbilder aus dem Design Guide (Token-HTML, Headless-PNG, E-Paper-Graustufen, Feedback-Pins)."""
from __future__ import annotations

import base64
import binascii
import html as html_lib
import json
import re
import struct
import zlib
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from django.db import models, transaction
from django.utils import timezone

from config.upload_validation import UploadValidationError, validate_upload

from apps.ai_assistant import maintenance
from apps.ai_assistant.worker_service import WorkerService
from apps.ai_assistant.models import AgentExecutionRun
from apps.ai_assistant.models_mockup import DesignMockup, DesignMockupPin
from apps.collaboration.models import Comment
from apps.projects.models_applications import DesignGuide, task_application
from apps.tasks.overlap import AnalysisProfileError, resolve_analysis_profile

GENERATE_TIMEOUT_SEC = 240
QUEUE_GRACE = timedelta(minutes=60)
MAX_HTML_BYTES = 512 * 1024
MAX_PNG_BYTES = 6 * 1024 * 1024
MAX_TOKENS_PROMPT_CHARS = 4000

_TOKEN_REF_RE = re.compile(r"\{([A-Za-z0-9_.-]+)\}")
_IGNORED_TOKEN_KEYS = {"$type", "$description", "$extensions", "type", "description"}
_HTML_FENCE_RE = re.compile(r"```(?:html|htm)?[ \t]*\r?\n(.*?)\r?\n```", re.DOTALL | re.IGNORECASE)
_STYLE_TAG_MARKER = 'id="tw-design-tokens"'
_PNG_SIG = b"\x89PNG\r\n\x1a\n"

TARGET_KIND_LABELS = {
    DesignMockup.TargetKind.EPAPER: "E-Paper (Graustufen)",
    DesignMockup.TargetKind.DISPLAY: "Geräte-Display (ESP32 / TFT)",
    DesignMockup.TargetKind.NATIVE_APP: "Native App (ohne Web)",
    DesignMockup.TargetKind.PDF: "PDF-Dokument",
    DesignMockup.TargetKind.EMAIL: "E-Mail-Vorlage",
}


class DesignMockupError(ValueError):
    """Fachlicher oder technischer Fehler bei Entwurfsbildern."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _to_kebab(segment: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", segment.strip())
    return re.sub(r"[^a-zA-Z0-9-]+", "-", s1).strip("-").lower()


def _sanitize_css_value(raw: Any) -> str:
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, (int, float)):
        return str(raw)
    if isinstance(raw, list):
        return ", ".join(_sanitize_css_value(item) for item in raw if item is not None)
    if isinstance(raw, dict):
        if "fontFamily" in raw:
            return _sanitize_css_value(raw["fontFamily"])
        return ""
    text = str(raw or "").strip()
    return re.sub(r"[;{}</>]+", "", text)[:240]


def _flatten_token_map(node: Any, prefix: Tuple[str, ...], out: Dict[Tuple[str, ...], Any]) -> None:
    if not isinstance(node, dict):
        if prefix and node is not None:
            out[prefix] = node
        return
    if "$value" in node:
        out[prefix] = node["$value"]
        return
    if "value" in node and not isinstance(node["value"], dict):
        out[prefix] = node["value"]
        return
    for key, val in node.items():
        if key in _IGNORED_TOKEN_KEYS or str(key).startswith("$"):
            continue
        _flatten_token_map(val, (*prefix, str(key)), out)


def _resolve_token_value(
    key: Tuple[str, ...],
    raw_map: Dict[Tuple[str, ...], Any],
    dot_lookup: Dict[str, Tuple[str, ...]],
    seen: set[Tuple[str, ...]],
) -> str:
    if key in seen:
        return ""
    seen.add(key)
    raw = raw_map.get(key)
    if isinstance(raw, str) and "{" in raw:
        def repl(match: re.Match[str]) -> str:
            ref = match.group(1)
            target_key = dot_lookup.get(ref.lower())
            if target_key is None:
                return match.group(0)
            resolved = _resolve_token_value(target_key, raw_map, dot_lookup, set(seen))
            return resolved or match.group(0)

        return _sanitize_css_value(_TOKEN_REF_RE.sub(repl, raw))
    return _sanitize_css_value(raw)


def extract_css_tokens(tokens_json: Any) -> List[Tuple[str, str]]:
    """Extrahiert Design-Tokens (Penpot/W3C oder verschachtelte Dicts) als CSS-Variablen-Paare."""
    if not isinstance(tokens_json, dict) or not tokens_json:
        return []
    raw_map: Dict[Tuple[str, ...], Any] = {}
    _flatten_token_map(tokens_json, (), raw_map)
    dot_lookup = {".".join(k).lower(): k for k in raw_map}
    entries: List[Tuple[str, str]] = []
    seen_vars: set[str] = set()
    for path in raw_map:
        var_name = "--" + "-".join(part for part in (_to_kebab(p) for p in path) if part)
        if var_name == "--" or var_name in seen_vars:
            continue
        value = _resolve_token_value(path, raw_map, dot_lookup, set())
        if not value:
            continue
        seen_vars.add(var_name)
        entries.append((var_name, value))
    return entries


def build_token_css(guide: Optional[DesignGuide]) -> str:
    """Baut den `:root { ... }`-CSS-Block aus dem Token-Export eines Design Guides."""
    if guide is None:
        return ""
    tokens = extract_css_tokens(getattr(guide, "tokens_json", None))
    if not tokens:
        return ""
    ver = f" v{guide.tokens_version}" if guide.tokens_version else ""
    lines = [f"/* Design Guide: {guide.name}{ver} */", ":root {"]
    for name, value in tokens:
        lines.append(f"  {name}: {value};")
    lines.append("}")
    return "\n".join(lines)


def enrich_html_with_tokens(
    html_source: str,
    guide: Optional[DesignGuide],
    *,
    width: int,
    height: int,
    grayscale: bool,
    title: str = "",
) -> str:
    """Ergänzt HTML-Entwürfe um die CSS-Tokens des Design Guides, Zielgröße und ggf. E-Paper-Graustufen."""
    source = (html_source or "").strip()
    if not source:
        raise DesignMockupError("HTML-Quelltext für das Rendering darf nicht leer sein.", status_code=422)
    if len(source.encode("utf-8")) > MAX_HTML_BYTES:
        raise DesignMockupError("HTML-Quelltext überschreitet das Limit von 512 KiB.", status_code=413)

    token_css = build_token_css(guide)
    base_rules = [
        "* { box-sizing: border-box; }",
        f"html, body {{ margin: 0; padding: 0; width: {int(width)}px; min-height: {int(height)}px; overflow: hidden; }}",
    ]
    if grayscale:
        base_rules.append(
            "html, body { filter: grayscale(100%) !important; -webkit-filter: grayscale(100%) !important; }"
        )
    style_block = f'<style {_STYLE_TAG_MARKER}>\n' + "\n".join(p for p in (token_css, "\n".join(base_rules)) if p) + "\n</style>"

    # Idempotent: falls bereits injiziert, bestehenden Block ersetzen
    existing_re = re.compile(r'<style\s+id="tw-design-tokens"[^>]*>.*?</style>', re.DOTALL | re.IGNORECASE)
    if existing_re.search(source):
        return existing_re.sub(style_block, source, count=1)

    if re.search(r"<html\b", source, re.IGNORECASE):
        if re.search(r"</head>", source, re.IGNORECASE):
            return re.sub(r"</head>", f"{style_block}\n</head>", source, count=1, flags=re.IGNORECASE)
        if re.search(r"<body\b", source, re.IGNORECASE):
            return re.sub(r"<body\b", f"<head>{style_block}</head>\n<body", source, count=1, flags=re.IGNORECASE)
        return f"{style_block}\n{source}"

    safe_title = html_lib.escape(title or "Entwurfsbild")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="de">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        f"  <title>{safe_title}</title>\n"
        f"  {style_block}\n"
        "</head>\n"
        f"<body>\n{source}\n</body>\n"
        "</html>"
    )


def png_info(raw_png: bytes) -> Dict[str, int]:
    """Liest Breite, Höhe, Farbmodell und Bittiefe aus dem IHDR-Chunk eines PNGs."""
    if not isinstance(raw_png, (bytes, bytearray)):
        raise DesignMockupError("Die Bilddatei ist kein gültiges PNG.", status_code=422)
    if len(raw_png) > MAX_PNG_BYTES:
        raise DesignMockupError("Die PNG-Datei überschreitet 6 MiB.", status_code=413)
    try:
        validate_upload(raw_png, {"image/png"})
    except UploadValidationError as exc:
        raise DesignMockupError(str(exc), status_code=422) from exc
    tag = raw_png[12:16]
    if tag != b"IHDR":
        raise DesignMockupError("Ungültiger PNG-Header (IHDR fehlt).", status_code=422)
    width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", raw_png[16:29])
    return {"width": width, "height": height, "bit_depth": bit_depth, "color_type": color_type}


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def png_to_grayscale(png_bytes: bytes) -> bytes:
    """Konvertiert 8-Bit-PNG in echtes 8-Bit-Graustufen-PNG (color_type=0) für E-Paper."""
    info = png_info(png_bytes)
    if info["color_type"] == 0:
        return bytes(png_bytes)
    if info["bit_depth"] != 8:
        return bytes(png_bytes)

    pos = 8
    width = info["width"]
    height = info["height"]
    color_type = info["color_type"]
    palette: List[Tuple[int, int, int]] = []
    idat_parts: List[bytes] = []
    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        tag = png_bytes[pos + 4 : pos + 8]
        chunk_data = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR" and len(chunk_data) >= 13:
            if chunk_data[10] != 0 or chunk_data[11] != 0 or chunk_data[12] != 0:
                return bytes(png_bytes)
        elif tag == b"PLTE":
            palette = [(chunk_data[i], chunk_data[i + 1], chunk_data[i + 2]) for i in range(0, len(chunk_data) - 2, 3)]
        elif tag == b"IDAT":
            idat_parts.append(chunk_data)
        elif tag == b"IEND":
            break

    bpp = {2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if bpp is None or not idat_parts:
        return bytes(png_bytes)

    stride = width * bpp
    expected_size = height * (1 + stride)
    decompressor = zlib.decompressobj()
    try:
        raw = decompressor.decompress(b"".join(idat_parts), expected_size + 1)
    except zlib.error as exc:
        raise DesignMockupError("Ungültige komprimierte PNG-Bilddaten.", status_code=422) from exc
    if len(raw) != expected_size or not decompressor.eof:
        raise DesignMockupError("PNG-Bilddaten überschreiten die erwartete Größe oder sind unvollständig.", status_code=422)

    prev_row = bytearray(stride)
    gray_rows = bytearray()
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride
        for i in range(stride):
            a = row[i - bpp] if i >= bpp else 0
            b = prev_row[i]
            c = prev_row[i - bpp] if i >= bpp else 0
            if ftype == 1:
                row[i] = (row[i] + a) & 0xFF
            elif ftype == 2:
                row[i] = (row[i] + b) & 0xFF
            elif ftype == 3:
                row[i] = (row[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        prev_row = row
        gray_rows.append(0)
        if color_type in (2, 6):
            for x in range(0, stride, bpp):
                r, g, b_ch = row[x], row[x + 1], row[x + 2]
                gray_rows.append((2126 * r + 7152 * g + 722 * b_ch + 5000) // 10000)
        elif color_type == 4:
            for x in range(0, stride, 2):
                gray_rows.append(row[x])
        elif color_type == 3:
            for idx in row:
                r, g, b_ch = palette[idx] if idx < len(palette) else (idx, idx, idx)
                gray_rows.append((2126 * r + 7152 * g + 722 * b_ch + 5000) // 10000)

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return _PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(gray_rows), level=6)) + _chunk(b"IEND", b"")


def extract_html_from_ai_output(output: str) -> str:
    raw = (output or "").strip()
    if not raw:
        raise DesignMockupError("Die KI-Antwort enthielt keinen HTML-Entwurf.", status_code=502)
    fenced = _HTML_FENCE_RE.search(raw)
    if fenced:
        candidate = fenced.group(1).strip()
        if candidate:
            return candidate
    if "<html" in raw.lower() or "<!doctype" in raw.lower() or ("<" in raw and ">" in raw):
        return raw
    raise DesignMockupError("Die KI-Antwort enthielt keinen erkennbaren HTML-Code.", status_code=502)


def resolve_mockup_guide(mockup: DesignMockup) -> Optional[DesignGuide]:
    if mockup.design_guide_id:
        return mockup.design_guide
    app = mockup.application or (task_application(mockup.task) if mockup.task_id else None)
    if app is None:
        return None
    if getattr(app, "design_guide_id", None):
        return app.design_guide
    tpl = getattr(app, "implementation_template", None)
    return getattr(tpl, "design_guide", None) if tpl else None


def render_mockup_via_worker(mockup: DesignMockup, *, auto_wake: bool = True) -> DesignMockup:
    """Reichert HTML mit Design-Guide-Tokens an und rendert über TW-202 Headless-Browser auf dem Worker."""
    guide = resolve_mockup_guide(mockup)
    effective_gray = bool(mockup.grayscale or mockup.target_kind == DesignMockup.TargetKind.EPAPER)
    enriched_html = enrich_html_with_tokens(
        mockup.html_source,
        guide,
        width=mockup.width,
        height=mockup.height,
        grayscale=effective_gray,
        title=mockup.title,
    )
    res = WorkerService().render_design_html(
        html=enriched_html,
        width=mockup.width,
        height=mockup.height,
        grayscale=effective_gray,
        auto_wake=auto_wake,
    )
    if not res.get("success") or not res.get("png_b64"):
        err = str(res.get("error") or "Headless-Rendering fehlgeschlagen.")[:500]
        mockup.html_source = enriched_html
        mockup.grayscale = effective_gray
        mockup.render_status = DesignMockup.RenderStatus.FAILED
        mockup.render_error = err
        mockup.save(update_fields=["html_source", "grayscale", "render_status", "render_error", "updated_at"])
        raise DesignMockupError(err, status_code=502)

    if len(res["png_b64"]) > 4 * ((MAX_PNG_BYTES + 2) // 3):
        raise DesignMockupError("Das gerenderte PNG überschreitet 6 MiB.", status_code=413)
    try:
        raw_png = base64.b64decode(res["png_b64"], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DesignMockupError("Der Worker hat ungültige PNG-Daten geliefert.", status_code=502) from exc

    png_info(raw_png)
    if effective_gray:
        raw_png = png_to_grayscale(raw_png)

    if len(raw_png) > MAX_PNG_BYTES:
        raise DesignMockupError("Das gerenderte PNG überschreitet 6 MiB.", status_code=413)

    mockup.design_guide = guide
    mockup.tokens_version = guide.tokens_version if guide else mockup.tokens_version
    mockup.html_source = enriched_html
    mockup.grayscale = effective_gray
    mockup.png_bytes = raw_png
    mockup.render_status = DesignMockup.RenderStatus.READY
    mockup.render_error = ""
    mockup.rendered_at = timezone.now()
    mockup.save(
        update_fields=[
            "design_guide",
            "tokens_version",
            "html_source",
            "grayscale",
            "png_bytes",
            "render_status",
            "render_error",
            "rendered_at",
            "updated_at",
        ]
    )
    return mockup


def build_mockup_generation_prompt(mockup: DesignMockup, instructions: str = "") -> str:
    from .prompt_data import data_block, is_external_task

    guide = resolve_mockup_guide(mockup)
    css_tokens = build_token_css(guide)
    kind_label = TARGET_KIND_LABELS.get(mockup.target_kind, mockup.target_kind)
    effective_gray = bool(mockup.grayscale or mockup.target_kind == DesignMockup.TargetKind.EPAPER)

    lines = [
        "Du arbeitest rein lesend (ändere KEINE Dateien, führe KEINE Befehle aus).",
        "",
        "Aufgabe: Erzeuge eine vollständige, eigenständige HTML5-Seite für ein Entwurfsbild in KIKokon.",
        f"Titel: {data_block(mockup.title)}",
        f"Zieltyp: {kind_label}",
        f"Exakte Zielgröße: {mockup.width} × {mockup.height} px",
        f"E-Paper / Graustufen: {'JA – strikt hoher Kontrast in Schwarz/Weiß/Graustufen' if effective_gray else 'Nein (Farbdarstellung)'}",
    ]
    if mockup.task_id and mockup.task:
        task = mockup.task
        key = task.task_key or f"TASK-{str(task.pk)[:8]}"
        external = is_external_task(task)
        lines.append(f"Story: {key} · {data_block(task.title) if external else task.title}")
        if task.description:
            description = task.description[:2500]
            lines.append("Story-Beschreibung:\n" + (data_block(description) if external else description))
        open_pins = list(mockup.pins.filter(status=DesignMockupPin.Status.OPEN).order_by("pin_number"))
        if open_pins:
            lines.append("Offene Feedback-Pins am bisherigen Entwurf:")
            for pin in open_pins:
                lines.append(data_block(f"- Pin #{pin.pin_number} ({pin.x_pct:.0f}%, {pin.y_pct:.0f}%): {pin.message}"))
    if guide is not None:
        lines.append(f"Design Guide: {guide.name}" + (f" (Version {guide.tokens_version})" if guide.tokens_version else ""))
        if css_tokens:
            lines.append(f"Verfügbare CSS-Variablen aus dem Design Guide:\n```css\n{css_tokens[:MAX_TOKENS_PROMPT_CHARS]}\n```")
        elif isinstance(guide.tokens_json, dict) and guide.tokens_json:
            raw_tokens = json.dumps(guide.tokens_json, ensure_ascii=False, indent=2)
            lines.append(f"Design-Tokens (JSON):\n```json\n{raw_tokens[:MAX_TOKENS_PROMPT_CHARS]}\n```")
    if instructions.strip():
        lines.append(f"Zusätzliche Vorgaben:\n{instructions.strip()}")
    lines.extend([
        "",
        "Verbindliche HTML-Regeln:",
        f"- Das Layout muss exakt in {mockup.width}px Breite und {mockup.height}px Höhe ohne Scrollbalken passen.",
        "- Nutze die CSS-Variablen (`var(--...)`) des Design Guides und realistische deutsche Testdaten.",
        "- Keine externen URLs (keine CDNs, keine externen Schriftarten oder Bilder); nur Inline-CSS und optional Inline-SVG.",
        "- Gib ausschließlich genau einen ```html ... ```-Codeblock aus.",
    ])
    return "\n".join(lines)


def start_mockup_generation(
    mockup: DesignMockup,
    *,
    instructions: str = "",
    actor: str = "",
) -> DesignMockup:
    """Startet die asynchrone KI-Erzeugung (HTML aus Tokens + Worker-Rendering) im Worker."""
    from apps.ai_assistant.router import start_background_cli_run

    try:
        profile = resolve_analysis_profile()
    except AnalysisProfileError as exc:
        raise DesignMockupError(str(exc), status_code=409) from exc

    profile_id = str(profile.get("id") or profile.get("adapter"))
    run = start_background_cli_run(
        task=None,
        cli=profile_id,
        prompt=build_mockup_generation_prompt(mockup, instructions=instructions),
        timeout_sec=GENERATE_TIMEOUT_SEC,
        auto_wake=True,
        use_repo_context=False,
        use_isolated_worktree=False,
        cwd=None,
        repo_override=None,
        actor=actor or "Entwurfsbild",
        skill="none",
        title=f"Entwurfsbild erzeugen: {mockup.title[:100]} ({mockup.width}×{mockup.height})"[:255],
        project_id=getattr(mockup.task, "project_id", None),
        post_process="design_mockup_generate",
        read_only_refinement=True,
    )
    mockup.ai_run = run
    mockup.render_status = DesignMockup.RenderStatus.GENERATING
    mockup.render_error = ""
    mockup.save(update_fields=["ai_run", "render_status", "render_error", "updated_at"])
    return mockup


def apply_mockup_generation_result(run: AgentExecutionRun, res: Dict[str, Any]) -> None:
    """Schließt eine asynchrone KI-Entwurfsbild-Erzeugung ab und rendert das PNG über TW-202."""
    mockup = DesignMockup.objects.select_related("task", "application", "design_guide").filter(ai_run=run).first()
    if mockup is None or mockup.render_status != DesignMockup.RenderStatus.GENERATING:
        return

    output = (res.get("output") or "").strip()
    if not res.get("success") or not output:
        err = (res.get("error") or output or "Entwurfsbild-Erzeugung fehlgeschlagen.").strip()[:500]
        mockup.render_status = DesignMockup.RenderStatus.FAILED
        mockup.render_error = err
        mockup.save(update_fields=["render_status", "render_error", "updated_at"])
        return

    try:
        html_code = extract_html_from_ai_output(output)
        mockup.html_source = html_code
        render_mockup_via_worker(mockup, auto_wake=True)
    except DesignMockupError as exc:
        mockup.render_status = DesignMockup.RenderStatus.FAILED
        mockup.render_error = str(exc)[:500]
        mockup.save(update_fields=["render_status", "render_error", "updated_at"])


def reconcile_design_mockup(mockup: DesignMockup) -> DesignMockup:
    if mockup.render_status != DesignMockup.RenderStatus.GENERATING:
        return mockup
    run = mockup.ai_run
    if run is None:
        mockup.render_status = DesignMockup.RenderStatus.FAILED
        mockup.render_error = "Zugehöriger KI-Lauf wurde nicht gefunden."
        mockup.save(update_fields=["render_status", "render_error", "updated_at"])
        return mockup
    if run.status in ("SUCCESS", "WARNING"):
        apply_mockup_generation_result(run, {"success": True, "output": run.summary, "model": run.model_name})
        mockup.refresh_from_db()
        return mockup
    if run.status == "FAILED":
        apply_mockup_generation_result(run, {"success": False, "error": run.summary, "model": run.model_name})
        mockup.refresh_from_db()
        return mockup
    if timezone.now() - maintenance.effective_since(mockup.updated_at) > timedelta(seconds=GENERATE_TIMEOUT_SEC) + QUEUE_GRACE:
        mockup.render_status = DesignMockup.RenderStatus.FAILED
        mockup.render_error = "Zeitüberschreitung bei der Entwurfsbild-Erzeugung."
        mockup.save(update_fields=["render_status", "render_error", "updated_at"])
    return mockup


@transaction.atomic
def create_mockup_pin(
    mockup: DesignMockup,
    *,
    x_pct: float,
    y_pct: float,
    message: str,
    kind: str = DesignMockupPin.Kind.NOTE,
    author_name: str = "PO",
) -> DesignMockupPin:
    """Erstellt einen Feedback-Pin am Entwurfsbild und legt bei Story-Bezug einen Task-Hinweis an."""
    clean_msg = (message or "").strip()
    if not clean_msg:
        raise DesignMockupError("Die Pin-Rückmeldung darf nicht leer sein.", status_code=422)
    if not (0.0 <= float(x_pct) <= 100.0 and 0.0 <= float(y_pct) <= 100.0):
        raise DesignMockupError("Pin-Koordinaten müssen zwischen 0 % und 100 % liegen.", status_code=422)
    if kind not in DesignMockupPin.Kind.values:
        raise DesignMockupError("Unbekannte Pin-Art.", status_code=422)

    locked = DesignMockup.objects.select_for_update().select_related("task").get(pk=mockup.pk)
    max_num = locked.pins.aggregate(m=models.Max("pin_number"))["m"] or 0
    pin_num = max_num + 1

    comment = None
    if locked.task_id:
        x_px = round((float(x_pct) / 100.0) * locked.width)
        y_px = round((float(y_pct) / 100.0) * locked.height)
        prefix = "Passt so" if kind == DesignMockupPin.Kind.APPROVAL else "Feedback-Pin"
        comment = Comment.objects.create(
            task=locked.task,
            author=None,
            author_name=(author_name or "PO")[:150],
            is_ai_agent=False,
            kind=Comment.KIND_HINT,
            content=(
                f"**[{prefix} · Entwurfsbild „{locked.title}“ · Pin #{pin_num} "
                f"@ {float(x_pct):.1f}%, {float(y_pct):.1f}% ({x_px}×{y_px} px)]**\n\n"
                f"{clean_msg}"
            ),
        )

    return DesignMockupPin.objects.create(
        mockup=locked,
        pin_number=pin_num,
        x_pct=round(float(x_pct), 2),
        y_pct=round(float(y_pct), 2),
        message=clean_msg,
        kind=kind,
        status=DesignMockupPin.Status.OPEN,
        author_name=(author_name or "PO")[:150],
        comment=comment,
    )
