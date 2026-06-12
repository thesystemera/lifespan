import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID

from db.database import get_db
from models.user import User
from models.document import HealthDocument
from models.report import HealthReport
from routers.auth import get_current_user, RateLimiter
from services.analysis_common import check_cooldown, cooldown_409_payload
from services.document_ingest import create_generated_document
from services.analysis_reports import REPORT_TYPES, generate_report
from services.processing_hub import ProgressTracker, make_group_key, make_llm_activity_callback, make_thinking_callback, make_tool_start_callback
from services import logger

router = APIRouter(prefix="/reports", tags=["reports"])

class ReportRequest(BaseModel):
    report_type: str = "doctor_visit"
    specialty: Optional[str] = None
    force: bool = False

class ReportOut(BaseModel):
    id: str
    report_type: str
    title: str
    content_md: str
    metadata_: Optional[dict] = None
    created_at: Optional[str] = None

@router.get("/types")
async def list_report_types(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = []
    for k, v in REPORT_TYPES.items():
        cooldown_days = int(v.get("cooldown_days", 90))
        status = await check_cooldown(db, str(current_user.id), "report", k, cooldown_days)
        out.append({
            "key": k,
            "label": v["label"],
            "icon": v["icon"],
            "hint": v["hint"],
            "dashboard_section": v.get("dashboard_section"),
            "requires": v.get("requires", []),
            "requires_any": v.get("requires_any"),
            "cooldown_days": cooldown_days,
            "last_generated_at": status.last_generated_at.isoformat() if status.last_generated_at else None,
            "last_generated_id": status.last_generated_id,
            "days_remaining": status.days_remaining,
            "blocked": status.blocked,
        })
    return out

@router.post("/generate", status_code=201)
async def generate_report_endpoint(
    body: ReportRequest = ReportRequest(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("reports")),
):
    rtype = body.report_type
    if rtype not in REPORT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown report_type: {rtype}. Valid: {', '.join(REPORT_TYPES.keys())}",
        )

    type_config = REPORT_TYPES[rtype]
    user_id = str(current_user.id)

    if not body.force:
        status = await check_cooldown(
            db, user_id, "report", rtype,
            int(type_config.get("cooldown_days", 90)),
        )
        if status.blocked:
            raise HTTPException(status_code=409, detail=cooldown_409_payload(status, type_config["label"]))

    job_id = f"report_{str(uuid.uuid4())[:8]}"
    tracker = ProgressTracker(
        user_id=user_id,
        job_id=job_id,
        job_type="report",
        title=type_config["label"],
        group_key=make_group_key("task", "report"),
    )
    await tracker.started()
    _on_tool_start = make_tool_start_callback(tracker)
    _on_thinking = make_thinking_callback(tracker)
    _on_llm_activity = make_llm_activity_callback(tracker)

    try:
        data = await generate_report(
            report_type=rtype,
            user_id=user_id,
            db=db,
            specialty=body.specialty,
            on_thinking=_on_thinking,
            on_tool_start=_on_tool_start,
            on_llm_activity=_on_llm_activity,
        )

        metadata = None
        if body.specialty:
            metadata = {"specialty": body.specialty}

        report = HealthReport(
            user_id=current_user.id,
            report_type=rtype,
            title=data["title"],
            content_md=data["content_md"],
            metadata_=metadata,
        )
        db.add(report)
        await db.commit()
        await db.refresh(report)

        generated_at = datetime.now(timezone.utc)
        await create_generated_document(db,
            user_id=current_user.id,
            document_type="analysis_report",
            title=data["title"],
            extracted_data={
                "document_category": "analysis_report",
                "report_type": rtype,
                "title": data["title"],
                "content_md": data["content_md"],
                "raw_summary": data["title"],
                "_report_id": str(report.id),
            },
            content_md=data["content_md"],
            raw_notes=f"{type_config['label']} generated on {generated_at.strftime('%Y-%m-%d %H:%M')}",
            recorded_at=generated_at,
        )
        await db.commit()

        await tracker.completed({
            "report_type": rtype,
            "report_id": str(report.id),
            "message": f"{type_config['label']} ready",
        }, stage=f"{type_config['label']} ready")

        return {
            "id": str(report.id),
            "report_type": rtype,
            "title": data["title"],
            "content_md": data["content_md"],
            "metadata": metadata,
            "created_at": report.created_at.isoformat() if report.created_at else None,
        }
    except HTTPException:
        raise
    except (ValueError, RuntimeError, OSError) as e:
        await tracker.failed(str(e))
        logger.exception("Failed to generate report for user %s", current_user.id)
        raise HTTPException(status_code=500, detail=f"Report generation failed: {str(e)}")

@router.get("/", response_model=list[ReportOut])
async def list_reports(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(20, ge=1, le=50),
):
    q = (
        select(HealthReport)
        .where(HealthReport.user_id == current_user.id)
        .order_by(HealthReport.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(q)
    rows = result.scalars().all()

    return [
        ReportOut(
            id=str(r.id),
            report_type=r.report_type,
            title=r.title,
            content_md=r.content_md,
            metadata_=r.metadata_,
            created_at=r.created_at.isoformat() if r.created_at else None,
        )
        for r in rows
    ]

@router.get("/{report_id}", response_model=ReportOut)
async def get_report(
    report_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthReport).where(
            HealthReport.id == report_id,
            HealthReport.user_id == current_user.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    return ReportOut(
        id=str(report.id),
        report_type=report.report_type,
        title=report.title,
        content_md=report.content_md,
        metadata_=report.metadata_,
        created_at=report.created_at.isoformat() if report.created_at else None,
    )

@router.delete("/{report_id}")
async def delete_report(
    report_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(HealthReport).where(
            HealthReport.id == report_id,
            HealthReport.user_id == current_user.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    doc_result = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == current_user.id,
            HealthDocument.extracted_data["_report_id"].astext == str(report_id),
        )
    )
    for doc in doc_result.scalars().all():
        await db.delete(doc)

    await db.delete(report)
    await db.commit()
    return {"deleted": True}
