import asyncio
import io
import json
import math
import time
from typing import Any, Callable

import fitz
from google.genai import types
from PIL import Image, ImageDraw, ImageFont

from core.config import get_settings
from services import logger
from services.document_schemas import (
    CATEGORY_PRIMARY_EXTRACTED_ARRAYS,
    EXTRACTED_ARRAY_KEYS,
    OFF_SCHEMA_EXTRACTED_KEYS,
    build_extraction_contract,
    extraction_review_fields,
)
from services.health_utils import normalise_name
from services.llm_service import (
    LLMTask,
    llm_activity_payload,
    gemini_thinking_config,
    get_system_cache,
    llm_chat,
    parse_llm_json,
    pick_llm,
)

_SPEC = "LLM_EXTRACTION"

settings = get_settings()

REGIONS: dict[str, tuple[float, float, float, float]] = {
    "full": (0.0, 0.0, 1.0, 1.0),
    "top": (0.0, 0.0, 1.0, 0.38),
    "middle": (0.0, 0.31, 1.0, 0.69),
    "bottom": (0.0, 0.62, 1.0, 1.0),
    "left": (0.0, 0.0, 0.5, 1.0),
    "right": (0.5, 0.0, 1.0, 1.0),
    "top_left": (0.0, 0.0, 0.38, 0.38),
    "top_center": (0.31, 0.0, 0.69, 0.38),
    "top_right": (0.62, 0.0, 1.0, 0.38),
    "middle_left": (0.0, 0.31, 0.38, 0.69),
    "middle_center": (0.31, 0.31, 0.69, 0.69),
    "middle_right": (0.62, 0.31, 1.0, 0.69),
    "bottom_left": (0.0, 0.62, 0.38, 1.0),
    "bottom_center": (0.31, 0.62, 0.69, 1.0),
    "bottom_right": (0.62, 0.62, 1.0, 1.0),
}

def _schema(raw: dict) -> types.Schema:
    type_map = {
        "string": "STRING",
        "integer": "INTEGER",
        "number": "NUMBER",
        "boolean": "BOOLEAN",
        "array": "ARRAY",
        "object": "OBJECT",
    }
    kwargs: dict[str, Any] = {}
    if "type" in raw:
        kwargs["type"] = type_map.get(raw["type"], raw["type"].upper())
    if "description" in raw:
        kwargs["description"] = raw["description"]
    if "enum" in raw:
        kwargs["enum"] = raw["enum"]
    if "properties" in raw:
        kwargs["properties"] = {k: _schema(v) for k, v in raw["properties"].items()}
    if "required" in raw:
        kwargs["required"] = raw["required"]
    if "items" in raw:
        kwargs["items"] = _schema(raw["items"])
    return types.Schema(**kwargs)

def _tools() -> list[types.Tool]:
    overview_declaration = types.FunctionDeclaration(
        name="page_overview",
        description=(
            "Render a low-resolution labelled montage of the document's visual pages in reading order. "
            "Use this before finalising completeness to count visible line items, spot missing rows, "
            "and decide which page or region needs higher-resolution inspection."
        ),
        parameters=_schema({
            "type": "object",
            "properties": {
                "max_pages": {
                    "type": "integer",
                    "description": "Optional maximum visual pages to include; backend cap applies.",
                },
            },
        }),
    )
    region_declaration = types.FunctionDeclaration(
        name="inspect_document_region",
        description=(
            "Render a specific document page or normalized page region at higher resolution. "
            "Use this when important facts are visually present but too small, uncertain, or missing "
            "from the first extraction. Prefer targeted regions over full pages."
        ),
        parameters=_schema({
            "type": "object",
            "properties": {
                "page": {
                    "type": "integer",
                    "description": "1-based visual page number. PDF pages come first, then standalone images.",
                },
                "region": {
                    "type": "string",
                    "enum": list(REGIONS.keys()),
                    "description": "Coarse region to inspect. Ignored when bbox is supplied.",
                },
                "bbox": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional normalized [x1, y1, x2, y2] coordinates from 0 to 1.",
                },
                "scale": {
                    "type": "number",
                    "description": "Render scale. Default 3.0, maximum configured by backend.",
                },
                "reason": {
                    "type": "string",
                    "description": "Short reason naming the field or visual evidence being inspected.",
                },
            },
            "required": ["page", "reason"],
        }),
    )
    return [types.Tool(function_declarations=[overview_declaration, region_declaration])]

def _visual_page_count(pdfs: list[tuple[bytes, str]], images: list[tuple[bytes, str]]) -> int:
    count = 0
    for data, _mime in pdfs:
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            count += doc.page_count
        finally:
            doc.close()
    return count + len(images)

def _clamp_bbox(values: list[Any] | None, region: str | None) -> tuple[float, float, float, float]:
    if isinstance(values, list) and len(values) == 4:
        nums = [float(v) for v in values]
    else:
        nums = list(REGIONS.get(region or "full", REGIONS["full"]))
    x1, y1, x2, y2 = [max(0.0, min(1.0, n)) for n in nums]
    if x2 <= x1:
        x1, x2 = 0.0, 1.0
    if y2 <= y1:
        y1, y2 = 0.0, 1.0
    return x1, y1, x2, y2

def _jpeg_bytes(img: Image.Image) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=settings.EXTRACTION_TOOL_LOOP_JPEG_QUALITY)
    return out.getvalue()

def _overview_max_pages(args: dict[str, Any], total_pages: int) -> int:
    configured = max(1, int(settings.EXTRACTION_TOOL_LOOP_OVERVIEW_MAX_PAGES))
    raw = args.get("max_pages")
    if raw is None:
        requested = configured
    else:
        try:
            requested = int(raw)
        except (TypeError, ValueError):
            requested = configured
    return max(1, min(total_pages, configured, requested))

def _overview_thumb(img: Image.Image) -> Image.Image:
    if img.mode != "RGB":
        img = img.convert("RGB")
    width = max(80, int(settings.EXTRACTION_TOOL_LOOP_OVERVIEW_THUMB_WIDTH))
    max_height = max(120, int(settings.EXTRACTION_TOOL_LOOP_OVERVIEW_THUMB_MAX_HEIGHT))
    img.thumbnail((width, max_height), Image.Resampling.LANCZOS)
    return img

def _labelled_overview_thumb(img: Image.Image, page_number: int) -> Image.Image:
    label = f"Page {page_number}"
    font = ImageFont.load_default()
    draw_probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    text_box = draw_probe.textbbox((0, 0), label, font=font)
    text_width = text_box[2] - text_box[0]
    label_height = 28
    padding = 8
    border = 2
    tile_width = max(img.width, text_width + padding * 2) + border * 2
    tile_height = img.height + label_height + border * 2
    tile = Image.new("RGB", (tile_width, tile_height), "#ffffff")
    draw = ImageDraw.Draw(tile)
    draw.rectangle((0, 0, tile_width - 1, tile_height - 1), outline="#cbd5e1", width=1)
    draw.rectangle((border, border, tile_width - border - 1, label_height + border), fill="#f1f5f9")
    draw.text(((tile_width - text_width) // 2, border + 8), label, fill="#0f172a", font=font)
    tile.paste(img, ((tile_width - img.width) // 2, label_height + border))
    return tile

def _render_pdf_page_overview_thumb(data: bytes, page_index: int, page_number: int) -> Image.Image:
    dpi = max(12, int(settings.EXTRACTION_TOOL_LOOP_OVERVIEW_DPI))
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        page = doc.load_page(page_index)
        scale = dpi / 72
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _labelled_overview_thumb(_overview_thumb(img), page_number)
    finally:
        doc.close()

def _render_image_overview_thumb(data: bytes, page_number: int) -> Image.Image:
    with Image.open(io.BytesIO(data)) as img:
        return _labelled_overview_thumb(_overview_thumb(img.copy()), page_number)

def _compose_overview(thumbs: list[Image.Image]) -> Image.Image:
    gap = 12
    margin = 12
    columns = max(1, math.ceil(math.sqrt(len(thumbs))))
    rows = math.ceil(len(thumbs) / columns)
    col_widths = []
    row_heights = []
    for col in range(columns):
        col_widths.append(max((thumb.width for index, thumb in enumerate(thumbs) if index % columns == col), default=0))
    for row in range(rows):
        row_heights.append(max((thumb.height for index, thumb in enumerate(thumbs) if index // columns == row), default=0))
    width = sum(col_widths) + gap * (columns - 1) + margin * 2
    height = sum(row_heights) + gap * (rows - 1) + margin * 2
    overview = Image.new("RGB", (width, height), "#e2e8f0")
    y = margin
    for row in range(rows):
        x = margin
        for col in range(columns):
            index = row * columns + col
            if index >= len(thumbs):
                break
            thumb = thumbs[index]
            overview.paste(thumb, (x + (col_widths[col] - thumb.width) // 2, y))
            x += col_widths[col] + gap
        y += row_heights[row] + gap
    return overview

def _page_overview(args: dict[str, Any], pdfs: list[tuple[bytes, str]], images: list[tuple[bytes, str]]) -> tuple[dict, bytes | None]:
    total_pages = _visual_page_count(pdfs, images)
    if total_pages <= 0:
        return {"status": "error", "error": "no visual pages available"}, None

    max_pages = _overview_max_pages(args, total_pages)
    thumbs: list[Image.Image] = []
    page_number = 1
    for data, _mime in pdfs:
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            page_total = doc.page_count
        finally:
            doc.close()
        for page_index in range(page_total):
            if len(thumbs) >= max_pages:
                break
            thumbs.append(_render_pdf_page_overview_thumb(data, page_index, page_number))
            page_number += 1
        if len(thumbs) >= max_pages:
            break

    if len(thumbs) < max_pages:
        for data, _mime in images:
            if len(thumbs) >= max_pages:
                break
            thumbs.append(_render_image_overview_thumb(data, page_number))
            page_number += 1

    overview = _compose_overview(thumbs)
    return {
        "status": "ok",
        "pages": total_pages,
        "included_pages": len(thumbs),
        "truncated": total_pages > len(thumbs),
        "mime": "image/jpeg",
        "width": overview.width,
        "height": overview.height,
    }, _jpeg_bytes(overview)

def _render_pdf_region(data: bytes, page_index: int, bbox: tuple[float, float, float, float], scale: float) -> tuple[bytes, dict]:
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        page = doc.load_page(page_index)
        rect = page.rect
        x1, y1, x2, y2 = bbox
        clip = fitz.Rect(
            rect.x0 + rect.width * x1,
            rect.y0 + rect.height * y1,
            rect.x0 + rect.width * x2,
            rect.y0 + rect.height * y2,
        )
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return _jpeg_bytes(img), {"width": img.width, "height": img.height}
    finally:
        doc.close()

def _render_image_region(data: bytes, bbox: tuple[float, float, float, float], scale: float) -> tuple[bytes, dict]:
    img = Image.open(io.BytesIO(data))
    if img.mode != "RGB":
        img = img.convert("RGB")
    x1, y1, x2, y2 = bbox
    crop = img.crop((
        int(img.width * x1),
        int(img.height * y1),
        int(img.width * x2),
        int(img.height * y2),
    ))
    if scale > 1:
        crop = crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.Resampling.LANCZOS)
    return _jpeg_bytes(crop), {"width": crop.width, "height": crop.height}

def _inspect_region(args: dict[str, Any], pdfs: list[tuple[bytes, str]], images: list[tuple[bytes, str]], crop_count: int) -> tuple[dict, bytes | None]:
    if crop_count >= settings.EXTRACTION_TOOL_LOOP_MAX_CROPS:
        return {"status": "error", "error": "crop budget exhausted"}, None

    page_number = int(args.get("page") or 1)
    total_pages = _visual_page_count(pdfs, images)
    if page_number < 1 or page_number > total_pages:
        return {"status": "error", "error": f"page must be between 1 and {total_pages}"}, None

    scale = float(args.get("scale") or settings.EXTRACTION_TOOL_LOOP_DEFAULT_SCALE)
    scale = max(1.0, min(settings.EXTRACTION_TOOL_LOOP_MAX_SCALE, scale))
    bbox = _clamp_bbox(args.get("bbox"), args.get("region"))

    offset = page_number - 1
    for data, _mime in pdfs:
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            pages = doc.page_count
        finally:
            doc.close()
        if offset < pages:
            image, meta = _render_pdf_region(data, offset, bbox, scale)
            return {
                "status": "ok",
                "page": page_number,
                "bbox": list(bbox),
                "scale": scale,
                "mime": "image/jpeg",
                **meta,
            }, image
        offset -= pages

    image_data, _mime = images[offset]
    image, meta = _render_image_region(image_data, bbox, scale)
    return {
        "status": "ok",
        "page": page_number,
        "bbox": list(bbox),
        "scale": scale,
        "mime": "image/jpeg",
        **meta,
    }, image

def _entity_key(row: dict[str, Any]) -> str:
    for field in ("name", "type", "order_id", "provider"):
        value = row.get(field)
        if value:
            return str(value)
    return "row"

def extraction_gap_reasons(extracted: dict[str, Any]) -> list[str]:
    if not isinstance(extracted, dict):
        return ["response_not_object"]
    reasons: list[str] = []
    if extracted.get("_error"):
        reasons.append("parse_or_generation_error")
    inner = extracted.get("extracted")
    if not isinstance(inner, dict):
        reasons.append("missing_extracted_object")
        return reasons

    categories = set(extracted.get("document_categories") or [])
    primary = extracted.get("document_category")
    if primary:
        categories.add(primary)

    for category in categories:
        for array_key in CATEGORY_PRIMARY_EXTRACTED_ARRAYS.get(category, ()):
            if not inner.get(array_key):
                reasons.append(f"{array_key}:expected_for_{category}_but_empty")

    has_rows = False
    for array_key in EXTRACTED_ARRAY_KEYS:
        rows = inner.get(array_key) or []
        if not isinstance(rows, list):
            reasons.append(f"{array_key}:not_array")
            continue
        if array_key == "recommendations":
            has_rows = has_rows or bool(rows)
            continue
        fields = extraction_review_fields(array_key)
        for row in rows:
            if not isinstance(row, dict):
                continue
            has_rows = True
            label = _entity_key(row)
            for key in OFF_SCHEMA_EXTRACTED_KEYS:
                if key in row:
                    reasons.append(f"{array_key}.{label}:off_schema_{key}")
            for field in fields:
                value = row.get(field)
                if value in (None, "", []):
                    reasons.append(f"{array_key}.{label}:missing_{field}")
    if not has_rows and not extracted.get("raw_summary"):
        reasons.append("no_structured_rows_or_summary")
    return reasons[:20]

def needs_tool_recovery(
    extracted: dict[str, Any],
    gap_reasons: list[str],
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
) -> bool:
    if not settings.EXTRACTION_TOOL_LOOP_ENABLED:
        return False
    if not images and not pdfs:
        return False
    confidence = _as_float(extracted.get("confidence")) if isinstance(extracted, dict) else None
    if (
        isinstance(extracted, dict)
        and extracted.get("document_category") == "other"
        and extracted.get("document_subcategory") == "non_health"
        and (confidence or 0.0) == 0.0
    ):
        return False
    return bool(gap_reasons) or (confidence or 0.0) < settings.EXTRACTION_TOOL_LOOP_MIN_CONFIDENCE

def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def _has_value(value: Any) -> bool:
    return value not in (None, "", [])

def _should_take_recovered(field: str, existing: Any, incoming: Any) -> bool:
    if not _has_value(incoming):
        return False
    if not _has_value(existing):
        return True
    if field == "quantity":
        old = _as_float(existing)
        new = _as_float(incoming)
        if old is not None and new is not None and old <= 10 and new > old:
            return True
    if field in {
        "brand",
        "dose_mg",
        "form",
        "frequency",
        "purchase_date",
        "started_at",
        "stopped_at",
        "dosage",
        "prescriber",
        "reason",
    }:
        return True
    return False

def _merge_items(existing: list, incoming: list, name_key: str = "name") -> list:
    rows = [row for row in existing if isinstance(row, dict)]
    by_key = {normalise_name(row.get(name_key) or ""): row for row in rows if row.get(name_key)}
    for row in incoming or []:
        if not isinstance(row, dict):
            continue
        if not row.get(name_key):
            if row not in rows:
                rows.append(row)
            continue
        key = normalise_name(row.get(name_key) or "")
        target = by_key.get(key)
        if not target:
            rows.append(row)
            by_key[key] = row
            continue
        for field, value in row.items():
            if _should_take_recovered(field, target.get(field), value):
                target[field] = value
    return rows

def merge_tool_extraction(base: dict[str, Any], recovered: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(recovered, dict):
        return base
    merged = json.loads(json.dumps(base, default=str))
    base_failed = bool(merged.get("_error"))
    for field in ("document_category", "document_subcategory", "document_date", "provider", "raw_summary"):
        if (base_failed or merged.get(field) in (None, "", "other")) and recovered.get(field) not in (None, "", "other"):
            merged[field] = recovered[field]
    recovered_confidence = _as_float(recovered.get("confidence"))
    if recovered_confidence and recovered_confidence > (_as_float(merged.get("confidence")) or 0.0):
        merged["confidence"] = recovered_confidence
    recovered_categories = recovered.get("document_categories")
    if isinstance(recovered_categories, list) and recovered_categories and (base_failed or merged.get("document_categories") in (None, [], ["other"])):
        merged["document_categories"] = recovered_categories
    inner = merged.setdefault("extracted", {})
    recovered_inner = recovered.get("extracted") or {}
    for key in EXTRACTED_ARRAY_KEYS:
        if key == "recommendations":
            continue
        inner[key] = _merge_items(inner.get(key) or [], recovered_inner.get(key) or [])
    recommendations = inner.get("recommendations") or []
    for item in recovered_inner.get("recommendations") or []:
        if item and item not in recommendations:
            recommendations.append(item)
    inner["recommendations"] = recommendations
    if base_failed and isinstance(recovered.get("extracted"), dict):
        merged.pop("_error", None)
        merged.pop("_raw_preview", None)
        merged.pop("_parse_error", None)
        merged.pop("_parse_error_context", None)
    return merged

def _system_prompt() -> str:
    return f"""You are a document extraction tool-loop worker.

You receive the original visual document plus a first-pass structured extraction. Your job is to visually audit the document, decide whether the first-pass extraction missed or misread anything, use the available tools where higher-resolution inspection is needed, then return the complete corrected extraction JSON.

COMPLETENESS: this is not only about fixing fields on existing entries. If the document clearly shows a relevant item (a line item, supplement, medication, metric, diagnosis, appointment, etc.) that is ABSENT from the first-pass extraction, ADD it as a new entry. For the completeness check, call page_overview to see all pages at once, count visible rows/items, and compare them against the first-pass list.

Do not rely only on text/OCR from the first pass. Look at the document images/pages. Use page_overview to step back and spot missing rows, then call inspect_document_region when a label, table cell, small image, chart, handwritten region, scan, product photo, form field, or other visual area may contain important evidence but is too small or uncertain in the overview/full-page view. Prefer targeted regions over full pages. Use normalized bbox coordinates from 0 to 1 when useful. Do not guess from memory. If a crop remains unreadable, leave the field null.

This process must stay generic across document types: labels, tables, screenshots, scans, forms, charts, prescriptions, orders, lab results, and handwritten/printed regions may all contain critical facts.

Use this canonical document extraction contract exactly:
{build_extraction_contract()}

Return strictly valid JSON only. Do not include markdown."""

def _user_prompt(first_pass: dict[str, Any], page_count: int, gap_reasons: list[str]) -> str:
    mode = (
        "The first pass failed to produce parseable JSON, so perform a fresh extraction from the document."
        if first_pass.get("_error")
        else "Improve missing or uncertain visual facts from the first-pass extraction."
    )
    gaps = "\n".join(f"- {reason}" for reason in gap_reasons[:20]) or "- low_confidence: first-pass confidence is below the review threshold; audit the visual pages before finalising"
    return (
        f"{mode}\n"
        f"Visual pages available: {page_count}. PDF pages come first, then standalone images.\n\n"
        "Detected unresolved extraction fields / uncertainty signals:\n"
        f"{gaps}\n\n"
        "First-pass extraction:\n"
        f"{json.dumps(first_pass, indent=2, default=str)}\n\n"
        "Return the same schema with corrected document facts. Preserve good first-pass values. "
        "Check completeness against the document with page_overview: if a relevant item is shown but missing from the first-pass list above, add it as a new entry (the gap list only covers items already found — it will not flag a whole item that was dropped). "
        "Inspect the original visual pages yourself and call tools when a relevant field may be visible but unread. "
        "Keep schema keys exact; do not invent alternate keys. For any product or supply record, distinguish order-line quantity from usable supply quantity. "
        "Do not include recommendations/ads as purchased, prescribed, or user-reported items."
    )

def _is_extraction(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("extracted"), dict)

async def _maybe_await(value):
    if hasattr(value, "__await__"):
        await value

async def _emit_activity(on_llm_activity: Callable[[dict], Any] | None, event_type: str, task: str, **extra) -> None:
    if on_llm_activity:
        await _maybe_await(on_llm_activity(llm_activity_payload(event_type, spec=_SPEC, task=task, **extra)))

async def recover_tool_extraction(
    *,
    first_pass: dict[str, Any],
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
    on_llm_activity: Callable[[dict], Any] | None = None,
    on_tool_start: Callable[[list[dict]], Any] | None = None,
    on_tool_end: Callable[[list[dict]], Any] | None = None,
) -> dict[str, Any] | None:
    gap_reasons = extraction_gap_reasons(first_pass)
    if not needs_tool_recovery(first_pass, gap_reasons, images, pdfs):
        logger.extract("document extraction visual review not needed gaps=%d confidence=%s", len(gap_reasons), first_pass.get("confidence"))
        return None

    task = LLMTask.DOC_EXTRACT_TOOL_LOOP.value
    provider, model = pick_llm(_SPEC, task)
    if provider != "gemini":
        logger.extract("document extraction tool loop skipped - provider %s does not support document tools", provider)
        return None

    page_count = await asyncio.to_thread(_visual_page_count, pdfs, images)
    parts = [types.Part.from_text(text=_user_prompt(first_pass, page_count, gap_reasons))]
    for data, mime in pdfs:
        parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    for data, mime in images:
        parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    messages = [types.Content(role="user", parts=parts)]
    system_prompt = _system_prompt()
    tools = _tools()
    cached = await get_system_cache(_SPEC, system_prompt, tools=tools, task=task)
    thinking_config = gemini_thinking_config(
        model,
        bool(on_llm_activity) and _SPEC in settings.LLM_THINKING_DOMAINS,
        settings.EXTRACTION_TOOL_LOOP_THINKING_BUDGET,
    )

    tool_calls_used = 0
    crops_used = 0
    started = time.time()
    logger.extract(
        "document extraction visual review starting provider=%s model=%s pages=%d first_error=%s first_category=%s gaps=%s",
        provider,
        model,
        page_count,
        first_pass.get("_error"),
        first_pass.get("document_category"),
        gap_reasons[:8],
    )
    logger.extract(
        "document extraction tool validation tools_available=%s max_calls=%d max_crops=%d",
        ["page_overview", "inspect_document_region"],
        settings.EXTRACTION_TOOL_LOOP_MAX_CALLS,
        settings.EXTRACTION_TOOL_LOOP_MAX_CROPS,
    )
    async def _on_thinking(text: str):
        await _emit_activity(on_llm_activity, "thinking", task, text=text)

    for round_index in range(settings.EXTRACTION_TOOL_LOOP_MAX_ROUNDS):
        await _emit_activity(on_llm_activity, "llm_start", task)
        try:
            response = await llm_chat(
                spec=_SPEC,
                provider=provider,
                model=model,
                messages=messages,
                tools=tools,
                system_prompt=system_prompt,
                temperature=settings.LLM_EXTRACTION_TEMPERATURE,
                max_tokens=settings.EXTRACTION_TOOL_LOOP_MAX_TOKENS,
                task=task,
                on_thinking=_on_thinking if on_llm_activity else None,
                thinking_config=thinking_config,
                cached_content=cached,
            )
        finally:
            await _emit_activity(on_llm_activity, "llm_end", task)
        tool_calls = response.get("tool_calls") or []
        if not tool_calls:
            raw_text = response.get("text") or ""
            logger.extract(
                "document extraction tool validation round=%d explicit_tool_calls=0 explicit_crops=%d finish=%s",
                round_index + 1,
                crops_used,
                response.get("finish_reason"),
            )
            logger.extractraw(
                "document extraction tool loop round=%d no_tool_calls text=%s",
                round_index + 1,
                logger.preview(raw_text, limit=1200),
            )
            data = parse_llm_json(raw_text, default={"_error": "document extraction tool loop parse failed"})
            if _is_extraction(data):
                logger.extract(
                    "document extraction tool loop completed rounds=%d calls=%d crops=%d ms=%.0f",
                    round_index + 1, tool_calls_used, crops_used, (time.time() - started) * 1000,
                )
                return merge_tool_extraction(first_pass, data)
            logger.extract(
                "document extraction tool loop parse failed detail=%s context=%s",
                data.get("_parse_error") if isinstance(data, dict) else None,
                data.get("_parse_error_context") if isinstance(data, dict) else None,
            )
            return None

        if tool_calls_used + len(tool_calls) > settings.EXTRACTION_TOOL_LOOP_MAX_CALLS:
            logger.extract("document extraction tool budget exhausted")
            break

        logger.extract(
            "document extraction tool loop round=%d tool_calls=%d names=%s",
            round_index + 1,
            len(tool_calls),
            [call.get("name") for call in tool_calls],
        )

        if on_tool_start:
            await _maybe_await(on_tool_start(tool_calls))

        model_parts = response.get("model_parts") or [
            types.Part.from_function_call(name=call["name"], args=call["arguments"])
            for call in tool_calls
        ]
        messages.append(types.Content(role="model", parts=model_parts))
        result_parts = []
        tool_results = []
        for call in tool_calls:
            tool_calls_used += 1
            args = call.get("arguments") or {}
            logger.extract(
                "document extraction tool call name=%s page=%s region=%s bbox=%s scale=%s max_pages=%s reason=%s",
                call.get("name"),
                args.get("page"),
                args.get("region"),
                args.get("bbox"),
                args.get("scale"),
                args.get("max_pages"),
                args.get("reason"),
            )
            if call["name"] == "page_overview":
                result, image = await asyncio.to_thread(_page_overview, call.get("arguments") or {}, pdfs, images)
            elif call["name"] == "inspect_document_region":
                result, image = await asyncio.to_thread(_inspect_region, call.get("arguments") or {}, pdfs, images, crops_used)
                if image:
                    crops_used += 1
            else:
                result = {"status": "error", "error": "unknown tool"}
                result_parts.append(types.Part.from_function_response(
                    name=call["name"],
                    response=result,
                ))
                tool_results.append({"tool": call["name"], "status": "error", "result": result})
                continue
            logger.extract(
                "document extraction tool result name=%s status=%s page=%s pages=%s included_pages=%s bbox=%s image=%s",
                call.get("name"),
                result.get("status"),
                result.get("page"),
                result.get("pages"),
                result.get("included_pages"),
                result.get("bbox"),
                bool(image),
            )
            result_parts.append(types.Part.from_function_response(name=call["name"], response=result))
            if image:
                result_parts.append(types.Part.from_bytes(data=image, mime_type="image/jpeg"))
            tool_results.append({"tool": call["name"], "status": result.get("status", "ok"), "result": result})
        if on_tool_end:
            await _maybe_await(on_tool_end(tool_results))
        messages.append(types.Content(role="user", parts=result_parts))

    logger.extract(
        "document extraction tool loop ended without recovery rounds=%d calls=%d crops=%d ms=%.0f",
        settings.EXTRACTION_TOOL_LOOP_MAX_ROUNDS,
        tool_calls_used,
        crops_used,
        (time.time() - started) * 1000,
    )
    return None