import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Text, Float, Integer, ForeignKey, Index, Boolean
from sqlalchemy.dialects.postgresql import UUID, JSONB, BYTEA

from db.database import Base

class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    mood = Column(Text, nullable=True)
    tone = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_conversation_user_active", "user_id", "is_active", "updated_at"),
    )

class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(Text, nullable=False)
    content = Column(Text, nullable=False)
    spoken_content = Column(Text, nullable=True)
    input_method = Column(Text, nullable=True)
    tool_calls = Column(JSONB, nullable=True)
    tool_results = Column(JSONB, nullable=True)
    context_intelligence = Column(JSONB, nullable=True)
    attachments = Column(JSONB, nullable=True)
    client_message_id = Column(Text, nullable=True)
    embedding = Column(BYTEA, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_chat_msg_conversation", "conversation_id", "created_at"),
        Index("uq_chat_msg_client_id", "conversation_id", "client_message_id", unique=True),
    )

class ContextCache(Base):
    __tablename__ = "context_cache"

    context_hash = Column(Text, primary_key=True)
    context_text = Column(Text, nullable=False)
    embedding = Column(BYTEA, nullable=True)
    payload = Column(JSONB, nullable=False)
    source = Column(Text, nullable=True)
    created_at = Column(Float, nullable=False)
    times_reused = Column(Integer, default=0)
    last_used = Column(Float, nullable=False)

    __table_args__ = (
        Index("idx_context_cache_last_used", "last_used"),
    )