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
from models.health_record import HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.health_utils import (
    compute_flag_valence,
    compute_supply_status,
    fetch_user_norms_by_series,
    format_snapshot_flag_details,
    get_norm_demographics,
    normalise_name,
    resolve_age_bracket,
)
from services.metric_lens import primary_series_key, series_keys_for
from services.dashboard_cpu import metric_rows_to_output
from services.metric_normalizer import METRIC_ROW_COLUMNS, normalize_metrics_data
from services.nuggets import build_nuggets
from services.scorecard import compute_scorecard
from services.document_schemas import EXTRACTED_ITEM_SCHEMAS
from services.research_supplement import find_canonical, get_or_research
from services.research_medication import find_canonical as find_canonical_medication, get_or_research as get_or_research_medication
from services.research_diagnosis import find_canonical as find_canonical_diagnosis, get_or_research as get_or_research_diagnosis
from services.research_seed import initial_research_service
from services.document_ingest import create_generated_document
from services.document_sync import find_active_duplicate
from services.tracked_entity import (
    apply_field_updates,
    build_manual_extracted_data,
    fill_missing,
    group_and_output,
    lookup_research,
    merge_entity_meta,
    merge_notes,
    merge_research_preview,
    merge_supply_fields,
    resolve_entity_identity,
    row_source_document_ids,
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
    metadata = data.record_metadata or {}
    doc = await create_generated_document(db,
        user_id=current_user.id,
        document_type="manual_metric",
        title=f"Manual Metric: {data.metric_type}",
        extracted_data=build_manual_extracted_data(
            category="manual_metric",
            array_key="metrics",
            item={
                "name": data.metric_type,
                "value": data.value,
                "unit": data.unit,
                "date": data.recorded_at.strftime("%Y-%m-%d"),
            },
            recorded_at=data.recorded_at,
            raw_summary=f"Manual metric: {data.metric_type}",
        ),
        content_md=f"# Manual Metric: {data.metric_type}\n\nValue: {data.value} {data.unit or ''}".strip(),
        recorded_at=data.recorded_at,
    )
    await db.flush()
    metadata["document_id"] = str(doc.id)
    metric = HealthMetric(
        user_id=current_user.id,
        metric_type=data.metric_type,
        value=data.value,
        unit=data.unit,
        source=data.source,
        source_document_id=doc.id,
        recorded_at=data.recorded_at,
        record_metadata=metadata,
    )
    db.add(metric)
    await db.commit()
    await db.refresh(metric)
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
    demographics = await get_norm_demographics(db, current_user.id)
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
    form: Optional[str] = None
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
    source_document_id: Optional[UUID] = None
    source_document_ids: list[UUID] = Field(default_factory=list)
    brand: Optional[str] = None
    form: Optional[str] = None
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

def _supplement_supply(entry: dict[str, Any]) -> dict[str, Any]:
    return compute_supply_status(
        quantity=entry.get("quantity"),
        purchase_date=entry.get("purchase_date"),
        started_at=entry.get("started_at"),
        frequency=entry.get("frequency"),
        default_daily=True,
    )

async def _supplement_identity(row: SupplementStack, db: AsyncSession) -> dict[str, Any]:
    lookup_name = row.canonical_name or row.supplement_name
    return await resolve_entity_identity(lookup_name, "supplements", db, find_canonical, row.canonical_key)

def _supplement_row_dict(row: SupplementStack, identity: dict[str, Any]) -> dict[str, Any]:
    entry = {
        "id": row.id,
        "supplement_name": row.supplement_name,
        "canonical_name": identity["canonical_name"],
        "canonical_key": identity["canonical_key"],
        "source_document_id": row.source_document_id,
        "source_document_ids": row_source_document_ids(row),
        "brand": row.brand,
        "form": row.form,
        "dose_mg": float(row.dose_mg) if row.dose_mg is not None else None,
        "frequency": row.frequency,
        "quantity": row.quantity,
        "purchase_date": row.purchase_date,
        "research_preview": identity.get("research_preview"),
        "source_count": 1,
        "original_names": [row.supplement_name],
        "started_at": row.started_at,
        "stopped_at": row.stopped_at,
        "notes": row.notes,
        "_created_at": row.created_at,
    }
    entry["supply"] = _supplement_supply(entry)
    return entry

def _supplement_group_key(row: SupplementStack, identity: dict[str, Any]) -> str:
    if row.stopped_at:
        return f"stopped:{row.id}"
    return identity["canonical_key"] or normalise_name(row.supplement_name) or str(row.id)

def _merge_supplement_entries(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merge_entity_meta(existing, incoming)
    fill_missing(existing, incoming, ("brand", "form", "dose_mg", "frequency"))
    merge_supply_fields(existing, incoming, supply_fn=_supplement_supply)
    merge_research_preview(existing, incoming)
    merge_notes(existing, incoming)
    return existing

async def _supplement_output(rows: list[SupplementStack], db: AsyncSession) -> list[dict[str, Any]]:
    return await group_and_output(
        rows, db,
        identity_fn=_supplement_identity,
        row_dict_fn=_supplement_row_dict,
        group_key_fn=_supplement_group_key,
        merge_fn=_merge_supplement_entries,
    )

@router.post("/supplements", response_model=SupplementOut, status_code=201)
async def create_supplement(
    data: SupplementCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    identity = await resolve_entity_identity(data.supplement_name, "supplements", db, find_canonical)
    existing = await find_active_duplicate(db, current_user.id, data.supplement_name)
    if not existing and identity["canonical_name"] != data.supplement_name:
        existing = await find_active_duplicate(db, current_user.id, identity["canonical_name"])
    if existing:
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"'{data.supplement_name}' is already in your active stack as '{existing.supplement_name}'. Edit it instead.",
                "existing_id": str(existing.id),
                "existing_name": existing.supplement_name,
            },
        )

    recorded_at = data.started_at or data.purchase_date or datetime.now(timezone.utc)
    doc = await create_generated_document(db,
        user_id=current_user.id,
        document_type="supplement",
        title=f"Manual Supplement: {data.supplement_name}",
        extracted_data=build_manual_extracted_data(
            category="supplement",
            array_key="supplements",
            item={
                "name": data.supplement_name,
                "brand": data.brand,
                "dose_mg": data.dose_mg,
                "form": data.form,
                "quantity": data.quantity,
                "frequency": data.frequency,
                "purchase_date": data.purchase_date.strftime("%Y-%m-%d") if data.purchase_date else None,
                "started_at": data.started_at.strftime("%Y-%m-%d") if data.started_at else None,
            },
            recorded_at=recorded_at,
            raw_summary=f"Manual supplement: {data.supplement_name}",
        ),
        content_md=f"# Manual Supplement: {data.supplement_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
        recorded_at=recorded_at,
    )
    await db.flush()

    supp = SupplementStack(
        user_id=current_user.id,
        supplement_name=data.supplement_name,
        canonical_name=identity["canonical_name"],
        canonical_key=identity["canonical_key"],
        source_document_id=doc.id,
        brand=data.brand,
        form=data.form,
        dose_mg=data.dose_mg,
        frequency=data.frequency,
        quantity=data.quantity,
        purchase_date=data.purchase_date,
        started_at=data.started_at,
        stopped_at=data.stopped_at,
        notes=data.notes,
    )
    db.add(supp)
    await db.commit()
    await db.refresh(supp)
    out = await _supplement_output([supp], db)
    return out[0]

@router.get("/supplements", response_model=list[SupplementOut])
async def list_supplements(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(SupplementStack)
        .where(SupplementStack.user_id == current_user.id)
        .order_by(SupplementStack.created_at.desc())
    )
    return await _supplement_output(list(result.scalars().all()), db)

class SupplementUpdate(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    supplement_name: Optional[str] = None
    brand: Optional[str] = None
    form: Optional[str] = None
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
    result = await db.execute(
        select(SupplementStack).where(
            SupplementStack.id == supplement_id,
            SupplementStack.user_id == current_user.id,
        )
    )
    supp = result.scalar_one_or_none()
    if not supp:
        raise HTTPException(status_code=404, detail="Supplement not found")

    if data.restart:
        supp.stopped_at = None
    elif data.stopped_at is not None:
        supp.stopped_at = data.stopped_at
    if data.supplement_name is not None:
        identity = await resolve_entity_identity(data.supplement_name, "supplements", db, find_canonical)
        supp.supplement_name = data.supplement_name
        supp.canonical_name = identity["canonical_name"]
        supp.canonical_key = identity["canonical_key"]
    apply_field_updates(
        supp, data,
        direct_fields=("dose_mg", "quantity", "purchase_date", "started_at", "notes"),
        blankable_fields=("brand", "form", "frequency"),
    )

    await db.commit()
    await db.refresh(supp)
    out = await _supplement_output([supp], db)
    return out[0]

@router.delete("/supplements/{supplement_id}")
async def delete_supplement(
    supplement_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(SupplementStack).where(
            SupplementStack.id == supplement_id,
            SupplementStack.user_id == current_user.id,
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
    form: Optional[str] = None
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
    source_document_id: Optional[UUID] = None
    source_document_ids: list[UUID] = Field(default_factory=list)
    brand: Optional[str] = None
    form: Optional[str] = None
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
    form: Optional[str] = None
    dose_mg: Optional[float] = None
    frequency: Optional[str] = None
    quantity: Optional[int] = None
    purchase_date: Optional[datetime] = None
    prescriber: Optional[str] = None
    prescribed_dose: Optional[str] = None
    reason: Optional[str] = None
    notes: Optional[str] = None
    stopped_at: Optional[datetime] = None
    restart: Optional[bool] = None

def _medication_supply(entry: dict[str, Any]) -> dict[str, Any]:
    return compute_supply_status(
        quantity=entry.get("quantity"),
        purchase_date=entry.get("purchase_date"),
        started_at=entry.get("started_at"),
        frequency=entry.get("frequency"),
    )

async def _medication_identity(row: MedicationStack, db: AsyncSession) -> dict[str, Any]:
    lookup_name = row.canonical_name or row.medication_name
    return await resolve_entity_identity(lookup_name, "medications", db, find_canonical_medication, row.canonical_key)

def _medication_row_dict(row: MedicationStack, identity: dict[str, Any]) -> dict[str, Any]:
    entry = {
        "id": row.id,
        "medication_name": row.medication_name,
        "canonical_name": identity["canonical_name"],
        "canonical_key": identity["canonical_key"],
        "source_document_id": row.source_document_id,
        "source_document_ids": row_source_document_ids(row),
        "brand": row.brand,
        "form": row.form,
        "dose_mg": float(row.dose_mg) if row.dose_mg is not None else None,
        "frequency": row.frequency,
        "quantity": row.quantity,
        "purchase_date": row.purchase_date,
        "prescriber": row.prescriber,
        "prescribed_dose": row.prescribed_dose,
        "reason": row.reason,
        "research_preview": identity.get("research_preview"),
        "source_count": 1,
        "original_names": [row.medication_name],
        "started_at": row.started_at,
        "stopped_at": row.stopped_at,
        "notes": row.notes,
        "_created_at": row.created_at,
    }
    entry["supply"] = _medication_supply(entry)
    return entry

def _medication_group_key(row: MedicationStack, identity: dict[str, Any]) -> str:
    if row.stopped_at:
        return f"stopped:{row.id}"
    return identity["canonical_key"] or normalise_name(row.medication_name) or str(row.id)

def _merge_medication_entries(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merge_entity_meta(existing, incoming)
    fill_missing(existing, incoming, ("brand", "form", "dose_mg", "frequency", "prescriber", "prescribed_dose", "reason"))
    merge_supply_fields(existing, incoming, supply_fn=_medication_supply)
    merge_research_preview(existing, incoming)
    merge_notes(existing, incoming)
    return existing

async def _medication_output(rows: list[MedicationStack], db: AsyncSession) -> list[dict[str, Any]]:
    return await group_and_output(
        rows, db,
        identity_fn=_medication_identity,
        row_dict_fn=_medication_row_dict,
        group_key_fn=_medication_group_key,
        merge_fn=_merge_medication_entries,
    )

@router.post("/medications", response_model=MedicationOut, status_code=201)
async def create_medication(
    data: MedicationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    identity = await resolve_entity_identity(data.medication_name, "medications", db, find_canonical_medication)
    recorded_at = data.started_at or data.purchase_date or datetime.now(timezone.utc)
    doc = await create_generated_document(db,
        user_id=current_user.id,
        document_type="medication",
        title=f"Manual Medication: {data.medication_name}",
        extracted_data=build_manual_extracted_data(
            category="medication",
            array_key="medications",
            item={
                "name": data.medication_name,
                "brand": data.brand,
                "dose_mg": data.dose_mg,
                "form": data.form,
                "quantity": data.quantity,
                "purchase_date": data.purchase_date.strftime("%Y-%m-%d") if data.purchase_date else None,
                "started_at": data.started_at.strftime("%Y-%m-%d") if data.started_at else None,
                "prescriber": data.prescriber,
                "dosage": data.prescribed_dose,
                "reason": data.reason,
                "frequency": data.frequency,
            },
            recorded_at=recorded_at,
            raw_summary=f"Manual medication: {data.medication_name}",
        ),
        content_md=f"# Manual Medication: {data.medication_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
        recorded_at=recorded_at,
    )
    await db.flush()

    med = MedicationStack(
        user_id=current_user.id,
        medication_name=data.medication_name,
        canonical_name=identity["canonical_name"],
        canonical_key=identity["canonical_key"],
        source_document_id=doc.id,
        brand=data.brand,
        form=data.form,
        dose_mg=data.dose_mg,
        frequency=data.frequency,
        quantity=data.quantity,
        purchase_date=data.purchase_date,
        prescriber=data.prescriber,
        prescribed_dose=data.prescribed_dose,
        reason=data.reason,
        started_at=data.started_at,
        stopped_at=data.stopped_at,
        notes=data.notes,
    )
    db.add(med)
    await db.commit()
    await db.refresh(med)
    out = await _medication_output([med], db)
    return out[0]

@router.get("/medications", response_model=list[MedicationOut])
async def list_medications(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(MedicationStack)
        .where(MedicationStack.user_id == current_user.id)
        .order_by(MedicationStack.created_at.desc())
    )
    return await _medication_output(list(result.scalars().all()), db)

@router.put("/medications/{medication_id}", response_model=MedicationOut)
async def update_medication(
    medication_id: UUID,
    data: MedicationUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(MedicationStack).where(
            MedicationStack.id == medication_id,
            MedicationStack.user_id == current_user.id,
        )
    )
    med = result.scalar_one_or_none()
    if not med:
        raise HTTPException(status_code=404, detail="Medication not found")

    if data.restart:
        med.stopped_at = None
    elif data.stopped_at is not None:
        med.stopped_at = data.stopped_at
    if data.medication_name is not None:
        identity = await resolve_entity_identity(data.medication_name, "medications", db, find_canonical_medication)
        med.medication_name = data.medication_name
        med.canonical_name = identity["canonical_name"]
        med.canonical_key = identity["canonical_key"]
    apply_field_updates(
        med, data,
        direct_fields=("dose_mg", "frequency", "quantity", "purchase_date", "started_at", "notes"),
        blankable_fields=("brand", "form", "prescriber", "prescribed_dose", "reason"),
    )

    await db.commit()
    await db.refresh(med)
    out = await _medication_output([med], db)
    return out[0]

@router.delete("/medications/{medication_id}")
async def delete_medication(
    medication_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(MedicationStack).where(
            MedicationStack.id == medication_id,
            MedicationStack.user_id == current_user.id,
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

async def _diagnosis_identity(row: DiagnosisList, db: AsyncSession) -> dict[str, Any]:
    lookup_name = row.canonical_name or row.diagnosis_name
    return await resolve_entity_identity(lookup_name, "diagnoses", db, find_canonical_diagnosis, row.canonical_key)

def _diagnosis_row_dict(row: DiagnosisList, identity: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.id,
        "diagnosis_name": identity["canonical_name"] or row.diagnosis_name,
        "canonical_name": identity["canonical_name"],
        "canonical_key": identity["canonical_key"],
        "source_document_id": row.source_document_id,
        "source_document_ids": row_source_document_ids(row),
        "diagnosed_at": row.diagnosed_at,
        "resolved_at": row.resolved_at,
        "status": row.status,
        "severity": row.severity,
        "research_preview": identity.get("research_preview"),
        "source_count": 1,
        "original_names": [row.diagnosis_name],
        "notes": row.notes,
        "_created_at": row.created_at,
    }

def _diagnosis_group_key(row: DiagnosisList, identity: dict[str, Any]) -> str:
    if row.status == "resolved":
        return f"resolved:{row.id}"
    return identity["canonical_key"] or normalise_name(row.diagnosis_name) or str(row.id)

def _merge_diagnosis_entries(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merge_entity_meta(existing, incoming)
    fill_missing(existing, incoming, ("status", "severity"))
    take_earliest(existing, incoming, "diagnosed_at")
    merge_research_preview(existing, incoming)
    merge_notes(existing, incoming)
    return existing

async def _diagnosis_output(rows: list[DiagnosisList], db: AsyncSession) -> list[dict[str, Any]]:
    return await group_and_output(
        rows, db,
        identity_fn=_diagnosis_identity,
        row_dict_fn=_diagnosis_row_dict,
        group_key_fn=_diagnosis_group_key,
        merge_fn=_merge_diagnosis_entries,
    )

@router.post("/diagnoses", response_model=DiagnosisOut, status_code=201)
async def create_diagnosis(
    data: DiagnosisCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    identity = await resolve_entity_identity(data.diagnosis_name, "diagnoses", db, find_canonical_diagnosis)
    recorded_at = data.diagnosed_at or datetime.now(timezone.utc)
    doc = await create_generated_document(db,
        user_id=current_user.id,
        document_type="diagnosis",
        title=f"Manual Diagnosis: {data.diagnosis_name}",
        extracted_data=build_manual_extracted_data(
            category="diagnosis",
            array_key="diagnoses",
            item={
                "name": data.diagnosis_name,
                "date": recorded_at.strftime("%Y-%m-%d"),
                "status": data.status or "active",
                "severity": data.severity,
            },
            recorded_at=recorded_at,
            raw_summary=f"Manual diagnosis: {data.diagnosis_name}",
        ),
        content_md=f"# Manual Diagnosis: {data.diagnosis_name}\n\n{data.notes or ''}".strip(),
        raw_notes=data.notes,
        recorded_at=recorded_at,
    )
    await db.flush()

    diag = DiagnosisList(
        user_id=current_user.id,
        diagnosis_name=data.diagnosis_name,
        canonical_name=identity["canonical_name"],
        canonical_key=identity["canonical_key"],
        source_document_id=doc.id,
        diagnosed_at=data.diagnosed_at,
        resolved_at=data.resolved_at,
        status=data.status or "active",
        severity=data.severity,
        notes=data.notes,
    )
    db.add(diag)
    await db.commit()
    await db.refresh(diag)
    out = await _diagnosis_output([diag], db)
    return out[0]

@router.get("/diagnoses", response_model=list[DiagnosisOut])
async def list_diagnoses(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(DiagnosisList)
        .where(DiagnosisList.user_id == current_user.id)
        .order_by(DiagnosisList.created_at.desc())
    )
    return await _diagnosis_output(list(result.scalars().all()), db)

@router.put("/diagnoses/{diagnosis_id}", response_model=DiagnosisOut)
async def update_diagnosis(
    diagnosis_id: UUID,
    data: DiagnosisUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(DiagnosisList).where(
            DiagnosisList.id == diagnosis_id,
            DiagnosisList.user_id == current_user.id,
        )
    )
    diag = result.scalar_one_or_none()
    if not diag:
        raise HTTPException(status_code=404, detail="Diagnosis not found")

    if data.diagnosis_name is not None:
        identity = await resolve_entity_identity(data.diagnosis_name, "diagnoses", db, find_canonical_diagnosis)
        diag.diagnosis_name = data.diagnosis_name
        diag.canonical_name = identity["canonical_name"]
        diag.canonical_key = identity["canonical_key"]
    apply_field_updates(
        diag, data,
        direct_fields=("diagnosed_at", "resolved_at", "notes"),
        blankable_fields=("status", "severity"),
    )

    await db.commit()
    await db.refresh(diag)
    out = await _diagnosis_output([diag], db)
    return out[0]

@router.delete("/diagnoses/{diagnosis_id}")
async def delete_diagnosis(
    diagnosis_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(DiagnosisList).where(
            DiagnosisList.id == diagnosis_id,
            DiagnosisList.user_id == current_user.id,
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
