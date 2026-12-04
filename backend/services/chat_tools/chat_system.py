from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import class_mapper

from core.user_time import user_time_context
from models.chat import ChatMessage, Conversation
from models.user import User
from .helpers import ADMIN_HIDDEN_COLUMNS, ADMIN_READONLY_COLUMNS, TABLE_MODELS, _model_to_dict
from services.document_lifecycle import delete_health_document
from services.health_utils import get_user_demographics, parse_iso_date

SYSTEM_SCHEMAS = [
    {
        "name": "get_user_profile",
        "cost": "low",
        "description": "Get basic info about the user (name, email, age, sex, timezone, local time, locale, and location).",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "admin_records",
        "cost": "low",
        "description": "Admin/power-user database record tool. Use action='describe' to inspect table schema, action='get' to fetch a record, action='update' to update fields, and action='delete' to delete a record. Rare correction workflow only; prefer domain tools for normal health data changes.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["describe", "get", "update", "delete"],
                    "description": "Operation to perform."
                },
                "table_name": {
                    "type": "string",
                    "enum": ["health_metrics", "supplement_stack", "medication_stack", "diagnosis_list", "health_documents", "email_archives", "conversations", "chat_messages", "users"],
                    "description": "The table to inspect or mutate."
                },
                "record_id": {
                    "type": "string",
                    "description": "Record UUID. Required for get, update, and delete."
                },
                "fields": {
                    "type": "object",
                    "description": "For update: key-value pairs of columns to update. Only include fields you want to change. Use ISO format for dates/times. For JSONB columns, pass a full object."
                }
            },
            "required": ["action", "table_name"]
        }
    },
]

async def _get_user_profile(_args: dict, user_id: str, db: AsyncSession) -> dict:
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        return {"error": "User not found"}

    demographics = await get_user_demographics(db, user_id)

    return {
        "email": user.email,
        "full_name": user.full_name,
        "age": demographics["age"],
        "sex": demographics["sex"],
        "time_context": user_time_context(user),
    }

async def _describe_table(args: dict, _user_id: str, _db: AsyncSession) -> list[dict]:
    model = TABLE_MODELS.get(args["table_name"])
    if not model:
        raise ValueError(f"Unknown table: {args['table_name']}")

    columns = []
    for col in class_mapper(model).iterate_properties:
        if hasattr(col, "columns") and col.key not in ADMIN_HIDDEN_COLUMNS:
            c = col.columns[0]
            col_type = str(c.type)
            columns.append({
                "name": col.key,
                "type": col_type,
                "nullable": c.nullable,
                "read_only": col.key in ADMIN_READONLY_COLUMNS,
            })
    return columns

def _writable_columns(model: Any) -> set[str]:
    return {c.key for c in class_mapper(model).column_attrs} - ADMIN_READONLY_COLUMNS

def _owner_clause(model: Any, user_id: str):
    if model is User:
        return model.id == user_id
    if model is ChatMessage:
        return model.conversation_id.in_(select(Conversation.id).where(Conversation.user_id == user_id))
    return model.user_id == user_id

async def _resolve_record(table_name: str, record_id: str, user_id: str, db: AsyncSession) -> tuple[Any, Any]:
    model = TABLE_MODELS.get(table_name)
    if not model:
        raise ValueError(f"Unknown table: {table_name}")
    query = select(model).where(model.id == UUID(record_id), _owner_clause(model, user_id))
    result = await db.execute(query)
    record = result.scalar_one_or_none()
    if not record:
        raise ValueError("Record not found")
    return model, record

async def _get_record(args: dict, user_id: str, db: AsyncSession) -> dict:
    _, record = await _resolve_record(args["table_name"], args["record_id"], user_id, db)
    return _model_to_dict(record)

async def _update_record(args: dict, user_id: str, db: AsyncSession) -> dict:
    model, record = await _resolve_record(args["table_name"], args["record_id"], user_id, db)

    fields = args.get("fields", {})
    writable = _writable_columns(model)
    applied = []
    skipped = []
    for key, val in fields.items():
        if key not in writable:
            skipped.append(key)
            continue
        col_type = str(getattr(model, key).type) if hasattr(getattr(model, key), "type") else ""
        if any(t in col_type.lower() for t in ("timestamp", "datetime", "date")) and isinstance(val, str):
            val = parse_iso_date(val)
        setattr(record, key, val)
        applied.append(key)

    if not applied:
        available = sorted(writable)
        return {
            "updated": False,
            "record_id": args["record_id"],
            "table": args["table_name"],
            "skipped_fields": skipped,
            "available_columns": available,
            "message": f"None of the provided fields ({', '.join(skipped)}) exist on {args['table_name']}. Available columns: {', '.join(available)}.",
        }

    await db.commit()
    await db.refresh(record)
    result = _model_to_dict(record)
    if skipped:
        result["_skipped_fields"] = skipped
        result["_note"] = f"Skipped unknown or read-only fields: {', '.join(skipped)}. Use admin_records action='describe' to see valid columns."
    return result

async def _delete_record(args: dict, user_id: str, db: AsyncSession) -> dict:
    if args["table_name"] == "users":
        raise ValueError("Account deletion is only available from Settings, not via admin_records")
    _, record = await _resolve_record(args["table_name"], args["record_id"], user_id, db)

    if args["table_name"] == "health_documents":
        deleted = await delete_health_document(db, user_id, record)
        return {"deleted": True, "table": args["table_name"], "record_id": args["record_id"], "projections_deleted": deleted}

    await db.delete(record)
    await db.commit()
    return {"deleted": True, "table": args["table_name"], "record_id": args["record_id"]}

async def _admin_records(args: dict, user_id: str, db: AsyncSession):
    action = args["action"]
    if action == "describe":
        return await _describe_table(args, user_id, db)
    if action == "get":
        if not args.get("record_id"):
            raise ValueError("record_id is required for action='get'")
        return await _get_record(args, user_id, db)
    if action == "update":
        if not args.get("record_id"):
            raise ValueError("record_id is required for action='update'")
        if not isinstance(args.get("fields"), dict):
            raise ValueError("fields object is required for action='update'")
        return await _update_record(args, user_id, db)
    if action == "delete":
        if not args.get("record_id"):
            raise ValueError("record_id is required for action='delete'")
        return await _delete_record(args, user_id, db)
    raise ValueError("action must be describe, get, update, or delete")

SYSTEM_HANDLERS = {
    "get_user_profile": _get_user_profile,
    "admin_records": _admin_records,
}