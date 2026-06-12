import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Integer, Numeric, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID

from db.database import Base


class ProcurementProduct(Base):
    __tablename__ = "procurement_products"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider = Column(Text, nullable=False)
    provider_product_id = Column(Text, nullable=False)
    locale = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    brand = Column(Text, nullable=True)
    canonical_url = Column(Text, nullable=True)
    image_url = Column(Text, nullable=True)
    price_amount = Column(Numeric, nullable=True)
    currency = Column(Text, nullable=True)
    serving_count = Column(Integer, nullable=True)
    serving_unit = Column(Text, nullable=True)
    dose_amount_mg = Column(Numeric, nullable=True)
    dose_unit = Column(Text, nullable=True)
    product_form = Column(Text, nullable=True)
    forms = Column(JSONB, nullable=True)
    ingredients = Column(JSONB, nullable=True)
    availability = Column(Text, nullable=True)
    rating = Column(Float, nullable=True)
    review_count = Column(Integer, nullable=True)
    raw_data = Column(JSONB, nullable=True)
    detail_data = Column(JSONB, nullable=True)
    search_queries = Column(JSONB, nullable=True)
    scraped_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    detail_scraped_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint("provider", "provider_product_id", "locale", name="uq_procurement_product_provider_locale"),
        Index("idx_procurement_product_provider", "provider", "provider_product_id"),
        Index("idx_procurement_product_locale", "provider", "locale"),
    )


class ProcurementSearchCache(Base):
    __tablename__ = "procurement_search_cache"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider = Column(Text, nullable=False)
    locale = Column(Text, nullable=False)
    query = Column(Text, nullable=False)
    query_key = Column(Text, nullable=False)
    status = Column(Text, nullable=False)
    product_ids = Column(JSONB, nullable=True)
    raw_data = Column(JSONB, nullable=True)
    error = Column(Text, nullable=True)
    fetched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        UniqueConstraint("provider", "locale", "query_key", name="uq_procurement_search_provider_locale_query"),
        Index("idx_procurement_search_expiry", "provider", "locale", "expires_at"),
    )


class ProcurementRecommendation(Base):
    __tablename__ = "procurement_recommendations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = Column(UUID(as_uuid=True), ForeignKey("procurement_products.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(Text, nullable=False, default="active")
    source = Column(Text, nullable=True)
    supplement_name = Column(Text, nullable=False)
    canonical_name = Column(Text, nullable=True)
    canonical_key = Column(Text, nullable=True)
    requested_form = Column(Text, nullable=True)
    locale = Column(Text, nullable=False)
    reason = Column(Text, nullable=True)
    ranking_snapshot = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_procurement_recommendation_user_status", "user_id", "status", "created_at"),
        Index("idx_procurement_recommendation_user_canonical", "user_id", "canonical_key", "status"),
    )
