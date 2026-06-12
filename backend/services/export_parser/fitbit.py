import asyncio
import json
import os
import shutil
import tempfile
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import HealthMetric
from services.export_parser.base_parser import BaseExportParser
from services.export_parser.wearable_import import extract_zip_with_progress, write_temp_upload
from services.health_utils import extract_scalar_value

_DAILY_SCALAR_PREFIXES = {
    "steps-": ("steps_daily", "steps"),
    "weight-": ("weight", "kg"),
    "bmi-": ("bmi", "kg/m²"),
    "body_fat_pct-": ("body_fat_percentage", "%"),
    "sleep_score-": ("sleep", "score"),
    "resting_heart_rate-": ("heart_rate_daily", "bpm"),
    "demographic_vo2_max-": ("vo2_max", "ml/kg/min"),
}

_STEPS_METADATA_PREFIXES = {
    "distance-": "total_distance_km",
    "calories-": "total_calories",
    "floors-": "total_floors",
}

_ACTIVE_MINUTES_PREFIXES = {
    "lightly_active_minutes-": "lightly_active",
    "moderately_active_minutes-": "moderately_active",
    "very_active_minutes-": "very_active",
    "sedentary_minutes-": "sedentary",
}

_COMPLEX_PREFIXES = ("heart_rate-", "sleep-", "exercise-", "activity-")

class FitbitParser(BaseExportParser):
    platform = "fitbit"

    def detect(self, path: str) -> bool:
        if os.path.isfile(path) and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                names = [n.lower() for n in zf.namelist()]
                return any("fitbit/" in n for n in names) or any(
                    os.path.basename(n).startswith(("steps-", "heart_rate-", "sleep-"))
                    for n in names if n.endswith(".json")
                )
        if os.path.isdir(path):
            for root_dir, dirs, files in os.walk(path):
                if any(d.lower() == "fitbit" for d in dirs):
                    return True
                if any(f.startswith(("steps-", "heart_rate-", "sleep-")) and f.endswith(".json") for f in files):
                    return True
            return False
        return False

    async def parse(self, path: str, user_id: str, emit=None) -> dict[str, Any]:
        stages = []
        extracted_dir = None

        async def _emit(stage: str, detail: dict | None = None):
            stages.append({"stage": stage, **(detail or {})})
            if emit:
                await emit(stage, detail or {})

        try:
            if os.path.isfile(path) and zipfile.is_zipfile(path):
                extracted_dir = tempfile.mkdtemp(prefix="fitbit_")
                await extract_zip_with_progress(path, extracted_dir, emit=emit, stages=stages)
            else:
                extracted_dir = path
                await _emit("using_existing_dir", {"path": extracted_dir})

            json_index = await asyncio.to_thread(self._index_jsons, extracted_dir)
            await _emit("indexed", {"file_count": sum(len(v) for v in json_index.values())})

            records = []
            for prefix, files in json_index.items():
                parsed = await asyncio.to_thread(self._parse_prefix, prefix, files, user_id)
                records.extend(parsed)
                if parsed:
                    await _emit("parsed", {"prefix": prefix, "files": len(files), "count": len(parsed)})

            aggregated = await asyncio.to_thread(self.aggregate, records)
            await _emit("aggregated", {"input_count": len(records), "output_count": len(aggregated)})

            return {
                "platform": self.platform,
                "stages": stages,
                "records": records,
                "aggregated": aggregated,
            }
        finally:
            if extracted_dir and extracted_dir != path and os.path.isdir(extracted_dir):
                shutil.rmtree(extracted_dir, ignore_errors=True)

    @staticmethod
    def _index_jsons(root: str) -> dict[str, list[str]]:
        known_prefixes = (
            list(_DAILY_SCALAR_PREFIXES.keys())
            + list(_STEPS_METADATA_PREFIXES.keys())
            + list(_ACTIVE_MINUTES_PREFIXES.keys())
            + list(_COMPLEX_PREFIXES)
            + ["time_in_heart_rate_zones-"]
        )
        index: dict[str, list[str]] = defaultdict(list)
        for dirpath, _, filenames in os.walk(root):
            for f in filenames:
                if not f.endswith(".json"):
                    continue
                for prefix in known_prefixes:
                    if f.startswith(prefix):
                        index[prefix].append(os.path.join(dirpath, f))
                        break
        return dict(index)

    def _parse_prefix(self, prefix: str, files: list[str], user_id: str) -> list[dict]:
        out = []
        for path in files:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, list):
                continue
            if prefix in _DAILY_SCALAR_PREFIXES:
                out.extend(self._norm_daily_scalar(data, prefix, user_id))
            elif prefix in _STEPS_METADATA_PREFIXES:
                out.extend(self._norm_steps_metadata(data, prefix, user_id))
            elif prefix in _ACTIVE_MINUTES_PREFIXES:
                out.extend(self._norm_active_minutes(data, prefix, user_id))
            elif prefix == "heart_rate-":
                out.extend(self._norm_heart_rate(data, user_id))
            elif prefix == "sleep-":
                out.extend(self._norm_sleep(data, user_id))
            elif prefix in ("activity-", "exercise-"):
                out.extend(self._norm_exercise(data, user_id))
            elif prefix == "time_in_heart_rate_zones-":
                out.extend(self._norm_hr_zones(data, user_id))
        return out

    def _norm_daily_scalar(self, data: list, prefix: str, user_id: str) -> list[dict]:
        metric_type, unit = _DAILY_SCALAR_PREFIXES[prefix]
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("dateTime", ""))
            if not dt:
                continue
            val = self._parse_float(entry.get("value"))
            if val is None:
                continue
            if metric_type == "heart_rate_daily":
                out.append(self._base_record(metric_type, user_id, {"resting": val}, unit, dt, {"_pre_aggregated": True}))
            elif metric_type == "steps_daily":
                out.append(self._base_record(metric_type, user_id, {"total_steps": int(val)}, unit, dt, {"_pre_aggregated": True}))
            else:
                out.append(self._base_record(metric_type, user_id, val, unit, dt, {}))
        return out

    def _norm_steps_metadata(self, data: list, prefix: str, user_id: str) -> list[dict]:
        key = _STEPS_METADATA_PREFIXES[prefix]
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("dateTime", ""))
            if not dt:
                continue
            val = self._parse_float(entry.get("value"))
            if val is None:
                continue
            out.append(self._base_record("steps_daily", user_id, {key: val}, "mixed", dt, {"_pre_aggregated": True, "_merge_key": key}))
        return out

    def _norm_active_minutes(self, data: list, prefix: str, user_id: str) -> list[dict]:
        category = _ACTIVE_MINUTES_PREFIXES[prefix]
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("dateTime", ""))
            if not dt:
                continue
            val = self._parse_float(entry.get("value"))
            if val is None:
                continue
            out.append(self._base_record("activity_summary", user_id, {category: val}, "minutes", dt, {"_merge_category": category}))
        return out

    def _norm_heart_rate(self, data: list, user_id: str) -> list[dict]:
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("dateTime", ""))
            if not dt:
                continue
            value = entry.get("value")
            if isinstance(value, dict):
                resting = self._parse_float(value.get("restingHeartRate"))
                zones = value.get("heartRateZones") or []
                cardio_score = self._parse_float(value.get("cardioScore"))
                if resting is None and not zones:
                    continue
                meta = {"_pre_aggregated": True}
                if cardio_score is not None:
                    meta["cardio_score"] = cardio_score
                if zones:
                    meta["zones"] = zones
                payload = {"resting": resting} if resting is not None else {}
                if zones:
                    payload["zones"] = zones
                out.append(self._base_record("heart_rate_daily", user_id, payload, "bpm", dt, meta))
            else:
                val = self._parse_float(value)
                if val is not None:
                    out.append(self._base_record("heart_rate", user_id, val, "bpm", dt, {}))
        return out

    _FITBIT_STAGE_MAP = {"deep": "deep", "light": "light", "rem": "rem", "wake": "awake", "awake": "awake", "restless": "awake", "asleep": "light"}

    def _norm_sleep(self, data: list, user_id: str) -> list[dict]:
        out = []
        for entry in data:
            date_str = entry.get("dateOfSleep") or entry.get("startTime")
            dt = self._parse_time(date_str)
            if not dt:
                continue
            summary = (entry.get("levels") or {}).get("summary") or {}

            def _stage_min(key: str) -> float | None:
                s = summary.get(key)
                if isinstance(s, dict):
                    return self._parse_float(s.get("minutes"))
                return None

            deep_min = _stage_min("deep")
            light_min = _stage_min("light")
            rem_min = _stage_min("rem")
            wake_min = _stage_min("wake")
            raw_data = (entry.get("levels") or {}).get("data") or []
            transitions = len(raw_data)
            efficiency = self._parse_float(entry.get("efficiency"))
            minutes_asleep = self._parse_float(entry.get("minutesAsleep"))
            minutes_awake = self._parse_float(entry.get("minutesAwake"))

            timeline: list[dict] = []
            for seg in raw_data:
                seg_dt = self._parse_time(seg.get("dateTime", ""))
                seg_sec = self._parse_float(seg.get("seconds"))
                raw_stage = seg.get("level", "")
                stage = self._FITBIT_STAGE_MAP.get(str(raw_stage).lower())
                if not (seg_dt and seg_sec and stage):
                    continue
                timeline.append({"t": int(seg_dt.timestamp()), "d": round(seg_sec / 60, 1), "s": stage})
            timeline.sort(key=lambda x: x["t"])

            payload = {
                "deep_minutes": deep_min,
                "light_minutes": light_min,
                "rem_minutes": rem_min,
                "awake_minutes": wake_min if wake_min is not None else minutes_awake,
                "stage_transitions": transitions,
                "duration_minutes": minutes_asleep,
                "efficiency": efficiency,
                "timeline": timeline,
            }
            if not any(v for v in (deep_min, light_min, rem_min, minutes_asleep)):
                continue
            out.append(self._base_record("sleep_daily", user_id, payload, "minutes", dt, {"_pre_aggregated": True}))
        return out

    def _norm_exercise(self, data: list, user_id: str) -> list[dict]:
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("startTime") or entry.get("dateTime"))
            if not dt:
                continue
            duration_ms = self._parse_float(entry.get("duration"))
            duration_min = round(duration_ms / 60000, 2) if duration_ms else None
            payload = {
                "type": entry.get("activityName") or entry.get("activityTypeId"),
                "duration_minutes": duration_min,
                "calories": self._parse_float(entry.get("calories")),
                "distance_m": (self._parse_float(entry.get("distance")) or 0) * 1000 or None,
                "steps": self._parse_float(entry.get("steps")),
                "mean_heart_rate": self._parse_float(entry.get("averageHeartRate")),
            }
            out.append(self._base_record("exercise", user_id, payload, "mixed", dt, {}))
        return out

    def _norm_hr_zones(self, data: list, user_id: str) -> list[dict]:
        out = []
        for entry in data:
            dt = self._parse_time(entry.get("dateTime", ""))
            if not dt:
                continue
            zones = entry.get("value")
            if not zones:
                continue
            out.append(self._base_record("heart_rate_daily", user_id, {"zones": zones}, "bpm", dt, {"_pre_aggregated": True, "_merge_key": "zones"}))
        return out

    @staticmethod
    def _parse_time(val: Any) -> datetime | None:
        if val is None or val == "":
            return None
        s = str(val).strip()
        formats = (
            "%m/%d/%y %H:%M:%S",
            "%m/%d/%y",
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        )
        for fmt in formats:
            try:
                dt = datetime.strptime(s, fmt)
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    @staticmethod
    def _parse_float(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _base_record(metric_type: str, user_id: str, value: Any, unit: str, recorded_at: datetime, metadata: dict | None = None) -> dict:
        return {
            "user_id": user_id,
            "metric_type": metric_type,
            "value": value,
            "unit": unit,
            "source": "fitbit",
            "recorded_at": recorded_at.isoformat() if recorded_at else None,
            "record_metadata": metadata or {},
        }

    def aggregate(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged_by_day: dict[tuple[str, str], dict] = {}
        passthrough: list[dict] = []

        for rec in records:
            mt = rec["metric_type"]
            dt_str = rec.get("recorded_at", "")
            if not dt_str:
                continue
            day = dt_str[:10]

            if mt in ("steps_daily", "heart_rate_daily", "activity_summary", "sleep_daily"):
                key = (mt, day)
                if key not in merged_by_day:
                    merged_by_day[key] = {
                        "user_id": rec["user_id"],
                        "metric_type": mt,
                        "value": {},
                        "unit": rec.get("unit", "mixed"),
                        "source": "fitbit",
                        "recorded_at": dt_str,
                        "record_metadata": {"_pre_aggregated": True, "aggregation": "daily"},
                    }
                target = merged_by_day[key]["value"]
                if isinstance(rec.get("value"), dict):
                    for k, v in rec["value"].items():
                        if v is None:
                            continue
                        if k in target and isinstance(target[k], (int, float)) and isinstance(v, (int, float)) and k not in ("total_steps", "resting", "duration_minutes", "efficiency"):
                            target[k] = target[k] + v
                        else:
                            target[k] = v
            else:
                passthrough.append(rec)

        for rec in merged_by_day.values():
            val = rec["value"]
            if rec["metric_type"] == "activity_summary":
                active_total = sum(
                    val.get(k, 0) or 0
                    for k in ("lightly_active", "moderately_active", "very_active")
                )
                if active_total:
                    val["active_time_minutes"] = active_total
            if rec["metric_type"] == "steps_daily" and "total_distance_km" in val:
                km = val.pop("total_distance_km")
                if isinstance(km, (int, float)):
                    val["total_distance_m"] = round(km * 1000, 1)

        return list(merged_by_day.values()) + passthrough

async def import_fitbit_zip(
    content: bytes,
    user_id: str,
    db: AsyncSession,
    *,
    emit=None,
    dedup: bool = True,
    source_document_id: str | None = None,
) -> dict:
    source_document_uuid = UUID(source_document_id) if source_document_id else None

    tmp_path = await asyncio.to_thread(write_temp_upload, content, ".zip")

    try:
        parser = FitbitParser()
        result = await parser.parse(
            tmp_path,
            user_id=user_id,
            emit=emit,
        )

        records = result.get("aggregated", result.get("records", []))

        db_records = []
        for rec in records:
            raw_value = rec.get("value")
            scalar_value = extract_scalar_value(raw_value, rec.get("metric_type", "unknown"))

            unit = rec.get("unit", "")
            if isinstance(raw_value, dict) and not unit:
                unit = "mixed"

            recorded_at = None
            if rec.get("recorded_at"):
                try:
                    recorded_at = datetime.fromisoformat(rec["recorded_at"])
                except (ValueError, TypeError):
                    pass
            if not recorded_at:
                recorded_at = datetime.now(timezone.utc)

            meta = {
                "parsed_value": raw_value,
                "parsed_unit": rec.get("unit"),
                **(rec.get("record_metadata") or {}),
            }
            if source_document_id:
                meta["_source_document_id"] = source_document_id
            db_records.append(HealthMetric(
                user_id=user_id,
                metric_type=rec.get("metric_type", "unknown"),
                value=scalar_value,
                unit=unit,
                source=rec.get("source", "fitbit"),
                source_document_id=source_document_uuid,
                recorded_at=recorded_at,
                record_metadata=meta,
            ))

        skipped = 0
        if dedup and db_records:
            dates = [r.recorded_at for r in db_records if r.recorded_at]
            if dates:
                min_dt = min(dates)
                max_dt = max(dates)
                db_result = await db.execute(
                    select(HealthMetric.user_id, HealthMetric.metric_type,
                           HealthMetric.source, HealthMetric.recorded_at)
                    .where(
                        HealthMetric.user_id == user_id,
                        HealthMetric.source == "fitbit",
                        HealthMetric.recorded_at >= min_dt,
                        HealthMetric.recorded_at <= max_dt,
                    )
                )
                existing_keys = set()
                for row in db_result.all():
                    existing_keys.add((str(row[0]), row[1], row[2], row[3]))

                new_records = []
                for r in db_records:
                    key = (str(r.user_id), r.metric_type, r.source, r.recorded_at)
                    if key in existing_keys:
                        skipped += 1
                    else:
                        new_records.append(r)
                db_records = new_records

        if db_records:
            db.add_all(db_records)

        dates = [r.recorded_at for r in db_records if r.recorded_at]
        date_range = None
        if dates:
            date_range = {
                "from": min(dates).isoformat(),
                "to": max(dates).isoformat(),
            }

        return {
            "platform": result["platform"],
            "stages": result.get("stages", []),
            "records_raw": len(records),
            "metrics": db_records,
            "skipped": skipped,
            "date_range": date_range,
        }
    finally:
        try:
            if os.path.exists(tmp_path):
                await asyncio.to_thread(os.remove, tmp_path)
        except OSError:
            pass
