import asyncio
import hashlib
import os
import uuid as _uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from models.document import HealthDocument
from models.user import User
from services import storage_service
from services import thumbnail_service
from services.document_redaction import redact_document
from services.document_processor import process_multimodal
from services.document_lifecycle import create_health_document, is_duplicate_file
from services.export_parser.fitbit import import_fitbit_zip
from services.export_parser.health_connect import import_health_connect_zip
from services.export_parser.samsung_health import import_samsung_health_zip
from services.health_utils import classify_file_ext, detect_export_format_from_bytes

settings = get_settings()

StageEmit = Callable[[str, dict], Awaitable[None]]
WearableEmit = StageEmit

_WEARABLE_IMPORTERS = {
    "samsung_health": import_samsung_health_zip,
    "fitbit": import_fitbit_zip,
    "health_connect": import_health_connect_zip,
}

async def _store_unique_document_file(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    content: bytes,
    filename: str,
) -> tuple[str, str] | None:
    file_sha256 = (await asyncio.to_thread(hashlib.sha256, content)).hexdigest()
    if await is_duplicate_file(db, user_id, file_sha256):
        return None

    file_key = await storage_service.upload_bytes(content, filename, user_id)
    return file_sha256, file_key

async def detect_wearable_export_platform(content: bytes, filename: str) -> str | None:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".db":
        return "health_connect"
    if ext != ".zip":
        return None

    platform = await asyncio.to_thread(detect_export_format_from_bytes, content)
    return platform if platform in _WEARABLE_IMPORTERS else None

def _wearable_extracted_data(
    *,
    file_sha256: str,
    platform: str,
    data: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    active_platform = data.get("platform", platform) if data else platform
    records_imported = len(data.get("metrics") or []) if data else 0
    records_skipped = data.get("skipped", 0) if data else 0
    records_raw = data.get("records_raw", 0) if data else 0
    summary = ""
    if data:
        summary = f"Imported {records_imported} metrics from {active_platform} export."
        if records_skipped:
            summary += f" Skipped {records_skipped} duplicates."

    extracted = {
        "_file_sha256": file_sha256,
        "platform": active_platform,
        "document_category": "wearable_export",
        "document_subcategory": active_platform,
        "confidence": 1.0,
        "provider": active_platform,
        "stages": data.get("stages", []) if data else [],
        "records_imported": records_imported,
        "records_skipped": records_skipped,
        "aggregated_records": records_raw,
        "date_range": data.get("date_range") if data else None,
        "summary": summary,
        "raw_summary": summary,
    }
    if error:
        extracted["error"] = error
        extracted["parse_error"] = True
    return extracted

async def ingest_document_bytes(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    content: bytes,
    filename: str,
    notes: str | None = None,
    recorded_at: datetime | None = None,
    document_type: str | None = None,
    full_name: str | None = None,
    doc_id: _uuid.UUID | None = None,
    emit: StageEmit | None = None,
    on_llm_activity: Callable[[dict], Awaitable[None]] | None = None,
    on_tool_start: Callable[[list[dict]], Awaitable[None]] | None = None,
    on_tool_end: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> HealthDocument | None:

    doc_id = doc_id or _uuid.uuid4()

    stored = await _store_unique_document_file(
        db,
        user_id=user_id,
        content=content,
        filename=filename,
    )
    if stored is None:
        return None

    file_sha256, file_key = stored

    async def _gen_thumb_early():
        try:
            await asyncio.to_thread(
                thumbnail_service.ensure_thumbnail_from_bytes,
                file_key, content, user_id, str(doc_id),
            )
        except (OSError, ValueError, RuntimeError):
            pass

    spawn(_gen_thumb_early())

    ext = os.path.splitext(filename)[1].lower()
    text = None
    images: list[tuple[bytes, str]] = []
    pdfs: list[tuple[bytes, str]] = []

    category, mime = classify_file_ext(ext)
    if category == "text":
        text = content.decode("utf-8", errors="ignore")
    elif category == "image":
        images.append((content, mime or "image/jpeg"))
    elif category == "pdf":
        pdfs.append((content, mime or "application/pdf"))

    if settings.DOCUMENT_REDACTION_ENABLED:
        name = full_name
        if not name:
            result = await db.execute(select(User.full_name).where(User.id == user_id))
            row = result.first()
            if row and row[0]:
                name = row[0]
        if name:
            if emit:
                await emit("redaction_started", {
                    "images": len(images),
                    "pdfs": len(pdfs),
                    "has_text": bool(text),
                })
            text, images, pdfs = await redact_document(
                text, images, pdfs, name,
                replacement=settings.DOCUMENT_REDACTION_REPLACEMENT_NAME,
                user_id=user_id,
                doc_id=str(doc_id) if doc_id else None,
            )
            if emit:
                await emit("redaction_completed", {
                    "images": len(images),
                    "pdfs": len(pdfs),
                    "has_text": bool(text),
                })

    if emit:
        await emit("extraction_started", {
            "images": len(images),
            "pdfs": len(pdfs),
            "text_length": len(text or ""),
        })
    try:
        extracted = await process_multimodal(
            text=text, images=images, pdfs=pdfs,
            user_id=user_id, db=db,
            on_llm_activity=on_llm_activity,
            on_tool_start=on_tool_start,
            on_tool_end=on_tool_end,
        )
    except (ValueError, RuntimeError, OSError, TimeoutError) as e:
        logger.exception("Extraction failed for document — saving without AI extraction")
        extracted = {
            "document_category": "other",
            "confidence": 0.0,
            "raw_summary": f"AI extraction unavailable: {e}",
            "_error": str(e),
            "_meta": {"extraction_failed": True},
        }
    if emit:
        await emit("extraction_completed", {})

    ai_category = extracted.get("document_category", "other") if isinstance(extracted, dict) else "other"
    confidence = extracted.get("confidence", 0) if isinstance(extracted, dict) else 0

    entity_count = 0
    if isinstance(extracted, dict):
        inner = extracted.get("extracted")
        if isinstance(inner, dict):
            for v in inner.values():
                if isinstance(v, list):
                    entity_count += len(v)

    has_any_data = bool(
        entity_count > 0
        or extracted.get("raw_summary")
        or extracted.get("provider")
        or extracted.get("document_date")
    )
    if (ai_category == "other" and (confidence < 0.3 or not has_any_data)) or (confidence == 0.0):
        extracted["_other_flag"] = True

    extracted["_file_sha256"] = file_sha256

    resolved_type = document_type if document_type and document_type != "auto" else ai_category
    if not resolved_type:
        resolved_type = "other"

    if emit:
        await emit("document_save_started", {"document_type": resolved_type})
    doc = await create_health_document(db,
        user_id=user_id,
        document_type=resolved_type,
        file_key=file_key,
        file_size=len(content),
        extracted_data=extracted,
        raw_notes=notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        doc_id=doc_id,
    )
    if emit:
        await emit("document_saved", {"document_type": resolved_type})

    return doc

async def ingest_preparsed_document_bytes(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    content: bytes,
    filename: str,
    document_type: str,
    extracted_data: dict[str, Any],
    raw_notes: str | None = None,
    recorded_at: datetime | None = None,
    doc_id: _uuid.UUID | None = None,
    document_space: str | None = None,
    directory: str | None = None,
    created_by_user_id: str | _uuid.UUID | None = None,
    title: str | None = None,
    storage_prefix: str | None = None,
) -> HealthDocument:
    file_key = await storage_service.upload_bytes(
        content,
        filename,
        storage_prefix or str(user_id),
    )
    return await create_health_document(
        db,
        user_id=user_id,
        document_type=document_type,
        file_key=file_key,
        file_size=len(content),
        extracted_data=extracted_data,
        raw_notes=raw_notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        doc_id=doc_id,
        document_space=document_space,
        directory=directory,
        created_by_user_id=created_by_user_id,
        title=title,
    )

async def create_generated_document(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    document_type: str,
    title: str,
    extracted_data: dict[str, Any],
    content_md: str | None = None,
    raw_notes: str | None = None,
    recorded_at: datetime | None = None,
    doc_id: _uuid.UUID | None = None,
    document_space: str | None = None,
    directory: str | None = None,
    created_by_user_id: str | _uuid.UUID | None = None,
    storage_prefix: str | None = None,
) -> HealthDocument:
    summary = extracted_data.get("raw_summary") or title
    content = content_md or f"# {title}\n\n{summary}"
    return await ingest_preparsed_document_bytes(
        db,
        user_id=user_id,
        content=content.encode("utf-8"),
        filename=f"{document_type}.md",
        document_type=document_type,
        extracted_data=extracted_data,
        raw_notes=raw_notes,
        recorded_at=recorded_at,
        doc_id=doc_id,
        document_space=document_space,
        directory=directory,
        created_by_user_id=created_by_user_id,
        title=title,
        storage_prefix=storage_prefix or f"{user_id}/generated",
    )

async def ingest_wearable_export_bytes(
    db: AsyncSession,
    *,
    user_id: str,
    content: bytes,
    filename: str,
    notes: str | None = None,
    recorded_at: datetime | None = None,
    platform: str | None = None,
    emit: WearableEmit | None = None,
    doc_id: _uuid.UUID | None = None,
    raise_parse_errors: bool = True,
) -> tuple[HealthDocument | None, dict[str, Any] | None]:
    doc_id = doc_id or _uuid.uuid4()
    platform = platform or await detect_wearable_export_platform(content, filename)
    importer = _WEARABLE_IMPORTERS.get(platform or "")
    if platform is None or importer is None:
        supported = ", ".join(sorted(_WEARABLE_IMPORTERS))
        raise ValueError(f"Could not detect export format. Supported: {supported}.")

    stored = await _store_unique_document_file(
        db,
        user_id=user_id,
        content=content,
        filename=filename,
    )
    if stored is None:
        return None, None

    file_sha256, file_key = stored
    doc = await create_health_document(db,
        user_id=user_id,
        document_type="wearable_export",
        file_key=file_key,
        file_size=len(content),
        extracted_data=_wearable_extracted_data(file_sha256=file_sha256, platform=platform),
        raw_notes=notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        doc_id=doc_id,
    )
    await db.flush()

    try:
        data = await importer(
            content, str(user_id), db, emit=emit, dedup=True,
            source_document_id=str(doc_id),
        )
    except (ValueError, OSError, RuntimeError) as exc:
        doc.extracted_data = _wearable_extracted_data(
            file_sha256=file_sha256,
            platform=platform,
            error=str(exc),
        )
        if raise_parse_errors:
            raise
        return doc, {
            "platform": platform,
            "stages": [],
            "records_raw": 0,
            "metrics": [],
            "skipped": 0,
            "date_range": None,
            "error": str(exc),
        }

    doc.extracted_data = _wearable_extracted_data(
        file_sha256=file_sha256,
        platform=platform,
        data=data,
    )
    return doc, data