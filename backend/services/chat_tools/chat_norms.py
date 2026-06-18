from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from services.llm_service import LLMTask, llm_generate, parse_llm_json
from models.health_record import HealthMetric, MetricNorm
from services import logger
from services.health_utils import clean_metric_type, resolve_age_bracket
from services.metric_lens import series_keys_for
from services.processing_hub import emit_data_changed

settings = get_settings()
_NORM_SCOPES = {"norms", "correlation", "nuggets"}

AGE_BRACKETS = ["18-30", "31-50", "51-70", "70+"]
SEX_OPTIONS = ["male", "female"]

NORMS_SCHEMAS = [
    {
        "name": "query_metric_norms",
        "cost": "high",
        "requires": "age and sex from get_user_profile or user conversation",
        "description": (
            "Look up population norms (percentile distributions) for health metrics. "
            "Returns percentile bands, optimal ranges, and sources for each metric. "
            "Age and sex determine the reference population — broad defaults are used when omitted. "
            "If metric_types is omitted, auto-discovers every metric type in the user's "
            "data. First call for a demographic may take a few seconds (AI research); subsequent "
            "calls hit the cache instantly."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "age": {
                    "type": "integer",
                    "description": "User's age in years."
                },
                "sex": {
                    "type": "string",
                    "enum": SEX_OPTIONS,
                    "description": "User's sex."
                },
                "metric_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specific metric types to look up. Omit to auto-discover every metric type in the user's data."
                }
            },
            "required": []
        }
    },
]

_NORMS_PROMPT = """You are a medical reference data compiler. Return population norms — percentile distributions — for the following series for a {age}-year-old {sex}.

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

async def _query_population_norms(args: dict, user_id: str, db: AsyncSession) -> dict:
    age = args.get("age")
    sex = args.get("sex")

    if not age or not sex:
        missing = []
        if not age:
            missing.append("age")
        if not sex:
            missing.append("sex")
        return {
            "status": "missing_demographics",
            "missing": missing,
            "message": f"Cannot look up population norms without {' and '.join(missing)}. Ask the user casually — this is a one-time ask.",
        }

    bracket = resolve_age_bracket(age)

    if args.get("metric_types"):
        seed_types = list(set(clean_metric_type(m) for m in args["metric_types"]))
    else:
        result = await db.execute(
            select(HealthMetric.metric_type).where(HealthMetric.user_id == user_id).distinct()
        )
        seed_types = sorted(set(clean_metric_type(r[0]) for r in result.all()))

    if not seed_types:
        return {"status": "no_data", "message": "No metric data found for this user. Nothing to look up."}

    series_keys: list[str] = []
    seen: set[str] = set()
    for seed in seed_types:
        for sk in series_keys_for(seed):
            if sk and sk not in seen:
                seen.add(sk)
                series_keys.append(sk)

    result = await db.execute(
        select(MetricNorm).where(
            MetricNorm.metric_type.in_(series_keys),
            MetricNorm.age_bracket == bracket,
            MetricNorm.sex == sex,
        )
    )
    all_rows = result.scalars().all()
    cached = {r.metric_type: r for r in all_rows}
    alias_index = {}
    for r in all_rows:
        if r.aliases:
            for alias in r.aliases:
                clean = clean_metric_type(alias)
                if clean and clean not in cached and clean not in alias_index:
                    alias_index[clean] = r

    missing = []
    for sk in series_keys:
        if sk not in cached:
            if sk in alias_index:
                cached[sk] = alias_index[sk]
            else:
                missing.append(sk)

    if missing:
        logger.info("Norms cache miss — researching %d series for %s %s/%s", len(missing), bracket, sex, user_id)
        researched = await _research_norms(missing, age, sex, bracket)
        matched = [sk for sk in missing if sk in researched]
        if not matched:
            sample = ", ".join(sorted(researched.keys())[:8]) if researched else "none"
            raise ValueError(
                f"Population norms research returned no usable rows for requested series. "
                f"requested={len(missing)} returned_keys={sample}"
            )
        inserted, updated = await _save_norms(missing, bracket, sex, researched, db)
        if inserted + updated == 0:
            raise ValueError(
                f"Population norms research produced rows but saved none for {bracket}/{sex}"
            )
        for sk in matched:
            data = researched[sk]
            cached[sk] = data

    returned_norms = {
        sk: _format_norm(cached[sk]) for sk in series_keys if sk in cached
    }
    if missing and not returned_norms:
        raise ValueError(f"Population norms cache is empty after research for {bracket}/{sex}")

    if cached:
        await _emit_norms_ready(user_id, series_keys, bracket, sex, len(missing) if missing else 0)

    return {
        "status": "ok",
        "age": age,
        "sex": sex,
        "age_bracket": bracket,
        "total_metrics": len(series_keys),
        "cache_hits": len(series_keys) - len(missing) if missing else len(series_keys),
        "researched_now": len([sk for sk in missing if sk in cached]) if missing else 0,
        "norms": returned_norms,
    }

async def _research_norms(metric_types: list[str], age: int, sex: str, bracket: str) -> dict:
    prompt = _NORMS_PROMPT.format(age=age, sex=sex, metric_list="\n".join(f"- {m}" for m in metric_types))

    text = await llm_generate(spec="LLM_RESEARCH", prompt=prompt, json_mode=True, task=LLMTask.NORMS_LOOKUP.value)
    if not text:
        logger.error("Norms research returned empty for %s", bracket)
        raise ValueError(f"Population norms research returned empty output for {bracket}")

    result = parse_llm_json(text)
    if not result or "_error" in result:
        detail = result.get("_parse_error") or result.get("_error", "unknown")
        context = result.get("_parse_error_context")
        if context:
            logger.error("Norms research parse failed for %s: %s context=%s", bracket, detail, context)
        else:
            logger.error("Norms research parse failed for %s: %s", bracket, detail)
        raise ValueError(f"Population norms research returned invalid JSON for {bracket}: {detail}")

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

    logger.info("Norms research — got %d/%d metrics from research model", len(clean), len(metric_types))
    if not clean:
        raise ValueError(f"Population norms research returned no valid rows for {bracket}")
    return clean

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

async def _save_norms(series_keys: list[str], bracket: str, sex: str, researched: dict, db: AsyncSession) -> tuple[int, int]:
    existing_result = await db.execute(
        select(MetricNorm).where(
            MetricNorm.metric_type.in_(series_keys),
            MetricNorm.age_bracket == bracket,
            MetricNorm.sex == sex,
        )
    )
    existing = {r.metric_type: r for r in existing_result.scalars().all()}

    inserted = 0
    updated = 0
    for sk in series_keys:
        data = researched.get(sk)
        if not data:
            continue
        row = existing.get(sk)
        if row is None:
            row = MetricNorm(metric_type=sk, age_bracket=bracket, sex=sex)
            db.add(row)
            inserted += 1
        else:
            updated += 1
        row.percentiles = data["percentiles"]
        row.optimal_range = data.get("optimal_range")
        row.unit = data.get("unit")
        row.source = data.get("source")
        row.summary = data.get("summary")
        row.direction = data.get("direction")
        row.conversions = data.get("conversions")
        row.aliases = data.get("aliases")
    if inserted or updated:
        await db.commit()
    logger.info("Norms — inserted %d, updated %d rows for %s/%s", inserted, updated, bracket, sex)
    return inserted, updated

async def _emit_norms_ready(user_id: str, metric_types: list[str], bracket: str, sex: str, researched_now: int):
    label = "researched" if researched_now else "ready"
    await emit_data_changed(user_id, _NORM_SCOPES, models={
        "MetricNorm": {
            "label": "Population norms",
            "title": f"Population norms - {label}",
            "actions": [label],
            "categories": sorted(set(metric_types)),
            "scopes": sorted(_NORM_SCOPES),
            "age_bracket": bracket,
            "sex": sex,
        },
    })

def _format_norm(norm) -> dict:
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

NORMS_HANDLERS = {
    "query_metric_norms": _query_population_norms,
}