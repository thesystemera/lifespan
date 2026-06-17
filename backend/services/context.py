import asyncio
import json
import time
from typing import Any, Callable

import numpy as np
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from core.config import get_settings
from services.llm_service import LLMTask, llm_json, get_system_cache
from db.database import async_session_maker
from models.chat import Conversation, ContextCache
from services import logger
from services.chat_history import build_context_text
from services.semantic_cache import embed_text, match_semantic, md5_hex, normalise_ws, trigram_similarity
from services.vector_index import AnnoyVectorIndex

settings = get_settings()

_context_index: AnnoyVectorIndex | None = None


def _get_context_index() -> AnnoyVectorIndex:
    global _context_index
    if _context_index is None:
        _context_index = AnnoyVectorIndex(
            name="context_cache",
            dim=settings.AUTOCOMPLETE_EMBED_DIM,
        )
    return _context_index


async def hydrate_context_cache():
    if not settings.CONTEXT_INTELLIGENCE_ENABLED or not settings.CONTEXT_CACHE_ENABLED:
        return
    try:
        async with async_session_maker() as db:
            source = _cache_source()
            result = await db.execute(
                select(ContextCache.context_hash, ContextCache.embedding)
                .where(ContextCache.source == source)
            )
            rows = [(h, bytes(e)) for h, e in result.all() if e]
        await _get_context_index().hydrate_async(rows)
    except (OSError, ValueError, RuntimeError) as e:
        logger.warning("Context cache hydration failed: %s", e)

_embed_model = None
_exact_hits = 0
_semantic_hits = 0
_trigram_hits = 0
_llm_calls = 0

def get_context_stats() -> dict:
    total = _exact_hits + _semantic_hits + _trigram_hits + _llm_calls
    return {
        "exact_hits": _exact_hits,
        "semantic_hits": _semantic_hits,
        "trigram_hits": _trigram_hits,
        "llm_calls": _llm_calls,
        "hit_rate": round(
            ((_exact_hits + _semantic_hits + _trigram_hits) / total) * 100, 1
        ) if total > 0 else 0,
    }

def set_context_embed_model(model):
    global _embed_model
    _embed_model = model

def _cache_source(mode: str = "route") -> str:
    return f"context:LLM_CONTEXT:thinking:{mode}"

def _cache_hash(text: str, mode: str = "route") -> str:
    return md5_hex(normalise_ws(f"{_cache_source(mode)}\n{text}"))

async def _embed(text: str) -> np.ndarray | None:
    return await embed_text(_embed_model, text)

def _string_list(value, max_items: int = 8) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(text[:80])
        if len(result) >= max_items:
            break
    return result

def _catalog_names(tool_catalog: list[dict] | None) -> set[str]:
    return {
        str(tool.get("name", "")).strip()
        for tool in (tool_catalog or [])
        if str(tool.get("name", "")).strip()
    }

async def _build_tool_catalog_text(tool_catalog: list[dict] | None) -> str:
    schemas = []
    for tool in tool_catalog or []:
        name = str(tool.get("name", "")).strip()
        if not name:
            continue
        schemas.append({
            "name": name,
            "cost": str(tool.get("cost", "unknown")).strip(),
            "requires": str(tool.get("requires", "")).strip() or None,
            "description": str(tool.get("description", "")),
            "parameters": tool.get("parameters") or {"type": "object", "properties": {}, "required": []},
        })
    return await asyncio.to_thread(json.dumps, schemas, ensure_ascii=False, separators=(",", ":"))

def _tool_name(value) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("tool")
    return str(value or "").strip()

def _sanitize_context_payload(payload: dict, tool_catalog: list[dict] | None) -> dict:
    valid_tools = _catalog_names(tool_catalog)
    max_tools = settings.CONTEXT_INTELLIGENCE_MAX_TOOLS

    raw_hints = payload.get("tool_hints") if isinstance(payload.get("tool_hints"), list) else []
    raw_preferred = payload.get("preferred_tools") if isinstance(payload.get("preferred_tools"), list) else []

    hints = []
    seen = set()
    for item in list(raw_hints) + list(raw_preferred):
        name = _tool_name(item)
        if not name or name in seen:
            continue
        if valid_tools and name not in valid_tools:
            continue
        reason = ""
        if isinstance(item, dict):
            reason = str(item.get("reason", "")).strip()[:180]
        hints.append({"name": name, "reason": reason})
        seen.add(name)
        if len(hints) >= max_tools:
            break

    confidence = str(payload.get("confidence", "medium")).strip().lower()
    if confidence not in {"low", "medium", "high"}:
        confidence = "medium"
    intelligence_required = str(payload.get("intelligence_required", "")).strip().lower()
    if intelligence_required not in {"low", "medium", "high"}:
        intelligence_required = None

    return {
        "title": str(payload.get("title", "")).strip('"').strip("'").strip()[:80] or None,
        "summary": str(payload.get("summary", "")).strip()[:240] or None,
        "mood": str(payload.get("mood", "")).strip().lower()[:40] or None,
        "tone": str(payload.get("tone", "")).strip().lower()[:40] or None,
        "intent": str(payload.get("intent", "")).strip()[:180] or None,
        "domains": _string_list(payload.get("domains") or payload.get("domain"), max_items=8),
        "entities": _string_list(payload.get("entities"), max_items=10),
        "preferred_tools": [hint["name"] for hint in hints],
        "tool_hints": hints,
        "roadmap": str(payload.get("roadmap", "")).strip()[:settings.CONTEXT_INTELLIGENCE_ROADMAP_CHARS] or None,
        "confidence": confidence,
        "intelligence_required": intelligence_required,
        "needs_thinking": payload.get("needs_thinking") if isinstance(payload.get("needs_thinking"), bool) else None,
        "no_tools_needed": payload.get("no_tools_needed") if isinstance(payload.get("no_tools_needed"), bool) else False,
        "memory_worthy": payload.get("memory_worthy") if isinstance(payload.get("memory_worthy"), bool) else False,
        "memory_type": (str(payload.get("memory_type") or "").strip().lower()[:40] or None) if payload.get("memory_worthy") else None,
    }

def _apply_context_payload(conv: Conversation, payload: dict):
    if payload.get("title"):
        conv.title = payload["title"]
    if payload.get("summary"):
        conv.summary = payload["summary"]
    if payload.get("mood"):
        conv.mood = payload["mood"]
    if payload.get("tone"):
        conv.tone = payload["tone"]

def _runtime_context_payload(payload: dict, source: str, cache_hit: bool, mode: str = "route") -> dict:
    result = {
        key: payload.get(key)
        for key in (
            "title", "summary", "mood", "tone", "intent", "domains", "entities",
            "preferred_tools", "tool_hints", "roadmap", "confidence",
            "intelligence_required", "needs_thinking", "no_tools_needed",
            "memory_worthy", "memory_type",
        )
    }
    result["source"] = source
    result["cache_hit"] = cache_hit
    result["phase"] = mode
    return result

def _has_context_payload(payload: dict, mode: str = "route") -> bool:
    if mode == "enrich":
        return any(
            payload.get(key)
            for key in ("title", "summary", "mood", "tone", "domains", "entities", "intent")
        )
    return any(
        payload.get(key)
        for key in (
            "intent", "preferred_tools", "tool_hints", "roadmap", "confidence",
            "intelligence_required", "needs_thinking", "no_tools_needed", "memory_worthy",
        )
    )

def _log_context_stats():
    total = _exact_hits + _semantic_hits + _trigram_hits + _llm_calls
    if total > 0 and total % get_settings().CONTEXT_STATS_LOG_INTERVAL == 0:
        hit_rate = ((_exact_hits + _semantic_hits + _trigram_hits) / total) * 100
        logger.context(
            "Stats: %.1f%% hit rate (exact=%d semantic=%d trigram=%d LLM=%d)",
            hit_rate, _exact_hits, _semantic_hits, _trigram_hits, _llm_calls,
        )

def _extract_current_turn_context(context_text: str) -> str:
    blocks = [block.strip() for block in context_text.split("\n\n") if block.strip()]
    return blocks[-1] if blocks else context_text.strip()


def _log_context_text(label: str, context_text: str, *, limit: int = 1600):
    logger.context("Context %s %s", label, logger.preview(context_text, limit=limit, single_line=False))

async def _lookup_exact_cache(context_text: str, db, mode: str = "route") -> dict | None:
    global _exact_hits
    context_hash = _cache_hash(context_text, mode)
    source = _cache_source(mode)

    existing = await db.execute(
        select(ContextCache).where(
            ContextCache.context_hash == context_hash,
            ContextCache.source == source,
        )
    )
    exact = existing.scalar_one_or_none()
    if exact is None:
        return None

    _exact_hits += 1
    exact.times_reused += 1
    exact.last_used = time.time()
    logger.context(
        "Context RETURN exact hash=%s title=%s",
        context_hash[:8],
        exact.payload.get("title"),
    )
    _log_context_text("RETURN exact text", exact.context_text)
    _log_context_stats()
    return exact.payload


async def _lookup_cache(context_text: str, embedding, db, mode: str = "route") -> dict | None:
    global _semantic_hits, _trigram_hits
    context_hash = _cache_hash(context_text, mode)
    source = _cache_source(mode)
    current_turn = _extract_current_turn_context(context_text)

    async def _resolve(keys: list[str]) -> dict:
        result = await db.execute(
            select(ContextCache).where(
                ContextCache.context_hash.in_(keys),
                ContextCache.source == source,
            )
        )
        return {row.context_hash: row for row in result.scalars().all()}

    def _trigram_of(row) -> float:
        return trigram_similarity(current_turn, _extract_current_turn_context(row.context_text))

    match = await match_semantic(
        _get_context_index(),
        embedding,
        semantic_threshold=settings.CONTEXT_CACHE_SIMILARITY_THRESHOLD,
        trigram_threshold=0.75,
        semantic_min_trigram=0.45,
        resolve=_resolve,
        trigram_of=_trigram_of,
    )
    if match is None:
        near = await _get_context_index().query_async(embedding, top_n=1)
        if near:
            near_key, near_sim = near[0]
            near_rows = await _resolve([near_key])
            near_row = near_rows.get(near_key)
            near_tri = _trigram_of(near_row) if near_row is not None else 0.0
            logger.context(
                "Context NEAR-MISS request_hash=%s best_hash=%s sim=%.3f trigram=%.3f (need sim>=%.2f & tri>=0.45, or sim>=%.2f & tri>0.75)",
                context_hash[:8], near_key[:8], near_sim, near_tri,
                settings.CONTEXT_CACHE_SIMILARITY_THRESHOLD,
                settings.CONTEXT_CACHE_SIMILARITY_THRESHOLD * 0.85,
            )
        return None

    row = match.row
    row.times_reused += 1
    row.last_used = time.time()
    if match.tier == "semantic":
        _semantic_hits += 1
        logger.context(
            "Context RETURN semantic request_hash=%s match_hash=%s sim=%.3f current=%.3f title=%s",
            context_hash[:8], row.context_hash[:8], match.similarity, match.trigram, row.payload.get("title"),
        )
    else:
        _trigram_hits += 1
        logger.context(
            "Context RETURN trigram request_hash=%s match_hash=%s current=%.3f title=%s",
            context_hash[:8], row.context_hash[:8], match.trigram, row.payload.get("title"),
        )
    _log_context_text(f"RETURN {match.tier} text", row.context_text)
    _log_context_stats()
    return row.payload

async def _save_cache(context_text: str, embedding, payload: dict, db, mode: str = "route"):
    context_hash = _cache_hash(context_text, mode)
    current_time = time.time()
    logger.context(
        "Context STORE embedding hash=%s title=%s embedding=%s",
        context_hash[:8],
        payload.get("title"),
        embedding is not None,
    )
    _log_context_text("STORE text", context_text)

    stmt = pg_insert(ContextCache).values(
        context_hash=context_hash,
        context_text=context_text,
        embedding=embedding.tobytes() if embedding is not None else None,
        payload=payload,
        source=_cache_source(mode),
        created_at=current_time,
        times_reused=0,
        last_used=current_time,
    ).on_conflict_do_update(
        index_elements=["context_hash"],
        set_={
            "context_text": context_text,
            "embedding": embedding.tobytes() if embedding is not None else None,
            "payload": payload,
            "source": _cache_source(mode),
            "last_used": current_time,
        },
    )
    await db.execute(stmt)
    if embedding is not None:
        await _get_context_index().add_async(context_hash, embedding)

async def get_context_intelligence(
    conversation_id: str,
    db,
    tool_catalog: list[dict] | None = None,
    mode: str = "route",
    on_thinking: Callable[[str], Any] | None = None,
) -> dict | None:
    if not settings.CONTEXT_INTELLIGENCE_ENABLED:
        return None

    t0 = time.time()
    conv = await db.get(Conversation, conversation_id)
    if conv is None:
        return None

    t1 = time.time()
    context_text = await build_context_text(conversation_id, db, settings.CONTEXT_MESSAGE_WINDOW)
    if not context_text.strip():
        return None

    t2 = time.time()
    dt = (t2 - t1) * 1000
    logger.context("Context: build_text=%.0fms text_len=%d", dt, len(context_text))
    context_hash = _cache_hash(context_text, mode)
    logger.context(
        "Context[%s] REQUEST hash=%s source=%s",
        mode,
        context_hash[:8],
        _cache_source(mode),
    )
    _log_context_text("REQUEST text", context_text)

    embedding = None
    t_embed = t2
    cached = await _lookup_exact_cache(context_text, db, mode) if settings.CONTEXT_CACHE_ENABLED else None
    exact_hit = cached is not None
    t_exact = time.time()
    if exact_hit:
        logger.context("Context: cache_lookup=%.0fms hit=True mode=exact", (t_exact - t2) * 1000)
    elif settings.CONTEXT_CACHE_ENABLED:
        embedding = await _embed(context_text)
        t_embed = time.time()
        dt_embed = (t_embed - t2) * 1000
        logger.context("Context REQUEST embed=%.0fms hash=%s", dt_embed, context_hash[:8])
        cached = await _lookup_cache(context_text, embedding, db, mode)

    t4 = time.time()
    if cached is None:
        dt_lookup = (t4 - t_embed) * 1000
        logger.context("Context: cache_lookup=%.0fms hit=False", dt_lookup)
    elif not exact_hit:
        dt_lookup = (t4 - t_embed) * 1000
        logger.context("Context: cache_lookup=%.0fms hit=True mode=vector", dt_lookup)

    if cached and _has_context_payload(cached, mode):
        payload = _sanitize_context_payload(cached, tool_catalog)
        _apply_context_payload(conv, payload)
        await db.commit()
        t5 = time.time()
        dt = (t5 - t0) * 1000
        logger.context("Context[%s]: hit title=%s mood=%s total=%.0fms", mode, payload.get("title"), payload.get("mood"), dt)
        return _runtime_context_payload(payload, "cache", True, mode)

    logger.context("Context: cache miss — calling context model")
    t_llm = time.time()
    payload = await _llm_extract_context(context_text, tool_catalog, mode=mode, on_thinking=on_thinking)
    t5 = time.time()
    dt_llm = (t5 - t_llm) * 1000
    logger.context("Context: llm_extract=%.0fms", dt_llm)

    if not payload:
        return None

    global _llm_calls
    _llm_calls += 1

    _apply_context_payload(conv, payload)
    if settings.CONTEXT_CACHE_ENABLED:
        await _save_cache(context_text, embedding, payload, db, mode)
    await db.commit()
    dt = (t5 - t0) * 1000
    logger.context("Context[%s]: LLM title=%s mood=%s total=%.0fms", mode, payload.get("title"), payload.get("mood"), dt)
    _log_context_stats()
    return _runtime_context_payload(payload, "llm", False, mode)

async def extract_context(
    conversation_id: str,
    tool_catalog: list[dict] | None = None,
    mode: str = "enrich",
) -> dict | None:
    try:
        async with async_session_maker() as db:
            return await get_context_intelligence(conversation_id, db, tool_catalog, mode=mode)
    except (OSError, ValueError, RuntimeError):
        return None

async def _llm_extract_context(
    context_text: str,
    tool_catalog: list[dict] | None = None,
    mode: str = "route",
    on_thinking: Callable[[str], Any] | None = None,
) -> dict | None:
    if mode == "enrich":
        spec = "LLM_CONTEXT_ENRICH"
        thinking = False
        system_instruction = (
            "You are a conversation metadata enricher. Given a conversation, produce compact metadata only.\n\n"
            "OUTPUT - JSON object with these fields:\n"
            "- title: 3-6 word title specific to the health topics discussed\n"
            "- summary: one sentence summarizing what the user is asking about or working on\n"
            "- mood: one of curious, concerned, relieved, frustrated, neutral, happy, anxious, determined\n"
            "- tone: one of clinical, casual, educational, reassuring, investigative\n"
            "- intent: the likely user goal in one concise sentence\n"
            "- domains: short array of likely data domains, e.g. metrics, documents, supplements, medications, diagnoses, memories, reports, integrations, visuals\n"
            "- entities: short array of concrete health topics mentioned, e.g. sleep, HRV, magnesium, LDL\n"
            "- confidence: low, medium, or high\n\n"
            "Do not choose tools. Do not produce an execution plan. Return ONLY valid JSON, nothing else."
        )
    else:
        spec = "LLM_CONTEXT"
        thinking = True
        tool_text = await _build_tool_catalog_text(tool_catalog)
        system_instruction = (
            "You are the routing Brain for a health-data chat. Think carefully, then produce the payload the chat needs to start.\n\n"
            f"TOOL SCHEMAS:\n{tool_text or '[]'}\n\n"
            "GENERALITY CONTRACT (critical): this payload is cached and reused across many users, so every runtime value is a placeholder - ages, sex, names, dates, measured numbers, specific metric/supplement/medication/diagnosis names, and literal strings like chart titles or series labels. It must read like a reusable guide for this KIND of request, never a record of one user's data.\n\n"
            "OUTPUT - one flat JSON object (no nested objects) with these exact top-level keys, in this order:\n"
            "- intent: the KIND of goal in one concise, generic sentence. e.g. 'See population percentile norms for the user's available metrics' - NOT 'norms for a 44-year-old male'.\n"
            "- preferred_tools: ordered array of exact tool names from the schema list above. Empty for casual chat.\n"
            "- tool_hints: array of {name: exact_tool_name, reason: which params/mode and why}. Fill reason for every entry - never empty.\n"
            "- roadmap: a bare numbered list of function-call steps - a syntax reference, NOT a walkthrough. Each step is `function_name(param=<placeholder>)` and nothing else. Rules: (a) NO prose, narrative steps, '(e.g. ...)', or example data. (b) EVERY value is a placeholder - including titles, labels, colors, and numbers. (c) Placeholder NAMES are generic role or positional names like <metric_types>, <date_range>, <start_date>, <series>, <title>, <item_1> - NEVER named after this request's topic (<blood_label>, <metric_types_blood_and_activity> are WRONG). (d) Collapse every array or object argument to a SINGLE placeholder: write series=<series>, NEVER an expanded list with literal colors or topic labels. GOOD: '1. query_metric_types()  2. query_metrics(metric_types=<metric_types>, start_date=<start_date>, end_date=<end_date>, normalize=false)  3. show_visual(action='display', type='chart', title=<title>, series=<series>)'. BAD: '2. query_metrics(metric_types=<metric_types_blood_and_activity>, ...)  3. show_visual(title=<chart_title>, series=[{label=<blood_label>, color='#60a5fa', data=<blood_data>}, ...])'.\n"
            "- confidence: low, medium, or high\n"
            "- intelligence_required: low, medium, or high. Low for simple/no-tool replies, medium for normal tool-backed questions, high for deep synthesis, research, or complex multi-step reasoning.\n"
            "- needs_thinking: boolean. Default TRUE. Use thinking for tool-backed work, data interpretation, transcribing data between tools, multi-step reasoning, and any work involving real values. Set FALSE only for trivial small-talk replies.\n"
            "- no_tools_needed: boolean. Default FALSE. Set TRUE only when you are CERTAIN this turn requires zero tool calls - pure social/emotional reply, generic acknowledgement, off-topic chat, no health data lookup, no memory save, no visual.\n"
            "- memory_worthy: boolean. TRUE if this turn contains identity-grade or persistent factual content the user just shared. FALSE otherwise. Do not name specifics - just flag the pattern.\n"
            "- memory_type: when memory_worthy is TRUE, a short snake_case category label describing the KIND of fact. Empty/null when memory_worthy is FALSE.\n\n"
            "[IMPORTANT]\n"
            "- When a tool has a 'requires' field, that prerequisite MUST appear in the roadmap before the tool. If the prerequisite is not yet satisfied, use a placeholder for its output.\n"
            "- Match tool cost to request depth: brief/quick/summary -> prefer cost='low'. deep/full/extensive -> cost='high' is OK.\n"
            "- Include show_visual when a chart, table, or note would help.\n"
            "- If memory_worthy is TRUE, include the memory save step in the roadmap after any read/merge step and set needs_thinking TRUE.\n\n"
            "Return ONLY valid JSON, nothing else."
        )

    user_content = f"CONVERSATION:\n{context_text}"
    cached = await get_system_cache(spec, system_instruction, task=LLMTask.CONTEXT_BRAIN.value)

    try:
        payload = await asyncio.wait_for(
            llm_json(
                user_content,
                spec=spec,
                system=system_instruction,
                cached_content=cached,
                task=LLMTask.CONTEXT_BRAIN.value,
                thinking=thinking,
                ground_with_search=False,
                on_thinking=on_thinking,
            ),
            timeout=settings.CONTEXT_BRAIN_TIMEOUT,
        )
        if payload is None or payload.get("_error"):
            return None
        return _sanitize_context_payload(payload, tool_catalog)
    except asyncio.TimeoutError:
        logger.error("LLM[context_brain] failed: TimeoutError after 60s")
        return None
    except (OSError, ValueError, RuntimeError) as e:
        logger.error("LLM[context_brain] failed: %s: %s", type(e).__name__, e)
        return None

