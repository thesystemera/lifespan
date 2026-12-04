import asyncio
import time
import numpy as np
from collections import defaultdict
from collections.abc import Coroutine
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Callable

from sqlalchemy import event, select, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from core.background import spawn
from core.config import get_settings
from db.database import async_session_maker
from models.health_record import HealthMetric, MetricSnapshot
from services import logger
from services.health_utils import compute_flag_valence, fetch_user_norms_by_series, format_snapshot_flag_details
from services.metric_lens import expand_metric_row, get_series_direction, get_series_embed, get_series_label
from services.metric_normalizer import fetch_user_timezone, week_start_of
from services.metric_rows import metric_local_day
from services.metric_unit_normalizer import convert_unit_with_conversions

settings = get_settings()

_PENDING_METRIC_USERS_KEY = "metric_anomaly_pending_users"
_last_sweep: dict[str, float] = {}
_inflight_users: set[str] = set()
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

def _schedule_user(user_id: str, count: int, now: float) -> None:
    if user_id in _inflight_users or now - _last_sweep.get(user_id, 0) <= 60:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    _last_sweep[user_id] = now
    _inflight_users.add(user_id)
    job = _backfill_user(user_id) if count >= 50 else _build_snapshot_if_due(user_id)
    spawn(_release_after(user_id, job), name=f"snapshot_{user_id[:8]}")

async def _release_after(user_id: str, job: Coroutine[Any, Any, Any]) -> None:
    try:
        await job
    finally:
        _inflight_users.discard(user_id)

def schedule_metric_import_backfill(user_id: str, count: int) -> None:
    _schedule_user(user_id, count, time.time())

@event.listens_for(Session, "after_flush")
def _on_metric_flush(session, _flush_context):
    for obj in session.new:
        if isinstance(obj, HealthMetric):
            counts = session.info.setdefault(_PENDING_METRIC_USERS_KEY, {})
            uid = str(obj.user_id)
            counts[uid] = counts.get(uid, 0) + 1

@event.listens_for(Session, "after_commit")
def _on_metric_commit(session):
    counts = session.info.pop(_PENDING_METRIC_USERS_KEY, None)
    if not counts:
        return
    now = time.time()
    for uid, count in counts.items():
        _schedule_user(uid, count, now)

def _week_label(dt: datetime, tz: tzinfo) -> datetime:
    monday = date.fromisoformat(week_start_of(metric_local_day(dt, tz)))
    return datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc)

class _Baseline:
    def __init__(self) -> None:
        self._sums: dict[tuple[int, ...], list] = {}
        self._anomalies: list[tuple[datetime, np.ndarray]] = []

    def add(self, week_start: datetime, raw_embedding: bytes | None, distance: float | None) -> None:
        if not raw_embedding:
            return
        vec = _unit_embedding(np.frombuffer(raw_embedding, dtype=np.float32))
        if distance is None or distance < settings.ANOMALY_CLEAN_BASELINE_DISTANCE:
            entry = self._sums.setdefault(vec.shape, [np.zeros(vec.shape, dtype=np.float64), 0])
            entry[0] += vec
            entry[1] += 1
        if distance is not None and distance >= settings.ANOMALY_REPORT_DISTANCE:
            self._anomalies.append((week_start, vec))

    def distance(self, snap_vec: np.ndarray) -> float | None:
        entry = self._sums.get(snap_vec.shape)
        if not entry or entry[1] < settings.ANOMALY_MIN_BASELINE_WEEKS:
            return None
        baseline = _unit_embedding(entry[0] / entry[1])
        return max(0.0, min(2.0, float(1.0 - np.dot(snap_vec, baseline))))

    def similar_anomaly(self, snap_vec: np.ndarray) -> dict | None:
        best_week = None
        best_sim = 0.0
        for week_start, vec in self._anomalies:
            if vec.shape != snap_vec.shape:
                continue
            sim = float(np.dot(snap_vec, vec))
            if sim > best_sim:
                best_sim = sim
                best_week = week_start
        if best_week and best_sim >= settings.ANOMALY_SIMILARITY_THRESHOLD:
            return {"week_start": best_week.strftime("%Y-%m-%d"), "similarity": round(best_sim, 4)}
        return None

async def _snapshot_history(db, user_id: str) -> list[tuple[datetime, bytes | None, float | None]]:
    result = await db.execute(
        select(MetricSnapshot.week_start, MetricSnapshot.embedding, MetricSnapshot.distance_from_baseline)
        .where(MetricSnapshot.user_id == user_id)
        .order_by(MetricSnapshot.week_start.asc())
    )
    return [tuple(row) for row in result.all()]

async def _backfill_user(user_id: str):
    tracker = None
    try:
        async with async_session_maker() as db:
            result = await db.execute(
                select(func.min(HealthMetric.recorded_at), func.max(HealthMetric.recorded_at))
                .where(HealthMetric.user_id == user_id)
            )
            min_date, max_date = result.first()
            if not min_date:
                return

            tz = await fetch_user_timezone(db, user_id)
            history = await _snapshot_history(db, user_id)
            existing_weeks = {row[0] for row in history}

            week = _week_label(min_date, tz)
            end = min(_week_label(max_date, tz) + timedelta(days=7), _week_label(datetime.now(timezone.utc), tz))

            pending_weeks = []
            while week < end:
                if week not in existing_weeks:
                    pending_weeks.append(week)
                week += timedelta(days=7)

            if not pending_weeks:
                return

            tracker = _make_tracker(user_id)
            if tracker:
                await tracker.started()
            norms = await fetch_user_norms_by_series(db, user_id)
            baseline = _Baseline()
            cursor = 0
            total = len(pending_weeks)
            built = 0
            for index, week_start in enumerate(pending_weeks):
                if tracker:
                    await tracker.stage("Building baselines", percent=round(index / total * 100))
                while cursor < len(history) and history[cursor][0] < week_start:
                    baseline.add(*history[cursor])
                    cursor += 1
                snapshot = await _build_week(user_id, week_start, db, norms, tz, baseline)
                if snapshot:
                    built += 1
                    baseline.add(*snapshot)

            if tracker:
                await tracker.completed({
                    "weeks_processed": built,
                    "message": f"Built {built} weekly metric snapshots for anomaly detection.",
                })
            await _emit_snapshot_refresh(user_id, built)
    except (OSError, ValueError, RuntimeError, SQLAlchemyError) as e:
        logger.exception("Snapshot backfill failed for user %s", user_id[:8])
        if tracker:
            try:
                await tracker.failed(f"Baseline build encountered an error: {e}")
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
            tz = await fetch_user_timezone(db, user_id)
            week_start = _week_label(datetime.now(timezone.utc), tz) - timedelta(days=7)

            if last_week and last_week >= week_start:
                return

            baseline = _Baseline()
            for row in await _snapshot_history(db, user_id):
                if row[0] < week_start:
                    baseline.add(*row)
            norms = await fetch_user_norms_by_series(db, user_id)
            if await _build_week(user_id, week_start, db, norms, tz, baseline):
                await _emit_snapshot_refresh(user_id, 1)
    except (OSError, ValueError, RuntimeError, SQLAlchemyError):
        logger.exception("Weekly snapshot build failed for user %s", user_id[:8])

async def _build_week(
    user_id: str,
    week_start: datetime,
    db,
    norms: dict[str, dict],
    tz: tzinfo,
    baseline: _Baseline,
) -> tuple[datetime, bytes | None, float | None] | None:
    first_day = week_start.strftime("%Y-%m-%d")
    end_day = (week_start + timedelta(days=7)).strftime("%Y-%m-%d")
    week_metrics = await db.execute(
        select(HealthMetric).where(
            HealthMetric.user_id == user_id,
            HealthMetric.recorded_at >= week_start - timedelta(days=1),
            HealthMetric.recorded_at < week_start + timedelta(days=8),
        )
    )
    rows = [
        row for row in week_metrics.scalars().all()
        if first_day <= metric_local_day(row.recorded_at, tz) < end_day
    ]

    if len(rows) < 14:
        return None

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
    sentences = []
    flags = {}
    agg_by_type: dict[str, dict] = {}
    for mt in active_types:
        vals = by_type[mt]
        agg = _compute_aggregates(vals)
        if mt in embed_types:
            sentences.append(_narrate_fallback(mt, agg))
            agg_by_type[mt] = agg
        trend = agg.get("trend")
        if mt in embed_types and trend is not None and abs(trend) > settings.ANOMALY_FLAG_TREND_THRESHOLD:
            movement = "rise" if trend > 0 else "decline"
            flags[f"{mt}_{movement}"] = _build_flag_detail(
                mt,
                movement,
                agg,
                unit_by_type.get(mt),
                norms.get(mt),
            )

    if not sentences:
        return None

    summary = "Weekly metrics. " + ". ".join(sentences) + "."

    embedding = await _encode_summary(summary)

    distance = None
    similar_to = None
    if embedding is not None:
        snap_vec = _unit_embedding(embedding)
        distance = baseline.distance(snap_vec)
        if distance is not None and distance >= settings.ANOMALY_REPORT_DISTANCE:
            similar_to = baseline.similar_anomaly(snap_vec)

    if distance is not None and distance >= settings.ANOMALY_REPORT_DISTANCE and not flags:
        movers = sorted(
            (
                (mt, agg)
                for mt, agg in agg_by_type.items()
                if agg.get("trend") is not None
            ),
            key=lambda item: abs(item[1]["trend"]),
            reverse=True,
        )[:2]
        for mt, agg in movers:
            movement = "rise" if agg["trend"] > 0 else "decline"
            flags[f"{mt}_{movement}"] = _build_flag_detail(
                mt,
                movement,
                agg,
                unit_by_type.get(mt),
                norms.get(mt),
            )

    embedding_bytes = embedding.astype(np.float32).tobytes() if embedding is not None else None
    snap = MetricSnapshot(
        user_id=user_id,
        week_start=week_start,
        summary_text=summary,
        metric_types=active_types,
        embedding=embedding_bytes,
        distance_from_baseline=distance,
        flags=flags or None,
        similar_to=similar_to,
    )
    db.add(snap)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return None

    if distance is not None and distance >= settings.ANOMALY_REPORT_DISTANCE:
        logger.anomaly("user=%s week=%s distance=%.4f flags=%s similar=%s",
                    user_id[:8], week_start.strftime("%Y-%m-%d"), distance,
                    list(flags.keys())[:3] if flags else [],
                    similar_to["week_start"] if similar_to else None)
    return week_start, embedding_bytes, distance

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
async def fetch_anomaly_weeks(
    db,
    user_id: str,
    cutoff: datetime,
    min_distance: float,
    limit: int,
) -> tuple[int, list[dict]]:
    total = (await db.execute(
        select(func.count()).where(
            MetricSnapshot.user_id == user_id,
            MetricSnapshot.embedding.isnot(None),
        )
    )).scalar() or 0
    if total < settings.ANOMALY_MIN_BASELINE_WEEKS:
        return total, []

    rows = (await db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.user_id == user_id,
            MetricSnapshot.distance_from_baseline >= min_distance,
            MetricSnapshot.week_start >= cutoff,
        ).order_by(MetricSnapshot.distance_from_baseline.desc()).limit(limit)
    )).scalars().all()

    weeks = []
    for snap in rows:
        entry = {
            "week_start": snap.week_start.strftime("%Y-%m-%d"),
            "distance": round(snap.distance_from_baseline, 4),
            "flags": list(snap.flags.keys()) if snap.flags else [],
            "flag_details": format_snapshot_flag_details(snap.flags),
            "summary": snap.summary_text,
            "valence": compute_flag_valence(snap.flags),
        }
        if snap.similar_to:
            entry["similar_to_week"] = snap.similar_to.get("week_start")
            entry["pattern_similarity"] = snap.similar_to.get("similarity")
        weeks.append(entry)
    return total, weeks
