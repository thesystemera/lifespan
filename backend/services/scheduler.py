import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from core.background import spawn
from core.config import get_settings
from db.database import async_session_maker
from models.health_record import ScheduledJobRun
from services import logger
from services.progress_hub import ProgressTracker

settings = get_settings()

_LEASE = timedelta(hours=2)

@dataclass
class ScheduledJob:
    name: str
    fn: Callable[[ProgressTracker | None], Awaitable]
    interval_minutes: Callable[[], int]
    enabled: Callable[[], bool]
    title: str
    group_key: str = ""
    scope: str = "system"
    run_on_startup: bool = False

_REGISTRY: list[ScheduledJob] = []
_started: set[str] = set()
_running: set[str] = set()
_DRIVER_ERRORS = (OSError, ValueError, RuntimeError, SQLAlchemyError)

def register(job: ScheduledJob):
    _REGISTRY.append(job)

def start_scheduler():
    spawn(_driver(), name="scheduler")
    logger.scheduler("Scheduler started — %d job(s), tick %ds", len(_REGISTRY), settings.SCHEDULER_TICK_SECONDS)

async def _driver():
    try:
        await _startup_report()
    except _DRIVER_ERRORS as e:
        logger.warning("Scheduler startup report failed: %s", e)
    while True:
        if settings.SCHEDULER_ENABLED:
            try:
                await _tick()
            except _DRIVER_ERRORS as e:
                logger.warning("Scheduler tick failed: %s", e)
        await asyncio.sleep(settings.SCHEDULER_TICK_SECONDS)

async def _startup_report():
    async with async_session_maker() as db:
        recovered = 0
        for job in _REGISTRY:
            row = await db.get(ScheduledJobRun, job.name)
            if row is None:
                logger.scheduler("Job %s — never run, due on first tick", job.name)
                continue
            if row.last_status == "running" or (row.locked_until and row.locked_until > datetime.now(timezone.utc)):
                row.last_status = "interrupted"
                row.locked_until = None
                recovered += 1
            logger.scheduler(
                "Job %s — last_run=%s status=%s interval=%dm",
                job.name, row.last_run_at, row.last_status, job.interval_minutes(),
            )
        if recovered:
            await db.commit()
            logger.scheduler("Recovered %d stale lease(s) from prior shutdown", recovered)

async def _tick():
    for job in _REGISTRY:
        if job.name in _running or not job.enabled():
            continue
        async with async_session_maker() as db:
            claimed = await _claim_if_due(db, job)
        if claimed:
            _running.add(job.name)
            spawn(_run_job(job), name=f"scheduler:{job.name}")

async def _claim_if_due(db, job: ScheduledJob) -> bool:
    now = datetime.now(timezone.utc)
    row = (await db.execute(
        select(ScheduledJobRun)
        .where(ScheduledJobRun.name == job.name)
        .with_for_update(skip_locked=True)
    )).scalar_one_or_none()

    if row is None:
        existing = (await db.execute(
            select(ScheduledJobRun).where(ScheduledJobRun.name == job.name)
        )).scalar_one_or_none()
        if existing is not None:
            return False
        row = ScheduledJobRun(name=job.name)
        db.add(row)
        await db.flush()

    if row.locked_until and row.locked_until > now:
        return False

    force_startup = job.run_on_startup and job.name not in _started
    interval = timedelta(minutes=max(1, job.interval_minutes()))
    due = (
        force_startup
        or row.last_run_at is None
        or (now - row.last_run_at) >= interval
    )
    if not due:
        await db.commit()
        return False

    _started.add(job.name)
    row.locked_until = now + _LEASE
    row.last_status = "running"
    await db.commit()
    return True

async def _run_job(job: ScheduledJob):
    tracker = ProgressTracker(
        user_id="system",
        job_id=str(uuid.uuid4()),
        job_type="scheduler",
        title=job.title,
        group_key=job.group_key,
        broadcast=settings.SCHEDULER_BROADCAST_TOASTS,
    )
    logger.scheduler("Job %s — started", job.name)
    try:
        await tracker.started()
        try:
            result = await job.fn(tracker)
        except Exception as e:
            await tracker.failed(str(e))
            await _finish(job.name, "failed", str(e))
            logger.exception("Job %s — failed: %s", job.name, e)
            return
        await tracker.completed(result if isinstance(result, dict) else {})
        await _finish(job.name, "ok", None)
        logger.scheduler("Job %s — ok %s", job.name, result)
    finally:
        _running.discard(job.name)

async def _finish(name: str, status: str, error: str | None):
    try:
        async with async_session_maker() as db:
            row = await db.get(ScheduledJobRun, name)
            if row is None:
                return
            row.last_run_at = datetime.now(timezone.utc)
            row.last_status = status
            row.last_error = error
            row.locked_until = None
            await db.commit()
    except SQLAlchemyError as e:
        logger.warning("Scheduler could not record %s result for %s: %s", status, name, e)
