from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from services import logger
from services.wearable.clients import OuraClient
from services.wearable.helpers import (
    build_metric, to_float, parse_iso_time, dedup_and_insert_metrics,
    start_wearable_sync,
)

_PARSE_ERRORS = (KeyError, TypeError, ValueError, AttributeError)

def _day_start(day_str: str) -> datetime:
    return datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)

def _minutes(seconds) -> float | None:
    value = to_float(seconds)
    return round(value / 60, 1) if value is not None else None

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
    end = today + timedelta(days=1)

    async def _section(label: str, fn):
        try:
            await fn()
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (403, 404):
                raise
            logger.integration("oura %s unavailable status=%s", label, e.response.status_code)
        except _PARSE_ERRORS as e:
            logger.integration("oura %s parse failed: %s", label, e)

    daily_scores: dict[str, float] = {}

    async def _daily_sleep():
        for entry in await client.get_daily_sleep(start, end):
            score = to_float(entry.get("score"))
            if entry.get("day") and score is not None:
                daily_scores[entry["day"]] = score

    async def _sleep_periods():
        for period in await client.get_sleep_periods(start, end):
            day = period.get("day")
            if not day or period.get("type") not in (None, "long_sleep"):
                continue
            dt = _day_start(day)
            metrics.append(build_metric(user_id, "sleep_daily", {
                "score": daily_scores.get(day),
                "efficiency": to_float(period.get("efficiency")),
                "duration_minutes": _minutes(period.get("total_sleep_duration")),
                "deep_minutes": _minutes(period.get("deep_sleep_duration")),
                "light_minutes": _minutes(period.get("light_sleep_duration")),
                "rem_minutes": _minutes(period.get("rem_sleep_duration")),
                "awake_minutes": _minutes(period.get("awake_time")),
                "latency": _minutes(period.get("latency")),
            }, "minutes", dt, "oura"))
            lowest_hr = to_float(period.get("lowest_heart_rate"))
            if lowest_hr:
                metrics.append(build_metric(user_id, "heart_rate_daily", {
                    "avg": to_float(period.get("average_heart_rate")), "min": lowest_hr, "max": None, "resting": lowest_hr,
                }, "bpm", dt, "oura"))
            hrv = to_float(period.get("average_hrv"))
            if hrv:
                metrics.append(build_metric(user_id, "hrv", hrv, "ms", dt, "oura"))
            breath = to_float(period.get("average_breath"))
            if breath:
                metrics.append(build_metric(user_id, "respiratory_rate", breath, "breaths/min", dt, "oura"))

    async def _activity():
        for entry in await client.get_daily_activity(start, end):
            day = entry.get("day")
            if not day:
                continue
            active_seconds = sum(to_float(entry.get(key)) or 0 for key in ("high_activity_time", "medium_activity_time"))
            metrics.append(build_metric(user_id, "steps_daily", {
                "total_steps": entry.get("steps"),
                "total_distance_m": to_float(entry.get("equivalent_walking_distance")),
                "total_calories": to_float(entry.get("total_calories")),
                "active_time_minutes": round(active_seconds / 60, 1) if active_seconds else None,
            }, "mixed", _day_start(day), "oura"))

    async def _spo2():
        for entry in await client.get_daily_spo2(start, end):
            day = entry.get("day")
            average = to_float((entry.get("spo2_percentage") or {}).get("average"))
            if day and average:
                metrics.append(build_metric(user_id, "oxygen_saturation", average, "%", _day_start(day), "oura"))

    async def _workouts():
        for entry in await client.get_workout(start, end):
            started = parse_iso_time(entry.get("start_datetime"))
            if not started:
                continue
            ended = parse_iso_time(entry.get("end_datetime"))
            duration_minutes = round((ended - started).total_seconds() / 60, 1) if ended else None
            metrics.append(build_metric(user_id, "exercise", {
                "type": entry.get("activity"),
                "duration_minutes": duration_minutes,
                "calories": to_float(entry.get("calories")),
                "intensity": entry.get("intensity"),
            }, "mixed", started, "oura"))

    try:
        await _section("daily_sleep", _daily_sleep)
        await _section("sleep", _sleep_periods)
        await _section("daily_activity", _activity)
        await _section("daily_spo2", _spo2)
        await _section("workout", _workouts)
    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "oura", metrics)
    return {
        "metrics_fetched": len(metrics),
        "metrics_inserted": len(metrics) - skipped,
        "metrics_skipped": skipped,
    }

def start_integrations_oura_sync(user_id: str, integration_id: str) -> dict:
    async def _sync(session: AsyncSession, access_token: str) -> dict:
        return await sync_oura_data(user_id, access_token, session)
    return start_wearable_sync(user_id, integration_id, "oura", _sync,
                               "Pulling Oura data (sleep, activity, HR, HRV, SpO2, workouts)…")
