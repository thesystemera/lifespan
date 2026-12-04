from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.document import HealthDocument
from models.report import HealthReport

ANALYSIS_SCHEMAS = [
    {
        "name": "query_insights",
        "cost": "low",
        "description": "Retrieve past AI-generated health insight runs. Good for 'what did the AI say last time about my trends'.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max insight runs to return. Default 5."
                }
            },
            "required": []
        }
    },
    {
        "name": "query_reports",
        "cost": "low",
        "description": "Retrieve existing generated health reports. Good for finding prior doctor summaries, annual reviews, supplement reports, emergency cards, or specialist referrals.",
        "parameters": {
            "type": "object",
            "properties": {
                "report_type": {
                    "type": "string",
                    "description": "Optional report type filter, e.g. doctor_visit, specialist_referral, annual_review, supplement_report, medication_report, condition_summary, emergency_card."
                },
                "limit": {
                    "type": "integer",
                    "description": "Max reports to return. Default 5."
                }
            },
            "required": []
        }
    },
    {
        "name": "generate_insight",
        "cost": "high",
        "description": "Trigger a new AI insight generation across the user's health data. Each insight type has a cooldown window — a recent insight cannot auto-regenerate within that window. If the cooldown is active, this returns a structured cooldown response; call query_insights to surface the existing one instead of wasting tokens. Only pass force=true when the user explicitly asks for a fresh analysis ('regenerate', 'I want a new one').",
        "parameters": {
            "type": "object",
            "properties": {
                "insight_type": {
                    "type": "string",
                    "enum": ["full", "sleep", "supplement", "stack_protocol", "medication", "condition", "cardiovascular", "lab", "population_norms"],
                    "description": "Type of insight to generate. Default 'full' for comprehensive analysis."
                },
                "force": {
                    "type": "boolean",
                    "description": "Override the cooldown and regenerate even if a recent one exists. Set true only when the user explicitly asks for a fresh insight. Default false."
                }
            },
            "required": []
        }
    },
    {
        "name": "generate_report",
        "cost": "high",
        "description": "Generate a structured health report (doctor visit, specialist referral, annual review, supplement/medication effectiveness, condition summary, emergency card). Each report type has a cooldown window — a recent report cannot auto-regenerate within that window. If the cooldown is active, this returns a structured cooldown response; call query_reports to surface the existing one. Only pass force=true when the user explicitly asks for a fresh report.",
        "parameters": {
            "type": "object",
            "properties": {
                "report_type": {
                    "type": "string",
                    "enum": ["doctor_visit", "specialist_referral", "annual_review", "supplement_report", "medication_report", "condition_summary", "emergency_card"],
                    "description": "Type of report to generate."
                },
                "specialty": {
                    "type": "string",
                    "description": "For specialist_referral only. The medical specialty to focus on, e.g. cardiologist, endocrinologist, sleep specialist, neurologist."
                },
                "force": {
                    "type": "boolean",
                    "description": "Override the cooldown and regenerate even if a recent one exists. Set true only when the user explicitly asks for a fresh report. Default false."
                }
            },
            "required": ["report_type"]
        }
    },
]

def _limit(args: dict) -> int:
    return max(1, min(int(args.get("limit") or 5), 50))

async def _query_insights(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    result = await db.execute(
        select(HealthDocument)
        .where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "analysis_insight",
        )
        .order_by(HealthDocument.recorded_at.desc())
        .limit(_limit(args))
    )
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "created_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "insight_type": (r.extracted_data or {}).get("_insight_type", "full") if r.extracted_data else "full",
            "observations": (r.extracted_data or {}).get("observations", []) if r.extracted_data else [],
            "flags": (r.extracted_data or {}).get("flags", []) if r.extracted_data else [],
            "recommendations": (r.extracted_data or {}).get("recommendations", []) if r.extracted_data else [],
        }
        for r in rows
    ]

async def _query_reports(args: dict, user_id: str, db: AsyncSession) -> list[dict]:
    query = select(HealthReport).where(HealthReport.user_id == user_id)
    if args.get("report_type"):
        query = query.where(HealthReport.report_type == args["report_type"])
    query = query.order_by(HealthReport.created_at.desc()).limit(_limit(args))
    result = await db.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "report_type": r.report_type,
            "title": r.title,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "content_md": r.content_md,
            "metadata": r.metadata_,
        }
        for r in rows
    ]

ANALYSIS_HANDLERS = {
    "query_insights": _query_insights,
    "query_reports": _query_reports,
}