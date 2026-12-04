import asyncio
import csv
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from services import logger
from services.export_parser.base_parser import BaseExportParser
from services.export_parser.wearable_import import (
    build_metric_insert_rows,
    emit_import_stage,
    extract_zip_with_progress,
    metric_date_range,
    persist_metric_rows,
)

_USEFUL_CSVS = {
    "com.samsung.shealth.blood_pressure": "blood_pressure",
    "com.samsung.shealth.tracker.heart_rate": "heart_rate",
    "com.samsung.shealth.tracker.oxygen_saturation": "oxygen_saturation",
    "com.samsung.shealth.sleep": "sleep",
    "com.samsung.health.sleep_stage": "sleep_stage",
    "com.samsung.health.weight": "weight",
    "com.samsung.shealth.tracker.pedometer_day_summary": "pedometer_summary",
    "com.samsung.shealth.step_daily_trend": "step_trend",
    "com.samsung.shealth.tracker.pedometer_step_count": "pedometer",
    "com.samsung.shealth.stress": "stress",
    "com.samsung.health.hrv": "hrv",
    "com.samsung.health.skin_temperature": "skin_temperature",
    "com.samsung.health.respiratory_rate": "respiratory_rate",
    "com.samsung.shealth.activity.day_summary": "activity_day_summary",
    "com.samsung.shealth.exercise": "exercise",
    "com.samsung.health.height": "height",
    "com.samsung.shealth.tracker.floors_day_summary": "floors_day_summary",
    "com.samsung.shealth.calories_burned.details": "calories_day_summary",
    "com.samsung.shealth.vitality_score": "vitality_score",
    "com.samsung.health.movement": "movement",
    "com.samsung.shealth.exercise.recovery_heart_rate": "recovery_hr",
}

_EXACT_CSV_SUFFIX = re.compile(r"(\.\d+)?\.csv")
_TIME_OFFSET = re.compile(r"UTC([+-])(\d{2}):?(\d{2})")

_JSON_DATATYPES = {
    "sleep": "com.samsung.health.sleep",
    "hrv": "com.samsung.health.hrv",
    "movement": "com.samsung.health.movement",
    "recovery_hr": "com.samsung.shealth.exercise.recovery_heart_rate",
    "stress": "com.samsung.shealth.stress",
}
_JSON_DATATYPE_NAMES = frozenset(_JSON_DATATYPES.values())

def _is_useful_member(name: str) -> bool:
    parts = [part for part in name.replace("\\", "/").split("/") if part]
    if not parts:
        return False
    basename = parts[-1]
    if basename.endswith(".csv"):
        return any(basename.startswith(prefix) for prefix in _USEFUL_CSVS)
    if "jsons" in parts[:-1]:
        index = parts.index("jsons")
        return index + 1 < len(parts) - 1 and parts[index + 1] in _JSON_DATATYPE_NAMES
    return False

_STEP_SOURCE_PREFIXES = (
    "com.samsung.shealth.tracker.pedometer_day_summary",
    "com.samsung.shealth.step_daily_trend",
    "com.samsung.shealth.tracker.pedometer_step_count",
)

_SIMPLE_SPECS = {
    "heart_rate": {
        "time_field": "com.samsung.health.heart_rate.start_time",
        "value_field": "com.samsung.health.heart_rate.heart_rate",
        "output_metric": "heart_rate",
        "unit": "bpm",
        "meta_fields": {
            "max": "com.samsung.health.heart_rate.max",
            "min": "com.samsung.health.heart_rate.min",
            "device": "com.samsung.health.heart_rate.deviceuuid",
            "beat_type": "com.samsung.health.heart_rate.heart_beat_type",
        },
    },
    "oxygen_saturation": {
        "time_field": "com.samsung.health.oxygen_saturation.start_time",
        "value_field": "com.samsung.health.oxygen_saturation.spo2",
        "output_metric": "oxygen_saturation",
        "unit": "%",
        "meta_fields": {
            "heart_rate": "com.samsung.health.oxygen_saturation.heart_rate",
            "device": "com.samsung.health.oxygen_saturation.deviceuuid",
        },
    },
    "stress": {
        "time_field": "start_time",
        "value_field": "score",
        "output_metric": "stress",
        "unit": "score",
        "meta_fields": {"device": "deviceuuid", "binning_file": "binning_data",
                        "score_max": "max", "score_min": "min"},
    },
    "skin_temperature": {
        "time_field": "start_time",
        "value_field": "temperature",
        "output_metric": "skin_temperature",
        "unit": "celsius",
        "meta_fields": {"device": "deviceuuid"},
    },
    "respiratory_rate": {
        "time_field": "start_time",
        "value_field": "average",
        "output_metric": "respiratory_rate",
        "unit": "breaths/min",
        "meta_fields": {"device": "deviceuuid"},
    },
    "height": {
        "time_field": "start_time",
        "value_field": "height",
        "output_metric": "height",
        "unit": "cm",
    },
}

_STEP_SPECS = {
    "pedometer": {
        "time_mode": "datetime",
        "time_field": "com.samsung.health.step_count.start_time",
        "value_field": "com.samsung.health.step_count.count",
        "pre_aggregated": False,
        "meta_fields": {
            "distance": "com.samsung.health.step_count.distance",
            "calories": "com.samsung.health.step_count.calorie",
            "speed": "com.samsung.health.step_count.speed",
        },
    },
    "step_trend": {
        "time_mode": "epoch_ms",
        "time_field": "day_time",
        "value_field": "count",
        "pre_aggregated": True,
        "meta_fields": {
            "distance": "distance",
            "calories": "calorie",
            "speed": "speed",
        },
    },
    "pedometer_summary": {
        "time_mode": "epoch_ms",
        "time_field": "day_time",
        "value_field": "step_count",
        "pre_aggregated": True,
        "meta_fields": {
            "distance": "distance",
            "calories": "calorie",
            "active_time_ms": "active_time",
            "run_step_count": "run_step_count",
            "walk_step_count": "walk_step_count",
        },
    },
}

class SamsungHealthParser(BaseExportParser):
    platform = "samsung_health"
    _json_index: dict[tuple[str, str], str] = {}

    async def parse(self, path: str, user_id: str, emit=None) -> dict[str, Any]:
        stages = []
        extracted_dir = None
        parse_start = time.time()
        phase_start = time.time()
        phase_name = "start"

        async def _emit(stage: str, detail: dict | None = None):
            stages.append({"stage": stage, **(detail or {})})
            if emit:
                await emit(stage, detail or {})

        async def _phase(stage: str, detail: dict | None = None):
            nonlocal phase_start, phase_name
            now = time.time()
            if phase_name:
                logger.latency("Samsung import phase %s %.0fms", phase_name, (now - phase_start) * 1000)
            phase_name = stage
            phase_start = now
            await _emit(stage, detail)

        try:
            if os.path.isfile(path) and zipfile.is_zipfile(path):
                extracted_dir = tempfile.mkdtemp(prefix="samsung_health_")
                phase_name = "unpacking"
                phase_start = time.time()
                await extract_zip_with_progress(
                    path,
                    extracted_dir,
                    emit=emit,
                    stages=stages,
                    predicate=_is_useful_member,
                )
            else:
                extracted_dir = path
                await _phase("using_existing_dir", {"path": extracted_dir})

            await _phase("indexing_started", {"path": extracted_dir})
            csv_index = await asyncio.to_thread(self._index_csvs, extracted_dir)
            json_index = await asyncio.to_thread(self._index_jsons, extracted_dir)
            await _phase("indexed", {"csv_count": len(csv_index), "json_count": len(json_index)})
            phase_name = "parsing"
            phase_start = time.time()

            records_raw = 0
            aggregated: list[dict[str, Any]] = []
            has_step_source = False
            total_csvs = len(_USEFUL_CSVS)
            for idx, (prefix, metric_type) in enumerate(_USEFUL_CSVS.items(), 1):
                csv_path = csv_index.get(prefix)
                if not csv_path:
                    continue
                if prefix in _STEP_SOURCE_PREFIXES and has_step_source:
                    await _emit("skipped", {"metric_type": metric_type, "reason": "higher_priority_step_source_present"})
                    continue
                await _emit("parsing_started", {"metric_type": metric_type, "progress": f"{idx}/{total_csvs}"})
                parsed_count, file_records = await run_cpu_bound(
                    _parse_samsung_csv,
                    csv_path,
                    _json_subset(json_index, metric_type),
                    metric_type,
                    user_id,
                )
                if prefix in _STEP_SOURCE_PREFIXES and parsed_count:
                    has_step_source = True
                records_raw += parsed_count
                aggregated.extend(file_records)
                await _emit("parsed", {"metric_type": metric_type, "count": parsed_count, "progress": f"{idx}/{total_csvs}"})

            await _phase("aggregated", {"input_count": records_raw, "output_count": len(aggregated)})
            logger.latency("Samsung import parse total %.0fms", (time.time() - parse_start) * 1000)

            return {
                "platform": self.platform,
                "stages": stages,
                "records_raw": records_raw,
                "aggregated": aggregated,
            }
        finally:
            if extracted_dir and extracted_dir != path and os.path.isdir(extracted_dir):
                await asyncio.to_thread(shutil.rmtree, extracted_dir, ignore_errors=True)

    @staticmethod
    def _index_csvs(root: str) -> dict[str, str]:
        index: dict[str, str] = {}
        ranks: dict[str, int] = {}
        for dirpath, _, filenames in os.walk(root):
            for f in filenames:
                if not f.endswith(".csv"):
                    continue
                for prefix in _USEFUL_CSVS:
                    if not f.startswith(prefix):
                        continue
                    rest = f[len(prefix):]
                    rank = 2 if _EXACT_CSV_SUFFIX.fullmatch(rest) else (1 if rest.startswith(".") else 0)
                    if rank > ranks.get(prefix, -1):
                        index[prefix] = os.path.join(dirpath, f)
                        ranks[prefix] = rank
        return index

    @staticmethod
    def _index_jsons(root: str) -> dict[tuple[str, str], str]:
        index: dict[tuple[str, str], str] = {}
        json_dir = os.path.join(root, "jsons")
        if not os.path.isdir(json_dir):
            return index
        for dirpath, _, filenames in os.walk(json_dir):
            rel = os.path.relpath(dirpath, json_dir)
            datatype = rel.split(os.sep)[0] if rel != "." else ""
            for f in filenames:
                index[(datatype, f)] = os.path.join(dirpath, f)
        return index

    @staticmethod
    def _iter_csv_rows(path: str) -> Iterator[dict[str, Any]]:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            f.readline()
            for row in csv.DictReader(f):
                if any(v for v in row.values() if v):
                    yield row

    def _normalize_rows(self, rows, metric_type: str, user_id: str) -> list[dict]:
        if metric_type in _SIMPLE_SPECS:
            return self._norm_scalar(rows, _SIMPLE_SPECS[metric_type], user_id)
        if metric_type in _STEP_SPECS:
            return self._norm_steps(rows, _STEP_SPECS[metric_type], user_id)
        normalizers = {
            "blood_pressure": self._norm_blood_pressure,
            "sleep": self._norm_sleep,
            "sleep_stage": self._norm_sleep_stage,
            "weight": self._norm_weight,
            "hrv": self._norm_hrv,
            "activity_day_summary": self._norm_activity_day_summary,
            "exercise": self._norm_exercise,
            "floors_day_summary": self._norm_floors_day_summary,
            "calories_day_summary": self._norm_calories_day_summary,
            "vitality_score": self._norm_vitality_score,
            "movement": self._norm_movement,
            "recovery_hr": self._norm_recovery_hr,
        }
        fn = normalizers.get(metric_type)
        if not fn:
            return []
        return fn(rows, user_id)

    def _norm_scalar(self, rows: list[dict], spec: dict, user_id: str) -> list[dict]:
        out = []
        time_field = spec["time_field"]
        value_field = spec["value_field"]
        output_metric = spec["output_metric"]
        unit = spec["unit"]
        meta_fields = spec.get("meta_fields") or {}

        for r in rows:
            dt = self._row_time(r, time_field)
            if not dt:
                continue
            val = self._parse_float(r.get(value_field, ""))
            if val is None:
                continue
            meta = {}
            for mk, mf in meta_fields.items():
                raw = r.get(mf, "")
                parsed = self._parse_float(raw)
                meta[mk] = parsed if parsed is not None else (raw or None)
            out.append(self._base_record(output_metric, user_id, val, unit, dt, meta))
        return out

    def _norm_steps(self, rows: list[dict], spec: dict, user_id: str) -> list[dict]:
        out = []
        time_mode = spec["time_mode"]
        time_field = spec["time_field"]
        value_field = spec["value_field"]
        meta_fields = spec.get("meta_fields") or {}
        pre_aggregated = bool(spec.get("pre_aggregated"))

        for r in rows:
            if time_mode == "epoch_ms":
                epoch_ms = self._parse_float(r.get(time_field, ""))
                if epoch_ms is None:
                    continue
                dt = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
            else:
                dt = self._row_time(r, time_field)
                if not dt:
                    continue
            steps = self._parse_float(r.get(value_field, ""))
            if steps is None:
                continue
            meta = {"_pre_aggregated": pre_aggregated} if pre_aggregated else {}
            for mk, mf in meta_fields.items():
                raw = r.get(mf, "")
                parsed = self._parse_float(raw)
                meta[mk] = parsed if parsed is not None else (raw or None)
            out.append(self._base_record("steps", user_id, steps, "steps", dt, meta))
        return out

    @staticmethod
    def _parse_time(val: str, tz: timezone | None = None) -> datetime | None:
        if not val:
            return None
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(val, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(val)
            except ValueError:
                return None
        if tz is not None and dt.tzinfo is not None:
            return dt.astimezone(tz)
        return dt

    @staticmethod
    def _row_offset(r: dict, time_field: str) -> timezone | None:
        prefix = time_field.rpartition(".")[0]
        raw = (r.get(f"{prefix}.time_offset") if prefix else None) or r.get("time_offset")
        match = _TIME_OFFSET.fullmatch(str(raw or "").strip())
        if not match:
            return None
        minutes = int(match.group(2)) * 60 + int(match.group(3))
        return timezone(timedelta(minutes=-minutes if match.group(1) == "-" else minutes))

    def _row_time(self, r: dict, time_field: str) -> datetime | None:
        return self._parse_time(r.get(time_field, ""), self._row_offset(r, time_field))

    @staticmethod
    def _parse_float(val: str) -> float | None:
        try:
            return float(val) if val else None
        except ValueError:
            return None

    def _load_json_extra(self, datatype: str, filename: str) -> dict:
        if not filename:
            return {}
        path = self._json_index.get((datatype, filename))
        if not path:
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _base_record(metric_type: str, user_id: str, value: Any, unit: str, recorded_at: datetime, metadata: dict | None = None) -> dict:
        return {
            "user_id": user_id,
            "metric_type": metric_type,
            "value": value,
            "unit": unit,
            "source": "samsung_health",
            "recorded_at": recorded_at.isoformat() if recorded_at else None,
            "record_metadata": metadata or {},
        }

    def _norm_blood_pressure(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._row_time(r, "com.samsung.health.blood_pressure.start_time")
            if not dt:
                continue
            systolic = self._parse_float(r.get("com.samsung.health.blood_pressure.systolic", ""))
            diastolic = self._parse_float(r.get("com.samsung.health.blood_pressure.diastolic", ""))
            pulse = self._parse_float(r.get("com.samsung.health.blood_pressure.pulse", ""))
            if systolic is None or diastolic is None:
                continue
            out.append(self._base_record("blood_pressure", user_id, {"systolic": systolic, "diastolic": diastolic, "pulse": pulse}, "mmHg", dt, {"device": r.get("com.samsung.health.blood_pressure.deviceuuid")}))
        return out

    def _norm_sleep(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._row_time(r, "com.samsung.health.sleep.start_time")
            if not dt:
                continue
            end_dt = self._row_time(r, "com.samsung.health.sleep.end_time")
            score = self._parse_float(r.get("sleep_score", ""))
            efficiency = self._parse_float(r.get("efficiency", ""))
            duration = self._parse_float(r.get("sleep_duration", ""))
            latency = self._parse_float(r.get("sleep_latency", ""))
            light = self._parse_float(r.get("total_light_duration", ""))
            rem = self._parse_float(r.get("total_rem_duration", ""))
            extra_file = r.get("extra_data", "")
            extra = self._load_json_extra("com.samsung.health.sleep", extra_file) if extra_file else {}
            out.append(self._base_record("sleep", user_id, {"score": score, "efficiency": efficiency, "duration_minutes": duration, "light_minutes": light, "rem_minutes": rem, "latency_minutes": latency}, "score", dt, {"end_time": end_dt.isoformat() if end_dt else None, "extra_data": extra}))
        return out

    def _norm_sleep_stage(self, rows: list[dict], user_id: str) -> list[dict]:
        stage_map = {"40001": "awake", "40002": "light", "40003": "deep", "40004": "rem"}
        out = []
        for r in rows:
            dt = self._row_time(r, "start_time")
            if not dt:
                continue
            raw_stage = r.get("stage", "")
            stage = stage_map.get(str(raw_stage), raw_stage)
            end_dt = self._row_time(r, "end_time")
            out.append(self._base_record("sleep_stage", user_id, stage, "stage", dt, {"device": r.get("deviceuuid"), "sleep_id": r.get("sleep_id"), "end_time": end_dt.isoformat() if end_dt else None}))
        return out

    def _norm_weight(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._row_time(r, "start_time")
            if not dt:
                continue
            weight = self._parse_float(r.get("weight", ""))
            if weight is None:
                continue
            height = self._parse_float(r.get("height", ""))
            body_fat_pct = self._parse_float(r.get("body_fat", ""))
            skeletal_muscle = self._parse_float(r.get("skeletal_muscle_mass", "")) or self._parse_float(r.get("skeletal_muscle", ""))
            body_water = self._parse_float(r.get("total_body_water", ""))
            bmr_val = self._parse_float(r.get("basal_metabolic_rate", ""))
            visceral_fat = self._parse_float(r.get("vfa_level", ""))
            bmi = round(weight / ((height / 100) ** 2), 1) if height and height > 0 else None

            meta = {
                "bmi": bmi,
                "height": height,
                "body_fat": body_fat_pct,
                "body_fat_mass": self._parse_float(r.get("body_fat_mass", "")),
                "muscle_mass": self._parse_float(r.get("muscle_mass", "")),
                "skeletal_muscle_mass": skeletal_muscle,
                "fat_free_mass": self._parse_float(r.get("fat_free_mass", "")),
                "basal_metabolic_rate": bmr_val,
                "total_body_water": body_water,
                "visceral_fat_level": visceral_fat,
            }
            out.append(self._base_record("weight", user_id, weight, "kg", dt, meta))
            if bmi is not None:
                out.append(self._base_record("bmi", user_id, bmi, "kg/m²", dt,
                    {"weight_kg": weight, "height_cm": height}))
            if body_fat_pct is not None:
                out.append(self._base_record("body_fat_percentage", user_id, body_fat_pct, "%", dt,
                    {"weight_kg": weight}))
            if skeletal_muscle is not None:
                out.append(self._base_record("skeletal_muscle_mass", user_id, skeletal_muscle, "kg", dt,
                    {"weight_kg": weight}))
            if body_water is not None:
                out.append(self._base_record("body_water", user_id, body_water, "L", dt,
                    {"weight_kg": weight}))
            if bmr_val is not None:
                out.append(self._base_record("bmr", user_id, bmr_val, "kcal", dt,
                    {"weight_kg": weight}))
            if visceral_fat is not None:
                out.append(self._base_record("visceral_fat", user_id, visceral_fat, "level", dt,
                    {"weight_kg": weight}))
        return out

    def _norm_hrv(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._row_time(r, "start_time")
            if not dt:
                continue
            binning_file = r.get("binning_data", "")
            if not binning_file:
                continue
            bins = self._load_json_extra("com.samsung.health.hrv", binning_file)
            if not bins or not isinstance(bins, list):
                continue
            sdnn_vals = [b.get("sdnn") for b in bins if b.get("sdnn") is not None]
            rmssd_vals = [b.get("rmssd") for b in bins if b.get("rmssd") is not None]
            if sdnn_vals:
                sdnn_avg = sum(sdnn_vals) / len(sdnn_vals)
                rmssd_avg = sum(rmssd_vals) / len(rmssd_vals) if rmssd_vals else None
                out.append(self._base_record(
                    "hrv", user_id, round(sdnn_avg, 2), "ms", dt,
                    {"device": r.get("deviceuuid"),
                     "rmssd": round(rmssd_avg, 2) if rmssd_avg is not None else None,
                     "bin_count": len(bins)},
                ))
        return out

    def _norm_activity_day_summary(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._parse_time(r.get("day_time", ""))
            if not dt:
                continue
            calories = self._parse_float(r.get("calorie", ""))
            active_time_ms = self._parse_float(r.get("active_time", ""))
            active_time_min = round(active_time_ms / 60000, 1) if active_time_ms else None
            step_count = self._parse_float(r.get("step_count", ""))
            distance = self._parse_float(r.get("distance", ""))
            if calories is None and active_time_min is None and step_count is None:
                continue
            out.append(self._base_record("activity_summary", user_id, {"calories": calories, "active_time_minutes": active_time_min, "steps": int(step_count) if step_count else None, "distance_m": distance}, "mixed", dt))
        return out

    def _norm_exercise(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._row_time(r, "com.samsung.health.exercise.start_time")
            if not dt:
                continue
            exercise_type = r.get("com.samsung.health.exercise.exercise_type", "")
            duration_ms = self._parse_float(r.get("com.samsung.health.exercise.duration", ""))
            duration_min = round(duration_ms / 60000, 2) if duration_ms else None
            calories = self._parse_float(r.get("com.samsung.health.exercise.calorie", ""))
            mean_hr = self._parse_float(r.get("com.samsung.health.exercise.mean_heart_rate", ""))
            max_hr = self._parse_float(r.get("com.samsung.health.exercise.max_heart_rate", ""))
            min_hr = self._parse_float(r.get("com.samsung.health.exercise.min_heart_rate", ""))
            distance = self._parse_float(r.get("com.samsung.health.exercise.distance", ""))
            vo2_max = self._parse_float(r.get("com.samsung.health.exercise.vo2_max", ""))
            mean_cadence = self._parse_float(r.get("com.samsung.health.exercise.mean_cadence", ""))
            max_cadence = self._parse_float(r.get("com.samsung.health.exercise.max_cadence", ""))
            out.append(self._base_record(
                "exercise", user_id,
                {"type": exercise_type, "duration_minutes": duration_min, "calories": calories,
                 "mean_heart_rate": mean_hr, "max_heart_rate": max_hr, "min_heart_rate": min_hr,
                 "distance_m": distance, "vo2_max": vo2_max,
                 "mean_cadence": mean_cadence, "max_cadence": max_cadence},
                "mixed", dt,
                {"device": r.get("com.samsung.health.exercise.deviceuuid")},
            ))
            if vo2_max is not None and vo2_max > 0:
                out.append(self._base_record(
                    "vo2_max", user_id, vo2_max, "ml/kg/min", dt,
                    {"exercise_type": exercise_type, "duration_minutes": duration_min},
                ))
        return out

    def _norm_floors_day_summary(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            day_time_ms = self._parse_float(r.get("day_time", ""))
            if day_time_ms is None:
                continue
            dt = datetime.fromtimestamp(day_time_ms / 1000, tz=timezone.utc)
            floors = self._parse_float(r.get("floor_count", ""))
            if floors is None:
                continue
            out.append(self._base_record("floors_daily", user_id, floors, "floors", dt, {}))
        return out

    def _norm_calories_day_summary(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            day_time_ms = self._parse_float(r.get("com.samsung.shealth.calories_burned.day_time", ""))
            if day_time_ms is None:
                continue
            dt = datetime.fromtimestamp(day_time_ms / 1000, tz=timezone.utc)
            rest_cal = self._parse_float(r.get("com.samsung.shealth.calories_burned.rest_calorie", ""))
            active_cal = self._parse_float(r.get("com.samsung.shealth.calories_burned.active_calorie", ""))
            tef_cal = self._parse_float(r.get("com.samsung.shealth.calories_burned.tef_calorie", ""))
            active_time_ms = self._parse_float(r.get("com.samsung.shealth.calories_burned.active_time", ""))
            active_time_min = round(active_time_ms / 60000, 1) if active_time_ms else None
            total = sum(v for v in (rest_cal, active_cal, tef_cal) if v is not None)
            if total <= 0 and not active_time_min:
                continue
            out.append(self._base_record(
                "calories_daily", user_id,
                {"total": round(total, 1), "rest": rest_cal, "active": active_cal,
                 "tef": tef_cal, "active_time_minutes": active_time_min},
                "kcal", dt, {},
            ))
        return out

    def _norm_movement(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            binning_file = r.get("binning_data", "")
            if not binning_file:
                continue
            bins = self._load_json_extra("com.samsung.health.movement", binning_file)
            if not isinstance(bins, list) or not bins:
                continue
            first_ts = bins[0].get("start_time")
            if not isinstance(first_ts, (int, float)):
                continue
            dt = datetime.fromtimestamp(first_ts / 1000, tz=self._row_offset(r, "start_time") or timezone.utc)
            levels = [b.get("activity_level") for b in bins if isinstance(b.get("activity_level"), (int, float))]
            if not levels:
                continue
            out.append(self._base_record(
                "movement", user_id, levels,
                "intensity", dt, {"_bin_count": len(levels)},
            ))
        return out

    def _norm_recovery_hr(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            hr_file = r.get("heart_rate", "")
            if not hr_file:
                continue
            payload = self._load_json_extra("com.samsung.shealth.exercise.recovery_heart_rate", hr_file)
            if not isinstance(payload, dict):
                continue
            chart = payload.get("chart_data") or []
            if not isinstance(chart, list) or len(chart) < 2:
                continue
            dt = self._row_time(r, "start_time")
            if not dt:
                continue
            samples = [(c.get("elapsed_time"), c.get("heart_rate")) for c in chart
                       if isinstance(c.get("elapsed_time"), (int, float)) and isinstance(c.get("heart_rate"), (int, float))]
            if len(samples) < 2:
                continue
            peak_et, peak_hr = max(samples, key=lambda s: s[1])
            min_hr = min(s[1] for s in samples)
            hr_at_60s = next((hr for et, hr in samples if et >= peak_et + 60000), None)
            hr_at_120s = next((hr for et, hr in samples if et >= peak_et + 120000), None)
            drop_60s = round(peak_hr - hr_at_60s, 1) if hr_at_60s is not None else None
            drop_120s = round(peak_hr - hr_at_120s, 1) if hr_at_120s is not None else None
            value_metric = drop_60s if drop_60s is not None else round(peak_hr - min_hr, 1)
            out.append(self._base_record(
                "recovery_hr", user_id,
                {"peak_hr": round(peak_hr, 1), "min_hr": round(min_hr, 1),
                 "drop_60s": drop_60s, "drop_120s": drop_120s,
                 "sample_count": len(samples),
                 "value": value_metric},
                "bpm", dt, {"exercise_id": r.get("exercise_id")},
            ))
        return out

    def _norm_vitality_score(self, rows: list[dict], user_id: str) -> list[dict]:
        out = []
        for r in rows:
            dt = self._parse_time(r.get("day_time", ""))
            if not dt:
                continue
            total = self._parse_float(r.get("total_score", ""))
            if total is None:
                continue
            mvpa_ms = self._parse_float(r.get("mvpa_time", ""))
            active_ms = self._parse_float(r.get("active_time", ""))
            out.append(self._base_record(
                "vitality_daily", user_id,
                {"total": total,
                 "activity": self._parse_float(r.get("activity_score", "")),
                 "sleep": self._parse_float(r.get("sleep_score", "")),
                 "shr": self._parse_float(r.get("shr_score", "")),
                 "shrv": self._parse_float(r.get("shrv_score", "")),
                 "mvpa_minutes": round(mvpa_ms / 60000, 1) if mvpa_ms and mvpa_ms > 0 else None,
                 "active_minutes": round(active_ms / 60000, 1) if active_ms and active_ms > 0 else None,
                 "max_hr": self._parse_float(r.get("max_hr", ""))},
                "score", dt, {},
            ))
        return out

    def aggregate(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        aggregated = []

        daily_buckets = defaultdict(lambda: defaultdict(list))
        individual = []

        for rec in records:
            mt = rec["metric_type"]
            if mt in ("heart_rate", "sleep_stage", "stress", "steps", "pedometer", "movement"):
                dt = datetime.fromisoformat(rec["recorded_at"]) if rec["recorded_at"] else None
                if dt:
                    day = dt.strftime("%Y-%m-%d")
                    daily_buckets[mt][day].append(rec)
            else:
                individual.append(rec)

        for mt, days in daily_buckets.items():
            for day, day_recs in days.items():
                dt = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                agg = self._aggregate_metric(mt, day_recs, dt)
                if agg:
                    aggregated.append(agg)

        aggregated.extend(individual)
        return aggregated

    def _aggregate_metric(self, metric_type: str, day_recs: list[dict], dt: datetime) -> dict | None:
        user_id = day_recs[0]["user_id"]
        base_meta = {"aggregation": "daily", "source_count": len(day_recs)}

        if metric_type == "heart_rate":
            values = [r["value"] for r in day_recs if isinstance(r["value"], (int, float))]
            if not values:
                return None
            resting_values = [
                r["value"] for r in day_recs
                if isinstance(r["value"], (int, float))
                and str((r.get("record_metadata") or {}).get("beat_type", "")).lower() in ("resting", "1")
            ]
            active_values = [
                r["value"] for r in day_recs
                if isinstance(r["value"], (int, float))
                and str((r.get("record_metadata") or {}).get("beat_type", "")).lower() in ("active", "exercise", "2", "3")
            ]
            resting = (sum(resting_values) / len(resting_values)) if resting_values else (min(v for v in values if v > 40) if any(v > 40 for v in values) else None)
            return self._base_record(
                "heart_rate_daily", user_id,
                {
                    "avg": round(sum(values) / len(values), 1),
                    "min": round(min(values), 1),
                    "max": round(max(values), 1),
                    "resting": round(resting, 1) if resting else None,
                    "active_avg": round(sum(active_values) / len(active_values), 1) if active_values else None,
                    "readings_count": len(values),
                },
                "bpm", dt, base_meta,
            )

        if metric_type == "sleep_stage":
            minutes: dict[str, float] = {"deep": 0.0, "light": 0.0, "rem": 0.0, "awake": 0.0}
            timeline: list[dict] = []
            for r in day_recs:
                stage = r["value"]
                if stage not in minutes:
                    continue
                meta = r.get("record_metadata") or {}
                start = self._parse_time(r.get("recorded_at", ""))
                end_str = meta.get("end_time") if isinstance(meta, dict) else None
                end = self._parse_time(end_str) if end_str else None
                if not (start and end):
                    continue
                dur_min = max(0.0, (end - start).total_seconds() / 60)
                minutes[stage] += dur_min
                timeline.append({"t": int(start.timestamp()), "d": round(dur_min, 1), "s": stage})
            timeline.sort(key=lambda x: x["t"])
            return self._base_record(
                "sleep_daily", user_id,
                {
                    "deep_minutes": round(minutes["deep"], 1),
                    "light_minutes": round(minutes["light"], 1),
                    "rem_minutes": round(minutes["rem"], 1),
                    "awake_minutes": round(minutes["awake"], 1),
                    "stage_transitions": len(day_recs),
                    "timeline": timeline,
                },
                "minutes", dt, base_meta,
            )

        if metric_type == "stress":
            values = [r["value"] for r in day_recs if isinstance(r["value"], (int, float))]
            if not values:
                return None
            high_count = sum(1 for v in values if v >= 80)
            hourly_sum = [0.0] * 24
            hourly_count = [0] * 24
            for r in day_recs:
                bf = (r.get("record_metadata") or {}).get("binning_file")
                if not bf:
                    continue
                bins = self._load_json_extra("com.samsung.shealth.stress", bf)
                if not isinstance(bins, list):
                    continue
                record_tz = datetime.fromisoformat(r["recorded_at"]).tzinfo or timezone.utc
                for b in bins:
                    score = b.get("score")
                    ts = b.get("start_time")
                    if not isinstance(score, (int, float)) or not isinstance(ts, (int, float)):
                        continue
                    hr = datetime.fromtimestamp(ts / 1000, tz=record_tz).hour
                    hourly_sum[hr] += score
                    hourly_count[hr] += 1
            curve = [round(hourly_sum[i] / hourly_count[i], 1) if hourly_count[i] else None for i in range(24)]
            peak_hour = max(range(24), key=lambda h: curve[h] if curve[h] is not None else -1) if any(c is not None for c in curve) else None
            return self._base_record(
                "stress_daily", user_id,
                {"avg": round(sum(values) / len(values), 1),
                 "max": round(max(values), 1),
                 "high_episodes": high_count,
                 "readings_count": len(values),
                 "curve": curve,
                 "peak_hour": peak_hour},
                "score", dt, base_meta,
            )

        if metric_type == "movement":
            all_levels = []
            for r in day_recs:
                v = r.get("value")
                if isinstance(v, list):
                    all_levels.extend([x for x in v if isinstance(x, (int, float))])
            if not all_levels:
                return None
            active_min = sum(1 for lvl in all_levels if lvl >= 0.05)
            vigorous_min = sum(1 for lvl in all_levels if lvl >= 0.40)
            return self._base_record(
                "movement_daily", user_id,
                {"avg_intensity": round(sum(all_levels) / len(all_levels), 4),
                 "max_intensity": round(max(all_levels), 4),
                 "active_minutes": active_min,
                 "vigorous_minutes": vigorous_min,
                 "bin_count": len(all_levels)},
                "intensity", dt, base_meta,
            )

        if metric_type in ("steps", "pedometer"):
            pre_agg_recs = [r for r in day_recs if (r.get("record_metadata") or {}).get("_pre_aggregated")]
            if pre_agg_recs:
                best = max(pre_agg_recs, key=lambda r: r["value"] if isinstance(r["value"], (int, float)) else 0)
                meta = best.get("record_metadata") or {}
                return self._base_record(
                    "steps_daily", user_id,
                    {"total_steps": int(best["value"]) if isinstance(best["value"], (int, float)) else 0,
                     "total_distance_m": round(meta["distance"], 1) if isinstance(meta.get("distance"), (int, float)) else None,
                     "total_calories": round(meta["calories"], 1) if isinstance(meta.get("calories"), (int, float)) else None},
                    "mixed", dt,
                    {**base_meta, "device_count": len(pre_agg_recs)},
                )
            total_steps = sum(r["value"] for r in day_recs if isinstance(r["value"], (int, float)))
            distances = [r["record_metadata"].get("distance") for r in day_recs if isinstance(r.get("record_metadata"), dict) and isinstance(r["record_metadata"].get("distance"), (int, float))]
            calories = [r["record_metadata"].get("calories") for r in day_recs if isinstance(r.get("record_metadata"), dict) and isinstance(r["record_metadata"].get("calories"), (int, float))]
            return self._base_record(
                "steps_daily", user_id,
                {"total_steps": int(total_steps),
                 "total_distance_m": round(sum(distances), 1) if distances else None,
                 "total_calories": round(sum(calories), 1) if calories else None},
                "mixed", dt, base_meta,
            )

        return None

def _json_subset(json_index: dict[tuple[str, str], str], metric_type: str) -> dict[tuple[str, str], str]:
    datatype = _JSON_DATATYPES.get(metric_type)
    if not datatype:
        return {}
    return {key: path for key, path in json_index.items() if key[0] == datatype}

def _parse_samsung_csv(
    csv_path: str,
    json_index: dict[tuple[str, str], str],
    metric_type: str,
    user_id: str,
) -> tuple[int, list[dict[str, Any]]]:
    parser = SamsungHealthParser()
    parser._json_index = json_index
    normalized = parser._normalize_rows(SamsungHealthParser._iter_csv_rows(csv_path), metric_type, user_id)
    return len(normalized), parser.aggregate(normalized)

async def import_samsung_health_zip(
    path: str,
    user_id: str,
    db: AsyncSession,
    *,
    emit=None,
    dedup: bool = True,
    source_document_id: str | None = None,
) -> dict:
    parser = SamsungHealthParser()
    result = await parser.parse(
        path,
        user_id=user_id,
        emit=emit,
    )

    records = result["aggregated"]
    stages = result.setdefault("stages", [])

    await emit_import_stage(emit, stages, "building_rows_started", {"input_count": len(records)})
    metric_rows = await run_cpu_bound(
        build_metric_insert_rows,
        records,
        user_id,
        source_document_id,
        "samsung_health",
    )
    await emit_import_stage(emit, stages, "rows_built", {"row_count": len(metric_rows)})

    metric_rows, skipped = await persist_metric_rows(
        db,
        user_id,
        "samsung_health",
        metric_rows,
        dedup=dedup,
        emit=emit,
        stages=stages,
    )

    date_range = await run_cpu_bound(metric_date_range, metric_rows)

    return {
        "platform": result["platform"],
        "stages": result.get("stages", []),
        "records_raw": len(records),
        "metrics": metric_rows,
        "skipped": skipped,
        "date_range": date_range,
    }
