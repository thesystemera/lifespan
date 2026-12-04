import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, BigInteger, DateTime, Text, ForeignKey, Index
from sqlalchemy.dialects.postgresql import UUID, JSONB

from db.database import Base

class HealthDocument(Base):
    __tablename__ = "health_documents"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    document_space = Column(Text, nullable=False, index=True)
    directory = Column(Text, nullable=False, index=True)
    title = Column(Text, nullable=True)
    document_type = Column(Text, nullable=False)
    file_key = Column(Text, nullable=False)
    file_size = Column(BigInteger, nullable=True)
    file_sha256 = Column(Text, nullable=True)
    external_id = Column(Text, nullable=True)
    permissions = Column(JSONB, nullable=False)
    extracted_data = Column(JSONB, nullable=True)
    raw_notes = Column(Text, nullable=True)
    recorded_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_docs_user_time", "user_id", "recorded_at"),
        Index("idx_docs_user_type", "user_id", "document_type"),
        Index("idx_docs_space_directory", "document_space", "directory"),
        Index("idx_docs_user_file_sha256", "user_id", "file_sha256"),
        Index("idx_docs_user_external_id", "user_id", "external_id"),
    )