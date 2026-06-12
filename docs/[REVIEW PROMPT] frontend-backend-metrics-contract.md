# Review Prompt — Frontend/Backend Metrics Contract Audit

**Use this prompt verbatim when spawning a review agent (e.g. /ultrareview, a fresh Claude session, or similar).**
**The reviewer needs no prior context — everything required is in this document.**

---

## What I need from you

Audit the contract between the frontend chart/dashboard layer and the backend metrics abstraction layer in this codebase. The specific concerns are:

1. **Are the frontend charts showing all the data the backend can produce?** There is a two-layer model (described below) where the backend expands a single `metric_type` row into multiple independent `series_keys`. I suspect the frontend is only rendering a subset.

2. **Is the frontend duplicating config the backend already owns?** The backend has a single source of truth (`SERIES_REGISTRY`) for every series label, category, unit, optimal range, and colour hint. The frontend appears to have parallel hardcoded tables. Identify every place the frontend re-declares something the backend already knows.

3. **Are there silent lookup failures?** Particularly norm lookups — the norms API now returns data keyed by `series_key`, but old frontend code may still look them up by `metric_type`.

4. **Is the chart data pipeline consistent with the scored/normalised API pipeline?** The dashboard appears to have two independent paths from DB rows to chart data. Are they consistent?

For each issue found: describe the gap, cite the file and line, and propose the minimal fix. Do not rewrite working code for style. Do not propose architectural rewrites unless they are the only coherent fix.

---

## Background — the two-layer model

The backend was recently refactored to add a second analysis layer.

**Before (flat):** one `HealthMetric` row → one scalar → one analysis unit (e.g. `blood_pressure` → MAP value).

**After (two-layer):**
```
Layer 1 — Storage:
  HealthMetric row:
    metric_type     = "blood_pressure"
    value           = 120   (systolic, legacy compat)
    record_metadata.parsed_value = { "systolic": 120, "diastolic": 79, "pulse": 70 }

Layer 2 — Lens (backend/services/metric_lens.py):
  expand_metric_row(row) → [
    { series_key: "bp_systolic",  value: 120, unit: "mmHg" },
    { series_key: "bp_diastolic", value: 79,  unit: "mmHg" },
    { series_key: "pulse",        value: 70,  unit: "bpm"  },
  ]
```

**All analysis** (scoring, norms, anomaly detection, AI tool) operates on `series_keys`. `SERIES_REGISTRY` in `backend/services/metric_lens.py` is the SSOT for every series's `label`, `category`, `unit`, `optimal`, `direction`, `weight`, `clinical_bounds`, and `embed` (whether to include in anomaly vector).

Multi-valued expansions (defined in `LENSES` in the same file):
| `metric_type` | expands to `series_keys` |
|---|---|
| `blood_pressure` | `bp_systolic`, `bp_diastolic`, `pulse` |
| `heart_rate_daily` | `hr_resting`, `hr_avg`, `hr_min`, `hr_max` |
| `sleep_daily` | `sleep_total_minutes`, `sleep_deep`, `sleep_rem`, `sleep_light`, `sleep_awake` |
| `sleep` | `sleep_score`, `sleep_efficiency` |
| `stress_daily` | `stress_avg`, `stress_max` |
| `activity_summary` | `active_minutes`, `exercise_calories` |
| `exercise` | `exercise_duration`, `exercise_calories` |
| `calories_daily` | `calories_total`, `calories_active`, `calories_rest` |
| `vitality_daily` | `vitality_score` |
| `movement_daily` | `movement_active_minutes`, `movement_intensity` |
| `oxygen_saturation` | `oxygen_saturation` (1:1) |
| `recovery_hr` | `recovery_hr` (1:1) |
| All others (labs, weight, HRV, etc.) | 1:1, `metric_type` IS the `series_key` |

The `normalize_metrics_data()` function (`backend/services/metrics_normalizer.py`) is what the AI tool (`get_metric_data`) calls. It returns:
```json
{
  "metrics": {
    "bp_systolic":  { "label": "Systolic BP", "category": "heart", "direction": "lower_better", "daily": [{"date": "...", "raw": 120, "score": 72, "normalized": 72}] },
    "bp_diastolic": { "label": "Diastolic BP", "category": "heart", ...},
    "pulse":        { "label": "Pulse", ...}
  },
  "composite": [...]
}
```

The norms API (`GET /health/norms`, handler in `backend/services/health_utils.py:fetch_user_norms_by_series`) returns `{ series_key → norm_object }`, e.g. `{ "bp_systolic": { percentiles: {...}, optimal_range: "90-120 mmHg", optimal_lo: 90, optimal_hi: 120, ... } }`.

---

## Frontend files to audit

### `frontend/src/utils/metrics.js`

This is the key file. It contains several hardcoded tables:

**`METRIC_LABELS`** (line 1–21): maps `metric_type` → display name string. Does not cover `series_keys` like `hr_resting`, `bp_systolic`, `sleep_deep`. Compare against `SERIES_REGISTRY` in `metric_lens.py`.

**`METRIC_CATEGORIES`** (line 23–28): maps `category → [metric_type]`. The backend's `SERIES_REGISTRY` has `category` per `series_key`. `getMetricCategory()` (line 67) uses this table. Check where it's called and whether it ever receives a `series_key` instead of a `metric_type`.

**`MULTI_LINE_CONFIG`** (line 30–63): maps `metric_type → [{key, series_key, color, name}]`. This is a frontend-side duplication of the backend `LENSES` structure. `key` is a raw `parsed_value` key name (e.g. `"systolic"`); `series_key` is the backend series key (e.g. `"bp_systolic"`). Check:
- Are all multi-valued `metric_types` represented? Cross-check against the expansion table above.
- Is `sleep_score` / `sleep_efficiency` reachable from the main sleep chart, or do they live on a separate tile?
- Does `heart_rate_daily` show `hr_resting` but also `hr_avg`/`hr_min`/`hr_max` or only some?

**`DISPLAY_SPECS`** (line 95–107): hardcodes per-metric_type extraction logic. `blood_pressure` has `normSeriesKey: 'systolic'` — note this is the `parsed_value` key, not the `series_key` (`bp_systolic`). Check if this causes norm lookup failures.

**`getDomain()`** (line 269–295): hardcodes domain rules by `metric_type` string matching (`=== 'blood_pressure'`, `.startsWith('heart_rate')`, etc.). `SERIES_REGISTRY` has `clinical_bounds` per `series_key`. Check whether this branching logic is still needed or has become stale/incomplete.

**`getComparableNorm()`** (line 154–157): called as `getComparableNorm(metric_type, display, norms)` where `norms` is now `{ series_key: norm }`. This will fail for multi-valued metric_types (e.g. passing `"blood_pressure"` to look up in a dict keyed by `"bp_systolic"`).

### `frontend/src/pages/Dashboard.jsx`

**Metric fetch and chart data construction** (around line 645–699): fetches raw `HealthMetric` rows from `GET /health/metrics`. Builds `chartData[metric_type]` by calling `getDisplayValue(row)` (which reads `row.value` / `record_metadata.parsed_value`) and then spreads all numeric `parsed_value` keys into each chart point. So a blood pressure point gets `{ date, value: 120, systolic: 120, diastolic: 79 }`. This works with `MULTI_LINE_CONFIG` which references `key: 'systolic'`.

**Norm lookup** (around line 826): `getComparableNorm(type, display, norms)` is called where `type = m.metric_type`. Audit this against the current norms shape.

**Category grouping** (around line 704–714): uses `getMetricCategory()` which reads from `METRIC_CATEGORIES` — hardcoded `metric_type` lists. Any `metric_type` not in that table falls to `'other'` and disappears into the collapsed "Other" accordion.

**`BODY_COMPOSITE`** and `HIDDEN_METRICS` sets (line 701–702): hardcoded lists of `metric_type` strings. Cross-check against what the backend ships.

### `frontend/src/components/MetricTile.jsx`

**`GenericExpanded` component** (around line 572): checks `MULTI_LINE_CONFIG[metricType]`. If found, renders a multi-line `LineChart` using `series.map(s => s.key)` as data keys. If not found, renders a single-value `AreaChart` using `dataKey="value"`.

The `MULTI_LINE_CONFIG` keys reference `parsed_value` sub-keys (e.g. `key: 'systolic'`), not `series_keys`. The chart point data is built in Dashboard from `parsed_value` spread. So the chart data and config are consistent with each other — but both are a parallel system to the normalised series_key API. Determine whether this parallel system renders all the data, or whether the series_key-based API produces anything that never reaches the chart.

**Norm rendering** (line 606): `renderSeriesNormLines(series, norms, metricUnit, yDomain)` — this function receives `series` from `MULTI_LINE_CONFIG` (which has `series_key` fields) and `norms` (which is `{ series_key: norm }`). This is the one place where the lookup chain correctly uses `series_key`. Verify that `renderSeriesNormLines` in `NormChartOverlay.jsx` actually uses `series_key` as the lookup key.

**`SleepStagesPanel`** (around line 130): reads `parsed_value.deep_minutes`, `rem_minutes`, `light_minutes`, `awake_minutes`. These correspond to `sleep_deep`, `sleep_rem`, `sleep_light`, `sleep_awake` series_keys — but the panel shows the composition bar only, not the score or efficiency. Where do score and efficiency render?

### `frontend/src/design-language/NormChartOverlay.jsx`

Check `renderSeriesNormLines` — verify it looks up norms by `s.series_key`, not by `s.key` or `s.name`.

---

## The core question to resolve

The dashboard chart pipeline:
```
GET /health/metrics → raw rows → getDisplayValue() → chartData[metric_type]
                                                      ↓
                                              MULTI_LINE_CONFIG[metric_type]
                                              → chart using parsed_value.key
```

The scored/AI pipeline:
```
normalize_metrics_data(rows) → response.metrics[series_key]
                              → used by AI tool, scorecard, anomaly engine
```

These are two separate paths from the same DB rows. The question is: **does the dashboard chart pipeline produce all the same series as the scored pipeline, or are some series_keys visible to the AI and scorecard but invisible in the dashboard charts?**

Identify any series_keys that exist in `SERIES_REGISTRY` (and are produced by `expand_metric_row`) but are not reachable by any chart in the dashboard's current rendering path.

---

## What to ignore

- The AI chat interface (`services/chat_tools/chat_metrics.py`, `pages/Chat.jsx`) — this correctly uses the `series_key`-keyed normalized API. Only the dashboard tile/chart rendering is in scope.
- `pages/HealthCorrelation.jsx` — this was already fixed to use `category` from the API response rather than `METRIC_CATEGORIES`. Out of scope unless you find a residual issue.
- Backend code — this is a frontend audit against a fixed backend contract.
- Styling, accessibility, performance — only data completeness and lookup correctness.

---

## Deliverable

A prioritised list of gaps, each with:
1. **What's wrong** — describe the broken/missing behaviour a user would observe
2. **Root cause** — which file, which line, which mismatch
3. **Fix** — minimal code change to resolve it (diff or pseudocode is fine)

Group by severity: **Silent data loss** (user has data, chart never shows it) → **Silent lookup failure** (norm bands/scores silently missing) → **Stale duplication** (frontend re-declares something the backend owns, risks future drift).
