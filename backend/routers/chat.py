import asyncio
import json
from typing import Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from models.chat import Conversation
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services import logger
from services.chat_service import send_message_stream, list_conversations, get_conversation_messages
from services.voice import get_instance

router = APIRouter(prefix="/chat", tags=["chat"])

class SendMessageRequest(BaseModel):
    conversation_id: Optional[str] = None
    content: str
    voice: bool = False
    attachments: Optional[list[dict]] = None

class MessageOut(BaseModel):
    id: str
    role: str
    content: str
    tool_calls: Optional[list] = None
    tool_results: Optional[list] = None
    context_intelligence: Optional[dict] = None
    attachments: Optional[list] = None
    created_at: Optional[str] = None

async def _chat_event_stream(
    data: SendMessageRequest,
    current_user: User,
    db: AsyncSession,
    skip_user_message: bool = False,
    force_text: bool = False,
):
    user_id = str(current_user.id)
    pipeline = get_instance("pipeline")
    voice_mode = False if force_text else data.voice or (pipeline.is_connected(user_id) if pipeline else False)
    logger.chatlog("CHAT mode=%s user=%s", "voice" if voice_mode else "text", user_id)
    para_tags_str = ""
    prior_utterances = []
    vector_svc = None
    if voice_mode:
        vector_svc = get_instance("vector")
        if vector_svc:
            para_tags_str = vector_svc.get_random_paralanguage_tags(10)
        prior_utterances = pipeline.pop_utterances(user_id) if pipeline else []
    try:
        async for event in send_message_stream(
            conversation_id=data.conversation_id,
            user_id=user_id,
            content=data.content,
            db=db,
            user=current_user,
            voice=voice_mode,
            para_tags_str=para_tags_str,
            prior_utterances=prior_utterances,
            vector_svc=vector_svc,
            voice_pipeline=pipeline,
            attachments=data.attachments,
            skip_user_message=skip_user_message,
        ):
            serialized = await asyncio.to_thread(json.dumps, event, default=str)
            yield f"data: {serialized}\n\n"

    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        logger.exception("Chat stream failed: %s", e)
        final_text = "Sorry, I'm having trouble reaching my brain right now. Give me a moment and try again."
        yield f"data: {json.dumps({'type': 'error', 'message': final_text})}\n\n"
        yield f"data: {json.dumps({'type': 'done', 'message': {'content': final_text}})}\n\n"

def _sse_response(events):
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

@router.post("/send")
async def chat_send(
    data: SendMessageRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("chat_messages")),
):
    user_id = str(current_user.id)
    result: dict = {}
    async for event in send_message_stream(
        conversation_id=data.conversation_id,
        user_id=user_id,
        content=data.content,
        db=db,
        user=current_user,
        attachments=data.attachments,
    ):
        for key in ("conversation_id", "message", "tool_calls", "tool_results", "context_intelligence", "already_spoken", "skipped_model"):
            if key in event:
                result[key] = event[key]
    if not result:
        raise HTTPException(status_code=500, detail="Chat produced no response")
    return result

@router.post("/send/stream")
async def chat_send_stream(
    data: SendMessageRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("chat_messages")),
):
    return _sse_response(_chat_event_stream(data, current_user, db))

@router.post("/conversations/{conversation_id}/continue/stream")
async def chat_continue_stream(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("chat_messages")),
):
    data = SendMessageRequest(conversation_id=str(conversation_id), content="")
    return _sse_response(_chat_event_stream(data, current_user, db, skip_user_message=True, force_text=True))

@router.get("/conversations")
async def chat_list_conversations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 20,
):
    conversations = await list_conversations(
        user_id=str(current_user.id),
        db=db,
        limit=limit,
    )
    return {"conversations": conversations}

@router.get("/conversations/{conversation_id}/messages")
async def chat_get_messages(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        messages = await get_conversation_messages(
            conversation_id=str(conversation_id),
            user_id=str(current_user.id),
            db=db,
        )
        return {"conversation_id": str(conversation_id), "messages": messages}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.delete("/conversations/{conversation_id}")
async def chat_delete_conversation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
    )
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv.is_active = False
    await db.commit()
    return {"deleted": True}
