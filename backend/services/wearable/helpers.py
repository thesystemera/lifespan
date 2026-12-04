import uuid as _uuid
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select, tuple_ as sa_tuple
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from core.background import spawn
from db.database import async_session_maker
from models.health_record import HealthMetric
from models.integration import UserIntegration
from services import logger
from services.document_ingest import create_generated_document
from services.document_schemas import empty_extracted
from services.health_utils import extract_scalar_value, parse_iso_date
from services.integration_helpers import IntegrationRevokedError, exclusive_sync
from services.progress_hub import ProgressTracker, make_group_key
from services.wearable.oauth import wearable_access_token

WearableSyncFn = Callable[[AsyncSession, str], Awaitable[dict]]

def build_metric(user_id, metric_type, value, unit, recorded_at, source, metadata=None):
    return HealthMetric(
        user_id=user_id,
        metric_type=metric_type,
        value=extract_scalar_value(value, metric_type),
        unit=unit,
        source=source,
        recorded_at=recorded_at,
        record_metadata={"parsed_value": value, **(metadata or {})},
    )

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
        return date.fromisoformat(str(val)[:10])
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
        result = await db.execute(
            select(HealthMetric.metric_type, HealthMetric.source, HealthMetric.recorded_at)
            .where(
                HealthMetric.user_id == user_id,
                sa_tuple(HealthMetric.metric_type, HealthMetric.source, HealthMetric.recorded_at).in_(
                    [(r.metric_type, r.source, r.recorded_at) for r in batch]
                ),
            )
        )
        for row in result.all():
            existing_keys.add((row[0], row[1], row[2]))

    new_metrics = []
    for metric in metrics:
        key = (metric.metric_type, metric.source, metric.recorded_at)
        if key in existing_keys:
            continue
        existing_keys.add(key)
        new_metrics.append(metric)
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
                    **empty_extracted(),
                    "metrics": [
                        {
                            "name": metric.metric_type,
                            "value": float(metric.value),
                            "unit": metric.unit,
                            "date": metric.recorded_at.strftime("%Y-%m-%d"),
                        }
                        for metric in new_metrics
                    ],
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

def start_wearable_sync(user_id: str, integration_id: str, provider: str, sync_fn: WearableSyncFn, stage_msg: str) -> dict:
    job_id = f"{provider}_sync_{user_id}_{_uuid.uuid4().hex[:8]}"
    tracker = ProgressTracker(
        user_id, job_id, f"{provider}_sync", f"{provider.title()} sync",
        group_key=make_group_key("sync", provider),
    )

    async def _run():
        async with exclusive_sync(f"{provider}:{integration_id}", integration_id) as acquired:
            if not acquired:
                logger.integration("%s sync already running integration=%s - skipped", provider, integration_id)
                return
            try:
                await tracker.started()
                async with async_session_maker() as session:
                    integration = await session.get(UserIntegration, _uuid.UUID(integration_id))
                    if integration is None or str(integration.user_id) != str(user_id):
                        raise IntegrationRevokedError(f"{provider.title()} integration not found")
                    access_token = await wearable_access_token(session, integration)
                    await tracker.stage("Fetching", percent=25, detail={"message": stage_msg})
                    result = await sync_fn(session, access_token)
                    integration.last_synced_at = datetime.now(timezone.utc)
                    await session.commit()
                await tracker.completed({**result, "message": f"{provider.title()} sync complete"}, stage=f"{provider.title()} sync complete")
            except IntegrationRevokedError as e:
                logger.integration("%s sync aborted user=%s: %s", provider, user_id, e)
                await tracker.failed(str(e))
            except (httpx.HTTPError, OSError, ValueError, RuntimeError, SQLAlchemyError):
                logger.exception("%s sync failed for %s", provider, user_id)
                await tracker.failed(f"{provider.title()} sync failed - check token and try reconnecting")

    spawn(_run())
    return {
        "message": f"{provider.title()} sync started. Progress will appear as toast notifications.",
        "job_id": job_id,
    }
