import asyncio
import json
import time
import uuid
from typing import Any, Callable

import httpx
from google.genai import types
from google.genai.errors import APIError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from services.llm_service import (
    LLMTask,
    gemini_create_cache,
    gemini_thinking_config,
    llm_chat,
    pick_llm,
    reset_llm_activity_callback,
    resolve_llm,
    set_llm_activity_callback,
    to_gemini_contents,
)
from services.llm_usage import record_fallback
from services.chat_tools import TOOL_SCHEMAS, execute_tool
from services import logger
settings = get_settings()


async def _maybe_await_activity(value):
    if asyncio.iscoroutine(value):
        await value


def _build_gemini_schema(raw: dict) -> Any:
    type_map = {
        "string": "STRING",
        "integer": "INTEGER",
        "number": "NUMBER",
        "boolean": "BOOLEAN",
        "array": "ARRAY",
        "object": "OBJECT",
    }

    schema_kwargs: dict[str, Any] = {}

    if "type" in raw:
        schema_kwargs["type"] = type_map.get(raw["type"], raw["type"].upper())
    if "description" in raw:
        schema_kwargs["description"] = raw["description"]
    if "enum" in raw:
        schema_kwargs["enum"] = raw["enum"]
    if "properties" in raw:
        schema_kwargs["properties"] = {
            k: _build_gemini_schema(v) for k, v in raw["properties"].items()
        }
    if "required" in raw:
        schema_kwargs["required"] = raw["required"]
    if "items" in raw:
        schema_kwargs["items"] = _build_gemini_schema(raw["items"])

    return types.Schema(**schema_kwargs)


def _schema_description(schema: dict) -> str:
    description = schema["description"]
    metadata = []
    if schema.get("cost"):
        metadata.append(f"Cost: {schema['cost']}")
    if schema.get("requires"):
        metadata.append(f"Requires: {schema['requires']}")
    if metadata:
        return f"{description}\n\n" + "\n".join(metadata)
    return description


def build_gemini_tools() -> list:
    declarations = [
        types.FunctionDeclaration(
            name=schema["name"],
            description=_schema_description(schema),
            parameters=_build_gemini_schema(schema["parameters"]),
        )
        for schema in TOOL_SCHEMAS
    ]
    return [types.Tool(function_declarations=declarations)]


def build_openai_tools() -> list[dict]:
    return [{"type": "function", "function": schema} for schema in TOOL_SCHEMAS]


_RECOVERY_NUDGES: dict[str, str] = {
    "MALFORMED_FUNCTION_CALL": (
        "Your last function call was malformed. Check parameter types, enum values, "
        "and required fields against the tool schemas, then try again."
    ),
    "MAX_TOKENS": (
        "Your previous response was cut off before it finished. Continue from where "
        "you stopped, more concisely. If you have nothing more to add, give a one-sentence summary."
    ),
    "LENGTH": (
        "Your previous response was cut off before it finished. Continue from where "
        "you stopped, more concisely. If you have nothing more to add, give a one-sentence summary."
    ),
    "STOP": (
        "Your previous turn produced no visible answer. Honour the completion contract: "
        "either call the relevant tool now, or give a one-sentence summary of what you just did."
    ),
    "OTHER": (
        "Your previous response was empty. Please try again — answer the user's request "
        "or call the appropriate tool."
    ),
    "default": (
        "Your previous response was empty. Please try again — answer the user's request "
        "or call the appropriate tool."
    ),
}

_NON_RETRYABLE_FINISH_REASONS = {
    "SAFETY", "RECITATION", "LANGUAGE", "IMAGE_SAFETY", "BLOCKLIST",
    "PROHIBITED_CONTENT", "SPII", "content_filter",
}


def _normalise_finish_reason(finish_reason: Any) -> str:
    if finish_reason is None:
        return ""
    s = str(finish_reason)
    if "." in s:
        s = s.rsplit(".", 1)[-1]
    return s.strip().upper() if s.isascii() and s.replace("_", "").isalnum() else s.strip()


def _recovery_nudge_for(finish_reason: str) -> str:
    if not finish_reason:
        return _RECOVERY_NUDGES["default"]
    return _RECOVERY_NUDGES.get(finish_reason, _RECOVERY_NUDGES["default"])

async def _send_chat(
    provider: str,
    messages: list,
    system_prompt: str,
    tools: list,
    task: str,
    model: str | None = None,
    extended_thinking: bool = False,
    cached_content: str | None = None,
    on_text: Callable[[str], Any] | None = None,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
) -> dict:
    return await llm_chat(
        provider=provider,
        model=model or "",
        messages=messages,
        tools=tools,
        system_prompt=system_prompt,
        task=task,
        on_text=on_text,
        on_thinking=on_thinking,
        on_retry=on_retry,
        thinking=extended_thinking,
        thinking_config=gemini_thinking_config(model or "", extended_thinking) if provider == "gemini" else None,
        cached_content=cached_content,
        timeout=settings.GEMINI_CHAT_HTTP_TIMEOUT if provider == "gemini" else None,
    )

def _build_tools_for_provider(provider: str):
    if provider == "gemini":
        return build_gemini_tools()
    if provider == "deepseek":
        return build_openai_tools()
    raise ValueError(f"Unknown provider: {provider}")

def _ensure_provider_format(provider: str, messages: list) -> list:
    """Convert neutral OpenAI-style dicts to provider format if needed."""
    if provider == "gemini" and messages and isinstance(messages[0], dict):
        return to_gemini_contents(messages)
    return messages

async def create_system_cache(
    spec: str,
    system_instruction: str,
    display_name: str,
    task: str = LLMTask.CHAT_CACHE_CREATE.value,
) -> str | None:
    """Create a provider system cache. Returns opaque cache name, or None if unsupported."""
    if not settings.GEMINI_CACHE_ENABLED:
        return None
    provider, model = pick_llm(spec, task)
    if provider != "gemini":
        return None
    if model in settings.CHAT_CACHE_UNSUPPORTED_MODELS:
        return None
    tools = build_gemini_tools()
    cache = await gemini_create_cache(
        model=model,
        config=types.CreateCachedContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            display_name=display_name.replace(":", "_").replace(".", "_"),
            ttl=settings.GEMINI_CACHE_TTL,
        ),
        task=task,
    )
    return cache.name

def _compress_prior_gemini(messages: list, done_with_map: dict[str, str]) -> int:
    """Replace prior function_response payloads with a compressed stub when the
    model has signalled (via `_done_with`) that it no longer needs the raw
    output. Returns the number of parts compressed."""
    compressed = 0
    for idx, content in enumerate(messages):
        parts = getattr(content, "parts", None)
        if not parts:
            continue
        rebuilt = []
        changed = False
        for part in parts:
            fr = getattr(part, "function_response", None)
            if fr is None:
                rebuilt.append(part)
                continue
            fr_name = getattr(fr, "name", "") or ""
            fr_response = getattr(fr, "response", None) or {}
            if fr_name in done_with_map and not (isinstance(fr_response, dict) and fr_response.get("compressed")):
                summary = done_with_map[fr_name]
                new_response: dict[str, Any] = {"compressed": True, "tool": fr_name}
                if summary:
                    new_response["summary"] = summary
                rebuilt.append(types.Part.from_function_response(name=fr_name, response=new_response))
                changed = True
                compressed += 1
            else:
                rebuilt.append(part)
        if changed:
            messages[idx] = types.Content(role=content.role, parts=rebuilt)
    return compressed


async def _append_tool_results(provider: str, messages: Any, tool_calls: list[dict], results: list[dict], response_text: str | None = None, model_parts: list | None = None, reasoning: str | None = None) -> Any:
    done_with_map: dict[str, str] = {}
    for result in results:
        dw = result.get("_done_with") if isinstance(result, dict) else None
        if isinstance(dw, dict):
            for k, v in dw.items():
                if not k:
                    continue
                done_with_map[str(k)] = str(v) if v else ""

    if provider == "gemini":
        if done_with_map:
            n = _compress_prior_gemini(messages, done_with_map)
            if n:
                logger.tool("Compressed %d prior tool result(s) per model signal: %s",
                            n, sorted(done_with_map.keys()))
        fc_parts = model_parts or []
        if not fc_parts:
            if response_text and response_text.strip():
                fc_parts.append(types.Part.from_text(text=response_text.strip()))
            for call in tool_calls:
                fc_parts.append(
                    types.Part.from_function_call(name=call["name"], args=call["arguments"])
                )
        messages.append(types.Content(role="model", parts=fc_parts))

        fr_parts = []
        for i, result in enumerate(results):
            name = tool_calls[i]["name"] if i < len(tool_calls) else "unknown"
            fr_parts.append(
                types.Part.from_function_response(
                    name=name,
                    response={
                        "result": result.get("result"),
                        "status": result.get("status"),
                        "error": result.get("error"),
                    },
                )
            )
        messages.append(types.Content(role="user", parts=fr_parts))
        return messages

    if provider == "deepseek":
        openai_calls = []
        for call in tool_calls:
            if not call.get("id"):
                call["id"] = f"call_{uuid.uuid4().hex[:12]}"
            openai_calls.append({
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": await asyncio.to_thread(json.dumps, call["arguments"], default=str),
                },
            })
        assistant_msg: dict = {
            "role": "assistant",
            "content": response_text or None,
            "tool_calls": openai_calls,
        }
        if reasoning:
            assistant_msg["reasoning_content"] = reasoning
        messages.append(assistant_msg)

        for i, result in enumerate(results):
            call_id = tool_calls[i].get("id", f"call_{i}") if i < len(tool_calls) else f"call_{i}"
            content = await asyncio.to_thread(json.dumps, result, default=str)
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": content,
            })
        return messages

    raise ValueError(f"Unknown provider: {provider}")

def _args_summary(args: dict) -> str:
    if not args:
        return ""
    parts = []
    for k, v in args.items():
        if isinstance(v, list):
            if len(v) <= 3:
                parts.append(f"{k}={v}")
            else:
                parts.append(f"{k}=[{len(v)} items: {v[0]}, {v[1]}... {v[-1]}]")
        elif isinstance(v, str) and len(v) > 60:
            parts.append(f"{k}='{v[:57]}...'")
        elif isinstance(v, bool):
            parts.append(f"{k}={v}")
        elif isinstance(v, (int, float)):
            parts.append(f"{k}={v}")
        else:
            s = str(v)
            if len(s) > 40:
                s = s[:37] + "..."
            parts.append(f"{k}={s}")
    return ", ".join(parts)


def _make_history_summary(result: dict) -> dict:
    base = {"tool": result.get("tool", "unknown"), "status": result.get("status", "ok")}
    if result.get("error"):
        base["error"] = str(result["error"])[:500]
    return base


async def run_tool_loop(
    *,
    system_prompt: str,
    initial_messages: Any,
    spec: str,
    user_id: str,
    db: AsyncSession,
    return_messages_only: bool = False,
    cached_content: str | None = None,
    extended_thinking: bool = True,
    disable_tools: bool = False,
    task: str = LLMTask.CHAT_TOOL_LOOP.value,
    on_text: Callable[[str], Any] | None = None,
    on_thinking: Callable[[str], Any] | None = None,
    on_retry: Callable[[dict], Any] | None = None,
    on_tool_start: Callable[[list[dict]], Any] | None = None,
    on_tool_end: Callable[[list[dict]], Any] | None = None,
    on_llm_activity: Callable[[dict], Any] | None = None,
) -> dict:
    provider, model = pick_llm(spec, task)
    if provider not in ("gemini", "deepseek"):
        raise ValueError(f"Unknown provider: {provider}")
    max_rounds = settings.LLM_TOOL_LOOP_MAX_ROUNDS
    fallback_candidates = [c for c in resolve_llm(spec) if c != (provider, model)]

    messages = _ensure_provider_format(provider, initial_messages)
    tools = [] if disable_tools else _build_tools_for_provider(provider)
    tried_fallback = False

    all_tool_calls: list[dict] = []
    all_tool_results: list[dict] = []
    tool_rounds: list[dict] = []
    visible_text_parts: list[str] = []
    dangling_text: str | None = None
    recovery_strikes = 0
    blocked_reason: str | None = None

    for round_num in range(max_rounds):
        t_round = time.time()
        try:
            response = await _send_chat(
                provider=provider,
                messages=messages,
                system_prompt=system_prompt,
                tools=tools,
                task=task,
                model=model,
                extended_thinking=extended_thinking,
                cached_content=cached_content,
                on_text=on_text,
                on_thinking=on_thinking,
                on_retry=on_retry,
            )
        except (httpx.HTTPError, APIError, OSError, RuntimeError, ValueError):
            if settings.LLM_FALLBACK_ENABLED and not tried_fallback and fallback_candidates:
                fb_provider, fb_model = fallback_candidates[0]
                logger.tool("Round %d failed — restarting with fallback %s:%s",
                            round_num + 1, fb_provider, fb_model)
                record_fallback(task, provider, fb_provider)
                provider = fb_provider
                model = fb_model
                tools = _build_tools_for_provider(provider)
                messages = _ensure_provider_format(provider, initial_messages)
                tried_fallback = True
                response = await _send_chat(
                    provider=provider,
                    messages=messages,
                    system_prompt=system_prompt,
                    tools=tools,
                    task=task,
                    model=model,
                    extended_thinking=extended_thinking,
                    cached_content=cached_content,
                    on_text=on_text,
                    on_thinking=on_thinking,
                    on_retry=on_retry,
                )
            else:
                raise

        if response.get("thinking") and not on_thinking:
            logger.thinking("%s thinking %s", provider, logger.preview(response["thinking"], limit=200))

        response_text = response.get("text") or ""
        if response_text:
            visible_text_parts.append(response_text)

        tool_calls = response.get("tool_calls")
        finish_reason = response.get("finish_reason")

        if tool_calls and response_text:
            dangling_text = response_text

        finish_norm = _normalise_finish_reason(finish_reason)
        produced_nothing = not tool_calls and not response_text.strip()

        if produced_nothing and finish_norm in _NON_RETRYABLE_FINISH_REASONS:
            blocked_reason = finish_norm
            logger.warning("Round %d blocked by provider (finish=%s) — content filtered, not retrying",
                           round_num + 1, finish_norm)

        elif produced_nothing and recovery_strikes < settings.LLM_RECOVERY_MAX_STRIKES:
            recovery_strikes += 1
            nudge = _recovery_nudge_for(finish_norm)
            logger.warning(
                "Round %d produced no useful output (finish=%s, strike %d/%d) — injecting recovery nudge",
                round_num + 1, finish_norm or "unknown",
                recovery_strikes, settings.LLM_RECOVERY_MAX_STRIKES,
            )
            if provider == "gemini":
                messages.append(types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=nudge)],
                ))
            else:
                messages.append({"role": "user", "content": nudge})
            continue

        if not tool_calls:
            if return_messages_only:
                logger.tool("Ready for response — %d rounds, %d tool calls",
                            round_num + 1, len(all_tool_calls))
                return {
                    "final_text": None,
                    "ready_for_response": True,
                    "messages": messages,
                    "tool_calls": all_tool_calls,
                    "tool_results": all_tool_results,
                    "tool_rounds": tool_rounds,
                    "rounds": round_num + 1,
                    "blocked_reason": blocked_reason,
                }
            final_text = response.get("text") or ""
            visible_text = "".join(visible_text_parts).strip() or final_text
            logger.tool("Done — %d rounds, %d tool calls, %d chars text",
                        round_num + 1, len(all_tool_calls), len(visible_text))
            return {
                "final_text": visible_text,
                "ready_for_response": False,
                "messages": messages,
                "tool_calls": all_tool_calls,
                "tool_results": all_tool_results,
                "tool_rounds": tool_rounds,
                "rounds": round_num + 1,
                "blocked_reason": blocked_reason,
            }

        tool_names = [c["name"] for c in tool_calls]
        logger.tool("Round %d: %s", round_num + 1, tool_names)
        if on_tool_start:
            await on_tool_start(tool_calls)

        round_results = []
        for call in tool_calls:
            t0 = time.time()
            activity_token = None
            activity_state = {"seen": False}
            activity_id = call.get("id") or f"tool_{uuid.uuid4().hex[:8]}"
            if on_llm_activity:
                async def _scoped_llm_activity(event, tool_name=call["name"]):
                    activity_state["seen"] = True
                    await _maybe_await_activity(on_llm_activity({
                        **event,
                        "tool": tool_name,
                        "activity_id": activity_id,
                    }))

                activity_token = set_llm_activity_callback(_scoped_llm_activity)
            try:
                result = await execute_tool(call["name"], call["arguments"], user_id, db)
            finally:
                if on_llm_activity and activity_state["seen"]:
                    await _maybe_await_activity(on_llm_activity({
                        "type": "scope_end",
                        "tool": call["name"],
                        "activity_id": activity_id,
                    }))
                if activity_token is not None:
                    reset_llm_activity_callback(activity_token)
            dt = (time.time() - t0) * 1000
            status = result.get("status", "?") if isinstance(result, dict) else "?"
            args_brief = _args_summary(call.get("arguments") or {})
            logger.tool("  %s(%s) → %s (%.0fms)", call["name"], args_brief, status, dt)
            round_results.append(result)
            if status == "error":
                logger.tool("Tool '%s' FAILED in round %d: %s", call["name"], round_num + 1, result.get("error", "unknown"))

        all_tool_calls.extend(tool_calls)
        all_tool_results.extend(round_results)
        tool_rounds.append({
            "tool_calls": tool_calls,
            "tool_results": round_results,
            "tool_results_history": [_make_history_summary(r) for r in round_results],
            "assistant_text": response_text,
        })

        failed = [r for r in round_results if r.get("status") == "error"]
        if failed:
            logger.tool("Round %d: %d/%d tools FAILED — %s", round_num + 1, len(failed), len(round_results),
                           [(r["tool"], r.get("error", "?")) for r in failed])

        if on_tool_end:
            await on_tool_end(round_results)

        dt_round = (time.time() - t_round) * 1000
        logger.tool("Round %d complete — %.0fms total, %d tools", round_num + 1, dt_round, len(tool_calls))

        messages = await _append_tool_results(
            provider,
            messages,
            tool_calls,
            round_results,
            response_text=response_text,
            model_parts=response.get("model_parts"),
            reasoning=response.get("thinking"),
        )

    logger.tool("Exhausted %d rounds", max_rounds)
    return {
        "final_text": "".join(visible_text_parts).strip() or dangling_text or "",
        "ready_for_response": False,
        "messages": messages,
        "tool_calls": all_tool_calls,
        "tool_results": all_tool_results,
        "tool_rounds": tool_rounds,
        "rounds": max_rounds,
        "blocked_reason": blocked_reason,
        "exhausted": True,
    }
