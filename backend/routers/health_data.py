from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from core.user_time import timezone_for_user
from db.database import get_db
from models.health_record import (
    HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList,
)
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.health_utils import (
    fetch_user_norms_by_series,
    get_user_demographics,
    normalise_name,
    resolve_age_bracket,
)
from services.metric_anomaly import fetch_anomaly_weeks
from services.metric_lens import primary_series_key, series_keys_for
from services.dashboard_cpu import metric_rows_to_output
from services.metric_normalizer import METRIC_ROW_COLUMNS, normalize_metrics_data
from services.dashboard_nuggets import build_nuggets
from services.health_scorecard import compute_scorecard
from services.document_schemas import (
    EXTRACTED_ITEM_SCHEMAS,
    assert_registry_matches_model,
    assert_request_model,
    collect_values,
    tracker_merge_fill_columns,
    update_field_split,
)
from services.tracked_domains import TRACKED_DOMAINS
from services.tracked_entity import (
    apply_field_updates,
    create_manual_tracked,
    create_metric_record,
    fill_missing,
    group_and_output,
    lookup_research,
    mark_user,
    merge_entity_meta,
    merge_notes,
    merge_research_preview,
    merge_supply_fields,
    reconcile_resolution,
    record_stop_event,
    research_preview_map,
    restart_tracked,
    row_source_document_ids,
    set_entity_identity,
    take_earliest,
    tracked_supply,
)

async def _research_endpoint(
    kind: str,
    name: str,
    *,
    auto_research: bool,
    force: bool,
    user_id: str,
    db: AsyncSession,
) -> "ResearchOut":
    domain = TRACKED_DOMAINS[kind]
    label = domain["noun"]
    result_kind, result = await lookup_research(
        name,
        category=kind,
        find_fn=domain["find_fn"],
        research_fn=domain["research"]["research_fn"],
        auto_research=auto_research,
        force=force,
        user_id=user_id,
        db=db,
    )
    if result_kind == "research":
        out = ResearchOut.model_validate(result)
        if out.scientific_rating:
            out.rating_source = "research"
        return out
    if result_kind == "suggestion":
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
settings = get_settings()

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
            "avg": float(row.avg) if row.avg is not None else None,
            "min": float(row.min) if row.min is not None else None,
            "max": float(row.max) if row.max is not None else None,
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

    bracket = resolve_age_bracket(age) if age else None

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

    norms_out = await fetch_user_norms_by_series(db, current_user.id, demographics)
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
        smooth_days=smooth, metric_types=types_filter, norms=norms, tz=timezone_for_user(current_user),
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

    total, anomalies = await fetch_anomaly_weeks(db, str(current_user.id), cutoff, min_distance, limit)
    if total < settings.ANOMALY_MIN_BASELINE_WEEKS:
        return {"anomalies": [], "baseline_weeks": total, "ready": False}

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

def _tracked_pkey(row, name_field: str) -> str:
    return row.canonical_key or normalise_name(getattr(row, name_field))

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
        entry["supply"] = tracked_supply(domain, entry)
    return entry

def _merge_tracked_entries(kind: str, existing: dict[str, Any], incoming: dict[str, Any], domain: dict) -> dict[str, Any]:
    merge_entity_meta(existing, incoming)
    fill_missing(existing, incoming, tracker_merge_fill_columns(kind))
    if domain["supply"]:
        merge_supply_fields(existing, incoming, supply_fn=lambda e: tracked_supply(domain, e))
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

async def _create_tracked(kind: str, data, user_id, db: AsyncSession) -> dict[str, Any]:
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]
    name = (getattr(data, name_field) or "").strip()
    if not normalise_name(name):
        raise HTTPException(status_code=422, detail=f"{domain['noun'].title()} name is empty or invalid")
    row, existing = await create_manual_tracked(
        db,
        kind=kind,
        domain=domain,
        user_id=user_id,
        name=name,
        values=collect_values(kind, "create", data),
        origin="Manual",
        notes=data.notes,
        raw_notes=data.notes,
        source="manual",
    )
    if existing:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"'{getattr(existing, name_field)}' is already in your active record. Edit it instead.",
                "existing_id": str(existing.id),
                "existing_name": getattr(existing, name_field),
            },
        )
    out = await _tracked_output(kind, [row], db)
    return out[0]

async def _list_tracked(kind: str, user_id, db: AsyncSession) -> list[dict[str, Any]]:
    model = TRACKED_DOMAINS[kind]["model"]
    result = await db.execute(
        select(model).where(model.user_id == user_id).order_by(model.created_at.desc())
    )
    return await _tracked_output(kind, list(result.scalars().all()), db)

async def _owned_tracked(kind: str, entry_id: UUID, user_id, db: AsyncSession):
    domain = TRACKED_DOMAINS[kind]
    model = domain["model"]
    result = await db.execute(select(model).where(model.id == entry_id, model.user_id == user_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail=f"{domain['noun'].title()} not found")
    return row

async def _update_tracked(kind: str, entry_id: UUID, data, user_id, db: AsyncSession) -> dict[str, Any]:
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]
    lifecycle = domain["lifecycle"]
    status_field = lifecycle.get("status_field")
    row = await _owned_tracked(kind, entry_id, user_id, db)
    previous_status = getattr(row, status_field) if status_field else None
    if data.restart:
        restart_tracked(row, domain)
    elif domain["has_active"] and data.stopped_at is not None and data.stopped_at != row.stopped_at:
        row.stopped_at = data.stopped_at
        mark_user(row, "stopped_at")
        if domain["stop_creates_doc"]:
            await record_stop_event(
                db, user_id=user_id, kind=kind, domain=domain, row=row,
                stopped_at=data.stopped_at, source="manual",
            )
    new_name = getattr(data, name_field)
    if new_name is not None:
        await set_entity_identity(db, row, name=new_name, name_attr=name_field, category=kind, find_fn=domain["find_fn"])
    direct_fields, blankable_fields = update_field_split(kind, blankable=domain["update_blankable"], skip={name_field, "stopped_at", "restart"})
    apply_field_updates(row, data, direct_fields=direct_fields, blankable_fields=blankable_fields)
    reconcile_resolution(row, domain, previous_status, end_date_given=getattr(data, lifecycle["end_field"], None) is not None)
    await db.commit()
    await db.refresh(row)
    out = await _tracked_output(kind, [row], db)
    return out[0]

async def _delete_tracked(kind: str, entry_id: UUID, user_id, db: AsyncSession) -> dict[str, bool]:
    row = await _owned_tracked(kind, entry_id, user_id, db)
    await db.delete(row)
    await db.commit()
    return {"deleted": True}

@router.post("/supplements", response_model=SupplementOut, status_code=201)
async def create_supplement(
    data: SupplementCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _create_tracked("supplements", data, current_user.id, db)

@router.get("/supplements", response_model=list[SupplementOut])
async def list_supplements(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _list_tracked("supplements", current_user.id, db)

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
    return await _update_tracked("supplements", supplement_id, data, current_user.id, db)

@router.delete("/supplements/{supplement_id}")
async def delete_supplement(
    supplement_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _delete_tracked("supplements", supplement_id, current_user.id, db)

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
        "supplements", name, auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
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
    return await _create_tracked("medications", data, current_user.id, db)

@router.get("/medications", response_model=list[MedicationOut])
async def list_medications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _list_tracked("medications", current_user.id, db)

@router.put("/medications/{medication_id}", response_model=MedicationOut)
async def update_medication(
    medication_id: UUID,
    data: MedicationUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _update_tracked("medications", medication_id, data, current_user.id, db)

@router.delete("/medications/{medication_id}")
async def delete_medication(
    medication_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _delete_tracked("medications", medication_id, current_user.id, db)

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
        "medications", name, auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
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
    restart: Optional[bool] = None

@router.post("/diagnoses", response_model=DiagnosisOut, status_code=201)
async def create_diagnosis(
    data: DiagnosisCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _create_tracked("diagnoses", data, current_user.id, db)

@router.get("/diagnoses", response_model=list[DiagnosisOut])
async def list_diagnoses(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _list_tracked("diagnoses", current_user.id, db)

@router.put("/diagnoses/{diagnosis_id}", response_model=DiagnosisOut)
async def update_diagnosis(
    diagnosis_id: UUID,
    data: DiagnosisUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _update_tracked("diagnoses", diagnosis_id, data, current_user.id, db)

@router.delete("/diagnoses/{diagnosis_id}")
async def delete_diagnosis(
    diagnosis_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _delete_tracked("diagnoses", diagnosis_id, current_user.id, db)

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
        "diagnoses", name, auto_research=auto_research, force=force, user_id=str(current_user.id), db=db,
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