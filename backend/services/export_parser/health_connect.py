import asyncio
import os
import shutil
import sqlite3
import tempfile
import zipfile
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any

from core.process_pool import run_cpu_bound
from services.export_parser.base_parser import BaseExportParser
from services.export_parser.wearable_import import (
    build_metric_insert_rows,
    emit_import_stage,
    extract_zip_member_with_progress,
    metric_date_range,
    persist_metric_rows,
    write_temp_upload,
)

_epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
_WATT_TO_KCAL_PER_DAY = 86400 / 4184
_CALORIES_TO_KCAL = 1000

_HEALTH_DATA_CATEGORIES = {
    "activity": 1,
    "body": 2,
    "cycle": 3,
    "nutrition": 4,
    "sleep": 5,
    "vitals": 6,
    "wellness": 7,
}

_EXERCISE_TYPE_LABELS: dict[int, str] = {
    0: "unknown",
    1: "back_extension",
    2: "badminton",
    3: "barbell_shoulder_press",
    4: "cycling",
    5: "bench_press",
    6: "biking_stationary",
    7: "burpee",
    8: "calisthenics",
    9: "cricket",
    10: "crunch",
    11: "dancing",
    12: "dead_bug",
    13: "deadlift",
    14: "elliptical",
    15: "floss",
    16: "golf",
    17: "hand_cycling",
    18: "high_intensity_interval_training",
    19: "hiking",
    20: "ice_hockey",
    21: "interval_training",
    22: "jump_rope",
    23: "lat_pull_down",
    24: "lateral_raise",
    25: "lunges",
    26: "martial_arts",
    27: "pilates",
    28: "plank",
    29: "pull_up",
    30: "push_up",
    31: "racquetball",
    32: "roller_hockey",
    33: "rowing_machine",
    34: "rugby",
    35: "running",
    36: "running_treadmill",
    37: "shoulder_press",
    38: "skating",
    39: "skiing",
    40: "snowboarding",
    41: "snowshoeing",
    42: "soccer",
    43: "softball",
    44: "squash",
    45: "strength_training",
    46: "stretching",
    47: "surfing",
    48: "swimming",
    49: "swimming_open_water",
    50: "swimming_pool",
    51: "table_tennis",
    52: "tennis",
    53: "volleyball",
    54: "walking",
    55: "weightlifting",
    56: "wheelchair",
    57: "yoga",
    58: "other",
}

_SLEEP_STAGE_LABELS: dict[int, str] = {
    1: "awake",
    2: "sleeping",
    3: "out_of_bed",
    4: "light",
    5: "deep",
    6: "rem",
}

_RECORDING_METHODS: dict[int, str] = {
    0: "unknown",
    1: "manually_entered",
    2: "actively_sensed",
    3: "automatically_recorded",
}

_BP_BODY_POSITIONS: dict[int, str] = {
    0: "unknown",
    1: "standing",
    2: "sitting",
    3: "lying_down",
    4: "reclining",
}

_BP_MEASUREMENT_LOCATIONS: dict[int, str] = {
    0: "unknown",
    1: "left_wrist",
    2: "right_wrist",
    3: "left_upper_arm",
    4: "right_upper_arm",
}

def _local_date_to_iso(days_since_epoch: int) -> str:
    dt = _epoch + timedelta(days=days_since_epoch)
    return dt.strftime("%Y-%m-%d")

def _epoch_ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()

class HealthConnectParser(BaseExportParser):
    platform = "health_connect"

    def detect(self, path: str) -> bool:
        db_path = self._find_db(path)
        if not db_path:
            return False
        try:
            conn = sqlite3.connect(db_path)
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            conn.close()
            return "steps_record_table" in tables and "heart_rate_record_table" in tables
        except (sqlite3.DatabaseError, OSError):
            return False

    def _find_db(self, path: str) -> str | None:
        if os.path.isfile(path) and path.lower().endswith(".db"):
            return path
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                for name in zf.namelist():
                    if name.lower().endswith(".db"):
                        return name
        if os.path.isdir(path):
            for root, _dirs, files in os.walk(path):
                for fn in files:
                    if fn.lower().endswith(".db"):
                        return os.path.join(root, fn)
        return None

    async def parse(self, path: str, user_id: str, *, emit=None) -> dict:
        stages = []
        is_zip = os.path.isfile(path) and zipfile.is_zipfile(path)
        parse_path = path
        extracted_dir = None
        extracted_db = None
        if is_zip:
            extracted_dir = tempfile.mkdtemp(prefix="health_connect_")
            extracted_db = await extract_zip_member_with_progress(
                path,
                extracted_dir,
                lambda name: name.lower().endswith(".db"),
                emit=emit,
                stages=stages,
            )
            parse_path = extracted_db
        if emit:
            await emit("opening_db", {})
        try:
            result = await run_cpu_bound(_parse_health_connect_export, parse_path, user_id)
            result["stages"] = stages + result.get("stages", [])
            if emit:
                for stage in result.get("stages", []):
                    if stage["stage"] in {"opening_db", "unpacking_started", "unpacking_progress", "unzipped"}:
                        continue
                    await emit(stage["stage"], {k: v for k, v in stage.items() if k != "stage"})
            return result
        finally:
            if extracted_db and os.path.exists(extracted_db):
                try:
                    os.remove(extracted_db)
                except OSError:
                    pass
            if extracted_dir:
                shutil.rmtree(extracted_dir, ignore_errors=True)

    def _extract_all(self, db_path: str, user_id: str) -> tuple[list[dict], list[dict]]:
        stages = []
        all_records = []

        stages.append({"stage": "opening_db"})

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        context = self._load_context(conn)

        try:
            extractors: list[tuple[str, callable]] = [
                ("steps_daily", self._extract_steps),
                ("heart_rate_daily", self._extract_heart_rate_daily),
                ("sleep_daily", self._extract_sleep),
                ("weight", self._extract_weight),
                ("blood_pressure", self._extract_blood_pressure),
                ("hrv", self._extract_hrv),
                ("respiratory_rate", self._extract_respiratory_rate_daily),
                ("resting_heart_rate", self._extract_resting_hr),
                ("body_fat_percentage", self._extract_body_fat),
                ("bmr", self._extract_bmr),
                ("skin_temperature", self._extract_skin_temperature),
                ("exercise", self._extract_exercise),
                ("distance", self._extract_distance),
                ("floors_daily", self._extract_floors),
                ("elevation_gained", self._extract_elevation),
                ("calories_daily", self._extract_calories),
                ("height", self._extract_height),
                ("oxygen_saturation", self._extract_oxygen_saturation),
                ("vo2_max", self._extract_vo2_max),
            ]

            total_extractors = len(extractors)
            for idx, (stage_name, extractor) in enumerate(extractors, 1):
                records = extractor(conn, context, user_id)
                all_records.extend(records)
                stages.append({
                    "stage": "parsed",
                    "metric_type": stage_name,
                    "count": len(records),
                    "progress": f"{idx}/{total_extractors}",
                })
        finally:
            conn.close()

        return stages, all_records

    def _resolve_db_path(self, path: str) -> str:
        if os.path.isfile(path) and path.lower().endswith(".db"):
            db_path = path
        elif zipfile.is_zipfile(path):
            raise ValueError("Health Connect ZIP archives must be extracted before parsing")
        elif os.path.isdir(path):
            for root, _dirs, files in os.walk(path):
                for fn in files:
                    if fn.lower().endswith(".db"):
                        db_path = os.path.join(root, fn)
                        break
                else:
                    continue
                break
        else:
            raise ValueError(f"Cannot resolve Health Connect DB from path: {path}")

        return db_path

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        return row is not None

    @staticmethod
    def _row_get(row: sqlite3.Row | dict, key: str, default=None):
        if isinstance(row, dict):
            return row.get(key, default)
        return row[key] if key in row.keys() else default

    @staticmethod
    def _json_safe_value(value):
        if isinstance(value, bytes):
            return value.hex()
        return value

    def _load_context(self, conn: sqlite3.Connection) -> dict[str, Any]:
        apps = {}
        if self._table_exists(conn, "application_info_table"):
            for row in conn.execute("SELECT * FROM application_info_table"):
                payload = dict(row)
                payload.pop("app_icon", None)
                apps[row["row_id"]] = payload

        devices = {}
        if self._table_exists(conn, "device_info_table"):
            for row in conn.execute("SELECT * FROM device_info_table"):
                devices[row["row_id"]] = dict(row)

        priorities = {}
        if self._table_exists(conn, "health_data_category_priority_table"):
            for row in conn.execute("SELECT health_data_category, app_id_priority_order FROM health_data_category_priority_table"):
                order = []
                for raw in str(row["app_id_priority_order"] or "").split(","):
                    raw = raw.strip()
                    if raw.isdigit():
                        order.append(int(raw))
                priorities[row["health_data_category"]] = order

        return {"apps": apps, "devices": devices, "category_priorities": priorities}

    def _record_metadata(self, row: sqlite3.Row | dict, context: dict[str, Any]) -> dict:
        meta = {}
        app_id = self._row_get(row, "app_info_id")
        app = context["apps"].get(app_id)
        if app:
            meta["app_name"] = app.get("app_name")
            meta["package_name"] = app.get("package_name")
            meta["app_info_id"] = app_id

        device_id = self._row_get(row, "device_info_id")
        device = context["devices"].get(device_id)
        if device:
            meta["device_info"] = {k: self._json_safe_value(v) for k, v in device.items() if k != "row_id" and v is not None}
            meta["device_info_id"] = device_id

        recording_method = self._row_get(row, "recording_method")
        if recording_method is not None:
            meta["recording_method_code"] = recording_method
            meta["recording_method"] = _RECORDING_METHODS.get(recording_method, "unknown")

        for key in ("uuid", "client_record_id", "client_record_version", "dedupe_hash"):
            value = self._row_get(row, key)
            if value not in (None, ""):
                meta[key] = self._json_safe_value(value)

        last_modified = self._row_get(row, "last_modified_time")
        if last_modified:
            meta["last_modified_time"] = _epoch_ms_to_iso(last_modified)

        for key in ("zone_offset", "start_zone_offset", "end_zone_offset", "local_date"):
            value = self._row_get(row, key)
            if value is not None:
                meta[key] = value

        return meta

    def _choose_daily_source(self, rows: list[sqlite3.Row], context: dict[str, Any], category: str, value_key: str) -> tuple[sqlite3.Row, str]:
        category_id = _HEALTH_DATA_CATEGORIES[category]
        priority = context["category_priorities"].get(category_id, [])
        for app_id in priority:
            matches = [row for row in rows if row["app_info_id"] == app_id]
            if matches:
                return max(matches, key=lambda row: row[value_key] or 0), "health_connect_priority"
        return max(rows, key=lambda row: row[value_key] or 0), "largest_source"

    def _source_breakdown(self, rows: list[sqlite3.Row], context: dict[str, Any], value_key: str) -> list[dict]:
        breakdown = []
        for row in rows:
            app = context["apps"].get(row["app_info_id"], {})
            value = row[value_key]
            breakdown.append({
                "app_info_id": row["app_info_id"],
                "app_name": app.get("app_name"),
                "package_name": app.get("package_name"),
                "value": round(value, 2) if isinstance(value, float) else value,
                "readings": row["readings"],
            })
        return sorted(breakdown, key=lambda item: item["value"] or 0, reverse=True)

    def _daily_source_meta(self, rows: list[sqlite3.Row], chosen: sqlite3.Row, context: dict[str, Any], strategy: str, value_key: str) -> dict:
        meta = self._record_metadata(chosen, context)
        meta["source_strategy"] = strategy
        meta["source_breakdown"] = self._source_breakdown(rows, context, value_key)
        return meta

    @staticmethod
    def _base_record(metric_type: str, value, unit: str, recorded_at: str, user_id: str, **meta) -> dict:
        return {
            "metric_type": metric_type,
            "value": value,
            "unit": unit,
            "source": "health_connect",
            "user_id": user_id,
            "recorded_at": recorded_at,
            "record_metadata": meta or {},
        }

    def _extract_steps(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT local_date, app_info_id, SUM(count) AS total_steps, COUNT(*) AS readings
            FROM steps_record_table
            WHERE count > 0
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "activity", "total_steps")
            raw_combined = sum(row["total_steps"] for row in rows)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "total_steps")
            if raw_combined != chosen["total_steps"]:
                meta["raw_combined_steps"] = int(raw_combined)
            records.append(self._base_record(
                "steps_daily",
                {"total_steps": int(chosen["total_steps"]), "readings": chosen["readings"]},
                "steps",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_heart_rate_daily(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                hr.local_date,
                hr.app_info_id,
                AVG(hrs.beats_per_minute) AS avg_bpm,
                MIN(hrs.beats_per_minute) AS min_bpm,
                MAX(hrs.beats_per_minute) AS max_bpm,
                COUNT(*) AS readings
            FROM heart_rate_record_series_table hrs
            JOIN heart_rate_record_table hr ON hr.row_id = hrs.parent_key
            WHERE hrs.beats_per_minute BETWEEN 30 AND 250
            GROUP BY hr.local_date, hr.app_info_id
            ORDER BY hr.local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "vitals", "readings")
            meta = self._daily_source_meta(rows, chosen, context, strategy, "readings")
            records.append(self._base_record(
                "heart_rate_daily",
                {
                    "avg": round(chosen["avg_bpm"], 1),
                    "min": chosen["min_bpm"],
                    "max": chosen["max_bpm"],
                    "readings": chosen["readings"],
                },
                "bpm",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_sleep(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM sleep_session_record_table")
        sessions = cursor.fetchall()

        cursor.execute("SELECT parent_key, stage_type, stage_start_time, stage_end_time FROM sleep_stages_table ORDER BY parent_key, stage_start_time")
        all_stages = cursor.fetchall()

        stages_by_session: dict[int, list] = {}
        for s in all_stages:
            stages_by_session.setdefault(s["parent_key"], []).append(dict(s))

        by_day = defaultdict(list)
        for sess in sessions:
            duration_sec = (sess["end_time"] - sess["start_time"]) / 1000
            if duration_sec >= 600:
                by_day[sess["local_date"]].append(sess)

        records = []
        sleep_priority = context["category_priorities"].get(_HEALTH_DATA_CATEGORIES["sleep"], [])
        for local_date, day_sessions in sorted(by_day.items()):
            by_app = defaultdict(list)
            for sess in day_sessions:
                by_app[sess["app_info_id"]].append(sess)

            selected_app_id = None
            strategy = "largest_source"
            for app_id in sleep_priority:
                if app_id in by_app:
                    selected_app_id = app_id
                    strategy = "health_connect_priority"
                    break
            if selected_app_id is None:
                selected_app_id = max(
                    by_app,
                    key=lambda app_id: sum(s["end_time"] - s["start_time"] for s in by_app[app_id]),
                )

            selected_sessions = by_app[selected_app_id]
            if not selected_sessions:
                continue

            stage_minutes = defaultdict(float)
            timeline = []
            total_duration = 0.0
            for sess in selected_sessions:
                total_duration += (sess["end_time"] - sess["start_time"]) / 60000
                for stage in stages_by_session.get(sess["row_id"], []):
                    duration_min = max(0.0, (stage["stage_end_time"] - stage["stage_start_time"]) / 60000)
                    label = _SLEEP_STAGE_LABELS.get(stage["stage_type"], "unknown")
                    stage_minutes[label] += duration_min
                    timeline.append({
                        "t": int(stage["stage_start_time"] / 1000),
                        "d": round(duration_min, 1),
                        "s": label,
                    })

            total_stage_mins = sum(stage_minutes.values())
            efficiency = 0.0
            if total_stage_mins > 0:
                awake_mins = stage_minutes.get("awake", 0)
                efficiency = round((total_stage_mins - awake_mins) / total_stage_mins * 100, 1)

            timeline.sort(key=lambda item: item["t"])
            value = {
                "duration_minutes": round(total_duration, 1),
                "awake_minutes": round(stage_minutes.get("awake", 0), 1),
                "light_minutes": round(stage_minutes.get("light", 0), 1),
                "deep_minutes": round(stage_minutes.get("deep", 0), 1),
                "rem_minutes": round(stage_minutes.get("rem", 0), 1),
                "sleeping_minutes": round(stage_minutes.get("sleeping", 0), 1),
                "out_of_bed_minutes": round(stage_minutes.get("out_of_bed", 0), 1),
                "efficiency": efficiency,
                "stage_transitions": len(timeline),
                "timeline": timeline,
            }

            start_ms = min(sess["start_time"] for sess in selected_sessions)
            end_ms = max(sess["end_time"] for sess in selected_sessions)
            source_breakdown = []
            for app_id, app_sessions in by_app.items():
                app = context["apps"].get(app_id, {})
                source_breakdown.append({
                    "app_info_id": app_id,
                    "app_name": app.get("app_name"),
                    "package_name": app.get("package_name"),
                    "duration_minutes": round(sum(s["end_time"] - s["start_time"] for s in app_sessions) / 60000, 1),
                    "sessions": len(app_sessions),
                })
            source_breakdown.sort(key=lambda item: item["duration_minutes"], reverse=True)

            meta = self._record_metadata(selected_sessions[0], context)
            meta.update({
                "end_time": _epoch_ms_to_iso(end_ms),
                "session_count": len(selected_sessions),
                "source_strategy": strategy,
                "source_breakdown": source_breakdown,
            })

            records.append(self._base_record(
                "sleep_daily",
                value,
                "minutes",
                _epoch_ms_to_iso(start_ms),
                user_id,
                **meta,
            ))
        return records

    def _extract_weight(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM weight_record_table WHERE weight > 1000 ORDER BY time")
        records = []
        for row in cursor.fetchall():
            kg = round(row["weight"] / 1000, 1)
            meta = self._record_metadata(row, context)
            meta["raw_grams"] = row["weight"]
            records.append(self._base_record(
                "weight",
                {"value": kg},
                "kg",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **meta,
            ))
        return records

    def _extract_blood_pressure(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT *
            FROM blood_pressure_record_table ORDER BY time
        """)
        records = []
        for row in cursor.fetchall():
            meta = self._record_metadata(row, context)
            meta.update({
                "measurement_location_code": row["measurement_location"],
                "measurement_location": _BP_MEASUREMENT_LOCATIONS.get(row["measurement_location"], "unknown"),
                "body_position_code": row["body_position"],
                "body_position": _BP_BODY_POSITIONS.get(row["body_position"], "unknown"),
            })
            records.append(self._base_record(
                "blood_pressure",
                {"systolic": row["systolic"], "diastolic": row["diastolic"]},
                "mmHg",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **meta,
            ))
        return records

    def _extract_hrv(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM heart_rate_variability_rmssd_record_table ORDER BY time")
        records = []
        for row in cursor.fetchall():
            records.append(self._base_record(
                "hrv",
                {"value": round(row["heart_rate_variability_millis"], 1)},
                "ms",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **self._record_metadata(row, context),
            ))
        return records

    def _extract_respiratory_rate_daily(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                local_date,
                app_info_id,
                AVG(rate) AS avg_rate,
                MIN(rate) AS min_rate,
                MAX(rate) AS max_rate,
                COUNT(*) AS readings
            FROM respiratory_rate_record_table
            WHERE rate BETWEEN 5 AND 40
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "vitals", "readings")
            avg_rate = round(chosen["avg_rate"], 1)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "readings")
            records.append(self._base_record(
                "respiratory_rate",
                {
                    "value": avg_rate,
                    "avg": avg_rate,
                    "min": round(chosen["min_rate"], 1),
                    "max": round(chosen["max_rate"], 1),
                    "readings": chosen["readings"],
                },
                "bpm",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_resting_hr(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM resting_heart_rate_record_table ORDER BY time")
        records = []
        for row in cursor.fetchall():
            records.append(self._base_record(
                "resting_heart_rate",
                {"value": row["beats_per_minute"]},
                "bpm",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **self._record_metadata(row, context),
            ))
        return records

    def _extract_body_fat(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM body_fat_record_table WHERE percentage > 1 ORDER BY time")
        records = []
        for row in cursor.fetchall():
            records.append(self._base_record(
                "body_fat_percentage",
                {"value": round(row["percentage"], 1)},
                "%",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **self._record_metadata(row, context),
            ))
        return records

    def _extract_bmr(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM basal_metabolic_rate_record_table ORDER BY time")
        records = []
        for row in cursor.fetchall():
            watts = row["basal_metabolic_rate"]
            kcal_day = round(watts * _WATT_TO_KCAL_PER_DAY, 0)
            meta = self._record_metadata(row, context)
            meta["raw_watts"] = watts
            records.append(self._base_record(
                "bmr",
                {"value": kcal_day, "watts": round(watts, 2)},
                "kcal/day",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **meta,
            ))
        return records

    def _extract_skin_temperature(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM skin_temperature_record_table ORDER BY start_time")
        sessions = cursor.fetchall()

        cursor.execute("SELECT parent_key, delta, epoch_millis FROM skin_temperature_delta_table ORDER BY parent_key, epoch_millis")
        all_deltas = cursor.fetchall()
        deltas_by_session: dict[int, list[float]] = {}
        for d in all_deltas:
            deltas_by_session.setdefault(d["parent_key"], []).append(d["delta"])

        records = []
        for sess in sessions:
            deltas = deltas_by_session.get(sess["row_id"], [])
            if not deltas:
                continue
            avg_delta = round(sum(deltas) / len(deltas), 2)
            meta = self._record_metadata(sess, context)
            meta.update({
                "end_time": _epoch_ms_to_iso(sess["end_time"]),
                "measurement_location": sess["measurement_location"],
                "samples": len(deltas),
            })
            records.append(self._base_record(
                "skin_temperature",
                {"value": avg_delta, "baseline": sess["baseline"]},
                "delta_C",
                _epoch_ms_to_iso(sess["start_time"]),
                user_id,
                **meta,
            ))
        return records

    def _extract_exercise(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT *
            FROM exercise_session_record_table ORDER BY start_time
        """)
        route_counts = {}
        if self._table_exists(conn, "exercise_route_table"):
            for row in conn.execute("SELECT parent_key, COUNT(*) AS route_points FROM exercise_route_table GROUP BY parent_key"):
                route_counts[row["parent_key"]] = row["route_points"]

        records = []
        for row in cursor.fetchall():
            duration_sec = (row["end_time"] - row["start_time"]) / 1000
            if duration_sec < 30:
                continue
            ex_label = _EXERCISE_TYPE_LABELS.get(row["exercise_type"], "unknown")
            value = {
                "duration_minutes": round(duration_sec / 60, 1),
                "type": ex_label,
                "exercise_type_code": row["exercise_type"],
            }
            if row["session_rate_of_perceived_exertion"]:
                value["rpe"] = row["session_rate_of_perceived_exertion"]
            meta = self._record_metadata(row, context)
            meta.update({
                "title": row["title"],
                "notes": row["notes"],
                "end_time": _epoch_ms_to_iso(row["end_time"]),
                "has_route": bool(row["has_route"]),
                "route_points": route_counts.get(row["row_id"], 0),
                "planned_exercise_session_id": row["planned_exercise_session_id"],
            })
            records.append(self._base_record(
                "exercise",
                value,
                "mixed",
                _epoch_ms_to_iso(row["start_time"]),
                user_id,
                **meta,
            ))
        return records

    def _extract_distance(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT local_date, app_info_id, SUM(distance) AS total_m, COUNT(*) AS readings
            FROM distance_record_table
            WHERE distance > 0
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "activity", "total_m")
            raw_combined = sum(row["total_m"] for row in rows)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "total_m")
            if round(raw_combined, 1) != round(chosen["total_m"], 1):
                meta["raw_combined_m"] = round(raw_combined, 1)
            records.append(self._base_record(
                "distance",
                {"value": round(chosen["total_m"], 1), "readings": chosen["readings"]},
                "m",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_floors(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT local_date, app_info_id, SUM(floors) AS total_floors, COUNT(*) AS readings
            FROM floors_climbed_record_table
            WHERE floors > 0
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "activity", "total_floors")
            raw_combined = sum(row["total_floors"] for row in rows)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "total_floors")
            if round(raw_combined, 1) != round(chosen["total_floors"], 1):
                meta["raw_combined_floors"] = round(raw_combined, 1)
            records.append(self._base_record(
                "floors_daily",
                {"value": int(chosen["total_floors"]), "readings": chosen["readings"]},
                "floors",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_elevation(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT local_date, app_info_id, SUM(elevation) AS total_m, COUNT(*) AS readings
            FROM elevation_gained_record_table
            WHERE elevation > 0
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "activity", "total_m")
            raw_combined = sum(row["total_m"] for row in rows)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "total_m")
            if round(raw_combined, 1) != round(chosen["total_m"], 1):
                meta["raw_combined_m"] = round(raw_combined, 1)
            records.append(self._base_record(
                "elevation_gained",
                {"value": round(chosen["total_m"], 1), "readings": chosen["readings"]},
                "m",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_calories(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT local_date, app_info_id, SUM(energy) AS total_cal, COUNT(*) AS readings
            FROM total_calories_burned_record_table
            WHERE energy > 0
            GROUP BY local_date, app_info_id
            ORDER BY local_date
        """)
        by_day = defaultdict(list)
        for row in cursor.fetchall():
            by_day[row["local_date"]].append(row)

        records = []
        for local_date, rows in sorted(by_day.items()):
            chosen, strategy = self._choose_daily_source(rows, context, "activity", "total_cal")
            raw_combined = sum(row["total_cal"] for row in rows)
            meta = self._daily_source_meta(rows, chosen, context, strategy, "total_cal")
            meta["raw_energy_calories"] = round(chosen["total_cal"], 1)
            if round(raw_combined, 1) != round(chosen["total_cal"], 1):
                meta["raw_combined_energy_calories"] = round(raw_combined, 1)
            records.append(self._base_record(
                "calories_daily",
                {"total": round(chosen["total_cal"] / _CALORIES_TO_KCAL, 0), "readings": chosen["readings"]},
                "kcal",
                _local_date_to_iso(local_date),
                user_id,
                **meta,
            ))
        return records

    def _extract_height(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM height_record_table WHERE height > 0 ORDER BY time")
        records = []
        for row in cursor.fetchall():
            records.append(self._base_record(
                "height",
                {"value": round(row["height"], 2)},
                "m",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **self._record_metadata(row, context),
            ))
        return records

    def _extract_oxygen_saturation(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        if not self._table_exists(conn, "oxygen_saturation_record_table"):
            return []
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM oxygen_saturation_record_table WHERE percentage > 0 ORDER BY time")
        records = []
        for row in cursor.fetchall():
            records.append(self._base_record(
                "oxygen_saturation",
                {"value": round(row["percentage"], 1)},
                "%",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **self._record_metadata(row, context),
            ))
        return records

    def _extract_vo2_max(self, conn: sqlite3.Connection, context: dict[str, Any], user_id: str) -> list[dict]:
        if not self._table_exists(conn, "vo2_max_record_table"):
            return []
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM vo2_max_record_table WHERE vo2_milliliters_per_minute_kilogram > 0 ORDER BY time")
        records = []
        for row in cursor.fetchall():
            meta = self._record_metadata(row, context)
            meta["measurement_method"] = row["measurement_method"]
            records.append(self._base_record(
                "vo2_max",
                {"value": round(row["vo2_milliliters_per_minute_kilogram"], 1)},
                "ml/kg/min",
                _epoch_ms_to_iso(row["time"]),
                user_id,
                **meta,
            ))
        return records

    def aggregate(self, records: list[dict]) -> list[dict]:
        return list(records)

def _parse_health_connect_export(path: str, user_id: str) -> dict:
    parser = HealthConnectParser()
    db_path = parser._resolve_db_path(path)

    try:
        stages, all_records = parser._extract_all(db_path, user_id)
        aggregated = parser.aggregate(all_records)

        return {
            "platform": parser.platform,
            "stages": stages,
            "records": all_records,
            "aggregated": aggregated,
        }
    finally:
        if db_path != path and os.path.exists(db_path):
            try:
                os.remove(db_path)
            except OSError:
                pass

async def import_health_connect_zip(
    content: bytes,
    user_id: str,
    db,
    *,
    emit=None,
    dedup: bool = True,
    source_document_id: str | None = None,
) -> dict:
    suffix = ".zip" if content[:4] == b"PK\x03\x04" else ".db"
    tmp_path = await asyncio.to_thread(write_temp_upload, content, suffix)

    try:
        parser = HealthConnectParser()
        result = await parser.parse(
            tmp_path,
            user_id=user_id,
            emit=emit,
        )

        records = result.get("aggregated", result.get("records", []))
        stages = result.setdefault("stages", [])

        await emit_import_stage(emit, stages, "building_rows_started", {"input_count": len(records)})
        metric_rows = await run_cpu_bound(
            build_metric_insert_rows,
            records,
            user_id,
            source_document_id,
            "health_connect",
        )
        await emit_import_stage(emit, stages, "rows_built", {"row_count": len(metric_rows)})

        metric_rows, skipped = await persist_metric_rows(
            db,
            user_id,
            "health_connect",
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
    finally:
        try:
            if os.path.exists(tmp_path):
                await asyncio.to_thread(os.remove, tmp_path)
        except OSError:
            pass
