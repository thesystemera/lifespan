from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import HealthMetric
from services.document_ingest import create_generated_document
from services.document_schemas import EXTRACTED_ARRAY_KEYS, PROVENANCE_USER, stamp_provenance
from services.health_utils import (
    build_research_preview_from_record,
    build_research_preview_from_suggestion,
    merge_note_strings,
    normalise_name,
)
from services.research_seed import initial_research_service

async def lookup_research(
    name: str,
    *,
    category: str,
    find_fn: Callable[[AsyncSession, str], Awaitable[Any]],
    research_fn: Callable[[str, AsyncSession, str], Awaitable[Any]] | None,
    auto_research: bool,
    force: bool,
    user_id: str,
    db: AsyncSession,
) -> Any:
    if auto_research and research_fn is not None:
        result = await research_fn(name, db, user_id, force=force)
        return ("research", result) if result else (None, None)

    result = await find_fn(db, name)
    if result:
        return ("research", result)

    ac = await initial_research_service.suggest(name, category, db, limit=1)
    suggestions = ac.get("suggestions", [])
    if suggestions:
        return ("suggestion", suggestions[0])

    return (None, None)

async def resolve_entity_identity(
    name: str,
    category: str,
    db: AsyncSession,
    find_fn: Callable[[AsyncSession, str], Awaitable[Any]],
    fallback_key: str | None = None,
) -> dict[str, Any]:
    research = await find_fn(db, name)
    if research:
        return {
            "canonical_name": research.canonical_name,
            "canonical_key": normalise_name(research.canonical_name),
            "research_preview": build_research_preview_from_record(research, "research"),
            "identity_source": "research",
        }

    ac = await initial_research_service.suggest(name, category, db, limit=1)
    suggestions = ac.get("suggestions", [])
    if suggestions:
        preview = build_research_preview_from_suggestion(suggestions[0], name)
        canonical_name = preview["canonical_name"]
        return {
            "canonical_name": canonical_name,
            "canonical_key": normalise_name(canonical_name),
            "research_preview": preview,
            "identity_source": "autocomplete_cache",
        }

    return {
        "canonical_name": name,
        "canonical_key": fallback_key or normalise_name(name),
        "research_preview": None,
        "identity_source": "raw_name",
    }

async def entity_research_cascade(
    name: str,
    *,
    category: str,
    find_fn: Callable[[AsyncSession, str], Awaitable[Any]],
    research_fn: Callable[[str, AsyncSession, str], Awaitable[Any]],
    record_formatter: Callable[..., dict],
    name_key: str,
    failed_noun: str,
    notfound_noun: str,
    auto_research: bool,
    user_id: str,
    db: AsyncSession,
) -> dict:
    result = await find_fn(db, name)
    if result:
        return record_formatter(result, source="local_db")

    ac = await initial_research_service.suggest(name, category, db, limit=1)
    suggestions = ac.get("suggestions", [])
    if suggestions:
        top = suggestions[0]
        canonical = top.get("canonical", "")
        ac_result = await find_fn(db, canonical)
        if ac_result:
            return record_formatter(ac_result, source="autocomplete_cache",
                                    matched_query=name, matched_canonical=canonical)
        return {
            "found": True,
            "source": "autocomplete_cache",
            "canonical_name": top.get("canonical"),
            "aliases": top.get("aliases", []),
            "scientific_rating": top.get("scientific_rating"),
            "quick_summary": top.get("quick_summary") or top.get("description"),
            "matched_query": name,
            "in_research_db": top.get("in_research_db", False),
            "note": "Quick match from initial research cache. Not yet in the full research database. Use auto_research=true to trigger a full research run.",
        }

    if auto_research:
        researched = await research_fn(name, db, user_id)
        if researched:
            return record_formatter(researched, source="fresh_research")
        return {
            "found": False,
            name_key: name,
            "source": "research_failed",
            "message": f"Research for this {failed_noun} failed or returned no results.",
        }

    return {
        "found": False,
        name_key: name,
        "source": "not_found",
        "message": f"No research found. The name may be misspelled or this {notfound_noun} hasn't been researched yet. Pass auto_research: true to trigger on-demand research.",
    }

def row_source_document_ids(row) -> list:
    sid = getattr(row, "source_document_id", None)
    return [sid] if sid else []

def merge_source_document_ids(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    seen: set[str] = set()
    merged = []
    for sid in [*(existing.get("source_document_ids") or []), *(incoming.get("source_document_ids") or [])]:
        if not sid:
            continue
        key = str(sid)
        if key in seen:
            continue
        seen.add(key)
        merged.append(sid)
    existing["source_document_ids"] = merged
    if not existing.get("source_document_id") and incoming.get("source_document_id"):
        existing["source_document_id"] = incoming["source_document_id"]

def merge_entity_meta(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    existing["source_count"] += incoming["source_count"]
    existing["original_names"] = sorted(set(existing["original_names"]) | set(incoming["original_names"]))
    merge_source_document_ids(existing, incoming)
    if incoming.get("_created_at") and incoming["_created_at"] > existing.get("_created_at"):
        existing["_created_at"] = incoming["_created_at"]

def fill_missing(existing: dict[str, Any], incoming: dict[str, Any], fields: tuple[str, ...]) -> None:
    for f in fields:
        if existing.get(f) in (None, "") and incoming.get(f) not in (None, ""):
            existing[f] = incoming[f]

def take_earliest(existing: dict[str, Any], incoming: dict[str, Any], field: str) -> None:
    incoming_value = incoming.get(field)
    if incoming_value and (not existing.get(field) or incoming_value < existing[field]):
        existing[field] = incoming_value

def merge_supply_fields(
    existing: dict[str, Any],
    incoming: dict[str, Any],
    *,
    fallback_fields: tuple[str, ...] = (),
    supply_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> None:
    incoming_purchase = incoming.get("purchase_date")
    incoming_started = incoming.get("started_at") or incoming_purchase
    existing_started = existing.get("started_at") or existing.get("purchase_date")
    if not incoming_started:
        return
    if existing_started and incoming_started < existing_started:
        return
    if incoming_purchase:
        existing["purchase_date"] = incoming_purchase
    existing["started_at"] = incoming_started
    if incoming.get("quantity") is not None:
        existing["quantity"] = incoming.get("quantity")
    for f in fallback_fields:
        existing[f] = incoming.get(f) or existing.get(f)
    if supply_fn:
        existing["supply"] = supply_fn(existing)

def merge_research_preview(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    if incoming.get("research_preview") and not existing.get("research_preview"):
        existing["research_preview"] = incoming["research_preview"]

def merge_notes(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    merged = merge_note_strings(existing.get("notes"), incoming.get("notes"))
    if merged != existing.get("notes"):
        existing["notes"] = merged

async def research_preview_map(db: AsyncSession, research_model, canonical_keys) -> dict[str, dict[str, Any]]:
    """Batch quick-data lookup: stored canonical_key -> cached research preview. DB-only (no fuzzy
    resolution, no autocomplete LLM) so read paths trust the identity already on each row."""
    keys = {k for k in canonical_keys if k}
    if not keys:
        return {}
    normalised_col = func.regexp_replace(
        func.regexp_replace(func.lower(research_model.canonical_name), '[^a-z0-9\\s]', '', 'g'),
        '\\s+', ' ', 'g',
    )
    result = await db.execute(select(research_model).where(normalised_col.in_(list(keys))))
    out: dict[str, dict[str, Any]] = {}
    for record in result.scalars().all():
        preview = build_research_preview_from_record(record, "research")
        ckey = normalise_name(record.canonical_name)
        if ckey:
            out.setdefault(ckey, preview)
        for alias in (record.aliases or []):
            akey = normalise_name(alias)
            if akey:
                out.setdefault(akey, preview)
    return out

def group_and_output(
    rows: list,
    *,
    row_dict_fn: Callable[[Any, dict[str, Any] | None], dict[str, Any]],
    group_key_fn: Callable[[Any], str],
    merge_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    preview_map: dict[str, dict[str, Any]] | None = None,
    preview_key_fn: Callable[[Any], str] | None = None,
) -> list[dict[str, Any]]:
    preview_map = preview_map or {}
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = group_key_fn(row)
        preview = preview_map.get(preview_key_fn(row)) if preview_key_fn else None
        entry = row_dict_fn(row, preview)
        if key in groups:
            groups[key] = merge_fn(groups[key], entry)
        else:
            groups[key] = entry
    output = sorted(
        groups.values(),
        key=lambda x: x.get("_created_at") or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    for item in output:
        item.pop("_created_at", None)
    return output

def build_manual_extracted_data(
    *,
    category: str,
    array_key: str,
    item: dict[str, Any],
    recorded_at: datetime,
    raw_summary: str,
    confidence: float = 1.0,
    source: str = "manual",
    extra_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    extracted = {k: [] for k in EXTRACTED_ARRAY_KEYS}
    extracted[array_key] = [item]
    meta = {"source": source, "projection_created": True}
    if extra_meta:
        meta.update(extra_meta)
    return {
        "document_category": category,
        "document_date": recorded_at.strftime("%Y-%m-%d"),
        "confidence": confidence,
        "raw_summary": raw_summary,
        "extracted": extracted,
        "_meta": meta,
    }

def mark_user(row, *fields: str) -> None:
    """Stamp the given fields as user-sourced (highest trust) so research/re-uploads won't overwrite them."""
    if not hasattr(row, "field_provenance"):
        return
    prov = dict(row.field_provenance or {})
    for field in fields:
        prov[field] = PROVENANCE_USER
    row.field_provenance = prov

def apply_field_updates(
    row,
    data,
    direct_fields: tuple[str, ...] = (),
    blankable_fields: tuple[str, ...] = (),
) -> None:
    prov = dict(getattr(row, "field_provenance", None) or {})
    touched = False
    for f in direct_fields:
        value = getattr(data, f, None)
        if value is not None:
            setattr(row, f, value)
            prov[f] = PROVENANCE_USER
            touched = True
    for f in blankable_fields:
        value = getattr(data, f, None)
        if value is not None:
            setattr(row, f, value if value else None)
            prov[f] = PROVENANCE_USER
            touched = True
    if touched and hasattr(row, "field_provenance"):
        row.field_provenance = prov

async def create_tracked_record(
    db: AsyncSession,
    *,
    user_id,
    name: str,
    category: str,
    array_key: str,
    model_cls,
    find_fn: Callable[[AsyncSession, str], Awaitable[Any]],
    item: dict[str, Any],
    field_values: dict[str, Any],
    recorded_at: datetime,
    title_prefix: str,
    raw_summary: str,
    content_md: str,
    raw_notes: str | None = None,
    source: str = "manual",
    confidence: float = 1.0,
    identity: dict[str, Any] | None = None,
):
    if identity is None:
        identity = await resolve_entity_identity(name, category, db, find_fn)
    doc = await create_generated_document(
        db,
        user_id=user_id,
        document_type=category,
        title=f"{title_prefix}: {name}",
        extracted_data=build_manual_extracted_data(
            category=category,
            array_key=array_key,
            item=item,
            recorded_at=recorded_at,
            raw_summary=raw_summary,
            confidence=confidence,
            source=source,
        ),
        content_md=content_md,
        raw_notes=raw_notes,
        recorded_at=recorded_at,
    )
    await db.flush()
    row = model_cls(
        user_id=user_id,
        source_document_id=doc.id,
        canonical_name=identity["canonical_name"],
        canonical_key=identity["canonical_key"],
        field_provenance=stamp_provenance(field_values, PROVENANCE_USER),
        **field_values,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row

async def set_entity_identity(
    db: AsyncSession,
    row,
    *,
    name: str,
    name_attr: str,
    category: str,
    find_fn: Callable[[AsyncSession, str], Awaitable[Any]],
) -> None:
    identity = await resolve_entity_identity(name, category, db, find_fn)
    setattr(row, name_attr, name)
    row.canonical_name = identity["canonical_name"]
    row.canonical_key = identity["canonical_key"]

async def create_metric_record(
    db: AsyncSession,
    *,
    user_id,
    metric_type: str,
    value,
    unit,
    recorded_at: datetime,
    source: str,
    record_metadata: dict[str, Any] | None = None,
    title_prefix: str = "Manual Metric",
    summary_prefix: str = "Manual metric",
):
    doc = await create_generated_document(
        db,
        user_id=user_id,
        document_type="manual_metric",
        title=f"{title_prefix}: {metric_type}",
        extracted_data=build_manual_extracted_data(
            category="manual_metric",
            array_key="metrics",
            item={
                "name": metric_type,
                "value": value,
                "unit": unit,
                "date": recorded_at.strftime("%Y-%m-%d"),
            },
            recorded_at=recorded_at,
            raw_summary=f"{summary_prefix}: {metric_type}",
            source=source,
        ),
        content_md=f"# {title_prefix}: {metric_type}\n\nValue: {value} {unit or ''}".strip(),
        recorded_at=recorded_at,
    )
    await db.flush()
    metadata = dict(record_metadata or {})
    metadata["document_id"] = str(doc.id)
    metric = HealthMetric(
        user_id=user_id,
        metric_type=metric_type,
        value=value,
        unit=unit,
        source=source,
        source_document_id=doc.id,
        recorded_at=recorded_at,
        record_metadata=metadata or None,
    )
    db.add(metric)
    await db.commit()
    await db.refresh(metric)
    return metric