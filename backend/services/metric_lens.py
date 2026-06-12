import re
from typing import Any, Callable
from services.metric_rows import metric_row_attr

def _f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _series_blood_pressure(pv, row_value, row_unit):
    out = []
    sys = _f(pv.get("systolic")) if pv else None
    dia = _f(pv.get("diastolic")) if pv else None
    pulse = _f(pv.get("pulse")) if pv else None
    if sys is None and row_value is not None:
        sys = row_value
    if sys is not None:
        out.append({"series_key": "bp_systolic", "value": sys, "unit": "mmHg"})
    if dia is not None:
        out.append({"series_key": "bp_diastolic", "value": dia, "unit": "mmHg"})
    if pulse is not None:
        out.append({"series_key": "pulse", "value": pulse, "unit": "bpm"})
    return out

def _series_heart_rate_daily(pv, row_value, row_unit):
    out = []
    if pv:
        for src, key in (("resting", "hr_resting"), ("avg", "hr_avg"), ("min", "hr_min"), ("max", "hr_max")):
            v = _f(pv.get(src))
            if v is not None:
                out.append({"series_key": key, "value": v, "unit": "bpm"})
    if not out and row_value is not None:
        out.append({"series_key": "hr_resting", "value": row_value, "unit": "bpm"})
    return out

def _series_heart_rate(pv, row_value, row_unit):
    if row_value is not None:
        return [{"series_key": "hr_avg", "value": row_value, "unit": "bpm"}]
    return []

def _series_sleep_daily(pv, row_value, row_unit):
    if not pv:
        if row_value is not None:
            return [{"series_key": "sleep_total_minutes", "value": row_value, "unit": "minutes"}]
        return []
    out = []
    deep = _f(pv.get("deep_minutes")) or 0
    light = _f(pv.get("light_minutes")) or 0
    rem = _f(pv.get("rem_minutes")) or 0
    awake = _f(pv.get("awake_minutes")) or 0
    sleeping = _f(pv.get("sleeping_minutes")) or 0
    total = deep + light + rem + awake + sleeping
    if total <= 0:
        total = _f(pv.get("duration_minutes")) or 0
    if total > 0:
        out.append({"series_key": "sleep_total_minutes", "value": total, "unit": "minutes"})
    if deep > 0:
        out.append({"series_key": "sleep_deep", "value": deep, "unit": "minutes"})
    if rem > 0:
        out.append({"series_key": "sleep_rem", "value": rem, "unit": "minutes"})
    if light > 0:
        out.append({"series_key": "sleep_light", "value": light, "unit": "minutes"})
    if awake > 0:
        out.append({"series_key": "sleep_awake", "value": awake, "unit": "minutes"})
    score = _f(pv.get("score"))
    if score is not None:
        out.append({"series_key": "sleep_score", "value": score, "unit": "score"})
    eff = _f(pv.get("efficiency"))
    if eff is not None:
        out.append({"series_key": "sleep_efficiency", "value": eff, "unit": "%"})
    return out

def _series_sleep(pv, row_value, row_unit):
    out = []
    score = _f(pv.get("score")) if pv else None
    if score is None and row_value is not None:
        score = row_value
    if score is not None:
        out.append({"series_key": "sleep_score", "value": score, "unit": "score"})
    if pv:
        eff = _f(pv.get("efficiency"))
        if eff is not None:
            out.append({"series_key": "sleep_efficiency", "value": eff, "unit": "%"})
        dur = _f(pv.get("duration_minutes"))
        if dur is not None:
            out.append({"series_key": "sleep_total_minutes", "value": dur, "unit": "minutes"})
    return out

def _series_stress_daily(pv, row_value, row_unit):
    out = []
    avg = _f(pv.get("avg")) if pv else None
    if avg is None and row_value is not None:
        avg = row_value
    if avg is not None:
        out.append({"series_key": "stress_avg", "value": avg, "unit": "score"})
    if pv:
        mx = _f(pv.get("max"))
        if mx is not None:
            out.append({"series_key": "stress_max", "value": mx, "unit": "score"})
    return out

def _series_stress(pv, row_value, row_unit):
    if row_value is not None:
        return [{"series_key": "stress_avg", "value": row_value, "unit": "score"}]
    return []

def _series_steps_daily(pv, row_value, row_unit):
    out = []
    steps = _f(pv.get("total_steps")) if pv else None
    if steps is None and row_value is not None:
        steps = row_value
    if steps is not None:
        out.append({"series_key": "steps", "value": steps, "unit": "steps"})
    if pv:
        dist = _f(pv.get("total_distance_m"))
        if dist is not None:
            out.append({"series_key": "distance_m", "value": dist, "unit": "m"})
        cal = _f(pv.get("total_calories"))
        if cal is not None:
            out.append({"series_key": "active_calories", "value": cal, "unit": "kcal"})
    return out

def _series_steps(pv, row_value, row_unit):
    if row_value is not None:
        return [{"series_key": "steps", "value": row_value, "unit": "steps"}]
    return []

def _series_activity_summary(pv, row_value, row_unit):
    out = []
    am = _f(pv.get("active_time_minutes")) if pv else None
    if am is None and row_value is not None:
        am = row_value
    if am is not None:
        out.append({"series_key": "active_minutes", "value": am, "unit": "minutes"})
    if pv:
        cal = _f(pv.get("calories"))
        if cal is not None:
            out.append({"series_key": "exercise_calories", "value": cal, "unit": "kcal"})
        dur = _f(pv.get("duration_minutes"))
        if dur is not None:
            out.append({"series_key": "exercise_duration", "value": dur, "unit": "minutes"})
    return out

def _series_exercise(pv, row_value, row_unit):
    out = []
    if pv:
        dur = _f(pv.get("duration_minutes"))
        if dur is not None:
            out.append({"series_key": "exercise_duration", "value": dur, "unit": "minutes"})
        cal = _f(pv.get("calories"))
        if cal is not None:
            out.append({"series_key": "exercise_calories", "value": cal, "unit": "kcal"})
    if not out and row_value is not None:
        out.append({"series_key": "exercise_duration", "value": row_value, "unit": "minutes"})
    return out

def _series_calories_daily(pv, row_value, row_unit):
    out = []
    if pv:
        for src, key in (("total", "calories_total"), ("active", "calories_active"), ("rest", "calories_rest")):
            v = _f(pv.get(src))
            if src == "total" and v is None and row_value is not None:
                v = row_value
            if v is not None:
                out.append({"series_key": key, "value": v, "unit": "kcal"})
    elif row_value is not None:
        out.append({"series_key": "calories_total", "value": row_value, "unit": "kcal"})
    return out

def _series_vitality_daily(pv, row_value, row_unit):
    v = _f(pv.get("total")) if pv else None
    if v is None and row_value is not None:
        v = row_value
    if v is not None:
        return [{"series_key": "vitality_score", "value": v, "unit": "score"}]
    return []

def _series_movement_daily(pv, row_value, row_unit):
    out = []
    am = _f(pv.get("active_minutes")) if pv else None
    if am is None and row_value is not None:
        am = row_value
    if am is not None:
        out.append({"series_key": "movement_active_minutes", "value": am, "unit": "minutes"})
    if pv:
        i = _f(pv.get("avg_intensity"))
        if i is not None:
            out.append({"series_key": "movement_intensity", "value": i, "unit": "score"})
    return out

def _series_oxygen_saturation(pv, row_value, row_unit):
    v = None
    if pv:
        v = _f(pv.get("avg"))
        if v is None:
            v = _f(pv.get("value"))
    if v is None and row_value is not None:
        v = row_value
    if v is not None:
        return [{"series_key": "oxygen_saturation", "value": v, "unit": "%"}]
    return []

def _series_recovery_hr(pv, row_value, row_unit):
    v = _f(pv.get("drop_60s")) if pv else None
    if v is None and row_value is not None:
        v = row_value
    if v is not None:
        return [{"series_key": "recovery_hr", "value": v, "unit": "bpm"}]
    return []

LENSES: dict[str, Callable] = {
    "blood_pressure":    _series_blood_pressure,
    "heart_rate_daily":  _series_heart_rate_daily,
    "heart_rate":        _series_heart_rate,
    "sleep_daily":       _series_sleep_daily,
    "sleep":             _series_sleep,
    "stress_daily":      _series_stress_daily,
    "stress":            _series_stress,
    "steps_daily":       _series_steps_daily,
    "steps":             _series_steps,
    "activity_summary":  _series_activity_summary,
    "exercise":          _series_exercise,
    "calories_daily":    _series_calories_daily,
    "vitality_daily":    _series_vitality_daily,
    "movement_daily":    _series_movement_daily,
    "oxygen_saturation": _series_oxygen_saturation,
    "recovery_hr":       _series_recovery_hr,
}

def expand_metric_row(metric_row: Any) -> list[dict]:
    if metric_row is None:
        return []
    mt = metric_row_attr(metric_row, "metric_type")
    if not mt:
        return []
    row_value = _f(metric_row_attr(metric_row, "value"))
    row_unit = metric_row_attr(metric_row, "unit")
    record_meta = metric_row_attr(metric_row, "record_metadata") or {}
    pv = record_meta.get("parsed_value") if isinstance(record_meta, dict) else None
    if not isinstance(pv, dict):
        pv = None

    lens = LENSES.get(mt)
    if lens:
        return lens(pv, row_value, row_unit)

    if row_value is None:
        return []
    return [{"series_key": mt, "value": row_value, "unit": row_unit}]

_PRIMARY_SERIES = {
    "blood_pressure": "bp_systolic",
    "heart_rate_daily": "hr_resting",
    "heart_rate": "hr_avg",
    "sleep_daily": "sleep_total_minutes",
    "sleep": "sleep_score",
    "stress_daily": "stress_avg",
    "stress": "stress_avg",
    "steps_daily": "steps",
    "steps": "steps",
    "activity_summary": "active_minutes",
    "exercise": "exercise_duration",
    "calories_daily": "calories_total",
    "vitality_daily": "vitality_score",
    "movement_daily": "movement_active_minutes",
    "oxygen_saturation": "oxygen_saturation",
    "recovery_hr": "recovery_hr",
}

def primary_series_key(metric_type: str) -> str:
    return _PRIMARY_SERIES.get(metric_type, metric_type)

def series_keys_for(metric_type: str) -> list[str]:
    families = {
        "blood_pressure":   ["bp_systolic", "bp_diastolic", "pulse"],
        "heart_rate_daily": ["hr_resting", "hr_avg", "hr_min", "hr_max"],
        "heart_rate":       ["hr_avg"],
        "sleep_daily":      ["sleep_total_minutes", "sleep_deep", "sleep_rem", "sleep_light", "sleep_awake", "sleep_score", "sleep_efficiency"],
        "sleep":            ["sleep_score", "sleep_efficiency", "sleep_total_minutes"],
        "stress_daily":     ["stress_avg", "stress_max"],
        "stress":           ["stress_avg"],
        "steps_daily":      ["steps", "distance_m", "active_calories"],
        "steps":            ["steps"],
        "activity_summary": ["active_minutes", "exercise_calories", "exercise_duration"],
        "exercise":         ["exercise_duration", "exercise_calories"],
        "calories_daily":   ["calories_total", "calories_active", "calories_rest"],
        "vitality_daily":   ["vitality_score"],
        "movement_daily":   ["movement_active_minutes", "movement_intensity"],
        "oxygen_saturation": ["oxygen_saturation"],
        "recovery_hr":      ["recovery_hr"],
    }
    return families.get(metric_type, [metric_type])

SERIES_REGISTRY: dict[str, dict] = {
    "hr_resting":         {"category": "heart",    "label": "Resting HR",       "unit": "bpm",       "optimal": [50, 65],    "weight": 1.5, "direction": "lower_better",  "embed": True},
    "hr_avg":             {"category": "heart",    "label": "Avg HR",           "unit": "bpm",       "weight": 0.0,          "direction": "lower_better",                 "embed": False},
    "hr_min":             {"category": "heart",    "label": "Min HR",           "unit": "bpm",       "weight": 0.0,          "direction": "lower_better",                 "embed": False},
    "hr_max":             {"category": "heart",    "label": "Max HR",           "unit": "bpm",       "weight": 0.0,          "direction": "neutral",                      "embed": False},
    "hrv":                {"category": "heart",    "label": "HRV",              "unit": "ms",        "optimal": [35, None],  "weight": 1.3, "direction": "higher_better", "embed": True},
    "resting_heart_rate": {"category": "heart",    "label": "Resting HR",       "unit": "bpm",       "optimal": [50, 65],    "weight": 1.2, "direction": "lower_better",  "embed": True},

    "bp_systolic":  {"category": "heart", "label": "Systolic BP",  "unit": "mmHg", "optimal": [90, 120], "clinical_bounds": [70, 160], "weight": 1.5, "direction": "lower_better",  "embed": True},
    "bp_diastolic": {"category": "heart", "label": "Diastolic BP", "unit": "mmHg", "optimal": [60, 80],  "clinical_bounds": [40, 110], "weight": 0.5, "direction": "lower_better",  "embed": True},
    "pulse":        {"category": "heart", "label": "Pulse",        "unit": "bpm",  "weight": 0.0,        "direction": "neutral",                                                     "embed": True},

    "sleep_total_minutes": {"category": "sleep", "label": "Sleep Duration",   "unit": "minutes", "optimal": [420, 540], "weight": 1.5, "direction": "higher_better", "embed": True},
    "sleep_deep":          {"category": "sleep", "label": "Deep Sleep",       "unit": "minutes", "weight": 0.0,         "direction": "higher_better",                "embed": True},
    "sleep_rem":           {"category": "sleep", "label": "REM Sleep",        "unit": "minutes", "weight": 0.0,         "direction": "higher_better",                "embed": True},
    "sleep_light":         {"category": "sleep", "label": "Light Sleep",      "unit": "minutes", "weight": 0.0,         "direction": "neutral",                      "embed": False},
    "sleep_awake":         {"category": "sleep", "label": "Awake",            "unit": "minutes", "weight": 0.0,         "direction": "lower_better",                 "embed": False},
    "sleep_score":         {"category": "sleep", "label": "Sleep Score",      "unit": "score",   "optimal": [80, None], "weight": 1.0, "direction": "higher_better", "embed": True},
    "sleep_efficiency":    {"category": "sleep", "label": "Sleep Efficiency", "unit": "%",       "optimal": [85, None], "weight": 0.0, "direction": "higher_better", "embed": True},

    "stress_avg": {"category": "heart", "label": "Avg Stress",  "unit": "score", "optimal": [None, 30], "weight": 1.0, "direction": "lower_better", "embed": True},
    "stress_max": {"category": "heart", "label": "Peak Stress", "unit": "score", "weight": 0.0,         "direction": "lower_better",                "embed": False},

    "steps":             {"category": "activity", "label": "Steps",            "unit": "steps",   "optimal": [7000, None], "weight": 1.2, "direction": "higher_better", "embed": True},
    "distance_m":        {"category": "activity", "label": "Distance",         "unit": "m",       "weight": 0.0,           "direction": "neutral",                      "embed": False},
    "active_calories":   {"category": "activity", "label": "Active Calories",  "unit": "kcal",    "weight": 0.0,           "direction": "neutral",                      "embed": False},
    "active_minutes":    {"category": "activity", "label": "Active Minutes",   "unit": "minutes", "optimal": [21, None],   "weight": 1.0, "direction": "higher_better", "embed": True},
    "exercise_calories": {"category": "activity", "label": "Exercise Calories","unit": "kcal",    "weight": 0.0,           "direction": "neutral",                      "embed": False},
    "exercise_duration": {"category": "activity", "label": "Exercise",         "unit": "minutes", "weight": 0.0,           "direction": "neutral",                      "embed": False},
    "floors_daily":      {"category": "activity", "label": "Floors",           "unit": "floors",  "optimal": [10, None],   "weight": 0.5, "direction": "higher_better", "embed": False},
    "calories_total":    {"category": "activity", "label": "Total Calories",   "unit": "kcal",    "weight": 0.4,           "direction": "neutral",                      "embed": False},
    "calories_active":   {"category": "activity", "label": "Active Calories",  "unit": "kcal",    "weight": 0.0,           "direction": "neutral",                      "embed": False},
    "calories_rest":     {"category": "activity", "label": "Resting Calories", "unit": "kcal",    "weight": 0.0,           "direction": "neutral",                      "embed": False},

    "weight":               {"category": "body", "label": "Weight",          "unit": "kg",    "weight": 0.0,               "direction": "neutral",      "embed": True},
    "bmi":                  {"category": "body", "label": "BMI",             "unit": "kg/m2", "optimal": [18.5, 24.9],     "clinical_bounds": [16, 35], "weight": 1.0, "direction": "neutral",       "embed": True},
    "body_fat_percentage":  {"category": "body", "label": "Body Fat %",      "unit": "%",     "optimal": [10, 22],         "weight": 0.5,               "direction": "neutral",                      "embed": True},
    "skeletal_muscle_mass": {"category": "body", "label": "Skeletal Muscle", "unit": "kg",    "weight": 0.3,               "direction": "higher_better",                                             "embed": True},
    "body_water":           {"category": "body", "label": "Body Water",      "unit": "L",     "weight": 0.2,               "direction": "neutral",                                                   "embed": False},
    "bmr":                  {"category": "body", "label": "BMR",             "unit": "kcal",  "weight": 0.1,               "direction": "neutral",                                                   "embed": False},
    "visceral_fat":         {"category": "body", "label": "Visceral Fat",    "unit": "level", "optimal": [None, 9],        "weight": 0.5,               "direction": "lower_better",                 "embed": True},
    "height":               {"category": "body", "label": "Height",          "unit": "cm",    "weight": 0.0,               "direction": "neutral",                                                   "embed": False},

    "oxygen_saturation": {"category": "body", "label": "SpO2",             "unit": "%",      "optimal": [95, 100], "weight": 1.0, "direction": "higher_better", "embed": True},
    "respiratory_rate":  {"category": "body", "label": "Respiratory Rate", "unit": "bpm",    "optimal": [12, 20],  "weight": 0.8, "direction": "lower_better",  "embed": True},
    "skin_temperature":  {"category": "body", "label": "Skin Temp",        "unit": "celsius","weight": 0.0,        "direction": "neutral",                       "embed": True},

    "vo2_max":                 {"category": "heart",    "label": "VO2 Max",  "unit": "mL/kg/min","optimal": [40, None], "clinical_bounds": [20, 60], "weight": 1.2, "direction": "higher_better", "embed": True},
    "recovery_hr":             {"category": "heart",    "label": "HR Recovery","unit": "bpm",    "optimal": [18, None], "clinical_bounds": [0, 60],  "weight": 1.2, "direction": "higher_better", "embed": True},
    "vitality_score":          {"category": "activity", "label": "Vitality Score","unit": "score","optimal": [70, None],"clinical_bounds": [0, 100], "weight": 1.5, "direction": "higher_better", "embed": True},
    "movement_active_minutes": {"category": "activity", "label": "Movement",  "unit": "minutes",  "optimal": [60, None], "weight": 0.8, "direction": "higher_better", "embed": True},
    "movement_intensity":      {"category": "activity", "label": "Intensity", "unit": "score",    "weight": 0.0,         "direction": "neutral",                       "embed": False},
}

def get_series_label(series_key: str) -> str:
    return SERIES_REGISTRY.get(series_key, {}).get("label") or series_key

def get_series_category(series_key: str) -> str:
    return SERIES_REGISTRY.get(series_key, {}).get("category", "other")

def get_series_unit(series_key: str) -> str | None:
    return SERIES_REGISTRY.get(series_key, {}).get("unit")

def get_series_direction(series_key: str) -> str:
    return SERIES_REGISTRY.get(series_key, {}).get("direction", "neutral")

def get_series_weight(series_key: str) -> float:
    return SERIES_REGISTRY.get(series_key, {}).get("weight", 1.0)

def get_series_optimal(series_key: str) -> tuple[float | None, float | None] | None:
    opt = SERIES_REGISTRY.get(series_key, {}).get("optimal")
    return (opt[0], opt[1]) if opt else None

def get_series_clinical_bounds(series_key: str) -> tuple[float, float] | None:
    cb = SERIES_REGISTRY.get(series_key, {}).get("clinical_bounds")
    return (cb[0], cb[1]) if cb else None

def get_series_embed(series_key: str) -> bool:
    return SERIES_REGISTRY.get(series_key, {}).get("embed", False)

def parse_optimal_range(text: str | None) -> tuple[float | None, float | None] | None:
    if not text or not isinstance(text, str):
        return None
    nums = re.findall(r"\d+(?:\.\d+)?", text)
    if not nums:
        return None
    vals = [float(n) for n in nums]
    if "<" in text or "≤" in text or "less than" in text.lower():
        return (None, vals[0])
    if ">" in text or "≥" in text or "greater than" in text.lower():
        return (vals[0], None)
    if len(vals) >= 2:
        return (vals[0], vals[-1])
    return None