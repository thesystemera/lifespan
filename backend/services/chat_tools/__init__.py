import asyncio
import json
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .chat_analysis import ANALYSIS_HANDLERS, ANALYSIS_SCHEMAS
from .chat_anomalies import ANOMALY_HANDLERS, ANOMALY_SCHEMAS
from .chat_boss import BOSS_HANDLERS, BOSS_SCHEMAS
from .chat_completeness import COMPLETENESS_HANDLERS, COMPLETENESS_SCHEMAS
from .chat_diagnoses import DIAGNOSES_HANDLERS, DIAGNOSES_SCHEMAS
from .chat_documents import DOCUMENTS_HANDLERS, DOCUMENTS_SCHEMAS
from .chat_entity_research import ENTITY_RESEARCH_HANDLERS, ENTITY_RESEARCH_SCHEMAS
from .chat_history import HISTORY_HANDLERS, HISTORY_SCHEMAS
from .chat_integrations import INTEGRATIONS_HANDLERS, INTEGRATIONS_SCHEMAS
from .chat_medications import MEDICATIONS_HANDLERS, MEDICATIONS_SCHEMAS
from .chat_memory import MEMORY_HANDLERS, MEMORY_SCHEMAS
from .chat_metrics import METRICS_HANDLERS, METRICS_SCHEMAS
from .chat_norms import NORMS_HANDLERS, NORMS_SCHEMAS
from .chat_procurement import PROCUREMENT_HANDLERS, PROCUREMENT_SCHEMAS
from .chat_supplements import SUPPLEMENTS_HANDLERS, SUPPLEMENTS_SCHEMAS
from .chat_system import SYSTEM_HANDLERS, SYSTEM_SCHEMAS
from .chat_ui import UI_HANDLERS, UI_SCHEMAS
from .chat_visual import VISUAL_HANDLERS, VISUAL_SCHEMAS
from .helpers import _sanitize
from services import logger

_ALL_SCHEMAS = (
    SYSTEM_SCHEMAS + MEMORY_SCHEMAS + METRICS_SCHEMAS + COMPLETENESS_SCHEMAS +
    ANOMALY_SCHEMAS + NORMS_SCHEMAS + DOCUMENTS_SCHEMAS + INTEGRATIONS_SCHEMAS +
    SUPPLEMENTS_SCHEMAS + MEDICATIONS_SCHEMAS + DIAGNOSES_SCHEMAS +
    ENTITY_RESEARCH_SCHEMAS + PROCUREMENT_SCHEMAS + HISTORY_SCHEMAS + ANALYSIS_SCHEMAS +
    VISUAL_SCHEMAS + UI_SCHEMAS + BOSS_SCHEMAS
)
_SCHEMAS_BY_NAME = {schema["name"]: schema for schema in _ALL_SCHEMAS}
_TOOL_ORDER = [
    "get_user_profile",
    "query_memories",
    "query_metric_types",
    "query_profile_gaps",
    "query_metrics",
    "query_metric_anomalies",
    "query_metric_norms",
    "query_documents",
    "integrations_gmail",
    "integrations_drive",
    "integrations_calendar",
    "integrations_wearable",
    "query_supplements",
    "query_medications",
    "query_diagnoses",
    "query_entity_research",
    "query_procurement",
    "query_chat_history",
    "query_insights",
    "query_reports",
    "create_metric",
    "create_document",
    "refresh_document",
    "manage_supplement",
    "manage_medication",
    "manage_diagnosis",
    "manage_procurement",
    "manage_memory",
    "generate_insight",
    "generate_report",
    "show_visual",
    "show_app_view",
    "admin_records",
    "complete_boss_task",
]
_MISSING_SCHEMAS = [name for name in _TOOL_ORDER if name not in _SCHEMAS_BY_NAME]
if _MISSING_SCHEMAS:
    raise RuntimeError(f"Missing tool schemas: {', '.join(_MISSING_SCHEMAS)}")
TOOL_SCHEMAS = [_SCHEMAS_BY_NAME[name] for name in _TOOL_ORDER]

_TOOL_HANDLERS: dict[str, Any] = {
    **ANALYSIS_HANDLERS,
    **METRICS_HANDLERS,
    **DOCUMENTS_HANDLERS,
    **SUPPLEMENTS_HANDLERS,
    **MEDICATIONS_HANDLERS,
    **DIAGNOSES_HANDLERS,
    **ENTITY_RESEARCH_HANDLERS,
    **PROCUREMENT_HANDLERS,
    **INTEGRATIONS_HANDLERS,
    **SYSTEM_HANDLERS,
    **MEMORY_HANDLERS,
    **HISTORY_HANDLERS,
    **VISUAL_HANDLERS,
    **ANOMALY_HANDLERS,
    **COMPLETENESS_HANDLERS,
    **UI_HANDLERS,
    **NORMS_HANDLERS,
    **BOSS_HANDLERS,
}

def register_tool(name: str, handler):
    _TOOL_HANDLERS[name] = handler

def _extract_done_with(arguments: Any) -> dict[str, str] | None:
    """Read `_done_with` without mutating the arguments dict — the original is
    referenced by tool_loop's tool_calls list (streamed to the frontend and
    persisted to chat history), so we must leave it intact."""
    if not isinstance(arguments, dict):
        return None
    raw = arguments.get("_done_with")
    if not raw:
        return None
    if isinstance(raw, dict):
        return {str(k): str(v)[:300] for k, v in raw.items() if k}
    if isinstance(raw, list):
        return {str(item): "" for item in raw if item}
    if isinstance(raw, str):
        return {raw: ""}
    return None


def _handler_args(arguments: Any) -> Any:
    """Strip `_done_with` from a copy of arguments before handing to the tool
    handler. Original dict is preserved so downstream consumers (stream events,
    DB persistence, frontend) still see the signal."""
    if isinstance(arguments, dict) and "_done_with" in arguments:
        return {k: v for k, v in arguments.items() if k != "_done_with"}
    return arguments


async def execute_tool(
    name: str,
    arguments: dict[str, Any],
    user_id: str,
    db: AsyncSession,
) -> dict[str, Any]:
    done_with = _extract_done_with(arguments)
    handler_args = _handler_args(arguments)
    try:
        handler = _TOOL_HANDLERS[name]
        result = await handler(handler_args, user_id, db)
        result = await asyncio.to_thread(_sanitize, result)
        _log_toolraw(name, result)
        out: dict[str, Any] = {"tool": name, "status": "ok", "result": result}
        if done_with:
            out["_done_with"] = done_with
            logger.tool("  %s signalled done with: %s", name, list(done_with.keys()))
        return out
    except (
        SQLAlchemyError,
        httpx.HTTPError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        json.JSONDecodeError,
        asyncio.TimeoutError,
        RuntimeError,
    ) as e:
        logger.tool("Tool '%s' crashed: %s", name, str(e))
        logger.exception("Tool '%s' failed", name)
        out_err: dict[str, Any] = {"tool": name, "status": "error", "error": str(e)}
        if done_with:
            out_err["_done_with"] = done_with
        return out_err


def _summarize_metric_shape(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    metrics = result.get("metrics")
    if not isinstance(metrics, dict):
        return ""
    parts = []
    for key, info in metrics.items():
        if not isinstance(info, dict):
            continue
        data = info.get("data") or []
        data_points = info.get("data_points")
        parts.append(f"{key}=data:{len(data)}/daily:{data_points}")
    return " | ".join(parts)


_TOOLRAW_MAX_CHARS = 400

def _log_toolraw(name: str, result: Any):
    shape = _summarize_metric_shape(result)
    if shape:
        logger.toolraw("%s [shape] %s", name, shape)
    logger.toolraw("%s -> %s", name, logger.preview_json(result, limit=_TOOLRAW_MAX_CHARS))
