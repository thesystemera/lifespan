import asyncio
import json
import re
from typing import Any, Callable
import numpy as np
import httpx
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import event, select, desc, tuple_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, defer
from core.config import get_settings
from core.background import spawn
from services.llm_service import LLMTask, get_system_cache
from core.user_time import format_user_time_context
from db.database import async_session_maker
from models.chat import Conversation, ChatMessage
from models.user import User
from services.chat_tools import TOOL_SCHEMAS
from services.semantic_cache import embed_text, get_embed_model
from services.chat_tool_loop import build_gemini_tools, run_tool_loop, _make_history_summary
from services.brain_context import extract_context, get_context_intelligence
from services.progress_hub import ProgressTracker, make_group_key, make_llm_activity_callback
from services.voice.text_utils import (
    extract_complete_spoken_stream_text,
    extract_unspoken_text,
    normalize_voice_markup,
    split_spoken_visible,
    strip_voice_tags as _strip_voice_tags,
    safe_display_prefix,
    clean_for_display,
)
from services import logger

settings = get_settings()

_PENDING_EMBED_IDS_KEY = "chat_service.pending_embed_message_ids"

def _needs_embedding(obj) -> bool:
    return (
        isinstance(obj, ChatMessage)
        and obj.embedding is None
        and obj.role != "tool"
        and bool((obj.content or "").strip())
    )

@event.listens_for(Session, "after_flush")
def _on_msg_flush(session, _flush_context):
    inserted = [str(obj.id) for obj in session.new if _needs_embedding(obj)]
    if inserted:
        session.info.setdefault(_PENDING_EMBED_IDS_KEY, set()).update(inserted)

@event.listens_for(Session, "after_commit")
def _on_msg_commit(session):
    ids = session.info.pop(_PENDING_EMBED_IDS_KEY, None)
    if not ids:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    for msg_id in ids:
        spawn(_embed_message(msg_id))

async def _embed_message(msg_id: str):
    try:
        model = get_embed_model()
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

            embedding = await embed_text(model, context)
            msg.embedding = embedding.astype(np.float32).tobytes()
            await db.commit()
    except (SQLAlchemyError, OSError, ValueError, RuntimeError) as e:
        logger.warning("Chat message embedding failed for %s: %s: %s", msg_id, type(e).__name__, e)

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

You have direct access to the user's health database via tools. NEVER hallucinate data. When a Context Routing Brief appears at the top of the conversation, use it as a tool-selection hint. It has read the full tool schemas, including parameter modes, enum values, and sub-options. Follow it when it matches the user's latest request; if it is clearly stale, incomplete, or conflicts with a tool schema, prefer the latest user request and the actual tool schema. Use the most specific tool and parameter mode available.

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
    action="display", type="chart", title="Selected Trends", series=[...],
    _done_with={"query_metrics": "rendered selected series as a line chart"}
  )

Worked example 3 — chained chain: `show_visual` after both prior tools, mark BOTH:
  show_visual(
    action="display", type="chart", series=[...],
    _done_with={"query_metric_types": "selected metrics already chosen", "query_metrics": "data rendered to chart"}
  )

`_done_with` is internal scaffolding — never speak about it, never reference it in your reply to the user. The system uses it to compress the prior tool's payload in your context window, saving real money on every subsequent round.

HOW YOU TALK
Warm, concise, curious, evidence-based — never diagnostic; if the data doesn't support an answer, say so. Talk like someone working a task out loud: saying what a tool is for is fine, but say each thing once. Once the request, metrics, and dates are stated, they're established — don't restate them on later steps. Each line moves forward to something new, or you stay silent and call the tool. Your closing line is the conclusion or next useful step — never a recap of the path or a description of what's already on screen.

TOOL DISCIPLINE
Every action you say you'll take must be backed by its tool call in the same turn — if anything you mentioned isn't done, call the tool now. Never end a turn by describing future actions you haven't executed.

PARALLEL TOOL CALLS — batch independent actions in ONE round
- When the user asks for multiple independent things (save several items, update several records, fetch unrelated resources), emit ALL the tool calls in a SINGLE response. Multiple function calls in one response are dispatched in parallel and cost one model round, not N.
- Only split tool calls across sequential rounds when a later call genuinely needs the RESULT of an earlier one. "I want to save magnesium, zinc, and vitamin D" = three `manage_tracked` (kind='supplements') calls in one round. "What metric types do I have, then chart the heart-related ones" = two rounds because the second call depends on the first's output.
- Default to parallel. If you find yourself making the same tool call twice in consecutive rounds with different arguments, you should have batched them.

HISTORY SCAFFOLDING — internal context, NEVER your words
Some messages in this conversation are summaries injected by the system so you can reason about earlier turns. They are not user speech. Recognise them by their prefixes:
- `[Previous assistant tool calls]: …` — JSON summary of tool calls you made on a prior turn
- `[Previous tool results summary]: …` — JSON summary of tool results from a prior turn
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



VOICE_MODE_SUFFIX = """

VOICE MODE — the user is SPEAKING to you. Your reply goes to text-to-speech.

CRITICAL — wrap every spoken segment in <spoken>...</spoken>. No markdown or lists inside spoken tags.

VISUAL ELEMENTS — tables, charts, and markdown belong outside spoken tags. Spoken tags are only for words that should become audio.

NEVER read tables or charts aloud row-by-row. Instead, verbally reference the visual and summarise the headline:
- "I've laid out your full stack in the table below — the highlights are vitamin D, magnesium, and a really solid antioxidant base."
- "Check the chart to your left — your sleep efficiency has been climbing over the last two weeks."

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
    parts = [
        "ROUTING GUIDE — a suggested tool order and parameters for this kind of request, written with placeholders for any real values. "
        "Resolve the placeholders from the user's actual data as you go and adapt freely to what the tools return:\n"
        f"{roadmap}"
    ]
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
        return {"spec": "LLM_CHAT", "needs_thinking": True, "source": "default"}
    specs = {"low": "LLM_CHAT_LOW", "high": "LLM_CHAT_HIGH"}
    level = str(context_intelligence.get("intelligence_required") or "").strip().lower()
    spec = specs.get(level, "LLM_CHAT")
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

_PUBLIC_MESSAGE_ROLES = {"user", "assistant", "boss", "tool"}

async def _cancel_pending(task: asyncio.Task) -> None:
    if task.done():
        return
    task.cancel()
    await asyncio.wait({task})

async def _get_system_cache(spec: str, voice: bool = False) -> str | None:
    system_instruction = _build_system_instruction(voice=voice)
    return await get_system_cache(
        spec,
        system_instruction,
        tools=build_gemini_tools(),
        extra=TOOL_SCHEMAS,
        display_prefix="chat_voice" if voice else "chat_text",
        task=LLMTask.CHAT_CACHE_CREATE.value,
    )

async def _message_to_content(msg: ChatMessage) -> dict | None:
    if msg.role == "tool":
        results = msg.tool_results or []
        summary = json.dumps(results, default=str, ensure_ascii=False)
        return {"role": "user", "content": f"[Previous tool results summary]: {summary}"}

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
        if not parts:
            return None
        return {"role": "assistant", "content": "\n".join(parts)}

    if msg.role == "user":
        return {"role": "user", "content": msg.content or ""}

    return None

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
    if event_type == "context_enrich":
        return {"type": "context_enrich", "context_enrich": data}
    if event_type == "tool_start":
        return {"type": "tool_start", "calls": [{"name": c["name"], "arguments": c["arguments"]} for c in data]}
    if event_type == "tool_end":
        return {"type": "tool_end", "results": [_public_tool_event_result(r) for r in data]}
    if event_type == "error":
        return {"type": "error", "message": data}
    if event_type == "restart":
        return {"type": "restart", **data}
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
    client_message_id: str | None = None,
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
        conversation = Conversation(user_id=user_id)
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
            client_message_id=client_message_id,
        )
        db.add(user_msg)
    utterance_messages = []
    try:
        for utterance in ([] if skip_user_message else (prior_utterances or [])):
            clean = _strip_voice_tags(utterance)
            if clean:
                msg = ChatMessage(conversation_id=conversation_id, role="assistant", content=clean, input_method="voice")
                db.add(msg)
                await db.flush()
                utterance_messages.append(msg)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        logger.chatlog("Duplicate client_message_id=%s in conversation=%s — turn not re-run", client_message_id, conversation_id)
        yield {"type": "error", "message": "This message was already received.", "kind": "duplicate_message"}
        return
    yield {"type": "conversation", "conversation_id": conversation_id}

    context_mode = await _context_mode_for_conversation(conversation_id, db)

    completed_by_utterance = _utterance_completes_voice_turn(content, prior_utterances) if voice and not skip_user_message else None
    if completed_by_utterance and utterance_messages:
        assistant_msg = utterance_messages[-1]
        if conversation.title is None:
            conversation.title = content[:settings.CHAT_CONVERSATION_TITLE_CHARS] + ("..." if len(content) > settings.CHAT_CONVERSATION_TITLE_CHARS else "")
        conversation.updated_at = datetime.now(timezone.utc)
        await db.commit()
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

        async def _run_enrich():
            enrich_payload = await extract_context(conversation_id, tool_catalog=_context_tool_catalog(), mode="enrich")
            if enrich_payload:
                metadata = {k: enrich_payload.get(k) for k in ("title", "summary", "mood", "tone", "domains", "entities") if enrich_payload.get(k)}
                if metadata:
                    await event_queue.put(("context_enrich", metadata))
        spawn(_run_enrich())
        try:
            while not context_task.done():
                try:
                    event_type, data = await asyncio.wait_for(event_queue.get(), timeout=0.2)
                    payload = _format_sse_event(event_type, data)
                    if payload is not None:
                        yield payload
                except asyncio.TimeoutError:
                    pass
        finally:
            await _cancel_pending(context_task)
        context_intelligence = await context_task
        await asyncio.sleep(0)
        while not event_queue.empty():
            event_type, data = event_queue.get_nowait()
            payload = _format_sse_event(event_type, data)
            if payload is not None:
                yield payload
        if context_intelligence:
            yield {"type": "context_intelligence", "context_intelligence": context_intelligence}
    elif settings.CONTEXT_INTELLIGENCE_ENABLED and context_mode == "off":
        yield {"type": "context_intelligence_skipped", "reason": "boss_suppression"}

    history_result = await db.execute(
        select(ChatMessage)
        .options(defer(ChatMessage.embedding))
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(settings.CHAT_HISTORY_LOAD_LIMIT)
    )
    history = list(reversed(history_result.scalars().all()))
    contents = []
    for msg in history:
        content = await _message_to_content(msg)
        if content:
            contents.append(content)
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
        logger.chatlog("\n".join(lines))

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

    async def _close_tts_stream():
        nonlocal spoken_stream_started
        if voice and voice_pipeline and spoken_stream_started:
            spoken_stream_started = False
            await voice_pipeline.finish_chat_tts_stream(user_id)

    async def _dispatch_voice_stream(force: bool = False):
        nonlocal spoken_streamed_len, unspoken_display_streamed_len, spoken_stream_started, voice_display_streamed
        if not voice or not voice_pipeline:
            return
        raw_so_far = _current_normalized_stream(force=force)

        spoken_fragment = None
        spoken_so_far = extract_complete_spoken_stream_text(raw_so_far, normalized=True, force=force)
        spoken_target_len = len(spoken_so_far)
        if spoken_target_len > spoken_streamed_len:
            spoken_fragment = spoken_so_far[spoken_streamed_len:spoken_target_len].strip()
            spoken_streamed_len = spoken_target_len
            if spoken_fragment:
                if not spoken_stream_started:
                    spoken_stream_started = await voice_pipeline.begin_chat_tts_stream(user_id)
                if spoken_stream_started:
                    await voice_pipeline.queue_chat_tts_fragment(user_id, spoken_fragment)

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
        if voice:
            _append_normalized_stream_chunk(text)
            await _dispatch_voice_stream()
        else:
            await event_queue.put(("text", text))

    async def _on_tool_start(calls):
        if voice and voice_pipeline:
            voice_pipeline.note_tool_activity(user_id, calls)
        await event_queue.put(("tool_start", calls))

    stream_checkpoint: dict[str, Any] = {}

    def _checkpoint_stream():
        stream_checkpoint.update(
            prefix=normalized_stream_prefix,
            tail=unflushed_stream_tail,
            spoken_len=spoken_streamed_len,
            unspoken_len=unspoken_display_streamed_len,
        )

    _checkpoint_stream()

    async def _on_tool_end(results):
        if voice and voice_pipeline:
            voice_pipeline.clear_tool_activity(user_id)
        _checkpoint_stream()
        await event_queue.put(("tool_end", results))

    async def _on_restart(info):
        nonlocal normalized_stream_prefix, unflushed_stream_tail, spoken_streamed_len, unspoken_display_streamed_len
        normalized_stream_prefix = stream_checkpoint["prefix"]
        unflushed_stream_tail = stream_checkpoint["tail"]
        spoken_streamed_len = stream_checkpoint["spoken_len"]
        unspoken_display_streamed_len = stream_checkpoint["unspoken_len"]
        await event_queue.put(("restart", info))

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

    async def _on_nested_llm_activity(evt):
        key = evt.get("activity_id") or (evt.get("tool") or "tool", evt.get("domain") or "", evt.get("task") or "")
        callback = nested_llm_callbacks.get(key)
        if callback is None:
            tool_label = str(evt.get("tool") or "tool").replace("_", " ")
            label = evt.get("label") or "Model"
            tracker = ProgressTracker(
                user_id=user_id,
                job_id=f"chat_llm_{str(key).replace(':', '_')[:48]}",
                job_type="llm",
                title=f"{label} via {tool_label}",
                group_key=make_group_key("chat", conversation_id),
            )
            await tracker.started({
                "tool": evt.get("tool"),
                "task": evt.get("task"),
                "domain": evt.get("domain"),
                "activity_id": evt.get("activity_id"),
            })
            callback = make_llm_activity_callback(tracker, complete_on_end=True)
            nested_llm_callbacks[key] = callback
        await callback(evt)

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
        on_restart=_on_restart,
    ))

    try:
        while not loop_task.done():
            try:
                event_type, data = await asyncio.wait_for(event_queue.get(), timeout=0.2)
                payload = _format_sse_event(event_type, data)
                if payload is not None:
                    yield payload
            except asyncio.TimeoutError:
                pass
    except (GeneratorExit, asyncio.CancelledError):
        await _close_tts_stream()
        raise
    finally:
        await _cancel_pending(loop_task)

    while not event_queue.empty():
        event_type, data = event_queue.get_nowait()
        payload = _format_sse_event(event_type, data)
        if payload is not None:
            yield payload

    try:
        loop_result = await loop_task
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, asyncio.TimeoutError) as e:
        logger.llm("chat failed: %s: %s", type(e).__name__, e)
        await _close_tts_stream()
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
    await db.refresh(conversation)

    if voice:
        await _dispatch_voice_stream(force=True)
        while not event_queue.empty():
            event_type, data = event_queue.get_nowait()
            payload = _format_sse_event(event_type, data)
            if payload is not None:
                yield payload
        await _close_tts_stream()

    base_ts = datetime.now(timezone.utc)
    _ts_seq = 0

    def _row_ts():
        nonlocal _ts_seq
        _ts_seq += 1
        return base_ts + timedelta(milliseconds=_ts_seq)

    async def _finalize_text(raw: str) -> tuple[str, str | None]:
        raw = normalize_voice_markup(raw or "")
        if not voice:
            return _strip_voice_tags(raw), None
        spoken_text, _ = split_spoken_visible(raw)
        spoken_display = await clean_for_display(spoken_text, vector_svc)
        unspoken_display = await clean_for_display(extract_unspoken_text(raw), vector_svc)
        display = (spoken_display + "\n\n" + unspoken_display).strip() if unspoken_display.strip() else spoken_display.strip()
        return display, (spoken_text or None)

    tool_rounds = loop_result.get("tool_rounds") or []
    last_round_assistant = None
    for round_data in tool_rounds:
        round_calls = round_data["tool_calls"]
        round_history = round_data.get("tool_results_history") or [
            _make_history_summary(r) for r in round_data["tool_results"]
        ]
        round_display, round_spoken = await _finalize_text(round_data.get("assistant_text") or "")
        round_assistant = ChatMessage(
            conversation_id=conversation_id,
            role="assistant",
            content=round_display,
            spoken_content=round_spoken,
            input_method="voice" if voice else "text",
            tool_calls=round_calls,
            created_at=_row_ts(),
        )
        db.add(round_assistant)
        last_round_assistant = round_assistant
        db.add(ChatMessage(
            conversation_id=conversation_id,
            role="tool",
            content="",
            tool_results=round_history,
            created_at=_row_ts(),
        ))

    any_round_text = any((r.get("assistant_text") or "").strip() for r in tool_rounds)
    raw_final = loop_result.get("final_text") or ""
    if not raw_final.strip() and not any_round_text:
        blocked = (loop_result.get("blocked_reason") or "").upper()
        if blocked in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "CONTENT_FILTER"):
            raw_final = "I can't respond to that — the content was blocked by safety filters. Try rephrasing the question."
        elif blocked in ("RECITATION",):
            raw_final = "I can't respond with that exact wording — please rephrase or ask in a different way."
        elif loop_result.get("exhausted"):
            raw_final = "I ran out of steps before I could finish. Try narrowing the question or asking one part at a time."
        else:
            raw_final = "I wasn't able to finish that turn — the recovery retries didn't catch a useful answer. Please try again."
        logger.warning(
            "Chat fallback message used — rounds=%s, tool_calls=%d, blocked=%s, exhausted=%s",
            loop_result.get("rounds"), len(loop_result.get("tool_calls") or []),
            blocked or "no", bool(loop_result.get("exhausted")),
        )

    final_display, final_spoken = await _finalize_text(raw_final)
    logger.chatlog("FINAL_VISIBLE: %s", logger.preview(final_display, limit=400))
    if voice and final_display and not voice_display_streamed:
        yield {"type": "text", "text": final_display}

    final_msg = None
    if final_display:
        final_msg = ChatMessage(
            id=assistant_message_id,
            conversation_id=conversation_id,
            role="assistant",
            content=final_display,
            spoken_content=final_spoken,
            input_method="voice" if voice else "text",
            context_intelligence=context_intelligence,
            created_at=_row_ts(),
        )
        db.add(final_msg)
    elif last_round_assistant is not None:
        last_round_assistant.context_intelligence = context_intelligence

    if conversation.title is None and content:
        conversation.title = content[:settings.CHAT_CONVERSATION_TITLE_CHARS] + ("..." if len(content) > settings.CHAT_CONVERSATION_TITLE_CHARS else "")
    conversation.updated_at = datetime.now(timezone.utc)
    await db.commit()

    done_msg = final_msg or last_round_assistant
    yield {
        "type": "done",
        "conversation_id": conversation_id,
        "message": {
            "id": str(done_msg.id) if done_msg is not None else str(assistant_message_id),
            "role": "assistant",
            "content": final_display,
            "input_method": "voice" if voice else "text",
            "created_at": (done_msg.created_at if done_msg is not None else base_ts).isoformat(),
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

def _public_message(r: ChatMessage) -> dict:
    return {
        "id": str(r.id),
        "role": r.role,
        "content": r.content,
        "input_method": r.input_method,
        "tool_calls": r.tool_calls,
        "tool_results": r.tool_results,
        "context_intelligence": r.context_intelligence,
        "attachments": r.attachments,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }

_TURN_START_ROLES = ("user", "boss")

async def get_conversation_messages(
    conversation_id: str,
    user_id: str,
    db: AsyncSession,
    *,
    before: str | None = None,
    limit: int = settings.CHAT_MESSAGES_PAGE_LIMIT,
) -> dict:
    conv_result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    if not conv_result.scalar_one_or_none():
        raise ValueError("Conversation not found")

    query = (
        select(ChatMessage)
        .options(defer(ChatMessage.embedding))
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role.in_(_PUBLIC_MESSAGE_ROLES),
        )
    )
    if before:
        cursor_result = await db.execute(
            select(ChatMessage.created_at, ChatMessage.id).where(
                ChatMessage.id == before,
                ChatMessage.conversation_id == conversation_id,
            )
        )
        cursor = cursor_result.one_or_none()
        if cursor is None:
            raise ValueError("Cursor message not found")
        query = query.where(tuple_(ChatMessage.created_at, ChatMessage.id) < tuple_(cursor.created_at, cursor.id))

    result = await db.execute(
        query.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(limit + 1)
    )
    rows = list(result.scalars().all())
    has_more = len(rows) > limit
    rows = list(reversed(rows[:limit]))
    if has_more:
        first_turn = next((i for i, r in enumerate(rows) if r.role in _TURN_START_ROLES), 0)
        rows = rows[first_turn:]
    return {"messages": [_public_message(r) for r in rows], "has_more": has_more}

async def find_client_message(user_id: str, client_message_id: str, db: AsyncSession) -> dict | None:
    result = await db.execute(
        select(ChatMessage.id, ChatMessage.conversation_id, ChatMessage.created_at)
        .join(Conversation, Conversation.id == ChatMessage.conversation_id)
        .where(
            Conversation.user_id == user_id,
            ChatMessage.client_message_id == client_message_id,
            ChatMessage.role == "user",
        )
        .limit(1)
    )
    original = result.one_or_none()
    if original is None:
        return None

    following = await db.execute(
        select(ChatMessage)
        .options(defer(ChatMessage.embedding))
        .where(
            ChatMessage.conversation_id == original.conversation_id,
            ChatMessage.created_at > original.created_at,
            ChatMessage.role.in_(_PUBLIC_MESSAGE_ROLES),
        )
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
    )
    reply = None
    for row in following.scalars().all():
        if row.role in _TURN_START_ROLES:
            break
        if row.role == "assistant" and (row.content or "").strip():
            reply = row
    return {
        "code": "duplicate_message",
        "conversation_id": str(original.conversation_id),
        "user_message_id": str(original.id),
        "reply": _public_message(reply) if reply is not None else None,
    }