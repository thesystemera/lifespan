import json
import re
from typing import Any, Callable

import httpx
from google.genai.errors import APIError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from services.llm_service import (
    LLMTask,
    llm_generate,
    get_system_cache,
    parse_llm_json,
    reset_llm_activity_callback,
    set_llm_activity_callback,
)
from models.integration import EmailArchive
from models.document import HealthDocument
from services import logger
from services.document_schemas import (
    build_extraction_prompt,
    empty_extracted,
    normalise_categories,
    normalise_category,
)
from services.document_extraction_tool_loop import recover_tool_extraction
from services.health_utils import parse_optional_float, parse_optional_int
settings = get_settings()

def _empty_extraction(reason: str, raw: str | None = None) -> dict[str, Any]:
    data = {
        "document_category": "other",
        "document_categories": ["other"],
        "document_subcategory": None,
        "document_date": None,
        "provider": None,
        "confidence": 0.0,
        "extracted": empty_extracted(),
        "follow_up_required": False,
        "follow_up_details": None,
        "raw_summary": None,
        "_error": reason,
    }
    if raw:
        data["_raw_preview"] = logger.preview(raw, limit=500)
    return data


def _parse_extraction_response(text: str | None) -> dict[str, Any]:
    fallback = _empty_extraction("Empty response" if not text else "Failed to parse JSON", text)
    data = parse_llm_json(text, default=fallback)
    if data.get("_error"):
        logger.extract(
            "extraction parse issue: %s detail=%s context=%s",
            data["_error"],
            data.get("_parse_error", ""),
            data.get("_parse_error_context", ""),
        )
        logger.extractraw("extraction raw=%s", data.get("_raw_preview", ""))
    return data


def _entity_counts(extracted: dict[str, Any]) -> dict[str, int]:
    inner = extracted.get("extracted") if isinstance(extracted, dict) else None
    if not isinstance(inner, dict):
        return {}
    return {key: len(value) for key, value in inner.items() if isinstance(value, list) and value}


def _log_extraction_result(label: str, data: dict[str, Any]) -> None:
    logger.extract(
        "%s category=%s categories=%s confidence=%s provider=%s date=%s error=%s counts=%s",
        label,
        data.get("document_category"),
        data.get("document_categories"),
        data.get("confidence"),
        data.get("provider"),
        data.get("document_date"),
        data.get("_error"),
        _entity_counts(data),
    )


def _build_few_shot_examples(examples: list[dict]) -> str:
    if not examples:
        return ""
    parts = []
    for i, ex in enumerate(examples[:3], 1):
        parts.append(f"### Example {i} ({ex.get('document_category', 'unknown')})")
        parts.append(json.dumps(ex, indent=2, default=str))
    return "\n\n".join(parts)

async def _fetch_prior_examples(db: AsyncSession, user_id: str, category: str | None = None, limit: int = 3) -> list[dict]:
    examples = []

    email_query = select(EmailArchive).where(
        EmailArchive.user_id == user_id,
        EmailArchive.ai_extracted.is_not(None),
    )
    if category:
        email_query = email_query.where(EmailArchive.ai_extracted["document_category"].as_string() == category)
    email_query = email_query.order_by(EmailArchive.ai_processed_at.desc()).limit(limit)
    email_result = await db.execute(email_query)
    for row in email_result.scalars().all():
        examples.append(row.ai_extracted)

    doc_query = select(HealthDocument).where(
        HealthDocument.user_id == user_id,
        HealthDocument.document_type != "scratchpad",
        HealthDocument.extracted_data.is_not(None),
    )
    if category:
        doc_query = doc_query.where(HealthDocument.extracted_data["document_category"].as_string() == category)
    doc_query = doc_query.order_by(HealthDocument.created_at.desc()).limit(limit)
    doc_result = await db.execute(doc_query)
    for row in doc_result.scalars().all():
        examples.append(row.extracted_data)

    return examples[:limit]


def _dose_to_mg(*values: Any) -> float | None:
    for value in values:
        if value in (None, ""):
            continue
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).replace(",", "").lower()
        matches = re.findall(r"(\d+(?:\.\d+)?)\s*(mcg|ug|mg|g)\b", text)
        for amount_raw, unit in matches:
            amount = parse_optional_float(amount_raw)
            if amount is None:
                continue
            if unit == "mg":
                return amount
            if unit == "g":
                return amount * 1000
            if unit in {"mcg", "ug"}:
                return amount / 1000
        parsed = parse_optional_float(value)
        if parsed is not None and "iu" not in text:
            return parsed
    return None


def _normalise_order_item_shape(order: dict[str, Any]) -> None:
    if order.get("total") in (None, "") and order.get("total_amount") not in (None, ""):
        order["total"] = order.get("total_amount")
    if "items" not in order or not isinstance(order.get("items"), list):
        order["items"] = []


def _normalise_product_item_shape(item: dict[str, Any], *, order_like: bool) -> None:
    original_dose = item.get("dosage") or item.get("dose")
    if item.get("dose_mg") in (None, ""):
        dose_mg = _dose_to_mg(item.get("dose_mg"), original_dose)
        if dose_mg is not None:
            item["dose_mg"] = dose_mg
    if original_dose and "dosage" not in item and "mg" not in str(original_dose).lower():
        item["dosage"] = str(original_dose)
    supply_quantity = parse_optional_int(item.get("supply_quantity") or item.get("usable_supply_quantity"))
    quantity = parse_optional_int(item.get("quantity"))
    quantity_ordered = parse_optional_int(item.get("quantity_ordered") or item.get("order_quantity"))
    item_order_like = order_like or quantity_ordered is not None or item.get("unit_price") is not None
    if supply_quantity is not None and (quantity is None or quantity <= 10):
        item["quantity"] = supply_quantity
        quantity = supply_quantity
    elif item_order_like and quantity is not None and quantity <= 10:
        item["quantity"] = None
    for key in ("dose", "unit", "supply_quantity", "usable_supply_quantity", "quantity_ordered", "order_quantity", "unit_price", "total_amount"):
        item.pop(key, None)


def _normalise_extraction(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data

    primary = normalise_category(data.get("document_category"))
    data["document_category"] = primary

    cats = normalise_categories(data.get("document_categories"))
    if primary not in cats:
        cats = [primary] + [c for c in cats if c != primary]
    data["document_categories"] = cats

    inner = data.get("extracted")
    if isinstance(inner, dict):
        orders = inner.get("orders") or []
        order_like = bool(orders)
        if isinstance(orders, list):
            for order in orders:
                if isinstance(order, dict):
                    _normalise_order_item_shape(order)
        for key in ("supplements", "medications"):
            rows = inner.get(key) or []
            if isinstance(rows, list):
                for item in rows:
                    if isinstance(item, dict):
                        _normalise_product_item_shape(item, order_like=order_like)

    return data

async def process_text(
    text: str,
    user_id: str,
    db: AsyncSession,
    prior_category: str | None = None,
) -> dict[str, Any]:
    examples = await _fetch_prior_examples(db, user_id, prior_category)

    few_shot = _build_few_shot_examples(examples)
    system_prompt = build_extraction_prompt()
    cached = await get_system_cache("LLM_EXTRACTION", system_prompt, task=LLMTask.DOC_EXTRACT_TEXT.value)
    user_prompt = "## Document to Process\n\n" + text[:80_000]
    if few_shot:
        user_prompt = f"## Prior Examples (use as guidance)\n{few_shot}\n\n" + user_prompt

    logger.extract("text extraction request — text_len=%d prior=%s", len(text), prior_category)
    text = await llm_generate(
        spec="LLM_EXTRACTION",
        system=system_prompt,
        cached_content=cached,
        prompt=user_prompt,
        json_mode=True,
        task=LLMTask.DOC_EXTRACT_TEXT.value,
    )

    data = _parse_extraction_response(text)
    data = _normalise_extraction(data)
    _log_extraction_result("text extraction result", data)
    return data

async def process_multimodal(
    text: str | None,
    images: list[tuple[bytes, str]],
    pdfs: list[tuple[bytes, str]],
    user_id: str,
    db: AsyncSession,
    prior_category: str | None = None,
    on_llm_activity: Callable[[dict], Any] | None = None,
    on_tool_start: Callable[[list[dict]], Any] | None = None,
    on_tool_end: Callable[[list[dict]], Any] | None = None,
) -> dict[str, Any]:
    examples = await _fetch_prior_examples(db, user_id, prior_category)

    few_shot = _build_few_shot_examples(examples)
    system_prompt = build_extraction_prompt()
    cached = await get_system_cache("LLM_EXTRACTION", system_prompt, task=LLMTask.DOC_EXTRACT_MULTIMODAL.value)

    text_len = len(text or "")
    logger.extract(
        "process_multimodal user=%s text_len=%d images=%d pdfs=%d",
        user_id, text_len, len(images), len(pdfs),
    )

    doc_prompt = (
        "## Document content\n"
        "All text, attachments and images below belong to ONE document. Treat them as a single "
        "record — extract every value, date, contact, diagnosis, recommendation across all sources. "
        "Where they overlap, prefer the more detailed/structured source. Do not summarise — capture "
        "the complete record."
    )
    if text:
        doc_prompt += "\n\n### Text\n\n" + text[:80_000]
    if few_shot:
        doc_prompt = f"## Prior Examples (use as guidance)\n{few_shot}\n\n" + doc_prompt

    logger.extract("multimodal extraction request — text_len=%d images=%d pdfs=%d", text_len, len(images), len(pdfs))
    token = set_llm_activity_callback(on_llm_activity) if on_llm_activity else None
    try:
        text = await llm_generate(
            spec="LLM_EXTRACTION",
            system=system_prompt,
            cached_content=cached,
            prompt=doc_prompt,
            images=images,
            pdfs=pdfs,
            json_mode=True,
            task=LLMTask.DOC_EXTRACT_MULTIMODAL.value,
        )
    finally:
        if token is not None:
            reset_llm_activity_callback(token)

    data = _parse_extraction_response(text)
    data = _normalise_extraction(data)
    _log_extraction_result("first-pass extraction result", data)
    try:
        recovered = await recover_tool_extraction(
            first_pass=data,
            images=images,
            pdfs=pdfs,
            on_llm_activity=on_llm_activity,
            on_tool_start=on_tool_start,
            on_tool_end=on_tool_end,
        )
    except (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError) as exc:
        logger.extract("document extraction tool loop failed: %s", exc)
        recovered = None
    final = _normalise_extraction(recovered) if recovered else data
    _log_extraction_result("final extraction result", final)
    return final
