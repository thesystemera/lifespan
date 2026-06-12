from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from services.wearable.clients import FitbitClient
from services.wearable.helpers import (
    build_metric, to_float, parse_iso_time, parse_date, day_start,
    dedup_and_insert_metrics, start_wearable_sync,
)

async def sync_fitbit_data(
    user_id: str,
    access_token: str,
    db: AsyncSession,
    days_back: int = 30,
) -> dict:
    client = FitbitClient(access_token)
    metrics = []
    today = date.today()

    try:
        for i in range(days_back):
            d = today - timedelta(days=i)
            try:
                activity = await client.get_activity_summary(d)
                summary = activity.get("summary", {})
                steps = summary.get("steps")
                if steps:
                    metrics.append(build_metric(user_id, "steps_daily", {
                        "total_steps": steps,
                        "total_distance_m": to_float(summary.get("distances", [{}])[0].get("distance")),
                        "total_calories": to_float(summary.get("caloriesOut")),
                    }, "mixed", day_start(d), "fitbit"))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass

        for i in range(days_back):
            d = today - timedelta(days=i)
            try:
                sleep_data = await client.get_sleep(d)
                for sl in sleep_data.get("sleep", []):
                    start = parse_iso_time(sl.get("startTime"))
                    if not start:
                        continue
                    levels = sl.get("levels", {}).get("summary", {})
                    metrics.append(build_metric(user_id, "sleep_daily", {
                        "deep_minutes": to_float(levels.get("deep", {}).get("minutes")),
                        "light_minutes": to_float(levels.get("light", {}).get("minutes")),
                        "rem_minutes": to_float(levels.get("rem", {}).get("minutes")),
                        "awake_minutes": to_float(levels.get("wake", {}).get("minutes")),
                        "efficiency": to_float(sl.get("efficiency")),
                        "score": to_float(sl.get("sleepScore") or sl.get("efficiency")),
                        "duration_minutes": to_float(sl.get("duration")) / 60000 if sl.get("duration") else None,
                    }, "minutes", start, "fitbit"))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass

        for i in range(days_back):
            d = today - timedelta(days=i)
            try:
                hr_data = await client.get_heart_rate(d)
                resting = hr_data.get("activities-heart", [{}])[0].get("value", {}).get("restingHeartRate")
                if resting:
                    metrics.append(build_metric(user_id, "heart_rate_daily", {
                        "avg": None, "min": None, "max": None, "resting": resting,
                    }, "bpm", day_start(d), "fitbit"))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass

        try:
            weight_data = await client.get_weight(today - timedelta(days=days_back), today)
            for w in weight_data.get("weight", []):
                wdate = parse_date(w.get("date"))
                weight = to_float(w.get("weight"))
                if wdate and weight:
                    metrics.append(build_metric(user_id, "weight", weight, "kg", day_start(wdate), "fitbit"))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        for i in range(days_back):
            d = today - timedelta(days=i)
            try:
                spo2_data = await client.get_spo2(d)
                avg_val = spo2_data.get("value", {}).get("avg")
                if avg_val:
                    metrics.append(build_metric(user_id, "oxygen_saturation", avg_val, "%", day_start(d), "fitbit"))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass

        for i in range(days_back):
            d = today - timedelta(days=i)
            try:
                hrv_data = await client.get_hrv(d)
                daily = hrv_data.get("hrv", [{}])[0].get("value", {}).get("dailyRmssd")
                if daily:
                    metrics.append(build_metric(user_id, "hrv", daily, "ms", day_start(d), "fitbit"))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass

    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "fitbit", metrics)
    return {
        "metrics_fetched": len(metrics),
        "metrics_inserted": len(metrics) - skipped,
        "metrics_skipped": skipped,
    }


def start_integrations_fitbit_sync(user_id, access_token, refresh_token, db=None):
    async def _sync(session):
        return await sync_fitbit_data(user_id, access_token, session)
    return start_wearable_sync(user_id, "fitbit", _sync,
                               "Pulling Fitbit data (steps, sleep, HR, weight, SpO2, HRV)…")