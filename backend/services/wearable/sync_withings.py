from datetime import date, datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from services.wearable.clients import WithingsClient
from services.wearable.helpers import (
    build_metric, to_float, parse_date, day_start,
    dedup_and_insert_metrics, start_wearable_sync,
)

_MEAS_WEIGHT = 1
_MEAS_HEIGHT = 4
_MEAS_SYSTOLIC = 10
_MEAS_DIASTOLIC = 9
_MEAS_HEART_PULSE = 11
_MEAS_TEMP = 12
_MEAS_SPO2 = 54
_MEAS_BODY_TEMP = 71
_MEAS_RESP_RATE = 135
_MEAS_HRV = 136


async def sync_withings_data(
    user_id: str,
    access_token: str,
    db: AsyncSession,
    days_back: int = 90,
) -> dict:
    client = WithingsClient(access_token)
    metrics = []
    today = date.today()

    def _scaled(val, from_unit):
        if val is None:
            return None
        return float(val) * (10 ** (-from_unit))

    def _f(val):
        return to_float(val)

    def _m(user_id, metric_type, value, unit, recorded_at, metadata=None):
        return build_metric(user_id, metric_type, value, unit, recorded_at, "withings", metadata)

    try:
        try:
            groups = await client.get_measurements()
            for grp in groups:
                grp_date = _parse_epoch(grp.get("date"))
                if not grp_date:
                    continue

                measures = {m["type"]: m["value"] for m in grp.get("measures", [])}
                unit = grp.get("unit", 0)

                w = _scaled(measures.get(_MEAS_WEIGHT), unit)
                if w is not None:
                    metrics.append(_m(user_id, "weight", w, "kg", grp_date, {
                        "body_fat_pct": to_float(measures.get(6)),
                        "muscle_mass_kg": _scaled(measures.get(76), unit),
                    }))

                h = _scaled(measures.get(_MEAS_HEIGHT), unit)
                if h is not None:
                    metrics.append(_m(user_id, "height", h, "cm", grp_date))

                sys_val = _f(measures.get(_MEAS_SYSTOLIC))
                dia_val = _f(measures.get(_MEAS_DIASTOLIC))
                if sys_val or dia_val:
                    pulse = _f(measures.get(_MEAS_HEART_PULSE))
                    metrics.append(_m(user_id, "blood_pressure",
                        {"systolic": sys_val, "diastolic": dia_val, "pulse": pulse},
                        "mmHg", grp_date))

                hr = _f(measures.get(_MEAS_HEART_PULSE))
                if hr and not (sys_val or dia_val):
                    metrics.append(_m(user_id, "heart_rate", hr, "bpm", grp_date))

                spo2 = _f(measures.get(_MEAS_SPO2))
                if spo2:
                    metrics.append(_m(user_id, "oxygen_saturation", spo2, "%", grp_date))

                temp = _f(measures.get(_MEAS_BODY_TEMP) or measures.get(_MEAS_TEMP))
                if temp:
                    metrics.append(_m(user_id, "skin_temperature", temp, "celsius", grp_date))

                rr = _f(measures.get(_MEAS_RESP_RATE))
                if rr:
                    metrics.append(_m(user_id, "respiratory_rate", rr, "breaths/min", grp_date))

                hrv = _f(measures.get(_MEAS_HRV))
                if hrv:
                    metrics.append(_m(user_id, "hrv", hrv, "ms", grp_date))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        try:
            start = (today - timedelta(days=days_back)).strftime("%Y-%m-%d")
            end = today.strftime("%Y-%m-%d")
            for sl in await client.get_sleep(start, end):
                sdate = parse_date(sl.get("startdate"))
                if not sdate:
                    continue
                data = sl.get("data", {})
                deep_sec = data.get("deepduration", 0)
                light_sec = data.get("lightduration", 0)
                rem_sec = data.get("remduration", 0)
                awake_sec = data.get("wakeupduration", 0)
                metrics.append(_m(user_id, "sleep_daily", {
                    "deep_minutes": round(deep_sec / 60, 1),
                    "light_minutes": round(light_sec / 60, 1),
                    "rem_minutes": round(rem_sec / 60, 1),
                    "awake_minutes": round(awake_sec / 60, 1),
                }, "minutes", day_start(sdate)))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

        try:
            for act in await client.get_activity(
                (today - timedelta(days=days_back)).strftime("%Y-%m-%d"),
                today.strftime("%Y-%m-%d"),
            ):
                adate = parse_date(act.get("date"))
                if not adate:
                    continue
                steps = act.get("steps")
                if steps:
                    metrics.append(_m(user_id, "steps_daily", {
                        "total_steps": steps,
                        "total_distance_m": to_float(act.get("distance")),
                        "total_calories": to_float(act.get("calories")),
                        "active_time_minutes": to_float(act.get("active_time")),
                    }, "mixed", day_start(adate)))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass

    finally:
        await client.close()

    skipped = await dedup_and_insert_metrics(db, user_id, "withings", metrics)
    return {"metrics_fetched": len(metrics), "metrics_inserted": len(metrics) - skipped, "metrics_skipped": skipped}


def _parse_epoch(ts):
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def start_integrations_withings_sync(user_id, access_token, db=None):
    async def _sync(session):
        return await sync_withings_data(user_id, access_token, session)
    return start_wearable_sync(user_id, "withings", _sync,
                               "Pulling Withings data (weight, BP, sleep, activity, HR, SpO2)…")
