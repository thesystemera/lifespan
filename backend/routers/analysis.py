import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, select, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.process_pool import run_cpu_bound
from core.row_fetch import fetch_all_tuples
from db.database import get_db
from models.user import User
from models.document import HealthDocument
from models.health_record import HealthMetric, SupplementStack, MedicationStack, DiagnosisList
from models.integration import CalendarEventArchive, EmailArchive
from routers.auth import get_current_user, RateLimiter
from services.analysis_common import check_cooldown, cooldown_409_payload
from services.analysis_insights import INSIGHT_TYPES, generate_insights_with_tools
from services.dashboard_cpu import build_sources_from_rows
from services.document_ingest import create_generated_document
from services.health_utils import get_user_demographics
from services.boss_conversations import start_boss_conversation
from services.processing_hub import ProgressTracker, make_group_key, make_llm_activity_callback, make_thinking_callback, make_tool_start_callback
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

    doc_rows = await db.execute(
        select(
            HealthDocument.document_type,
            HealthDocument.recorded_at,
            HealthDocument.extracted_data,
        )
        .where(
            HealthDocument.user_id == current_user.id,
            HealthDocument.document_type != "scratchpad",
        )
        .order_by(HealthDocument.recorded_at.desc())
    )
    doc_tuples = await fetch_all_tuples(doc_rows)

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
        doc_tuples,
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

    job_id = f"insights_{str(uuid.uuid4())[:8]}"
    tracker = ProgressTracker(
        user_id=str(current_user.id),
        job_id=job_id,
        job_type="insights",
        title=type_config["label"],
        group_key=make_group_key("task", "insights"),
    )
    await tracker.started()
    _on_tool_start = make_tool_start_callback(tracker)
    _on_thinking = make_thinking_callback(tracker)
    _on_llm_activity = make_llm_activity_callback(tracker)

    async def _on_tool_end(_results):
        pass
    try:
        insights = await generate_insights_with_tools(
            insight_type=itype,
            user_id=str(current_user.id),
            db=db,
            on_thinking=_on_thinking,
            on_tool_start=_on_tool_start,
            on_tool_end=_on_tool_end,
            on_llm_activity=_on_llm_activity,
        )

        if insights.get("_error"):
            await tracker.failed(insights["_error"])
            raise HTTPException(status_code=500, detail=f"Insight generation failed: {insights['_error']}")

        obs_count = len(insights.get("observations", []))
        corr_count = len(insights.get("correlations", []))
        flag_count = len(insights.get("flags", []))
        parts = []
        if obs_count: parts.append(f"{obs_count} observation{'s' if obs_count != 1 else ''}")
        if corr_count: parts.append(f"{corr_count} correlation{'s' if corr_count != 1 else ''}")
        if flag_count: parts.append(f"{flag_count} flag{'s' if flag_count != 1 else ''}")
        insights["raw_summary"] = ", ".join(parts) if parts else type_config["label"]

        generated_at = datetime.now(timezone.utc)
        doc = await create_generated_document(db,
            user_id=current_user.id,
            document_type="analysis_insight",
            title=type_config["label"],
            extracted_data=insights,
            content_md=f"# {type_config['label']}\n\n{insights['raw_summary']}",
            raw_notes=f"{type_config['label']} on {generated_at.strftime('%Y-%m-%d %H:%M')}",
            recorded_at=generated_at,
        )
        await db.commit()
        await db.refresh(doc)

        await tracker.completed({
            "insight_type": itype,
            "run_id": str(doc.id),
            "observations_count": len(insights.get("observations", [])),
            "tools_used": insights.get("_tool_calls", []),
            "message": f"{type_config['label']} saved",
        }, stage=f"{type_config['label']} saved")

        return {"user_id": str(current_user.id), "insights": insights, "run_id": str(doc.id), "insight_type": itype}
    except HTTPException:
        raise
    except (ValueError, RuntimeError, OSError) as e:
        await tracker.failed(str(e))
        logger.exception("Failed to generate insights for user %s", current_user.id)
        raise HTTPException(status_code=500, detail=f"Analysis failed: {str(e)}")

@router.get("/insights")
async def list_insights(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 20,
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
    docs = result.scalars().all()
    return {
        "runs": [
            {
                "id": str(d.id),
                "created_at": d.recorded_at.isoformat() if d.recorded_at else None,
                "insight_type": (d.extracted_data or {}).get("_insight_type", "full") if d.extracted_data else "full",
                "insights": d.extracted_data,
            }
            for d in docs
        ]
    }
