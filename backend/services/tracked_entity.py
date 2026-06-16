from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from services.document_schemas import EXTRACTED_ARRAY_KEYS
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
    """Cascade: auto_research → DB → autocomplete suggestion → None. Returns the research record, suggestion dict, or None."""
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


async def group_and_output(
    rows: list,
    db: AsyncSession,
    identity_fn: Callable[[Any, AsyncSession], Awaitable[dict[str, Any]]],
    row_dict_fn: Callable[[Any, dict[str, Any]], dict[str, Any]],
    group_key_fn: Callable[[Any, dict[str, Any]], str],
    merge_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        identity = await identity_fn(row, db)
        key = group_key_fn(row, identity)
        entry = row_dict_fn(row, identity)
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


def apply_field_updates(
    row,
    data,
    direct_fields: tuple[str, ...] = (),
    blankable_fields: tuple[str, ...] = (),
) -> None:
    for f in direct_fields:
        value = getattr(data, f, None)
        if value is not None:
            setattr(row, f, value)
    for f in blankable_fields:
        value = getattr(data, f, None)
        if value is not None:
            setattr(row, f, value if value else None)
