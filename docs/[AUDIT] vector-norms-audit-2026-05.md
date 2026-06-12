# Vector & NORMS Systems — Audit Findings

**Audit date:** 2026-05-12
**Scope:** Anomaly detection vector pipeline, TTS/autocomplete embedding systems, population norms integration

---

## Architecture Summary

One SentenceTransformer (`all-MiniLM-L6-v2`, 384-dim) shared across four systems:

```
SentenceTransformer
    ├── InitialResearchService — semantic cache for supplement/medication/diagnosis names
    ├── VectorService — TTS audio cache (8 Annoy indices, one per voice domain)
    ├── AnomalyService — weekly MetricSnapshot embeddings, cosine distance from baseline
    └── ChatService — ChatMessage embeddings for semantic search (brute-force dot product)
```

Population norms flow through a parallel pipeline: `CANONICAL_METRICS` (Python, hand-authored) → scorecard, and `metric_norms` table (LLM-researched, PostgreSQL) → frontend spectrum/NormsIndicator. These two sources are NOT reconciled.

---

## Part 1: Vector Math Bugs

### BUG 1 — Baseline Contamination (Medium)

**File:** `backend/services/anomaly_service.py` line 210

Baseline = mean of ALL prior snapshot embeddings, including those flagged anomalous (`distance > 0.12`). Over months, anomalous weeks drag the baseline toward the anomaly pattern, making genuine anomalies harder to detect.

**Fix:** Filter baseline to non-anomalous snapshots (`distance < 0.08`), or use a rolling window of most recent K non-anomalous weeks.

### BUG 2 — Future Snapshots in Baseline (Medium)

**File:** `backend/services/anomaly_service.py` lines 198-203

Prior-snapshot query lacks `week_start < current_week` filter. During backfills (5 years of data), weeks built in chronological order can include future weeks in the baseline — non-causal, inconsistent distance scores.

**Fix:** Add `.where(MetricSnapshot.week_start < week_start)`.

### BUG 3 — similar_to Threshold Mismatch (Low)

**File:** `backend/services/anomaly_service.py` lines 216, 220

`similar_to` pattern matching only computed when `distance > 0.12`. But the API and chat tool default to `min_distance=0.08`. Weeks with distance 0.08–0.12 return from queries but have null `similar_to`.

**Fix:** Compute `similar_to` unconditionally (dot product is cheap once embedding exists).

### BUG 4 — Redundant Re-normalization (Low)

**File:** `backend/services/anomaly_service.py` lines 213, 222

`model.encode` already produces unit vectors (`normalize_embeddings=True`). Anomaly code re-normalizes. Harmless but indicates confusion about the vector contract.

### BUG 5 — Silent Data Loss for Unnarrated Metric Types (Low)

**File:** `backend/services/anomaly_service.py` lines 176-186

Metric types with no entry in `METRIC_NARRATORS` get no sentence in the summary. If NO types have narrators, the function returns None — no snapshot, no record the week was evaluated.

**Fix:** Add fallback narrator for unknown types: `"{metric_type} avg {mean:.1f}"`.

### BUG 6 — Fragile Truthiness Guard (Low)

**File:** `backend/services/anomaly_service.py` line 245

`if distance and distance > 0.12:` — relies on implicit truthiness. Works today but unclear.

### BUG 7 — Population vs Sample Std Dev (Low)

Uses `np.std(arr)` (ddof=0). For weekly readings (~7 points), sample std (ddof=1) is more appropriate.

### BUG 8 — Trend Division Near Zero (Informational)

`trend = slope / (mean + 1e-8)` — when mean is near zero, trend ratio becomes meaningless. Add guard on `abs(mean) < epsilon`.

---

## Part 2: NORMS Integration Gap

The anomaly vector system and NORMS population system are completely disconnected:

| Dimension | Anomaly System | NORMS System |
|-----------|---------------|--------------|
| Comparison | Intra-subject (you vs your past) | Inter-subject (you vs population) |
| Baseline | Mean of your own snapshot embeddings | Medical guideline percentiles |
| Output | Cosine distance (0–2) | Percentile rank + optimal range |
| Direction | None — a change is just a change | higher_better / lower_better |

The system cannot distinguish "changed for the better" from "changed for the worse."

### Integration Points

1. **Anomaly Flag Direction** — Consult NORMS `direction` when computing trend flags. HR decline with `direction: lower_better` is GOOD, not a flag.
2. **Baseline Weighting** — Weight baseline contributions by population-norm proximity. Weeks at population-optimal levels should anchor the baseline.
3. **Composite Score Enhancement** — Adjust Lifespan Score by population percentile, not just intra-subject normalization.
4. **Anomaly Context in UI** — Show population percentiles alongside anomaly distances.
5. **Unit Normalizer Hooks** — `unit_normalizer.py` has `normalise_metric_for_norms()` ready but unused.

### Cross-System Risk: Two-Source Problem

CANONICAL_METRICS (hand-authored Python) and metric_norms (LLM-researched text) provide optimal ranges from different sources with no automated reconciliation. Both drive visual elements (scorecard vs spectrum). If they disagree, user sees conflicting signals.

---

## Recommended Priority

| Priority | Item | Effort |
|----------|------|--------|
| **P0** | BUG 2 — Add `week_start < current_week` filter | 1 line |
| **P0** | BUG 1 — Exclude anomalous snapshots from baseline | ~5 lines |
| **P1** | NORMS direction → anomaly flags | ~15 lines |
| **P1** | BUG 3 — Compute similar_to unconditionally | ~3 lines |
| **P1** | BUG 5 — Fallback narrator for unknown metric types | ~10 lines |
| **P2** | NORMS percentile → composite score weighting | ~20 lines |
| **P2** | NORMS context in anomaly detail UI | ~30 lines |
| **P3** | Baseline weighting by population distance | ~30 lines |
| **P3** | Wire unit_normalizer into correlation pipeline | ~15 lines |

---

## Key Files

| File | Role |
|------|------|
| `backend/services/anomaly_service.py` | Weekly snapshot embedding + baseline distance |
| `backend/services/initial_research.py` | Shared embed model host, semantic cache |
| `backend/services/voice/vector_service.py` | Annoy indices, TTS audio cache |
| `backend/services/chat_service.py:27-56` | ChatMessage embedding |
| `backend/services/chat_tools/chat_history.py:128` | Semantic message search |
| `backend/services/chat_tools/chat_norms.py` | AI norms research tool |
| `backend/services/health_utils.py:42-233` | CANONICAL_METRICS definition |
| `backend/services/metrics_normalizer.py` | normalize_metrics_data() |
| `backend/services/scorecard.py` | compute_scorecard() |
| `backend/models/health_record.py:45-99` | MetricNorm + MetricSnapshot ORM |
| `frontend/src/design-language/NormsIndicator.jsx` | spectrumPosition() |
