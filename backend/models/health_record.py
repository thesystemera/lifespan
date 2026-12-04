import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, Integer, Numeric, Float, DateTime, Text, ForeignKey, Index
from sqlalchemy.dialects.postgresql import UUID, JSONB, BYTEA

from db.database import Base

class HealthMetric(Base):
    __tablename__ = "health_metrics"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    metric_type = Column(Text, nullable=False)
    value = Column(Numeric, nullable=False)
    unit = Column(Text, nullable=True)
    source = Column(Text, nullable=True)
    source_document_id = Column(UUID(as_uuid=True), ForeignKey("health_documents.id", ondelete="CASCADE"), nullable=True, index=True)
    recorded_at = Column(DateTime(timezone=True), nullable=False)
    record_metadata = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_metrics_user_time", "user_id", "recorded_at"),
        Index("idx_metrics_type", "user_id", "metric_type", "recorded_at"),
    )

class SupplementStack(Base):
    __tablename__ = "supplement_stack"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    supplement_name = Column(Text, nullable=False)
    canonical_name = Column(Text, nullable=True)
    canonical_key = Column(Text, nullable=True)
    source_document_id = Column(UUID(as_uuid=True), ForeignKey("health_documents.id", ondelete="CASCADE"), nullable=True, index=True)
    brand = Column(Text, nullable=True)
    form = Column(Text, nullable=True)
    delivery_format = Column(Text, nullable=True)
    dose_mg = Column(Numeric, nullable=True)
    ingredients = Column(JSONB, nullable=True)
    frequency = Column(Text, nullable=True)
    quantity = Column(Integer, nullable=True)
    purchase_date = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    stopped_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    field_provenance = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_stack_user_active", "user_id", "stopped_at"),
        Index("idx_stack_user_canonical", "user_id", "canonical_key", "stopped_at"),
    )

class MetricNorm(Base):
    __tablename__ = "metric_norms"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    metric_type = Column(Text, nullable=False, index=True)
    age_bracket = Column(Text, nullable=True, index=True)
    sex = Column(Text, nullable=True)
    percentiles = Column(JSONB, nullable=False)
    optimal_range = Column(Text, nullable=True)
    unit = Column(Text, nullable=True)
    source = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    direction = Column(Text, nullable=True)
    conversions = Column(JSONB, nullable=True)
    aliases = Column(JSONB, nullable=True)
    researched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_norms_unique", "metric_type", "age_bracket", "sex", unique=True),
    )

class ScheduledJobRun(Base):
    __tablename__ = "scheduled_job_runs"

    name = Column(Text, primary_key=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_status = Column(Text, nullable=True)
    last_error = Column(Text, nullable=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

class SupplementResearch(Base):
    __tablename__ = "supplement_research"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    canonical_name = Column(Text, nullable=False, unique=True, index=True)
    aliases = Column(JSONB, nullable=True)
    alias_keys = Column(JSONB, nullable=True)
    scientific_rating = Column(Text, nullable=True)
    quick_summary = Column(Text, nullable=True)
    benefits = Column(JSONB, nullable=True)
    formulations = Column(JSONB, nullable=True)
    mechanism = Column(Text, nullable=True)
    typical_dosage = Column(Text, nullable=True)
    dosage_tiers = Column(JSONB, nullable=True)
    practical_protocol = Column(JSONB, nullable=True)
    safety = Column(Text, nullable=True)
    interactions = Column(Text, nullable=True)
    research_quality = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    sources = Column(JSONB, nullable=True)
    researched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_supplement_research_alias_keys", "alias_keys", postgresql_using="gin"),
    )

class MedicationResearch(Base):
    __tablename__ = "medication_research"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    canonical_name = Column(Text, nullable=False, unique=True, index=True)
    aliases = Column(JSONB, nullable=True)
    alias_keys = Column(JSONB, nullable=True)
    scientific_rating = Column(Text, nullable=True)
    quick_summary = Column(Text, nullable=True)
    benefits = Column(JSONB, nullable=True)
    formulations = Column(JSONB, nullable=True)
    mechanism = Column(Text, nullable=True)
    typical_dosage = Column(Text, nullable=True)
    safety = Column(Text, nullable=True)
    interactions = Column(Text, nullable=True)
    research_quality = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    sources = Column(JSONB, nullable=True)
    researched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_medication_research_alias_keys", "alias_keys", postgresql_using="gin"),
    )

class DiagnosisResearch(Base):
    __tablename__ = "diagnosis_research"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    canonical_name = Column(Text, nullable=False, unique=True, index=True)
    aliases = Column(JSONB, nullable=True)
    alias_keys = Column(JSONB, nullable=True)
    scientific_rating = Column(Text, nullable=True)
    quick_summary = Column(Text, nullable=True)
    benefits = Column(JSONB, nullable=True)
    formulations = Column(JSONB, nullable=True)
    mechanism = Column(Text, nullable=True)
    typical_dosage = Column(Text, nullable=True)
    safety = Column(Text, nullable=True)
    interactions = Column(Text, nullable=True)
    research_quality = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    sources = Column(JSONB, nullable=True)
    researched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_diagnosis_research_alias_keys", "alias_keys", postgresql_using="gin"),
    )

class MedicationStack(Base):
    __tablename__ = "medication_stack"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    medication_name = Column(Text, nullable=False)
    canonical_name = Column(Text, nullable=True)
    canonical_key = Column(Text, nullable=True)
    source_document_id = Column(UUID(as_uuid=True), ForeignKey("health_documents.id", ondelete="CASCADE"), nullable=True, index=True)
    brand = Column(Text, nullable=True)
    form = Column(Text, nullable=True)
    delivery_format = Column(Text, nullable=True)
    dose_mg = Column(Numeric, nullable=True)
    ingredients = Column(JSONB, nullable=True)
    frequency = Column(Text, nullable=True)
    quantity = Column(Integer, nullable=True)
    purchase_date = Column(DateTime(timezone=True), nullable=True)
    prescriber = Column(Text, nullable=True)
    prescribed_dose = Column(Text, nullable=True)
    reason = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    stopped_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    field_provenance = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_med_user_active", "user_id", "stopped_at"),
        Index("idx_med_user_canonical", "user_id", "canonical_key", "stopped_at"),
    )

class DiagnosisList(Base):
    __tablename__ = "diagnosis_list"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    diagnosis_name = Column(Text, nullable=False)
    canonical_name = Column(Text, nullable=True)
    canonical_key = Column(Text, nullable=True)
    source_document_id = Column(UUID(as_uuid=True), ForeignKey("health_documents.id", ondelete="CASCADE"), nullable=True, index=True)
    diagnosed_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(Text, nullable=True)
    severity = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    field_provenance = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_diag_user_status", "user_id", "status"),
        Index("idx_diag_user_canonical", "user_id", "canonical_key", "status"),
    )

class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    week_start = Column(DateTime(timezone=True), nullable=False)
    summary_text = Column(Text, nullable=False)
    metric_types = Column(JSONB, nullable=True)
    embedding = Column(BYTEA, nullable=True)
    distance_from_baseline = Column(Float, nullable=True)
    flags = Column(JSONB, nullable=True)
    similar_to = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("idx_snapshot_user_week", "user_id", "week_start", unique=True),
    )