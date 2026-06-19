from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from db.database import get_db
from models.health_record import (
    HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList,
)
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.health_utils import (
    compute_flag_valence,
    compute_supply_status,
    fetch_user_norms_by_series,
    format_snapshot_flag_details,
    get_user_demographics,
    normalise_name,
    resolve_age_bracket,
)
from services.metric_lens import primary_series_key, series_keys_for
from services.dashboard_cpu import metric_rows_to_output
from services.metric_normalizer import METRIC_ROW_COLUMNS, normalize_metrics_data
from services.nuggets import build_nuggets
from services.scorecard import compute_scorecard
from services.document_schemas import (
    EXTRACTED_ITEM_SCHEMAS,
    assert_registry_matches_model,
    assert_request_model,
    collect_values,
    manual_create_item,
    tracker_field_values,
    tracker_merge_fill_columns,
    update_field_split,
)
from services.research_supplement import find_canonical, get_or_research
from services.research_medication import find_canonical as find_canonical_medication, get_or_research as get_or_research_medication
from services.research_diagnosis import find_canonical as find_canonical_diagnosis, get_or_research as get_or_research_diagnosis
from services.document_sync import find_active_tracked
from services.tracked_entity import (
    apply_field_updates,
    create_metric_record,
    create_tracked_record,
    fill_missing,
    group_and_output,
    lookup_research,
    mark_user,
    merge_entity_meta,
    merge_notes,
    merge_research_preview,
    merge_supply_fields,
    research_preview_map,
    resolve_entity_identity,
    row_source_document_ids,
    set_entity_identity,
    take_earliest,
)

async def _research_endpoint(
    name: str,
    *,
    category: str,
    label: str,
    find_fn,
    research_fn,
    auto_research: bool,
    force: bool,
    user_id: str,
    db: AsyncSession,
) -> "ResearchOut":
    kind, result = await lookup_research(
        name,
        category=category,
        find_fn=find_fn,
        research_fn=research_fn,
        auto_research=auto_research,
        force=force,
        user_id=user_id,
        db=db,
    )
    if kind == "research":
        out = ResearchOut.model_validate(result)
        if out.scientific_rating:
            out.rating_source = "research"
        return out
    if kind == "suggestion":
        return ResearchOut(
            canonical_name=result.get("canonical") or name,
            aliases=result.get("aliases") or [],
            scientific_rating=result.get("scientific_rating"),
            rating_source=result.get("rating_source"),
            quick_summary=result.get("quick_summary") or result.get("description") or "",
        )
    detail = f"Could not research this {label}" if auto_research else f"No cached research for this {label}"
    raise HTTPException(status_code=404, detail=detail)

router = APIRouter(prefix="/health", tags=["health data"])

async def _reject_active_duplicate(db: AsyncSession, model_cls, user_id, identity: dict, name_attr: str) -> None:
    """SSOT manual-create dedup for supplements/medications/diagnoses: 409 if an active row already exists."""
    existing = await find_active_tracked(db, model_cls, user_id, identity["canonical_key"])
    if existing:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"'{getattr(existing, name_attr)}' is already in your active record. Edit it instead.",
                "existing_id": str(existing.id),
                "existing_name": getattr(existing, name_attr),
            },
        )

TRACKED_SCHEMA_KEYS = {
    "supplements": "supplements",
    "medications": "medications",
    "diagnoses": "diagnoses",
}

@router.get("/tracked-schemas")
async def tracked_schemas():
    return {
        domain: {
            "extracted_key": extracted_key,
            "fields": EXTRACTED_ITEM_SCHEMAS[extracted_key],
        }
        for domain, extracted_key in TRACKED_SCHEMA_KEYS.items()
    }

class MetricCreate(BaseModel):
    metric_type: str
    value: float
    unit: Optional[str] = None
    source: Optional[str] = "manual"
    recorded_at: datetime
    record_metadata: Optional[dict] = None

class MetricOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    metric_type: str
    value: float
    unit: Optional[str]
    source: Optional[str]
    source_document_id: Optional[UUID] = None
    recorded_at: datetime
    record_metadata: Optional[dict]

@router.post("/metrics", response_model=MetricOut, status_code=201)
async def create_metric(
    data: MetricCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    metric = await create_metric_record(
        db,
        user_id=current_user.id,
        metric_type=data.metric_type,
        value=data.value,
        unit=data.unit,
        recorded_at=data.recorded_at,
        source=data.source,
        record_metadata=data.record_metadata or {},
    )
    return metric

@router.get("/metrics", response_model=list[MetricOut])
async def list_metrics(
    metric_type: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(*METRIC_ROW_COLUMNS).where(HealthMetric.user_id == current_user.id)
    if metric_type:
        query = query.where(HealthMetric.metric_type == metric_type)
    query = query.order_by(HealthMetric.recorded_at.desc())
    result = await db.execute(query)
    rows = await fetch_all_tuples(result)
    return await run_cpu_bound(metric_rows_to_output, rows)

@router.get("/scorecard")
async def get_scorecard(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await compute_scorecard(str(current_user.id), db)

@router.get("/metrics/summary")
async def metrics_summary(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = (
        select(
            HealthMetric.metric_type,
            func.count().label("count"),
            func.avg(HealthMetric.value).label("avg"),
            func.min(HealthMetric.value).label("min"),
            func.max(HealthMetric.value).label("max"),
        )
        .where(HealthMetric.user_id == current_user.id)
        .group_by(HealthMetric.metric_type)
    )
    result = await db.execute(query)
    rows = result.all()
    return [
        {
            "metric_type": row.metric_type,
            "count": row.count,
            "avg": float(row.avg) if row.avg else None,
            "min": float(row.min) if row.min else None,
            "max": float(row.max) if row.max else None,
        }
        for row in rows
    ]

@router.get("/norms")
async def get_metric_norms(
    metric_types: Optional[str] = Query(None, description="Comma-separated metric types. Omit for all in user's data."),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    demographics = await get_user_demographics(db, current_user.id)
    age = demographics["age"]
    sex = demographics["sex"]

    if not age:
        return {"norms": {}, "message": "Age not found. Chat with the AI to set your demographics."}

    bracket = resolve_age_bracket(age)

    if metric_types:
        seed_types = [t.strip() for t in metric_types.split(",")]
    else:
        result = await db.execute(
            select(HealthMetric.metric_type).where(HealthMetric.user_id == current_user.id).distinct()
        )
        seed_types = sorted(set(r[0] for r in result.all()))

    if not seed_types:
        return {"norms": {}, "age": age, "sex": sex, "age_bracket": bracket}

    series_list: list[str] = []
    seen: set[str] = set()
    for seed in seed_types:
        for sk in series_keys_for(seed):
            if sk and sk not in seen:
                seen.add(sk)
                series_list.append(sk)

    norms_out = await fetch_user_norms_by_series(db, current_user.id)
    for seed in seed_types:
        primary = primary_series_key(seed)
        if seed != primary and primary in norms_out and seed not in norms_out:
            norms_out[seed] = norms_out[primary]

    return {
        "age": age,
        "sex": sex,
        "age_bracket": bracket,
        "total_metrics": len(series_list),
        "norms": norms_out,
    }

@router.get("/metrics/correlation")
async def metrics_correlation(
    days: int = Query(3650, ge=30, le=3650),
    smooth: int = Query(30, ge=1, le=90),
    metric_types: Optional[str] = Query(None, description="Comma-separated metric types to include. Omit for all."),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    types_filter = [t.strip() for t in metric_types.split(",") if t.strip()] if metric_types else None
    query = (
        select(*METRIC_ROW_COLUMNS)
        .where(
            HealthMetric.user_id == current_user.id,
            HealthMetric.recorded_at >= cutoff,
        )
        .order_by(HealthMetric.recorded_at.asc())
    )
    if types_filter:
        query = query.where(HealthMetric.metric_type.in_(types_filter))
    result = await db.execute(query)
    rows = await fetch_all_tuples(result)
    norms = await fetch_user_norms_by_series(db, current_user.id)
    return await run_cpu_bound(
        normalize_metrics_data, rows,
        smooth_days=smooth, metric_types=types_filter, norms=norms,
    )

@router.get("/metrics/anomalies")
async def metrics_anomalies(
    days: int = Query(365, ge=1, le=3650),
    min_distance: float = Query(0.08, ge=0.02, le=0.50),
    limit: int = Query(15, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    total = (await db.execute(
        select(func.count()).where(
            MetricSnapshot.user_id == current_user.id,
            MetricSnapshot.embedding.isnot(None),
        )
    )).scalar() or 0

    if total < 4:
        return {"anomalies": [], "baseline_weeks": total, "ready": False}

    rows = (await db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.user_id == current_user.id,
            MetricSnapshot.distance_from_baseline >= min_distance,
            MetricSnapshot.week_start >= cutoff,
        ).order_by(MetricSnapshot.distance_from_baseline.desc()).limit(limit)
    )).scalars().all()

    anomalies = []
    anomaly_dates = set()
    for snap in rows:
        valence = compute_flag_valence(snap.flags)
        entry = {
            "week_start": snap.week_start.strftime("%Y-%m-%d"),
            "distance": round(snap.distance_from_baseline, 4),
            "flags": list(snap.flags.keys()) if snap.flags else [],
            "flag_details": format_snapshot_flag_details(snap.flags),
            "summary": snap.summary_text,
            "valence": valence,
        }
        anomaly_dates.add(entry["week_start"])
        if snap.similar_to:
            entry["similar_to_week"] = snap.similar_to.get("week_start")
            entry["pattern_similarity"] = snap.similar_to.get("similarity")
        anomalies.append(entry)

    all_rows = (await db.execute(
        select(MetricSnapshot.week_start, MetricSnapshot.distance_from_baseline)
        .where(
            MetricSnapshot.user_id == current_user.id,
            MetricSnapshot.week_start >= cutoff,
        ).order_by(MetricSnapshot.week_start.asc())
    )).all()

    date_valence = {a["week_start"]: a["valence"] for a in anomalies}

    timeline = [{
        "date": row[0].strftime("%Y-%m-%d"),
        "distance": round(row[1], 4) if row[1] else 0.0,
        "valence": date_valence.get(row[0].strftime("%Y-%m-%d")),
    } for row in all_rows]

    return {
        "anomalies": anomalies,
        "timeline": timeline,
        "baseline_weeks": total,
        "days": days,
        "ready": True,
    }

@router.get("/nuggets")
async def health_nuggets(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await build_nuggets(str(current_user.id), db)

class SupplementCreate(BaseModel):
    supplement_name: str
    brand: Optional[str] = None
    ingredients: Optional[list[dict]] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    started_at: Optional[datetime] = None
    stopped_at: Optional[datetime] = None
    notes: Optional[str] = None

class SupplementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    supplement_name: str
    canonical_name: Optional[str] = None
    canonical_key: Optional[str] = None
    field_provenance: Optional[dict] = None
    source_document_id: Optional[UUID] = None
    source_document_ids: list[UUID] = Field(default_factory=list)
    brand: Optional[str] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    supply: Optional[dict] = None
    research_preview: Optional[dict] = None
    source_count: int = 1
    original_names: list[str] = Field(default_factory=list)
    started_at: Optional[datetime] = None
    stopped_at: Optional[datetime] = None
    notes: Optional[str] = None

# ── Generic tracked-entity read/output pipeline ──
# Rule 27: supplements/medications/diagnoses are three names for ONE process.
# These 6 functions replace 15 per-domain forks (pkey×3, group_key×3, supply×2,
# row_dict×3, merge×3, output×3). All three domains flow through the same engine
# keyed by kind + TRACKED_DOMAINS config.

from services.tracked_domains import TRACKED_DOMAINS

def _tracked_pkey(row, name_field: str) -> str:
    return row.canonical_key or normalise_name(getattr(row, name_field))

def _tracked_supply(entry: dict[str, Any], domain: dict) -> dict[str, Any]:
    return compute_supply_status(
        quantity=entry.get("quantity"),
        purchase_date=entry.get("purchase_date"),
        started_at=entry.get("started_at"),
        frequency=entry.get("frequency"),
        default_daily=domain.get("default_daily", False),
        provenance=entry.get("field_provenance"),
    )

def _tracked_group_key(row, name_field: str, domain: dict) -> str:
    if not domain["active_py"](row):
        return f"{domain['inactive_prefix']}:{row.id}"
    return _tracked_pkey(row, name_field) or str(row.id)

def _tracked_row_dict(row, domain: dict, preview: dict[str, Any] | None) -> dict[str, Any]:
    name_field = domain["name_field"]
    entry: dict[str, Any] = {
        "id": row.id,
        name_field: getattr(row, name_field),
        "canonical_name": row.canonical_name or getattr(row, name_field),
        "canonical_key": _tracked_pkey(row, name_field),
        "field_provenance": row.field_provenance or {},
        "source_document_id": row.source_document_id,
        "source_document_ids": row_source_document_ids(row),
        "research_preview": preview,
        "source_count": 1,
        "original_names": [getattr(row, name_field)],
        "notes": row.notes,
        "_created_at": row.created_at,
    }
    for col in domain.get("output_fields", ()):
        value = getattr(row, col, None)
        if col == "dose_mg" and value is not None:
            value = float(value)
        entry[col] = value
    if domain["supply"]:
        entry["supply"] = _tracked_supply(entry, domain)
    return entry

def _merge_tracked_entries(kind: str, existing: dict[str, Any], incoming: dict[str, Any], domain: dict) -> dict[str, Any]:
    merge_entity_meta(existing, incoming)
    fill_missing(existing, incoming, tracker_merge_fill_columns(kind))
    if domain["supply"]:
        merge_supply_fields(existing, incoming, supply_fn=lambda e: _tracked_supply(e, domain))
    else:
        take_earliest(existing, incoming, "diagnosed_at")
    merge_research_preview(existing, incoming)
    merge_notes(existing, incoming)
    return existing

async def _tracked_output(kind: str, rows: list, db: AsyncSession) -> list[dict[str, Any]]:
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]
    research_model = domain["research"]["model"]
    previews = await research_preview_map(db, research_model, {_tracked_pkey(r, name_field) for r in rows})
    return group_and_output(
        rows,
        row_dict_fn=lambda r, p: _tracked_row_dict(r, domain, p),
        group_key_fn=lambda r: _tracked_group_key(r, name_field, domain),
        merge_fn=lambda e, i: _merge_tracked_entries(kind, e, i, domain),
        preview_map=previews,
        preview_key_fn=lambda r: _tracked_pkey(r, name_field),
    )

@router.post("/supplements", response_model=SupplementOut, status_code=201)
async def create_supplement(
    data: SupplementCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "supplements"
    domain = TRACKED_DOMAINS[kind]
    identity = await resolve_entity_identity(data.supplement_name, kind, db, domain["find_fn"])
    await _reject_active_duplicate(db, domain["model"], current_user.id, identity, domain["name_field"])

    recorded_at = data.started_at or data.purchase_date or datetime.now(timezone.utc)
    values = collect_values(kind, "create", data)
    supp = await create_tracked_record(
        db,
        user_id=current_user.id,
        name=data.supplement_name,
        category=domain["category"],
        array_key=kind,
        model_cls=domain["model"],
        find_fn=domain["find_fn"],
        identity=identity,
        item=manual_create_item(kind, values),
        field_values=tracker_field_values(kind, values),
        recorded_at=recorded_at,
        title_prefix=f"Manual {domain['title_prefix']}",
        raw_summary=f"Manual {domain['noun']}: {data.supplement_name}",
        content_md=f"# Manual {domain['title_prefix']}: {data.supplement_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
    )
    out = await _tracked_output(kind, [supp], db)
    return out[0]

@router.get("/supplements", response_model=list[SupplementOut])
async def list_supplements(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["supplements"]
    result = await db.execute(
        select(domain["model"])
        .where(domain["model"].user_id == current_user.id)
        .order_by(domain["model"].created_at.desc())
    )
    return await _tracked_output("supplements", list(result.scalars().all()), db)

class SupplementUpdate(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    supplement_name: Optional[str] = None
    brand: Optional[str] = None
    ingredients: Optional[list[dict]] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    started_at: Optional[datetime] = None
    notes: Optional[str] = None
    stopped_at: Optional[datetime] = None
    restart: Optional[bool] = None

@router.put("/supplements/{supplement_id}", response_model=SupplementOut)
async def update_supplement(
    supplement_id: UUID,
    data: SupplementUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "supplements"
    domain = TRACKED_DOMAINS[kind]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == supplement_id,
            domain["model"].user_id == current_user.id,
        )
    )
    supp = result.scalar_one_or_none()
    if not supp:
        raise HTTPException(status_code=404, detail="Supplement not found")

    if data.restart:
        supp.stopped_at = None
        mark_user(supp, "stopped_at")
    elif data.stopped_at is not None:
        supp.stopped_at = data.stopped_at
        mark_user(supp, "stopped_at")
    if data.supplement_name is not None:
        await set_entity_identity(db, supp, name=data.supplement_name, name_attr=domain["name_field"], category=kind, find_fn=domain["find_fn"])
    direct_fields, blankable_fields = update_field_split(kind, blankable=domain["update_blankable"], skip={domain["name_field"], "stopped_at", "restart"})
    apply_field_updates(supp, data, direct_fields=direct_fields, blankable_fields=blankable_fields)

    await db.commit()
    await db.refresh(supp)
    out = await _tracked_output(kind, [supp], db)
    return out[0]

@router.delete("/supplements/{supplement_id}")
async def delete_supplement(
    supplement_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["supplements"]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == supplement_id,
            domain["model"].user_id == current_user.id,
        )
    )
    supp = result.scalar_one_or_none()
    if not supp:
        raise HTTPException(status_code=404, detail="Supplement not found")

    await db.delete(supp)
    await db.commit()
    return {"deleted": True}

class ResearchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    canonical_name: str
    aliases: Optional[list] = None
    scientific_rating: Optional[str] = None
    rating_source: Optional[str] = None
    quick_summary: Optional[str] = None
    benefits: Optional[list] = None
    formulations: Optional[list] = None
    mechanism: Optional[str] = None
    typical_dosage: Optional[str] = None
    safety: Optional[str] = None
    interactions: Optional[str] = None
    research_quality: Optional[str] = None
    summary: Optional[str] = None
    sources: Optional[list] = None
    researched_at: Optional[datetime] = None

@router.get("/supplements/research/{name:path}", response_model=ResearchOut)
async def get_supplement_research(
    name: str,
    auto_research: bool = Query(False),
    force: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    return await _research_endpoint(
        name, category="supplements", label="supplement",
        find_fn=find_canonical, research_fn=get_or_research,
        auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
    )

class MedicationCreate(BaseModel):
    medication_name: str
    brand: Optional[str] = None
    ingredients: Optional[list[dict]] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    started_at: Optional[datetime] = None
    prescriber: Optional[str] = None
    prescribed_dose: Optional[str] = None
    reason: Optional[str] = None
    stopped_at: Optional[datetime] = None
    notes: Optional[str] = None

class MedicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    medication_name: str
    canonical_name: Optional[str] = None
    canonical_key: Optional[str] = None
    field_provenance: Optional[dict] = None
    source_document_id: Optional[UUID] = None
    source_document_ids: list[UUID] = Field(default_factory=list)
    brand: Optional[str] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    prescriber: Optional[str] = None
    prescribed_dose: Optional[str] = None
    reason: Optional[str] = None
    supply: Optional[dict] = None
    research_preview: Optional[dict] = None
    source_count: int = 1
    original_names: list[str] = Field(default_factory=list)
    started_at: Optional[datetime] = None
    stopped_at: Optional[datetime] = None
    notes: Optional[str] = None

class MedicationUpdate(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    medication_name: Optional[str] = None
    brand: Optional[str] = None
    ingredients: Optional[list[dict]] = None
    form: Optional[str] = None
    delivery_format: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    started_at: Optional[datetime] = None
    prescriber: Optional[str] = None
    prescribed_dose: Optional[str] = None
    reason: Optional[str] = None
    notes: Optional[str] = None
    stopped_at: Optional[datetime] = None
    restart: Optional[bool] = None

@router.post("/medications", response_model=MedicationOut, status_code=201)
async def create_medication(
    data: MedicationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "medications"
    domain = TRACKED_DOMAINS[kind]
    identity = await resolve_entity_identity(data.medication_name, kind, db, domain["find_fn"])
    await _reject_active_duplicate(db, domain["model"], current_user.id, identity, domain["name_field"])

    recorded_at = data.started_at or data.purchase_date or datetime.now(timezone.utc)
    values = collect_values(kind, "create", data)
    med = await create_tracked_record(
        db,
        user_id=current_user.id,
        name=data.medication_name,
        category=domain["category"],
        array_key=kind,
        model_cls=domain["model"],
        find_fn=domain["find_fn"],
        identity=identity,
        item=manual_create_item(kind, values),
        field_values=tracker_field_values(kind, values),
        recorded_at=recorded_at,
        title_prefix=f"Manual {domain['title_prefix']}",
        raw_summary=f"Manual {domain['noun']}: {data.medication_name}",
        content_md=f"# Manual {domain['title_prefix']}: {data.medication_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
    )
    out = await _tracked_output(kind, [med], db)
    return out[0]

@router.get("/medications", response_model=list[MedicationOut])
async def list_medications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["medications"]
    result = await db.execute(
        select(domain["model"])
        .where(domain["model"].user_id == current_user.id)
        .order_by(domain["model"].created_at.desc())
    )
    return await _tracked_output("medications", list(result.scalars().all()), db)

@router.put("/medications/{medication_id}", response_model=MedicationOut)
async def update_medication(
    medication_id: UUID,
    data: MedicationUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "medications"
    domain = TRACKED_DOMAINS[kind]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == medication_id,
            domain["model"].user_id == current_user.id,
        )
    )
    med = result.scalar_one_or_none()
    if not med:
        raise HTTPException(status_code=404, detail="Medication not found")

    if data.restart:
        med.stopped_at = None
        mark_user(med, "stopped_at")
    elif data.stopped_at is not None:
        med.stopped_at = data.stopped_at
        mark_user(med, "stopped_at")
    if data.medication_name is not None:
        await set_entity_identity(db, med, name=data.medication_name, name_attr=domain["name_field"], category=kind, find_fn=domain["find_fn"])
    direct_fields, blankable_fields = update_field_split(kind, blankable=domain["update_blankable"], skip={domain["name_field"], "stopped_at", "restart"})
    apply_field_updates(med, data, direct_fields=direct_fields, blankable_fields=blankable_fields)

    await db.commit()
    await db.refresh(med)
    out = await _tracked_output(kind, [med], db)
    return out[0]

@router.delete("/medications/{medication_id}")
async def delete_medication(
    medication_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["medications"]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == medication_id,
            domain["model"].user_id == current_user.id,
        )
    )
    med = result.scalar_one_or_none()
    if not med:
        raise HTTPException(status_code=404, detail="Medication not found")

    await db.delete(med)
    await db.commit()
    return {"deleted": True}

@router.get("/medications/research/{name:path}", response_model=ResearchOut)
async def get_medication_research(
    name: str,
    auto_research: bool = Query(False),
    force: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    return await _research_endpoint(
        name, category="medications", label="medication",
        find_fn=find_canonical_medication, research_fn=get_or_research_medication,
        auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
    )

class DiagnosisCreate(BaseModel):
    diagnosis_name: str
    diagnosed_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    notes: Optional[str] = None

class DiagnosisOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    diagnosis_name: str
    canonical_name: Optional[str] = None
    canonical_key: Optional[str] = None
    field_provenance: Optional[dict] = None
    source_document_id: Optional[UUID] = None
    source_document_ids: list[UUID] = Field(default_factory=list)
    diagnosed_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    research_preview: Optional[dict] = None
    source_count: int = 1
    original_names: list[str] = Field(default_factory=list)
    notes: Optional[str] = None

class DiagnosisUpdate(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    diagnosis_name: Optional[str] = None
    diagnosed_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    notes: Optional[str] = None

@router.post("/diagnoses", response_model=DiagnosisOut, status_code=201)
async def create_diagnosis(
    data: DiagnosisCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "diagnoses"
    domain = TRACKED_DOMAINS[kind]
    identity = await resolve_entity_identity(data.diagnosis_name, kind, db, domain["find_fn"])
    await _reject_active_duplicate(db, domain["model"], current_user.id, identity, domain["name_field"])

    recorded_at = data.diagnosed_at or datetime.now(timezone.utc)
    values = collect_values(kind, "create", data)
    values["diagnosed_at"] = recorded_at
    values["status"] = data.status or "active"
    diag = await create_tracked_record(
        db,
        user_id=current_user.id,
        name=data.diagnosis_name,
        category=domain["category"],
        array_key=kind,
        model_cls=domain["model"],
        find_fn=domain["find_fn"],
        identity=identity,
        item=manual_create_item(kind, values),
        field_values=tracker_field_values(kind, values),
        recorded_at=recorded_at,
        title_prefix=f"Manual {domain['title_prefix']}",
        raw_summary=f"Manual {domain['noun']}: {data.diagnosis_name}",
        content_md=f"# Manual {domain['title_prefix']}: {data.diagnosis_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
    )
    out = await _tracked_output(kind, [diag], db)
    return out[0]

@router.get("/diagnoses", response_model=list[DiagnosisOut])
async def list_diagnoses(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["diagnoses"]
    result = await db.execute(
        select(domain["model"])
        .where(domain["model"].user_id == current_user.id)
        .order_by(domain["model"].created_at.desc())
    )
    return await _tracked_output("diagnoses", list(result.scalars().all()), db)

@router.put("/diagnoses/{diagnosis_id}", response_model=DiagnosisOut)
async def update_diagnosis(
    diagnosis_id: UUID,
    data: DiagnosisUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    kind = "diagnoses"
    domain = TRACKED_DOMAINS[kind]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == diagnosis_id,
            domain["model"].user_id == current_user.id,
        )
    )
    diag = result.scalar_one_or_none()
    if not diag:
        raise HTTPException(status_code=404, detail="Diagnosis not found")

    if data.diagnosis_name is not None:
        await set_entity_identity(db, diag, name=data.diagnosis_name, name_attr=domain["name_field"], category=kind, find_fn=domain["find_fn"])
    direct_fields, blankable_fields = update_field_split(kind, blankable=domain["update_blankable"], skip={domain["name_field"], "stopped_at", "restart"})
    apply_field_updates(diag, data, direct_fields=direct_fields, blankable_fields=blankable_fields)

    await db.commit()
    await db.refresh(diag)
    out = await _tracked_output(kind, [diag], db)
    return out[0]

@router.delete("/diagnoses/{diagnosis_id}")
async def delete_diagnosis(
    diagnosis_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    domain = TRACKED_DOMAINS["diagnoses"]
    result = await db.execute(
        select(domain["model"]).where(
            domain["model"].id == diagnosis_id,
            domain["model"].user_id == current_user.id,
        )
    )
    diag = result.scalar_one_or_none()
    if not diag:
        raise HTTPException(status_code=404, detail="Diagnosis not found")

    await db.delete(diag)
    await db.commit()
    return {"deleted": True}

@router.get("/diagnoses/research/{name:path}", response_model=ResearchOut)
async def get_diagnosis_research(
    name: str,
    auto_research: bool = Query(False),
    force: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    return await _research_endpoint(
        name, category="diagnoses", label="diagnosis",
        find_fn=find_canonical_diagnosis, research_fn=get_or_research_diagnosis,
        auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
    )


for _item_type, _model in (("supplements", SupplementStack), ("medications", MedicationStack), ("diagnoses", DiagnosisList)):
    assert_registry_matches_model(_item_type, _model)

for _item_type, _create, _update in (
    ("supplements", SupplementCreate, SupplementUpdate),
    ("medications", MedicationCreate, MedicationUpdate),
    ("diagnoses", DiagnosisCreate, DiagnosisUpdate),
):
    assert_request_model(_item_type, "create", _create)
    assert_request_model(_item_type, "update", _update)