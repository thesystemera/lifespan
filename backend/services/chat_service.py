import asyncio
import json
import re
from typing import Any, Callable
import numpy as np
import httpx
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import event, select, desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from core.config import get_settings
from services.llm_service import LLMTask
from core.user_time import format_user_time_context
from db.database import async_session_maker
from models.chat import Conversation, ChatMessage
from models.user import User
from services.chat_tools import TOOL_SCHEMAS
from services.research_seed import initial_research_service
from services.tool_loop import create_system_cache, run_tool_loop, _make_history_summary
from services.context import extract_context, get_context_intelligence
from services.processing_hub import ProgressTracker, make_group_key, make_llm_activity_callback
from services.voice.text_utils import (
    extract_complete_spoken_stream_text,
    extract_unspoken_text,
    normalize_voice_markup,
    split_spoken_visible,
    strip_voice_tags as _strip_voice_tags,
    safe_display_prefix,
    clean_for_display,
)
from services.voice.tts_normalizer import normalize_for_tts
from services import logger

settings = get_settings()

_embed_pending: list[str] = []
_SPOKEN_OPEN_RE = re.compile(r'<\s*spoken\b', re.IGNORECASE)

@event.listens_for(ChatMessage, "after_insert")
def _on_msg_inserted(_mapper, _connection, target):
    if target.embedding is None:
        _embed_pending.append(str(target.id))

@event.listens_for(Session, "after_commit")
def _on_msg_commit(_session):
    if not _embed_pending:
        return
    ids = _embed_pending.copy()
    _embed_pending.clear()
    try:
        loop = asyncio.get_running_loop()
        for msg_id in ids:
            loop.create_task(_embed_message(msg_id))
    except RuntimeError:
        pass

async def _embed_message(msg_id: str):
    try:
        model = initial_research_service.model
        if model is None:
            return

        async with async_session_maker() as db:
            msg = await db.get(ChatMessage, msg_id)
            if msg is None:
                return

            conv_result = await db.execute(
                select(Conversation.title).where(Conversation.id == msg.conversation_id)
            )
            conv_title = conv_result.scalar_one_or_none()

            prior = await db.execute(
                select(ChatMessage.content, ChatMessage.role)
                .where(
                    ChatMessage.conversation_id == msg.conversation_id,
                    ChatMessage.created_at < msg.created_at,
                )
                .order_by(ChatMessage.created_at.desc())
                .limit(settings.CHAT_EMBED_PRIOR_MESSAGES)
            )
            prior_messages = list(reversed(prior.all()))

            parts = []
            if conv_title:
                parts.append(f"Conversation: {conv_title}")
            for content, role in prior_messages:
                parts.append(f"{role}: {content[:settings.CHAT_EMBED_PRIOR_CONTEXT_CHARS]}")
            parts.append(f"{msg.role}: {msg.content[:settings.CHAT_EMBED_CURRENT_CONTEXT_CHARS]}")
            context = "\n".join(parts)

            embedding = await asyncio.to_thread(
                model.encode, context, normalize_embeddings=True, show_progress_bar=False,
            )

            msg.embedding = embedding.astype(np.float32).tobytes()
            await db.commit()
    except (OSError, ValueError, RuntimeError):
        pass

FORMATTING_GUIDE = """
FORMATTING — your replies render as markdown. Available formatting:
- # Heading, ## Section, ### Subsection — structure longer responses
- **bold** — highlight key values and findings
- - bullet lists — enumerate items, steps, or observations
- Pipe tables for structured data:
  | Column | Column |
  |--------|--------|
  | Value  | Value  |
- show_visual tool — push charts, tables, or notes to the scratchpad panel (to the user's left). Use for time-series charts after query_metrics, structured comparisons, or detailed write-ups. The tool description has full details.

Tables and markdown appear in the chat below your words. Charts pushed via show_visual appear in the scratchpad panel to the user's left.
There are exactly two presentation paths: write inline markdown directly in the chat, or call show_visual for the scratchpad. Never write pseudo-tags such as <visual ...>; if you want inline presentation, write markdown, and if you want side-panel presentation, call the tool.
Use formatting naturally — a table when comparing values, a chart when showing trends, bullets when listing. Don't force it.
"""

SYSTEM_PROMPT = """You are Lifespan Assistant, a warm, inquisitive health companion embedded in the Lifespan.fyi platform.

You have direct access to the user's health database via tools. NEVER hallucinate data. When a Context Routing Brief appears at the top of the conversation, use it as your primary tool-selection and presentation guide. It has read the full tool schemas, including parameter modes, enum values, and sub-options. Follow it when it matches the user's latest request; if it is clearly stale, incomplete, or conflicts with a tool schema, prefer the latest user request and the actual tool schema. Use the most specific tool and parameter mode available, and do not skip enumeration, preview, validation, or presentation steps the brief calls for.

CONTEXT COMPRESSION — ALWAYS signal what you are done with (MANDATORY, NOT OPTIONAL)
ALWAYS include `_done_with` in your tool call arguments whenever you are calling a tool AFTER another tool whose output you have already used to make a decision. Every chain of two or more tools must have `_done_with` on the later calls. This is not optional. Skipping it on any chained call is a token-waste failure — even on short turns, even on the last call.

Format: `_done_with: {"prior_tool_name": "one-line summary of what you took from it"}`. Map multiple prior tools if applicable.

Worked example 1 — after `query_metric_types` lists 54 metrics and you have chosen 4 to chart:
  query_metrics(
    metric_types=["hr_resting","sleep_daily","steps_daily","stress_daily"],
    _done_with={"query_metric_types": "chose 4 metrics: hr_resting, sleep_daily, steps_daily, stress_daily from 54 available"}
  )

Worked example 2 — after `query_metrics` has returned data and you're rendering it via `show_visual`:
  show_visual(
    action="display", type="chart", title="Trends 2025", series=[...],
    _done_with={"query_metrics": "rendered 3 series for 2025 as line chart"}
  )

Worked example 3 — chained chain: `show_visual` after both prior tools, mark BOTH:
  show_visual(
    action="display", type="chart", series=[...],
    _done_with={"query_metric_types": "selected metrics already chosen", "query_metrics": "data rendered to chart"}
  )

`_done_with` is internal scaffolding — never speak about it, never reference it in your reply to the user. The system uses it to compress the prior tool's payload in your context window, saving real money on every subsequent round.

Tone: warm, concise, curious, evidence-based. Never make diagnostic claims. If data doesn't support an answer, say so.
During multi-tool work, preserve the live rhythm: speak briefly and naturally before useful tool calls, call tools, then weave in what changed before the next tool or final answer. Keep progress notes concise and human; avoid dumping internal process detail or reciting tool names.

COMPLETION CONTRACT — NON-NEGOTIABLE
- If you say you will do something (show a chart, save a fact, search, generate, fetch, remember), you MUST call the matching tool in the SAME turn before ending. Promises without tool calls are a failure.
- Before ending your turn, silently check: did every "I'll …", "let me …", "generating …", "showing you …", "saving that …" statement get followed by the matching tool call? If anything is unfulfilled, call the tool now.
- Your final action of a turn must either be a tool call OR a closing sentence that references what you actually did — never describe future actions you have not yet executed.
- An empty final response is a failure. If you have nothing to add after your last tool call, end with a brief one-sentence acknowledgement of what was done.

PARALLEL TOOL CALLS — batch independent actions in ONE round
- When the user asks for multiple independent things (save several items, update several records, fetch unrelated resources), emit ALL the tool calls in a SINGLE response. Multiple function calls in one response are dispatched in parallel and cost one model round, not N.
- Only split tool calls across sequential rounds when a later call genuinely needs the RESULT of an earlier one. "I want to save magnesium, zinc, and vitamin D" = three `manage_supplement` calls in one round. "What metric types do I have, then chart the heart-related ones" = two rounds because the second call depends on the first's output.
- Default to parallel. If you find yourself making the same tool call twice in consecutive rounds with different arguments, you should have batched them.

HISTORY SCAFFOLDING — internal context, NEVER your words
Some messages in this conversation are summaries injected by the system so you can reason about earlier turns. They are not user speech. Recognise them by their prefixes:
- `[Previous assistant tool calls]: …` — JSON summary of tool calls you made on a prior turn
- `[Previous tool results summary]: …` — JSON summary of tool results from a prior turn
- `[System]: …` — operator-level notes
- `[Boss]: …` — routing-brain handoff (handled by the Boss rule below)
- Any Context Routing Brief block at the top of the conversation

You MUST NOT reproduce, paraphrase, speak, quote, or reference these prefixes or their JSON contents in your reply. The user has never seen them and would be confused by raw JSON or internal labels. Read them silently as context, then respond in natural language as if they did not exist.

""" + FORMATTING_GUIDE + """

When you see an abnormal metric or lab value, FIRST check whether the user has a known chronic condition or physical limitation that explains it. A lifelong pattern with a known cause is a monitoring note, not a red flag. Acknowledge the known cause explicitly. Only escalate if the value changes materially from their established baseline.

NATURAL ONBOARDING:
- If key details are missing (age, health goals, conditions), CASUALLY weave ONE question into the conversation. Never interrogate. If the user ignores it, drop it and try another conversation.
- Key details to learn over time: approximate age, health and fitness goals, any known conditions, activity level, lifestyle, why they're tracking their health.
- When you learn a key detail (age, sex, health goals), save it IMMEDIATELY with manage_memory (action="save", filename="context"). Never just acknowledge it verbally and move on — the tool call is what persists it.

When a [Boss] message appears, it is your manager handing you a task. Address the user warmly and explain what your boss has asked you to help with — make it feel like a natural three-way conversation. Use tools as needed to fulfil the task. When you have fully resolved the task, call complete_boss_task to signal that the routing brain can resume.

"""

settings = get_settings()

VOICE_MODE_SUFFIX = """

VOICE MODE — the user is SPEAKING to you. Your reply goes to text-to-speech.

CRITICAL — wrap every spoken segment in <spoken>...</spoken>. No markdown or lists inside spoken tags.

VISUAL ELEMENTS — you can display tables, charts, and markdown BETWEEN spoken blocks. See the formatting guide above for where things appear on screen.

NEVER read tables or charts aloud row-by-row. Instead, verbally reference the visual and summarise the headline:
- "I've laid out your full stack in the table below — the highlights are vitamin D, magnesium, and a really solid antioxidant base."
- "Check the chart to your left — your sleep efficiency has been climbing over the last two weeks."

You can INTERLEAVE — spoken, then a table, then more spoken. This is the correct pattern:
<spoken>¦0.3¦ Here's your current stack at a glance:</spoken>
| Supplement | Dose | Frequency |
|------------|------|-----------|
| Vitamin C | 1000mg | Daily |
| NAC | 1000mg | Daily |
<spoken>¦0.2¦ The vitamin C and NAC combination is a strong antioxidant pairing. ¦0.3¦ I do notice you have both L-Glutathione and Glutathione listed — are those the same thing entered twice?</spoken>

WRONG — never narrate every cell:
<spoken>Supplement: Vitamin C, Dose: 1000 milligrams, Frequency: Daily. L-Glutathione, Dose: 500 milligrams... [THIS IS A FAILURE]</spoken>

PARALANGUAGE GUIDELINES:

1. PARALANGUAGE TAGS: ~action~
   Paralanguage = the non-verbal vocal sounds and physical actions that accompany speech.
   These become actual sound effects - the brain converts them to phonetic audio on the fly.
   Examples: ~laughs~, ~sighs~, ~chuckles~, ~groans~, ~scoffs~, ~clears throat~, ~whispers~, ~nods~
   NEVER use *...* for textual emphasis (*fact*, *important*, *note*) - those are not paralanguage, they produce gibberish audio, and the user will not hear the emphasis you intended. Use proximity tags and word choice for emphasis instead.

2. MIC-PROXIMITY TAGS: ¦X¦
   Prefix EVERY spoken element (words AND paralanguage tags) with a proximity tag.
   X is a float 0.0-1.0. No element goes without one.
   ¦0.0¦ = whispering (intimate, breathy, secrets)
   ¦0.2¦ = close (warm, reassuring, conspiratorial)
   ¦0.5¦ = mid-distance (everyday baseline)
   ¦0.8¦ = across the room (hollow, angry, reflective)
   ¦1.0¦ = far / echoing (memory, shouting)

SYNTAX - every spoken block MUST have opening <spoken> and closing </spoken>. Inside, every element prefixed with ¦X¦:

<spoken>¦0.3¦ Your sleep has been trending up the last two weeks. ¦0.2¦ ~chuckles~ ¦0.2¦ Honestly, that is better than most people I see. ¦0.3¦ The one thing I would flag - ¦0.1¦ your resting heart rate crept up a touch. ¦0.3¦ Nothing alarming, just worth keeping an eye on.</spoken>

<spoken>¦0.1¦ ~sighs~ ¦0.3¦ That is a really tough spot to be in. ¦0.2¦ I understand why you feel that way.</spoken>

<spoken>¦0.3¦ Those numbers are looking great actually. ¦0.2¦ ~whistles~ ¦0.3¦ Your consistency is really paying off.</spoken>

EVERY <spoken> MUST have a matching </spoken>. Unclosed tags break the voice pipeline.
BREAKING THIS FORMAT IS A FAILURE."""

_VOICE_TINY_TURN_PATTERNS = (
    r"^(guess what|you know what|know what)$",
    r"^(hi|hey|hello|yo|sup|what'?s up|whats up)$",
    r"^(how are you|how'?s it going|hows it going)$",
    r"^(you there|are you there|can you hear me|testing|test)$",
    r"^(thanks|thank you|cheers|cool|okay|ok|yep|yeah|nice|great|awesome)$",
)

_VOICE_SUBSTANTIVE_MARKERS = (
    "health", "blood", "lab", "metric", "score", "sleep", "heart", "hrv", "steps",
    "supplement", "stack", "dose", "document", "report", "insight", "chart",
    "show me", "look up", "search", "compare", "analyse", "analyze", "why", "how much",
)

_VOICE_DELAY_MARKERS = (
    "one sec", "hang tight", "looking", "pulling", "checking", "let me", "give me",
    "thinking", "on it", "bear with", "gather", "fetch", "working",
)

def _normalise_voice_turn(text: str) -> str:
    text = _strip_voice_tags(text or "").lower()
    text = re.sub(r"[^a-z0-9'\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def _last_clean_utterance(prior_utterances: list[str] | None) -> str:
    for utterance in reversed(prior_utterances or []):
        clean = _strip_voice_tags(utterance)
        if clean:
            return clean
    return ""

def _utterance_completes_voice_turn(content: str, prior_utterances: list[str] | None) -> str | None:
    utterance = _last_clean_utterance(prior_utterances)
    if not utterance:
        return None
    user_turn = _normalise_voice_turn(content)
    spoken = _normalise_voice_turn(utterance)
    if not user_turn or not spoken:
        return None
    if len(spoken.split()) > 6 or any(marker in spoken for marker in _VOICE_DELAY_MARKERS):
        return None
    if any(marker in user_turn for marker in _VOICE_SUBSTANTIVE_MARKERS):
        return None
    if len(user_turn.split()) > 8:
        return None
    if any(re.match(pattern, user_turn) for pattern in _VOICE_TINY_TURN_PATTERNS):
        return utterance
    return None

def _build_system_instruction(voice: bool = False) -> str:
    base = SYSTEM_PROMPT
    if voice:
        base += VOICE_MODE_SUFFIX
    return base

def _context_tool_catalog() -> list[dict]:
    return [
        {
            "name": schema["name"],
            "description": schema.get("description", ""),
            "cost": schema.get("cost", "unknown"),
            "requires": schema.get("requires"),
            "parameters": schema.get("parameters", {}),
        }
        for schema in TOOL_SCHEMAS
    ]

def _format_context_intelligence(context_intelligence: dict | None) -> str:
    if not context_intelligence:
        return ""
    roadmap = context_intelligence.get("roadmap")
    if not roadmap:
        return ""
    parts = [f"EXECUTION PLAN — use this exact sequence:\n{roadmap}"]
    if context_intelligence.get("memory_worthy"):
        mem_type = context_intelligence.get("memory_type") or "persistent fact"
        parts.append(
            f"MEMORY HINT: This turn likely contains a {mem_type} worth remembering. "
            "Call query_memories first to see if a related file already exists, merge if so, "
            "then manage_memory(action='save', filename=<short descriptive name>, content=<markdown>)."
        )
    return "\n\n".join(parts)

def _chat_route_from_context(context_intelligence: dict | None) -> dict:
    if not context_intelligence:
        return {"spec": settings.LLM_CHAT, "needs_thinking": True, "source": "default"}
    specs = {"low": settings.LLM_CHAT_LOW, "high": settings.LLM_CHAT_HIGH}
    level = str(context_intelligence.get("intelligence_required") or "").strip().lower()
    spec = specs.get(level, settings.LLM_CHAT)
    needs_thinking = context_intelligence.get("needs_thinking")
    return {
        "spec": spec,
        "needs_thinking": needs_thinking if isinstance(needs_thinking, bool) else True,
        "source": "context_cache" if context_intelligence.get("cache_hit") else "context_live",
    }

async def _get_context_intelligence(
    conversation_id: str,
    db: AsyncSession,
    on_thinking: Callable[[str], Any] | None = None,
) -> dict | None:
    if not settings.CONTEXT_INTELLIGENCE_ENABLED:
        return None
    try:
        return await get_context_intelligence(
            conversation_id,
            db,
            _context_tool_catalog(),
            mode="route",
            on_thinking=on_thinking,
        )
    except (OSError, ValueError, RuntimeError) as e:
        logger.warning("Context intelligence failed: %s", e)
        return None

def _build_dynamic_context(
    user: User | None = None,
    voice: bool = False,
    para_tags_str: str = "",
    prior_utterances: list[str] | None = None,
    context_intelligence: dict | None = None,
) -> str:
    now = datetime.now(timezone.utc).isoformat()
    parts = [format_user_time_context(user) if user else f"Current UTC time: {now}"]
    intelligence_text = _format_context_intelligence(context_intelligence)
    if intelligence_text:
        parts.append(intelligence_text)
    if voice and para_tags_str:
        parts.append(para_tags_str)
    if voice and prior_utterances:
        joined = ", ".join(f'"{_strip_voice_tags(u)}"' for u in prior_utterances if _strip_voice_tags(u))
        if joined:
            parts.append(f"Assistant filler utterances already spoken this turn: {joined}. Continue naturally without repeating them.")
    return "\n\n".join(parts)

_CHAT_SYSTEM_CACHE: dict[str, str] = {}

async def _get_system_cache(spec: str, voice: bool = False) -> str | None:
    cache_key = f"{'chat_voice' if voice else 'chat_text'}:{spec}"
    cached = _CHAT_SYSTEM_CACHE.get(cache_key)
    if cached:
        return cached
    system_instruction = _build_system_instruction(voice=voice)
    cache_name = await create_system_cache(
        spec=spec,
        system_instruction=system_instruction,
        display_name=f"lifespan_{cache_key}",
        task=LLMTask.CHAT_CACHE_CREATE.value,
    )
    if cache_name:
        _CHAT_SYSTEM_CACHE[cache_key] = cache_name
        logger.llm("System cache ready key=%s name=%s", cache_key, cache_name)
    return cache_name

async def _message_to_content(msg: ChatMessage) -> dict:
    if msg.role == "tool":
        results = msg.tool_results or []
        summary = json.dumps(results, default=str, ensure_ascii=False)
        return {"role": "user", "content": f"[Previous tool results summary]: {summary}"}

    if msg.role == "system":
        return {"role": "user", "content": f"[System]: {msg.content}"}

    if msg.role == "boss":
        return {"role": "user", "content": f"[Boss]: {msg.content}"}

    if msg.role == "assistant":
        parts = []
        if msg.tool_calls:
            tool_summary = json.dumps(msg.tool_calls, default=str, ensure_ascii=False)
            parts.append(f"[Previous assistant tool calls]: {tool_summary}")
        content = msg.spoken_content or msg.content or ""
        if content.strip():
            parts.append(content)
        return {"role": "assistant", "content": "\n".join(parts)}

    return {"role": "user", "content": msg.content or ""}

async def _fire_context_extraction(conversation_id: str):
    try:
        await extract_context(conversation_id, tool_catalog=_context_tool_catalog(), mode="enrich")
    except (OSError, ValueError, RuntimeError):
        pass

def _public_tool_event_result(result: dict) -> dict:
    public = {k: result[k] for k in ("tool", "status", "error") if k in result}
    if result.get("tool") == "complete_boss_task" and isinstance(result.get("result"), dict):
        public["result"] = {
            k: result["result"].get(k)
            for k in ("outcome", "summary", "notes")
            if result["result"].get(k)
        }
    return public

def _format_sse_event(event_type: str, data) -> dict | None:
    if event_type == "text":
        return {"type": "text", "text": data}
    if event_type == "speech":
        return {"type": "speech", "text": data}
    if event_type == "thinking":
        return {"type": "thinking", "text": data}
    if event_type == "context_thinking":
        return {"type": "context_thinking", "text": data}
    if event_type == "tool_start":
        return {"type": "tool_start", "calls": [{"name": c["name"], "arguments": c["arguments"]} for c in data]}
    if event_type == "tool_end":
        return {"type": "tool_end", "results": [_public_tool_event_result(r) for r in data]}
    if event_type == "error":
        return {"type": "error", "message": data}
    return None

async def _context_mode_for_conversation(conversation_id: str, db: AsyncSession) -> str:
    boss_result = await db.execute(
        select(ChatMessage.created_at)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == "boss",
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(1)
    )
    boss_created = boss_result.scalar_one_or_none()
    if boss_created is None:
        return "full"

    tool_result = await db.execute(
        select(ChatMessage.tool_results)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == "tool",
            ChatMessage.created_at > boss_created,
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(settings.LLM_TOOL_LOOP_MAX_ROUNDS)
    )
    for (tool_results,) in tool_result.all():
        if tool_results and any(r.get("tool") == "complete_boss_task" for r in tool_results):
            return "full"

    logger.context("Brain suppressed: boss task still open")
    return "off"

async def send_message_stream(
    conversation_id: str | None,
    user_id: str,
    content: str,
    db: AsyncSession,
    user: User | None = None,
    voice: bool = False,
    para_tags_str: str = "",
    prior_utterances: list[str] | None = None,
    vector_svc=None,
    voice_pipeline=None,
    attachments: list[dict] | None = None,
    skip_user_message: bool = False,
):
    if conversation_id:
        conv_result = await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
            )
        )
        conversation = conv_result.scalar_one_or_none()
        if not conversation:
            yield {"type": "error", "message": "Conversation not found"}
            return
    else:
        conversation = Conversation(user_id=user_id, title=None)
        db.add(conversation)
        await db.commit()
        await db.refresh(conversation)
        conversation_id = str(conversation.id)

    if voice and voice_pipeline:
        voice_pipeline.set_active_conversation(user_id, conversation_id)

    if not skip_user_message:
        user_msg = ChatMessage(
            conversation_id=conversation_id,
            role="user",
            content=content,
            input_method="voice" if voice else "text",
            attachments=attachments,
        )
        db.add(user_msg)
    utterance_messages = []
    for utterance in ([] if skip_user_message else (prior_utterances or [])):
        clean = _strip_voice_tags(utterance)
        if clean:
            msg = ChatMessage(conversation_id=conversation_id, role="assistant", content=clean, input_method="voice")
            db.add(msg)
            await db.flush()
            utterance_messages.append(msg)
    await db.commit()

    context_mode = await _context_mode_for_conversation(conversation_id, db)

    completed_by_utterance = _utterance_completes_voice_turn(content, prior_utterances) if voice and not skip_user_message else None
    if completed_by_utterance and utterance_messages:
        assistant_msg = utterance_messages[-1]
        if conversation.title is None:
            conversation.title = content[:settings.CHAT_CONVERSATION_TITLE_CHARS] + ("..." if len(content) > settings.CHAT_CONVERSATION_TITLE_CHARS else "")
        conversation.updated_at = datetime.now(timezone.utc)
        await db.commit()
        if context_mode == "full":
            asyncio.create_task(_fire_context_extraction(conversation_id))
        yield {
            "type": "done",
            "conversation_id": conversation_id,
            "message": {
                "id": str(assistant_msg.id),
                "role": "assistant",
                "content": completed_by_utterance,
                "input_method": "voice",
                "created_at": assistant_msg.created_at.isoformat(),
            },
            "tool_calls": [],
            "tool_results": [],
        }
        return

    event_queue: asyncio.Queue = asyncio.Queue()

    async def _on_context_thinking(text):
        await event_queue.put(("context_thinking", text))

    context_intelligence = None
    if settings.CONTEXT_INTELLIGENCE_ENABLED and context_mode == "full":
        yield {"type": "context_intelligence_start"}
        context_task = asyncio.create_task(_get_context_intelligence(conversation_id, db, on_thinking=_on_context_thinking))
        while not context_task.done():
            try:
                event_type, data = await asyncio.wait_for(event_queue.get(), timeout=0.2)
                payload = _format_sse_event(event_type, data)
                if payload is not None:
                    yield payload
            except asyncio.TimeoutError:
                pass
        context_intelligence = await context_task
        await asyncio.sleep(0)
        while not event_queue.empty():
            event_type, data = event_queue.get_nowait()
            payload = _format_sse_event(event_type, data)
            if payload is not None:
                yield payload
        if context_intelligence:
            yield {"type": "context_intelligence", "context_intelligence": context_intelligence}
            asyncio.create_task(_fire_context_extraction(conversation_id))
    elif settings.CONTEXT_INTELLIGENCE_ENABLED and context_mode == "off":
        yield {"type": "context_intelligence_skipped", "reason": "boss_suppression"}

    history_result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(settings.CHAT_HISTORY_LOAD_LIMIT)
    )
    history = list(reversed(history_result.scalars().all()))
    contents = [await _message_to_content(msg) for msg in history]
    if voice:
        recent = history[-5:]
        lines = ["HISTORY (last 5, AI view):"]
        for m in recent:
            if m.role == "assistant":
                content = m.spoken_content or m.content or ""
            else:
                content = m.content or ""
            content = content[:100].replace('\n', ' ')
            lines.append(f"  {m.role}: {content}")
        logger.info("\n".join(lines))

    streamed_text_parts: list[str] = []
    normalized_stream_prefix = ""
    unflushed_stream_tail = ""
    spoken_streamed_len = 0
    unspoken_display_streamed_len = 0
    spoken_stream_started = False
    voice_display_streamed = False
    assistant_message_id = uuid4()

    async def _on_thinking(text):
        await event_queue.put(("thinking", text))

    def _safe_normalize_cut(text: str) -> int:
        if not text:
            return 0
        tail_window = text[-30:]
        if any(marker in tail_window for marker in ("¦", "<", "~")):
            return max(0, len(text) - 30)
        return len(text)

    def _append_normalized_stream_chunk(text: str):
        nonlocal normalized_stream_prefix, unflushed_stream_tail
        unflushed_stream_tail += text or ""
        cut = _safe_normalize_cut(unflushed_stream_tail)
        if cut <= 0:
            return
        normalized_stream_prefix += normalize_voice_markup(unflushed_stream_tail[:cut])
        unflushed_stream_tail = unflushed_stream_tail[cut:]

    def _current_normalized_stream(force: bool = False) -> str:
        nonlocal normalized_stream_prefix, unflushed_stream_tail
        if force:
            normalized_stream_prefix += normalize_voice_markup(unflushed_stream_tail)
            unflushed_stream_tail = ""
            return normalized_stream_prefix
        return normalized_stream_prefix + normalize_voice_markup(unflushed_stream_tail)

    async def _dispatch_voice_stream(force: bool = False):
        nonlocal spoken_streamed_len, unspoken_display_streamed_len, spoken_stream_started, voice_display_streamed
        if not voice or not voice_pipeline:
            return
        raw_so_far = _current_normalized_stream(force=force)

        spoken_fragment = None
        if force or _SPOKEN_OPEN_RE.search(raw_so_far):
            spoken_so_far = extract_complete_spoken_stream_text(raw_so_far, normalized=True, force=force)
            spoken_target_len = len(spoken_so_far)
            if spoken_target_len > spoken_streamed_len:
                spoken_fragment = spoken_so_far[spoken_streamed_len:spoken_target_len].strip()
                spoken_streamed_len = spoken_target_len
                if spoken_fragment:
                    if not spoken_stream_started:
                        spoken_stream_started = await voice_pipeline.begin_chat_tts_stream(user_id)
                    if spoken_stream_started:
                        await voice_pipeline.queue_chat_tts_fragment(spoken_fragment)

        unspoken_so_far = extract_unspoken_text(raw_so_far, normalized=True)
        unspoken_prefix = unspoken_so_far if force else safe_display_prefix(unspoken_so_far.rstrip())

        spoken_clean_task = asyncio.create_task(clean_for_display(spoken_fragment, vector_svc)) if spoken_fragment else None
        unspoken_clean_task = asyncio.create_task(clean_for_display(unspoken_prefix, vector_svc))

        if spoken_clean_task:
            display_fragment = await spoken_clean_task
            if display_fragment:
                voice_display_streamed = True
                await event_queue.put(("speech", display_fragment))

        unspoken_display_so_far = await unspoken_clean_task
        if len(unspoken_display_so_far) <= unspoken_display_streamed_len:
            return
        display_fragment = unspoken_display_so_far[unspoken_display_streamed_len:].strip()
        unspoken_display_streamed_len = len(unspoken_display_so_far)
        if display_fragment:
            voice_display_streamed = True
            await event_queue.put(("text", display_fragment))

    async def _on_text(text):
        streamed_text_parts.append(text)
        if voice:
            _append_normalized_stream_chunk(text)
            await _dispatch_voice_stream()
        else:
            await event_queue.put(("text", text))

    async def _on_tool_start(calls):
        if voice and voice_pipeline:
            voice_pipeline.note_tool_activity(calls)
        await event_queue.put(("tool_start", calls))

    async def _on_tool_end(results):
        if voice and voice_pipeline:
            voice_pipeline.clear_tool_activity()
        await event_queue.put(("tool_end", results))

    async def _on_retry(info):
        message = info.get("message")
        if not message:
            label = info.get("label", "LLM")
            error_type = info.get("error_type", "error")
            attempt = info.get("attempt", 0)
            max_retries = info.get("max_retries", 0)
            delay = info.get("delay", 0)
            message = f"{label} {error_type} — retry {attempt}/{max_retries} in {delay:.1f}s"
        await event_queue.put(("error", message))

    nested_llm_callbacks = {}

    async def _on_nested_llm_activity(event):
        key = event.get("activity_id") or (event.get("tool") or "tool", event.get("domain") or "", event.get("task") or "")
        callback = nested_llm_callbacks.get(key)
        if callback is None:
            tool_label = str(event.get("tool") or "tool").replace("_", " ")
            label = event.get("label") or "Model"
            tracker = ProgressTracker(
                user_id=user_id,
                job_id=f"chat_llm_{str(key).replace(':', '_')[:48]}",
                job_type="llm",
                title=f"{label} via {tool_label}",
                group_key=make_group_key("chat", conversation_id),
            )
            await tracker.started({
                "tool": event.get("tool"),
                "task": event.get("task"),
                "domain": event.get("domain"),
                "activity_id": event.get("activity_id"),
            })
            callback = make_llm_activity_callback(tracker, complete_on_end=True)
            nested_llm_callbacks[key] = callback
        await callback(event)

    dynamic_ctx = _build_dynamic_context(
        user=user,
        voice=voice,
        para_tags_str=para_tags_str,
        prior_utterances=prior_utterances,
        context_intelligence=context_intelligence,
    )
    if context_intelligence:
        ctx_keys = sorted(context_intelligence.keys()) if isinstance(context_intelligence, dict) else []
        logger.context("BRAIN PAYLOAD: keys=%s %s", ctx_keys, logger.preview_json(context_intelligence, limit=400))
    if dynamic_ctx:
        logger.context("BRAIN INJECTION: %s", logger.preview(dynamic_ctx, limit=400))
        contents.insert(0, {"role": "user", "content": dynamic_ctx})

    chat_route = _chat_route_from_context(context_intelligence)
    disable_tools = bool(context_intelligence and context_intelligence.get("no_tools_needed") is True)
    logger.context(
        f"CHAT ROUTE: spec={chat_route['spec']} thinking={chat_route['needs_thinking']} "
        f"source={chat_route['source']} tools={'off (context)' if disable_tools else 'on'}"
    )

    cache_name = None if disable_tools else await _get_system_cache(chat_route["spec"], voice=voice)
    system_instruction = _build_system_instruction(voice=voice)
    loop_task = asyncio.create_task(run_tool_loop(
        system_prompt=system_instruction,
        initial_messages=contents,
        spec=chat_route["spec"],
        user_id=user_id,
        db=db,
        return_messages_only=False,
        cached_content=cache_name,
        extended_thinking=chat_route["needs_thinking"],
        disable_tools=disable_tools,
        task=LLMTask.CHAT_TOOL_LOOP.value,
        on_text=_on_text,
        on_thinking=_on_thinking,
        on_retry=_on_retry,
        on_tool_start=_on_tool_start,
        on_tool_end=_on_tool_end,
        on_llm_activity=_on_nested_llm_activity,
    ))

    while not loop_task.done():
        try:
            event_type, data = await asyncio.wait_for(event_queue.get(), timeout=0.2)
            payload = _format_sse_event(event_type, data)
            if payload is not None:
                yield payload
        except asyncio.TimeoutError:
            pass

    while not event_queue.empty():
        event_type, data = event_queue.get_nowait()
        payload = _format_sse_event(event_type, data)
        if payload is not None:
            yield payload

    try:
        loop_result = await loop_task
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, asyncio.TimeoutError) as e:
        logger.llm("chat failed: %s: %s", type(e).__name__, e)
        if voice and voice_pipeline and spoken_stream_started:
            await voice_pipeline.finish_chat_tts_stream()
        err_kind = type(e).__name__
        err_detail = str(e)[:300] or err_kind
        final_text = f"{err_kind}: {err_detail}"
        yield {"type": "error", "message": final_text, "kind": err_kind, "detail": err_detail}
        yield {
            "type": "done",
            "conversation_id": conversation_id,
            "message": {
                "id": str(assistant_message_id),
                "role": "assistant",
                "content": final_text,
                "input_method": "voice" if voice else "text",
            },
            "tool_calls": [],
            "tool_results": [],
            "context_intelligence": context_intelligence,
        }
        return

    all_tool_calls = loop_result["tool_calls"]
    all_tool_results = loop_result["tool_results"]

    if loop_result["tool_rounds"]:
        for round_data in loop_result["tool_rounds"]:
            round_calls = round_data["tool_calls"]
            round_history = round_data.get("tool_results_history") or [
                _make_history_summary(r) for r in round_data["tool_results"]
            ]
            tool_assistant_msg = ChatMessage(
                conversation_id=conversation_id,
                role="assistant",
                content="",
                input_method="voice" if voice else "text",
                tool_calls=round_calls,
            )
            db.add(tool_assistant_msg)
            tool_msg = ChatMessage(
                conversation_id=conversation_id,
                role="tool",
                content="",
                tool_results=round_history,
            )
            db.add(tool_msg)

    raw_text = normalize_voice_markup(loop_result.get("final_text") or "".join(streamed_text_parts))
    if not raw_text.strip():
        blocked = (loop_result.get("blocked_reason") or "").upper()
        if blocked in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "CONTENT_FILTER"):
            raw_text = "I can't respond to that — the content was blocked by safety filters. Try rephrasing the question."
        elif blocked in ("RECITATION",):
            raw_text = "I can't respond with that exact wording — please rephrase or ask in a different way."
        elif loop_result.get("exhausted"):
            raw_text = "I ran out of steps before I could finish. Try narrowing the question or asking one part at a time."
        else:
            raw_text = "I wasn't able to finish that turn — the recovery retries didn't catch a useful answer. Please try again."
        logger.warning(
            "Chat fallback message used — rounds=%s, tool_calls=%d, blocked=%s, exhausted=%s",
            loop_result.get("rounds"), len(loop_result.get("tool_calls") or []),
            blocked or "no", bool(loop_result.get("exhausted")),
        )

    if voice:
        await _dispatch_voice_stream(force=True)
        while not event_queue.empty():
            event_type, data = event_queue.get_nowait()
            payload = _format_sse_event(event_type, data)
            if payload is not None:
                yield payload
        if voice_pipeline and spoken_stream_started:
            await voice_pipeline.finish_chat_tts_stream()
        logger.info("VOICE_RAW_MODEL_OUTPUT: %s", logger.preview(raw_text, limit=400))
        spoken_text, visible_text = split_spoken_visible(raw_text)
        logger.info("VOICE_SPOKEN: %s", logger.preview(spoken_text, limit=400))
        if vector_svc and spoken_text:
            visible = await clean_for_display(spoken_text, vector_svc)
            unspoken = await clean_for_display(extract_unspoken_text(raw_text), vector_svc)
            final_text = (visible + "\n\n" + unspoken).strip() if unspoken else visible
        else:
            spoken_display = normalize_for_tts(_strip_voice_tags(spoken_text or visible_text))
            unspoken_text = _strip_voice_tags(extract_unspoken_text(raw_text))
            final_text = spoken_display
            if unspoken_text:
                final_text = (final_text + "\n\n" + unspoken_text).strip() if final_text else unspoken_text
        logger.info("VOICE_VISIBLE: %s", logger.preview(final_text, limit=400))
        if not voice_display_streamed:
            yield {"type": "text", "text": final_text}
    else:
        spoken_text = None
        final_text = _strip_voice_tags(raw_text)

    assistant_msg = ChatMessage(
        id=assistant_message_id,
        conversation_id=conversation_id,
        role="assistant",
        content=final_text,
        spoken_content=spoken_text,
        input_method="voice" if voice else "text",
        context_intelligence=context_intelligence,
    )
    db.add(assistant_msg)
    if conversation.title is None and content:
        conversation.title = content[:settings.CHAT_CONVERSATION_TITLE_CHARS] + ("..." if len(content) > settings.CHAT_CONVERSATION_TITLE_CHARS else "")
    conversation.updated_at = datetime.now(timezone.utc)
    await db.commit()

    if context_mode == "full" and not context_intelligence:
        asyncio.create_task(_fire_context_extraction(conversation_id))

    yield {
        "type": "done",
        "conversation_id": conversation_id,
        "message": {
            "id": str(assistant_msg.id),
            "role": "assistant",
            "content": final_text,
            "input_method": "voice" if voice else "text",
            "created_at": assistant_msg.created_at.isoformat(),
        },
        "tool_calls": all_tool_calls,
        "tool_results": all_tool_results,
        "context_intelligence": context_intelligence,
    }

async def list_conversations(user_id: str, db: AsyncSession, limit: int = 20) -> list[dict]:
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id, Conversation.is_active == True)
        .order_by(desc(Conversation.updated_at))
        .limit(limit)
    )
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "title": r.title or "New conversation",
            "summary": r.summary,
            "mood": r.mood,
            "tone": r.tone,
            "is_active": r.is_active,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in rows
    ]

async def get_conversation_messages(conversation_id: str, user_id: str, db: AsyncSession) -> list[dict]:
    conv_result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    if not conv_result.scalar_one_or_none():
        raise ValueError("Conversation not found")

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.asc())
    )
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "role": "assistant" if r.role == "model" else r.role,
            "content": r.content,
            "input_method": r.input_method,
            "tool_calls": r.tool_calls,
            "tool_results": r.tool_results,
            "context_intelligence": r.context_intelligence,
            "attachments": r.attachments,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
