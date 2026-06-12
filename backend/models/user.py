import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Text, Index
from sqlalchemy.dialects.postgresql import UUID

from db.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(Text, unique=True, nullable=False, index=True)
    password_hash = Column(Text, nullable=False)
    full_name = Column(Text, nullable=True)
    profile_picture_url = Column(Text, nullable=True)
    timezone = Column(Text, nullable=True)
    locale = Column(Text, nullable=True)
    country_code = Column(Text, nullable=True)
    region = Column(Text, nullable=True)
    city = Column(Text, nullable=True)
    location_label = Column(Text, nullable=True)
    tier = Column(Text, nullable=True, default="free")
    stripe_customer_id = Column(Text, nullable=True, unique=True)
    token_version = Column(Text, nullable=True, default=None)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_user_stripe", "stripe_customer_id"),
    )
