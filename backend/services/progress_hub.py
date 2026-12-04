import asyncio as _asyncio
import re as _re
import time as _time
from contextlib import asynccontextmanager as _asynccontextmanager

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import event as _event
from sqlalchemy.orm import Session as _Session

from core.background import spawn as _spawn
from models.document import HealthDocument
from models.health_record import HealthMetric, SupplementStack, MedicationStack, DiagnosisList
from models.integration import CalendarEventArchive, DriveSearchProfile, EmailArchive, EmailSearchProfile, UserIntegration
from models.report import HealthReport

def make_group_key(kind: str, identifier: str) -> str:
    return f"{kind}:{identifier}"

_SEND_TIMEOUT_SECONDS = 5.0
_CLOSE_TIMEOUT_SECONDS = 1.0

class ConnectionManager:
    def __init__(self):
        self.connections: dict[str, set[WebSocket]] = {}

    async def register(self, user_id: str, websocket: WebSocket):
        self.connections.setdefault(user_id, set()).add(websocket)

    def disconnect(self, user_id: str, websocket: WebSocket):
        sockets = self.connections.get(user_id)
        if sockets is None:
            return
        sockets.discard(websocket)
        if not sockets:
            self.connections.pop(user_id, None)

    async def _send(self, user_id: str, websocket: WebSocket, event: dict):
        try:
            await _asyncio.wait_for(websocket.send_json(event), _SEND_TIMEOUT_SECONDS)
        except (WebSocketDisconnect, OSError, RuntimeError, _asyncio.TimeoutError):
            self.disconnect(user_id, websocket)
            try:
                await _asyncio.wait_for(websocket.close(code=1011), _CLOSE_TIMEOUT_SECONDS)
            except (WebSocketDisconnect, OSError, RuntimeError, _asyncio.TimeoutError):
                pass

    async def emit(self, user_id: str, event: dict):
        sockets = self.connections.get(user_id)
        if not sockets:
            return
        await _asyncio.gather(*(self._send(user_id, ws, event) for ws in list(sockets)))

    async def broadcast(self, event: dict):
        targets = [(uid, ws) for uid, sockets in list(self.connections.items()) for ws in list(sockets)]
        if targets:
            await _asyncio.gather(*(self._send(uid, ws, event) for uid, ws in targets))

hub = ConnectionManager()

def _build_event(event_type: str, job_id: str, payload: dict) -> dict:
    return {
        "type": event_type,
        "job_id": job_id,
        "timestamp": _time.time(),
        "payload": payload,
    }

def _data_changed_event(scopes: list[str] | set[str] | tuple[str, ...], models: dict | None) -> dict:
    return {
        "type": "data.changed",
        "timestamp": _time.time(),
        "payload": {
            "scopes": sorted(set(scopes)),
            "models": models or {},
        },
    }

async def emit_data_changed(user_id: str, scopes: list[str] | set[str] | tuple[str, ...], *,
                            models: dict | None = None):
    await hub.emit(user_id, _data_changed_event(scopes, models))

async def broadcast_data_changed(scopes: list[str] | set[str] | tuple[str, ...], *,
                                 models: dict | None = None):
    await hub.broadcast(_data_changed_event(scopes, models))

def compact_names(names: list[str], limit: int = 3) -> str:
    clean = [n.replace("_", " ") for n in names if n]
    if len(clean) <= limit:
        return ", ".join(clean)
    return f"{', '.join(clean[:limit])} +{len(clean) - limit}"

def tool_stage(_prefix: str, names: list[str]) -> str:
    if not names:
        return "Using tools"
    return compact_names(names)

_THOUGHT_BOUNDARY_RE = _re.compile(r"(?<=[.!?])(?:\s+|$)|[\r\n]+")
_THOUGHT_PREFIX_RE = _re.compile(r"^[-*\u2022\d.)\s]+")
_THOUGHT_EMIT_INTERVAL_SECONDS = 1.5

class _ThoughtStageBuffer:
    def __init__(self, min_chars: int = 24, max_chars: int = 120):
        self.buffer = ""
        self.min_chars = min_chars
        self.max_chars = max_chars

    def _clean(self, text: str) -> str:
        text = _THOUGHT_PREFIX_RE.sub("", text.strip())
        text = " ".join(text.split())
        if len(text) > self.max_chars:
            text = text[: self.max_chars - 3].rstrip() + "..."
        return text

    def push(self, text: str) -> list[str]:
        self.buffer += text or ""
        updates = []
        while True:
            match = _THOUGHT_BOUNDARY_RE.search(self.buffer)
            if not match:
                break
            candidate = self.buffer[:match.end()].strip()
            if len(candidate) < self.min_chars:
                self.buffer = self.buffer[match.end():]
                continue
            self.buffer = self.buffer[match.end():]
            clean = self._clean(candidate)
            if clean:
                updates.append(clean)
        if len(self.buffer) >= self.max_chars:
            cut = self.buffer.rfind(" ", 0, self.max_chars)
            if cut < self.min_chars:
                cut = self.max_chars
            candidate = self.buffer[:cut]
            self.buffer = self.buffer[cut:].lstrip()
            clean = self._clean(candidate)
            if clean:
                updates.append(clean)
        return updates

def make_thinking_callback(tracker):
    buffer = _ThoughtStageBuffer()
    last_emit = 0.0
    last_thought = ""

    async def _on_thinking(text):
        nonlocal last_emit, last_thought
        updates = buffer.push(text)
        if not updates:
            return
        thought = updates[-1]
        now = _time.monotonic()
        if thought == last_thought or now - last_emit < _THOUGHT_EMIT_INTERVAL_SECONDS:
            return
        last_emit = now
        last_thought = thought
        await tracker.stage(thought, percent=25, detail={"thought": thought})

    return _on_thinking

def make_tool_start_callback(tracker):
    async def _on_tool_start(calls):
        names = [c["name"] for c in calls]
        await tracker.stage(tool_stage("Using tools", names), percent=35, detail={"tools": names})
    return _on_tool_start

def make_llm_activity_callback(tracker, *, complete_on_end: bool = False):
    thinking = make_thinking_callback(tracker)
    started = False
    last_label = "Model"

    async def _on_activity(event):
        nonlocal started, last_label
        event_type = event.get("type")
        label = event.get("label") or "Model"
        if event_type == "llm_start":
            last_label = label
            if not started:
                started = True
                await tracker.stage(f"{label} working", percent=20, detail={
                    "task": event.get("task"),
                    "domain": event.get("domain"),
                    "tool": event.get("tool"),
                })
            return
        if event_type == "thinking":
            await thinking(event.get("text") or "")
            return
        if event_type == "retry":
            message = event.get("message")
            if not message:
                error_type = event.get("error_type", "error")
                attempt = event.get("attempt", 0)
                max_retries = event.get("max_retries", 0)
                delay = event.get("delay", 0)
                message = f"{label} {error_type} retry {attempt}/{max_retries} in {delay:.1f}s"
            await tracker.stage(message, percent=20, detail={
                "task": event.get("task"),
                "domain": event.get("domain"),
                "tool": event.get("tool"),
            })
            return
        if event_type == "scope_end" and complete_on_end and started:
            await tracker.completed(stage=f"{last_label} done")

    return _on_activity

class ProgressTracker:
    def __init__(self, user_id: str, job_id: str, job_type: str, title: str, *,
                 group_key: str = "", broadcast: bool = False):
        self.user_id = user_id
        self.job_id = job_id
        self.job_type = job_type
        self.title = title
        self.group_key = group_key
        self.broadcast = broadcast
        self.has_started = False
        self._last_stage = ""
        self._last_stage_detail = None

    def _base_payload(self) -> dict:
        return {
            "job_type": self.job_type,
            "title": self.title,
            "group_key": self.group_key,
        }

    async def _emit(self, event_type: str, extra: dict):
        payload = {**self._base_payload(), **extra}
        event = _build_event(event_type, self.job_id, payload)
        if self.broadcast:
            await hub.broadcast(event)
        else:
            await hub.emit(self.user_id, event)

    async def started(self, detail: dict | None = None):
        self.has_started = True
        await self._emit("job.started", {"detail": detail or {}, "percent": 0})

    async def stage(self, stage: str, *, percent: int = 0, detail: dict | None = None):
        detail = detail or {}
        if stage == self._last_stage and detail == self._last_stage_detail:
            return
        self._last_stage = stage
        self._last_stage_detail = dict(detail)
        await self._emit("job.stage", {"stage": stage, "percent": percent, "detail": detail})

    async def progress(self, current: int, total: int, *, detail: dict | None = None):
        detail = detail or {}
        percent = round((current / total) * 100) if total else 0
        payload = {
            "current": current,
            "total": total,
            "percent": percent,
            "detail": detail,
        }
        stage = detail.get("stage") or detail.get("message") or detail.get("current_file")
        if stage:
            payload["stage"] = stage
        await self._emit("job.progress", payload)

    async def completed(self, result: dict | None = None, *, stage: str = ""):
        payload = {"result": result or {}, "percent": 100}
        if stage:
            payload["stage"] = stage
        await self._emit("job.completed", payload)

    async def failed(self, error: str, *, detail: dict | None = None):
        await self._emit("job.failed", {"error": error, "detail": detail or {}, "percent": 100})

    @_asynccontextmanager
    async def guard(self):
        try:
            yield self
        except Exception as e:
            if self.has_started:
                await self.failed(str(e))
            raise

def _upload_group_key(category: str = "", group_key: str = "") -> str:
    if group_key:
        return group_key
    return make_group_key("document", category) if category else ""

async def upload_started(user_id: str, job_id: str, filename: str, *,
                         category: str = "", group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    await t.started()

async def ai_thinking(user_id: str, job_id: str, filename: str, stage: str, *,
                      category: str = "", percent: int = 30, group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    await t.stage(stage, percent=percent)

STAGE_HUMAN = {
    "redaction_started": "Redacting personal information",
    "redaction_completed": "Personal information redacted",
    "redaction_failed": "Redaction failed — held for review",
    "extraction_started": "Extracting health data",
    "extraction_completed": "Health data extracted",
    "document_save_started": "Saving document",
    "document_saved": "Document saved",
    "unsupported_format": "Unsupported file format",
    "unpacking_started": "Unpacking export",
    "unpacking_progress": "Unpacking export",
    "unzipped": "Export unpacked",
    "opening_db": "Opening Health Connect export",
    "using_existing_dir": "Reading export files",
    "originals_save_started": "Saving original files",
    "originals_saved": "Original files saved",
    "indexing_started": "Indexing export files",
    "indexed": "Export indexed",
    "aggregating_started": "Aggregating records",
    "building_rows_started": "Preparing database rows",
    "rows_built": "Database rows prepared",
    "dedup_started": "Checking existing records",
    "deduped": "Existing records checked",
    "inserting_started": "Saving metrics",
    "inserted": "Metrics saved",
}

def stage_to_human(stage: str, detail: dict) -> str:
    if stage in STAGE_HUMAN:
        label = STAGE_HUMAN[stage]
        if stage == "redaction_completed":
            stats = detail.get("stats", {})
            if stats:
                parts = []
                if stats.get("text"):
                    parts.append(f"{stats['text']} in text")
                if stats.get("images"):
                    parts.append(f"{stats['images']} image region(s)")
                if stats.get("pdfs"):
                    parts.append(f"{stats['pdfs']} PDF region(s)")
                if parts:
                    return f"Redacted {', '.join(parts)}"
            return label
        if stage == "unpacking_progress":
            current = detail.get("current")
            total = detail.get("total")
            suffix = f" ({current}/{total})" if current and total else ""
            return f"{label}{suffix}"
        return label
    if stage in ("parsing_started", "parsed"):
        label = detail.get("metric_type") or detail.get("prefix") or "data"
        progress = detail.get("progress")
        suffix = f" ({progress})" if progress else ""
        return f"Parsing {label}{suffix}"
    if stage == "skipped":
        return f"Skipped {detail.get('metric_type', '')}"
    if stage == "aggregated":
        return f"Aggregating {detail.get('output_count', 0)} records"
    if stage == "inserted_batch":
        current = detail.get("current")
        total = detail.get("total")
        suffix = f" ({current}/{total})" if current and total else ""
        return f"Saving metrics{suffix}"
    return stage

def stage_percent(stage: str, detail: dict) -> int:
    if stage == "redaction_started":
        return 30
    if stage == "redaction_completed":
        return 42
    if stage == "extraction_started":
        return 48
    if stage == "extraction_completed":
        return 78
    if stage == "document_save_started":
        return 86
    if stage == "document_saved":
        return 92
    if stage == "unpacking_started":
        return 28
    if stage == "unpacking_progress":
        current = detail.get("current")
        total = detail.get("total")
        if isinstance(current, int) and isinstance(total, int) and total:
            return 28 + round((current / total) * 12)
        return 34
    if stage == "unzipped":
        return 40
    if stage == "opening_db":
        return 32
    if stage == "using_existing_dir":
        return 30
    if stage == "originals_save_started":
        return 42
    if stage == "originals_saved":
        return 45
    if stage == "indexing_started":
        return 48
    if stage == "indexed":
        return 52
    if stage in ("parsing_started", "parsed"):
        progress = detail.get("progress")
        if isinstance(progress, str) and "/" in progress:
            current, total = progress.split("/", 1)
            try:
                return 52 + round((int(current) / int(total)) * 28)
            except (ValueError, ZeroDivisionError):
                return 50
        return 64
    if stage == "skipped":
        return 64
    if stage == "aggregating_started":
        return 80
    if stage == "aggregated":
        return 84
    if stage == "building_rows_started":
        return 86
    if stage == "rows_built":
        return 88
    if stage == "dedup_started":
        return 90
    if stage == "deduped":
        return 92
    if stage == "inserting_started":
        return 93
    if stage == "inserted_batch":
        current = detail.get("current")
        total = detail.get("total")
        if isinstance(current, int) and isinstance(total, int) and total:
            return 93 + round((current / total) * 5)
        return 96
    if stage == "inserted":
        return 98
    return 40

async def category_detected(user_id: str, job_id: str, filename: str,
                            category: str, subcategory: str, confidence: float,
                            *, group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    await t.stage(f"Categorised as {category}", percent=50, detail={
        "category": category,
        "subcategory": subcategory,
        "confidence": confidence,
    })

async def extraction_complete(user_id: str, job_id: str, filename: str,
                              summary: str, entity_count: int, *,
                              category: str = "", group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    await t.stage(f"Extracted {entity_count} entities", percent=80, detail={
        "summary": summary,
        "entity_count": entity_count,
    })

async def upload_completed(user_id: str, job_id: str, filename: str,
                           category: str, is_other: bool = False, *,
                           group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    label = category.replace("_", " ").title() if category else "Document"
    await t.completed({
        "filename": filename,
        "category": category,
        "is_other": is_other,
        "message": f"Stored as {label}",
    }, stage=f"Stored as {label}")

async def upload_failed(user_id: str, job_id: str, filename: str, error: str, *,
                        category: str = "", group_key: str = ""):
    group_key = _upload_group_key(category, group_key)
    t = ProgressTracker(user_id, job_id, "upload", filename, group_key=group_key)
    await t.failed(error)


async def batch_progress(user_id: str, batch_id: str, completed: int, total: int,
                         current_file: str, *, provider: str = ""):
    group_key = make_group_key("sync", provider) if provider else ""
    t = ProgressTracker(user_id, batch_id, "batch_sync", current_file or "Email sync",
                        group_key=group_key)
    if total and completed >= total and current_file == "done":
        await t.completed({
            "current": completed,
            "total": total,
            "message": f"Synced {completed} item{'s' if completed != 1 else ''}",
        }, stage=f"Synced {completed} item{'s' if completed != 1 else ''}")
        return
    await t.progress(completed, total, detail={"current_file": current_file})

_WATCHED_MODELS: tuple = ()

def _get_watched():
    global _WATCHED_MODELS
    if not _WATCHED_MODELS:
        _WATCHED_MODELS = (
            HealthMetric, SupplementStack, MedicationStack, DiagnosisList,
            HealthDocument, UserIntegration, EmailArchive, EmailSearchProfile,
            DriveSearchProfile, CalendarEventArchive, HealthReport,
        )
    return _WATCHED_MODELS

_MODEL_LABELS = {
    "HealthDocument": "Document",
    "HealthMetric": "Metric",
    "MetricSnapshot": "Metric baseline",
    "SupplementStack": "Supplement",
    "MedicationStack": "Medication",
    "DiagnosisList": "Diagnosis",
    "UserIntegration": "Integration",
    "EmailArchive": "Email",
    "EmailSearchProfile": "Search profile",
    "DriveSearchProfile": "Drive search profile",
    "CalendarEventArchive": "Calendar event",
    "HealthReport": "Report",
}

_MODEL_SCOPES = {
    "HealthDocument": {"documents", "sources"},
    "HealthMetric": {"metrics", "scorecard", "correlation", "nuggets", "sources"},
    "MetricSnapshot": {"metrics", "correlation", "nuggets"},
    "SupplementStack": {"supplements", "stack", "scorecard", "sources"},
    "MedicationStack": {"medications", "stack", "scorecard", "sources"},
    "DiagnosisList": {"diagnoses", "stack", "scorecard", "sources"},
    "UserIntegration": {"integrations", "sources"},
    "EmailArchive": {"integrations", "documents", "sources"},
    "EmailSearchProfile": {"integrations"},
    "DriveSearchProfile": {"integrations"},
    "CalendarEventArchive": {"integrations", "documents", "sources", "correlation"},
    "HealthReport": {"reports", "sources"},
}

_DOCUMENT_SCOPES = {
    "analysis_insight": {"insights", "documents", "sources"},
    "analysis_report": {"reports", "documents", "sources"},
    "report": {"reports", "documents", "sources"},
    "lab_results": {"documents", "sources", "metrics", "scorecard", "correlation", "nuggets"},
    "wearable_export": {"documents", "sources", "metrics", "scorecard", "correlation", "nuggets"},
    "wearable_sync": {"documents", "sources", "metrics", "scorecard", "correlation", "nuggets"},
    "manual_metric": {"documents", "sources", "metrics", "scorecard", "correlation", "nuggets"},
    "appointment": {"documents", "sources", "correlation", "nuggets"},
    "supplement": {"documents", "sources", "supplements", "stack", "scorecard"},
    "medication": {"documents", "sources", "medications", "stack", "scorecard"},
    "diagnosis": {"documents", "sources", "diagnoses", "stack", "scorecard"},
    "scratchpad": {"documents"},
}

_DOCUMENT_PROJECTION_DELETE_MODELS = {
    "metrics": "HealthMetric",
    "metric_snapshots": "MetricSnapshot",
    "supplements": "SupplementStack",
    "medications": "MedicationStack",
    "diagnoses": "DiagnosisList",
}

def _model_change_payload(
    model_name: str,
    actions,
    *,
    categories=None,
    scopes=None,
    title: str | None = None,
) -> dict:
    label = _MODEL_LABELS.get(model_name, model_name)
    action_list = sorted(set(actions))
    category_list = sorted({cat for cat in (categories or []) if cat})
    scope_list = sorted(set(scopes or _MODEL_SCOPES.get(model_name, set())))
    if title is None:
        if category_list:
            cat_label = ", ".join(category_list).replace("_", " ").title()
            title = f"{cat_label} - {', '.join(action_list)}"
        else:
            title = f"{label} - {', '.join(action_list)}"
    return {
        "label": label,
        "title": title,
        "actions": action_list,
        "categories": category_list,
        "scopes": scope_list,
    }

def document_deleted_change_payload(
    doc: HealthDocument,
    deleted_projections: dict[str, int] | None = None,
    *,
    report_deleted: bool = False,
) -> tuple[set[str], dict]:
    document_type = getattr(doc, "document_type", None)
    document_scopes = set(_MODEL_SCOPES.get("HealthDocument", set()))
    document_scopes.update(_DOCUMENT_SCOPES.get(document_type, {"documents", "sources"}))
    if report_deleted:
        document_scopes.update(_MODEL_SCOPES.get("HealthReport", set()))

    changed_models = {
        "HealthDocument": _model_change_payload(
            "HealthDocument",
            {"removed"},
            categories={document_type} if document_type else set(),
            scopes=document_scopes,
        )
    }
    all_scopes = set(document_scopes)

    for key, model_name in _DOCUMENT_PROJECTION_DELETE_MODELS.items():
        if not (deleted_projections or {}).get(key):
            continue
        scopes = set(_MODEL_SCOPES.get(model_name, set()))
        all_scopes.update(scopes)
        changed_models[model_name] = _model_change_payload(
            model_name,
            {"removed"},
            scopes=scopes,
            title=f"Document {_MODEL_LABELS.get(model_name, model_name).lower()} - removed",
        )

    if report_deleted:
        report_scopes = set(_MODEL_SCOPES.get("HealthReport", set()))
        all_scopes.update(report_scopes)
        changed_models["HealthReport"] = _model_change_payload(
            "HealthReport",
            {"removed"},
            scopes=report_scopes,
        )

    return all_scopes, changed_models

_PENDING_MUTATIONS_KEY = "progress_hub_pending_mutations"

@_event.listens_for(_Session, "after_flush")
def _on_flush(session, _flush_context):
    watched = _get_watched()
    for obj in session.new:
        if isinstance(obj, watched) and getattr(obj, "user_id", None):
            _collect(session, obj, "added")
    for obj in session.dirty:
        if isinstance(obj, watched) and getattr(obj, "user_id", None):
            _collect(session, obj, "updated")
    for obj in session.deleted:
        if isinstance(obj, watched) and getattr(obj, "user_id", None):
            _collect(session, obj, "removed")

def _collect(session, obj, action):
    pending = session.info.setdefault(_PENDING_MUTATIONS_KEY, {})
    uid = str(obj.user_id)
    _collect_for_user(pending, uid, obj, action)
    if isinstance(obj, HealthDocument):
        creator_id = getattr(obj, "created_by_user_id", None)
        if creator_id and str(creator_id) != uid:
            _collect_for_user(pending, str(creator_id), obj, action)

def _collect_for_user(pending: dict, uid: str, obj, action):
    model = type(obj).__name__
    entry = pending.setdefault(uid, {}).setdefault(model, {"actions": set(), "categories": set(), "scopes": set()})
    entry["actions"].add(action)
    entry["scopes"].update(_MODEL_SCOPES.get(model, set()))
    if hasattr(obj, "document_type") and obj.document_type:
        entry["categories"].add(obj.document_type)
        entry["scopes"].update(_DOCUMENT_SCOPES.get(obj.document_type, {"documents", "sources"}))

@_event.listens_for(_Session, "after_commit")
def _on_commit(session):
    mutations = session.info.pop(_PENDING_MUTATIONS_KEY, None)
    if not mutations:
        return
    try:
        _asyncio.get_running_loop()
    except RuntimeError:
        return
    for uid, models in mutations.items():
        _spawn(_emit_nudge(uid, models))

async def _emit_nudge(user_id: str, models: dict):
    changed_models = {}
    all_scopes = set()
    for model_name, data in sorted(models.items()):
        categories = data.get("categories", set())
        scopes = set(data.get("scopes") or [])
        all_scopes.update(scopes)
        changed_models[model_name] = _model_change_payload(
            model_name,
            data["actions"],
            categories=categories,
            scopes=scopes,
        )

    if not all_scopes:
        return

    await emit_data_changed(user_id, all_scopes, models=changed_models)