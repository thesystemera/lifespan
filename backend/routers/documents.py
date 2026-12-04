import asyncio
import hashlib
import io
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

import aiofiles
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.document_filesystem import (
    DOCUMENT_DIRECTORIES,
    DOCUMENT_SPACE_SHARED,
    DOCUMENT_SPACE_USER,
    SYSTEM_USER_ID,
    document_read_filter,
    document_write_filter,
    normalize_document_directory,
)
from core.row_fetch import fetch_all_tuples
from core.security import is_admin_email
from db.database import get_db
from models.document import HealthDocument
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.metric_anomaly import schedule_metric_import_backfill
from services import logger, pdf_export, storage_service, thumbnail_service
from services.document_schemas import (
    DOCUMENT_TYPE_META,
    assert_special_request_model,
    document_type_values,
    empty_extracted,
)
from services.document_ingest import (
    detect_wearable_export_platform,
    ingest_document_bytes,
    ingest_preparsed_document_bytes,
    ingest_wearable_export_file,
    reprocess_document,
)
from services.document_lifecycle import delete_health_document
from services.health_utils import UNSUPPORTED_BINARY_EXTENSIONS
from services.progress_hub import (
    ProgressTracker,
    upload_started,
    ai_thinking,
    category_detected,
    extraction_complete,
    upload_completed,
    upload_failed,
    stage_to_human,
    stage_percent,
    make_llm_activity_callback,
    make_tool_start_callback,
)

settings = get_settings()

router = APIRouter(prefix="/documents", tags=["documents"])

DOCUMENT_LIST_COLUMNS = (
    HealthDocument.id,
    HealthDocument.document_space,
    HealthDocument.directory,
    HealthDocument.title,
    HealthDocument.document_type,
    HealthDocument.file_key,
    HealthDocument.extracted_data,
    HealthDocument.raw_notes,
    HealthDocument.recorded_at,
    HealthDocument.updated_at,
)

_SUMMARY_EXTRACTED_KEYS = (
    "document_category",
    "document_categories",
    "document_subcategory",
    "document_date",
    "provider",
    "title",
    "platform",
    "records_imported",
    "aggregated_records",
    "_other_flag",
    "_needs_review",
    "_insight_type",
    "_expires_at",
)
_SUMMARY_TEXT_LIMIT = 300

class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    document_space: Optional[str] = None
    directory: Optional[str] = None
    title: Optional[str] = None
    document_type: str
    file_key: str
    extracted_data: Optional[dict]
    raw_notes: Optional[str]
    recorded_at: datetime
    updated_at: Optional[datetime] = None
    preview: Optional[str] = None
    thumbnail_url: str = ""

    @model_validator(mode="after")
    def set_thumbnail_url(self):
        self.thumbnail_url = f"/documents/{self.id}/thumbnail"
        return self

class BugReportCreate(BaseModel):
    title: str
    body: str
    severity: Optional[str] = None
    context: Optional[dict] = None

assert_special_request_model("bug_report", BugReportCreate)

def _is_admin(user: User) -> bool:
    return is_admin_email(user.email)

def _spool_suffix(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,16}", ext) else ""

def _remove_quietly(path: str | None) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass

async def _spool_upload(file: UploadFile, suffix: str, max_size: int) -> tuple[str | None, str, int]:
    fd, path = await asyncio.to_thread(tempfile.mkstemp, suffix, "upload_")
    await asyncio.to_thread(os.close, fd)
    hasher = hashlib.sha256()
    size = 0
    try:
        async with aiofiles.open(path, "wb") as out:
            while chunk := await file.read(settings.UPLOAD_CHUNK_SIZE):
                size += len(chunk)
                if size > max_size:
                    break
                await asyncio.to_thread(hasher.update, chunk)
                await out.write(chunk)
    except OSError:
        await asyncio.to_thread(_remove_quietly, path)
        raise
    if size > max_size:
        await asyncio.to_thread(_remove_quietly, path)
        return None, "", size
    return path, hasher.hexdigest(), size

async def _resolve_document_id(db: AsyncSession, client_document_id: str | None) -> uuid.UUID:
    try:
        doc_id = uuid.UUID(client_document_id) if client_document_id else None
    except (ValueError, AttributeError, TypeError):
        doc_id = None
    if doc_id is None:
        return uuid.uuid4()
    taken = await db.scalar(select(HealthDocument.id).where(HealthDocument.id == doc_id))
    return uuid.uuid4() if taken else doc_id

def _summary_extracted(extracted: dict | None) -> dict[str, Any]:
    data = extracted or {}
    slim = {key: data[key] for key in _SUMMARY_EXTRACTED_KEYS if key in data}
    raw_summary = data.get("raw_summary")
    if isinstance(raw_summary, str):
        slim["raw_summary"] = raw_summary[:_SUMMARY_TEXT_LIMIT]
    return slim

def _upload_size_limit(filename: str, document_type: str | None) -> int:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in {".zip", ".db"} or document_type == "wearable_export":
        return settings.MAX_IMPORT_SIZE
    return settings.MAX_DOCUMENT_SIZE

def _is_user_upload_type(document_type: str) -> bool:
    if document_type not in DOCUMENT_TYPE_META:
        return False
    location = DOCUMENT_DIRECTORIES.get(normalize_document_directory(document_type))
    return bool(location) and location["space"] == DOCUMENT_SPACE_USER

def _bug_report_markdown(title: str, body: str, severity: str | None, context: dict | None, submitted_by: UUID) -> bytes:
    lines = [
        f"# {title}",
        "",
        f"Severity: {severity or 'general'}",
        f"Submitted by: {submitted_by}",
        "",
        "## Report",
        "",
        body,
    ]
    if context:
        lines.extend(["", "## Context", "", str(context)])
    return "\n".join(lines).encode("utf-8")

@router.post("/upload", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_health_document(
    file: UploadFile = File(...),
    document_type: Optional[str] = Form(None),
    notes: Optional[str] = Form(None),
    client_job_id: Optional[str] = Form(None),
    client_document_id: Optional[str] = Form(None),
    upload_group_key: Optional[str] = Form(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    job_id = client_job_id or str(uuid.uuid4())
    filename = file.filename or "unknown"
    user_id = str(current_user.id)
    progress_group_key = upload_group_key or ""

    if document_type and document_type != "auto" and not _is_user_upload_type(document_type):
        await upload_failed(user_id, job_id, filename, f"Unknown document type '{document_type}'.", group_key=progress_group_key)
        raise HTTPException(status_code=400, detail=f"Unknown document type '{document_type}'")

    max_size = _upload_size_limit(filename, document_type)

    async def _reject_too_large(size: int, limit: int):
        await upload_failed(user_id, job_id, filename, "File too large for upload.", group_key=progress_group_key)
        raise HTTPException(status_code=413, detail=f"File too large ({size / 1024 / 1024:.0f}MB). Max {limit / 1024 / 1024:.0f}MB")

    async def _reject_duplicate():
        await upload_failed(user_id, job_id, filename, "This exact file has already been imported.", group_key=progress_group_key)
        raise HTTPException(status_code=409, detail="This exact file has already been imported")

    if file.size is not None and file.size > max_size:
        await _reject_too_large(file.size, max_size)

    spool_path, file_sha256, size = await _spool_upload(file, _spool_suffix(filename), max_size)
    if spool_path is None:
        await _reject_too_large(size, max_size)

    try:
        doc_id = await _resolve_document_id(db, client_document_id)
        category_hint = document_type if document_type and document_type != 'auto' else ''

        await upload_started(user_id, job_id, filename, category=category_hint, group_key=progress_group_key)
        await ai_thinking(user_id, job_id, filename, "Identifying upload format",
                          category=category_hint, percent=26, group_key=progress_group_key)
        try:
            detected_platform = await detect_wearable_export_platform(spool_path, filename)
        except ValueError as e:
            await upload_failed(user_id, job_id, filename, str(e), group_key=progress_group_key)
            raise HTTPException(status_code=413, detail=str(e)) from e
        import_data = None

        try:
            if detected_platform:
                wearable_tracker = ProgressTracker(user_id, job_id, "upload", filename, group_key=progress_group_key)

                async def _emit_wearable_stage(stage: str, detail: dict):
                    await wearable_tracker.stage(stage_to_human(stage, detail),
                                               percent=stage_percent(stage, detail))

                record, import_data = await ingest_wearable_export_file(db,
                    user_id=user_id,
                    path=spool_path,
                    filename=filename,
                    file_sha256=file_sha256,
                    file_size=size,
                    notes=notes,
                    recorded_at=datetime.now(timezone.utc),
                    platform=detected_platform,
                    emit=_emit_wearable_stage,
                    doc_id=doc_id,
                    raise_parse_errors=False,
                )
                if record is None:
                    await _reject_duplicate()
            else:
                if size > settings.MAX_DOCUMENT_SIZE:
                    await _reject_too_large(size, settings.MAX_DOCUMENT_SIZE)
                ext = os.path.splitext(filename)[1].lower()
                if ext in UNSUPPORTED_BINARY_EXTENSIONS:
                    await upload_failed(user_id, job_id, filename,
                                      f"Unsupported format '{ext}'. Please convert to PDF or plain text and try again.",
                                      group_key=progress_group_key)
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsupported file format '{ext}'. Please convert to PDF or plain text and try again.",
                    )

                async with aiofiles.open(spool_path, "rb") as f:
                    content = await f.read()

                tracker = ProgressTracker(user_id, job_id, "upload", filename, group_key=progress_group_key)

                async def _emit_document_stage(stage: str, detail: dict):
                    await tracker.stage(stage_to_human(stage, detail),
                                      percent=stage_percent(stage, detail))

                await tracker.stage("Preparing document", percent=26)
                _on_llm_activity = make_llm_activity_callback(tracker)
                _on_tool_start = make_tool_start_callback(tracker)

                async def _on_tool_end(_results):
                    pass

                try:
                    record = await ingest_document_bytes(db,
                        user_id=user_id,
                        content=content,
                        filename=filename,
                        notes=notes,
                        recorded_at=datetime.now(timezone.utc),
                        document_type=document_type if document_type and document_type != 'auto' else None,
                        full_name=current_user.full_name,
                        doc_id=doc_id,
                        file_sha256=file_sha256,
                        emit=_emit_document_stage,
                        on_llm_activity=_on_llm_activity,
                        on_tool_start=_on_tool_start,
                        on_tool_end=_on_tool_end,
                    )
                except (ValueError, RuntimeError, OSError, TimeoutError) as e:
                    await upload_failed(user_id, job_id, filename, str(e), group_key=progress_group_key)
                    raise HTTPException(status_code=502, detail=f"AI extraction failed: {e}") from e
                if record is None:
                    await _reject_duplicate()

            extracted = record.extracted_data or {}
            ai_category = extracted.get("document_category", "other") if isinstance(extracted, dict) else "other"
            confidence = extracted.get("confidence", 0) if isinstance(extracted, dict) else 0
            subcategory = extracted.get("document_subcategory", "") if isinstance(extracted, dict) else ""
            summary = extracted.get("raw_summary", "") if isinstance(extracted, dict) else ""

            await category_detected(user_id, job_id, filename, ai_category, subcategory, confidence, group_key=progress_group_key)

            entity_count = 0
            if isinstance(extracted, dict):
                inner = extracted.get("extracted")
                if isinstance(inner, dict):
                    for v in inner.values():
                        if isinstance(v, list):
                            entity_count += len(v)

            await extraction_complete(user_id, job_id, filename, summary, entity_count,
                                      category=ai_category, group_key=progress_group_key)

            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            await upload_failed(user_id, job_id, filename, "Upload conflicted with an existing document.", group_key=progress_group_key)
            raise HTTPException(status_code=409, detail="Upload conflicted with an existing document") from e
    finally:
        await asyncio.to_thread(_remove_quietly, spool_path)

    await db.refresh(record)
    if import_data:
        schedule_metric_import_backfill(user_id, len(import_data.get("metrics") or []))

    await upload_completed(user_id, job_id, filename, ai_category, extracted.get("_other_flag", False), group_key=progress_group_key)

    return record

@router.get("/types")
async def list_document_types(
    _current_user: User = Depends(get_current_user),
):
    out = []
    for key, meta in DOCUMENT_TYPE_META.items():
        directory = normalize_document_directory(key)
        location = DOCUMENT_DIRECTORIES[directory]
        out.append({
            "key": key,
            "label": meta["label"],
            "icon": meta["icon"],
            "color": meta["color"],
            "directory": directory,
            "document_space": location["space"],
            "read": location["read"],
            "write": location["write"],
        })
    return out

@router.get("/", response_model=list[DocumentOut])
async def list_documents(
    document_type: Optional[str] = None,
    summary: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(*DOCUMENT_LIST_COLUMNS).where(
        document_read_filter(HealthDocument, current_user.id, is_admin=_is_admin(current_user))
    )
    if document_type:
        query = query.where(HealthDocument.document_type == document_type.strip().lower())
    result = await db.execute(
        query.order_by(HealthDocument.recorded_at.desc())
    )
    rows = await fetch_all_tuples(result)
    return [
        {
            "id": r[0],
            "document_space": r[1],
            "directory": r[2],
            "title": r[3],
            "document_type": r[4],
            "file_key": r[5],
            "extracted_data": _summary_extracted(r[6]) if summary else r[6],
            "raw_notes": r[7],
            "recorded_at": r[8],
            "updated_at": r[9],
            "preview": _build_detail(r[6] or {}, r[4]) if summary else None,
        }
        for r in rows
    ]

@router.post("/bug-report", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def create_bug_report(
    data: BugReportCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    extracted = {
        "document_category": "bug_report",
        "document_categories": ["bug_report"],
        "document_subcategory": data.severity or "general",
        "document_date": now.strftime("%Y-%m-%d"),
        "provider": "lifespan",
        "confidence": 1.0,
        "raw_summary": data.body[:500],
        **document_type_values("bug_report", {
            "title": data.title,
            "body": data.body,
            "severity": data.severity,
            "context": data.context or {},
        }),
        "extracted": empty_extracted(),
        "_meta": {"source": "bug_report", "created_via": "api"},
    }
    content = _bug_report_markdown(data.title, data.body, data.severity, data.context, current_user.id)
    doc = await ingest_preparsed_document_bytes(db,
        user_id=SYSTEM_USER_ID,
        content=content,
        filename="bug_report.md",
        document_type="bug_report",
        extracted_data=extracted,
        raw_notes=data.body,
        recorded_at=now,
        document_space=DOCUMENT_SPACE_SHARED,
        directory="bug_reports",
        created_by_user_id=current_user.id,
        title=data.title,
        storage_prefix="shared/bug_reports",
    )
    await db.commit()
    await db.refresh(doc)
    return doc

@router.get("/timeline")
async def get_document_timeline(
    days: int = 365,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    events = []

    doc_result = await db.execute(
        select(HealthDocument)
        .where(
            document_read_filter(HealthDocument, current_user.id, is_admin=_is_admin(current_user)),
            HealthDocument.recorded_at >= cutoff,
        )
        .order_by(HealthDocument.recorded_at)
    )
    for doc in doc_result.scalars().all():
        extracted = doc.extracted_data or {}
        if extracted.get("_other_flag"):
            continue

        doc_date = extracted.get("document_date")
        if doc_date:
            try:
                date_str = datetime.fromisoformat(str(doc_date)).strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                date_str = doc.recorded_at.strftime("%Y-%m-%d")
        else:
            date_str = doc.recorded_at.strftime("%Y-%m-%d")

        category = doc.document_type or extracted.get("document_category", "other")
        if category == "auto":
            category = extracted.get("document_category", "other")

        title = doc.title or category.replace("_", " ").title()

        events.append({
            "id": str(doc.id),
            "date": date_str,
            "category": category,
            "title": title,
            "detail": _build_detail(extracted, doc.document_type),
        })

    events.sort(key=lambda e: e["date"])
    return {"events": events}

def _build_detail(extracted: dict, document_type: str | None) -> str:
    inner = extracted.get("extracted") or {}

    supplements = inner.get("supplements") or extracted.get("supplements") or []
    if supplements:
        names = [s.get("name", "") for s in supplements if s.get("name")]
        if names:
            return ", ".join(names[:6]) + ("…" if len(names) > 6 else "")

    medications = inner.get("medications") or extracted.get("medications") or []
    if medications:
        names = [
            f"{m.get('name', '')} {m.get('dosage', '')}".strip()
            for m in medications if m.get("name")
        ]
        if names:
            return ", ".join(names[:6]) + ("…" if len(names) > 6 else "")

    metrics = inner.get("metrics") or extracted.get("metrics") or []
    if metrics:
        names = [m.get("name", "") for m in metrics if m.get("name")]
        if names:
            return ", ".join(names[:8]) + ("…" if len(names) > 8 else "")

    diagnoses = inner.get("diagnoses") or extracted.get("diagnoses") or []
    if diagnoses:
        names = [d.get("condition", "") for d in diagnoses if d.get("condition")]
        if names:
            return ", ".join(names[:6]) + ("…" if len(names) > 6 else "")

    appointments = inner.get("appointments") or extracted.get("appointments") or []
    if appointments:
        a = appointments[0]
        parts = [a.get("type", ""), a.get("provider", "")]
        return " — ".join(p for p in parts if p) or "Appointment"

    if extracted.get("platform"):
        records = extracted.get("records_imported") or extracted.get("aggregated_records") or 0
        return f"{extracted['platform']} — {records:,} records"

    if document_type == "memory_note":
        text = extracted.get("raw_summary") or ""
        return text[:120]

    subcategory = extracted.get("document_subcategory", "")
    if subcategory:
        return subcategory.replace("_", " ").title()

    summary = extracted.get("raw_summary") or ""
    return summary[:150]

@router.get("/{document_id}/thumbnail")
async def get_document_thumbnail(
    document_id: UUID,
    size: str = "md",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id, is_admin=_is_admin(current_user)),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    size_px = thumbnail_service.THUMBNAIL_SIZES.get(size, 300)
    try:
        image_bytes, content_type = await thumbnail_service.ensure_thumbnail(
            doc.file_key, str(doc.user_id), str(doc.id), size_px,
            read_bytes=storage_service.read_bytes_or_none,
        )
    except (OSError, ValueError, RuntimeError):
        logger.exception("Thumbnail serve failed for %s, falling back to SVG", document_id)
        label = thumbnail_service.guess_file_label(doc.file_key) or "file"
        image_bytes = thumbnail_service.generate_filetype_svg(label, size_px)
        content_type = "image/svg+xml"
    return StreamingResponse(io.BytesIO(image_bytes), media_type=content_type)

@router.get("/pending/{document_id}/thumbnail")
async def get_pending_document_thumbnail(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
):
    thumb_path = thumbnail_service.get_thumbnail_path(str(current_user.id), str(document_id))
    try:
        async with aiofiles.open(thumb_path, "rb") as f:
            image_bytes = await f.read()
    except OSError:
        raise HTTPException(status_code=404, detail="Thumbnail not ready")
    return StreamingResponse(io.BytesIO(image_bytes), media_type="image/jpeg")

@router.get("/{document_id}/pdf")
async def get_document_pdf(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id, is_admin=_is_admin(current_user)),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    try:
        pdf_bytes = await asyncio.to_thread(pdf_export.generate_document_pdf, doc)
    except (OSError, ValueError, RuntimeError):
        logger.exception("PDF generation failed for %s", document_id)
        raise HTTPException(status_code=500, detail="PDF generation failed")

    filename = f"{doc.document_type.replace('_', '-')}-{str(doc.id)[:8]}.pdf"
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )

@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id, is_admin=_is_admin(current_user)),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc

@router.delete("/{document_id}")
async def delete_document(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_write_filter(HealthDocument, current_user.id),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    deleted = await delete_health_document(db, current_user.id, doc)

    return {
        "deleted": True,
        "metrics_deleted": deleted["metrics"],
        "metric_snapshots_deleted": deleted["metric_snapshots"],
        "supplements_deleted": deleted["supplements"],
        "medications_deleted": deleted["medications"],
        "diagnoses_deleted": deleted["diagnoses"],
        "report_deleted": deleted["report"],
    }

@router.post("/{document_id}/process")
async def process_document_with_ai(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("documents")),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_write_filter(HealthDocument, current_user.id),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    try:
        extracted = await reprocess_document(db, doc, full_name=current_user.full_name)
    except (FileNotFoundError, BotoCoreError, ClientError) as e:
        raise HTTPException(status_code=404, detail="Stored file not found") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    return {"status": "processed", "category": extracted.get("document_category"), "extracted": extracted}
