from datetime import datetime, timedelta, timezone

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import MetricSnapshot
from services.health_utils import format_snapshot_flag_details

ANOMALY_SCHEMAS = [
    {
        "name": "query_metric_anomalies",
        "cost": "low",
        "description": (
            "Detect weeks where the user's multi-metric pattern diverged from their personal baseline. "
            "Uses embedding similarity — sees combined drift across ALL metrics simultaneously, "
            "not just single-threshold violations. Returns anomaly weeks with what specifically moved "
            "and whether the pattern matches a prior anomaly."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "timeframe": {
                    "type": "string",
                    "description": "How far back to look. '3m', '6m', or '1y'. Default '6m'."
                },
                "min_distance": {
                    "type": "number",
                    "description": "Minimum anomaly distance. Default 0.08. Lower = more sensitive."
                },
                "limit": {
                    "type": "integer",
                    "description": "Max anomaly results. Default 10."
                }
            },
            "required": []
        }
    },
]

async def _get_metric_anomalies(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    timeframe = args.get("timeframe", "6m")
    min_distance = args.get("min_distance", 0.08)
    limit = args.get("limit", 10)

    months = {"3m": 3, "6m": 6, "1y": 12}.get(timeframe, 6)
    cutoff = datetime.now(timezone.utc) - timedelta(days=months * 30)

    total_count = (await db.execute(
        select(func.count()).where(
            MetricSnapshot.user_id == user_id,
            MetricSnapshot.embedding.isnot(None),
        )
    )).scalar() or 0

    if total_count < 4:
        return [{"anomalies": [], "note": f"Need at least 4 weeks of data for baseline. Currently have {total_count}."}]

    anomalies = await db.execute(
        select(MetricSnapshot).where(
            MetricSnapshot.user_id == user_id,
            MetricSnapshot.distance_from_baseline >= min_distance,
            MetricSnapshot.week_start >= cutoff,
        ).order_by(MetricSnapshot.distance_from_baseline.desc()).limit(limit)
    )
    rows = anomalies.scalars().all()

    if not rows:
        return [{"anomalies": [], "timeframe": timeframe, "total_weeks": total_count,
                 "note": "No anomalous weeks detected. All weekly snapshots are within your personal baseline range."}]

    results = []
    for snap in rows:
        entry = {
            "week_start": snap.week_start.strftime("%Y-%m-%d"),
            "distance": round(snap.distance_from_baseline, 4),
            "flags": list(snap.flags.keys()) if snap.flags else [],
            "flag_details": format_snapshot_flag_details(snap.flags),
            "summary": snap.summary_text,
        }
        if snap.similar_to:
            entry["similar_to_week"] = snap.similar_to.get("week_start")
            entry["pattern_similarity"] = snap.similar_to.get("similarity")
        results.append(entry)

    return [{
        "anomalies": results,
        "timeframe": timeframe,
        "total_weeks": total_count,
        "interpretation": (
            "Distance measures how far this week's multi-metric pattern is from your personal baseline. "
            "0.00 = identical to baseline, ~0.15+ = significant deviation. "
            "Flags show which metrics moved most. similar_to_week indicates this pattern matches a prior anomaly."
        ),
    }]

ANOMALY_HANDLERS = {
    "query_metric_anomalies": _get_metric_anomalies,
}
