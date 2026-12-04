import asyncio
import hashlib
import os
import uuid as _uuid
import zipfile
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.background import spawn
from models.document import HealthDocument
from models.user import User
from services import storage_service
from services import thumbnail_service
from services import logger
from services.document_redaction import RedactionFailed, RedactionProfile, redact_document, redact_text
from services.document_processor import empty_extraction, process_multimodal
from services.document_lifecycle import (
    create_health_document,
    delete_document_projections,
    is_duplicate_file,
    on_document_created,
)
from services.document_schemas import BASE_CATEGORIES
from services.export_parser.fitbit import import_fitbit_zip
from services.export_parser.health_connect import import_health_connect_zip
from services.export_parser.samsung_health import import_samsung_health_zip
from services.export_parser.wearable_import import assert_zip_within_limits
from services.health_utils import classify_file_ext, detect_export_format_from_path, parse_optional_float

settings = get_settings()

StageEmit = Callable[[str, dict], Awaitable[None]]
WearableEmit = StageEmit

_WEARABLE_IMPORTERS = {
    "samsung_health": import_samsung_health_zip,
    "fitbit": import_fitbit_zip,
    "health_connect": import_health_connect_zip,
}

async def _claim_unique_file(db: AsyncSession, user_id: str | _uuid.UUID, file_sha256: str) -> bool:
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"document_sha256:{user_id}:{file_sha256}"))))
    return not await is_duplicate_file(db, user_id, file_sha256)

async def _store_unique_document_bytes(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    content: bytes,
    filename: str,
    file_sha256: str | None = None,
) -> tuple[str, str] | None:
    file_sha256 = file_sha256 or (await asyncio.to_thread(hashlib.sha256, content)).hexdigest()
    if not await _claim_unique_file(db, user_id, file_sha256):
        return None
    file_key = await storage_service.upload_bytes(content, filename, user_id)
    return file_sha256, file_key

def _check_export_archive(path: str) -> None:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            entries = [info for info in zf.infolist() if not info.is_dir()]
    except (zipfile.BadZipFile, OSError):
        return
    assert_zip_within_limits(entries)

async def detect_wearable_export_platform(path: str, filename: str) -> str | None:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".db":
        return "health_connect"
    if ext != ".zip":
        return None

    await asyncio.to_thread(_check_export_archive, path)
    platform = await asyncio.to_thread(detect_export_format_from_path, path)
    return platform if platform in _WEARABLE_IMPORTERS else None

def _wearable_extracted_data(
    *,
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

async def _redaction_profile(db: AsyncSession, user_id: str | _uuid.UUID, full_name: str | None) -> RedactionProfile:
    result = await db.execute(select(User.full_name, User.email).where(User.id == user_id))
    row = result.first()
    return RedactionProfile(
        full_name=full_name or (row[0] if row else None),
        email=row[1] if row else None,
    )

def _redaction_failed_extraction(reason: str) -> dict[str, Any]:
    extracted = empty_extraction("redaction_failed")
    extracted["_needs_review"] = "redaction_failed"
    extracted["_redaction_error"] = reason
    return extracted

async def _extract_document_content(
    db: AsyncSession,
    *,
    user_id: str | _uuid.UUID,
    content: bytes,
    ext: str,
    full_name: str | None,
    doc_id: str,
    emit: StageEmit | None = None,
    on_llm_activity: Callable[[dict], Awaitable[None]] | None = None,
    on_tool_start: Callable[[list[dict]], Awaitable[None]] | None = None,
    on_tool_end: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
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
        profile = await _redaction_profile(db, user_id, full_name)
        logger.redaction(
            "Redacting doc=%s (%s) — text=%s images=%d pdfs=%d",
            doc_id, ext, bool(text), len(images), len(pdfs),
        )
        if emit:
            await emit("redaction_started", {
                "images": len(images),
                "pdfs": len(pdfs),
                "has_text": bool(text),
            })
        try:
            text, images, pdfs, redaction_stats = await redact_document(
                text, images, pdfs, profile,
                replacement=settings.DOCUMENT_REDACTION_REPLACEMENT_NAME,
                user_id=str(user_id),
                doc_id=doc_id,
            )
        except RedactionFailed as exc:
            logger.warning("Redaction failed for doc=%s — withholding content from the LLM: %s", doc_id, exc)
            if emit:
                await emit("redaction_failed", {"error": str(exc)})
            return _redaction_failed_extraction(str(exc))
        if emit:
            await emit("redaction_completed", {
                "images": len(images),
                "pdfs": len(pdfs),
                "has_text": bool(text),
                "stats": redaction_stats,
            })

    if emit:
        await emit("extraction_started", {
            "images": len(images),
            "pdfs": len(pdfs),
            "text_length": len(text or ""),
        })
    extracted = await process_multimodal(
        text=text, images=images, pdfs=pdfs,
        user_id=str(user_id),
        on_llm_activity=on_llm_activity,
        on_tool_start=on_tool_start,
        on_tool_end=on_tool_end,
    )
    if emit:
        await emit("extraction_completed", {})
    return extracted

def _finalise_extraction(extracted: dict[str, Any]) -> dict[str, Any]:
    ai_category = extracted.get("document_category", "other")
    confidence = parse_optional_float(extracted.get("confidence")) or 0.0
    inner = extracted.get("extracted")
    entity_count = sum(len(v) for v in inner.values() if isinstance(v, list)) if isinstance(inner, dict) else 0
    has_any_data = bool(
        entity_count > 0
        or extracted.get("raw_summary")
        or extracted.get("provider")
        or extracted.get("document_date")
    )
    if (ai_category == "other" and (confidence < 0.3 or not has_any_data)) or (confidence == 0.0):
        extracted["_other_flag"] = True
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
    file_sha256: str | None = None,
    emit: StageEmit | None = None,
    on_llm_activity: Callable[[dict], Awaitable[None]] | None = None,
    on_tool_start: Callable[[list[dict]], Awaitable[None]] | None = None,
    on_tool_end: Callable[[list[dict]], Awaitable[None]] | None = None,
) -> HealthDocument | None:

    doc_id = doc_id or _uuid.uuid4()
    ext = os.path.splitext(filename)[1].lower()
    if classify_file_ext(ext)[0] == "unsupported_binary":
        logger.warning(
            "Unsupported binary format '%s' in file '%s' — cannot extract text. Convert to PDF.",
            ext, filename,
        )
        if emit:
            await emit("unsupported_format", {"ext": ext, "filename": filename})
        return None

    stored = await _store_unique_document_bytes(
        db,
        user_id=user_id,
        content=content,
        filename=filename,
        file_sha256=file_sha256,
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

    extracted = await _extract_document_content(
        db,
        user_id=user_id,
        content=content,
        ext=ext,
        full_name=full_name,
        doc_id=str(doc_id),
        emit=emit,
        on_llm_activity=on_llm_activity,
        on_tool_start=on_tool_start,
        on_tool_end=on_tool_end,
    )
    _finalise_extraction(extracted)
    ai_category = extracted.get("document_category", "other")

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
        file_sha256=file_sha256,
        extracted_data=extracted,
        raw_notes=notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        doc_id=doc_id,
    )
    if emit:
        await emit("document_saved", {"document_type": resolved_type})

    return doc

_REPROCESSABLE_TYPES = frozenset(BASE_CATEGORIES) | {"memory_note"}

async def reprocess_document(
    db: AsyncSession,
    doc: HealthDocument,
    *,
    full_name: str | None = None,
) -> dict[str, Any]:
    if doc.document_type not in _REPROCESSABLE_TYPES:
        raise ValueError(f"Documents of type '{doc.document_type}' cannot be re-extracted")
    content = await storage_service.read_bytes(doc.file_key)
    if doc.document_type == "memory_note":
        extracted = {
            "document_category": "memory_note",
            "raw_summary": content.decode("utf-8", errors="ignore")[:500],
            "_meta": {"source": "ai_memory"},
        }
    else:
        extracted = await _extract_document_content(
            db,
            user_id=doc.user_id,
            content=content,
            ext=os.path.splitext(doc.file_key)[1].lower(),
            full_name=full_name,
            doc_id=str(doc.id),
        )
        _finalise_extraction(extracted)

    await delete_document_projections(db, doc.user_id, doc.id)
    doc.extracted_data = extracted
    await db.commit()
    await db.refresh(doc)
    await on_document_created(doc, db)
    return extracted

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
    ext = os.path.splitext(filename)[1].lower()
    category, _mime = classify_file_ext(ext)

    if settings.DOCUMENT_REDACTION_ENABLED and category == "text":
        profile = await _redaction_profile(db, user_id, None)
        text, _redacted_count = redact_text(
            content.decode("utf-8", errors="ignore"),
            profile,
            settings.DOCUMENT_REDACTION_REPLACEMENT_NAME,
        )
        content = text.encode("utf-8")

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

async def ingest_wearable_export_file(
    db: AsyncSession,
    *,
    user_id: str,
    path: str,
    filename: str,
    file_sha256: str,
    file_size: int,
    notes: str | None = None,
    recorded_at: datetime | None = None,
    platform: str | None = None,
    emit: WearableEmit | None = None,
    doc_id: _uuid.UUID | None = None,
    raise_parse_errors: bool = True,
) -> tuple[HealthDocument | None, dict[str, Any] | None]:
    doc_id = doc_id or _uuid.uuid4()
    platform = platform or await detect_wearable_export_platform(path, filename)
    importer = _WEARABLE_IMPORTERS.get(platform or "")
    if platform is None or importer is None:
        supported = ", ".join(sorted(_WEARABLE_IMPORTERS))
        raise ValueError(f"Could not detect export format. Supported: {supported}.")

    if not await _claim_unique_file(db, user_id, file_sha256):
        return None, None

    file_key = await storage_service.upload_file(path, filename, user_id)
    doc = await create_health_document(db,
        user_id=user_id,
        document_type="wearable_export",
        file_key=file_key,
        file_size=file_size,
        file_sha256=file_sha256,
        extracted_data=_wearable_extracted_data(platform=platform),
        raw_notes=notes,
        recorded_at=recorded_at or datetime.now(timezone.utc),
        doc_id=doc_id,
    )
    await db.flush()

    try:
        async with db.begin_nested():
            data = await importer(
                path, str(user_id), db, emit=emit, dedup=True,
                source_document_id=str(doc_id),
            )
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        doc.extracted_data = _wearable_extracted_data(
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
        platform=platform,
        data=data,
    )
    return doc, data
