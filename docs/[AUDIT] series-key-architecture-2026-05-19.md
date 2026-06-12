# Series-Key Architecture — Audit Report

**Date:** 2026-05-19
**Replaces:** `[AUDIT] unit-normalization-audit-2026-05-12.md` — every gap in that doc is addressed below.
**Scope:** the metric→norm→score pipeline, end to end.

---

## TL;DR

The codebase previously analysed metrics at a single layer — one `metric_type` per row, one scalar value per analysis. Multi-valued metrics like blood pressure were collapsed into a single number (MAP) before they reached the AI, the chart, or the scorecard.

The new model adds a second analysis layer: **series_key**. A `HealthMetric` row is now expanded by a deterministic lens into one or more series_keys, each with its own value, unit, optimal range, demographic norm, and weight in the Lifespan composite score. Single-valued metrics (most labs, HRV, BMI) map 1:1; multi-valued metrics (blood pressure, heart-rate-daily aggregates, sleep stages) expand to multiple series_keys.

The frontend now renders what the backend ships. All unit conversion and norm scaling happens server-side once, behind one SSOT.

---

## Layers

```
Layer 0 — Source parsers (Samsung / Fitbit / Health Connect / Apple / lab docs)
    write HealthMetric rows in a canonical shape:
      metric_type      = "blood_pressure"
      value            = systolic     (legacy compat — also stored separately below)
      unit             = "mmHg"
      record_metadata.parsed_value = { "systolic": 120, "diastolic": 79, "pulse": 70 }

Layer 1 — Storage (PostgreSQL)
    One HealthMetric row per measurement. metric_type groups rows.
    Unchanged by this refactor.

Layer 2 — Lens (services/metric_lens.py)
    expand_metric_row(row) → list[{series_key, value, unit}]
    Multi-valued metric_types fan out via LENSES:
      blood_pressure  → [bp_systolic, bp_diastolic, pulse]
      heart_rate_daily → [hr_resting, hr_avg, hr_min, hr_max]
      sleep_daily     → [sleep_total_minutes, sleep_deep, sleep_rem,
                         sleep_light, sleep_awake, sleep_score, sleep_efficiency]
    Single-valued metric_types pass through (metric_type IS the series_key).

Layer 3 — Analysis (scoring, norms, AI, charts)
    All operate on series_keys. SERIES_REGISTRY supplies the editorial
    weight, canonical unit, fallback optimal, direction, label, category.
```

The lens is **source-agnostic**. Apple Health, Fitbit, and Samsung Health all hand the lens the same shape; the only contract is that `parsed_value` uses canonical key names (`systolic`, `diastolic`, `resting`, `avg`, `deep_minutes`, etc.). Parser teams conform to that contract — no parser-specific branches in the lens.

---

## SSOT inventory — who owns what

| Concept | Owner | What it holds |
|---|---|---|
| Multi-value row → series_keys mapping | `services/metric_lens.py:LENSES` | One pure function per multi-valued metric_type |
| Per-series editorial config | `services/metric_lens.py:SERIES_REGISTRY` | `category`, `label`, `unit`, `optimal`, `direction`, `weight`, `clinical_bounds`, `embed` |
| `metric_type → primary series_key` | `services/metric_lens.py:_PRIMARY_SERIES` | Dashboard tile selection, legacy fallback aliasing |
| `metric_type → all derived series_keys` | `services/metric_lens.py:series_keys_for` | Used by `/health/norms` and `_query_population_norms` to expand user-supplied metric_types into the keys to actually research |
| `optimal_range` string → numbers | `services/metric_lens.py:parse_optimal_range` | One implementation, called by backend scoring and norm display scaling |
| Time-series scoring | `services/metrics_normalizer.py:normalize_metrics_data` | Operates on series_keys; consumes optional demographic norms |
| Lifespan composite scoring | `services/dashboard_cpu.py:vitals_score_from_rows` → `normalize_metrics_data` | Passes user's demographic norms in |
| Norm fetching for the user | `services/health_utils.py:fetch_user_norms_by_series` | Returns `{series_key: norm}` pre-scaled into each series's canonical display unit |
| Norm research + cache | `services/chat_tools/chat_norms.py` | Researches series_keys, upserts by series_key into `metric_norms` |
| Unit conversion math | `services/unit_normalizer.py` | `convert_unit`, `convert_unit_with_conversions`, `scale_norm_to_metric`, `scale_norm_for_display` |

Frontend mirrors the same vocabulary through the API — it never recomputes any of the above.

---

## End-to-end data flow

### Read path for the dashboard

```
1. GET /health/metrics
     → raw HealthMetric rows for the user (unchanged shape)

2. GET /health/norms
     → fetch_user_norms_by_series(db, user_id)
         a. Reads age + sex from user data
         b. Selects every MetricNorm row for that demographic
         c. Aliases each row under its primary series_key when needed
            (so an old `blood_pressure` row surfaces as `bp_systolic`)
         d. Pre-scales percentiles into each series's canonical unit
            via scale_norm_for_display, attaching optimal_lo / optimal_hi
            as numeric fields in the display unit
     → returns { series_key → norm } where every numeric value is in the
       unit the frontend will render

3. Frontend renders:
     - getDisplayValue(metric) — picks the right value from parsed_value
     - getComparableNorm(metric_type, display, norms) — direct lookup
     - spectrumPosition(value, norm) — uses pre-computed optimal_lo/hi
     - NormChartOverlay — draws bands/lines using norm.percentiles and
       norm.optimal_lo/hi directly. No conversion math.
```

### AI tool path (`get_metric_data`)

```
1. AI calls get_metric_data(metric_types=["blood_pressure"])
2. Backend filters HealthMetric rows by metric_type
3. Backend fetches demographic norms via fetch_user_norms_by_series
4. normalize_metrics_data(rows, norms=norms):
     - expand_metric_row(row) on every row
     - Groups time-series by series_key
     - For each series, resolves (optimal, direction, clinical_bounds) —
       demographic norm wins, SERIES_REGISTRY is fallback
     - Computes raw_avg/min/max + normalized + score per data point
     - Builds composite from weighted series_keys
5. Returns { metrics: { bp_systolic: {...}, bp_diastolic: {...}, pulse: {...} }, composite: [...] }
6. AI sees both BP numbers and cites them independently
```

### Scorecard path

```
compute_scorecard(user_id, db)
  → _vitals_score(user_id, db)
      → fetch_user_norms_by_series(db, user_id)
      → run_cpu_bound(vitals_score_from_rows, rows, norms)
          → normalize_metrics_data(rows, norms=norms)
          → composite = weighted sum of series_key scores against
            demographic optimal (or SERIES_REGISTRY fallback)
```

The Lifespan Score for a 70-year-old male judges BP against the cached
70-year-old systolic norm — not against the hardcoded 90-120 range.

---

## Norm cache (`metric_norms` table)

- **Key column:** `metric_type` (column name retained for compat; semantically holds a **series_key**)
- **Write path:** `_save_norms` upserts by `(metric_type, age_bracket, sex)` — fixes the audit's "no update" bug. Re-running research overwrites stale rows
- **Read path:**
  - `_query_population_norms` (AI tool) — receives metric_types from the user/AI, expands via `series_keys_for`, researches missing series_keys, caches
  - `fetch_user_norms_by_series` (scoring / `/health/norms`) — selects every row for the demographic, aliases old `metric_type` rows to their primary `series_key`, pre-scales for display
- **DeepSeek prompt** (`_NORMS_PROMPT`): receives the series_key list directly. No example lectures — the keys are self-documenting

### Legacy compatibility (transient)

Existing rows are keyed by old `metric_type` names (e.g. `blood_pressure`). They surface under their primary series_key (e.g. `bp_systolic`) via the alias step in `fetch_user_norms_by_series`. New research writes one row per series_key (so future BP research produces both `bp_systolic` and `bp_diastolic` rows). Old rows are inert once new ones exist — fine to leave or wipe.

---

## Source-agnostic invariant

The lens has **no source branches**. It does not check whether a row came from Samsung, Apple, or Fitbit. The only contract is:

> Each source parser writes `record_metadata.parsed_value` using canonical key names. Blood pressure rows have `systolic` / `diastolic` / `pulse`. Heart-rate-daily rows have `resting` / `avg` / `min` / `max`. Sleep rows have `deep_minutes` / `light_minutes` / `rem_minutes` / `awake_minutes` / `score` / `efficiency`.

If a future parser hands the lens an unknown shape, the row falls through to single-series (1:1 metric_type → series_key). Nothing breaks — the data just doesn't expand. The fix is to teach that parser the canonical key names, not to add a parser-specific branch to the lens.

---

## Where math lives

| Operation | Where it lives now |
|---|---|
| Unit string normalisation | `services/unit_normalizer.py:normalise_unit_string` |
| SI prefix conversion (mg ↔ g, etc.) | `services/unit_normalizer.py:convert_unit` |
| Time-unit conversion (minutes ↔ hours) | `services/unit_normalizer.py:convert_unit` |
| Temperature string normalisation (°C / celsius) | `services/unit_normalizer.py:normalise_unit_string` |
| Cross-dimension conversion (mmol/L ↔ mg/dL) | `services/unit_normalizer.py:convert_unit_with_conversions` via the `conversions` map populated by DeepSeek |
| Norm → display unit scaling | `services/unit_normalizer.py:scale_norm_to_metric` and `scale_norm_for_display` |
| Optimal range parsing | `services/metric_lens.py:parse_optimal_range` |
| Spectrum position (0–100 dot location) | Frontend, but reads pre-scaled `optimal_lo` / `optimal_hi` — no conversion |
| Per-point health score (0–100) | `services/metrics_normalizer.py:_score_optimal` |
| Composite Lifespan Score | `services/metrics_normalizer.py:normalize_metrics_data` |

**Nothing on the frontend converts units.** `frontend/src/utils/unitConvert.js` was deleted in this refactor.

---

## What got deleted or consolidated

| Item | Status |
|---|---|
| `frontend/src/utils/unitConvert.js` | **Deleted** — no consumers |
| `frontend/src/utils/metrics.js:isNormComparable` conversion test | Reduced to `hasUsableNormValues(norm)` |
| `NormsIndicator.spectrumPosition` 7-arg signature with conversion args | Reduced to `(value, norm)` |
| `NormChartOverlay.normScale` and unit scaling inside band/line renderers | Removed — uses raw values |
| `MetricTile._normScale` / chart-level conversion | Removed — multi-line charts use `renderSeriesNormLines(series, norms)` per-line |
| `_compute_map` (MAP from systolic+diastolic) | Removed — MAP is no longer a scoring primitive |
| `CANONICAL_METRICS.keys` lookup for scalar extraction | Replaced by `expand_metric_row` (lens) |
| `_save_norms` "if exists: continue" silent drop | Replaced with proper upsert (insert OR update) |
| Old example-laden `_NORMS_PROMPT` | Reduced — the series_key list is self-documenting; no example lectures |

---

## Verification

| Claim | How to confirm |
|---|---|
| AI sees both BP numbers | Chat "how's my blood pressure?" → response cites both systolic and diastolic |
| Health Correlation page splits multi-line metrics | Page shows toggles for `bp_systolic`, `bp_diastolic`, `pulse` independently |
| Multi-line charts render per-series norm references | Expand BP tile — each line has its own coloured optimal reference lines |
| Lifespan score uses demographic norms | Set a different age via memory/profile — composite recomputes against the new bracket's norm |
| Frontend has zero conversion math | `git grep -E 'convertUnit|scaleNorm|normaliseUnit' frontend/` returns nothing |
| `_save_norms` is upsert | Trigger norms research twice; check logs for "updated N rows" |
| Backend ships pre-scaled norms | `GET /health/norms` response — `norm.unit` matches the series's canonical unit; `optimal_lo` / `optimal_hi` are numbers |
| Backend imports clean | `cd backend && python -c "import main"` (silent success) |
| Frontend builds clean | `cd frontend && npm run lint && npm run build` |

---

## Long-term wins this unlocks

1. **Cacheable norm payloads.** `(series_key, age_bracket, sex, display_unit)` is a stable cache key that's identical across users with the same demographic. Worth caching in Redis with long TTL.
2. **Vectorisation across users.** The anomaly engine currently embeds weekly metric_type summaries. With series_keys, the embedding granularity matches the actual analytical dimensions — patterns like "high systolic but normal diastolic" become detectable.
3. **New source onboarding.** When the Apple Health parser ships, it writes the same `parsed_value` shape Samsung writes. Everything downstream — lens, scoring, norms, AI tool, charts — already supports it. Zero new code in the analysis layers.
4. **Demographic-specific composite scoring.** A 25-year-old and a 70-year-old now get different "you're in the optimal range" verdicts for the same BP reading — because the norm cache supplies age-bracketed optimal ranges and the composite uses them.
5. **AI explainability.** When the AI says "your systolic is trending up but diastolic is stable," it's reading two independent time-series instead of confabulating from a single MAP.

---

## Open follow-ups (not required for this milestone)

- `_PRIMARY_SERIES` table in `metric_lens.py` is a duplication of intent with the LENSES table. Could be derived from `LENSES` rather than maintained separately. Trivial cleanup.
- The `MULTI_LINE_CONFIG` in `frontend/src/utils/metrics.js` is hardcoded. The backend could ship this mapping per metric_type and the frontend would consume it generically — full SSOT.
- Re-research existing norms once to populate `bp_diastolic` rows (so the diastolic optimal line shows up on charts). Either trigger via the AI ("look up my population norms") or wait for the next Population Norms insight run.

---

## Anomaly engine — SSOT embedding filter (resolved 2026-05-19)

The anomaly engine builds a weekly text embedding from a narrative summary of the user's metrics. Previously this included every series, making the vector noisy with derivatives and static signals.

### `embed` flag in `SERIES_REGISTRY`

Each `SERIES_REGISTRY` entry now carries an `embed: bool` field. The anomaly engine reads this via `get_series_embed(series_key)` — no hardcoded lists.

**`embed=True`** — genuine health-state signals that shift week-over-week and carry clinical meaning:
`hr_resting`, `hrv`, `resting_heart_rate`, `bp_systolic`, `bp_diastolic`, `pulse`,
`sleep_total_minutes`, `sleep_deep`, `sleep_rem`, `sleep_score`, `sleep_efficiency`,
`stress_avg`, `steps`, `active_minutes`, `movement_active_minutes`,
`weight`, `bmi`, `body_fat_percentage`, `skeletal_muscle_mass`, `visceral_fat`,
`oxygen_saturation`, `respiratory_rate`, `skin_temperature`,
`vo2_max`, `recovery_hr`, `vitality_score`

**`embed=False`** — derivatives, noise, or static values that dilute the signal:
`hr_avg`, `hr_min`, `hr_max` (derivatives of resting HR),
`sleep_light`, `sleep_awake` (residuals of sleep_total),
`stress_max` (noisier than avg),
`distance_m`, `active_calories`, `exercise_calories`, `exercise_duration`, `floors_daily` (derivatives of steps/active_minutes),
`calories_total`, `calories_active`, `calories_rest` (diet-dependent noise),
`body_water`, `bmr` (semi-static or hydration-sensitive),
`height` (static demographic — never changes),
`movement_intensity` (derivative)

### How to add a new wearable series

1. Add one entry to `SERIES_REGISTRY` with `embed: True` or `False`
2. Add the expansion function to `LENSES` in `metric_lens.py`
3. Teach the source parser to write the canonical `parsed_value` key names

Everything downstream — scoring, norms, AI tool, charts, anomaly embedding — picks it up automatically. No changes needed in any consumer.
