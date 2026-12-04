import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, or_

from core.config import get_settings

SYSTEM_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")

DOCUMENT_SPACE_USER = "user"
DOCUMENT_SPACE_SYSTEM = "system"
DOCUMENT_SPACE_SHARED = "shared"

USER_DIRECTORIES = {
    "lab_results",
    "medication",
    "supplement",
    "appointment",
    "imaging",
    "gp_notes",
    "discharge_summary",
    "vaccination",
    "correspondence",
    "wearable_export",
    "wearable_sync",
    "memory_note",
    "analysis_insight",
    "analysis_report",
    "manual_metric",
    "diagnosis",
    "integrations",
    "scratchpad",
    "other",
}

SYSTEM_DIRECTORIES = {"legal"}
SHARED_DIRECTORIES = {"bug_reports"}

NON_PROJECTABLE_DOCUMENT_TYPES = frozenset({"bug_report", "legal", "scratchpad"})

DOCUMENT_DIRECTORIES = {
    **{name: {"space": DOCUMENT_SPACE_USER, "read": "owner", "write": "owner"} for name in USER_DIRECTORIES},
    "legal": {"space": DOCUMENT_SPACE_SYSTEM, "read": "public", "write": "system"},
    "bug_reports": {"space": DOCUMENT_SPACE_SHARED, "read": "creator_or_admin", "write": "submit"},
}

UPLOADS_URL_PREFIX = "/api/uploads/"

DIRECTORY_ALIASES = {
    "bug_report": "bug_reports",
}

def normalize_document_directory(document_type: str | None, directory: str | None = None) -> str:
    raw = (directory or document_type or "").strip().lower()
    if not raw:
        raise ValueError("Document directory is required")
    return DIRECTORY_ALIASES.get(raw, raw)

def document_space_for_directory(directory: str) -> str:
    try:
        return DOCUMENT_DIRECTORIES[directory]["space"]
    except KeyError:
        raise ValueError(f"Unknown document directory: {directory}")

def assert_document_location(directory: str, document_space: str) -> None:
    expected = document_space_for_directory(directory)
    if document_space != expected:
        raise ValueError(
            f"Document directory '{directory}' belongs to '{expected}', not '{document_space}'"
        )

def default_permissions(space: str) -> dict:
    if space == DOCUMENT_SPACE_SYSTEM:
        return {"read": "public", "write": "system"}
    if space == DOCUMENT_SPACE_SHARED:
        return {"read": "creator_or_admin", "write": "submit_only"}
    if space == DOCUMENT_SPACE_USER:
        return {"read": "owner", "write": "owner"}
    raise ValueError(f"Unknown document space: {space}")

def document_read_filter(document_model, user_id, *, is_admin: bool = False):
    shared_readable = (
        document_model.document_space == DOCUMENT_SPACE_SHARED
        if is_admin
        else and_(
            document_model.document_space == DOCUMENT_SPACE_SHARED,
            document_model.created_by_user_id == user_id,
        )
    )
    return and_(
        or_(
            document_model.user_id == user_id,
            document_model.document_space == DOCUMENT_SPACE_SYSTEM,
            shared_readable,
        ),
        document_expiry_filter(document_model),
    )

def document_expiry_filter(document_model):
    now_iso = datetime.now(timezone.utc).isoformat()
    return or_(
        document_model.document_type != "scratchpad",
        document_model.extracted_data["_expires_at"].astext.is_(None),
        document_model.extracted_data["_expires_at"].astext > now_iso,
    )

def document_write_filter(document_model, user_id):
    return or_(
        document_model.user_id == user_id,
        and_(
            document_model.document_space == DOCUMENT_SPACE_SHARED,
            document_model.directory != "bug_reports",
            document_model.created_by_user_id == user_id,
        ),
    )

def local_storage_path(file_key: str) -> str:
    base = os.path.realpath(get_settings().LOCAL_UPLOAD_DIR)
    path = os.path.realpath(os.path.join(base, file_key))
    if os.path.commonpath([base, path]) != base:
        raise ValueError(f"Storage key escapes upload directory: {file_key!r}")
    return path
