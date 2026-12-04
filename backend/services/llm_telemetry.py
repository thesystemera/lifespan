import time
from contextvars import ContextVar, Token
from typing import Any
from services import logger

PRICING: dict[str, tuple[float, float, float]] = {
    "gemini-2.5-flash":        (0.30, 2.50, 0.03),
    "gemini-2.5-flash-lite":   (0.10, 0.40, 0.01),
    "gemini-3.5-flash":        (1.50, 9.00, 0.15),
    "deepseek-v4-pro":         (0.435, 0.87, 0.0036),
    "deepseek-v4-flash":       (0.14, 0.28, 0.0028),
}

_USAGE: dict[tuple[str, str, str], dict[str, Any]] = {}
_USAGE_BY_USER: dict[tuple[str, str, str, str], dict[str, Any]] = {}
_FALLBACKS: dict[str, int] = {}
_STARTED_AT = time.time()
_usage_user_id: ContextVar[str | None] = ContextVar("llm_usage_user_id", default=None)

def set_usage_user(user_id: str | None) -> Token:
    return _usage_user_id.set(str(user_id) if user_id else None)

def reset_usage_user(token: Token) -> None:
    _usage_user_id.reset(token)


def _empty_row() -> dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "ms_total": 0.0,
        "errors": 0,
        "est_usd": 0.0,
    }

def _estimate_usd(model: str, prompt: int, output: int, cached: int) -> float:
    p_in, p_out, p_cached = PRICING.get(model, (0.0, 0.0, 0.0))
    billable_in = max(prompt - cached, 0)
    return (billable_in * p_in + cached * p_cached + output * p_out) / 1_000_000

def _accumulate(row: dict, prompt: int, output: int, cached: int, reasoning: int, ms: float, error: bool, call_usd: float):
    row["calls"] += 1
    row["prompt_tokens"] += prompt
    row["output_tokens"] += output
    row["cached_tokens"] += cached
    row["reasoning_tokens"] += reasoning
    row["ms_total"] += ms
    if error:
        row["errors"] += 1
    row["est_usd"] += call_usd

def record_usage(
    *,
    task: str,
    provider: str,
    model: str,
    user_id: str | None = None,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
    ms: float = 0.0,
    error: bool = False,
) -> None:
    user_id = user_id or _usage_user_id.get()
    call_usd = _estimate_usd(model, prompt_tokens, output_tokens, cached_tokens)
    global_row = _USAGE.setdefault((provider, model, task), _empty_row())
    _accumulate(global_row, prompt_tokens, output_tokens, cached_tokens, reasoning_tokens, ms, error, call_usd)
    if user_id:
        user_row = _USAGE_BY_USER.setdefault((user_id, provider, model, task), _empty_row())
        _accumulate(user_row, prompt_tokens, output_tokens, cached_tokens, reasoning_tokens, ms, error, call_usd)

def record_gemini_usage(task: str, model: str, usage_metadata: Any, ms: float, error: bool = False, user_id: str | None = None) -> None:
    um = usage_metadata
    prompt = int(getattr(um, "prompt_token_count", 0) or 0) if um else 0
    output = int(getattr(um, "candidates_token_count", 0) or 0) if um else 0
    cached = int(getattr(um, "cached_content_token_count", 0) or 0) if um else 0
    thoughts = int(getattr(um, "thoughts_token_count", 0) or 0) if um else 0
    record_usage(
        task=task, provider="gemini", model=model, user_id=user_id,
        prompt_tokens=prompt, output_tokens=output + thoughts,
        cached_tokens=cached, reasoning_tokens=thoughts,
        ms=ms, error=error,
    )

def record_deepseek_usage(task: str, model: str, usage: dict | None, ms: float, error: bool = False, user_id: str | None = None) -> None:
    u = usage or {}
    prompt = int(u.get("prompt_tokens", 0) or 0)
    output = int(u.get("completion_tokens", 0) or 0)
    cached = int(u.get("prompt_cache_hit_tokens", 0) or 0)
    reasoning = int(u.get("reasoning_tokens", 0) or 0)
    record_usage(
        task=task, provider="deepseek", model=model, user_id=user_id,
        prompt_tokens=prompt, output_tokens=output,
        cached_tokens=cached, reasoning_tokens=reasoning,
        ms=ms, error=error,
    )

def record_fallback(task: str, from_provider: str, to_provider: str) -> None:
    key = f"{task}:{from_provider}->{to_provider}"
    _FALLBACKS[key] = _FALLBACKS.get(key, 0) + 1
    logger.llm("FALLBACK task=%s %s -> %s (count=%d)", task, from_provider, to_provider, _FALLBACKS[key])

def record_error(task: str, provider: str, model: str, ms: float, user_id: str | None = None) -> None:
    record_usage(task=task, provider=provider, model=model, user_id=user_id, ms=ms, error=True)

def _row_dict(key_parts: dict, row: dict) -> dict:
    return {
        **key_parts,
        "calls": row["calls"],
        "prompt_tokens": row["prompt_tokens"],
        "output_tokens": row["output_tokens"],
        "cached_tokens": row["cached_tokens"],
        "reasoning_tokens": row["reasoning_tokens"],
        "errors": row["errors"],
        "ms_total": row["ms_total"],
        "ms_avg": (row["ms_total"] / row["calls"]) if row["calls"] else 0.0,
        "est_usd": row["est_usd"],
    }

def get_snapshot() -> dict[str, Any]:
    rows = []
    total_usd = 0.0
    for (provider, model, task), row in _USAGE.items():
        rows.append(_row_dict({"task": task, "provider": provider, "model": model}, row))
        total_usd += row["est_usd"]
    rows.sort(key=lambda r: r["est_usd"], reverse=True)
    return {
        "started_at": _STARTED_AT,
        "uptime_seconds": time.time() - _STARTED_AT,
        "total_est_usd": total_usd,
        "fallbacks": dict(_FALLBACKS),
        "rows": rows,
    }

def get_user_snapshot(user_id: str | None = None) -> dict[str, Any]:
    rows = []
    total_usd = 0.0
    for (uid, provider, model, task), row in _USAGE_BY_USER.items():
        if user_id and uid != user_id:
            continue
        rows.append(_row_dict({"user_id": uid, "task": task, "provider": provider, "model": model}, row))
        total_usd += row["est_usd"]
    rows.sort(key=lambda r: r["est_usd"], reverse=True)
    return {
        "started_at": _STARTED_AT,
        "uptime_seconds": time.time() - _STARTED_AT,
        "total_est_usd": total_usd,
        "filter_user_id": user_id,
        "rows": rows,
    }

def reset() -> None:
    _USAGE.clear()
    _USAGE_BY_USER.clear()
    _FALLBACKS.clear()