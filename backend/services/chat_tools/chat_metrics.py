import asyncio
from datetime import datetime, timezone, timedelta

from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession

from services.health_utils import fetch_user_norms_by_series, parse_iso_date
from services.document_ingest import create_generated_document
from services.metric_normalizer import normalize_metrics_data
from services.metric_lens import series_keys_for

from .helpers import HealthMetric

METRICS_SCHEMAS = [
    {
        "name": "query_metrics",
        "cost": "low",
        "requires": "metric_types from query_metric_types",
        "description": "Returns health metric time-series data with control over resolution, smoothing, and normalization. The response is keyed by series_key — multi-valued metric_types expand into one entry per measurable dimension. Composite Lifespan Score included when normalize=true, scored against the user's demographic norms when those exist.\n\nResolution MUST match date span — wrong resolution causes timeouts:\n- daily: <3 month spans only (~90 points). 730 points for 2 years WILL timeout.\n- weekly: 3-12 month spans (~52 points per year)\n- monthly: 1yr+ spans (~12 points per year)\nOmit resolution to auto-pick correctly.",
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
                    "description": "Data density. 'daily' = every point (use for <3 months). 'weekly' = every 7th point (multi-month). 'monthly' = every 30th point (year+). Auto-picked if omitted."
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
                    "description": "Output format. Default FALSE — returns parallel arrays (dates, values, etc.) which is the same information ~2x more compact. Set TRUE only if a downstream consumer requires per-point dict objects (rare). Both forms are lossless."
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

async def _get_metric_data(args: dict, user_id: str, db: AsyncSession) -> dict:
    start = args.get("start_date")
    end = args.get("end_date")
    cutoff = datetime.now(timezone.utc) - timedelta(days=365)
    end_dt = datetime.now(timezone.utc)

    if start:
        cutoff = parse_iso_date(start)
    if end:
        end_dt = parse_iso_date(end)

    query = (
        select(HealthMetric)
        .where(
            HealthMetric.user_id == user_id,
            HealthMetric.recorded_at >= cutoff,
            HealthMetric.recorded_at <= end_dt,
        )
        .order_by(HealthMetric.recorded_at.asc())
    )
    result = await db.execute(query)

    metric_types = args.get("metric_types")
    smooth = args.get("smooth", 30)
    normalize = args.get("normalize", True)
    composite_types = args.get("composite_types")
    verbose = bool(args.get("verbose", False))

    norms = await fetch_user_norms_by_series(db, user_id) if normalize else None

    def _materialize_and_normalize():
        rows = result.scalars().all()
        if metric_types and isinstance(metric_types, list) and len(metric_types) > 0:
            type_set = set(metric_types)
            rows = [r for r in rows if r.metric_type in type_set]
        return normalize_metrics_data(
            rows,
            smooth_days=smooth,
            composite_metric_types=composite_types if normalize else None,
            norms=norms,
        )

    data = await asyncio.to_thread(_materialize_and_normalize)

    resolution = args.get("resolution")
    def _build_response():
        nonlocal resolution
        if not resolution:
            date_range_days = 365
            if data["metrics"]:
                first_mt = next(iter(data["metrics"].values()))
                if first_mt["daily"]:
                    d0, d1 = first_mt["daily"][0]["date"], first_mt["daily"][-1]["date"]
                    date_range_days = (datetime.fromisoformat(d1) - datetime.fromisoformat(d0)).days
            resolution = "daily" if date_range_days <= 90 else ("weekly" if date_range_days <= 365 else "monthly")

        resolution_days = {"daily": 1, "weekly": 7, "monthly": 30}[resolution]

        result_out = {}
        for mt, info in data["metrics"].items():
            daily = info["daily"]
            if not daily:
                continue
            sampled = [daily[i] for i in range(0, len(daily), resolution_days)]
            dates = [p["date"] for p in sampled]
            raw_vals = [p["raw"] for p in sampled]

            entry = {
                "label": info["label"],
                "resolution": resolution,
                "data_points": len(sampled),
                "date_range": {"from": dates[0], "to": dates[-1]},
                "raw_avg": round(sum(raw_vals) / len(raw_vals), 2),
                "raw_min": min(raw_vals),
                "raw_max": max(raw_vals),
            }

            if normalize:
                scores = [p["score"] for p in sampled]
                entry.update({
                    "direction": info["direction"],
                    "range": info["range"],
                    "optimal": info["optimal"],
                    "weight": info["weight"],
                    "score_avg": round(sum(scores) / len(scores), 1),
                })
                if verbose:
                    entry["data"] = [{"date": p["date"], "raw": p["raw"], "normalized": p["normalized"], "score": p["score"]} for p in sampled]
                else:
                    entry["dates"] = dates
                    entry["values"] = raw_vals
                    entry["normalized"] = [p["normalized"] for p in sampled]
                    entry["scores"] = scores
            else:
                if verbose:
                    entry["data"] = [{"date": p["date"], "value": p["raw"]} for p in sampled]
                else:
                    entry["dates"] = dates
                    entry["values"] = raw_vals

            result_out[mt] = entry

        response = {"metrics": result_out}

        if normalize and data["composite"]:
            comp = data["composite"]
            comp_sampled = [comp[i] for i in range(0, len(comp), resolution_days)]
            comp_scores = [p["score"] for p in comp_sampled]
            comp_dates = [p["date"] for p in comp_sampled]
            composite_entry = {
                "resolution": resolution,
                "data_points": len(comp_sampled),
                "date_range": {"from": comp_dates[0], "to": comp_dates[-1]},
                "score_avg": round(sum(comp_scores) / len(comp_scores), 1),
                "score_min": min(comp_scores),
                "score_max": max(comp_scores),
            }
            if verbose:
                composite_entry["data"] = comp_sampled
            else:
                composite_entry["dates"] = comp_dates
                composite_entry["scores"] = comp_scores
            response["composite"] = composite_entry

        return response

    return await asyncio.to_thread(_build_response)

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

    doc = await create_generated_document(db,
        user_id=user_id,
        document_type="manual_metric",
        title=f"Chat Metric: {args['metric_type']}",
        extracted_data={
            "document_category": "manual_metric",
            "document_date": recorded_at.strftime("%Y-%m-%d"),
            "confidence": 1.0,
            "raw_summary": f"Chat metric: {args['metric_type']}",
            "extracted": {
                "metrics": [{
                    "name": args["metric_type"],
                    "value": args["value"],
                    "unit": args.get("unit"),
                    "date": recorded_at.strftime("%Y-%m-%d"),
                }],
                "supplements": [],
                "medications": [],
                "diagnoses": [],
                "appointments": [],
                "recommendations": [],
                "contacts": [],
                "orders": [],
            },
            "_meta": {"source": "chat", "projection_created": True},
        },
        content_md=f"# Chat Metric: {args['metric_type']}\n\nValue: {args['value']} {args.get('unit') or ''}".strip(),
        recorded_at=recorded_at,
    )
    await db.flush()
    metadata["document_id"] = str(doc.id)

    metric = HealthMetric(
        user_id=user_id,
        metric_type=args["metric_type"],
        value=args["value"],
        unit=args.get("unit"),
        source=args.get("source", "chat"),
        source_document_id=doc.id,
        recorded_at=recorded_at,
        record_metadata=metadata if metadata else None,
    )
    db.add(metric)
    await db.commit()
    await db.refresh(metric)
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
