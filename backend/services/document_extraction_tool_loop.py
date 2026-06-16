import io
import json
import time
from typing import Any, Callable

import fitz
from google.genai import types
from PIL import Image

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
    _activity_payload,
    _domain_config,
    _emit_llm_activity,
    _thinking_enabled_for,
    _stream_gemini,
    gemini_thinking_config,
    get_system_cache,
    parse_llm_json,
    pick_llm,
)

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
    declaration = types.FunctionDeclaration(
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
    return [types.Tool(function_declarations=[declaration])]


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


def needs_tool_recovery(extracted: dict[str, Any], images: list[tuple[bytes, str]], pdfs: list[tuple[bytes, str]]) -> bool:
    if not settings.EXTRACTION_TOOL_LOOP_ENABLED:
        return False
    if not images and not pdfs:
        return False
    if (
        isinstance(extracted, dict)
        and extracted.get("document_category") == "other"
        and extracted.get("document_subcategory") == "non_health"
        and (_as_float(extracted.get("confidence")) or 0.0) == 0.0
    ):
        return False
    return True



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
    if recovered.get("confidence") and (not merged.get("confidence") or recovered["confidence"] > merged["confidence"]):
        merged["confidence"] = recovered["confidence"]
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

COMPLETENESS: this is not only about fixing fields on existing entries. If the document clearly shows a relevant item (a line item, supplement, medication, metric, diagnosis, appointment, etc.) that is ABSENT from the first-pass extraction, ADD it as a new entry. Compare the items visible in the document against the first-pass list and recover any the first pass dropped.

Do not rely only on text/OCR from the first pass. Look at the document images/pages. If a label, table cell, small image, chart, handwritten region, scan, product photo, form field, or other visual area may contain important evidence but is too small or uncertain in the full-page view, call inspect_document_region. Prefer targeted regions over full pages. Use normalized bbox coordinates from 0 to 1 when useful. Do not guess from memory. If a crop remains unreadable, leave the field null.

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
    gaps = "\n".join(f"- {reason}" for reason in gap_reasons[:20]) or "- visual_review_required: no schema gap detected, but audit the visual pages before finalising"
    return (
        f"{mode}\n"
        f"Visual pages available: {page_count}. PDF pages come first, then standalone images.\n\n"
        "Detected unresolved extraction fields / uncertainty signals:\n"
        f"{gaps}\n\n"
        "First-pass extraction:\n"
        f"{json.dumps(first_pass, indent=2, default=str)}\n\n"
        "Return the same schema with corrected document facts. Preserve good first-pass values. "
        "Check completeness against the document: if a relevant item is shown but missing from the first-pass list above, add it as a new entry (the gap list only covers items already found — it will not flag a whole item that was dropped). "
        "Inspect the original visual pages yourself and call tools when a relevant field may be visible but unread. "
        "Keep schema keys exact; do not invent alternate keys. For any product or supply record, distinguish order-line quantity from usable supply quantity. "
        "Do not include recommendations/ads as purchased, prescribed, or user-reported items."
    )


def _is_extraction(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("extracted"), dict)


async def _maybe_await(value):
    if hasattr(value, "__await__"):
        await value


async def recover_tool_extraction(
    *,
    first_pass: dict[str, Any],
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
    on_llm_activity: Callable[[dict], Any] | None = None,
    on_tool_start: Callable[[list[dict]], Any] | None = None,
    on_tool_end: Callable[[list[dict]], Any] | None = None,
) -> dict[str, Any] | None:
    if not needs_tool_recovery(first_pass, images, pdfs):
        return None

    task = LLMTask.DOC_EXTRACT_TOOL_LOOP.value
    provider, model = pick_llm("LLM_EXTRACTION", task)
    if provider != "gemini":
        logger.extract("document extraction tool loop skipped - provider %s does not support document tools", provider)
        return None

    temperature, _ = _domain_config("LLM_EXTRACTION")
    page_count = _visual_page_count(pdfs, images)
    gap_reasons = extraction_gap_reasons(first_pass)
    parts = [types.Part.from_text(text=_user_prompt(first_pass, page_count, gap_reasons))]
    for data, mime in pdfs:
        parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    for data, mime in images:
        parts.append(types.Part.from_bytes(data=data, mime_type=mime))
    messages = [types.Content(role="user", parts=parts)]
    system_prompt = _system_prompt()
    tools = _tools()
    cached = await get_system_cache("LLM_EXTRACTION", system_prompt, tools=tools, task=task)
    config_kwargs: dict[str, Any] = dict(
        temperature=temperature,
        max_output_tokens=settings.EXTRACTION_TOOL_LOOP_MAX_TOKENS,
        thinking_config=gemini_thinking_config(
            model,
            bool(on_llm_activity) and _thinking_enabled_for("LLM_EXTRACTION"),
            settings.EXTRACTION_TOOL_LOOP_THINKING_BUDGET,
        ),
    )
    if cached:
        config_kwargs["cached_content"] = cached
    else:
        config_kwargs["system_instruction"] = system_prompt
        config_kwargs["tools"] = tools
    config = types.GenerateContentConfig(**config_kwargs)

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
        ["inspect_document_region"],
        settings.EXTRACTION_TOOL_LOOP_MAX_CALLS,
        settings.EXTRACTION_TOOL_LOOP_MAX_CROPS,
    )
    async def _on_thinking(text: str):
        await _emit_llm_activity(
            on_llm_activity,
            _activity_payload("thinking", spec="LLM_EXTRACTION", task=task, text=text),
        )

    for round_index in range(settings.EXTRACTION_TOOL_LOOP_MAX_ROUNDS):
        await _emit_llm_activity(
            on_llm_activity,
            _activity_payload("llm_start", spec="LLM_EXTRACTION", task=task),
        )
        try:
            response = await _stream_gemini(model, messages, config, task, None, _on_thinking if on_llm_activity else None, None)
        finally:
            await _emit_llm_activity(
                on_llm_activity,
                _activity_payload("llm_end", spec="LLM_EXTRACTION", task=task),
            )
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
                "document extraction tool call name=%s page=%s region=%s bbox=%s scale=%s reason=%s",
                call.get("name"),
                args.get("page"),
                args.get("region"),
                args.get("bbox"),
                args.get("scale"),
                args.get("reason"),
            )
            if call["name"] != "inspect_document_region":
                result = {"status": "error", "error": "unknown tool"}
                result_parts.append(types.Part.from_function_response(
                    name=call["name"],
                    response=result,
                ))
                tool_results.append({"tool": call["name"], "status": "error", "result": result})
                continue
            result, image = _inspect_region(call.get("arguments") or {}, pdfs, images, crops_used)
            if image:
                crops_used += 1
            logger.extract(
                "document extraction tool result name=%s status=%s page=%s bbox=%s image=%s",
                call.get("name"),
                result.get("status"),
                result.get("page"),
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
