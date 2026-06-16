import asyncio
import json
import re as _re
import uuid as _uuid
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete as sql_delete, event, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from core.config import get_settings
from core.background import spawn
from core.document_filesystem import (
    DOCUMENT_SPACE_SYSTEM,
    DOCUMENT_SPACE_USER,
    NON_PROJECTABLE_DOCUMENT_TYPES,
    assert_document_location,
    default_permissions,
    document_space_for_directory,
    normalize_document_directory,
)
from services.llm_service import LLMTask, llm_generate, get_system_cache
from db.database import async_session_maker
from models.health_record import HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList
from models.document import HealthDocument
from services.health_utils import (
    merge_note_strings,
    normalise_name,
    parse_iso_date,
    parse_optional_float,
    parse_optional_int,
)
from services.research_seed import initial_research_service
from services import logger, thumbnail_service
settings = get_settings()

_pending_ids: set[str] = set()

@event.listens_for(HealthDocument, "after_insert")
def _on_doc_inserted(_mapper, _connection, target):
    _pending_ids.add(str(target.id))

@event.listens_for(Session, "after_commit")
def _on_commit(_session):
    if not _pending_ids:
        return
    ids = _pending_ids.copy()
    _pending_ids.clear()
    try:
        loop = asyncio.get_running_loop()
        for doc_id in ids:
            loop.create_task(_process_document(doc_id))
    except RuntimeError:
        pass

async def _process_document(doc_id: str):
    async with async_session_maker() as db:
        doc = await db.get(HealthDocument, doc_id)
        if doc is None:
            return
        if not await _document_exists(db, doc):
            return
        try:
            await on_document_created(doc, db)
        except (ValueError, RuntimeError, OSError, SQLAlchemyError):
            await db.rollback()
            logger.exception("Document post-processing failed for %s", doc_id)

async def _document_exists(db: AsyncSession, doc: HealthDocument) -> bool:
    result = await db.execute(
        select(HealthDocument.id).where(
            HealthDocument.id == doc.id,
            HealthDocument.user_id == doc.user_id,
        )
    )
    return result.scalar_one_or_none() is not None

def _empty_projection() -> dict:
    return {"supplements": [], "medications": [], "diagnoses": [], "metrics": []}

def _projection_categories(doc: HealthDocument, extracted: dict) -> set[str]:
    primary = doc.document_type or extracted.get("document_category", "other")
    categories = set(extracted.get("document_categories") or [])
    categories.add(primary)
    return {cat for cat in categories if cat}

def _should_project_document(doc: HealthDocument, categories: set[str]) -> bool:
    if doc.document_space != DOCUMENT_SPACE_USER:
        return False
    if doc.document_type in NON_PROJECTABLE_DOCUMENT_TYPES:
        return False
    if categories.intersection(NON_PROJECTABLE_DOCUMENT_TYPES):
        return False
    return True

async def delete_document_projections(db: AsyncSession, user_id: str | UUID, document_id: str | UUID) -> dict[str, int]:
    document_uuid = UUID(str(document_id))
    document_id_text = str(document_uuid)
    deleted = {
        "metrics": 0,
        "metric_snapshots": 0,
        "supplements": 0,
        "medications": 0,
        "diagnoses": 0,
    }

    result = await db.execute(
        sql_delete(HealthMetric).where(
            HealthMetric.user_id == user_id,
            or_(
                HealthMetric.source_document_id == document_uuid,
                HealthMetric.record_metadata["_source_document_id"].astext == document_id_text,
                HealthMetric.record_metadata["document_id"].astext == document_id_text,
            ),
        )
    )
    deleted["metrics"] = result.rowcount or 0

    if deleted["metrics"]:
        result = await db.execute(
            sql_delete(MetricSnapshot).where(MetricSnapshot.user_id == user_id)
        )
        deleted["metric_snapshots"] = result.rowcount or 0

    result = await db.execute(
        sql_delete(SupplementStack).where(
            SupplementStack.user_id == user_id,
            SupplementStack.source_document_id == document_uuid,
        )
    )
    deleted["supplements"] = result.rowcount or 0

    result = await db.execute(
        sql_delete(MedicationStack).where(
            MedicationStack.user_id == user_id,
            MedicationStack.source_document_id == document_uuid,
        )
    )
    deleted["medications"] = result.rowcount or 0

    result = await db.execute(
        sql_delete(DiagnosisList).where(
            DiagnosisList.user_id == user_id,
            DiagnosisList.source_document_id == document_uuid,
        )
    )
    deleted["diagnoses"] = result.rowcount or 0

    return deleted

async def find_active_duplicate(
    db: AsyncSession, user_id: str | UUID, name: str,
    source_document_id: str | UUID | None = None,
) -> SupplementStack | None:
    norm = normalise_name(name)
    if not norm:
        return None
    filters = [
        SupplementStack.user_id == user_id,
        SupplementStack.stopped_at.is_(None),
    ]
    if source_document_id is not None:
        filters.append(SupplementStack.source_document_id == source_document_id)
    result = await db.execute(
        select(SupplementStack).where(
            *filters,
            SupplementStack.canonical_key == norm,
        )
    )
    entry = result.scalars().first()
    if entry:
        return entry
    result = await db.execute(
        select(SupplementStack).where(
            *filters,
        )
    )
    for row in result.scalars().all():
        if (row.canonical_key or normalise_name(row.supplement_name)) == norm:
            return row
    return None

def _gather_raw_items(extracted_data: dict) -> list[dict]:
    items: list[dict] = []
    inner = extracted_data.get("extracted") or {}

    for m in inner.get("medications") or []:
        items.append({
            "source": "medication_extraction",
            "raw_text": m.get("name", "").strip(),
            "brand": m.get("brand"),
            "dosage": m.get("dosage"),
            "frequency": m.get("frequency"),
        })

    for order in inner.get("orders") or []:
        for item in order.get("items") or []:
            name = item.get("name", "").strip()
            if name:
                items.append({
                    "source": "order_item",
                    "raw_text": name,
                    "order_quantity": item.get("quantity"),
                })

    return items

def _gather_structured_supplements(extracted_data: dict) -> list[dict]:
    inner = extracted_data.get("extracted") or {}
    items: list[dict] = []
    for s in inner.get("supplements") or []:
        name = (s.get("name") or "").strip()
        if not name:
            continue
        items.append({
            "clean_name": name,
            "raw_text": name,
            "brand": s.get("brand"),
            "dosage": s.get("dosage"),
            "dose_mg": s.get("dose_mg"),
            "form": s.get("form"),
            "quantity": s.get("quantity"),
            "order_quantity": s.get("order_quantity") or s.get("quantity_ordered"),
            "frequency": s.get("frequency"),
            "purchase_date": s.get("purchase_date"),
            "started_at": s.get("started_at"),
            "stopped_at": s.get("stopped_at"),
            "source": "supplement_extraction",
        })
    return items

async def _ai_classify_json(system: str, user_content: str) -> list[dict]:
    cached = await get_system_cache("LLM_EXTRACTION", system, task=LLMTask.DOC_SYNC_EXTRACT.value)
    try:
        raw = await llm_generate(
            spec="LLM_EXTRACTION",
            system=system,
            cached_content=cached,
            prompt=user_content,
            json_mode=True,
            task=LLMTask.DOC_SYNC_EXTRACT.value,
        )
        text = raw.strip() if raw else "[]"
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return parsed["items"]
        return []
    except (ValueError, RuntimeError, OSError):
        return []

async def _ai_classify_supplements(items: list[dict]) -> list[dict]:
    if not items:
        return []

    system = """You are a supplement/medication classifier. Given raw items extracted from a health document, return clean supplement structs.

Rules:
- Skip non-health items (shipping, bags, snacks, toiletries, books, gift cards, discounts).
- For each valid item: clean_name, brand, dose_mg (numeric only, null if unknown), form (capsule/tablet/powder/liquid, null if unknown), quantity (null if unknown), frequency (null if unknown), purchase_date (YYYY-MM-DD or null), started_at (YYYY-MM-DD or null), stopped_at (YYYY-MM-DD or null).
- quantity means the total usable supply count across purchased containers: capsules, tablets, softgels, servings, sachets, mL doses, etc. It is NEVER the raw order line count, number of bottles purchased, or cart quantity. If the raw item shows 2 bottles of 60 capsules, return quantity 120. If it only says order_quantity: 1 or 2 and does not show package count, return quantity null.
- purchase_date is the order/receipt/dispense date when shown.
- started_at is the likely date the user began this supply. Infer it from explicit start/opened text, delivery/shipping estimates, shipping status, or ordinary delivery time from purchase_date when needed. Prefer a reasonable human estimate over null.
- stopped_at is only for explicit stop/discontinue/pause/end instructions. Never compute stopped_at from quantity, frequency, or run-out.
- Normalise the name: clean_name is the supplement/medication identity, not a product title. Put manufacturer/label names in brand, not clean_name. Remove dose strengths, serving counts, dosage units, delivery form words, and marketing/benefit phrases from clean_name when they are not the active ingredient identity.
- If raw dosage/dose text is present, use it as source evidence only. Convert to dose_mg where possible; keep mixed or non-mg label dose text in original_dose. Never include dose text in clean_name.
- Return ONLY a JSON array. No markdown.

Return format:
[{"clean_name": "string", "brand": "string|null", "dose_mg": number|null, "original_dose": "string|null", "form": "string|null", "quantity": number|null, "frequency": "string|null", "purchase_date": "YYYY-MM-DD|null", "started_at": "YYYY-MM-DD|null", "stopped_at": "YYYY-MM-DD|null", "is_medication": true|false}]"""
    user_content = "Raw items:\n" + json.dumps(items, indent=2, default=str)
    return await _ai_classify_json(system, user_content)

async def _enrich_supplement_item(item: dict, db: AsyncSession) -> dict:
    name = (item.get("clean_name") or "").strip()
    if not name:
        return item
    if item.get("form") and item.get("dose_mg") and item.get("frequency"):
        return item
    result = await initial_research_service.suggest(name, "supplements", db, limit=1)
    suggestions = result.get("suggestions") or []
    if not suggestions:
        if not item.get("frequency"):
            return {**item, "frequency": "daily"}
        return item
    suggestion = suggestions[0]
    enriched = {**item}
    if not enriched.get("canonical_name") and suggestion.get("canonical"):
        enriched["canonical_name"] = suggestion.get("canonical")
    if not enriched.get("form") and suggestion.get("suggested_form"):
        enriched["form"] = suggestion.get("suggested_form")
    if enriched.get("dose_mg") in (None, "") and suggestion.get("suggested_dose_mg") is not None:
        enriched["dose_mg"] = suggestion.get("suggested_dose_mg")
    if not enriched.get("frequency"):
        enriched["frequency"] = suggestion.get("suggested_frequency") or "daily"
    return enriched

def _gather_raw_lab_metrics(extracted_data: dict) -> list[dict]:
    items: list[dict] = []
    inner = extracted_data.get("extracted") or {}
    for m in inner.get("metrics") or []:
        name = (m.get("name") or "").strip()
        if not name:
            continue
        items.append({
            "raw_name": name,
            "raw_value": m.get("value"),
            "unit": m.get("unit"),
            "reference_range": m.get("reference_range"),
            "flag": m.get("flag"),
            "date": m.get("date"),
        })
    return items

async def _existing_lab_context(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(HealthMetric.metric_type, HealthMetric.record_metadata)
        .where(
            HealthMetric.user_id == user_id,
            HealthMetric.source == "lab_document",
        )
        .distinct()
    )
    canonical: dict[str, set[str]] = {}
    panels: set[str] = set()
    for metric_type, metadata in result.all():
        canonical.setdefault(metric_type, set())
        if isinstance(metadata, dict):
            for alias in metadata.get("aliases") or []:
                if isinstance(alias, str):
                    canonical[metric_type].add(alias.lower())
            panel = metadata.get("panel")
            if isinstance(panel, str) and panel:
                panels.add(panel)
    return {
        "canonical": {k: sorted(v) for k, v in canonical.items()},
        "panels": sorted(panels),
    }

async def _ai_classify_lab_metrics(items: list[dict], existing: dict[str, Any] | None = None) -> list[dict]:
    if not items:
        return []

    existing = existing or {"canonical": {}, "panels": []}

    existing_block = ""
    if existing["canonical"]:
        rows = []
        for canonical_name, aliases in sorted(existing["canonical"].items()):
            alias_str = f" (aliases: {', '.join(aliases)})" if aliases else ""
            rows.append(f"  - {canonical_name}{alias_str}")
        existing_block += "\nUser's existing canonical metric_types — REUSE these when the new entry refers to the same biomarker:\n" + "\n".join(rows) + "\n"
    if existing["panels"]:
        existing_block += "\nUser's existing panels — REUSE when fitting:\n  " + ", ".join(existing["panels"]) + "\n"

    system = """You are a clinical lab metric classifier. For each raw biomarker entry, return a clean struct with:
  - `metric_type`: snake_case canonical name (e.g. "hemoglobin", "ldl_cholesterol")
  - `aliases`: ALL other names the same biomarker is commonly known by — full names, abbreviations, alternative spellings. Examples:
      * Hemoglobin → aliases: ["hgb", "hb", "haemoglobin"]
      * Glycated Hemoglobin → metric_type: "hba1c", aliases: ["a1c", "hemoglobin a1c", "glycohemoglobin", "glycated hemoglobin"]
      * LDL Cholesterol → aliases: ["ldl", "ldl-c"]
    Always include the raw name from the document AND every other reasonable name a clinician would use. Lowercase. This is how we deduplicate across uploads — be generous with aliases.
  - `panel`: short snake_case grouping slug — e.g. "cbc" (complete blood count), "lipid_panel" (cholesterol/triglycerides), "liver_function" (ALT, AST, ALP, GGT, bilirubin, albumin), "kidney_function" (creatinine, egfr, urea), "electrolytes" (sodium, potassium, chloride, calcium, magnesium), "thyroid" (tsh, t3, t4), "diabetes" (glucose, hba1c), "iron_studies" (iron, ferritin, transferrin), "vitamins" (vitamin_d, vitamin_b12, folate), "inflammation" (crp, esr), "coagulation" (inr, pt, aptt), "cardiac" (troponin), "other".
  - `value`: numeric float when possible. If qualitative ("<5", "positive"), set value=null and put the raw in `original_value`.
  - `unit`: as written.
  - `reference_range`, `flag`, `date`: pass through.

Skip non-biomarker entries (notes, headings, comments).

Return ONLY a JSON array. No markdown.

Return format:
[{"metric_type": "snake_case", "aliases": ["..."], "panel": "snake_case", "value": number|null, "original_value": "string|null", "unit": "string|null", "reference_range": "string|null", "flag": "normal|high|low|critical|null", "date": "YYYY-MM-DD|null"}]"""
    user_content = f"{existing_block}\nRaw items:\n" + json.dumps(items, indent=2, default=str)
    return await _ai_classify_json(system, user_content)

async def _has_existing_lab_metric(
    user_id: str,
    metric_type: str,
    recorded_at: datetime,
    source_document_id: UUID,
    db: AsyncSession,
) -> bool:
    result = await db.execute(
        select(HealthMetric.id).where(
            HealthMetric.user_id == user_id,
            HealthMetric.metric_type == metric_type,
            HealthMetric.recorded_at == recorded_at,
            HealthMetric.source == "lab_document",
            HealthMetric.source_document_id == source_document_id,
        )
    )
    return result.scalar_one_or_none() is not None

def _resolve_metric_date(raw_date: str | None, fallback: datetime) -> datetime:
    if raw_date and isinstance(raw_date, str):
        try:
            return parse_iso_date(raw_date)
        except (ValueError, AttributeError):
            pass
    return fallback

def _alias_set(item: dict) -> set[str]:
    out: set[str] = set()
    mt = (item.get("metric_type") or "").strip().lower()
    if mt:
        out.add(mt)
    for alias in item.get("aliases") or []:
        if isinstance(alias, str) and alias.strip():
            out.add(alias.strip().lower())
    return out

def _resolve_canonical(new_aliases: set[str], existing: dict[str, set[str]]) -> tuple[str | None, set[str]]:
    best_match: str | None = None
    best_overlap: int = 0
    for canonical, aliases in existing.items():
        full_set = set(aliases) | {canonical.lower()}
        overlap = len(new_aliases & full_set)
        if overlap > best_overlap:
            best_overlap = overlap
            best_match = canonical
    if best_match is not None:
        merged = set(existing[best_match]) | new_aliases
        merged.discard(best_match.lower())
        return best_match, merged
    return None, new_aliases

def _compute_flag(value: float, reference_range: str | None) -> str | None:
    if not reference_range:
        return None
    ref = reference_range.strip()
    try:
        parts = ref.replace("–", "-").split("-")
        if len(parts) != 2:
            lo_match = _re.match(r"^[<>]?\s*([\d.]+)", ref)
            if lo_match:
                lo = float(lo_match.group(1))
                if ref.strip().startswith("<"):
                    return "high" if value > lo else "normal"
                if ref.strip().startswith(">"):
                    return "low" if value < lo else "normal"
            return None
        lo_str, hi_str = parts
        lo = float(lo_str.strip().lstrip("<>"))
        hi = float(hi_str.strip().lstrip("<>"))
        if value < lo:
            return "low"
        if value > hi:
            return "high"
        return "normal"
    except (ValueError, TypeError):
        return None

async def _promote_lab_metrics(doc: HealthDocument, extracted: dict, db: AsyncSession) -> list[HealthMetric]:
    raw_items = _gather_raw_lab_metrics(extracted)
    if not raw_items:
        return []

    user_id = str(doc.user_id)
    context = await _existing_lab_context(user_id, db)

    classified = await _ai_classify_lab_metrics(raw_items, existing=context)
    if not classified:
        return []
    if not await _document_exists(db, doc):
        return []

    fallback_date = _resolve_date(extracted, doc.recorded_at)

    existing_lookup: dict[str, set[str]] = {k: set(v) for k, v in context["canonical"].items()}

    created: list[HealthMetric] = []
    for item in classified:
        new_aliases = _alias_set(item)
        if not new_aliases:
            continue
        value = item.get("value")
        if value is None:
            continue
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            continue

        canonical, merged_aliases = _resolve_canonical(new_aliases, existing_lookup)
        metric_type = canonical or (item.get("metric_type") or "").strip().lower()
        if not metric_type:
            continue
        existing_lookup[metric_type] = set(merged_aliases) | {a for a in new_aliases if a != metric_type}

        recorded_at = _resolve_metric_date(item.get("date"), fallback_date)
        if await _has_existing_lab_metric(user_id, metric_type, recorded_at, doc.id, db):
            continue

        flag = item.get("flag")
        if not flag:
            flag = _compute_flag(numeric, item.get("reference_range"))

        aliases_list = sorted(a for a in (set(merged_aliases) | new_aliases) if a != metric_type)

        metadata = {
            "aliases": aliases_list or None,
            "panel": (item.get("panel") or "").strip().lower() or None,
            "reference_range": item.get("reference_range"),
            "flag": flag,
            "original_value": item.get("original_value"),
            "document_id": str(doc.id),
        }
        metadata = {k: v for k, v in metadata.items() if v is not None}

        metric = HealthMetric(
            user_id=user_id,
            metric_type=metric_type,
            value=numeric,
            unit=item.get("unit"),
            source="lab_document",
            source_document_id=doc.id,
            recorded_at=recorded_at,
            record_metadata=metadata or None,
        )
        db.add(metric)
        created.append(metric)

    if created:
        if not await _document_exists(db, doc):
            await db.rollback()
            return []
        await db.commit()
        for m in created:
            await db.refresh(m)

    return created

def _resolve_date(extracted_data: dict, fallback: datetime | None) -> datetime:
    raw = extracted_data.get("document_date")
    if raw and isinstance(raw, str):
        try:
            return parse_iso_date(raw)
        except (ValueError, AttributeError):
            pass
    return fallback or datetime.now(timezone.utc)

def _date_or_none(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return parse_iso_date(value)
    except (ValueError, AttributeError):
        return None

def _supplement_notes(item: dict) -> str | None:
    note_parts = []
    if item.get("original_dose"):
        note_parts.append(f"Dose: {item['original_dose']}")
    if item.get("is_medication"):
        note_parts.append("Type: medication")
    return " | ".join(note_parts) or None

def _merge_supplement_row(supp: SupplementStack, item: dict, effective_date: datetime) -> bool:
    changed = False
    canonical_name = item.get("canonical_name") or item.get("clean_name") or supp.supplement_name
    canonical_key = normalise_name(canonical_name)
    if canonical_key and supp.canonical_key != canonical_key:
        supp.canonical_key = canonical_key
        supp.canonical_name = canonical_name
        changed = True
    if not supp.form and item.get("form"):
        supp.form = item.get("form")
        changed = True
    if not supp.brand and item.get("brand"):
        supp.brand = item.get("brand")
        changed = True
    if not supp.frequency and item.get("frequency"):
        supp.frequency = item.get("frequency")
        changed = True
    dose = parse_optional_float(item.get("dose_mg"))
    if supp.dose_mg is None and dose is not None:
        supp.dose_mg = dose
        changed = True
    purchase_date = _date_or_none(item.get("purchase_date")) or effective_date
    previous_started_at = supp.started_at
    started_at = _date_or_none(item.get("started_at")) or purchase_date
    quantity = parse_optional_int(item.get("quantity"))
    is_current_or_newer_supply = not previous_started_at or started_at >= previous_started_at
    if is_current_or_newer_supply:
        supp.purchase_date = purchase_date
        supp.started_at = started_at
        changed = True
    stopped_at = _date_or_none(item.get("stopped_at"))
    if stopped_at and supp.stopped_at != stopped_at:
        supp.stopped_at = stopped_at
        changed = True
    if quantity is not None and is_current_or_newer_supply:
        supp.quantity = quantity
        changed = True

    merged_notes = merge_note_strings(supp.notes, _supplement_notes(item))
    if merged_notes != supp.notes:
        supp.notes = merged_notes
        changed = True
    return changed

async def create_health_document(
    db: AsyncSession,
    *,
    user_id: str | UUID,
    document_type: str,
    file_key: str,
    file_size: int = 0,
    extracted_data: dict | None = None,
    raw_notes: str | None = None,
    recorded_at: datetime | None = None,
    doc_id: _uuid.UUID | None = None,
    document_space: str | None = None,
    directory: str | None = None,
    created_by_user_id: str | UUID | None = None,
    title: str | None = None,
    permissions: dict | None = None,
) -> HealthDocument:

    doc_id = doc_id or _uuid.uuid4()
    resolved_directory = normalize_document_directory(document_type, directory)
    resolved_space = document_space or document_space_for_directory(resolved_directory)
    assert_document_location(resolved_directory, resolved_space)
    payload = extracted_data or {}
    resolved_title = title or payload.get("title") or raw_notes or document_type.replace("_", " ").title()
    doc = HealthDocument(
        id=doc_id,
        user_id=user_id,
        created_by_user_id=created_by_user_id or (None if resolved_space == DOCUMENT_SPACE_SYSTEM else user_id),
        document_space=resolved_space,
        directory=resolved_directory,
        title=resolved_title,
        document_type=document_type,
        file_key=file_key,
        file_size=file_size,
        permissions=permissions or default_permissions(resolved_space),
        extracted_data=payload,
        raw_notes=raw_notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
    )
    db.add(doc)

    async def _gen_thumb():
        try:
            await asyncio.to_thread(
                thumbnail_service.ensure_thumbnail_from_storage,
                file_key, str(doc.user_id), str(doc.id),
            )
        except (OSError, ValueError, RuntimeError):
            logger.exception("Thumbnail generation failed for %s", doc.id)

    spawn(_gen_thumb())

    return doc

async def is_duplicate_file(db: AsyncSession, user_id: str | UUID, file_sha256: str) -> bool:
    result = await db.execute(
        select(HealthDocument.id).where(
            HealthDocument.user_id == user_id,
            HealthDocument.extracted_data["_file_sha256"].astext == file_sha256,
        )
    )
    return result.scalar_one_or_none() is not None

async def _promote_supplements(doc: HealthDocument, extracted: dict, db: AsyncSession) -> list[SupplementStack]:
    structured = _gather_structured_supplements(extracted)
    raw_items = _gather_raw_items(extracted)
    if not raw_items:
        summary = extracted.get("raw_summary", "")
        if summary and not structured:
            raw_items.append({"source": "summary", "raw_text": summary})

    user_id = str(doc.user_id)
    effective_date = _resolve_date(extracted, doc.recorded_at)

    created: list[SupplementStack] = []

    async def _upsert_item(item: dict):
        item = await _enrich_supplement_item(item, db)
        name = item.get("clean_name", "").strip()
        if not name or len(name) < 2:
            return
        if not await _document_exists(db, doc):
            return
        existing = await find_active_duplicate(db, user_id, name, source_document_id=doc.id)
        if existing:
            if _merge_supplement_row(existing, item, effective_date):
                if not await _document_exists(db, doc):
                    await db.rollback()
                    return
                await db.commit()
                await db.refresh(existing)
                created.append(existing)
            return

        quantity = parse_optional_int(item.get("quantity"))
        purchase_date = _date_or_none(item.get("purchase_date")) or effective_date
        started_at = _date_or_none(item.get("started_at")) or purchase_date
        canonical_key = normalise_name(name)

        supp = SupplementStack(
            user_id=user_id,
            supplement_name=name,
            canonical_name=name,
            canonical_key=canonical_key,
            source_document_id=doc.id,
            brand=item.get("brand"),
            form=item.get("form"),
            dose_mg=parse_optional_float(item.get("dose_mg")),
            frequency=item.get("frequency"),
            quantity=quantity,
            purchase_date=purchase_date,
            started_at=started_at,
            stopped_at=_date_or_none(item.get("stopped_at")),
            notes=_supplement_notes(item),
        )
        if not await _document_exists(db, doc):
            await db.rollback()
            return
        db.add(supp)
        await db.commit()
        await db.refresh(supp)
        created.append(supp)

    classified_structured = await _ai_classify_supplements(structured) if structured else []
    for item in (classified_structured or structured):
        await _upsert_item(item)

    classified = await _ai_classify_supplements(raw_items)
    if not await _document_exists(db, doc):
        return created
    for item in classified:
        await _upsert_item(item)

    return created

async def _promote_medications(doc: HealthDocument, extracted: dict, db: AsyncSession) -> list[MedicationStack]:
    inner = extracted.get("extracted") or extracted
    medications = inner.get("medications") or []
    if not medications:
        return []

    user_id = str(doc.user_id)
    effective_date = _resolve_date(extracted, doc.recorded_at)
    created: list[MedicationStack] = []

    for item in medications:
        if not await _document_exists(db, doc):
            return created
        name = (item.get("name") or "").strip()
        if not name or len(name) < 2:
            continue

        med = MedicationStack(
            user_id=user_id,
            medication_name=name,
            canonical_name=name,
            canonical_key=normalise_name(name),
            source_document_id=doc.id,
            brand=item.get("brand"),
            form=item.get("form"),
            dose_mg=parse_optional_float(item.get("dose_mg")),
            quantity=parse_optional_int(item.get("quantity")),
            purchase_date=_date_or_none(item.get("purchase_date")) or effective_date,
            frequency=item.get("frequency") or "daily",
            started_at=_date_or_none(item.get("started_at")) or _date_or_none(item.get("purchase_date")) or effective_date,
            stopped_at=_date_or_none(item.get("stopped_at")),
            prescriber=item.get("prescriber"),
            reason=item.get("reason"),
            prescribed_dose=item.get("dosage"),
            notes=item.get("notes"),
        )
        if not await _document_exists(db, doc):
            await db.rollback()
            return created
        db.add(med)
        await db.commit()
        await db.refresh(med)
        created.append(med)

    return created

async def _promote_diagnoses(doc: HealthDocument, extracted: dict, db: AsyncSession) -> list[DiagnosisList]:
    inner = extracted.get("extracted") or extracted
    diagnoses = inner.get("diagnoses") or []
    if not diagnoses:
        return []

    user_id = str(doc.user_id)
    effective_date = _resolve_date(extracted, doc.recorded_at)
    created: list[DiagnosisList] = []

    for item in diagnoses:
        if not await _document_exists(db, doc):
            return created
        name = (item.get("name") or item.get("condition") or "").strip()
        if not name or len(name) < 2:
            continue

        diag = DiagnosisList(
            user_id=user_id,
            diagnosis_name=name,
            canonical_name=name,
            canonical_key=normalise_name(name),
            source_document_id=doc.id,
            diagnosed_at=_date_or_none(item.get("date")) or effective_date,
            status=item.get("status") or "active",
            severity=item.get("severity"),
            notes=item.get("notes"),
        )
        if not await _document_exists(db, doc):
            await db.rollback()
            return created
        db.add(diag)
        await db.commit()
        await db.refresh(diag)
        created.append(diag)

    return created

async def on_document_created(doc: HealthDocument, db: AsyncSession) -> dict:
    if not await _document_exists(db, doc):
        return _empty_projection()

    extracted = doc.extracted_data or {}
    meta = extracted.get("_meta") if isinstance(extracted.get("_meta"), dict) else {}
    if meta.get("projection_created"):
        return _empty_projection()

    categories = _projection_categories(doc, extracted)
    if not _should_project_document(doc, categories):
        return _empty_projection()
    if "integrations" in categories:
        return _empty_projection()

    supplements = await _promote_supplements(doc, extracted, db)
    if not await _document_exists(db, doc):
        return {"supplements": supplements, "medications": [], "diagnoses": [], "metrics": []}
    medications = await _promote_medications(doc, extracted, db)
    if not await _document_exists(db, doc):
        return {"supplements": supplements, "medications": medications, "diagnoses": [], "metrics": []}
    diagnoses = await _promote_diagnoses(doc, extracted, db)
    if not await _document_exists(db, doc):
        return {"supplements": supplements, "medications": medications, "diagnoses": diagnoses, "metrics": []}

    metrics: list[HealthMetric] = []
    if "lab_results" in categories:
        metrics = await _promote_lab_metrics(doc, extracted, db)

    return {"supplements": supplements, "medications": medications, "diagnoses": diagnoses, "metrics": metrics}
