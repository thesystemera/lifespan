from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from sqlalchemy import desc
from sqlalchemy.orm import class_mapper
from core.config import get_settings
from models.health_record import HealthMetric, SupplementStack, MedicationStack, DiagnosisList
from models.document import HealthDocument
from models.integration import EmailArchive
from models.chat import Conversation, ChatMessage
from models.user import User
settings = get_settings()

TABLE_MODELS: dict[str, Any] = {
    "health_metrics": HealthMetric,
    "supplement_stack": SupplementStack,
    "medication_stack": MedicationStack,
    "diagnosis_list": DiagnosisList,
    "health_documents": HealthDocument,
    "email_archives": EmailArchive,
    "conversations": Conversation,
    "chat_messages": ChatMessage,
    "users": User,
}

ADMIN_HIDDEN_COLUMNS = {"password_hash", "token_version", "stripe_customer_id", "embedding"}
ADMIN_READONLY_COLUMNS = ADMIN_HIDDEN_COLUMNS | {
    "id", "user_id", "conversation_id", "created_by_user_id", "email", "tier",
    "document_space", "file_key", "file_sha256", "file_size", "external_id", "permissions", "created_at", "updated_at",
}

def _model_to_dict(instance: Any) -> dict:
    result = {}
    for col in class_mapper(type(instance)).iterate_properties:
        if hasattr(col, "columns") and col.key not in ADMIN_HIDDEN_COLUMNS:
            val = getattr(instance, col.key)
            if isinstance(val, datetime):
                val = val.isoformat()
            elif isinstance(val, Decimal):
                val = float(val)
            result[col.key] = val
    return result

def _sanitize(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize(v) for v in obj]
    return obj

SORT_VALUES = ["recent", "oldest", "name", "name_desc"]

def apply_sort(query, sort, date_col, name_col):
    if sort == "name":
        return query.order_by(name_col)
    if sort == "name_desc":
        return query.order_by(desc(name_col))
    if sort == "oldest":
        return query.order_by(date_col)
    return query.order_by(desc(date_col))