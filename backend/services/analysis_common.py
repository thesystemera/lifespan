from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.document import HealthDocument
from models.report import HealthReport

Kind = Literal["insight", "report"]

@dataclass
class CooldownStatus:
    blocked: bool
    type_key: str
    cooldown_days: int
    last_generated_at: datetime | None
    last_generated_id: str | None
    days_remaining: int

    def to_dict(self) -> dict:
        d = asdict(self)
        d["last_generated_at"] = self.last_generated_at.isoformat() if self.last_generated_at else None
        return d

async def _latest_insight(db: AsyncSession, user_id: str, type_key: str) -> tuple[Any, datetime | None] | None:
    result = await db.execute(
        select(HealthDocument.id, HealthDocument.recorded_at)
        .where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "analysis_insight",
            HealthDocument.extracted_data["_insight_type"].astext == type_key,
        )
        .order_by(HealthDocument.recorded_at.desc())
        .limit(1)
    )
    return result.first()

def insight_type_of(extracted_data: dict | None) -> str:
    return (extracted_data or {}).get("_insight_type") or "full"

async def latest_insights_by_type(db: AsyncSession, user_id) -> list[HealthDocument]:
    type_key = literal_column("insight_type_key")
    result = await db.execute(
        select(
            HealthDocument,
            func.coalesce(HealthDocument.extracted_data["_insight_type"].astext, "full").label("insight_type_key"),
        )
        .where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "analysis_insight",
        )
        .distinct(type_key)
        .order_by(type_key, HealthDocument.recorded_at.desc())
    )
    return [row[0] for row in result.all()]

async def latest_reports_by_type(db: AsyncSession, user_id) -> list[HealthReport]:
    result = await db.execute(
        select(HealthReport)
        .where(HealthReport.user_id == user_id)
        .distinct(HealthReport.report_type)
        .order_by(HealthReport.report_type, HealthReport.created_at.desc())
    )
    return list(result.scalars().all())

async def _latest_report(db: AsyncSession, user_id: str, type_key: str) -> tuple[Any, datetime | None] | None:
    result = await db.execute(
        select(HealthReport.id, HealthReport.created_at)
        .where(
            HealthReport.user_id == user_id,
            HealthReport.report_type == type_key,
        )
        .order_by(HealthReport.created_at.desc())
        .limit(1)
    )
    return result.first()

async def check_cooldown(
    db: AsyncSession,
    user_id: str,
    kind: Kind,
    type_key: str,
    cooldown_days: int,
) -> CooldownStatus:
    if cooldown_days <= 0:
        return CooldownStatus(
            blocked=False, type_key=type_key, cooldown_days=cooldown_days,
            last_generated_at=None, last_generated_id=None, days_remaining=0,
        )

    if kind == "insight":
        row = await _latest_insight(db, user_id, type_key)
    elif kind == "report":
        row = await _latest_report(db, user_id, type_key)
    else:
        raise ValueError(f"Unknown kind: {kind}")
    last_id = str(row[0]) if row else None
    last_at = row[1] if row else None

    if not last_at:
        return CooldownStatus(
            blocked=False, type_key=type_key, cooldown_days=cooldown_days,
            last_generated_at=None, last_generated_id=None, days_remaining=0,
        )

    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    age_seconds = (datetime.now(timezone.utc) - last_at).total_seconds()
    age_days = age_seconds / 86400
    days_remaining = max(0, int(cooldown_days - age_days + 0.999))

    return CooldownStatus(
        blocked=days_remaining > 0,
        type_key=type_key,
        cooldown_days=cooldown_days,
        last_generated_at=last_at,
        last_generated_id=last_id,
        days_remaining=days_remaining,
    )

def cooldown_409_payload(status: CooldownStatus, label: str) -> dict:
    return {
        "error": "cooldown_active",
        "message": (
            f"'{label}' was generated {status.days_remaining} day(s) ago "
            f"(cooldown {status.cooldown_days} days). Pass force=true to override."
        ),
        "cooldown": status.to_dict(),
    }