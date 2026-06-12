from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from models.health_record import HealthMetric, SupplementStack, MedicationStack, DiagnosisList
from services.dashboard_cpu import labs_score_from_rows, score_label, vitals_score_from_rows
from services.health_utils import fetch_user_norms_by_series, normalise_name
from services.metric_normalizer import METRIC_ROW_COLUMNS
from services.research_seed import initial_research_service
from services.research_supplement import find_canonical
from services.research_medication import find_canonical as find_canonical_medication
from services.research_diagnosis import find_canonical as find_canonical_diagnosis

_RATING_POINTS = {
    "Strong": 3,
    "Moderate": 2,
    "Limited": 1,
    "Insufficient": 0,
}

_label_for = score_label

async def _vitals_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(*METRIC_ROW_COLUMNS).where(
            HealthMetric.user_id == user_id,
            HealthMetric.source != "lab_document",
        )
    )
    rows = await fetch_all_tuples(result)
    norms = await fetch_user_norms_by_series(db, user_id)
    return await run_cpu_bound(vitals_score_from_rows, rows, norms)

async def _labs_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(*METRIC_ROW_COLUMNS).where(
            HealthMetric.user_id == user_id,
            HealthMetric.source == "lab_document",
        ).order_by(HealthMetric.recorded_at.desc())
    )
    rows = await fetch_all_tuples(result)
    return await run_cpu_bound(labs_score_from_rows, rows)

async def _stack_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(
            SupplementStack.canonical_name,
            SupplementStack.supplement_name,
        ).where(
            SupplementStack.user_id == user_id,
            SupplementStack.stopped_at.is_(None),
        )
    )
    active = await fetch_all_tuples(result)
    if not active:
        return {"score": None, "active_count": 0, "researched_count": 0, "confidence": None, "label": _label_for(None), "supplements": []}

    total_points = 0
    researched = 0
    supplements_out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for canonical_name_raw, supplement_name in active:
        lookup_name = canonical_name_raw or supplement_name
        research = await find_canonical(db, lookup_name)
        rating: str | None = None
        rating_source: str | None = None
        canonical_name = lookup_name
        if research and research.scientific_rating:
            canonical_name = research.canonical_name
            rating = research.scientific_rating
            rating_source = "research"
        else:
            ac = await initial_research_service.suggest(lookup_name, "supplements", db, limit=1)
            top = (ac.get("suggestions") or [None])[0]
            if top and top.get("scientific_rating"):
                canonical_name = top.get("canonical") or top.get("name") or lookup_name
                rating = top["scientific_rating"]
                rating_source = top.get("rating_source") or "autocomplete"
        canonical_key = normalise_name(canonical_name)
        if canonical_key in seen_keys:
            continue
        seen_keys.add(canonical_key)

        if rating in _RATING_POINTS:
            if rating_source == "research":
                researched += 1
            total_points += _RATING_POINTS[rating]
        supplements_out.append({
            "name": canonical_name,
            "scientific_rating": rating,
            "rating_source": rating_source,
        })

    max_points = len(supplements_out) * 3
    pct = round((total_points / max_points) * 100, 1) if max_points else None
    rated_count = sum(1 for s in supplements_out if s.get("scientific_rating"))
    confidence = round(researched / rated_count, 3) if rated_count else None
    return {
        "score": pct,
        "active_count": len(supplements_out),
        "researched_count": researched,
        "confidence": confidence,
        "label": _label_for(pct),
        "supplements": supplements_out,
    }

async def _medications_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(
            MedicationStack.canonical_name,
            MedicationStack.medication_name,
        ).where(
            MedicationStack.user_id == user_id,
            MedicationStack.stopped_at.is_(None),
        )
    )
    active = await fetch_all_tuples(result)
    if not active:
        return {"score": None, "active_count": 0, "researched_count": 0, "confidence": None, "label": _label_for(None), "medications": []}

    total_points = 0
    researched = 0
    medications_out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for canonical_name_raw, medication_name in active:
        lookup_name = canonical_name_raw or medication_name
        research = await find_canonical_medication(db, lookup_name)
        rating: str | None = None
        rating_source: str | None = None
        canonical_name = lookup_name
        if research and research.scientific_rating:
            canonical_name = research.canonical_name
            rating = research.scientific_rating
            rating_source = "research"
        else:
            ac = await initial_research_service.suggest(lookup_name, "medications", db, limit=1)
            top = (ac.get("suggestions") or [None])[0]
            if top and top.get("scientific_rating"):
                canonical_name = top.get("canonical") or top.get("name") or lookup_name
                rating = top["scientific_rating"]
                rating_source = top.get("rating_source") or "autocomplete"
        canonical_key = normalise_name(canonical_name)
        if canonical_key in seen_keys:
            continue
        seen_keys.add(canonical_key)

        if rating in _RATING_POINTS:
            if rating_source == "research":
                researched += 1
            total_points += _RATING_POINTS[rating]
        medications_out.append({
            "name": canonical_name,
            "scientific_rating": rating,
            "rating_source": rating_source,
        })

    max_points = len(medications_out) * 3
    pct = round((total_points / max_points) * 100, 1) if max_points else None
    rated_count = sum(1 for m in medications_out if m.get("scientific_rating"))
    confidence = round(researched / rated_count, 3) if rated_count else None
    return {
        "score": pct,
        "active_count": len(medications_out),
        "researched_count": researched,
        "confidence": confidence,
        "label": _label_for(pct),
        "medications": medications_out,
    }

async def _diagnoses_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(
            DiagnosisList.canonical_name,
            DiagnosisList.diagnosis_name,
            DiagnosisList.status,
        ).where(DiagnosisList.user_id == user_id)
    )
    all_diag = await fetch_all_tuples(result)
    active = [d for d in all_diag if d[2] == "active"]
    monitoring = [d for d in all_diag if d[2] == "monitoring"]

    researched = 0
    diagnoses_out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for canonical_name_raw, diagnosis_name, status in all_diag:
        lookup_name = canonical_name_raw or diagnosis_name
        research = await find_canonical_diagnosis(db, lookup_name)
        if research:
            researched += 1
        canonical_key = normalise_name(lookup_name)
        if canonical_key in seen_keys:
            continue
        seen_keys.add(canonical_key)
        diagnoses_out.append({
            "name": lookup_name,
            "status": status,
            "researched": research is not None,
        })

    return {
        "score": None,
        "total_count": len(diagnoses_out),
        "active_count": len(active),
        "monitoring_count": len(monitoring),
        "researched_count": researched,
        "label": _label_for(None),
        "diagnoses": diagnoses_out,
    }

async def compute_scorecard(user_id: str, db: AsyncSession) -> dict[str, Any]:
    vitals = await _vitals_score(user_id, db)
    labs = await _labs_score(user_id, db)
    stack = await _stack_score(user_id, db)
    medications = await _medications_score(user_id, db)
    diagnoses = await _diagnoses_score(user_id, db)
    return {"vitals": vitals, "labs": labs, "stack": stack, "medications": medications, "diagnoses": diagnoses}