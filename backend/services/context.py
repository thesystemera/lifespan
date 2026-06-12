import asyncio
import hashlib
import json
import time
from typing import Any, Callable

import numpy as np
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from core.config import get_settings
from services.llm_service import LLMTask, llm_json
from db.database import async_session_maker
from models.chat import Conversation, ChatMessage, ContextCache
from services import logger
from services.chat_history import build_context_text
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

def _normalise(text: str) -> str:
    return " ".join(text.lower().split())

def _hash_context(text: str) -> str:
    return hashlib.md5(_normalise(text).encode()).hexdigest()

def _cache_source(mode: str = "route") -> str:
    suffix = "enrich-v2" if mode == "enrich" else "route-v2"
    return f"context:LLM_CONTEXT:thinking:{suffix}"

def _cache_hash(text: str, mode: str = "route") -> str:
    return _hash_context(f"{_cache_source(mode)}\n{text}")

def _trigram_similarity(a: str, b: str) -> float:
    def _trigrams(s):
        s = "  " + s.lower() + " "
        return {s[i : i + 3] for i in range(len(s) - 2)}

    ta = _trigrams(a)
    tb = _trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))

async def _embed(text: str) -> np.ndarray | None:
    if _embed_model is None:
        return None
    return await asyncio.to_thread(
        _embed_model.encode, text, convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False
    )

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

    if embedding is None:
        return None

    threshold = settings.CONTEXT_CACHE_SIMILARITY_THRESHOLD
    candidates = await _get_context_index().query_async(embedding, top_n=10)
    if not candidates:
        return None

    candidate_keys = [key for key, _sim in candidates]
    match_result = await db.execute(
        select(ContextCache).where(
            ContextCache.context_hash.in_(candidate_keys),
            ContextCache.source == source,
        )
    )
    rows_by_hash = {row.context_hash: row for row in match_result.scalars().all()}
    current_turn = _extract_current_turn_context(context_text)

    scored_candidates = []
    for key, similarity in candidates:
        row = rows_by_hash.get(key)
        if row is None:
            continue
        current_similarity = _trigram_similarity(
            current_turn,
            _extract_current_turn_context(row.context_text),
        )
        scored_candidates.append((key, similarity, current_similarity, row))

    if scored_candidates:
        logger.context(
            "Context: vector candidates %s",
            logger.preview_json(
                [
                    {
                        "hash": key[:8],
                        "sim": round(similarity, 3),
                        "current": round(current_similarity, 3),
                        "title": row.payload.get("title"),
                    }
                    for key, similarity, current_similarity, row in scored_candidates[:5]
                ],
                limit=900,
            ),
        )

    _best_key, best_similarity, best_current_similarity, best_match = scored_candidates[0] if scored_candidates else (None, 0.0, 0.0, None)
    current_threshold = 0.45

    if best_match and best_similarity >= threshold and best_current_similarity >= current_threshold:
        _semantic_hits += 1
        best_match.times_reused += 1
        best_match.last_used = time.time()
        logger.context(
            "Context RETURN semantic request_hash=%s match_hash=%s sim=%.3f current=%.3f title=%s",
            context_hash[:8],
            best_match.context_hash[:8],
            best_similarity,
            best_current_similarity,
            best_match.payload.get("title"),
        )
        _log_context_text("RETURN semantic text", best_match.context_text)
        _log_context_stats()
        return best_match.payload

    if best_match and best_similarity >= threshold * 0.85:
        def _trigram_search(rows):
            ranked = [
                (
                    row,
                    _trigram_similarity(
                        current_turn,
                        _extract_current_turn_context(row.context_text),
                    ),
                )
                for row in rows
            ]
            ranked.sort(key=lambda item: item[1], reverse=True)
            if ranked and ranked[0][1] > 0.75:
                return ranked[0]
            return None, 0.0

        trigram_row, trigram_sim = await asyncio.to_thread(_trigram_search, list(rows_by_hash.values()))
        if trigram_row is not None:
            _trigram_hits += 1
            trigram_row.times_reused += 1
            trigram_row.last_used = time.time()
            logger.context(
                "Context RETURN trigram request_hash=%s match_hash=%s current=%.3f title=%s",
                context_hash[:8],
                trigram_row.context_hash[:8],
                trigram_sim,
                trigram_row.payload.get("title"),
            )
            _log_context_text("RETURN trigram text", trigram_row.context_text)
            _log_context_stats()
            return trigram_row.payload

    return None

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
    tool_text = await _build_tool_catalog_text(tool_catalog)
    prompt = (
        "You are a tool orchestrator. Given tool schemas and a conversation, produce an execution plan with conversation metadata.\n\n"
        f"TOOL SCHEMAS:\n{tool_text or '[]'}\n\n"
        f"CONVERSATION:\n{context_text}\n\n"
        "OUTPUT — JSON object with these fields:\n"
        "- title: 3-6 word title specific to the health topics discussed\n"
        "- summary: one sentence summarizing what the user is asking about or working on\n"
        "- mood: one of curious, concerned, relieved, frustrated, neutral, happy, anxious, determined\n"
        "- tone: one of clinical, casual, educational, reassuring, investigative\n"
        "- intent: the likely user goal in one concise sentence\n"
        "- domains: short array of likely data domains, e.g. metrics, documents, supplements, medications, diagnoses, memories, reports, integrations, visuals\n"
        "- entities: short array of concrete health topics mentioned, e.g. sleep, HRV, magnesium, LDL\n"
        "- preferred_tools: ordered array of exact tool names from the schema list above. Empty for casual chat.\n"
        "- tool_hints: array of {name: exact_tool_name, reason: key_params_and_mode}. Fill reason for every entry — never empty.\n"
        "- roadmap: Numbered execution order as imperative function calls with parameters. Use concrete values from conversation where known. Use placeholders like <metric_types>, <from_step_1> where values depend on prior results. e.g. 1. query_metric_types()  2. query_metrics(metric_types=<from_step_1>, start_date=\"2025-01-01\")  3. show_visual(action=\"display\", type=\"chart\", title=\"...\", series=<step_2_data>). Terse. Authoritative.\n"
        "- confidence: low, medium, or high\n"
        "- intelligence_required: low, medium, or high. Low for simple/no-tool replies, medium for normal tool-backed questions, high for deep synthesis, research, or complex multi-step reasoning.\n"
        "- needs_thinking: boolean. Default TRUE. The assistant uses thinking time for tool-backed work, data interpretation, transcribing data between tools, multi-step reasoning, and any work involving real values. Set FALSE only for trivial small-talk replies (greetings, brief acknowledgements, no tools). When in doubt, leave TRUE.\n"
        "- no_tools_needed: boolean. Default FALSE. Set TRUE *only* when you are CERTAIN this turn requires zero tool calls — pure social/emotional reply, generic acknowledgement, off-topic chat, no health data lookup, no memory save, no visual. FALSE when you are unsure, when the user mentions any health concept, or when a tool *might* help. An empty roadmap or empty preferred_tools by itself does NOT mean no_tools_needed=TRUE. This flag is the only signal the assistant uses to drop tools entirely — when in doubt, leave FALSE so tools remain available.\n"
        "- memory_worthy: boolean. TRUE if this turn contains identity-grade or persistent factual content the user just shared. FALSE otherwise. Do not name specifics � just flag the pattern.\n"
        "- memory_type: when memory_worthy is TRUE, a short snake_case category label describing the KIND of fact (no specifics, no names). Examples � pet, family, occupation, hobby, lifestyle, diet, medical_provider, condition, allergy, medication_history, goal, preference, location, sleep_environment, exercise_routine, travel, religion, etc. Generic category only. Empty/null when memory_worthy is FALSE.\n"
        "- When memory_worthy is TRUE you MUST also: (1) include 'manage_memory' in tool_hints with reason='save the {memory_type} fact the user just shared', (2) ensure roadmap contains a step like manage_memory(action='save', filename=<descriptive>, content=<merged>) AFTER any read step, (3) set intelligence_required to at least 'medium' and needs_thinking to TRUE so the assistant can execute the save.\n\n"
        "[IMPORTANT]\n"
        "- Never invent or guess metric types, supplement names, medication names, or diagnosis names. These are runtime values — they do not exist in the schemas. Only use names the user spoke in conversation. Otherwise use placeholders.\n"
        "- When a tool has a 'requires' field, that prerequisite MUST appear in the roadmap before the tool with concrete values. If the prerequisite is not yet satisfied, use placeholders.\n"
        "- Match tool cost to request depth: brief/quick/summary → prefer cost='low'. deep/full/extensive → cost='high' is OK.\n"
        "- Prefer the most specific parameter mode or enum over a generic call.\n"
        "- Include show_visual when a chart, table, or note would help.\n\n"
        "Return ONLY valid JSON, nothing else."
    )

    if mode == "enrich":
        prompt = (
            "You are a conversation metadata enricher. Given a conversation, produce compact metadata only.\n\n"
            f"CONVERSATION:\n{context_text}\n\n"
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
        tool_text = await _build_tool_catalog_text(tool_catalog)
        prompt = (
            "You are the routing Brain for a health-data chat. Think carefully, then produce the smallest execution payload the chat needs to start.\n\n"
            f"TOOL SCHEMAS:\n{tool_text or '[]'}\n\n"
            f"CONVERSATION:\n{context_text}\n\n"
            "OUTPUT - JSON object with these fields only:\n"
            "- intent: the likely user goal in one concise sentence\n"
            "- preferred_tools: ordered array of exact tool names from the schema list above. Empty for casual chat.\n"
            "- tool_hints: array of {name: exact_tool_name, reason: key_params_and_mode}. Fill reason for every entry - never empty.\n"
            "- roadmap: Numbered execution order as imperative function calls with parameters. Use concrete values from conversation where known. Use placeholders like <metric_types>, <from_step_1> where values depend on prior results. Terse. Authoritative.\n"
            "- confidence: low, medium, or high\n"
            "- intelligence_required: low, medium, or high. Low for simple/no-tool replies, medium for normal tool-backed questions, high for deep synthesis, research, or complex multi-step reasoning.\n"
            "- needs_thinking: boolean. Default TRUE. Use thinking for tool-backed work, data interpretation, transcribing data between tools, multi-step reasoning, and any work involving real values. Set FALSE only for trivial small-talk replies.\n"
            "- no_tools_needed: boolean. Default FALSE. Set TRUE only when you are CERTAIN this turn requires zero tool calls - pure social/emotional reply, generic acknowledgement, off-topic chat, no health data lookup, no memory save, no visual.\n"
            "- memory_worthy: boolean. TRUE if this turn contains identity-grade or persistent factual content the user just shared. FALSE otherwise. Do not name specifics - just flag the pattern.\n"
            "- memory_type: when memory_worthy is TRUE, a short snake_case category label describing the KIND of fact. Empty/null when memory_worthy is FALSE.\n\n"
            "[IMPORTANT]\n"
            "- Never invent or guess metric types, supplement names, medication names, or diagnosis names. These are runtime values - they do not exist in the schemas. Only use names the user spoke in conversation. Otherwise use placeholders.\n"
            "- When a tool has a 'requires' field, that prerequisite MUST appear in the roadmap before the tool with concrete values. If the prerequisite is not yet satisfied, use placeholders.\n"
            "- Match tool cost to request depth: brief/quick/summary -> prefer cost='low'. deep/full/extensive -> cost='high' is OK.\n"
            "- Include show_visual when a chart, table, or note would help.\n"
            "- If memory_worthy is TRUE, include the memory save step in the roadmap after any read/merge step and set needs_thinking TRUE.\n\n"
            "Return ONLY valid JSON, nothing else."
        )

    try:
        payload = await asyncio.wait_for(
            llm_json(
                prompt,
                spec=settings.LLM_CONTEXT,
                task=LLMTask.CONTEXT_BRAIN.value,
                thinking=True,
                on_thinking=on_thinking,
            ),
            timeout=60.0,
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

async def maybe_extract_context(
    conversation_id: str,
    tool_catalog: list[dict] | None = None,
):
    if not settings.CONTEXT_INTELLIGENCE_ENABLED:
        return

    try:
        async with async_session_maker() as db:
            count_result = await db.execute(
                select(func.count(ChatMessage.id)).where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.role.in_(["user", "assistant"]),
                )
            )
            msg_count = count_result.scalar()

            conv = await db.get(Conversation, conversation_id)
            if conv is None:
                return

            initial = settings.CONTEXT_INITIAL_MESSAGE_COUNT
            refresh = settings.CONTEXT_REFRESH_MESSAGE_COUNT
            has_title = conv.title and conv.title != "New conversation"

            if not has_title:
                if msg_count < initial:
                    return
            else:
                if msg_count < initial + refresh:
                    return
                if (msg_count - initial) % refresh >= 2:
                    return

    except (OSError, ValueError, RuntimeError):
        return

    asyncio.create_task(extract_context(conversation_id, tool_catalog=tool_catalog))

