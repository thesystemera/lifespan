import asyncio
import os
import time
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from models.health_record import HealthMetric
from services import logger
from services.health_utils import extract_scalar_value

settings = get_settings()

ZipPredicate = Callable[[str], bool]

def assert_zip_within_limits(entries: list[zipfile.ZipInfo]) -> None:
    if len(entries) > settings.ZIP_MAX_MEMBERS:
        raise ValueError(f"ZIP archive has too many files ({len(entries)} > {settings.ZIP_MAX_MEMBERS})")
    total = sum(info.file_size for info in entries)
    if total > settings.ZIP_MAX_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"ZIP archive expands to {total / 1024 / 1024:.0f}MB, over the "
            f"{settings.ZIP_MAX_UNCOMPRESSED_BYTES / 1024 / 1024:.0f}MB limit"
        )

def _zip_file_entries(zf: zipfile.ZipFile, predicate: ZipPredicate | None = None) -> list[zipfile.ZipInfo]:
    entries = [info for info in zf.infolist() if not info.is_dir()]
    if predicate is not None:
        entries = [info for info in entries if predicate(info.filename)]
    return entries

def _extract_zip_worker(
    zip_path: str,
    dest: str,
    progress,
    predicate: ZipPredicate | None,
) -> None:
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        archive_total = len(zf.filelist)
        entries = _zip_file_entries(zf, predicate)
        assert_zip_within_limits(entries)
        total = len(entries)
        progress("unpacking_started", {"path": dest, "total": total, "archive_total": archive_total})
        logger.upload("ZIP extract total=%d archive_total=%d dest=%s", total, archive_total, dest)
        if not entries:
            progress("unzipped", {"path": dest, "current": 0, "total": 0, "archive_total": archive_total})
            return

        last_percent = -1
        last_emit = time.monotonic()
        for idx, info in enumerate(entries, 1):
            zf.extract(info, dest)
            percent = round((idx / total) * 100)
            now = time.monotonic()
            if idx == 1 or idx == total or percent != last_percent or now - last_emit >= 1:
                last_percent = percent
                last_emit = now
                progress("unpacking_progress", {
                    "path": dest,
                    "current": idx,
                    "total": total,
                    "archive_total": archive_total,
                    "current_file": os.path.basename(info.filename),
                })
        progress("unzipped", {"path": dest, "current": total, "total": total, "archive_total": archive_total})

def _extract_zip_member_worker(
    zip_path: str,
    dest: str,
    predicate: ZipPredicate,
    progress,
) -> str:
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        archive_total = len(zf.filelist)
        match = next(iter(_zip_file_entries(zf, predicate)), None)
        if match is None:
            raise ValueError("No matching ZIP member found")
        assert_zip_within_limits([match])

        progress("unpacking_started", {"path": dest, "total": 1, "archive_total": archive_total})
        logger.upload("ZIP member extract entry=%s archive_total=%d dest=%s", match.filename, archive_total, dest)
        extracted_path = zf.extract(match, dest)
        progress("unpacking_progress", {
            "path": dest,
            "current": 1,
            "total": 1,
            "archive_total": archive_total,
            "current_file": os.path.basename(match.filename),
        })
        progress("unzipped", {"path": dest, "current": 1, "total": 1, "archive_total": archive_total})
        return extracted_path

async def extract_zip_with_progress(
    zip_path: str,
    dest: str,
    emit=None,
    stages: list[dict] | None = None,
    predicate: ZipPredicate | None = None,
) -> None:
    stages = stages if stages is not None else []
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def _progress(stage: str, detail: dict) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (stage, detail))

    def _run() -> None:
        try:
            _extract_zip_worker(zip_path, dest, _progress, predicate)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    task = asyncio.create_task(asyncio.to_thread(_run))
    while True:
        item = await queue.get()
        if item is None:
            break
        stage, detail = item
        await emit_import_stage(emit, stages, stage, detail)
    await task

async def extract_zip_member_with_progress(
    zip_path: str,
    dest: str,
    predicate,
    emit=None,
    stages: list[dict] | None = None,
) -> str:
    stages = stages if stages is not None else []
    queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def _progress(stage: str, detail: dict) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (stage, detail))

    def _run() -> str:
        try:
            return _extract_zip_member_worker(zip_path, dest, predicate, _progress)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    task = asyncio.create_task(asyncio.to_thread(_run))
    while True:
        item = await queue.get()
        if item is None:
            break
        stage, detail = item
        await emit_import_stage(emit, stages, stage, detail)
    return await task

def build_metric_insert_rows(
    records: list[dict[str, Any]],
    user_id: str,
    source_document_id: str | None,
    default_source: str,
) -> list[dict[str, Any]]:
    user_uuid = UUID(user_id)
    source_document_uuid = UUID(source_document_id) if source_document_id else None
    rows = []
    for rec in records:
        raw_value = rec.get("value")
        scalar_value = extract_scalar_value(raw_value, rec.get("metric_type", "unknown"))

        unit = rec.get("unit", "")
        if isinstance(raw_value, dict) and not unit:
            unit = "mixed"

        recorded_at = None
        if rec.get("recorded_at"):
            try:
                recorded_at = datetime.fromisoformat(rec["recorded_at"])
                if recorded_at.tzinfo is None:
                    recorded_at = recorded_at.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                pass
        if not recorded_at:
            recorded_at = datetime.now(timezone.utc)

        meta = {
            "parsed_value": raw_value,
            "parsed_unit": rec.get("unit"),
            **(rec.get("record_metadata") or {}),
        }
        if source_document_id:
            meta["_source_document_id"] = source_document_id

        rows.append({
            "user_id": user_uuid,
            "metric_type": rec.get("metric_type", "unknown"),
            "value": scalar_value,
            "unit": unit,
            "source": rec.get("source", default_source),
            "source_document_id": source_document_uuid,
            "recorded_at": recorded_at,
            "record_metadata": meta,
        })
    return rows

def filter_existing_metric_rows(
    metric_rows: list[dict[str, Any]],
    existing_rows: list[tuple],
) -> tuple[list[dict[str, Any]], int]:
    existing_keys = {
        (str(row[0]), row[1], row[2], row[3])
        for row in existing_rows
    }
    new_rows = []
    skipped = 0
    for row in metric_rows:
        key = (str(row["user_id"]), row["metric_type"], row["source"], row["recorded_at"])
        if key in existing_keys:
            skipped += 1
        else:
            new_rows.append(row)
    return new_rows, skipped

def metric_date_range(metric_rows: list[dict[str, Any]]) -> dict[str, str] | None:
    dates = [row["recorded_at"] for row in metric_rows if row.get("recorded_at")]
    if not dates:
        return None
    return {
        "from": min(dates).isoformat(),
        "to": max(dates).isoformat(),
    }

async def emit_import_stage(emit, stages: list[dict], stage: str, detail: dict | None = None):
    stages.append({"stage": stage, **(detail or {})})
    if emit:
        await emit(stage, detail or {})

async def persist_metric_rows(
    db: AsyncSession,
    user_id: str,
    source: str,
    metric_rows: list[dict[str, Any]],
    *,
    dedup: bool,
    emit=None,
    stages: list[dict] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    stages = stages if stages is not None else []
    skipped = 0
    if dedup and metric_rows:
        dates = [row["recorded_at"] for row in metric_rows if row.get("recorded_at")]
        if dates:
            min_dt = min(dates)
            max_dt = max(dates)
            await emit_import_stage(emit, stages, "dedup_started", {"row_count": len(metric_rows)})
            db_result = await db.execute(
                select(HealthMetric.user_id, HealthMetric.metric_type,
                       HealthMetric.source, HealthMetric.recorded_at)
                .where(
                    HealthMetric.user_id == user_id,
                    HealthMetric.source == source,
                    HealthMetric.recorded_at >= min_dt,
                    HealthMetric.recorded_at <= max_dt,
                )
            )
            existing_rows = await fetch_all_tuples(db_result)
            metric_rows, skipped = await run_cpu_bound(filter_existing_metric_rows, metric_rows, existing_rows)
            await emit_import_stage(emit, stages, "deduped", {"row_count": len(metric_rows), "skipped": skipped})

    if metric_rows:
        batch_size = settings.IMPORT_INSERT_BATCH_SIZE
        total_batches = (len(metric_rows) + batch_size - 1) // batch_size
        await emit_import_stage(emit, stages, "inserting_started", {"row_count": len(metric_rows), "batch_count": total_batches})
        for idx in range(0, len(metric_rows), batch_size):
            await db.execute(HealthMetric.__table__.insert(), metric_rows[idx:idx + batch_size])
            await emit_import_stage(emit, stages, "inserted_batch", {
                "current": (idx // batch_size) + 1,
                "total": total_batches,
                "row_count": min(idx + batch_size, len(metric_rows)),
            })
        await emit_import_stage(emit, stages, "inserted", {"row_count": len(metric_rows), "skipped": skipped})

    return metric_rows, skipped