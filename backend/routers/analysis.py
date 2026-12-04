from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, select, func
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from db.database import get_db
from models.user import User
from models.document import HealthDocument
from models.health_record import HealthMetric, SupplementStack, MedicationStack, DiagnosisList
from models.integration import CalendarEventArchive, EmailArchive
from routers.auth import get_current_user, RateLimiter
from services.analysis_common import check_cooldown, cooldown_409_payload, insight_type_of, latest_insights_by_type
from services.analysis_insights import INSIGHT_TYPES, run_insight_job
from services.dashboard_cpu import build_sources_from_rows
from services.health_utils import get_user_demographics
from services.boss_conversations import start_boss_conversation
from services import logger

router = APIRouter(prefix="/analysis", tags=["analysis"])

class InsightRequest(BaseModel):
    insight_type: str = "full"
    force: bool = False

async def _gather_sources(current_user, db):
    sources: dict[str, Any] = {
        "metrics": {"count": 0, "types": [], "date_range": None},
        "documents": {"count": 0, "by_category": {}, "recent_dates": [], "key_metrics": []},
        "supplements": {"count": 0, "active": []},
        "medications": {"count": 0, "active": []},
        "diagnoses": {"count": 0, "active": []},
        "emails": {"count": 0, "extracted_categories": {}},
        "calendar": {"count": 0, "health_events": 0, "recent": []},
    }

    metric_agg = await db.execute(
        select(
            func.count().label("count"),
            func.min(HealthMetric.recorded_at).label("earliest"),
            func.max(HealthMetric.recorded_at).label("latest"),
        )
        .where(HealthMetric.user_id == current_user.id)
    )
    m_agg = metric_agg.one_or_none()
    if m_agg and m_agg.count:
        sources["metrics"]["count"] = m_agg.count
        sources["metrics"]["date_range"] = {
            "from": m_agg.earliest.isoformat() if m_agg.earliest else None,
            "to": m_agg.latest.isoformat() if m_agg.latest else None,
        }

    metric_types = await db.execute(
        select(HealthMetric.metric_type)
        .where(HealthMetric.user_id == current_user.id)
        .distinct()
    )
    metric_type_rows = await fetch_all_tuples(metric_types)

    doc_scope = (
        HealthDocument.user_id == current_user.id,
        HealthDocument.document_type != "scratchpad",
    )
    doc_count_tuples = await fetch_all_tuples(await db.execute(
        select(HealthDocument.document_type, func.count())
        .where(*doc_scope)
        .group_by(HealthDocument.document_type)
    ))
    recent_doc_tuples = await fetch_all_tuples(await db.execute(
        select(HealthDocument.recorded_at)
        .where(*doc_scope)
        .order_by(HealthDocument.recorded_at.desc())
        .limit(5)
    ))
    key_doc_tuples = await fetch_all_tuples(await db.execute(
        select(HealthDocument.document_type, HealthDocument.extracted_data["extracted"])
        .where(
            *doc_scope,
            HealthDocument.extracted_data["extracted"].has_any(array(["metrics", "diagnoses", "medications"])),
        )
        .order_by(HealthDocument.recorded_at.desc())
        .limit(30)
    ))

    supp_rows = await db.execute(
        select(
            SupplementStack.canonical_name,
            SupplementStack.supplement_name,
            SupplementStack.brand,
            SupplementStack.form,
            SupplementStack.dose_mg,
            SupplementStack.frequency,
            SupplementStack.quantity,
            SupplementStack.purchase_date,
            SupplementStack.started_at,
            SupplementStack.stopped_at,
            SupplementStack.notes,
        )
        .where(SupplementStack.user_id == current_user.id)
        .order_by(SupplementStack.started_at.desc())
    )
    supp_tuples = await fetch_all_tuples(supp_rows)

    med_rows = await db.execute(
        select(
            MedicationStack.canonical_name,
            MedicationStack.medication_name,
            MedicationStack.brand,
            MedicationStack.dose_mg,
            MedicationStack.frequency,
            MedicationStack.prescriber,
            MedicationStack.reason,
            MedicationStack.started_at,
            MedicationStack.stopped_at,
        )
        .where(MedicationStack.user_id == current_user.id)
        .order_by(MedicationStack.started_at.desc())
    )
    med_tuples = await fetch_all_tuples(med_rows)

    diag_rows = await db.execute(
        select(
            DiagnosisList.canonical_name,
            DiagnosisList.diagnosis_name,
            DiagnosisList.status,
            DiagnosisList.severity,
            DiagnosisList.diagnosed_at,
        )
        .where(DiagnosisList.user_id == current_user.id)
        .order_by(DiagnosisList.created_at.desc())
    )
    diag_tuples = await fetch_all_tuples(diag_rows)

    email_agg = await db.execute(
        select(func.count()).where(EmailArchive.user_id == current_user.id)
    )
    sources["emails"]["count"] = email_agg.scalar() or 0

    email_rows = await db.execute(
        select(EmailArchive.ai_extracted)
        .where(
            EmailArchive.user_id == current_user.id,
            EmailArchive.ai_extracted.is_not(None),
        )
        .order_by(EmailArchive.date.desc())
        .limit(10)
    )
    email_tuples = await fetch_all_tuples(email_rows)

    calendar_agg = await db.execute(
        select(
            func.count().label("count"),
            func.sum(case((CalendarEventArchive.is_health_related == True, 1), else_=0)).label("health_events"),
        ).where(CalendarEventArchive.user_id == current_user.id)
    )
    calendar_counts = calendar_agg.one_or_none()
    if calendar_counts:
        sources["calendar"]["count"] = calendar_counts.count or 0
        sources["calendar"]["health_events"] = calendar_counts.health_events or 0

    calendar_rows = await db.execute(
        select(
            CalendarEventArchive.title,
            CalendarEventArchive.start_at,
            CalendarEventArchive.event_type,
            CalendarEventArchive.is_health_related,
        )
        .where(CalendarEventArchive.user_id == current_user.id)
        .order_by(CalendarEventArchive.start_at.desc())
        .limit(10)
    )
    calendar_tuples = await fetch_all_tuples(calendar_rows)

    return await run_cpu_bound(
        build_sources_from_rows,
        sources,
        metric_type_rows,
        doc_count_tuples,
        recent_doc_tuples,
        key_doc_tuples,
        supp_tuples,
        med_tuples,
        diag_tuples,
        email_tuples,
        calendar_tuples,
    )

@router.get("/insight-types")
async def list_insight_types(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    out = []
    for k, v in INSIGHT_TYPES.items():
        cooldown_days = int(v.get("cooldown_days", 90))
        status = await check_cooldown(db, str(current_user.id), "insight", k, cooldown_days)
        out.append({
            "key": k,
            "label": v["label"],
            "icon": v["icon"],
            "hint": v["hint"],
            "dashboard_section": v.get("dashboard_section"),
            "dashboard_subsection": v.get("dashboard_subsection"),
            "requires": v.get("requires", []),
            "requires_any": v.get("requires_any"),
            "cooldown_days": cooldown_days,
            "last_generated_at": status.last_generated_at.isoformat() if status.last_generated_at else None,
            "last_generated_id": status.last_generated_id,
            "days_remaining": status.days_remaining,
            "blocked": status.blocked,
        })
    return out

@router.get("/sources")
async def get_data_sources(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    sources = await _gather_sources(current_user, db)
    return {
        "user_id": str(current_user.id),
        "sources": sources,
    }

@router.post("/norms/setup-chat")
async def norms_setup_chat(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    demographics = await get_user_demographics(db, current_user.id)
    if not demographics["missing"]:
        return {
            "status": "ready",
            "age": demographics["age"],
            "sex": demographics["sex"],
        }

    conversation_id = await start_boss_conversation(db, current_user.id, "population_norms")
    if not conversation_id:
        raise HTTPException(status_code=500, detail="Setup chat failed")
    return {
        "status": "setup_chat",
        "conversation_id": conversation_id,
        "missing": demographics["missing"],
    }

@router.post("/insights")
async def create_insights(
    body: InsightRequest = InsightRequest(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("insights")),
):
    itype = body.insight_type
    if itype not in INSIGHT_TYPES:
        raise HTTPException(status_code=400, detail=f"Unknown insight_type: {itype}. Valid: {', '.join(INSIGHT_TYPES.keys())}")
    type_config = INSIGHT_TYPES[itype]

    if not body.force:
        status = await check_cooldown(
            db, str(current_user.id), "insight", itype,
            int(type_config.get("cooldown_days", 90)),
        )
        if status.blocked:
            raise HTTPException(status_code=409, detail=cooldown_409_payload(status, type_config["label"]))

    try:
        insights, run_id = await run_insight_job(itype, str(current_user.id), db)
    except (ValueError, RuntimeError, OSError) as e:
        logger.exception("Failed to generate insights for user %s", current_user.id)
        raise HTTPException(status_code=500, detail=f"Analysis failed: {str(e)}")

    return {"user_id": str(current_user.id), "insights": insights, "run_id": run_id, "insight_type": itype}

def _insight_run(doc: HealthDocument) -> dict:
    return {
        "id": str(doc.id),
        "created_at": doc.recorded_at.isoformat() if doc.recorded_at else None,
        "insight_type": insight_type_of(doc.extracted_data),
        "insights": doc.extracted_data,
    }

@router.get("/insights/latest")
async def list_latest_insights(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return {"runs": [_insight_run(d) for d in await latest_insights_by_type(db, current_user.id)]}

@router.get("/insights")
async def list_insights(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
):
    result = await db.execute(
        select(HealthDocument)
        .where(
            HealthDocument.user_id == current_user.id,
            HealthDocument.document_type == "analysis_insight",
        )
        .order_by(HealthDocument.recorded_at.desc())
        .limit(limit)
    )
    return {"runs": [_insight_run(d) for d in result.scalars().all()]}