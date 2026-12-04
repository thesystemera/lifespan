from collections import defaultdict
from datetime import date, datetime, timedelta, tzinfo
from collections.abc import Sequence
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.user_time import DEFAULT_TIMEZONE, valid_timezone_name
from models.health_record import HealthMetric
from models.user import User
from services.metric_lens import (
    SERIES_REGISTRY,
    expand_metric_row,
    get_series_category,
    get_series_clinical_bounds,
    get_series_direction,
    get_series_label,
    get_series_optimal,
    get_series_weight,
    parse_optimal_range,
    series_keys_for,
)
from services.metric_rows import metric_local_day, metric_row_attr
from services.health_utils import parse_iso_date

METRIC_ROW_COLUMNS = (
    HealthMetric.id,
    HealthMetric.metric_type,
    HealthMetric.value,
    HealthMetric.unit,
    HealthMetric.source,
    HealthMetric.source_document_id,
    HealthMetric.recorded_at,
    HealthMetric.record_metadata,
)

_DIRECTIONAL = {"higher_better", "lower_better"}

async def fetch_user_timezone(db: AsyncSession, user_id) -> ZoneInfo:
    name = (await db.execute(select(User.timezone).where(User.id == user_id))).scalar_one_or_none()
    return ZoneInfo(valid_timezone_name(name) or DEFAULT_TIMEZONE)

def week_start_of(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()

def _month_start_of(day: str) -> str:
    return f"{day[:7]}-01"

_BUCKET_STARTS = {"weekly": week_start_of, "monthly": _month_start_of}

def _parse_date(d: str) -> datetime:
    return parse_iso_date(d)

def _date_span(start: str, end: str) -> list[str]:
    d = _parse_date(start)
    end_d = _parse_date(end)
    dates = []
    while d <= end_d:
        dates.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return dates

def _ema(values: list[float], window: int) -> list[float]:
    if window <= 1 or len(values) < window:
        return values
    multiplier = 2 / (window + 1)
    smoothed = [values[0]]
    for v in values[1:]:
        smoothed.append((v - smoothed[-1]) * multiplier + smoothed[-1])
    return smoothed

def _resolve_category(series_key: str, source: str | None, panel: str | None) -> str:
    cat = get_series_category(series_key)
    if cat == "other" and source == "lab_document":
        return panel or "labs"
    return cat

def _score_optimal(value: float, opt_lo: float | None, opt_hi: float | None,
                   bound_lo: float, bound_hi: float) -> float:
    lo_ok = opt_lo is None or value >= opt_lo
    hi_ok = opt_hi is None or value <= opt_hi
    if lo_ok and hi_ok:
        return 100.0

    if not lo_ok and opt_lo is not None:
        if bound_lo >= opt_lo:
            return 0.0
        return max(0.0, 100.0 - (opt_lo - value) / (opt_lo - bound_lo) * 100.0)

    if not hi_ok and opt_hi is not None:
        if bound_hi <= opt_hi:
            return 0.0
        return max(0.0, 100.0 - (value - opt_hi) / (bound_hi - opt_hi) * 100.0)

    return 0.0

def _composite_weight(series_key: str, attrs: dict) -> float:
    if not attrs["optimal"] and (series_key not in SERIES_REGISTRY or attrs["direction"] not in _DIRECTIONAL):
        return 0.0
    return get_series_weight(series_key)

def _expand_composite_filter(composite_filter: list[str] | None) -> set[str] | None:
    if not composite_filter:
        return None
    out: set[str] = set()
    for entry in composite_filter:
        expanded = series_keys_for(entry)
        out.update(expanded)
    return out

def _resolve_series_attrs(series_key: str, norms: dict | None) -> dict:
    optimal = get_series_optimal(series_key)
    direction = get_series_direction(series_key)
    clinical_bounds = get_series_clinical_bounds(series_key)

    norm = (norms or {}).get(series_key) if norms else None
    if norm:
        n_dir = norm.get("direction") if isinstance(norm, dict) else getattr(norm, "direction", None)
        if n_dir:
            direction = n_dir
        n_opt_raw = norm.get("optimal_range") if isinstance(norm, dict) else getattr(norm, "optimal_range", None)
        parsed = parse_optimal_range(n_opt_raw)
        if parsed:
            optimal = parsed

    return {"optimal": optimal, "direction": direction, "clinical_bounds": clinical_bounds}

def normalize_metrics_data(
    rows: Sequence[HealthMetric | tuple],
    smooth_days: int = 30,
    metric_types: list[str] | None = None,
    composite_metric_types: list[str] | None = None,
    norms: dict | None = None,
    *,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    return _normalize(rows, smooth_days, metric_types, composite_metric_types, norms, tz)[0]

def _mean(values: list[float]) -> float:
    return sum(values) / len(values)

def bucket_metrics_data(
    rows: Sequence[HealthMetric | tuple],
    resolution: str,
    smooth_days: int = 30,
    metric_types: list[str] | None = None,
    composite_metric_types: list[str] | None = None,
    norms: dict | None = None,
    *,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    bucket_of = _BUCKET_STARTS[resolution]
    data, observed = _normalize(rows, smooth_days, metric_types, composite_metric_types, norms, tz)

    metrics_out: dict[str, dict] = {}
    for key, info in data["metrics"].items():
        by_day = {p["date"]: p for p in info["daily"]}
        grouped: dict[str, list[str]] = defaultdict(list)
        for day in sorted(observed.get(key, {})):
            grouped[bucket_of(day)].append(day)
        buckets = []
        for start, days in grouped.items():
            readings = [v for d in days for v in observed[key][d]]
            points = [by_day[d] for d in days if d in by_day]
            buckets.append({
                "start": start,
                "days": len(days),
                "mean": round(_mean([_mean(observed[key][d]) for d in days]), 2),
                "min": round(min(readings), 2),
                "max": round(max(readings), 2),
                "normalized": round(_mean([p["normalized"] for p in points]), 1) if points else None,
                "score": round(_mean([p["score"] for p in points]), 1) if points else None,
            })
        metrics_out[key] = {**{k: v for k, v in info.items() if k != "daily"}, "buckets": buckets}

    comp_grouped: dict[str, list[float]] = defaultdict(list)
    for p in data["composite"]:
        comp_grouped[bucket_of(p["date"])].append(p["score"])
    composite = [
        {"start": start, "days": len(scores), "mean": round(_mean(scores), 1),
         "min": min(scores), "max": max(scores)}
        for start, scores in comp_grouped.items()
    ]
    return {"metrics": metrics_out, "composite": composite}

def _normalize(
    rows: Sequence[HealthMetric | tuple],
    smooth_days: int,
    metric_types: list[str] | None,
    composite_metric_types: list[str] | None,
    norms: dict | None,
    tz: tzinfo | None,
) -> tuple[dict[str, Any], dict[str, dict[str, list[float]]]]:

    INTERP_WINDOW = 14
    MAX_FORWARD_FILL = 90
    MIN_CONTRIBUTORS = 2

    if metric_types:
        type_set = set(metric_types)
        rows = [r for r in rows if metric_row_attr(r, "metric_type") in type_set]
    if not rows:
        return {"metrics": {}, "composite": []}, {}

    by_series_date: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    series_units: dict[str, str | None] = {}
    series_to_metric_type: dict[str, str] = {}
    series_to_source: dict[str, str] = {}
    series_to_panel: dict[str, str | None] = {}
    all_dates: set[str] = set()

    for m in rows:
        date_str = metric_local_day(metric_row_attr(m, "recorded_at"), tz)
        mt = metric_row_attr(m, "metric_type")
        src = metric_row_attr(m, "source") or ""
        meta = metric_row_attr(m, "record_metadata") or {}
        panel = meta.get("panel") if isinstance(meta, dict) else None
        for series in expand_metric_row(m):
            key = series["series_key"]
            val = series["value"]
            if val is None:
                continue
            by_series_date[key][date_str].append(val)
            series_units.setdefault(key, series.get("unit"))
            series_to_metric_type.setdefault(key, mt)
            series_to_source.setdefault(key, src)
            series_to_panel.setdefault(key, panel)
            all_dates.add(date_str)

    if not all_dates:
        return {"metrics": {}, "composite": []}, {}

    daily: dict[str, list[dict]] = {}
    series_ranges: dict[str, dict] = {}
    series_attrs: dict[str, dict] = {}

    for key, dates in by_series_date.items():
        series = []
        all_vals = []
        for d, vals in sorted(dates.items()):
            avg = sum(vals) / len(vals)
            series.append({"date": d, "raw": round(avg, 2)})
            all_vals.append(avg)
        daily[key] = series
        all_vals.sort()
        n = len(all_vals)
        lo = all_vals[max(0, int(n * 0.05))] if n > 0 else 0
        hi = all_vals[min(n - 1, int(n * 0.95))] if n > 0 else 1
        if hi <= lo:
            hi = lo + 1
        attrs = _resolve_series_attrs(key, norms)
        series_attrs[key] = attrs
        series_ranges[key] = {"min": lo, "max": hi, "count": n,
                              "direction": attrs["direction"]}

    sorted_dates = sorted(all_dates)
    date_contributors: dict[str, int] = defaultdict(int)
    for key, dates in by_series_date.items():
        for d in dates:
            date_contributors[d] += 1
    trimmed_start = sorted_dates[0]
    for d in sorted_dates:
        if date_contributors.get(d, 0) >= MIN_CONTRIBUTORS:
            trimmed_start = d
            break

    date_range = _date_span(trimmed_start, sorted_dates[-1])

    filled: dict[str, list[dict]] = {}
    for key, series in daily.items():
        lookup = {p["date"]: p["raw"] for p in series}
        next_actual: list[int | None] = [None] * len(date_range)
        upcoming: int | None = None
        for i in range(len(date_range) - 1, -1, -1):
            if date_range[i] in lookup:
                upcoming = i
            next_actual[i] = upcoming

        filled_series: list[dict] = []
        last_val = None
        last_idx: int | None = None
        for i, d in enumerate(date_range):
            if d in lookup:
                last_val = lookup[d]
                last_idx = i
                filled_series.append({"date": d, "raw": last_val})
            elif last_val is not None and last_idx is not None:
                gap = i - last_idx
                if gap <= INTERP_WINDOW:
                    nxt = next_actual[i]
                    if nxt is not None:
                        next_val = lookup[date_range[nxt]]
                        progress = gap / (nxt - last_idx)
                        interp = last_val + (next_val - last_val) * progress
                        filled_series.append({"date": d, "raw": round(interp, 2)})
                    else:
                        filled_series.append({"date": d, "raw": last_val})
                elif gap <= MAX_FORWARD_FILL:
                    filled_series.append({"date": d, "raw": last_val})
        filled[key] = filled_series

    normalized: dict[str, list[dict]] = {}
    for key, series in filled.items():
        r = series_ranges[key]
        rng = r["max"] - r["min"]
        attrs = series_attrs[key]
        opt = attrs["optimal"]
        norm_series = []
        for pt in series:
            clipped = max(r["min"], min(r["max"], pt["raw"]))
            nval = round(((clipped - r["min"]) / rng) * 100, 1) if rng > 0 else 50

            pt_out = {"date": pt["date"], "raw": pt["raw"], "normalized": nval}

            if opt:
                opt_lo, opt_hi = opt
                cb = attrs["clinical_bounds"]
                opt_span = (opt_hi or opt_lo or 0) - (opt_lo or 0) if (opt_lo and opt_hi) else 10
                min_spread = max(opt_span * 0.5, 5)
                bound_lo = r["min"]
                bound_hi = r["max"]
                if opt_lo is not None:
                    bound_lo = min(bound_lo, opt_lo - min_spread)
                if opt_hi is not None:
                    bound_hi = max(bound_hi, opt_hi + min_spread)
                if cb:
                    bound_lo = min(bound_lo, cb[0])
                    bound_hi = max(bound_hi, cb[1])
                pt_out["score"] = round(
                    _score_optimal(pt["raw"], opt_lo, opt_hi, bound_lo, bound_hi), 1)
            else:
                direction = r["direction"]
                pt_out["score"] = nval if direction != "lower_better" else (100 - nval)

            norm_series.append(pt_out)
        normalized[key] = norm_series

    if smooth_days > 1:
        for key in normalized:
            vals = [p["normalized"] for p in normalized[key]]
            smoothed = _ema(vals, smooth_days)
            for i, p in enumerate(normalized[key]):
                p["normalized"] = round(smoothed[i], 1)

    composite_keys = _expand_composite_filter(composite_metric_types)

    date_weights: dict[str, list[float]] = defaultdict(list)
    date_scores: dict[str, list[float]] = defaultdict(list)
    for key, series in normalized.items():
        if composite_keys is not None and key not in composite_keys:
            continue
        w = _composite_weight(key, series_attrs[key])
        if w <= 0:
            continue
        for pt in series:
            date_scores[pt["date"]].append(pt["score"] * w)
            date_weights[pt["date"]].append(w)

    composite = []
    for d in sorted(date_scores.keys()):
        total_w = sum(date_weights[d])
        weighted_sum = sum(date_scores[d])
        composite.append({
            "date": d,
            "score": round(weighted_sum / total_w, 1) if total_w > 0 else 0,
            "contributors": len(date_scores[d]),
        })

    if smooth_days > 1:
        comp_vals = [p["score"] for p in composite]
        comp_smoothed = _ema(comp_vals, smooth_days)
        for i, p in enumerate(composite):
            p["score"] = round(comp_smoothed[i], 1)

    return {
        "metrics": {
            key: {
                "label": get_series_label(key),
                "category": _resolve_category(key, series_to_source.get(key), series_to_panel.get(key)),
                "direction": series_attrs[key]["direction"],
                "range": {"min": series_ranges[key]["min"], "max": series_ranges[key]["max"]},
                "optimal": list(series_attrs[key]["optimal"]) if series_attrs[key]["optimal"] else None,
                "weight": _composite_weight(key, series_attrs[key]),
                "unit": series_units.get(key),
                "metric_type": series_to_metric_type.get(key),
                "daily": series,
            }
            for key, series in normalized.items()
        },
        "composite": composite,
    }, by_series_date
