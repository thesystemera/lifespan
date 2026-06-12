from sqlalchemy import Column, Text, Float, Integer, Index
from sqlalchemy.dialects.postgresql import JSONB, BYTEA

from db.database import Base

class AutocompleteCache(Base):
    __tablename__ = "autocomplete_cache"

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
        Index("idx_autocomplete_category", "category"),
        Index("idx_autocomplete_last_used", "category", "last_used"),
    )