import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Text, ForeignKey, Index, Boolean, Integer
from sqlalchemy.dialects.postgresql import UUID, JSONB

from db.database import Base

class UserIntegration(Base):
    __tablename__ = "user_integrations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(Text, nullable=False)
    access_token_encrypted = Column(Text, nullable=True)
    refresh_token_encrypted = Column(Text, nullable=True)
    token_expiry = Column(DateTime(timezone=True), nullable=True)
    scope = Column(Text, nullable=True)
    account_email = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    sync_locked_until = Column(DateTime(timezone=True), nullable=True)
    connected_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_integration_user_provider", "user_id", "provider"),
    )

class EmailSearchProfile(Base):
    __tablename__ = "email_search_profiles"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    display_name = Column(Text, nullable=False)
    query = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_search_profile_user", "user_id", "is_active"),
        Index("idx_search_profile_user_query", "user_id", "query", unique=True),
    )

class DriveSearchProfile(Base):
    __tablename__ = "drive_search_profiles"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    display_name = Column(Text, nullable=False)
    query = Column(Text, nullable=False)
    folder_id = Column(Text, nullable=True)
    folder_name = Column(Text, nullable=True)
    full_text = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_drive_profile_user", "user_id", "is_active"),
        Index("idx_drive_profile_user_query", "user_id", "query", "folder_id", unique=True, postgresql_nulls_not_distinct=True),
    )

class CalendarEventArchive(Base):
    __tablename__ = "calendar_event_archives"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    integration_id = Column(UUID(as_uuid=True), ForeignKey("user_integrations.id", ondelete="SET NULL"), nullable=True, index=True)
    calendar_id = Column(Text, nullable=False)
    calendar_summary = Column(Text, nullable=True)
    google_event_id = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    location = Column(Text, nullable=True)
    start_at = Column(DateTime(timezone=True), nullable=False)
    end_at = Column(DateTime(timezone=True), nullable=True)
    all_day = Column(Boolean, default=False)
    status = Column(Text, nullable=True)
    organizer_email = Column(Text, nullable=True)
    attendees_count = Column(Integer, default=0)
    html_link = Column(Text, nullable=True)
    is_health_related = Column(Boolean, default=False)
    event_type = Column(Text, default="calendar_event")
    raw_event = Column(JSONB, nullable=True)
    synced_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_calendar_event_user_start", "user_id", "start_at"),
        Index("idx_calendar_event_user_google", "user_id", "calendar_id", "google_event_id", unique=True),
    )

class CalendarSyncState(Base):
    __tablename__ = "calendar_sync_states"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    integration_id = Column(UUID(as_uuid=True), ForeignKey("user_integrations.id", ondelete="CASCADE"), nullable=False, index=True)
    calendar_id = Column(Text, nullable=False)
    sync_token = Column(Text, nullable=True)
    page_token = Column(Text, nullable=True)
    window_min = Column(DateTime(timezone=True), nullable=True)
    window_max = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_calendar_sync_state_calendar", "integration_id", "calendar_id", unique=True),
    )

class EmailArchive(Base):
    __tablename__ = "email_archives"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    gmail_message_id = Column(Text, nullable=False)
    thread_id = Column(Text, nullable=True)
    from_address = Column(Text, nullable=True)
    subject = Column(Text, nullable=True)
    date = Column(DateTime(timezone=True), nullable=True)
    markdown = Column(Text, nullable=False)
    attachment_count = Column(Integer, default=0)
    attachment_names = Column(JSONB, nullable=True)
    ai_extracted = Column(JSONB, nullable=True)
    ai_processed_at = Column(DateTime(timezone=True), nullable=True)
    content_hash = Column(Text, nullable=True)
    source = Column(Text, default="gmail")
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_email_user_msg", "user_id", "gmail_message_id", unique=True),
        Index("idx_email_user_date", "user_id", "date"),
        Index("idx_email_unprocessed", "user_id", "ai_processed_at"),
        Index("idx_email_user_hash", "user_id", "content_hash"),
    )