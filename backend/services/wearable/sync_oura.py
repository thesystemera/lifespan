from datetime import date, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from services.wearable.clients import OuraClient
from services.wearable.helpers import (
    build_metric, to_float, parse_iso_time, dedup_and_insert_metrics,
    start_wearable_sync,
)


async def sync_oura_data(
    user_id: str,
    access_token: str,
    db: AsyncSession,
    days_back: int = 30,
) -> dict:
    client = OuraClient(access_token)
    metrics = []
    today = date.today()
    start = today - timedelta(days=days_back)

    def _day_start(day_str):
        return datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    try:
        try:
            for entry in await client.get_daily_sleep(start, today):
                day = entry.get("day")
                if not day:
                    continue
                contrib = entry.get("contributors", {}) or {}
                metrics.append(build_metric(user_id, "sleep_daily", {
                    "score": to_float(entry.get("score")),
                    "efficiency": to_float(entry.get("efficiency")),
                    "duration_minutes": to_float(entry.get("total_sleep_duration")) / 60 if entry.get("total_sleep_duration") else None,
                    "deep_minutes": to_float(contrib.get("deep_sleep")) / 60 if contrib.get("deep_sleep") else None,
                    "light_minutes": to_float(contrib.get("light_sleep")) / 60 if contrib.get("light_sleep") else None,
                    "rem_minutes": to_float(contrib.get("rem_sleep")) / 60 if contrib.get("rem_sleep") else None,
                    "latency": to_float(entry.get("latency")) / 60 if entry.get("latency") else None,
                }, "score", _day_start(day), "oura"))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        try:
            for entry in await client.get_daily_activity(start, today):
                day = entry.get("day")
                if not day:
                    continue
                metrics.append(build_metric(user_id, "steps_daily", {
                    "total_steps": entry.get("steps"),
                    "total_calories": to_float(entry.get("total_calories")),
                    "active_time_minutes": to_float(entry.get("active_calories")),
                }, "mixed", _day_start(day), "oura"))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        try:
            for entry in await client.get_daily_readiness(start, today):
                day = entry.get("day")
                if not day:
                    continue
                dt = _day_start(day)
                contrib = entry.get("contributors", {}) or {}

                resting_hr = to_float(entry.get("resting_heart_rate"))
                if resting_hr:
                    metrics.append(build_metric(user_id, "heart_rate_daily", {
                        "avg": None, "min": None, "max": None, "resting": resting_hr,
                    }, "bpm", dt, "oura"))

                hrv = to_float(contrib.get("hrv_balance"))
                if hrv:
                    metrics.append(build_metric(user_id, "hrv", hrv, "ms", dt, "oura"))

                temp = to_float(entry.get("body_temperature"))
                if temp:
                    metrics.append(build_metric(user_id, "skin_temperature", temp, "celsius", dt, "oura"))

                spo2 = to_float(contrib.get("spo2"))
                if spo2:
                    metrics.append(build_metric(user_id, "oxygen_saturation", spo2, "%", dt, "oura"))

                rr = to_float(contrib.get("respiratory_rate"))
                if rr:
                    metrics.append(build_metric(user_id, "respiratory_rate", rr, "breaths/min", dt, "oura"))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        try:
            for entry in await client.get_workout(start, today):
                started = parse_iso_time(entry.get("start_datetime"))
                if not started:
                    continue
                duration_sec = to_float(entry.get("duration"))
                metrics.append(build_metric(user_id, "exercise", {
                    "type": entry.get("activity"),
                    "duration_minutes": round(duration_sec / 60, 1) if duration_sec else None,
                    "calories": to_float(entry.get("calories")),
                    "intensity": entry.get("intensity"),
                }, "mixed", started, "oura"))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "oura", metrics)
    return {
        "metrics_fetched": len(metrics),
        "metrics_inserted": len(metrics) - skipped,
        "metrics_skipped": skipped,
    }


def start_integrations_oura_sync(user_id, access_token, db=None):
    async def _sync(session):
        return await sync_oura_data(user_id, access_token, session)
    return start_wearable_sync(user_id, "oura", _sync,
                               "Pulling Oura data (sleep, readiness, activity, HR, HRV, SpO2)…")
