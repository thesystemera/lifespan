import asyncio
import hashlib
import json
import time
from contextvars import ContextVar
from enum import Enum
from typing import Any, Callable

import httpx
from google import genai
from google.genai import types
from google.genai.errors import APIError
from google.genai.types import HttpOptions

from core.config import get_settings
from core.background import spawn
from services import logger
from services.llm_usage import (
    record_deepseek_usage,
    record_error,
    record_fallback,
    record_gemini_usage,
    record_usage,
)

settings = get_settings()

_semaphore = None
_circuit_state: dict[str, dict[str, Any]] = {}
_llm_activity_callback: ContextVar[Callable[[dict], Any] | None] = ContextVar("llm_activity_callback", default=None)
_LLM_DOMAIN_FIELDS = (
    "LLM_EXTRACTION",
    "LLM_RESEARCH",
    "LLM_AUTOCOMPLETE",
    "LLM_CONTEXT",
    "LLM_ANALYSIS",
    "LLM_VOICE",
    "LLM_CHAT",
    "LLM_CHAT_LOW",
    "LLM_CHAT_HIGH",
)


class LLMTask(str, Enum):
    CHAT_TOOL_LOOP = "chat.tool_loop"
    CHAT_CACHE_CREATE = "chat.cache_create"

    VOICE_BRAIN_INTERJECT = "voice.brain.interject"
    VOICE_BRAIN_IMPULSE = "voice.brain.impulse"
    VOICE_BRAIN_INTERRUPT = "voice.brain.interrupt"
    VOICE_BRAIN_PARALANGUAGE = "voice.brain.paralanguage"
    VOICE_BRAIN_PRELUDE = "voice.brain.prelude"
    VOICE_BRAIN_BREATH = "voice.brain.breath"
    VOICE_BRAIN_INTERLUDE = "voice.brain.interlude"
    VOICE_CACHE_CREATE = "voice.cache_create"

    DOC_EXTRACT_TEXT = "doc.extract.text"
    DOC_EXTRACT_MULTIMODAL = "doc.extract.multimodal"
    DOC_EXTRACT_TOOL_LOOP = "doc.extract.tool_loop"
    DOC_SYNC_EXTRACT = "doc.sync.extract"

    RESEARCH_SUPPLEMENT = "research.supplement"
    RESEARCH_MEDICATION = "research.medication"
    RESEARCH_DIAGNOSIS = "research.diagnosis"
    RESEARCH_INITIAL_SEED = "research.initial_seed"

    INSIGHTS_GENERATE = "insights.generate"
    REPORTS_GENERATE = "reports.generate"

    CONTEXT_BRAIN = "context.brain"
    NORMS_LOOKUP = "norms.lookup"
    AUTOCOMPLETE = "autocomplete.suggest"

    META_EDITOR = "tool.meta_editor"
    SEED_PARALANGUAGE = "script.seed_paralanguage"

    UNKNOWN = "unknown"


class LLMCircuitOpen(RuntimeError):
    pass


# ═══════════════════════════════════════════════════════════════════
# Domain resolver
# ═══════════════════════════════════════════════════════════════════

def resolve_llm(spec: str) -> list[tuple[str, str]]:
    """Resolve a domain field name ("LLM_EXTRACTION") into ordered (provider, model) candidates."""
    value = getattr(get_settings(), spec)
    return [
        (entry.split(":")[0].strip(), entry.split(":")[1].strip())
        for entry in value.split(",")
        if ":" in entry
    ]


def llm_domain_name(spec: str) -> str:
    return spec if spec in _LLM_DOMAIN_FIELDS else "LLM_UNKNOWN"


def llm_domain_label(spec: str) -> str:
    domain = llm_domain_name(spec)
    labels = get_settings().LLM_DOMAIN_LABELS
    return labels.get(domain, domain.removeprefix("LLM_").replace("_", " ").title() + " model")


def set_llm_activity_callback(callback: Callable[[dict], Any] | None):
    return _llm_activity_callback.set(callback)


def reset_llm_activity_callback(token) -> None:
    _llm_activity_callback.reset(token)


def _activity_enabled_for(spec: str) -> bool:
    domain = llm_domain_name(spec)
    return domain in set(get_settings().LLM_ACTIVITY_DOMAINS)


def _thinking_enabled_for(spec: str) -> bool:
    domain = llm_domain_name(spec)
    return domain in set(get_settings().LLM_THINKING_DOMAINS)


def _thinking_budget_for(spec: str) -> int:
    settings_obj = get_settings()
    domain = llm_domain_name(spec)
    return int(getattr(settings_obj, f"{domain}_THINKING_BUDGET", settings_obj.GEMINI_THINKING_BUDGET))


async def _maybe_await(value):
    if asyncio.iscoroutine(value):
        await value


async def _emit_llm_activity(callback: Callable[[dict], Any] | None, event: dict) -> None:
    if not callback:
        return
    await _maybe_await(callback(event))


def _activity_payload(event_type: str, *, spec: str, task: str, **extra) -> dict:
    domain = llm_domain_name(spec)
    return {
        "type": event_type,
        "task": task,
        "domain": domain,
        "label": llm_domain_label(spec),
        **extra,
    }


def pick_llm(spec: str, task: str = "") -> tuple[str, str]:
    """Return first non-circuit-open (provider, model) from spec, else primary."""
    candidates = resolve_llm(spec)
    for provider, model in candidates:
        key = _circuit_key(task, model=model, provider=provider)
        state = _circuit_state.get(key)
        if state and state.get("opened_until", 0) > time.time():
            logger.llm("pick_llm: %s:%s circuit open for task=%s — trying next", provider, model, task)
            continue
        return provider, model
    return candidates[0] if candidates else ("gemini", "")


def _domain_config(spec: str) -> tuple[float, int]:
    """Return (temperature, max_tokens) owned by this domain field name."""
    s = get_settings()
    return (
        getattr(s, f"{spec}_TEMPERATURE", s.LLM_RESEARCH_TEMPERATURE),
        getattr(s, f"{spec}_MAX_TOKENS", s.LLM_RESEARCH_MAX_TOKENS),
    )


# ═══════════════════════════════════════════════════════════════════
# Infrastructure: Gemini client, semaphore, circuit breaker
# ═══════════════════════════════════════════════════════════════════

def _get_gemini_client(timeout: float | None = None) -> genai.Client:
    if not settings.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY not configured")
    timeout_ms = int((timeout or settings.GEMINI_HTTP_TIMEOUT) * 1000)
    return genai.Client(
        api_key=settings.GEMINI_API_KEY,
        http_options=HttpOptions(timeout=timeout_ms),
    )


def _get_semaphore():
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(settings.LLM_MAX_CONCURRENT)
    return _semaphore


def _circuit_key(task: str, model: str | None = None, provider: str | None = None) -> str:
    parts = [provider or "llm", model or "unknown", task]
    return ":".join(str(p).replace(" ", "_") for p in parts if p)


def _status_code(err: Exception) -> int:
    if isinstance(err, httpx.HTTPStatusError):
        return err.response.status_code
    return getattr(err, "code", 0) or getattr(err, "status_code", 0) or 0


def _check_circuit(key: str, task: str):
    state = _circuit_state.get(key)
    if not state:
        return
    opened_until = state.get("opened_until", 0)
    if opened_until <= time.time():
        _circuit_state.pop(key, None)
        logger.llm("%s circuit half-open after cooldown", task)
        return
    remaining = int(opened_until - time.time())
    raise LLMCircuitOpen(f"{task} circuit open for {remaining}s after repeated failures: {state.get('last_error', 'unknown')}")


def _record_success(key: str, task: str):
    if key in _circuit_state:
        _circuit_state.pop(key, None)
        logger.llm("%s circuit reset after success", task)


def _record_failure(key: str, task: str, err: Exception):
    now = time.time()
    state = _circuit_state.setdefault(key, {"failures": [], "opened_until": 0, "last_error": ""})
    window_start = now - settings.LLM_CIRCUIT_WINDOW_SECONDS
    failures = [t for t in state.get("failures", []) if t >= window_start]
    failures.append(now)
    state["failures"] = failures
    state["last_error"] = f"{type(err).__name__}: {str(err)[:200]}"
    if len(failures) >= settings.LLM_CIRCUIT_FAILURE_THRESHOLD:
        state["opened_until"] = now + settings.LLM_CIRCUIT_COOLDOWN_SECONDS
        logger.llm(
            "%s circuit OPEN - %d failures in %ss; cooldown=%ss; last=%s",
            task, len(failures), settings.LLM_CIRCUIT_WINDOW_SECONDS,
            settings.LLM_CIRCUIT_COOLDOWN_SECONDS, state["last_error"],
        )


def _log_llm_failure(task: str, attempts: int, err: Exception):
    logger.llm("%s failed after %d attempt(s): %s: %s", task, attempts, type(err).__name__, err)


async def retry_with_backoff(
    fn,
    task: str = LLMTask.UNKNOWN.value,
    on_retry: Callable[[dict], Any] | None = None,
    *,
    max_retries: int | None = None,
    model: str | None = None,
    provider: str | None = None,
):
    last_err = None
    attempts = 0
    retries = settings.LLM_MAX_RETRIES if max_retries is None else max_retries
    key = _circuit_key(task, model=model, provider=provider)
    _check_circuit(key, task)
    for attempt in range(retries + 1):
        attempts = attempt + 1
        t0 = time.time()
        try:
            async with _get_semaphore():
                logger.llm("%s attempt %d/%d start%s", task, attempts, retries + 1, f" model={model}" if model else "")
                result = await fn()
                dt = (time.time() - t0) * 1000
                logger.llm("%s attempt %d/%d OK %.0fms%s", task, attempts, retries + 1, dt, f" model={model}" if model else "")
                _record_success(key, task)
                return result
        except httpx.HTTPStatusError as e:
            last_err = e
            if e.response.status_code == 429 and attempt < retries:
                delay = settings.LLM_RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.llm("%s 429 - retry %d/%d in %.1fs", task, attempt + 1, retries, delay)
                if on_retry:
                    maybe = on_retry({"task": task, "error_type": "HTTP 429", "attempt": attempt + 1, "max_retries": retries, "delay": delay})
                    if asyncio.iscoroutine(maybe):
                        await maybe
                await asyncio.sleep(delay)
                continue
            _record_failure(key, task, e)
            _log_llm_failure(task, attempts, e)
            if model and provider:
                record_error(task, provider, model, (time.time() - t0) * 1000)
            raise
        except APIError as e:
            last_err = e
            code = _status_code(e)
            if code in (429, 500, 502, 503, 504) and attempt < retries:
                delay = settings.LLM_RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.llm("%s API %s - retry %d/%d in %.1fs", task, code, attempt + 1, retries, delay)
                if on_retry:
                    maybe = on_retry({"task": task, "error_type": f"API {code}", "attempt": attempt + 1, "max_retries": retries, "delay": delay})
                    if asyncio.iscoroutine(maybe):
                        await maybe
                await asyncio.sleep(delay)
                continue
            _record_failure(key, task, e)
            _log_llm_failure(task, attempts, e)
            if model and provider:
                record_error(task, provider, model, (time.time() - t0) * 1000)
            raise RuntimeError(f"LLM API error ({code}): {e}") from e
        except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as e:
            last_err = e
            if attempt < retries:
                delay = settings.LLM_RETRY_BACKOFF_BASE ** (attempt + 1)
                logger.llm("%s %s - retry %d/%d in %.1fs", task, type(e).__name__, attempt + 1, retries, delay)
                if on_retry:
                    maybe = on_retry({"task": task, "error_type": type(e).__name__, "attempt": attempt + 1, "max_retries": retries, "delay": delay})
                    if asyncio.iscoroutine(maybe):
                        await maybe
                await asyncio.sleep(delay)
                continue
            _record_failure(key, task, e)
            _log_llm_failure(task, attempts, e)
            if model and provider:
                record_error(task, provider, model, (time.time() - t0) * 1000)
            raise
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
            last_err = e
            _record_failure(key, task, e)
            _log_llm_failure(task, attempts, e)
            if model and provider:
                record_error(task, provider, model, (time.time() - t0) * 1000)
            raise
    if last_err:
        _record_failure(key, task, last_err)
        _log_llm_failure(task, attempts, last_err)
        if isinstance(last_err, APIError):
            raise RuntimeError(f"LLM API error: {last_err}") from last_err
        raise last_err


# ═══════════════════════════════════════════════════════════════════
# Gemini helpers
# ═══════════════════════════════════════════════════════════════════

def gemini_thinking_config(model: str, extended_thinking: bool, thinking_budget: int | None = None) -> types.ThinkingConfig | None:
    if extended_thinking:
        return types.ThinkingConfig(
            thinking_budget=thinking_budget or settings.GEMINI_THINKING_BUDGET,
            include_thoughts=True,
        )
    if "pro" in str(model).lower():
        return None
    return types.ThinkingConfig(thinking_budget=0)


def _is_cache_missing_error(err: Exception) -> bool:
    msg = str(err).lower()
    return "cachedcontent not found" in msg or ("cached" in msg and "permission_denied" in msg)


# ═══════════════════════════════════════════════════════════════════
# Internal: provider-specific stream parsers
# ═══════════════════════════════════════════════════════════════════

async def _parse_deepseek_sse_chunk(chunk_data: dict, buffers: dict, on_text, on_thinking) -> str | None:
    """Parse one DeepSeek SSE chunk into buffers. Returns finish_reason if any."""
    choices = chunk_data.get("choices", [])
    if not choices:
        return None
    choice = choices[0]
    delta = choice.get("delta", {})

    content = delta.get("content")
    if content:
        buffers["text_parts"].append(content)
        if on_text:
            maybe = on_text(content)
            if asyncio.iscoroutine(maybe):
                await maybe

    reasoning = (
        delta.get("reasoning_content")
        or delta.get("reasoning")
        or delta.get("thinking")
        or delta.get("thought")
    )
    if reasoning:
        buffers["thought_parts"].append(reasoning)
        if on_thinking:
            maybe = on_thinking(reasoning)
            if asyncio.iscoroutine(maybe):
                spawn(maybe)
    elif buffers.get("debug_first_delta") is None:
        buffers["debug_first_delta"] = sorted(delta.keys())

    for tc in delta.get("tool_calls", []):
        idx = tc.get("index", 0)
        if idx not in buffers["tool_buf"]:
            buffers["tool_buf"][idx] = {"id": "", "name": "", "arguments": ""}
        buf = buffers["tool_buf"][idx]
        if "id" in tc:
            buf["id"] = tc["id"]
        fn = tc.get("function", {})
        if "name" in fn:
            buf["name"] = fn["name"]
        if "arguments" in fn:
            buf["arguments"] += fn["arguments"]

    return choice.get("finish_reason")


async def _stream_deepseek(
    body: dict,
    model: str,
    task: str,
    on_text: Callable[[str], Any] | None,
    on_thinking: Callable[[str], Any] | None,
) -> dict:
    """DeepSeek SSE stream → {text, thinking, tool_calls, finish_reason}."""
    t0 = time.time()
    buffers: dict[str, Any] = {
        "text_parts": [],
        "thought_parts": [],
        "tool_buf": {},
        "debug_first_delta": None,
    }
    finish_reason = None
    usage = None
    ttfb = None
    chunk_count = 0

    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream(
            "POST",
            settings.DEEPSEEK_API_BASE_URL,
            headers={
                "Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
        ) as resp:
            if resp.status_code != 200:
                error_body = (await resp.aread()).decode(errors="replace")
                logger.llm("DeepSeek API %s: %s", resp.status_code, logger.preview(error_body, limit=500))
                resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                data_str = line[6:]
                if data_str == "[DONE]":
                    break
                try:
                    data = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                chunk_count += 1
                if ttfb is None:
                    ttfb = (time.time() - t0) * 1000

                if "usage" in data:
                    usage = data["usage"]

                fr = await _parse_deepseek_sse_chunk(data, buffers, on_text, on_thinking)
                if fr:
                    finish_reason = fr

    dt_total = (time.time() - t0) * 1000
    if usage:
        record_deepseek_usage(task, model, usage, dt_total)

    result: dict = {"text": None, "tool_calls": None, "finish_reason": finish_reason, "thinking": None}

    if buffers["text_parts"]:
        result["text"] = "".join(buffers["text_parts"]).strip()
        logger.llm("%s OK - %d chars text ttfb=%.0fms chunks=%d total=%.0fms", task, len(result["text"]), ttfb or 0, chunk_count, dt_total)

    if buffers["thought_parts"]:
        result["thinking"] = "".join(buffers["thought_parts"])
        logger.thinking("%s thinking %s", task, logger.preview(result["thinking"], limit=200))
    else:
        logger.llm("%s no DeepSeek reasoning_content streamed; first_delta_keys=%s",
                   task, buffers.get("debug_first_delta"))

    if buffers["tool_buf"]:
        parsed = []
        for idx in sorted(buffers["tool_buf"].keys()):
            buf = buffers["tool_buf"][idx]
            try:
                args = json.loads(buf["arguments"])
            except (json.JSONDecodeError, KeyError):
                args = {}
            parsed.append({"id": buf["id"], "name": buf["name"], "arguments": args})
        result["tool_calls"] = parsed
        logger.llm("%s - %d tool calls: %s", task, len(parsed), [c["name"] for c in parsed])

    return result


async def _stream_gemini(
    model: str,
    contents,
    config,
    task: str,
    on_text: Callable[[str], Any] | None,
    on_thinking: Callable[[str], Any] | None,
    timeout: float | None,
) -> dict:
    """Gemini stream → {text, thinking, tool_calls, finish_reason}."""
    client = _get_gemini_client(timeout=timeout)
    t0 = time.time()

    text_parts = []
    thought_parts = []
    tool_calls = []
    finish_reason = None
    usage = None
    ttfb = None
    chunk_count = 0
    stream_error = None
    model_parts = []

    try:
        stream = await client.aio.models.generate_content_stream(
            model=model, contents=contents, config=config,
        )
        async for chunk in stream:
            chunk_count += 1
            if ttfb is None:
                ttfb = (time.time() - t0) * 1000

            um = getattr(chunk, "usage_metadata", None)
            if um:
                usage = um

            try:
                candidates = getattr(chunk, "candidates", None)
                if not candidates:
                    continue
                for c in candidates:
                    if c.finish_reason:
                        finish_reason = str(c.finish_reason)
                    parts = getattr(c.content, "parts", None) or []
                    for p in parts:
                        p_text = getattr(p, "text", None)
                        is_thought = getattr(p, "thought", False)
                        if p_text:
                            if is_thought:
                                thought_parts.append(p_text)
                                if on_thinking:
                                    maybe = on_thinking(p_text)
                                    if asyncio.iscoroutine(maybe):
                                        await maybe
                            else:
                                text_parts.append(p_text)
                                if on_text:
                                    maybe = on_text(p_text)
                                    if asyncio.iscoroutine(maybe):
                                        await maybe
                                model_parts.append(p)
                        elif getattr(p, "function_call", None):
                            fc = p.function_call
                            args = dict(fc.args) if fc.args else {}
                            tool_calls.append({"id": None, "name": fc.name, "arguments": args})
                            model_parts.append(p)
            except (AttributeError, TypeError):
                pass
    except (httpx.HTTPError, APIError, OSError, RuntimeError) as e:
        if not chunk_count and not text_parts and not thought_parts and not tool_calls:
            raise
        stream_error = f"{type(e).__name__}: {e}"
        logger.llm("Gemini stream interrupted after partial output — keeping partial stream: %s", stream_error)

    dt = (time.time() - t0) * 1000
    if usage:
        record_gemini_usage(task, model, usage, dt)

    result: dict = {"text": None, "tool_calls": None, "thinking": None, "finish_reason": finish_reason}

    if text_parts:
        result["text"] = "".join(text_parts).strip()
    if thought_parts:
        result["thinking"] = "\n".join(thought_parts)
        logger.thinking("Gemini thinking - %d thought parts %s", len(thought_parts), logger.preview(result["thinking"], limit=250))
    if tool_calls:
        result["tool_calls"] = tool_calls
        result["model_parts"] = model_parts
    if stream_error:
        result["stream_error"] = stream_error

    logger.llm("Gemini stream done — model=%s chunks=%d text=%d thoughts=%d tools=%d finish=%s ttfb=%.0fms total=%.0fms",
               model, chunk_count, len(result["text"] or ""), len(result["thinking"] or ""), len(tool_calls), finish_reason, ttfb or 0, dt)
    return result


# ═══════════════════════════════════════════════════════════════════
# Message format helpers
# ═══════════════════════════════════════════════════════════════════

def _needs_gemini_conversion(messages: list) -> bool:
    return any(isinstance(m, dict) and "role" in m for m in messages[:1])


def to_gemini_contents(messages: list) -> list:
    contents = []
    for msg in messages:
        if isinstance(msg, types.Content):
            contents.append(msg)
            continue
        if not isinstance(msg, dict):
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=str(msg))]))
            continue
        role = msg.get("role", "user")
        content = msg.get("content") or ""
        if role == "system":
            continue
        if role == "assistant":
            parts = []
            if content:
                parts.append(types.Part.from_text(text=str(content)))
            for tc in msg.get("tool_calls", []) or []:
                parts.append(types.Part.from_function_call(
                    name=tc["function"]["name"],
                    args=tc["function"]["arguments"],
                ))
            contents.append(types.Content(role="model", parts=parts))
        elif role == "tool":
            result = content
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except json.JSONDecodeError:
                    pass
            contents.append(types.Content(role="user", parts=[
                types.Part.from_function_response(
                    name=msg.get("tool_call_id", "unknown"),
                    response={"result": result},
                )
            ]))
        else:
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=str(content))]))
    return contents


# ═══════════════════════════════════════════════════════════════════
# Public API
# ═══════════════════════════════════════════════════════════════════

async def llm_chat(
    *,
    provider: str,
    model: str,
    messages: list,
    tools: list | None = None,
    system_prompt: str | None = None,
    temperature: float = settings.LLM_CHAT_TEMPERATURE,
    max_tokens: int | None = None,
    task: str = LLMTask.UNKNOWN.value,
    on_text: Callable[[str], Any] | None = None,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
    thinking: bool | None = None,
    thinking_config: types.ThinkingConfig | None = None,
    cached_content: str | None = None,
    timeout: float | None = None,
) -> dict:
    """Streaming chat/tool call. Returns {text, thinking, tool_calls, finish_reason}.

    Messages format depends on provider:
    - gemini: list of types.Content (or string)
    - deepseek: list of {"role": ..., "content": ...} dicts
    """
    if provider == "deepseek":
        if system_prompt and messages and messages[0].get("role") != "system":
            messages = [{"role": "system", "content": system_prompt}] + messages

        used_model = model
        body: dict = {
            "model": used_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or settings.LLM_CHAT_MAX_TOKENS,
            "stream": True,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if thinking:
            body["thinking"] = {"type": "enabled"}

        tool_count = len(tools) if tools else 0
        msg_count = len(messages)

        async def _call():
            logger.llm("%s deepseek request model=%s tokens=%d tools=%d msgs=%d thinking=%s",
                       task, used_model, body["max_tokens"], tool_count, msg_count, thinking)
            return await _stream_deepseek(body, used_model, task, on_text, on_thinking)

        return await retry_with_backoff(_call, task=task, model=used_model, provider="deepseek", on_retry=on_retry)

    if provider == "gemini":
        used_model = model
        contents = to_gemini_contents(messages) if _needs_gemini_conversion(messages) else messages
        msg_count = len(contents) if isinstance(contents, list) else 1

        def _build_config(use_cache: bool) -> types.GenerateContentConfig:
            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens or settings.LLM_CHAT_MAX_TOKENS,
                thinking_config=thinking_config or gemini_thinking_config(used_model, False),
            )
            if use_cache and cached_content:
                config.cached_content = cached_content
            else:
                config.system_instruction = system_prompt
                if tools:
                    config.tools = tools
            return config

        async def _run(use_cache: bool):
            config = _build_config(use_cache)

            async def _call():
                logger.llm("%s gemini request model=%s msgs=%d tools=%d thinking=%s%s",
                           task, used_model, msg_count, len(tools) if tools else 0,
                           thinking_config is not None,
                           " (cached)" if use_cache and cached_content else "")
                return await _stream_gemini(used_model, contents, config, task, on_text, on_thinking, timeout)

            return await retry_with_backoff(_call, task=task, model=used_model, provider="gemini", on_retry=on_retry,
                                            max_retries=settings.LLM_CHAT_MAX_RETRIES)

        if cached_content:
            try:
                return await _run(use_cache=True)
            except (RuntimeError, APIError) as e:
                if not _is_cache_missing_error(e):
                    raise
                logger.warning("%s cached content rejected (expired/evicted) — retrying inline with system prompt", task)
            return await _run(use_cache=False)
        return await _run(use_cache=False)

    raise ValueError(f"Unknown provider: {provider}")


async def _llm_generate_once(
    *,
    spec: str,
    task: str = LLMTask.UNKNOWN.value,
    system: str = "",
    cached_content: str | None = None,
    prompt: str | None = None,
    images: list[tuple[bytes, str]] | None = None,
    pdfs: list[tuple[bytes, str]] | None = None,
    json_mode: bool = False,
    response_schema: Any = None,
    thinking: bool | None = None,
    ground_with_search: bool = False,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
    contents=None,           # Gemini escape hatch — brain_service.py only
    config=None,             # Gemini escape hatch — brain_service.py only
    provider_override: str | None = None,
    model_override: str | None = None,
) -> str | None:
    """Single-prompt text generation. Domain spec owns provider, model, temperature, max_tokens.

    contents/config are Gemini-specific escape hatches (voice brain only).
    """
    provider, model = (provider_override, model_override) if provider_override and model_override else pick_llm(spec, task)
    temperature, max_tokens = _domain_config(spec)
    activity_callback = _llm_activity_callback.get()
    activity_enabled = bool(activity_callback and not on_thinking and _activity_enabled_for(spec))
    effective_thinking = bool(thinking) if thinking is not None else (
        _thinking_enabled_for(spec) and bool(on_thinking or activity_enabled)
    )

    async def _effective_on_thinking(text: str):
        if on_thinking:
            await _maybe_await(on_thinking(text))
            return
        if activity_enabled:
            await _emit_llm_activity(
                activity_callback,
                _activity_payload("thinking", spec=spec, task=task, text=text),
            )

    async def _effective_on_retry(info: dict):
        if on_retry:
            await _maybe_await(on_retry(info))
            return
        if activity_enabled:
            await _emit_llm_activity(
                activity_callback,
                _activity_payload("retry", spec=spec, task=task, **info),
            )

    if provider == "deepseek":
        if images or pdfs:
            raise ValueError("DeepSeek chat API does not support image or PDF inputs")
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt or ""})

        used_model = model
        body: dict = {
            "model": used_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if effective_thinking:
            body["thinking"] = {"type": "enabled"}

        async def _call():
            logger.llm("%s deepseek request model=%s tokens=%d json=%s thinking=%s",
                       task, used_model, body["max_tokens"], json_mode, effective_thinking)
            if activity_enabled:
                await _emit_llm_activity(
                    activity_callback,
                    _activity_payload("llm_start", spec=spec, task=task),
                )
            try:
                result = await _stream_deepseek(
                    body,
                    used_model,
                    task,
                    None,
                    _effective_on_thinking if effective_thinking else None,
                )
            finally:
                if activity_enabled:
                    await _emit_llm_activity(
                        activity_callback,
                        _activity_payload("llm_end", spec=spec, task=task),
                    )
            text = result.get("thinking") or ""
            if result.get("text"):
                text = result["text"]
            if json_mode:
                text = text.strip()
                if text.startswith("```"):
                    text = text.split("\n", 1)[1].rsplit("\n```", 1)[0]
            return text

        return await retry_with_backoff(
            _call,
            task=task,
            model=used_model,
            provider="deepseek",
            on_retry=_effective_on_retry if (on_retry or activity_enabled) else None,
        )

    if provider == "gemini":
        used_model = model
        if config is None:
            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_tokens,
                thinking_config=gemini_thinking_config(
                    used_model,
                    effective_thinking,
                    _thinking_budget_for(spec),
                ) if effective_thinking else None,
            )
            if cached_content:
                config.cached_content = cached_content
            elif system:
                config.system_instruction = system
            if json_mode or response_schema is not None:
                config.response_mime_type = "application/json"
            if response_schema is not None:
                config.response_schema = response_schema
            if ground_with_search and not cached_content:
                config.tools = [types.Tool(google_search=types.GoogleSearch())]

        if (images or pdfs) and contents is None:
            parts = []
            if prompt:
                parts.append(types.Part.from_text(text=prompt))
            for data, mime in (pdfs or []):
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
            for data, mime in (images or []):
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
            used_contents = [types.Content(role="user", parts=parts)]
        else:
            used_contents = contents if contents is not None else prompt

        async def _call():
            if activity_enabled:
                await _emit_llm_activity(
                    activity_callback,
                    _activity_payload("llm_start", spec=spec, task=task),
                )
            try:
                result = await _stream_gemini(
                    used_model,
                    used_contents,
                    config,
                    task,
                    None,
                    _effective_on_thinking if effective_thinking else None,
                    None,
                )
            finally:
                if activity_enabled:
                    await _emit_llm_activity(
                        activity_callback,
                        _activity_payload("llm_end", spec=spec, task=task),
                    )
            return result.get("text") or ""

        text = await retry_with_backoff(
            _call,
            task=task,
            model=used_model,
            provider="gemini",
            on_retry=_effective_on_retry if (on_retry or activity_enabled) else None,
            max_retries=settings.LLM_CHAT_MAX_RETRIES,
        )
        return text if text else None

    raise ValueError(f"Unknown provider: {provider}")


async def llm_generate(
    *,
    spec: str,
    task: str = LLMTask.UNKNOWN.value,
    system: str = "",
    cached_content: str | None = None,
    prompt: str | None = None,
    images: list[tuple[bytes, str]] | None = None,
    pdfs: list[tuple[bytes, str]] | None = None,
    json_mode: bool = False,
    response_schema: Any = None,
    thinking: bool | None = None,
    ground_with_search: bool = False,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
    contents=None,
    config=None,
) -> str | None:
    provider, model = pick_llm(spec, task)
    candidates = [(provider, model)]
    if settings.LLM_FALLBACK_ENABLED:
        candidates.extend(c for c in resolve_llm(spec) if c != (provider, model))

    last_err = None
    for idx, (candidate_provider, candidate_model) in enumerate(candidates):
        try:
            return await _llm_generate_once(
                spec=spec,
                task=task,
                system=system,
                cached_content=cached_content,
                prompt=prompt,
                images=images,
                pdfs=pdfs,
                json_mode=json_mode,
                response_schema=response_schema,
                thinking=thinking,
                ground_with_search=ground_with_search,
                on_thinking=on_thinking,
                on_retry=on_retry,
                contents=contents,
                config=config,
                provider_override=candidate_provider,
                model_override=candidate_model,
            )
        except (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError) as err:
            last_err = err
            if idx >= len(candidates) - 1:
                raise
            next_provider, next_model = candidates[idx + 1]
            logger.llm("%s fallback %s:%s -> %s:%s after %s",
                       task, candidate_provider, candidate_model, next_provider, next_model, type(err).__name__)
            record_fallback(task, candidate_provider, next_provider)

    if last_err:
        raise last_err
    return None


async def llm_json(
    prompt: str,
    *,
    spec: str | None = None,
    task: str = LLMTask.UNKNOWN.value,
    system: str = "",
    cached_content: str | None = None,
    thinking: bool | None = None,
    ground_with_search: bool = True,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
) -> dict | None:
    """Single prompt → parsed JSON dict. Domain spec owns all LLM config.

    `system` + `cached_content` enable the SSOT system-prompt cache: put the static
    instructions (and any schema) in `system` and the dynamic input in `prompt`."""
    effective_spec = spec or "LLM_RESEARCH"
    text = await llm_generate(
        spec=effective_spec,
        system=system,
        cached_content=cached_content,
        prompt=prompt,
        task=task,
        json_mode=True,
        thinking=thinking,
        on_thinking=on_thinking,
        on_retry=on_retry,
        ground_with_search=ground_with_search,
    )
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("\n```", 1)[0].strip()
    parsed = parse_llm_json(text)
    if parsed and "_error" not in parsed:
        logger.llm("%s OK - rating=%s", task, parsed.get("scientific_rating", "?"))
        return parsed
    return None


# ═══════════════════════════════════════════════════════════════════
# Gemini: cache (provider-specific)
# ═══════════════════════════════════════════════════════════════════

async def gemini_create_cache(model: str, config, task: str = LLMTask.UNKNOWN.value):
    async def _call():
        client = _get_gemini_client()
        t0 = time.time()
        cache = await asyncio.to_thread(client.caches.create, model=model, config=config)
        dt = (time.time() - t0) * 1000
        um = getattr(cache, "usage_metadata", None)
        cached_tokens = int(getattr(um, "total_token_count", 0) or 0) if um else 0
        record_usage(
            task=task, provider="gemini", model=model,
            prompt_tokens=cached_tokens, output_tokens=0, cached_tokens=0, ms=dt,
        )
        logger.llm("%s cache created model=%s name=%s cached_tokens=%d", task, model, getattr(cache, "name", "?"), cached_tokens)
        return cache
    return await retry_with_backoff(_call, task=task, max_retries=0, model=model, provider="gemini")


_SYSTEM_CACHE_MEMO: dict[str, tuple[str | None, float]] = {}


def _system_cache_ttl_seconds() -> float:
    raw = (settings.GEMINI_CACHE_TTL or "").strip().lower().rstrip("s")
    try:
        return float(raw)
    except ValueError:
        return 86400.0


def system_cache_key(system_instruction: str, *, extra: Any = None) -> str:
    payload = json.dumps({"system": system_instruction, "extra": extra}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


async def get_system_cache(
    spec: str,
    system_instruction: str,
    *,
    tools: list | None = None,
    extra: Any = None,
    display_prefix: str = "llm",
    task: str = LLMTask.UNKNOWN.value,
) -> str | None:
    """SSOT provider system-prompt cache. Hash-keyed (changing the prompt, schema,
    or `extra` invalidates), memoized with TTL, gemini-only. Returns the cache name,
    or None when caching is unavailable (disabled, non-gemini, unsupported model, or
    the static prefix is below the provider minimum) so the caller proceeds uncached."""
    if not settings.GEMINI_CACHE_ENABLED or not system_instruction:
        return None
    provider, model = pick_llm(spec, task)
    if provider != "gemini" or model in settings.CHAT_CACHE_UNSUPPORTED_MODELS:
        return None
    key = f"{display_prefix}:{spec}:{model}:{system_cache_key(system_instruction, extra=extra)}"
    memo = _SYSTEM_CACHE_MEMO.get(key)
    if memo and memo[1] > time.monotonic():
        return memo[0]
    ttl_expiry = time.monotonic() + _system_cache_ttl_seconds() * 0.9
    config = types.CreateCachedContentConfig(
        system_instruction=system_instruction,
        tools=tools,
        display_name=key.replace(":", "_").replace(".", "_")[:120],
        ttl=settings.GEMINI_CACHE_TTL,
    )
    try:
        cache = await gemini_create_cache(model=model, config=config, task=task)
    except (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError) as e:
        logger.llm("system cache skipped spec=%s: %s: %s", spec, type(e).__name__, e)
        _SYSTEM_CACHE_MEMO[key] = (None, ttl_expiry)
        return None
    name = getattr(cache, "name", None) if cache else None
    _SYSTEM_CACHE_MEMO[key] = (name, ttl_expiry)
    if name:
        logger.llm("System cache ready key=%s name=%s", key, name)
    return name


def gemini_create_cache_sync(model: str, config, task: str = LLMTask.UNKNOWN.value):
    key = _circuit_key(task, model=model, provider="gemini")
    _check_circuit(key, task)
    t0 = time.time()
    try:
        logger.llm("%s cache sync start model=%s", task, model)
        client = _get_gemini_client()
        cache = client.caches.create(model=model, config=config)
        dt = (time.time() - t0) * 1000
        um = getattr(cache, "usage_metadata", None)
        cached_tokens = int(getattr(um, "total_token_count", 0) or 0) if um else 0
        record_usage(
            task=task, provider="gemini", model=model,
            prompt_tokens=cached_tokens, output_tokens=0, cached_tokens=0, ms=dt,
        )
        logger.llm("%s cache sync OK %.0fms model=%s name=%s cached_tokens=%d", task, dt, model, getattr(cache, "name", "?"), cached_tokens)
        _record_success(key, task)
        return cache
    except (APIError, httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        dt = (time.time() - t0) * 1000
        _record_failure(key, task, e)
        _log_llm_failure(task, 1, e)
        record_error(task, "gemini", model, dt)
        raise


def gemini_generate_response_sync(model: str, contents, config, task: str = LLMTask.UNKNOWN.value):
    key = _circuit_key(task, model=model, provider="gemini")
    _check_circuit(key, task)
    t0 = time.time()
    try:
        logger.llm("%s sync start model=%s", task, model)
        client = _get_gemini_client()
        response = client.models.generate_content(model=model, contents=contents, config=config)
        dt = (time.time() - t0) * 1000
        record_gemini_usage(task, model, getattr(response, "usage_metadata", None), dt)
        logger.llm("%s sync OK %.0fms model=%s chars=%d", task, dt, model, len(response.text or ""))
        _record_success(key, task)
        return response
    except (APIError, httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        dt = (time.time() - t0) * 1000
        _record_failure(key, task, e)
        _log_llm_failure(task, 1, e)
        record_error(task, "gemini", model, dt)
        raise


# ═══════════════════════════════════════════════════════════════════
# Utilities: JSON parsing
# ═══════════════════════════════════════════════════════════════════

def _extract_json_substring(text: str) -> str | None:
    openers = "{["
    closers = "}]"
    stack = []
    start = -1
    in_string = False
    escape = False

    for i, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in openers:
            if not stack:
                start = i
            stack.append(ch)
        elif ch in closers:
            if stack and (stack[-1], ch) in [("{", "}"), ("[", "]")]:
                stack.pop()
            if not stack and start >= 0:
                return text[start:i + 1]
    return None


def _load_json_candidate(text: str) -> Any:
    return json.loads(text, strict=False)


def _strip_trailing_json_commas(text: str) -> str:
    chars = []
    in_string = False
    escape = False
    i = 0
    while i < len(text):
        ch = text[i]
        if escape:
            chars.append(ch)
            escape = False
            i += 1
            continue
        if ch == "\\" and in_string:
            chars.append(ch)
            escape = True
            i += 1
            continue
        if ch == '"':
            in_string = not in_string
            chars.append(ch)
            i += 1
            continue
        if ch == "," and not in_string:
            j = i + 1
            while j < len(text) and text[j].isspace():
                j += 1
            if j < len(text) and text[j] in "}]":
                i += 1
                continue
        chars.append(ch)
        i += 1
    return "".join(chars).strip()


def _json_error_context(text: str, pos: int, window: int = 160) -> str:
    start = max(0, pos - window)
    end = min(len(text), pos + window)
    return text[start:end].replace("\n", " ")


def _normalise_llm_json(data: Any, fallback: dict[str, Any]) -> dict[str, Any]:
    if isinstance(data, dict):
        return data
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0]
    if isinstance(data, str):
        nested = data.strip()
        if nested:
            try:
                return _normalise_llm_json(_load_json_candidate(nested), fallback)
            except json.JSONDecodeError:
                json_sub = _extract_json_substring(nested)
                if json_sub:
                    try:
                        return _normalise_llm_json(_load_json_candidate(json_sub), fallback)
                    except json.JSONDecodeError:
                        stripped = _strip_trailing_json_commas(json_sub)
                        if stripped != json_sub:
                            try:
                                return _normalise_llm_json(_load_json_candidate(stripped), fallback)
                            except json.JSONDecodeError:
                                pass
    return fallback


def parse_llm_json(text: str | None, default: dict[str, Any] | None = None) -> dict[str, Any]:
    if not text:
        return default or {"_error": "Empty response"}

    text = text.strip()

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    fallback = default or {"_error": "Failed to parse JSON", "_raw": text[:500]}
    errors: list[tuple[str, json.JSONDecodeError, str]] = []

    try:
        return _normalise_llm_json(_load_json_candidate(text), fallback)
    except json.JSONDecodeError as exc:
        errors.append(("full", exc, text))
        stripped = _strip_trailing_json_commas(text)
        if stripped != text:
            try:
                return _normalise_llm_json(_load_json_candidate(stripped), fallback)
            except json.JSONDecodeError as stripped_exc:
                errors.append(("full_trailing_commas_stripped", stripped_exc, stripped))

    json_sub = _extract_json_substring(text)
    if json_sub:
        try:
            return _normalise_llm_json(_load_json_candidate(json_sub), fallback)
        except json.JSONDecodeError as exc:
            errors.append(("substring", exc, json_sub))
            stripped = _strip_trailing_json_commas(json_sub)
            if stripped != json_sub:
                try:
                    return _normalise_llm_json(_load_json_candidate(stripped), fallback)
                except json.JSONDecodeError as stripped_exc:
                    errors.append(("substring_trailing_commas_stripped", stripped_exc, stripped))

    if errors:
        label, exc, source = errors[-1]
        fallback = dict(fallback)
        fallback["_parse_error"] = f"{label}: {exc.msg} at line {exc.lineno} column {exc.colno} char {exc.pos}"
        fallback["_parse_error_context"] = _json_error_context(source, exc.pos)
    return fallback
