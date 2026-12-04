import asyncio
from datetime import datetime, timezone, timedelta

from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from services.health_utils import fetch_user_norms_by_series, parse_iso_date
from services.metric_normalizer import METRIC_ROW_COLUMNS, bucket_metrics_data, fetch_user_timezone, normalize_metrics_data
from services.metric_lens import metric_types_for, series_keys_for
from services.metric_rows import metric_row_attr
from models.health_record import HealthMetric
from services.tracked_entity import create_metric_record

METRICS_SCHEMAS = [
    {
        "name": "query_metrics",
        "cost": "low",
        "requires": "metric_types from query_metric_types",
        "description": "Returns health metric time-series data with control over resolution, smoothing, and normalization. The response is keyed by series_key — multi-valued metric_types expand into one entry per measurable dimension. Composite Lifespan Score included when normalize=true, scored against the user's demographic norms when those exist. Days are the user's local calendar days.\n\nResolution MUST match date span — wrong resolution causes timeouts:\n- daily: <3 month spans only (~90 points). 730 points for 2 years WILL timeout.\n- weekly: 3-12 month spans (~52 buckets per year)\n- monthly: 1yr+ spans (~12 buckets per year)\nOmit resolution to auto-pick correctly.\n\nweekly/monthly values are bucket AGGREGATES, not sampled days: each bucket (calendar week starting Monday, or calendar month) reports mean = mean of the observed daily values, min/max = lowest/highest individual reading, days = number of days with real readings; normalized/score are bucket means of the daily normalized/score values. Buckets with no readings are omitted. daily values include interpolated/forward-filled gap days.",
        "parameters": {
            "type": "object",
            "properties": {
                "metric_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Metric types to include, e.g. ['heart_rate_daily', 'steps_daily']. ALWAYS pass an array — batch every metric you need into ONE call. Never call this tool once per metric type."
                },
                "start_date": {
                    "type": "string",
                    "description": "ISO date (YYYY-MM-DD). Defaults to 365 days ago."
                },
                "end_date": {
                    "type": "string",
                    "description": "ISO date (YYYY-MM-DD). Defaults to today."
                },
                "resolution": {
                    "type": "string",
                    "enum": ["daily", "weekly", "monthly"],
                    "description": "Data density. 'daily' = one point per day (use for <3 months). 'weekly' = one aggregate per calendar week (multi-month). 'monthly' = one aggregate per calendar month (year+). Auto-picked if omitted."
                },
                "smooth": {
                    "type": "integer",
                    "description": "EMA smoothing window in days. 1 = raw unsmoothed values. 30 = monthly smoothing (default)."
                },
                "normalize": {
                    "type": "boolean",
                    "description": "Include 0-100 normalized values, health scores, and composite Lifespan Score. Default true. Set FALSE for plain charts or trend visuals — drops scoring metadata and saves ~2-3x tokens. Use TRUE when the task is health quality assessment, scoring, or insights/reports."
                },
                "composite_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Limit composite contributors. Only used when normalize=true."
                },
                "verbose": {
                    "type": "boolean",
                    "description": "Output format. Default FALSE — returns parallel arrays (dates, values, etc.; weekly/monthly add mins, maxs, days) which is the same information ~2x more compact. Set TRUE only if a downstream consumer requires per-point dict objects (rare). Both forms are lossless."
                }
            },
            "required": ["metric_types"]
        }
    },
    {
        "name": "query_metric_types",
        "cost": "low",
        "description": "List all distinct metric types the user has data for, with counts, date ranges, and the series_keys each expands to. Check series_keys to find measurable sub-dimensions (e.g. heart_rate_daily expands to hr_resting, hr_avg, hr_min, hr_max). Always call this before query_metrics.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "create_metric",
        "cost": "low",
        "description": "Create a new health metric entry from user-reported data.",
        "parameters": {
            "type": "object",
            "properties": {
                "metric_type": {
                    "type": "string",
                    "description": "Normalized metric type. Examples: weight, blood_pressure, heart_rate, steps, sleep_daily, stress, mood, energy, caffeine, water, body_temperature"
                },
                "value": {
                    "type": "number",
                    "description": "The numeric value. For blood pressure use the systolic value here and put diastolic in metadata."
                },
                "unit": {
                    "type": "string",
                    "description": "Unit of measurement: kg, lbs, mmHg, bpm, steps, minutes, hours, mg, cups, scale_1_10, etc."
                },
                "recorded_at": {
                    "type": "string",
                    "description": "ISO datetime string. Use the current UTC time if the user didn't specify a time."
                },
                "source": {
                    "type": "string",
                    "description": "Source of the data. Default 'chat'."
                },
                "metadata": {
                    "type": "object",
                    "description": "Extra structured data. For blood_pressure include {'diastolic': 80, 'systolic': 120, 'pulse': 72} in parsed_value. For sleep include sleep stages."
                }
            },
            "required": ["metric_type", "value", "unit"]
        }
    },
]

async def _get_available_metric_types(_args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    q = (
        select(
            HealthMetric.metric_type,
            func.min(HealthMetric.recorded_at).label("earliest"),
            func.max(HealthMetric.recorded_at).label("latest"),
            func.count().label("count"),
        )
        .where(HealthMetric.user_id == user_id)
        .group_by(HealthMetric.metric_type)
        .order_by(desc("count"))
    )
    result = await db.execute(q)
    return [
        {
            "metric_type": row.metric_type,
            "series_keys": series_keys_for(row.metric_type),
            "count": row.count,
            "date_range": {
                "earliest": row.earliest.isoformat() if row.earliest else None,
                "latest": row.latest.isoformat() if row.latest else None,
            }
        }
        for row in result.all()
    ]

_RESOLUTIONS = ("daily", "weekly", "monthly")

def _auto_resolution(rows: list[tuple]) -> str:
    if not rows:
        return "daily"
    span = (metric_row_attr(rows[-1], "recorded_at") - metric_row_attr(rows[0], "recorded_at")).days
    return "daily" if span <= 90 else ("weekly" if span <= 365 else "monthly")

def _daily_entry(info: dict, normalize: bool, verbose: bool) -> dict:
    daily = info["daily"]
    dates = [p["date"] for p in daily]
    raw_vals = [p["raw"] for p in daily]
    entry = {
        "label": info["label"],
        "resolution": "daily",
        "data_points": len(daily),
        "date_range": {"from": dates[0], "to": dates[-1]},
        "raw_avg": round(sum(raw_vals) / len(raw_vals), 2),
        "raw_min": min(raw_vals),
        "raw_max": max(raw_vals),
    }
    if normalize:
        scores = [p["score"] for p in daily]
        entry.update({
            "direction": info["direction"],
            "range": info["range"],
            "optimal": info["optimal"],
            "weight": info["weight"],
            "score_avg": round(sum(scores) / len(scores), 1),
        })
        if verbose:
            entry["data"] = [{"date": p["date"], "raw": p["raw"], "normalized": p["normalized"], "score": p["score"]} for p in daily]
        else:
            entry.update({"dates": dates, "values": raw_vals, "normalized": [p["normalized"] for p in daily], "scores": scores})
    elif verbose:
        entry["data"] = [{"date": p["date"], "value": p["raw"]} for p in daily]
    else:
        entry.update({"dates": dates, "values": raw_vals})
    return entry

def _bucket_entry(info: dict, resolution: str, normalize: bool, verbose: bool) -> dict:
    buckets = info["buckets"]
    total_days = sum(b["days"] for b in buckets)
    entry = {
        "label": info["label"],
        "resolution": resolution,
        "data_points": len(buckets),
        "observed_days": total_days,
        "date_range": {"from": buckets[0]["start"], "to": buckets[-1]["start"]},
        "raw_avg": round(sum(b["mean"] * b["days"] for b in buckets) / total_days, 2),
        "raw_min": min(b["min"] for b in buckets),
        "raw_max": max(b["max"] for b in buckets),
    }
    fields = ["start", "mean", "min", "max", "days"]
    if normalize:
        scores = [b["score"] for b in buckets if b["score"] is not None]
        entry.update({
            "direction": info["direction"],
            "range": info["range"],
            "optimal": info["optimal"],
            "weight": info["weight"],
            "score_avg": round(sum(scores) / len(scores), 1) if scores else None,
        })
        fields += ["normalized", "score"]
    if verbose:
        entry["data"] = [{f: b[f] for f in fields} for b in buckets]
    else:
        entry.update({
            "dates": [b["start"] for b in buckets],
            "values": [b["mean"] for b in buckets],
            "mins": [b["min"] for b in buckets],
            "maxs": [b["max"] for b in buckets],
            "days": [b["days"] for b in buckets],
        })
        if normalize:
            entry["normalized"] = [b["normalized"] for b in buckets]
            entry["scores"] = [b["score"] for b in buckets]
    return entry

def _composite_entry(composite: list[dict], resolution: str, verbose: bool) -> dict:
    if resolution == "daily":
        scores = [p["score"] for p in composite]
        dates = [p["date"] for p in composite]
        stats = {"score_avg": round(sum(scores) / len(scores), 1), "score_min": min(scores), "score_max": max(scores)}
        series = {"data": composite} if verbose else {"dates": dates, "scores": scores}
    else:
        dates = [b["start"] for b in composite]
        total_days = sum(b["days"] for b in composite)
        stats = {
            "score_avg": round(sum(b["mean"] * b["days"] for b in composite) / total_days, 1),
            "score_min": min(b["min"] for b in composite),
            "score_max": max(b["max"] for b in composite),
        }
        series = {"data": composite} if verbose else {
            "dates": dates,
            "scores": [b["mean"] for b in composite],
            "mins": [b["min"] for b in composite],
            "maxs": [b["max"] for b in composite],
            "days": [b["days"] for b in composite],
        }
    return {
        "resolution": resolution,
        "data_points": len(composite),
        "date_range": {"from": dates[0], "to": dates[-1]},
        **stats,
        **series,
    }

def _build_response(data: dict, resolution: str, normalize: bool, verbose: bool) -> dict:
    metrics_out = {}
    for key, info in data["metrics"].items():
        if resolution == "daily":
            if info["daily"]:
                metrics_out[key] = _daily_entry(info, normalize, verbose)
        elif info["buckets"]:
            metrics_out[key] = _bucket_entry(info, resolution, normalize, verbose)
    response = {"metrics": metrics_out}
    if normalize and data["composite"]:
        response["composite"] = _composite_entry(data["composite"], resolution, verbose)
    return response

async def _get_metric_data(args: dict, user_id: str, db: AsyncSession) -> dict:
    start = args.get("start_date")
    end = args.get("end_date")
    now = datetime.now(timezone.utc)
    cutoff = parse_iso_date(start) if start else now - timedelta(days=365)
    end_bound = HealthMetric.recorded_at <= now
    if end:
        end_dt = parse_iso_date(end)
        end_bound = (
            HealthMetric.recorded_at < end_dt + timedelta(days=1)
            if len(end.strip()) == 10 else HealthMetric.recorded_at <= end_dt
        )

    query = select(*METRIC_ROW_COLUMNS).where(
        HealthMetric.user_id == user_id,
        HealthMetric.recorded_at >= cutoff,
        end_bound,
    )
    metric_types = args.get("metric_types")
    if isinstance(metric_types, list) and metric_types:
        requested = {mt for key in metric_types if isinstance(key, str) for mt in metric_types_for(key)}
        query = query.where(HealthMetric.metric_type.in_(requested))
    rows = await fetch_all_tuples(await db.execute(query.order_by(HealthMetric.recorded_at.asc())))

    raw_smooth = args.get("smooth")
    smooth = int(raw_smooth) if raw_smooth is not None else 30
    normalize = args.get("normalize", True)
    composite_types = args.get("composite_types") if normalize else None
    verbose = bool(args.get("verbose", False))
    resolution = args.get("resolution")
    if resolution not in _RESOLUTIONS:
        resolution = _auto_resolution(rows)

    norms = await fetch_user_norms_by_series(db, user_id) if normalize else None
    tz = await fetch_user_timezone(db, user_id)
    if resolution == "daily":
        data = await run_cpu_bound(
            normalize_metrics_data, rows,
            smooth_days=smooth, composite_metric_types=composite_types, norms=norms, tz=tz,
        )
    else:
        data = await run_cpu_bound(
            bucket_metrics_data, rows, resolution,
            smooth_days=smooth, composite_metric_types=composite_types, norms=norms, tz=tz,
        )
    return await asyncio.to_thread(_build_response, data, resolution, normalize, verbose)

async def _create_metric(args: dict, user_id: str, db: AsyncSession) -> dict:
    recorded_at = args.get("recorded_at")
    if recorded_at:
        recorded_at = parse_iso_date(recorded_at)
    else:
        recorded_at = datetime.now(timezone.utc)

    metadata = args.get("metadata") or {}
    if "diastolic" in metadata and "parsed_value" not in metadata:
        metadata["parsed_value"] = {
            "systolic": metadata.get("systolic"),
            "diastolic": metadata.get("diastolic"),
            "pulse": metadata.get("pulse"),
        }

    metric = await create_metric_record(
        db,
        user_id=user_id,
        metric_type=args["metric_type"],
        value=args["value"],
        unit=args.get("unit"),
        recorded_at=recorded_at,
        source=args.get("source", "chat"),
        record_metadata=metadata,
        title_prefix="Chat Metric",
        summary_prefix="Chat metric",
    )
    return {
        "id": str(metric.id),
        "metric_type": metric.metric_type,
        "value": float(metric.value),
        "unit": metric.unit,
        "recorded_at": metric.recorded_at.isoformat(),
    }

METRICS_HANDLERS = {
    "query_metrics": _get_metric_data,
    "query_metric_types": _get_available_metric_types,
    "create_metric": _create_metric,
}