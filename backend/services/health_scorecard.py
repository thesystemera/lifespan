import time
from collections import OrderedDict
from datetime import timedelta, tzinfo
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from models.health_record import HealthMetric
from services.dashboard_cpu import labs_score_from_rows, score_label, vitals_score_from_rows
from services.health_utils import fetch_user_norms_by_series, normalise_name, research_records_map, suggest_ratings_map
from services.metric_normalizer import METRIC_ROW_COLUMNS, fetch_user_timezone
from services.tracked_domains import TRACKED_DOMAINS

_RATING_POINTS = {
    "Strong": 3,
    "Moderate": 2,
    "Limited": 1,
    "Insufficient": 0,
}

_vitals_cache: OrderedDict[str, tuple[float, tuple, dict[str, Any]]] = OrderedDict()

def _cached_vitals(user_id: str, fingerprint: tuple) -> dict[str, Any] | None:
    entry = _vitals_cache.get(user_id)
    if not entry or entry[1] != fingerprint:
        return None
    if time.monotonic() - entry[0] > get_settings().SCORECARD_VITALS_CACHE_TTL_SECONDS:
        return None
    _vitals_cache.move_to_end(user_id)
    return entry[2]

def _store_vitals(user_id: str, fingerprint: tuple, result: dict[str, Any]) -> None:
    _vitals_cache[user_id] = (time.monotonic(), fingerprint, result)
    _vitals_cache.move_to_end(user_id)
    while len(_vitals_cache) > get_settings().SCORECARD_VITALS_CACHE_MAX_ENTRIES:
        _vitals_cache.popitem(last=False)

async def _vitals_score(user_id: str, db: AsyncSession, tz: tzinfo) -> dict[str, Any]:
    scope = (HealthMetric.user_id == user_id, HealthMetric.source != "lab_document")
    latest_recorded, latest_created, count = (await db.execute(
        select(func.max(HealthMetric.recorded_at), func.max(HealthMetric.created_at), func.count()).where(*scope)
    )).one()
    if not count:
        return vitals_score_from_rows([])

    fingerprint = (latest_recorded, latest_created, count, str(tz))
    cached = _cached_vitals(user_id, fingerprint)
    if cached is not None:
        return cached

    cutoff = latest_recorded - timedelta(days=get_settings().SCORECARD_VITALS_WINDOW_DAYS)
    result = await db.execute(select(*METRIC_ROW_COLUMNS).where(*scope, HealthMetric.recorded_at >= cutoff))
    rows = await fetch_all_tuples(result)
    norms = await fetch_user_norms_by_series(db, user_id)
    vitals = await run_cpu_bound(vitals_score_from_rows, rows, norms, tz)
    _store_vitals(user_id, fingerprint, vitals)
    return vitals

async def _labs_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    result = await db.execute(
        select(*METRIC_ROW_COLUMNS).where(
            HealthMetric.user_id == user_id,
            HealthMetric.source == "lab_document",
        ).order_by(HealthMetric.recorded_at.desc())
    )
    rows = await fetch_all_tuples(result)
    return await run_cpu_bound(labs_score_from_rows, rows)

async def _entity_score(kind: str, user_id: str, db: AsyncSession) -> dict[str, Any]:
    domain = TRACKED_DOMAINS[kind]
    model = domain["model"]
    name_field = domain["name_field"]

    result = await db.execute(
        select(model.canonical_name, model.canonical_key, getattr(model, name_field))
        .where(model.user_id == user_id, model.stopped_at.is_(None))
    )
    active = await fetch_all_tuples(result)
    if not active:
        return {"score": None, "active_count": 0, "researched_count": 0, "confidence": None, "label": score_label(None), kind: []}

    unique: dict[str, str] = {}
    suggest_names: dict[str, list[str]] = {}
    for canonical_name, canonical_key, item_name in active:
        lookup_name = canonical_name or item_name
        key = canonical_key or normalise_name(lookup_name)
        unique.setdefault(key, lookup_name)
        suggest_names.setdefault(key, []).extend([item_name, canonical_name])
    research_map = await research_records_map(db, domain["research"]["model"], unique.keys())
    research_ratings = {
        key: record.scientific_rating for key, record in research_map.items() if record.scientific_rating
    }
    suggest_ratings = await suggest_ratings_map(
        db, kind, {key: names for key, names in suggest_names.items() if key not in research_ratings}
    )

    total_points = 0
    researched = 0
    items_out: list[dict[str, Any]] = []
    for key, lookup_name in unique.items():
        rating = research_ratings.get(key)
        source = "research" if rating else None
        if not rating and suggest_ratings.get(key) in _RATING_POINTS:
            rating = suggest_ratings[key]
            source = "suggest"
        if rating in _RATING_POINTS:
            total_points += _RATING_POINTS[rating]
            if source == "research":
                researched += 1
        items_out.append({
            "name": research_map[key].canonical_name if source == "research" else lookup_name,
            "scientific_rating": rating,
            "rating_source": source,
        })

    max_points = len(items_out) * 3
    pct = round((total_points / max_points) * 100, 1) if max_points else None
    rated_count = sum(1 for s in items_out if s.get("scientific_rating"))
    confidence = round(researched / rated_count, 3) if rated_count else None
    return {
        "score": pct,
        "active_count": len(items_out),
        "researched_count": researched,
        "confidence": confidence,
        "label": score_label(pct),
        kind: items_out,
    }

async def _diagnoses_score(user_id: str, db: AsyncSession) -> dict[str, Any]:
    domain = TRACKED_DOMAINS["diagnoses"]
    model = domain["model"]
    name_field = domain["name_field"]

    result = await db.execute(
        select(model.canonical_name, model.canonical_key, getattr(model, name_field), model.status)
        .where(model.user_id == user_id)
    )
    all_diag = await fetch_all_tuples(result)
    active = [d for d in all_diag if d[3] == "active"]
    monitoring = [d for d in all_diag if d[3] == "monitoring"]

    unique: dict[str, tuple[str, str | None]] = {}
    for canonical_name, canonical_key, diagnosis_name, status in all_diag:
        lookup_name = canonical_name or diagnosis_name
        unique.setdefault(canonical_key or normalise_name(lookup_name), (lookup_name, status))
    research_map = await research_records_map(db, domain["research"]["model"], unique.keys())

    diagnoses_out = [
        {"name": lookup_name, "status": status, "researched": key in research_map}
        for key, (lookup_name, status) in unique.items()
    ]

    return {
        "score": None,
        "total_count": len(diagnoses_out),
        "active_count": len(active),
        "monitoring_count": len(monitoring),
        "researched_count": sum(1 for d in diagnoses_out if d["researched"]),
        "label": score_label(None),
        "diagnoses": diagnoses_out,
    }

async def compute_scorecard(user_id: str, db: AsyncSession) -> dict[str, Any]:
    vitals = await _vitals_score(user_id, db, await fetch_user_timezone(db, user_id))
    labs = await _labs_score(user_id, db)
    stack = await _entity_score("supplements", user_id, db)
    medications = await _entity_score("medications", user_id, db)
    diagnoses = await _diagnoses_score(user_id, db)
    return {"vitals": vitals, "labs": labs, "stack": stack, "medications": medications, "diagnoses": diagnoses}