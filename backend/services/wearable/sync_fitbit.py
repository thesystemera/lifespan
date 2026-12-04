from datetime import date, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from services import logger
from services.wearable.clients import FitbitClient
from services.wearable.helpers import (
    build_metric, to_float, parse_iso_time, parse_date, day_start,
    dedup_and_insert_metrics, start_wearable_sync,
)

_PARSE_ERRORS = (KeyError, TypeError, ValueError, AttributeError, IndexError)

def _skippable(e: httpx.HTTPStatusError) -> bool:
    return e.response.status_code in (403, 404)

async def sync_fitbit_data(
    user_id: str,
    access_token: str,
    db: AsyncSession,
    days_back: int = 30,
) -> dict:
    client = FitbitClient(access_token)
    metrics = []
    end = date.today()
    start = end - timedelta(days=days_back - 1)

    async def _section(label: str, fn):
        try:
            await fn()
        except httpx.HTTPStatusError as e:
            if not _skippable(e):
                raise
            logger.integration("fitbit %s unavailable status=%s", label, e.response.status_code)
        except _PARSE_ERRORS as e:
            logger.integration("fitbit %s parse failed: %s", label, e)

    async def _activity():
        steps = {row.get("dateTime"): to_float(row.get("value")) for row in await client.get_activity_series("steps", start, end)}
        distance = {row.get("dateTime"): to_float(row.get("value")) for row in await client.get_activity_series("distance", start, end)}
        calories = {row.get("dateTime"): to_float(row.get("value")) for row in await client.get_activity_series("calories", start, end)}
        for day_text, step_count in steps.items():
            d = parse_date(day_text)
            if not d or not step_count:
                continue
            km = distance.get(day_text)
            metrics.append(build_metric(user_id, "steps_daily", {
                "total_steps": step_count,
                "total_distance_m": km * 1000 if km is not None else None,
                "total_calories": calories.get(day_text),
            }, "mixed", day_start(d), "fitbit"))

    async def _sleep():
        for sl in await client.get_sleep_range(start, end):
            started = parse_iso_time(sl.get("startTime"))
            if not started:
                continue
            levels = (sl.get("levels") or {}).get("summary") or {}
            duration_ms = to_float(sl.get("duration"))
            metrics.append(build_metric(user_id, "sleep_daily", {
                "deep_minutes": to_float((levels.get("deep") or {}).get("minutes")),
                "light_minutes": to_float((levels.get("light") or {}).get("minutes")),
                "rem_minutes": to_float((levels.get("rem") or {}).get("minutes")),
                "awake_minutes": to_float((levels.get("wake") or {}).get("minutes")),
                "efficiency": to_float(sl.get("efficiency")),
                "duration_minutes": duration_ms / 60000 if duration_ms else None,
            }, "minutes", started, "fitbit"))

    async def _heart():
        for row in await client.get_heart_rate_range(start, end):
            d = parse_date(row.get("dateTime"))
            resting = to_float((row.get("value") or {}).get("restingHeartRate"))
            if d and resting:
                metrics.append(build_metric(user_id, "heart_rate_daily", {
                    "avg": None, "min": None, "max": None, "resting": resting,
                }, "bpm", day_start(d), "fitbit"))

    async def _weight():
        for w in await client.get_weight_logs(start, end):
            wdate = parse_date(w.get("date"))
            weight = to_float(w.get("weight"))
            if wdate and weight:
                metrics.append(build_metric(user_id, "weight", weight, "kg", day_start(wdate), "fitbit"))

    async def _spo2():
        for row in await client.get_spo2_range(start, end):
            d = parse_date(row.get("dateTime"))
            avg_val = to_float((row.get("value") or {}).get("avg"))
            if d and avg_val:
                metrics.append(build_metric(user_id, "oxygen_saturation", avg_val, "%", day_start(d), "fitbit"))

    async def _hrv():
        for row in await client.get_hrv_range(start, end):
            d = parse_date(row.get("dateTime"))
            daily = to_float((row.get("value") or {}).get("dailyRmssd"))
            if d and daily:
                metrics.append(build_metric(user_id, "hrv", daily, "ms", day_start(d), "fitbit"))

    try:
        await _section("activity", _activity)
        await _section("sleep", _sleep)
        await _section("heart", _heart)
        await _section("weight", _weight)
        await _section("spo2", _spo2)
        await _section("hrv", _hrv)
    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "fitbit", metrics)
    return {
        "metrics_fetched": len(metrics),
        "metrics_inserted": len(metrics) - skipped,
        "metrics_skipped": skipped,
    }

def start_integrations_fitbit_sync(user_id: str, integration_id: str) -> dict:
    async def _sync(session: AsyncSession, access_token: str) -> dict:
        return await sync_fitbit_data(user_id, access_token, session)
    return start_wearable_sync(user_id, integration_id, "fitbit", _sync,
                               "Pulling Fitbit data (steps, sleep, HR, weight, SpO2, HRV)…")
