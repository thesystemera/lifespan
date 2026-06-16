import asyncio
from core.background import spawn
import hashlib
import base64
from collections.abc import Awaitable, Callable
from typing import Any
import os
import uuid as _uuid
from datetime import date, datetime, timezone
from sqlalchemy import select, tuple_ as sa_tuple
from db.database import async_session_maker
from models.health_record import HealthMetric
from services.document_ingest import create_generated_document
from services.processing_hub import ProgressTracker, make_group_key
from services.health_utils import parse_iso_date
from services import logger

def generate_pkce():
    code_verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge

def build_metric(user_id, metric_type, value, unit, recorded_at, source, metadata=None):
    return HealthMetric(
        user_id=user_id,
        metric_type=metric_type,
        value=scalar_value(value),
        unit=unit,
        source=source,
        recorded_at=recorded_at,
        record_metadata={"parsed_value": value, **(metadata or {})},
    )

def scalar_value(value):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        first = next((v for v in value.values() if isinstance(v, (int, float))), 0)
        return float(first)
    return 0.0

def to_float(val):
    try:
        return float(val) if val is not None else None
    except (ValueError, TypeError):
        return None

def parse_iso_time(val):
    if not val:
        return None
    try:
        return parse_iso_date(val)
    except (ValueError, TypeError):
        return None

def parse_date(val):
    if not val:
        return None
    try:
        return date.fromisoformat(str(val))
    except (ValueError, TypeError):
        return None

def day_start(d):
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)

async def dedup_and_insert_metrics(db, user_id, _source, metrics):
    skipped = 0
    if not metrics:
        return skipped

    existing_keys = set()
    batch_size = 500
    for i in range(0, len(metrics), batch_size):
        batch = metrics[i:i + batch_size]
        keys = [(user_id, r.metric_type, r.source, r.recorded_at) for r in batch]
        result = await db.execute(
            select(HealthMetric.user_id, HealthMetric.metric_type,
                   HealthMetric.source, HealthMetric.recorded_at)
            .where(
                HealthMetric.user_id == user_id,
                sa_tuple(HealthMetric.metric_type, HealthMetric.source,
                         HealthMetric.recorded_at).in_(
                    [(mt, src, ts) for _, mt, src, ts in keys]
                ),
            )
        )
        for row in result.all():
            existing_keys.add((str(row[0]), row[1], row[2], row[3]))

    new_metrics = [r for r in metrics if (r.user_id, r.metric_type, r.source, r.recorded_at) not in existing_keys]
    skipped = len(metrics) - len(new_metrics)
    if new_metrics:
        recorded_at = datetime.now(timezone.utc)
        doc = await create_generated_document(db,
            user_id=user_id,
            document_type="wearable_sync",
            title=f"{_source.title()} Wearable Sync",
            extracted_data={
                "document_category": "wearable_sync",
                "document_subcategory": _source,
                "document_date": recorded_at.strftime("%Y-%m-%d"),
                "confidence": 1.0,
                "provider": _source,
                "raw_summary": f"Synced {len(new_metrics)} readings from {_source}.",
                "extracted": {
                    "metrics": [
                        {
                            "name": metric.metric_type,
                            "value": float(metric.value),
                            "unit": metric.unit,
                            "date": metric.recorded_at.strftime("%Y-%m-%d"),
                        }
                        for metric in new_metrics
                    ],
                    "supplements": [],
                    "medications": [],
                    "diagnoses": [],
                    "appointments": [],
                    "recommendations": [],
                    "contacts": [],
                    "orders": [],
                },
                "_meta": {"source": _source, "projection_created": True},
            },
            content_md=f"# {_source.title()} Wearable Sync\n\nSynced {len(new_metrics)} readings from {_source}.",
            recorded_at=recorded_at,
        )
        await db.flush()
        for metric in new_metrics:
            metric.source_document_id = doc.id
            metric.record_metadata = {
                **(metric.record_metadata or {}),
                "document_id": str(doc.id),
                "_source_document_id": str(doc.id),
            }
        db.add_all(new_metrics)
        await db.commit()

    return skipped

def start_wearable_sync(user_id, provider, sync_fn: Callable[..., Awaitable[Any]], stage_msg):
    job_id = f"{provider}_sync_{user_id}_{_uuid.uuid4().hex[:8]}"
    tracker = ProgressTracker(
        user_id, job_id, f"{provider}_sync", f"{provider.title()} sync",
        group_key=make_group_key("sync", provider),
    )

    async def _run():
        try:
            await tracker.started()
            async with async_session_maker() as session:
                await tracker.stage("Fetching", percent=25, detail={"message": stage_msg})
                result = await sync_fn(session)  # type: ignore[call-arg]
            payload = result if isinstance(result, dict) else {"result": result}
            await tracker.completed({**payload, "message": f"{provider.title()} sync complete"}, stage=f"{provider.title()} sync complete")
        except (OSError, ValueError, RuntimeError):
            logger.exception("%s sync failed for %s", provider, user_id)
            await tracker.failed(f"{provider.title()} sync failed — check token and try reconnecting")

    spawn(_run())
    return {
        "message": f"{provider.title()} sync started. Progress will appear as toast notifications.",
        "job_id": job_id,
    }
