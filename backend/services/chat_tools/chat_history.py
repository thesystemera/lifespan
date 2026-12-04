import asyncio

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from models.chat import ChatMessage, Conversation
from services.semantic_cache import embed_text, get_embed_model

from .helpers import SORT_VALUES, apply_sort

_settings = get_settings()

HISTORY_SCHEMAS = [
    {
        "name": "query_chat_history",
        "cost": "low",
        "description": "Read chat history. Omit conversation_id and search to list recent conversations. Pass conversation_id to fetch messages. Pass search for semantic search across all chat messages.",
        "parameters": {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "Optional conversation UUID to fetch messages for."
                },
                "search": {
                    "type": "string",
                    "description": "Optional natural language search query, e.g. 'thyroid blood work' or 'sleep quality complaints'."
                },
                "limit": {
                    "type": "integer",
                    "description": "Max conversations or search results. Default 10."
                },
                "sort": {
                    "type": "string",
                    "enum": SORT_VALUES,
                    "description": "Sort order for conversation list mode. Default 'recent' (newest first)."
                }
            },
            "required": []
        }
    },
]

def _result_limit(args: dict) -> int:
    try:
        return max(1, min(int(args.get("limit") or 10), 100))
    except (TypeError, ValueError):
        return 10

async def _list_conversations(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    q = (
        select(Conversation)
        .where(Conversation.user_id == user_id, Conversation.is_active == True)
    )
    q = apply_sort(q, args.get("sort", "recent"), Conversation.updated_at, Conversation.title).limit(_result_limit(args))
    convos = (await db.execute(q)).scalars().all()
    conv_ids = [c.id for c in convos]
    if not conv_ids:
        return []

    counts = dict((await db.execute(
        select(ChatMessage.conversation_id, func.count())
        .where(ChatMessage.conversation_id.in_(conv_ids))
        .group_by(ChatMessage.conversation_id)
    )).all())
    previews = dict((await db.execute(
        select(ChatMessage.conversation_id, func.left(ChatMessage.content, 200))
        .where(ChatMessage.conversation_id.in_(conv_ids))
        .distinct(ChatMessage.conversation_id)
        .order_by(ChatMessage.conversation_id, ChatMessage.created_at.desc())
    )).all())

    return [{
        "id": str(c.id),
        "title": c.title or "Untitled",
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        "messages_count": counts.get(c.id, 0),
        "last_message_preview": previews.get(c.id) or "",
    } for c in convos]

async def _get_messages(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    conv_id = args["conversation_id"]
    conv = (await db.execute(
        select(Conversation).where(Conversation.id == conv_id, Conversation.user_id == user_id)
    )).scalar_one_or_none()
    if not conv:
        return {"error": "Conversation not found"}

    q = (
        select(ChatMessage.role, ChatMessage.content, ChatMessage.tool_calls, ChatMessage.created_at)
        .where(ChatMessage.conversation_id == conv_id)
        .order_by(ChatMessage.created_at.asc())
    )
    messages = (await db.execute(q)).all()

    return [{
        "role": m.role,
        "content": m.content,
        "tool_calls": m.tool_calls,
        "created_at": m.created_at.isoformat() if m.created_at else None,
    } for m in messages]

async def _search_messages(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = args["search"]
    limit = _result_limit(args)

    model = get_embed_model()
    if model is None:
        return [{"error": "Embedding model not available"}]

    query_embedding = await embed_text(model, query)

    sub = select(Conversation.id).where(Conversation.user_id == user_id)
    messages = (await db.execute(
        select(
            ChatMessage.id, ChatMessage.conversation_id, ChatMessage.role,
            ChatMessage.content, ChatMessage.created_at, ChatMessage.embedding,
        )
        .where(
            ChatMessage.embedding.isnot(None),
            ChatMessage.conversation_id.in_(sub),
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(_settings.CHAT_HISTORY_SEARCH_LIMIT)
    )).all()

    if not messages:
        return [{"results": [], "query": query,
                 "note": "No embedded messages yet. Embeddings are generated asynchronously - try again shortly."}]

    def _score_batch():
        scored = []
        query_vec = np.array(query_embedding, dtype=np.float32)
        for msg in messages:
            if msg.embedding is None:
                continue
            msg_vec = np.frombuffer(msg.embedding, dtype=np.float32)
            if msg_vec.shape != query_vec.shape:
                continue
            sim = float(np.dot(query_vec, msg_vec))
            scored.append((sim, msg))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:limit]

    top = await asyncio.to_thread(_score_batch)

    seen_convos = set()
    results = []
    for sim, msg in top:
        cid = str(msg.conversation_id)
        results.append({
            "message_id": str(msg.id),
            "conversation_id": cid,
            "role": msg.role,
            "content_snippet": (msg.content or "")[:300],
            "timestamp": msg.created_at.isoformat() if msg.created_at else None,
            "similarity": round(sim, 4),
            "same_conversation_as_previous": cid in seen_convos,
        })
        seen_convos.add(cid)

    return [{"results": results, "query": query, "total_scanned": len(messages)}]

async def _query_chat_history(args: dict, user_id: str, db: AsyncSession):
    if args.get("search"):
        return await _search_messages(args, user_id, db)
    if args.get("conversation_id"):
        return await _get_messages(args, user_id, db)
    return await _list_conversations(args, user_id, db)

HISTORY_HANDLERS = {
    "query_chat_history": _query_chat_history,
}