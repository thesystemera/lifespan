from datetime import date, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from services import logger
from services.wearable.clients import WithingsClient
from services.wearable.helpers import (
    build_metric, to_float, parse_date, day_start,
    dedup_and_insert_metrics, start_wearable_sync,
)

_MEAS_WEIGHT = 1
_MEAS_HEIGHT = 4
_MEAS_FAT_RATIO = 6
_MEAS_DIASTOLIC = 9
_MEAS_SYSTOLIC = 10
_MEAS_HEART_PULSE = 11
_MEAS_TEMP = 12
_MEAS_SPO2 = 54
_MEAS_BODY_TEMP = 71
_MEAS_SKIN_TEMP = 73
_MEAS_MUSCLE_MASS = 76

_PARSE_ERRORS = (KeyError, TypeError, ValueError, AttributeError)

def _parse_epoch(ts):
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None

def _scaled_measures(group: dict) -> dict[int, float]:
    out: dict[int, float] = {}
    for measure in group.get("measures") or []:
        try:
            out[int(measure["type"])] = float(measure["value"]) * (10 ** int(measure.get("unit", 0)))
        except _PARSE_ERRORS:
            continue
    return out

def _seconds_to_minutes(value) -> float | None:
    seconds = to_float(value)
    return round(seconds / 60, 1) if seconds is not None else None

async def sync_withings_data(
    user_id: str,
    access_token: str,
    db: AsyncSession,
    days_back: int = 90,
) -> dict:
    client = WithingsClient(access_token)
    metrics = []
    today = date.today()
    start_day = today - timedelta(days=days_back)
    start_ymd = start_day.strftime("%Y-%m-%d")
    end_ymd = today.strftime("%Y-%m-%d")

    def _m(metric_type, value, unit, recorded_at, metadata=None):
        return build_metric(user_id, metric_type, value, unit, recorded_at, "withings", metadata)

    try:
        try:
            groups = await client.get_measurements(
                int(day_start(start_day).timestamp()),
                int(datetime.now(timezone.utc).timestamp()),
            )
            for grp in groups:
                grp_date = _parse_epoch(grp.get("date"))
                if not grp_date:
                    continue
                measures = _scaled_measures(grp)

                weight = measures.get(_MEAS_WEIGHT)
                if weight is not None:
                    metrics.append(_m("weight", weight, "kg", grp_date, {
                        "body_fat_pct": measures.get(_MEAS_FAT_RATIO),
                        "muscle_mass_kg": measures.get(_MEAS_MUSCLE_MASS),
                    }))

                height = measures.get(_MEAS_HEIGHT)
                if height is not None:
                    metrics.append(_m("height", round(height * 100, 1), "cm", grp_date))

                sys_val = measures.get(_MEAS_SYSTOLIC)
                dia_val = measures.get(_MEAS_DIASTOLIC)
                pulse = measures.get(_MEAS_HEART_PULSE)
                if sys_val or dia_val:
                    metrics.append(_m("blood_pressure",
                        {"systolic": sys_val, "diastolic": dia_val, "pulse": pulse},
                        "mmHg", grp_date))
                elif pulse:
                    metrics.append(_m("heart_rate", pulse, "bpm", grp_date))

                spo2 = measures.get(_MEAS_SPO2)
                if spo2:
                    metrics.append(_m("oxygen_saturation", spo2, "%", grp_date))

                body_temp = measures.get(_MEAS_BODY_TEMP) or measures.get(_MEAS_TEMP)
                if body_temp:
                    metrics.append(_m("body_temperature", body_temp, "celsius", grp_date))

                skin_temp = measures.get(_MEAS_SKIN_TEMP)
                if skin_temp:
                    metrics.append(_m("skin_temperature", skin_temp, "celsius", grp_date))
        except _PARSE_ERRORS as e:
            logger.integration("withings measurements parse failed: %s", e)

        try:
            for sl in await client.get_sleep(start_ymd, end_ymd):
                sdate = parse_date(sl.get("date"))
                if not sdate:
                    continue
                data = sl.get("data") or {}
                metrics.append(_m("sleep_daily", {
                    "score": to_float(data.get("sleep_score")),
                    "efficiency": to_float(data.get("sleep_efficiency")),
                    "duration_minutes": _seconds_to_minutes(data.get("total_sleep_time")),
                    "deep_minutes": _seconds_to_minutes(data.get("deepsleepduration")),
                    "light_minutes": _seconds_to_minutes(data.get("lightsleepduration")),
                    "rem_minutes": _seconds_to_minutes(data.get("remsleepduration")),
                    "awake_minutes": _seconds_to_minutes(data.get("wakeupduration")),
                }, "minutes", day_start(sdate)))
        except _PARSE_ERRORS as e:
            logger.integration("withings sleep parse failed: %s", e)

        try:
            for act in await client.get_activity(start_ymd, end_ymd):
                adate = parse_date(act.get("date"))
                steps = act.get("steps")
                if not adate or not steps:
                    continue
                active_seconds = sum(to_float(act.get(key)) or 0 for key in ("moderate", "intense"))
                metrics.append(_m("steps_daily", {
                    "total_steps": steps,
                    "total_distance_m": to_float(act.get("distance")),
                    "total_calories": to_float(act.get("totalcalories") or act.get("calories")),
                    "active_time_minutes": round(active_seconds / 60, 1) if active_seconds else None,
                }, "mixed", day_start(adate)))
        except _PARSE_ERRORS as e:
            logger.integration("withings activity parse failed: %s", e)

    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "withings", metrics)
    return {"metrics_fetched": len(metrics), "metrics_inserted": len(metrics) - skipped, "metrics_skipped": skipped}

def start_integrations_withings_sync(user_id: str, integration_id: str) -> dict:
    async def _sync(session: AsyncSession, access_token: str) -> dict:
        return await sync_withings_data(user_id, access_token, session)
    return start_wearable_sync(user_id, integration_id, "withings", _sync,
                               "Pulling Withings data (weight, BP, sleep, activity, HR, SpO2)…")
