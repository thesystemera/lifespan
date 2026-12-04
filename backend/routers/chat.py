import asyncio
import json
from contextlib import aclosing
from typing import Optional
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from db.database import async_session_maker, get_db
from models.chat import Conversation
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services import logger
from services.chat_service import find_client_message, send_message_stream, list_conversations, get_conversation_messages
from services.voice import get_instance

settings = get_settings()
router = APIRouter(prefix="/chat", tags=["chat"])

class SendMessageRequest(BaseModel):
    conversation_id: Optional[str] = None
    content: str
    voice: bool = False
    attachments: Optional[list[dict]] = None
    client_message_id: Optional[str] = Field(None, min_length=8, max_length=64)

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
            para_tags_str = await asyncio.to_thread(vector_svc.get_random_paralanguage_tags, 10)
        prior_utterances = pipeline.pop_utterances(user_id) if pipeline else []
    try:
        async with async_session_maker() as db, aclosing(send_message_stream(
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
            client_message_id=None if skip_user_message else data.client_message_id,
        )) as events:
            async for event in events:
                serialized = await asyncio.to_thread(json.dumps, event, default=str)
                yield f"data: {serialized}\n\n"

    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        logger.exception("Chat stream failed: %s", e)
        final_text = "Sorry, I'm having trouble reaching my brain right now. Give me a moment and try again."
        yield f"data: {json.dumps({'type': 'error', 'message': final_text})}\n\n"
        yield f"data: {json.dumps({'type': 'done', 'message': {'content': final_text}})}\n\n"

async def _reject_duplicate(data: SendMessageRequest, user_id: str, db: AsyncSession) -> None:
    if not data.client_message_id:
        return
    duplicate = await find_client_message(user_id, data.client_message_id, db)
    if duplicate:
        raise HTTPException(status_code=409, detail=duplicate)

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
    await _reject_duplicate(data, user_id, db)
    result: dict = {}
    async for event in send_message_stream(
        conversation_id=data.conversation_id,
        user_id=user_id,
        content=data.content,
        db=db,
        user=current_user,
        attachments=data.attachments,
        client_message_id=data.client_message_id,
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
    await _reject_duplicate(data, str(current_user.id), db)
    return _sse_response(_chat_event_stream(data, current_user))

@router.post("/conversations/{conversation_id}/continue/stream")
async def chat_continue_stream(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    _rate: None = Depends(RateLimiter("chat_messages")),
):
    data = SendMessageRequest(conversation_id=str(conversation_id), content="")
    return _sse_response(_chat_event_stream(data, current_user, skip_user_message=True, force_text=True))

@router.get("/conversations")
async def chat_list_conversations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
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
    before: Optional[UUID] = Query(None),
    limit: int = Query(settings.CHAT_MESSAGES_PAGE_LIMIT, ge=1, le=settings.CHAT_MESSAGES_PAGE_MAX),
):
    try:
        page = await get_conversation_messages(
            conversation_id=str(conversation_id),
            user_id=str(current_user.id),
            db=db,
            before=str(before) if before else None,
            limit=limit,
        )
        return {"conversation_id": str(conversation_id), **page}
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