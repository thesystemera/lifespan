import asyncio
import re
import time
import numpy as np
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import event, select, func
from sqlalchemy.orm import Session

from core.config import get_settings
from db.database import async_session_maker
from models.document import HealthDocument
from models.health_record import HealthMetric, MetricNorm, MetricSnapshot
from services import logger
from services.health_utils import clean_metric_type, resolve_age_bracket
from services.metric_lens import expand_metric_row, get_series_direction, get_series_embed, get_series_label
from services.metric_unit_normalizer import convert_unit_with_conversions

settings = get_settings()

_pending_user_counts: dict[str, int] = {}
_last_sweep: dict[str, float] = {}
_embedding_model: Any | None = None
_progress_tracker_cls: Any | None = None
_make_group_key: Callable[[str, str], str] | None = None
_emit_data_changed: Callable[..., Any] | None = None

def set_embedding_model(model: Any) -> None:
    global _embedding_model
    _embedding_model = model

def set_progress_tools(progress_tracker_cls: Any, make_group_key: Callable[[str, str], str]) -> None:
    global _progress_tracker_cls, _make_group_key
    _progress_tracker_cls = progress_tracker_cls
    _make_group_key = make_group_key

def set_data_change_emitter(emitter: Callable[..., Any]) -> None:
    global _emit_data_changed
    _emit_data_changed = emitter

def schedule_metric_import_backfill(user_id: str, count: int) -> None:
    now = time.time()
    last = _last_sweep.get(user_id, 0)
    if now - last <= 60:
        return
    _last_sweep[user_id] = now
    try:
        loop = asyncio.get_running_loop()
        if count >= 50:
            loop.create_task(_backfill_user(user_id))
        else:
            loop.create_task(_build_snapshot_if_due(user_id))
    except RuntimeError:
        pass

@event.listens_for(HealthMetric, "after_insert")
def _on_metric_inserted(_mapper, _connection, target):
    uid = str(target.user_id)
    _pending_user_counts[uid] = _pending_user_counts.get(uid, 0) + 1

@event.listens_for(Session, "after_commit")
def _on_metric_commit(_session):
    if not _pending_user_counts:
        return
    counts = _pending_user_counts.copy()
    _pending_user_counts.clear()
    now = time.time()
    for uid, count in counts.items():
        last = _last_sweep.get(uid, 0)
        if now - last > 60:
            _last_sweep[uid] = now
            try:
                loop = asyncio.get_running_loop()
                if count >= 50:
                    loop.create_task(_backfill_user(uid))
                else:
                    loop.create_task(_build_snapshot_if_due(uid))
            except RuntimeError:
                pass

async def _backfill_user(user_id: str):
    tracker = _make_tracker(user_id)
    try:
        if tracker:
            await tracker.started()
        async with async_session_maker() as db:
            result = await db.execute(
                select(func.min(HealthMetric.recorded_at), func.max(HealthMetric.recorded_at))
                .where(HealthMetric.user_id == user_id)
            )
            min_date, max_date = result.first()
            if not min_date:
                return

            existing = await db.execute(
                select(MetricSnapshot.week_start).where(MetricSnapshot.user_id == user_id)
            )
            existing_weeks = {row[0] for row in existing.all()}

            week = min_date.replace(hour=0, minute=0, second=0, microsecond=0)
            week -= timedelta(days=week.weekday())
            end = max_date.replace(hour=0, minute=0, second=0, microsecond=0)

            pending_weeks = []
            while week <= end:
                if week not in existing_weeks:
                    pending_weeks.append(week)
                week += timedelta(days=7)

            if not pending_weeks:
                return

            total = len(pending_weeks)
            built = 0
            for week_start in pending_weeks:
                if tracker:
                    await tracker.stage("Building baselines", percent=round(built / total * 100))
                await _build_week(user_id, week_start, db)
                built += 1

            if tracker:
                await tracker.completed({
                    "weeks_processed": built,
                    "message": f"Built {built} weekly metric snapshots for anomaly detection.",
                })
            await _emit_snapshot_refresh(user_id, built)
    except (OSError, ValueError, RuntimeError):
        if tracker:
            try:
                await tracker.failed("Baseline build encountered an error")
            except (OSError, RuntimeError):
                pass

def _make_tracker(user_id: str):
    if not _progress_tracker_cls or not _make_group_key:
        return None
    return _progress_tracker_cls(
        user_id, f"snapshot_backfill_{user_id[:8]}", "snapshot_backfill",
        "Building metric baselines", group_key=_make_group_key("task", "snapshot"),
    )

async def _emit_snapshot_refresh(user_id: str, weeks_processed: int) -> None:
    if weeks_processed <= 0 or not _emit_data_changed:
        return
    await _emit_data_changed(user_id, {"correlation"}, models={
        "MetricSnapshot": {
            "label": "Metric baseline",
            "title": "Metric baselines updated",
            "actions": ["updated"],
            "scopes": ["correlation"],
        },
    })


def _trend_phrase(agg: dict) -> str:
    mean = agg.get("mean")
    trend = agg.get("trend")
    if mean is None:
        return "no data"
    phrase = f"avg {_fmt_val(mean)}"
    if trend is not None and abs(trend) > 0.1:
        direction = "rising" if trend > 0 else "declining"
        phrase += f" and {direction}"
    else:
        phrase += " stable"
    return phrase

def _fmt_val(v: float) -> str:
    if v >= 100:
        return str(round(v))
    if v >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"

async def _build_snapshot_if_due(user_id: str):
    try:
        async with async_session_maker() as db:
            last = await db.execute(
                select(func.max(MetricSnapshot.week_start)).where(
                    MetricSnapshot.user_id == user_id
                )
            )
            last_week = last.scalar_one_or_none()
            now = datetime.now(timezone.utc)
            week_start = now - timedelta(days=now.weekday() + 7)
            week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)

            if last_week and last_week >= week_start:
                return

            await _build_week(user_id, week_start, db)
            await _emit_snapshot_refresh(user_id, 1)
    except (OSError, ValueError, RuntimeError):
        pass

async def _build_week(user_id: str, week_start: datetime, db):
    week_metrics = await db.execute(
        select(HealthMetric).where(
            HealthMetric.user_id == user_id,
            HealthMetric.recorded_at >= week_start,
            HealthMetric.recorded_at < week_start + timedelta(days=7),
        )
    )
    rows = week_metrics.scalars().all()

    if len(rows) < 14:
        return

    by_type: dict[str, list[float]] = defaultdict(list)
    unit_by_type: dict[str, str] = {}
    for row in rows:
        for series in expand_metric_row(row):
            key = series["series_key"]
            val = series["value"]
            if val is None:
                continue
            by_type[key].append(float(val))
            if series.get("unit") and key not in unit_by_type:
                unit_by_type[key] = series["unit"]

    active_types = sorted(by_type.keys())
    embed_types = [k for k in active_types if get_series_embed(k)]
    norm_context = await _load_norm_context(user_id, active_types, db)
    sentences = []
    flags = {}
    for mt in active_types:
        vals = by_type[mt]
        agg = _compute_aggregates(vals)
        if mt in embed_types:
            sentences.append(_narrate_fallback(mt, agg))
        trend = agg.get("trend")
        if mt in embed_types and trend is not None and abs(trend) > settings.ANOMALY_FLAG_TREND_THRESHOLD:
            movement = "rise" if trend > 0 else "decline"
            flags[f"{mt}_{movement}"] = _build_flag_detail(
                mt,
                movement,
                agg,
                unit_by_type.get(mt),
                norm_context.get(mt),
            )

    if not sentences:
        return

    summary = "Weekly metrics. " + ". ".join(sentences) + "."

    embedding = await _encode_summary(summary)

    prior = await db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.user_id == user_id,
            MetricSnapshot.embedding.isnot(None),
            MetricSnapshot.week_start < week_start,
        ).order_by(MetricSnapshot.week_start.asc())
    )
    prior_snaps = prior.scalars().all()

    distance = None
    similar_to = None
    if embedding is not None:
        snap_vec = _unit_embedding(embedding)
        clean_baseline = [
            s for s in prior_snaps
            if s.distance_from_baseline is None
            or s.distance_from_baseline < settings.ANOMALY_CLEAN_BASELINE_DISTANCE
        ]
        baseline_embeddings = [
            vec for s in clean_baseline
            if (vec := _embedding_from_bytes(s.embedding, snap_vec.shape)) is not None
        ]

        if len(baseline_embeddings) >= settings.ANOMALY_MIN_BASELINE_WEEKS:
            baseline = np.mean(baseline_embeddings, axis=0)
            baseline_norm = _unit_embedding(baseline)
            distance = float(1.0 - np.dot(snap_vec, baseline_norm))
            distance = max(0.0, min(2.0, distance))

            if distance >= settings.ANOMALY_REPORT_DISTANCE:
                similar_to = _find_similar_prior_anomaly(snap_vec, prior_snaps)

    snap = MetricSnapshot(
        user_id=user_id,
        week_start=week_start,
        summary_text=summary,
        metric_types=active_types,
        embedding=embedding.astype(np.float32).tobytes() if embedding is not None else None,
        distance_from_baseline=distance,
        flags=flags or None,
        similar_to=similar_to,
    )
    db.add(snap)
    await db.commit()

    if distance is not None and distance >= settings.ANOMALY_REPORT_DISTANCE:
        logger.anomaly("user=%s week=%s distance=%.4f flags=%s similar=%s",
                    user_id[:8], week_start.strftime("%Y-%m-%d"), distance,
                    list(flags.keys())[:3] if flags else [],
                    similar_to["week_start"] if similar_to else None)

async def _encode_summary(summary: str):
    if not _embedding_model:
        return None
    embedding = await asyncio.to_thread(
        _embedding_model.encode,
        summary,
        normalize_embeddings=True,
    )
    return np.asarray(embedding, dtype=np.float32)

def _narrate_fallback(series_key: str, agg: dict) -> str:
    return f"{get_series_label(series_key)} {_trend_phrase(agg)}"

def _build_flag_detail(
    series_key: str,
    movement: str,
    agg: dict,
    metric_unit: str | None,
    norm: dict | None,
) -> dict:
    direction = (norm or {}).get("direction") or get_series_direction(series_key)
    trend = agg.get("trend")
    detail = {
        "metric_type": series_key,
        "label": get_series_label(series_key),
        "movement": movement,
        "interpretation": _interpret_movement(movement, direction),
        "direction": direction,
        "mean": round(agg["mean"], 3) if agg.get("mean") is not None else None,
        "trend": round(trend, 4) if trend is not None else None,
        "unit": metric_unit,
    }
    if norm:
        percentile = _population_percentile(agg.get("mean"), metric_unit, norm)
        detail["norm"] = {
            "percentile": round(percentile, 1) if percentile is not None else None,
            "optimal_range": norm.get("optimal_range"),
            "unit": norm.get("unit"),
            "source": norm.get("source"),
        }
    return detail

def _interpret_movement(movement: str, direction: str) -> str:
    if direction == "higher_better":
        return "improving" if movement == "rise" else "concerning"
    if direction == "lower_better":
        return "concerning" if movement == "rise" else "improving"
    return "changed"

def _find_similar_prior_anomaly(snap_vec: np.ndarray, prior_snaps: list[MetricSnapshot]) -> dict | None:
    best_match = None
    best_sim = 0.0
    for prior in prior_snaps:
        if (
            prior.distance_from_baseline is None
            or prior.distance_from_baseline < settings.ANOMALY_REPORT_DISTANCE
        ):
            continue
        prior_vec = _embedding_from_bytes(prior.embedding, snap_vec.shape)
        if prior_vec is None:
            continue
        sim = float(np.dot(snap_vec, prior_vec))
        if sim > best_sim:
            best_sim = sim
            best_match = prior
    if best_match and best_sim >= settings.ANOMALY_SIMILARITY_THRESHOLD:
        return {
            "week_start": best_match.week_start.strftime("%Y-%m-%d"),
            "similarity": round(best_sim, 4),
        }
    return None

async def _load_norm_context(user_id: str, metric_types: list[str], db) -> dict[str, dict]:
    if not metric_types:
        return {}

    age, sex = await _get_user_demographics(user_id, db)
    bracket = resolve_age_bracket(age) if age else None
    rows = await _query_norm_rows(metric_types, bracket, sex, db)
    context = _match_norm_rows(metric_types, rows)

    missing = [mt for mt in metric_types if mt not in context]
    if missing and (bracket or sex):
        broader_rows = await _query_norm_rows(missing, None, None, db)
        context.update(_match_norm_rows(missing, broader_rows))

    return context

async def _get_user_demographics(user_id: str, db) -> tuple[int | None, str | None]:
    age = None
    sex = None
    age_result = await db.execute(
        select(HealthMetric.value, HealthMetric.record_metadata).where(
            HealthMetric.user_id == user_id,
            HealthMetric.metric_type == "age",
        ).order_by(HealthMetric.recorded_at.desc()).limit(1)
    )
    age_row = age_result.first()
    if age_row:
        age = int(float(age_row[0]))
        meta = age_row[1] or {}
        if isinstance(meta, dict):
            sex = meta.get("sex")

    if age and sex:
        return age, str(sex).lower()

    mem_result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "memory_note",
        )
    )
    for mem in mem_result.scalars().all():
        ed = mem.extracted_data or {}
        content = ed.get("content") or ""
        if not age:
            age_match = re.search(r"age[:\s]+(\d+)", content, re.IGNORECASE)
            if age_match:
                age = int(age_match.group(1))
        if not sex:
            sex_match = re.search(r"sex[:\s]+(\w+)", content, re.IGNORECASE)
            if sex_match:
                sex = sex_match.group(1).lower()
        if age and sex:
            break
    return age, sex

async def _query_norm_rows(
    metric_types: list[str],
    bracket: str | None,
    sex: str | None,
    db,
) -> list[MetricNorm]:
    query = select(MetricNorm)
    if bracket:
        query = query.where(MetricNorm.age_bracket == bracket)
    if sex:
        query = query.where(MetricNorm.sex == sex)
    rows = (await db.execute(query)).scalars().all()
    keys = set(metric_types)
    return [
        row for row in rows
        if row.metric_type in keys
        or any(clean_metric_type(alias) in keys for alias in (row.aliases or []))
    ]

def _match_norm_rows(metric_types: list[str], rows: list[MetricNorm]) -> dict[str, dict]:
    matched = {}
    keys = set(metric_types)
    for row in rows:
        candidates = {clean_metric_type(row.metric_type)}
        candidates.update(clean_metric_type(alias) for alias in (row.aliases or []))
        for key in candidates & keys:
            if key not in matched:
                matched[key] = {
                    "metric_type": row.metric_type,
                    "percentiles": row.percentiles,
                    "optimal_range": row.optimal_range,
                    "unit": row.unit,
                    "source": row.source,
                    "direction": row.direction or get_series_direction(key),
                    "conversions": row.conversions or None,
                }
    return matched

def _population_percentile(value: float | None, metric_unit: str | None, norm: dict) -> float | None:
    if value is None:
        return None
    norm_unit = norm.get("unit")
    if metric_unit and norm_unit:
        converted = convert_unit_with_conversions(
            value,
            metric_unit,
            norm_unit,
            norm.get("conversions"),
        )
        value = converted if converted is not None else value

    points = []
    for key, raw in (norm.get("percentiles") or {}).items():
        if not isinstance(key, str) or not key.startswith("p"):
            continue
        try:
            pct = float(key[1:])
            val = float(raw)
        except (TypeError, ValueError):
            continue
        points.append((pct, val))

    points.sort(key=lambda item: item[1])
    if len(points) < 2:
        return None
    if value <= points[0][1]:
        return points[0][0]
    if value >= points[-1][1]:
        return points[-1][0]

    for (lo_pct, lo_val), (hi_pct, hi_val) in zip(points, points[1:]):
        if lo_val <= value <= hi_val:
            span = hi_val - lo_val
            if span == 0:
                return lo_pct
            return lo_pct + ((value - lo_val) / span) * (hi_pct - lo_pct)
    return None

def _unit_embedding(raw: Any) -> np.ndarray:
    arr = np.asarray(raw, dtype=np.float32)
    norm = np.linalg.norm(arr)
    if norm <= 0:
        return arr
    return arr / norm

def _embedding_from_bytes(raw: bytes | None, shape: tuple[int, ...]) -> np.ndarray | None:
    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.float32)
    if arr.shape != shape:
        return None
    return _unit_embedding(arr)

def _compute_aggregates(vals: list[float]) -> dict:
    arr = np.array(vals, dtype=np.float32)
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1)) if len(arr) > 1 else 0.0
    trend = None
    if len(arr) >= 3 and abs(mean) >= settings.ANOMALY_TREND_EPSILON:
        x = np.arange(len(arr), dtype=np.float32)
        slope, _ = np.polyfit(x, arr, 1)
        trend = float(slope / abs(mean))
    return {"mean": mean, "std": std, "trend": trend, "count": len(arr)}
