from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import HealthMetric
from services import logger
from services.health_utils import clean_metric_type, normalise_sex, parse_optional_int, resolve_age_bracket
from services.metric_lens import series_keys_for
from services.norms_service import (
    SEX_OPTIONS,
    _NORM_SCOPES,
    ensure_norms,
    format_norm,
)
from services.progress_hub import emit_data_changed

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

async def _query_population_norms(args: dict, user_id: str, db: AsyncSession) -> dict:
    age = parse_optional_int(args.get("age"))
    sex = normalise_sex(args.get("sex"))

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
    demographic_label = f"a {age} year old {sex}"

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

    cached, missing = await ensure_norms(series_keys, bracket, sex, demographic_label, db)
    if missing:
        logger.info("Norms cache miss — researched %d series for %s %s/%s", len(missing), bracket, sex, user_id)
        if not any(sk in cached for sk in missing):
            raise ValueError(
                f"Population norms research returned no usable rows for requested series. "
                f"requested={len(missing)}"
            )

    returned_norms = {
        sk: format_norm(cached[sk]) for sk in series_keys if sk in cached
    }

    if cached:
        await _emit_norms_ready(user_id, series_keys, bracket, sex, len(missing))

    return {
        "status": "ok",
        "age": age,
        "sex": sex,
        "age_bracket": bracket,
        "total_metrics": len(series_keys),
        "cache_hits": len(series_keys) - len(missing),
        "researched_now": len([sk for sk in missing if sk in cached]),
        "norms": returned_norms,
    }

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

NORMS_HANDLERS = {
    "query_metric_norms": _query_population_norms,
}
