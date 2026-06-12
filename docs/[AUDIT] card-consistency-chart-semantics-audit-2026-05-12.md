# Card Consistency & Chart Semantics Audit - 2026-05-12

## Scope

This handover is for the next pass on metric cards, chart norm overlays, and body/BP card consistency. It follows the Samsung-vs-norms audit and the first implementation of `NormChartOverlay`.

The immediate user-visible problem: norm data is present, but charts can still feel confusing because the norm is attached to a whole `metric_type` while several charts plot multiple semantic series inside that metric.

## TLDR

The current chart norm overlay is technically drawing, but it is still too coarse. It answers:

> "What is the normal range for this metric_type?"

It needs to answer:

> "What is the normal range for this plotted series?"

Blood pressure is the clearest example. The chart plots systolic and diastolic, but the norm cache has one `blood_pressure` row that is explicitly systolic. Applying that same overlay to the whole chart makes it look like the systolic range also applies to the diastolic line.

## Database Findings

### Blood Pressure

Live DB query, 2026-05-12:

`health_metrics`:

| metric_type | unit | shape |
|---|---|---|
| `blood_pressure` | `mmHg` | `value` is systolic; `record_metadata.parsed_value` contains `systolic`, `diastolic`, `pulse` |

Sample parsed value:

```json
{
  "systolic": 120.0,
  "diastolic": 79.0,
  "pulse": 76.0
}
```

`metric_norms`:

| metric_type | unit | optimal_range | direction | percentiles |
|---|---|---|---|---|
| `blood_pressure` | `mmHg` | `90-120 mmHg systolic` | `lower_better` | p5 90, p50 110, p95 135 |

Problem: the row is systolic-only, but its aliases include `"diastolic blood pressure"`. There is no separate diastolic row. The chart must not apply the systolic range to the diastolic line.

### Body Composition

Live Samsung rows:

| metric_type | user unit | rows | notes |
|---|---:|---:|---|
| `weight` | `kg` | 10 | compatible |
| `bmi` | `kg/m²` | 10 | compatible |
| `body_fat_percentage` | `%` | 3 | compatible |
| `skeletal_muscle_mass` | `kg` | 1 | compatible with current norm row |
| `body_water` | `L` | 3 | not compatible with `%` norm without conversion |
| `bmr` | `kcal` | 3 | compatible enough with `kcal/day` after `/day` normalization |
| `height` | `cm` | 4 | mostly reference context, not a score card |

Norm cache rows:

| metric_type | norm unit | optimal_range | issue |
|---|---|---|---|
| `bmi` | `kg/m²` | `18.5-24.9 kg/m²` | should drive BMI state |
| `body_fat_percentage` | `%` | `10-20%` | should drive body fat state |
| `skeletal_muscle_mass` | `kg` | `33-42 kg` | can be shown, but one row only |
| `body_water` | `%` | `50-65%` | incompatible with Samsung litres |
| `bmr` | `kcal/day` | `1500-2000 kcal/day` | unit normalization can handle |
| `weight` | `kg` | `65-85 kg` | user-specific utility is questionable without height/body composition context |

Problem: `BodyCompositionTile` is visually and semantically weak. It currently uses simple chips and a composition bar, with BMI color hard-coded in the component. It does not use the same norm display language as the metric cards.

## Current Code State

### Norm Overlay

`frontend/src/design-language/NormChartOverlay.jsx` now centralizes:

- optimal range parsing
- unit scaling through `scaleNormToMetric`
- chart domain expansion
- population IQR band
- median line
- optimal band/lines
- legend text

But the chart layer still passes one `norm` per metric tile. That is wrong for multi-series charts.

### Metric Display

`frontend/src/utils/metrics.js` has display specs for parsed-value metrics:

- `sleep_daily` -> duration minutes
- `sleep` -> score, norm hidden
- `steps_daily` -> steps
- `activity_summary` -> active minutes
- `blood_pressure` -> systolic
- `body_water` -> norm hidden
- `bmr` -> kcal

This fixed obvious unit lies, but it does not solve sub-series norms.

### Backend Scalar Extraction

`backend/services/health_utils.py` now has `extract_scalar_unit_from_row()` and implied units for parsed Samsung values. This helps anomaly/norm context avoid treating parsed values as `mixed`.

## Core Design Decision Needed

Introduce a shared "metric lens" contract.

A metric lens maps one stored `HealthMetric` row into one or more comparable display/analysis series:

```text
blood_pressure row
  -> systolic_blood_pressure: value parsed_value.systolic, unit mmHg
  -> diastolic_blood_pressure: value parsed_value.diastolic, unit mmHg
  -> pulse: value parsed_value.pulse, unit bpm, no BP norm

body composition row set
  -> weight_kg
  -> bmi
  -> body_fat_percentage
  -> skeletal_muscle_mass_kg
  -> body_water_litres
  -> bmr_kcal_day
```

The lens should be source-agnostic. It must not branch on Samsung specifically. It should look at `metric_type`, `value`, `unit`, and `record_metadata.parsed_value`.

Recommended homes:

- Backend: `services/health_utils.py`, because it already owns metric scalar extraction and canonical metric metadata.
- Frontend: `frontend/src/utils/metrics.js`, until a clean `metricLenses.js` extraction is warranted.

## Recommended Norm Cache Shape

Pre-RC, no backward compatibility needed. Prefer explicit canonical metric rows:

| Norm row | Meaning |
|---|---|
| `blood_pressure_systolic` | systolic percentile/optimal |
| `blood_pressure_diastolic` | diastolic percentile/optimal |
| `blood_pressure_map` | optional, calculated MAP if needed for scorecard |

Do not keep a single `blood_pressure` norm row that aliases both systolic and diastolic. It is too ambiguous for charting.

The chart can still display the tile as "Blood Pressure", but each plotted series should ask for its own norm.

## Chart Semantics

### Series-Aware Overlays

`NormChartOverlay` should accept either:

```jsx
<NormChartOverlay overlays={[
  { seriesKey: 'systolic', norm: norms.blood_pressure_systolic, color: '#ef4444' },
  { seriesKey: 'diastolic', norm: norms.blood_pressure_diastolic, color: '#3b82f6' },
]} />
```

or charts should call:

```jsx
renderNormBands(norms.blood_pressure_systolic, 'mmHg', domain, x1, x2, { label: 'Systolic optimal' })
renderNormBands(norms.blood_pressure_diastolic, 'mmHg', domain, x1, x2, { label: 'Diastolic optimal' })
```

Do not render a metric-level norm on a multi-series chart unless every series uses the same semantic scale.

### Labeling

Legends should name the series:

- "Systolic optimal 90-120"
- "Systolic median 110"
- "Diastolic optimal 60-80"
- "Diastolic median 70"

Avoid generic "Optimal" and "Median" on charts with more than one line.

### All-Time X Axis

All-time charts currently show month/day labels without years, which becomes nonsense across multiple years. `fmtChartDate` needs range-aware formatting:

- <= 90 days: `12 Apr`
- <= 1 year: `Apr`
- all-time/multi-year: `Apr 2024` or just `2024` depending density

### Visual Language

Norm ranges should be quieter than data, but clearly visible:

- data lines/bars stay highest contrast
- optimal band has a visible fill and boundary
- population IQR is secondary
- labels should sit in the legend first; right-edge labels only if they do not collide

## Card Consistency Audit

### Current Issues

| Area | Problem |
|---|---|
| `MetricTile` | Too many render paths, chart variants, norm logic, rich panels, and controls in one file |
| `BodyCompositionTile` | Visually thin compared to other expanded metric cards |
| BMI | Uses hard-coded color bands instead of norm cache/spectrum language |
| Body water | Stored in litres but norm cache is percent, so indicators must stay hidden unless converted |
| Lab panels | Have norm mini indicators but no expanded chart language |
| BP | Multi-series chart but single metric-level norm |
| Steps | Norms and old goal line can overlap conceptually; use one hierarchy |

### Target Card Pattern

Every metric card should have the same conceptual regions:

1. Header: name, trend/score badge
2. Hero: primary value and important secondary values
3. Norm context: compact summary with optimal/median/source
4. Chart: data plus series-aware norm overlays
5. Detail strip: averages or sub-values
6. Controls: date range and smoothing

`BodyCompositionTile` should become a first-class card following that pattern, not a special-case mini widget.

## Body Card Direction

Recommended full body card:

- Hero: weight, BMI, body fat
- Visual: body composition bar, but label it as "estimated composition"
- Norm context cards:
  - BMI with optimal band
  - body fat % with optimal band
  - skeletal muscle mass with current kg norm
  - BMR with daily kcal norm
- Suppress body water norm until litres can be converted to percent using latest weight.
- Height should be a context row, not a scored/colored metric.

For compact view:

- show weight as headline
- show BMI status and body fat status as chips
- do not show every body metric as separate standalone tiles when the body composite is present

## Priority

| Priority | Item | Why |
|---|---|---|
| P0 | Split BP norms into systolic and diastolic rows | Current chart applies a systolic norm to both lines |
| P0 | Make norm overlays series-aware | Required for BP and any multi-line chart |
| P1 | Create shared metric lens helpers | Keeps frontend/backend scalar/unit semantics aligned |
| P1 | Redesign `BodyCompositionTile` into a real metric card | Current BMI/body presentation is not credible |
| P1 | Range-aware x-axis formatter | All-time charts are unreadable without years |
| P2 | Extract chart shell from `MetricTile` | Reduces duplicate chart boilerplate |
| P2 | Create card-region layout primitive | Makes hero/norm/chart/detail/control layout consistent |
| P3 | Revisit norm cache quality for body metrics | Weight/body water norms need more careful semantics |

## Acceptance Criteria

- Blood pressure chart shows systolic and diastolic norm context separately, or only shows the norm for the series it truly describes.
- No chart applies a norm to unrelated series.
- All expanded metric cards have readable legends and consistent chart axes.
- Body composition no longer feels like a placeholder card.
- BMI/body fat use the same norm language as other metrics.
- Unsafe norm comparisons remain hidden.
- `frontend npm run lint` passes with warnings reported.
- `frontend npm run build` or clean `dist-check` build passes.
- `backend .venv python -B -c "import main"` passes.
