import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
from google.genai.errors import APIError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from db.database import async_session_maker
from models.health_record import HealthMetric, MetricNorm
from services import logger
from services.health_utils import NORM_BASELINE_BRACKET, NORM_BASELINE_SEX, clean_metric_type
from services.llm_service import LLMTask, llm_generate, parse_llm_json
from services.metric_lens import SERIES_REGISTRY, series_keys_for
from services.progress_hub import ProgressTracker, broadcast_data_changed, make_thinking_callback

_NORM_SCOPES = {"norms", "correlation", "nuggets"}

SEX_OPTIONS = ["male", "female"]

BASELINE_LABEL = "the general adult population (all sexes)"

_research_locks: dict[tuple[str, str], asyncio.Lock] = {}

_SWEEP_ERRORS = (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError, SQLAlchemyError)
_sweep_failed_at: dict[str, float] = {}

_NORMS_PROMPT = """You are a medical reference data compiler. Return population norms — percentile distributions — for the following series for {demographic}.

Series to research:
{metric_list}

For each series, return a JSON object with these fields:
- "p5": the 5th percentile value (number)
- "p10": the 10th percentile value (number)
- "p25": the 25th percentile value (number)
- "p50": the median / 50th percentile value (number)
- "p75": the 75th percentile value (number)
- "p90": the 90th percentile value (number)
- "p95": the 95th percentile value (number)
- "optimal_range": clinically optimal range as a string, e.g. "30-50 ng/mL" (not just "normal" — the range associated with best outcomes)
- "unit": the standard unit for this metric, e.g. "ng/mL", "bpm", "%"
- "source": the medical guideline or authority this data comes from, e.g. "CDC 2020", "Endocrine Society 2024", "AHA 2023"
- "summary": a one-sentence plain-English summary of what this metric measures and why it matters, e.g. "Resting heart rate reflects cardiovascular fitness — lower values indicate a stronger heart that pumps more blood per beat."
- "direction": one of "higher_better", "lower_better", or "neutral" — which direction is healthier for this metric
- "aliases": array of ALL common names, abbreviations, and alternative phrasings a lab report might use for this biomarker. Include the metric_type itself, common abbreviations, full names, and alternative clinical names. Lowercase. Be thorough — this is how we match user data across different lab systems. Examples:
    * For total cholesterol: ["total_cholesterol", "cholesterol", "total cholesterol", "tc", "serum cholesterol", "chol"]
    * For hemoglobin: ["hemoglobin", "hb", "hgb", "haemoglobin", "hemoglobin concentration"]
    * For HbA1c: ["hba1c", "a1c", "hemoglobin a1c", "glycated hemoglobin", "glycohemoglobin", "hba1c_percent"]
    * For platelets: ["platelets", "platelet_count", "plt", "thrombocytes", "platelet count"]
    * For RBC: ["rbc", "rbc_count", "red_blood_cells", "erythrocytes", "red blood cell count"]
    * For WBC: ["wbc", "wbc_count", "white_blood_cells", "leukocytes", "white cell count"]
- "conversions": object mapping every COMMON alternative unit for this biomarker to a multiplier. To convert a value FROM your chosen unit TO the alternative, multiply by this number. Include EVERY measurement system in clinical use — even if the multiplier is 1.0. For metrics reported as both absolute counts AND percentages (e.g. basophils, eosinophils, lymphocytes, monocytes, neutrophils, hematocrit), include conversions for BOTH systems using population-average reference values. Examples:
    * For cholesterol with unit "mg/dL": {{"mmol/L": 0.02586, "g/L": 0.01, "mg/dL": 1.0}}
    * For hemoglobin with unit "g/dL": {{"g/L": 10.0, "mmol/L": 0.6206, "g/dL": 1.0}}
    * For creatinine with unit "mg/dL": {{"umol/L": 88.42, "mmol/L": 0.08842, "mg/dL": 1.0}}
    * For basophils with unit "%": {{"%": 1.0, "x10e9/L": 0.05}}
    * For hematocrit with unit "%": {{"%": 1.0, "ratio": 0.01}}
  Always include your own unit with multiplier 1.0. If no alternative units exist (e.g. "bpm", "steps", "score"), return {{}}.
  DO NOT fabricate conversion factors — use only medically accepted clinical values.

Use your knowledge of major medical guidelines (CDC, WHO, NIH, AHA, Endocrine Society, etc.).
Return valid JSON — an object keyed by metric_type. No markdown, no explanation."""

def _num(val) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None

def _parse_aliases(raw) -> list | None:
    if not isinstance(raw, list) or not raw:
        return None
    out = []
    for a in raw:
        if isinstance(a, str) and a.strip():
            out.append(a.strip().lower())
    return out if out else None

def _parse_conversions(raw) -> dict | None:
    if not isinstance(raw, dict) or not raw:
        return None
    out = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            continue
        try:
            f = float(v)
            if f > 0:
                out[k.strip()] = f
        except (ValueError, TypeError):
            continue
    return out if out else None

async def _research_norms(metric_types: list[str], bracket: str, sex: str, demographic_label: str, on_thinking=None) -> dict:
    prompt = _NORMS_PROMPT.format(demographic=demographic_label, metric_list="\n".join(f"- {m}" for m in metric_types))

    text = await llm_generate(spec="LLM_RESEARCH", prompt=prompt, json_mode=True, task=LLMTask.NORMS_LOOKUP.value, on_thinking=on_thinking)
    if not text:
        logger.error("Norms research returned empty for %s/%s", bracket, sex)
        raise ValueError(f"Population norms research returned empty output for {bracket}/{sex}")

    result = parse_llm_json(text)
    if not isinstance(result, dict):
        raise ValueError(f"Population norms research returned a non-object JSON payload for {bracket}/{sex}")
    if not result or "_error" in result:
        detail = result.get("_parse_error") or result.get("_error", "unknown")
        context = result.get("_parse_error_context")
        if context:
            logger.error("Norms research parse failed for %s/%s: %s context=%s", bracket, sex, detail, context)
        else:
            logger.error("Norms research parse failed for %s/%s: %s", bracket, sex, detail)
        raise ValueError(f"Population norms research returned invalid JSON for {bracket}/{sex}: {detail}")

    clean = {}
    for key, val in result.items():
        if not isinstance(val, dict):
            continue
        clean_key = clean_metric_type(key)
        try:
            p = val.get("percentiles", val)
            clean[clean_key] = {
                "metric_type": clean_key,
                "age_bracket": bracket,
                "sex": sex,
                "percentiles": {
                    "p5": _num(p.get("p5")),
                    "p10": _num(p.get("p10")),
                    "p25": _num(p.get("p25")),
                    "p50": _num(p.get("p50")),
                    "p75": _num(p.get("p75")),
                    "p90": _num(p.get("p90")),
                    "p95": _num(p.get("p95")),
                },
                "optimal_range": str(val.get("optimal_range", "")).strip() or None,
                "unit": str(val.get("unit", "")).strip() or None,
                "source": str(val.get("source", "")).strip() or None,
                "summary": str(val.get("summary", "")).strip() or None,
                "direction": str(val.get("direction", "")).strip() or None,
                "conversions": _parse_conversions(val.get("conversions")),
                "aliases": _parse_aliases(val.get("aliases")),
            }
        except (ValueError, TypeError, KeyError) as e:
            logger.warning("Norms research — skipping %s: %s", key, e)

    logger.info("Norms research — got %d/%d metrics for %s/%s", len(clean), len(metric_types), bracket, sex)
    if not clean:
        raise ValueError(f"Population norms research returned no valid rows for {bracket}/{sex}")
    return clean

_NORM_FIELDS = ("percentiles", "optimal_range", "unit", "source", "summary", "direction", "conversions", "aliases")

async def _save_norms(series_keys: list[str], bracket: str, sex: str, researched: dict, db: AsyncSession) -> tuple[int, int]:
    rows = []
    now = datetime.now(timezone.utc)
    for sk in series_keys:
        data = researched.get(sk)
        if not data:
            continue
        rows.append({
            "id": uuid.uuid4(),
            "metric_type": sk,
            "age_bracket": bracket,
            "sex": sex,
            **{field: data.get(field) for field in _NORM_FIELDS},
            "researched_at": now,
            "created_at": now,
        })
    if not rows:
        return 0, 0

    existing_result = await db.execute(
        select(MetricNorm.metric_type).where(
            MetricNorm.metric_type.in_([r["metric_type"] for r in rows]),
            MetricNorm.age_bracket == bracket,
            MetricNorm.sex == sex,
        )
    )
    existing = {r[0] for r in existing_result.all()}

    stmt = pg_insert(MetricNorm).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[MetricNorm.metric_type, MetricNorm.age_bracket, MetricNorm.sex],
        set_={
            **{field: getattr(stmt.excluded, field) for field in _NORM_FIELDS},
            "researched_at": stmt.excluded.researched_at,
        },
    )
    await db.execute(stmt)
    await db.commit()

    updated = sum(1 for r in rows if r["metric_type"] in existing)
    inserted = len(rows) - updated
    logger.info("Norms — inserted %d, updated %d rows for %s/%s", inserted, updated, bracket, sex)
    return inserted, updated

async def research_and_save_norms(series_keys: list[str], bracket: str, sex: str,
                                  demographic_label: str, db: AsyncSession,
                                  tracker: ProgressTracker | None = None) -> tuple[int, int, dict]:
    on_thinking = make_thinking_callback(tracker) if tracker else None
    researched = await _research_norms(series_keys, bracket, sex, demographic_label, on_thinking=on_thinking)
    inserted, updated = await _save_norms(series_keys, bracket, sex, researched, db)
    return inserted, updated, researched

async def load_cached_norms(series_keys: list[str], bracket: str, sex: str, db: AsyncSession) -> dict[str, MetricNorm]:
    rows = (await db.execute(
        select(MetricNorm).where(
            MetricNorm.metric_type.in_(series_keys),
            MetricNorm.age_bracket == bracket,
            MetricNorm.sex == sex,
        )
    )).scalars().all()
    cached = {r.metric_type: r for r in rows}
    alias_index: dict[str, MetricNorm] = {}
    for r in rows:
        for alias in r.aliases or []:
            clean = clean_metric_type(alias)
            if clean and clean not in cached and clean not in alias_index:
                alias_index[clean] = r
    for sk in series_keys:
        if sk not in cached and sk in alias_index:
            cached[sk] = alias_index[sk]
    return cached

async def ensure_norms(series_keys: list[str], bracket: str, sex: str, demographic_label: str,
                       db: AsyncSession, tracker: ProgressTracker | None = None) -> tuple[dict[str, Any], list[str]]:
    cached: dict[str, Any] = dict(await load_cached_norms(series_keys, bracket, sex, db))
    if all(sk in cached for sk in series_keys):
        return cached, []
    lock = _research_locks.setdefault((bracket, sex), asyncio.Lock())
    async with lock:
        cached = dict(await load_cached_norms(series_keys, bracket, sex, db))
        missing = [sk for sk in series_keys if sk not in cached]
        if missing:
            _inserted, _updated, researched = await research_and_save_norms(
                missing, bracket, sex, demographic_label, db, tracker=tracker
            )
            cached.update({sk: researched[sk] for sk in missing if sk in researched})
    return cached, missing

def format_norm(norm) -> dict:
    if isinstance(norm, MetricNorm):
        return {
            "metric_type": norm.metric_type,
            "percentiles": norm.percentiles,
            "optimal_range": norm.optimal_range,
            "unit": norm.unit,
            "source": norm.source,
            "summary": norm.summary,
            "direction": norm.direction or None,
            "conversions": norm.conversions or None,
            "aliases": norm.aliases or None,
        }
    return norm

def all_known_series(extra_metric_types: list[str] | None = None) -> list[str]:
    series: list[str] = []
    seen: set[str] = set()
    for sk in SERIES_REGISTRY.keys():
        if sk and sk not in seen:
            seen.add(sk)
            series.append(sk)
    for seed in extra_metric_types or []:
        for sk in series_keys_for(seed):
            if sk and sk not in seen:
                seen.add(sk)
                series.append(sk)
    return series

def _sweep_backoff_active(series_key: str, now: float) -> bool:
    failed_at = _sweep_failed_at.get(series_key)
    return failed_at is not None and now - failed_at < get_settings().NORMS_SWEEP_RETRY_BACKOFF_MINUTES * 60

async def run_norms_sweep(tracker: ProgressTracker | None = None) -> dict:
    settings = get_settings()
    async with async_session_maker() as db:
        result = await db.execute(select(HealthMetric.metric_type).distinct())
        user_types = sorted(set(clean_metric_type(r[0]) for r in result.all() if r[0]))
        series = all_known_series(user_types)

        existing = await db.execute(
            select(MetricNorm.metric_type).where(
                MetricNorm.age_bracket == NORM_BASELINE_BRACKET,
                MetricNorm.sex == NORM_BASELINE_SEX,
            )
        )
        have = {r[0] for r in existing.all()}
        now = time.monotonic()
        missing = [sk for sk in series if sk not in have]
        due = [sk for sk in missing if not _sweep_backoff_active(sk, now)]

        if not due:
            logger.scheduler(
                "Norms sweep — nothing due (%d series, %d missing in retry backoff)",
                len(series), len(missing),
            )
            return {"series": len(series), "missing": len(missing), "rows": 0, "failed": 0}

        batch_size = max(1, settings.NORMS_SWEEP_BATCH_SIZE)
        chunks = [due[i:i + batch_size] for i in range(0, len(due), batch_size)]
        rows = 0
        failed: list[str] = []
        last_error: Exception | None = None
        for index, chunk in enumerate(chunks):
            if tracker:
                await tracker.stage(
                    f"Researching baseline norms — batch {index + 1}/{len(chunks)} ({len(chunk)} series)",
                    percent=10 + round(index / len(chunks) * 85),
                )
            try:
                inserted, updated, researched = await research_and_save_norms(
                    chunk, NORM_BASELINE_BRACKET, NORM_BASELINE_SEX, BASELINE_LABEL, db, tracker=tracker
                )
            except _SWEEP_ERRORS as e:
                await db.rollback()
                last_error = e
                failed.extend(chunk)
                for sk in chunk:
                    _sweep_failed_at[sk] = time.monotonic()
                logger.error("Norms sweep — batch %d/%d failed (%s): %s", index + 1, len(chunks), ", ".join(chunk), e)
                continue
            rows += inserted + updated
            for sk in chunk:
                if sk in researched:
                    _sweep_failed_at.pop(sk, None)
                else:
                    failed.append(sk)
                    _sweep_failed_at[sk] = time.monotonic()

        if rows:
            await broadcast_data_changed(_NORM_SCOPES, models={
                "MetricNorm": {
                    "label": "Population norms",
                    "title": "Population norms - researched",
                    "actions": ["researched"],
                    "scopes": sorted(_NORM_SCOPES),
                },
            })

        logger.scheduler(
            "Norms sweep complete — %d series, %d baseline rows filled, %d series failed (%d batches)",
            len(series), rows, len(failed), len(chunks),
        )
        if not rows and last_error is not None:
            raise RuntimeError(f"Norms sweep — every batch failed: {last_error}") from last_error
        return {"series": len(series), "missing": len(missing), "rows": rows, "failed": len(failed)}
