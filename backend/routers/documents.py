import asyncio
import io
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

import aiofiles

from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.document_filesystem import (
    DOCUMENT_DIRECTORIES,
    DOCUMENT_SPACE_SHARED,
    SYSTEM_USER_ID,
    document_read_filter,
    document_write_filter,
    normalize_document_directory,
)
from core.row_fetch import fetch_all_tuples
from db.database import get_db
from models.document import HealthDocument
from models.report import HealthReport
from models.user import User
from routers.auth import get_current_user, RateLimiter
from services.metric_anomaly_service import schedule_metric_import_backfill
from services import logger, pdf_export, storage_service, thumbnail_service
from services.document_processor import process_multimodal
from services.document_redaction import redact_document
from services.document_schemas import DOCUMENT_TYPE_META
from services.document_ingest import (
    detect_wearable_export_platform,
    ingest_document_bytes,
    ingest_preparsed_document_bytes,
    ingest_wearable_export_bytes,
)
from services.document_sync import delete_document_projections, on_document_created
from services.health_utils import classify_file_ext
from services.processing_hub import (
    ProgressTracker,
    upload_started,
    ai_thinking,
    category_detected,
    extraction_complete,
    upload_completed,
    upload_failed,
    stage_to_human,
    stage_percent,
    emit_data_changed,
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
)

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

def _upload_size_limit(filename: str, document_type: str | None) -> int:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in {".zip", ".db"} or document_type == "wearable_export":
        return settings.MAX_IMPORT_SIZE
    return settings.MAX_DOCUMENT_SIZE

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

    max_size = _upload_size_limit(filename, document_type)
    max_mb = max_size / 1024 / 1024

    if file.headers:
        content_length = file.headers.get("content-length")
        if content_length and int(content_length) > max_size:
            await upload_failed(user_id, job_id, filename, "File too large for upload.", group_key=progress_group_key)
            raise HTTPException(status_code=413, detail=f"File too large ({int(content_length) / 1024 / 1024:.0f}MB). Max {max_mb:.0f}MB")

    content = await file.read()
    if len(content) > max_size:
        await upload_failed(user_id, job_id, filename, "File too large for upload.", group_key=progress_group_key)
        raise HTTPException(status_code=413, detail=f"File too large ({len(content) / 1024 / 1024:.0f}MB). Max {max_mb:.0f}MB")

    try:
        doc_id = uuid.UUID(client_document_id) if client_document_id else uuid.uuid4()
    except (ValueError, AttributeError, TypeError):
        doc_id = uuid.uuid4()

    await upload_started(user_id, job_id, filename,
                         category=document_type if document_type and document_type != 'auto' else '',
                         group_key=progress_group_key)

    await ai_thinking(user_id, job_id, filename, "Identifying upload format",
                      category=document_type if document_type and document_type != 'auto' else '',
                      percent=26, group_key=progress_group_key)
    detected_platform = await detect_wearable_export_platform(content, filename)
    import_data = None

    if detected_platform:
        async def _emit_wearable_stage(stage: str, detail: dict):
            await ai_thinking(user_id, job_id, filename, stage_to_human(stage, detail), category="wearable_export",
                              percent=stage_percent(stage, detail), group_key=progress_group_key)

        record, import_data = await ingest_wearable_export_bytes(db,
            user_id=user_id,
            content=content,
            filename=filename,
            notes=notes,
            recorded_at=datetime.now(timezone.utc),
            platform=detected_platform,
            emit=_emit_wearable_stage,
            doc_id=doc_id,
            raise_parse_errors=False,
        )
        if record is None:
            raise HTTPException(status_code=409, detail="This exact file has already been imported")
    else:
        async def _emit_document_stage(stage: str, detail: dict):
            await ai_thinking(user_id, job_id, filename, stage_to_human(stage, detail),
                              category=document_type if document_type and document_type != 'auto' else '',
                              percent=stage_percent(stage, detail), group_key=progress_group_key)

        await ai_thinking(user_id, job_id, filename, "Preparing document",
                         category=document_type if document_type and document_type != 'auto' else '',
                         percent=26, group_key=progress_group_key)
        tracker = ProgressTracker(user_id, job_id, "upload", filename, group_key=progress_group_key)
        _on_llm_activity = make_llm_activity_callback(tracker)
        _on_tool_start = make_tool_start_callback(tracker)

        async def _on_tool_end(_results):
            pass

        record = await ingest_document_bytes(db,
            user_id=user_id,
            content=content,
            filename=filename,
            notes=notes,
            recorded_at=datetime.now(timezone.utc),
            document_type=document_type if document_type and document_type != 'auto' else None,
            full_name=current_user.full_name,
            doc_id=doc_id,
            emit=_emit_document_stage,
            on_llm_activity=_on_llm_activity,
            on_tool_start=_on_tool_start,
            on_tool_end=_on_tool_end,
        )
        if record is None:
            raise HTTPException(status_code=409, detail="This exact file has already been imported")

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
    await db.refresh(record)
    if import_data:
        schedule_metric_import_backfill(user_id, len(import_data.get("metrics") or []))

    await upload_completed(user_id, job_id, filename, ai_category, extracted.get("_other_flag", False), group_key=progress_group_key)

    return record

@router.get("/types")
async def list_document_types(
    current_user: User = Depends(get_current_user),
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
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(*DOCUMENT_LIST_COLUMNS).where(document_read_filter(HealthDocument, current_user.id))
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
            "extracted_data": r[6],
            "raw_notes": r[7],
            "recorded_at": r[8],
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
        "title": data.title,
        "raw_summary": data.body[:500],
        "body": data.body,
        "severity": data.severity,
        "context": data.context or {},
        "extracted": {
            "metrics": [],
            "medications": [],
            "supplements": [],
            "diagnoses": [],
            "appointments": [],
            "recommendations": [],
            "contacts": [],
            "orders": [],
        },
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
            document_read_filter(HealthDocument, current_user.id),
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
            "detail": _build_detail(doc),
        })

    events.sort(key=lambda e: e["date"])
    return {"events": events}

def _build_detail(doc: HealthDocument) -> str:
    extracted = doc.extracted_data or {}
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

    if doc.document_type == "memory_note":
        text = extracted.get("raw_summary") or ""
        return text[:120]

    subcategory = extracted.get("document_subcategory", "")
    if subcategory:
        return subcategory.replace("_", " ").title()

    summary = extracted.get("raw_summary") or ""
    return summary[:150]

@router.get("/{document_id}/thumbnail")
async def get_document_thumbnail(
    document_id: str,
    size: str = "medium",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    size_px = thumbnail_service.THUMBNAIL_SIZES.get(size, 300)
    try:
        image_bytes, content_type = await asyncio.to_thread(
            thumbnail_service.ensure_thumbnail_from_storage,
            doc.file_key, str(doc.user_id), str(doc.id), size_px,
        )
    except (OSError, ValueError, RuntimeError):
        logger.exception("Thumbnail serve failed for %s, falling back to SVG", document_id)
        label = thumbnail_service.guess_file_label(doc.file_key) or "file"
        image_bytes = thumbnail_service.generate_filetype_svg(label, size_px)
        content_type = "image/svg+xml"
    return StreamingResponse(io.BytesIO(image_bytes), media_type=content_type)

@router.get("/pending/{document_id}/thumbnail")
async def get_pending_document_thumbnail(
    document_id: str,
    current_user: User = Depends(get_current_user),
):
    try:
        uuid.UUID(document_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Thumbnail not ready")
    thumb_path = thumbnail_service.get_thumbnail_path(str(current_user.id), document_id)
    if not os.path.isfile(thumb_path):
        raise HTTPException(status_code=404, detail="Thumbnail not ready")
    try:
        async with aiofiles.open(thumb_path, "rb") as f:
            image_bytes = await f.read()
    except OSError:
        raise HTTPException(status_code=404, detail="Thumbnail not ready")
    return StreamingResponse(io.BytesIO(image_bytes), media_type="image/jpeg")

@router.get("/{document_id}/pdf")
async def get_document_pdf(
    document_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id),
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
    document_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.id == document_id,
            document_read_filter(HealthDocument, current_user.id),
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc

@router.delete("/{document_id}")
async def delete_document(
    document_id: str,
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

    try:
        await storage_service.delete_file(doc.file_key)
    except (OSError, RuntimeError):
        pass

    deleted_report = False
    deleted = await delete_document_projections(db, current_user.id, doc.id)

    if doc.document_type == "analysis_report":
        report_id = (doc.extracted_data or {}).get("_report_id")
        if report_id:
            result = await db.execute(select(HealthReport).where(HealthReport.id == report_id))
            report = result.scalar_one_or_none()
            if report:
                await db.delete(report)
                deleted_report = True

    await db.delete(doc)
    await db.commit()

    raw_scopes = {"documents", "sources", "insights", "reports"}
    changed_models = {
        "HealthDocument": {
            "label": "Document",
            "title": "Document deleted",
            "actions": ["removed"],
            "scopes": ["documents", "sources", "insights", "reports"],
        },
    }
    if deleted["metrics"] or deleted["metric_snapshots"]:
        raw_scopes.update({"metrics", "scorecard", "correlation", "nuggets", "sources"})
        changed_models["HealthMetric"] = {
            "label": "Metric",
            "title": "Document metrics - removed",
            "actions": ["removed"],
            "scopes": ["metrics"],
        }
    if deleted["supplements"]:
        raw_scopes.update({"supplements", "stack", "scorecard", "sources"})
        changed_models["SupplementStack"] = {
            "label": "Supplement",
            "title": "Document supplements - removed",
            "actions": ["removed"],
            "scopes": ["supplements"],
        }
    if deleted["medications"]:
        raw_scopes.update({"medications", "stack", "scorecard", "sources"})
        changed_models["MedicationStack"] = {
            "label": "Medication",
            "title": "Document medications - removed",
            "actions": ["removed"],
            "scopes": ["medications"],
        }
    if deleted["diagnoses"]:
        raw_scopes.update({"diagnoses", "stack", "scorecard", "sources"})
        changed_models["DiagnosisList"] = {
            "label": "Diagnosis",
            "title": "Document diagnoses - removed",
            "actions": ["removed"],
            "scopes": ["diagnoses"],
        }
    if doc.document_type == "analysis_insight":
        raw_scopes.add("insights")
        changed_models["HealthDocument"]["scopes"].append("insights")
    if doc.document_type == "analysis_report" or deleted_report:
        raw_scopes.add("reports")
        changed_models["HealthDocument"]["scopes"].append("reports")
    await emit_data_changed(str(current_user.id), raw_scopes, models=changed_models)

    return {
        "deleted": True,
        "metrics_deleted": deleted["metrics"],
        "metric_snapshots_deleted": deleted["metric_snapshots"],
        "supplements_deleted": deleted["supplements"],
        "medications_deleted": deleted["medications"],
        "diagnoses_deleted": deleted["diagnoses"],
        "report_deleted": deleted_report,
    }

@router.post("/{document_id}/process")
async def process_document_with_ai(
    document_id: str,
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

    if doc.document_type == "memory_note":
        file_path = os.path.join(settings.LOCAL_UPLOAD_DIR, doc.file_key)
        if not os.path.exists(file_path):
            raise HTTPException(status_code=404, detail="File not found on disk")
        async with aiofiles.open(file_path, "r", encoding="utf-8") as f:
            content = await f.read()
        doc.extracted_data = {
            "document_category": "memory_note",
            "raw_summary": content[:500],
            "_meta": {"source": "ai_memory"},
        }
        await delete_document_projections(db, current_user.id, doc.id)
        await db.commit()
        await db.refresh(doc)
        return {"status": "processed", "category": "memory_note", "extracted": doc.extracted_data}

    file_path = os.path.join(settings.LOCAL_UPLOAD_DIR, doc.file_key)
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="File not found on disk")

    async with aiofiles.open(file_path, "rb") as f:
        content = await f.read()

    ext = os.path.splitext(doc.file_key)[1].lower()
    text = None
    images = []
    pdfs = []

    category, mime = classify_file_ext(ext)
    if category == "text":
        text = content.decode("utf-8", errors="ignore")
    elif category == "image":
        images.append((content, mime or "image/jpeg"))
    elif category == "pdf":
        pdfs.append((content, mime or "application/pdf"))

    if settings.DOCUMENT_REDACTION_ENABLED and current_user.full_name:
        text, images, pdfs = await redact_document(
            text, images, pdfs, current_user.full_name,
            replacement=settings.DOCUMENT_REDACTION_REPLACEMENT_NAME,
            user_id=str(current_user.id),
            doc_id=document_id,
        )

    extracted = await process_multimodal(
        text=text,
        images=images,
        pdfs=pdfs,
        user_id=str(current_user.id),
        db=db,
    )

    await delete_document_projections(db, current_user.id, doc.id)
    doc.extracted_data = extracted
    await db.commit()
    await db.refresh(doc)
    await on_document_created(doc, db)

    return {"status": "processed", "category": extracted.get("document_category"), "extracted": extracted}
