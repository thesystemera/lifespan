import asyncio
import os
import re as _re
import uuid as _uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import httpx
from google.genai.errors import APIError
from sqlalchemy import delete as sql_delete, event, func, select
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
from db.database import async_session_maker
from models.health_record import HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList
from models.document import HealthDocument
from models.report import HealthReport
from services.document_schemas import (
    PROVENANCE_DEFAULT,
    PROVENANCE_INFERRED,
    PROVENANCE_EXTRACTED,
    PROVENANCE_RESEARCHED,
    PROVENANCE_USER,
    provenance_outranks,
    tracker_field_plan,
)
from services.health_utils import (
    merge_note_strings,
    normalise_name,
    parse_iso_date,
    parse_optional_float,
    parse_optional_int,
)
from services.progress_hub import document_deleted_change_payload, emit_data_changed
from services.suggest_service import suggest_service
from services.tracked_domains import TRACKED_DOMAINS
from services import logger, storage_service, thumbnail_service
settings = get_settings()

_PENDING_DOC_IDS_KEY = "document_lifecycle_pending_ids"

IdentityResolver = Callable[[str, str, AsyncSession, Callable[[AsyncSession, str], Awaitable[Any]]], Awaitable[dict[str, Any]]]
_identity_resolver: IdentityResolver | None = None

def set_identity_resolver(resolver: IdentityResolver) -> None:
    global _identity_resolver
    _identity_resolver = resolver

async def _resolve_identity(kind: str, name: str, db: AsyncSession) -> dict[str, Any]:
    if _identity_resolver is None:
        return {"canonical_name": name, "canonical_key": normalise_name(name), "identity_source": "raw_name"}
    return await _identity_resolver(name, kind, db, TRACKED_DOMAINS[kind]["find_fn"])

@event.listens_for(Session, "after_flush")
def _on_flush(session, _flush_context):
    inserted = [str(obj.id) for obj in session.new if isinstance(obj, HealthDocument)]
    if inserted:
        session.info.setdefault(_PENDING_DOC_IDS_KEY, set()).update(inserted)

@event.listens_for(Session, "after_commit")
def _on_commit(session):
    ids = session.info.pop(_PENDING_DOC_IDS_KEY, None)
    if not ids:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    for doc_id in ids:
        spawn(_process_document(doc_id))

async def _process_document(doc_id: str):
    async with async_session_maker() as db:
        doc = await db.get(HealthDocument, doc_id)
        if doc is None:
            return
        if not await _document_exists(db, doc):
            return
        try:
            await on_document_created(doc, db)
        except (ValueError, RuntimeError, OSError, SQLAlchemyError, httpx.HTTPError, APIError):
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
    deleted = {
        "metrics": 0,
        "metric_snapshots": 0,
        "supplements": 0,
        "medications": 0,
        "diagnoses": 0,
    }

    metric_clause = (
        HealthMetric.user_id == user_id,
        HealthMetric.source_document_id == document_uuid,
    )
    span = (await db.execute(
        select(func.min(HealthMetric.recorded_at), func.max(HealthMetric.recorded_at)).where(*metric_clause)
    )).one()
    result = await db.execute(sql_delete(HealthMetric).where(*metric_clause))
    deleted["metrics"] = result.rowcount or 0

    if deleted["metrics"] and span[0] is not None:
        result = await db.execute(
            sql_delete(MetricSnapshot).where(
                MetricSnapshot.user_id == user_id,
                MetricSnapshot.week_start > span[0] - timedelta(days=7),
                MetricSnapshot.week_start <= span[1],
            )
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

async def _delete_report_row(db: AsyncSession, doc: HealthDocument) -> bool:
    if doc.document_type != "analysis_report":
        return False
    report_id = (doc.extracted_data or {}).get("_report_id")
    if not report_id:
        return False
    result = await db.execute(select(HealthReport).where(
        HealthReport.id == report_id,
        HealthReport.user_id == doc.user_id,
    ))
    report = result.scalar_one_or_none()
    if report is None:
        return False
    await db.delete(report)
    return True

def _remove_thumbnail(user_id: str, doc_id: str) -> None:
    try:
        os.remove(thumbnail_service.get_thumbnail_path(user_id, doc_id))
    except OSError:
        pass

async def delete_health_document(db: AsyncSession, actor_user_id: str | UUID, doc: HealthDocument) -> dict[str, Any]:
    """SSOT document delete: projections, linked report row, the document row, stored file, thumbnail,
    then the data_changed broadcast. Router and chat tools both call this."""
    deleted = await delete_document_projections(db, doc.user_id, doc.id)
    report_deleted = await _delete_report_row(db, doc)
    await db.delete(doc)
    await db.commit()

    await storage_service.delete_file(doc.file_key)
    await asyncio.to_thread(_remove_thumbnail, str(doc.user_id), str(doc.id))

    raw_scopes, changed_models = document_deleted_change_payload(doc, deleted, report_deleted=report_deleted)
    await emit_data_changed(str(actor_user_id), raw_scopes, models=changed_models)
    return {**deleted, "report": report_deleted}

def tracked_active_clause(model_cls):
    """Domain definition of an 'active' tracker row: diagnoses use status, the rest use stopped_at."""
    if model_cls is DiagnosisList:
        return DiagnosisList.status.is_distinct_from("resolved")
    return model_cls.stopped_at.is_(None)

async def find_active_tracked(db: AsyncSession, model_cls, user_id: str | UUID, canonical_key: str):
    """SSOT active-duplicate lookup for supplements/medications/diagnoses — used by both
    manual create (chat + router) and upload promotion. One way to ask 'is this already tracked?'."""
    if not canonical_key:
        return None
    result = await db.execute(
        select(model_cls).where(
            model_cls.user_id == user_id,
            tracked_active_clause(model_cls),
            model_cls.canonical_key == canonical_key,
        )
    )
    return result.scalars().first()

async def _enrich_supplement_item(item: dict, db: AsyncSession) -> dict:
    name = (item.get("name") or "").strip()
    if not name:
        return item
    if item.get("form") and item.get("dose_mg") and item.get("frequency"):
        return item
    prov = dict(item.get("_field_provenance") or {})
    result = await suggest_service.suggest(name, "supplements", db, limit=1)
    suggestions = result.get("suggestions") or []
    if not suggestions:
        if not item.get("frequency"):
            prov["frequency"] = PROVENANCE_DEFAULT
            return {**item, "frequency": "daily", "_field_provenance": prov}
        return item
    suggestion = suggestions[0]
    enriched = {**item}
    if not enriched.get("form") and suggestion.get("suggested_form"):
        enriched["form"] = suggestion.get("suggested_form")
        prov["form"] = PROVENANCE_RESEARCHED
    if enriched.get("dose_mg") in (None, "") and suggestion.get("suggested_dose_mg") is not None:
        enriched["dose_mg"] = suggestion.get("suggested_dose_mg")
        prov["dose_mg"] = PROVENANCE_RESEARCHED
    if not enriched.get("frequency"):
        suggested_freq = suggestion.get("suggested_frequency")
        enriched["frequency"] = suggested_freq or "daily"
        prov["frequency"] = PROVENANCE_RESEARCHED if suggested_freq else PROVENANCE_DEFAULT
    enriched["_field_provenance"] = prov
    return enriched

async def _existing_lab_context(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(
            HealthMetric.metric_type,
            HealthMetric.record_metadata["aliases"],
            HealthMetric.record_metadata["panel"].astext,
        )
        .where(
            HealthMetric.user_id == user_id,
            HealthMetric.source == "lab_document",
        )
        .distinct()
    )
    canonical: dict[str, set[str]] = {}
    panels: set[str] = set()
    for metric_type, aliases, panel in result.all():
        canonical.setdefault(metric_type, set())
        if isinstance(aliases, list):
            for alias in aliases:
                if isinstance(alias, str):
                    canonical[metric_type].add(alias.lower())
        if panel:
            panels.add(panel)
    return {
        "canonical": {k: sorted(v) for k, v in canonical.items()},
        "panels": sorted(panels),
    }

async def _document_lab_metric_keys(user_id: str, source_document_id: UUID, db: AsyncSession) -> set[tuple[str, datetime]]:
    result = await db.execute(
        select(HealthMetric.metric_type, HealthMetric.recorded_at).where(
            HealthMetric.user_id == user_id,
            HealthMetric.source == "lab_document",
            HealthMetric.source_document_id == source_document_id,
        )
    )
    return {(metric_type, recorded_at) for metric_type, recorded_at in result.all()}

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
    inner = extracted.get("extracted") or extracted
    classified = inner.get("metrics") or []
    if not classified:
        return []

    user_id = str(doc.user_id)
    context = await _existing_lab_context(user_id, db)
    if not await _document_exists(db, doc):
        return []

    fallback_date = _resolve_date(extracted, doc.recorded_at)

    existing_lookup: dict[str, set[str]] = {k: set(v) for k, v in context["canonical"].items()}
    existing_keys = await _document_lab_metric_keys(user_id, doc.id, db)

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
        if (metric_type, recorded_at) in existing_keys:
            continue
        existing_keys.add((metric_type, recorded_at))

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

_PROMOTE_COERCE = {"date": _date_or_none, "number": parse_optional_float, "integer": parse_optional_int}

def _registry_row_values(item_type: str, item: dict) -> dict:
    """Tracker column values for an extracted item, derived from the schema registry (SSOT)."""
    out: dict = {}
    for extract_key, column, kind in tracker_field_plan(item_type):
        if extract_key not in item:
            continue
        coerce = _PROMOTE_COERCE.get(kind)
        out[column] = coerce(item[extract_key]) if coerce else item[extract_key]
    return out

def _first_str(item: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""

def _owns_field(row, attr: str) -> bool:
    return (row.field_provenance or {}).get(attr) == PROVENANCE_USER

def _set_attr(row, attr: str, value, source: str) -> bool:
    """Provenance-aware write (Rule 32): fill if empty, else overwrite only with an at-least-as-trusted
    source, so the newest equal-trust document wins while guesses never clobber facts or user edits."""
    if value in (None, ""):
        return False
    prov = dict(row.field_provenance or {})
    existing = getattr(row, attr)
    if existing not in (None, "") and not provenance_outranks(source, prov.get(attr)):
        return False
    if existing == value and prov.get(attr) == source:
        return False
    setattr(row, attr, value)
    prov[attr] = source
    row.field_provenance = prov
    return True

def _merge_supply(row, item: dict, effective_date: datetime) -> bool:
    """Newer-supply-wins merge of purchase_date/started_at/quantity, unless the user owns the timeline.
    Each field still honours provenance; started_at falls back to purchase_date only when neither the
    document nor the extractor gave one."""
    if _owns_field(row, "started_at"):
        return False
    explicit_purchase = _date_or_none(item.get("purchase_date"))
    explicit_start = _date_or_none(item.get("started_at"))
    purchase_date = explicit_purchase or effective_date
    started_at = explicit_start or purchase_date
    if row.started_at and started_at < row.started_at:
        return False
    changed = _set_attr(row, "purchase_date", purchase_date,
                        _item_field_source(item, "purchase_date") if explicit_purchase else PROVENANCE_INFERRED)
    changed |= _set_attr(row, "started_at", started_at,
                         _item_field_source(item, "started_at") if explicit_start else PROVENANCE_INFERRED)
    changed |= _set_attr(row, "quantity", parse_optional_int(item.get("quantity")), _item_field_source(item, "quantity"))
    return changed

def _merge_canonical(row, identity: dict[str, Any]) -> bool:
    """Identity is research-owned: only fill a missing canonical, never overwrite one."""
    if row.canonical_key or not identity.get("canonical_key"):
        return False
    row.canonical_key = identity["canonical_key"]
    row.canonical_name = identity["canonical_name"]
    return True

def _merge_stopped(row, item: dict) -> bool:
    return _set_attr(row, "stopped_at", _date_or_none(item.get("stopped_at")), _item_field_source(item, "stopped_at"))

def _merge_notes_into(row, incoming: str | None) -> bool:
    merged = merge_note_strings(row.notes, incoming)
    if merged != row.notes:
        row.notes = merged
        return True
    return False

def _item_field_source(item: dict, extract_key: str) -> str:
    explicit = (item.get("_field_provenance") or {}).get(extract_key)
    if explicit:
        return explicit
    if extract_key in (item.get("inferred") or []):
        return PROVENANCE_INFERRED
    return PROVENANCE_EXTRACTED

def _merge_tracked_row(kind: str, row, item: dict, effective_date: datetime, identity: dict[str, Any]) -> bool:
    """Provenance-aware merge of an extracted item into an existing tracker row.
    Iterates the schema registry for mergeable fields; each field respects
    provenance precedence (extracted never clobbers user). Supply fields and
    stopped_at use newer-wins; diagnoses use earliest-wins diagnosed_at."""
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]

    changed = _merge_canonical(row, identity)

    for extract_key, column, fkind in tracker_field_plan(kind):
        if column in (name_field, "notes", "quantity"):
            continue
        if fkind == "date":
            continue
        value = item.get(extract_key)
        if fkind == "number":
            value = parse_optional_float(value)
        elif fkind == "integer":
            value = parse_optional_int(value)
        changed |= _set_attr(row, column, value, _item_field_source(item, extract_key))

    if domain["supply"]:
        changed |= _merge_supply(row, item, effective_date)
        changed |= _merge_stopped(row, item)
    else:
        diagnosed_at = _date_or_none(item.get("date"))
        if diagnosed_at and (not row.diagnosed_at or diagnosed_at < row.diagnosed_at):
            changed |= _set_attr(row, "diagnosed_at", diagnosed_at, _item_field_source(item, "date"))
        changed |= _set_attr(row, "resolved_at", _date_or_none(item.get("resolved_at")), _item_field_source(item, "resolved_at"))

    changed |= _merge_notes_into(row, item.get("notes"))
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
    file_sha256: str | None = None,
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
        file_sha256=file_sha256,
        permissions=permissions or default_permissions(resolved_space),
        extracted_data=payload,
        raw_notes=raw_notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
    )
    db.add(doc)

    async def _gen_thumb():
        try:
            await thumbnail_service.ensure_thumbnail(
                file_key, str(doc.user_id), str(doc.id),
                read_bytes=storage_service.read_bytes_or_none,
            )
        except (OSError, ValueError, RuntimeError):
            logger.exception("Thumbnail generation failed for %s", doc.id)

    spawn(_gen_thumb())

    return doc

async def is_duplicate_file(db: AsyncSession, user_id: str | UUID, file_sha256: str) -> bool:
    result = await db.execute(
        select(HealthDocument.id).where(
            HealthDocument.user_id == user_id,
            HealthDocument.file_sha256 == file_sha256,
        ).limit(1)
    )
    return result.first() is not None

async def _find_existing_tracked(db: AsyncSession, model_cls, user_id: str, identity: dict[str, Any], name: str):
    keys = [identity.get("canonical_key"), normalise_name(name)]
    for key in dict.fromkeys(k for k in keys if k):
        existing = await find_active_tracked(db, model_cls, user_id, key)
        if existing is not None:
            return existing
    return None

async def _promote_tracked(
    doc: HealthDocument,
    extracted: dict,
    db: AsyncSession,
    *,
    array_key: str,
    model_cls,
    name_keys: tuple[str, ...],
    build_new,
    merge_existing,
    enrich=None,
) -> list:
    """SSOT promotion: extracted array -> tracker rows. One path for supplements, medications,
    diagnoses — resolve canonical identity first (research -> suggest -> raw, same resolver as manual
    create), dedup on that key or the raw name key (merge into the active row) else insert. Per-domain
    build/merge/enrich are parameters; columns derive from the schema registry."""
    inner = extracted.get("extracted") or extracted
    items = inner.get(array_key) or []
    if not items:
        return []
    user_id = str(doc.user_id)
    effective_date = _resolve_date(extracted, doc.recorded_at)
    created: list = []
    for raw in items:
        if not await _document_exists(db, doc):
            return created
        name = _first_str(raw, name_keys)
        if not name or len(name) < 2:
            continue
        item = await enrich(raw, db) if enrich else raw
        identity = await _resolve_identity(array_key, name, db)
        existing = await _find_existing_tracked(db, model_cls, user_id, identity, name)
        if existing is not None:
            if merge_existing(existing, item, effective_date, identity):
                if not await _document_exists(db, doc):
                    await db.rollback()
                    return created
                await db.commit()
                await db.refresh(existing)
                created.append(existing)
                logger.document("promote %s: merged '%s' into existing %s", array_key, name, existing.id)
            else:
                logger.document("promote %s: '%s' already current, no change", array_key, name)
            continue
        row = build_new(user_id, name, item, doc, effective_date, identity)
        if not await _document_exists(db, doc):
            await db.rollback()
            return created
        db.add(row)
        await db.commit()
        await db.refresh(row)
        created.append(row)
        logger.document("promote %s: created '%s' (%s)", array_key, name, row.id)
    return created

def _build_tracked_row(
    kind: str,
    user_id: str,
    name: str,
    item: dict,
    doc: HealthDocument,
    effective_date: datetime,
    identity: dict[str, Any],
):
    """Build a new tracker row from an extracted item. Columns derive from the schema
    registry; defaults and provenance come from the domain config. All three domains
    (supplements/medications/diagnoses) flow through this one function."""
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]

    cols = _registry_row_values(kind, item)
    prov = {
        column: _item_field_source(item, extract_key)
        for extract_key, column, _kind in tracker_field_plan(kind)
        if cols.get(column) not in (None, "")
    }
    cols[name_field] = name
    prov[name_field] = PROVENANCE_EXTRACTED

    for col, value_source, provenance in domain.get("build_defaults", []):
        if cols.get(col) is not None:
            continue
        if value_source == "__effective_date__":
            value = effective_date
        elif value_source.startswith("__field:"):
            value = cols.get(value_source.removeprefix("__field:").removesuffix("__"))
        else:
            value = value_source
        if value is None:
            continue
        cols[col] = value
        prov[col] = provenance or PROVENANCE_DEFAULT

    cols["notes"] = item.get("notes")

    return domain["model"](
        user_id=user_id,
        source_document_id=doc.id,
        canonical_name=identity.get("canonical_name") or name,
        canonical_key=identity.get("canonical_key") or normalise_name(name),
        field_provenance=prov,
        **cols,
    )

_BUILDERS = {kind: lambda *a, k=kind: _build_tracked_row(k, *a) for kind in TRACKED_DOMAINS}
_MERGERS = {kind: lambda *a, k=kind: _merge_tracked_row(k, *a) for kind in TRACKED_DOMAINS}
_ENRICHERS = {
    "supplements": _enrich_supplement_item,
}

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

    result = {"supplements": [], "medications": [], "diagnoses": [], "metrics": []}

    for kind, domain in TRACKED_DOMAINS.items():
        if not await _document_exists(db, doc):
            return result
        name_keys = ("name", "condition") if kind == "diagnoses" else ("name",)
        rows = await _promote_tracked(
            doc, extracted, db,
            array_key=kind, model_cls=domain["model"], name_keys=name_keys,
            build_new=_BUILDERS[kind], merge_existing=_MERGERS[kind],
            enrich=_ENRICHERS.get(kind),
        )
        result[kind] = rows

    if not await _document_exists(db, doc):
        return result

    if "lab_results" in categories:
        result["metrics"] = await _promote_lab_metrics(doc, extracted, db)

    return result