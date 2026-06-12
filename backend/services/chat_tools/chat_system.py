import asyncio
import os
import re as _re

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import class_mapper

from core.config import get_settings
from core.user_time import user_time_context
from .helpers import TABLE_MODELS, USER_SCOPED_TABLES, _model_to_dict, User
from .chat_memory import _select_user_memories, _memory_content
from services.health_utils import parse_iso_date, normalise_sex

settings = get_settings()

SYSTEM_SCHEMAS = [
    {
        "name": "get_user_profile",
        "cost": "low",
        "description": "Get basic info about the user (name, email, age, sex, timezone, local time, locale, and location). Scans memory files for demographics saved via manage_memory(action='save').",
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

    age = None
    sex = None
    mem_result = await db.execute(_select_user_memories(user_id))
    for mem in mem_result.scalars().all():
        content = _memory_content(mem)
        if not age:
            m = _re.search(r"\bage\s*[:=-]?\s*(\d{1,3})\b", content, _re.IGNORECASE)
            if not m:
                m = _re.search(r"\b(\d{1,3})\s*(?:years?\s*old|yo)\b", content, _re.IGNORECASE)
            if m:
                age = int(m.group(1))
        if not sex:
            m = _re.search(
                r"\b(?:sex|biological sex|gender)\s*[:=-]?\s*(male|female|m|f|man|woman)\b",
                content, _re.IGNORECASE,
            )
            if m:
                sex = normalise_sex(m.group(1))
        if age and sex:
            break

    return {
        "email": user.email,
        "full_name": user.full_name,
        "age": age,
        "sex": sex,
        "time_context": user_time_context(user),
    }

async def _describe_table(args: dict, _user_id: str, _db: AsyncSession) -> list[dict]:
    model = TABLE_MODELS.get(args["table_name"])
    if not model:
        raise ValueError(f"Unknown table: {args['table_name']}")

    columns = []
    for col in class_mapper(model).iterate_properties:
        if hasattr(col, "columns"):
            c = col.columns[0]
            col_type = str(c.type)
            columns.append({
                "name": col.key,
                "type": col_type,
                "nullable": c.nullable,
            })
    return columns

async def _resolve_record(table_name: str, record_id: str, user_id: str, db: AsyncSession) -> tuple[Any, Any]:
    model = TABLE_MODELS.get(table_name)
    if not model:
        raise ValueError(f"Unknown table: {table_name}")
    query = select(model).where(model.id == UUID(record_id))
    if table_name in USER_SCOPED_TABLES:
        query = query.where(model.user_id == user_id)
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
    applied = []
    skipped = []
    for key, val in fields.items():
        if not hasattr(record, key):
            skipped.append(key)
            continue
        col_type = str(getattr(model, key).type) if hasattr(getattr(model, key), "type") else ""
        if any(t in col_type.lower() for t in ("timestamp", "datetime", "date")) and isinstance(val, str):
            val = parse_iso_date(val)
        setattr(record, key, val)
        applied.append(key)

    if not applied:
        available = [c.key for c in class_mapper(model).iterate_properties if hasattr(c, "columns")]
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
        result["_note"] = f"Skipped unknown fields: {', '.join(skipped)}. Use admin_records action='describe' to see valid columns."
    return result

async def _delete_record(args: dict, user_id: str, db: AsyncSession) -> dict:
    _, record = await _resolve_record(args["table_name"], args["record_id"], user_id, db)

    if args["table_name"] == "health_documents":
        file_path = os.path.join(settings.LOCAL_UPLOAD_DIR, record.file_key)
        if os.path.exists(file_path):
            try:
                await asyncio.to_thread(os.remove, file_path)
            except (OSError, RuntimeError):
                pass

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
