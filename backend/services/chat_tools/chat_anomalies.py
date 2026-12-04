from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from services.metric_anomaly import fetch_anomaly_weeks

settings = get_settings()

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
    min_distance = float(args.get("min_distance") or 0.08)
    limit = max(1, min(int(args.get("limit") or 10), 50))

    months = {"3m": 3, "6m": 6, "1y": 12}.get(timeframe, 6)
    cutoff = datetime.now(timezone.utc) - timedelta(days=months * 30)

    total_count, results = await fetch_anomaly_weeks(db, user_id, cutoff, min_distance, limit)

    if total_count < settings.ANOMALY_MIN_BASELINE_WEEKS:
        return [{"anomalies": [], "note": f"Need at least {settings.ANOMALY_MIN_BASELINE_WEEKS} weeks of data for baseline. Currently have {total_count}."}]

    if not results:
        return [{"anomalies": [], "timeframe": timeframe, "total_weeks": total_count,
                 "note": "No anomalous weeks detected. All weekly snapshots are within your personal baseline range."}]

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