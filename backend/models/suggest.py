from sqlalchemy import Column, Text, Float, Integer, Index
from sqlalchemy.dialects.postgresql import JSONB, BYTEA

from db.database import Base

class SuggestCache(Base):
    __tablename__ = "suggest_cache"

    query_hash = Column(Text, primary_key=True)
    query_text = Column(Text, nullable=False)
    category = Column(Text, nullable=False, index=True)
    embedding = Column(BYTEA, nullable=True)
    suggestions = Column(JSONB, nullable=False)
    source = Column(Text, nullable=True)
    created_at = Column(Float, nullable=False)
    times_reused = Column(Integer, default=0)
    last_used = Column(Float, nullable=False)

    __table_args__ = (
        Index("idx_suggest_category", "category"),
        Index("idx_suggest_last_used", "category", "last_used"),
    )