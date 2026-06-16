import asyncio
import hashlib
import io
import os
import re as _re
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone, timedelta
from typing import Any

from sqlalchemy import select
from models.document import HealthDocument
from models.health_record import HealthMetric, MetricNorm
from services.metric_lens import get_series_unit, primary_series_key
from services.metric_unit_normalizer import scale_norm_for_display

from fastapi import UploadFile, HTTPException

def normalise_name(name: str) -> str:
    n = name.lower().strip()
    n = _re.sub(r"[^a-z0-9\s]", "", n)
    n = _re.sub(r"\s+", " ", n).strip()
    for word in ["premium", "advanced formula", "best seller", "veggie capsules",
                 "veg capsules", "capsules", "capsule", "tablets", "powder",
                 "reduced", "hci", "hcl", "complex", "extract", "supplement"]:
        n = _re.sub(rf"\b{_re.escape(word)}\b", "", n)
    return _re.sub(r"\s+", " ", n).strip()

def clean_text(value: Any, limit: int | None = None) -> str:
    text = _re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit] if limit else text

def parse_iso_date(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt

def parse_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    match = _re.search(r"\d+", str(value).replace(",", ""))
    return int(match.group(0)) if match else None

def parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        match = _re.search(r"\d+(?:\.\d+)?", str(value).replace(",", ""))
        return float(match.group(0)) if match else None

def daily_units_from_text(frequency: str | None) -> float | None:
    text = f"{frequency or ''}".lower()
    if "as_needed" in text or "as needed" in text or "prn" in text:
        return None
    if "twice" in text or "2x" in text or "two" in text:
        return 2.0
    match = _re.search(r"(\d+(?:\.\d+)?)\s*(?:capsules?|tablets?|softgels?|servings?|doses?)\s*(?:per day|daily|/day|a day)", text)
    if match:
        return float(match.group(1))
    if "weekly" in text or "/week" in text:
        return 1 / 7
    if "daily" in text or "per day" in text or "/day" in text:
        return 1.0
    return None

def estimate_supply_duration_days(
    quantity: Any,
    frequency: str | None = None,
    default_daily: bool = False,
) -> int | None:
    qty = parse_optional_int(quantity)
    units = daily_units_from_text(frequency) or (1.0 if default_daily else None)
    if not qty or not units:
        return None
    return max(1, round(qty / units))

def merge_note_strings(existing: str | None, incoming: str | None) -> str | None:
    if not incoming:
        return existing
    parts = [p.strip() for p in (existing or "").split("|") if p.strip()]
    for part in [p.strip() for p in incoming.split("|") if p.strip()]:
        if part not in parts:
            parts.append(part)
    return " | ".join(parts) or None

def compute_supply_status(
    *,
    quantity: Any = None,
    purchase_date: datetime | None = None,
    started_at: datetime | None = None,
    frequency: str | None = None,
    default_daily: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    duration = estimate_supply_duration_days(quantity, frequency, default_daily=default_daily)
    start = started_at or purchase_date
    if not duration or not start:
        return {"status": "unknown", "duration_days": duration, "remaining_days": None, "remaining_percent": None}
    now = now or datetime.now(timezone.utc)
    elapsed = max(0, (now - start).days)
    remaining = max(0, duration - elapsed)
    percent = max(0, min(100, round((remaining / duration) * 100)))
    if remaining == 0:
        status = "out"
    elif remaining <= 7:
        status = "low"
    elif remaining <= 14:
        status = "soon"
    else:
        status = "ok"
    return {
        "status": status,
        "duration_days": duration,
        "remaining_days": remaining,
        "remaining_percent": percent,
        "elapsed_days": elapsed,
        "runs_out_at": (start + timedelta(days=duration)).isoformat(),
    }

def resolve_age_bracket(age: int) -> str:
    if age <= 30:
        return "18-30"
    if age <= 50:
        return "31-50"
    if age <= 70:
        return "51-70"
    return "70+"

def clean_metric_type(raw: str | None) -> str:
    if not raw:
        return ""
    return _re.sub(r"[^a-z0-9_]", "_", raw.lower().strip())

def normalise_sex(raw: str | None) -> str | None:
    if not raw:
        return None
    value = _re.sub(r"[^a-z]", "", str(raw).strip().lower())
    if value in {"m", "male", "man"}:
        return "male"
    if value in {"f", "female", "woman"}:
        return "female"
    return None

async def fetch_user_norms_by_series(db, user_id) -> dict[str, dict[str, Any]]:
    demographics = await get_norm_demographics(db, user_id)
    age = demographics["age"]
    sex = demographics["sex"]
    if not age or not sex:
        return {}

    bracket = resolve_age_bracket(age)
    query = select(MetricNorm).where(
        MetricNorm.age_bracket == bracket,
        MetricNorm.sex == sex,
    )
    rows = (await db.execute(query)).scalars().all()
    raw: dict[str, dict[str, Any]] = {}
    for r in rows:
        raw[r.metric_type] = {
            "percentiles": r.percentiles,
            "optimal_range": r.optimal_range,
            "unit": r.unit,
            "direction": r.direction,
            "conversions": r.conversions or None,
            "aliases": r.aliases or None,
            "source": r.source,
            "summary": r.summary,
        }

    out: dict[str, dict[str, Any]] = {}
    for key, norm in raw.items():
        display_unit = get_series_unit(key) or norm.get("unit")
        out[key] = scale_norm_for_display(norm, display_unit)
    return out


async def get_norm_demographics(db, user_id) -> dict[str, Any]:
    age = None
    sex = None

    age_result = await db.execute(
        select(HealthMetric.value, HealthMetric.record_metadata).where(
            HealthMetric.user_id == user_id,
            HealthMetric.metric_type == "age",
        ).order_by(HealthMetric.recorded_at.desc()).limit(1)
    )
    age_row = age_result.first()
    if age_row:
        age = int(float(age_row[0]))
        meta = age_row[1] or {}
        if isinstance(meta, dict):
            sex = normalise_sex(meta.get("sex"))

    if not age or not sex:
        mem_result = await db.execute(
            select(HealthDocument).where(
                HealthDocument.user_id == user_id,
                HealthDocument.document_type == "memory_note",
            )
        )
        for mem in mem_result.scalars().all():
            ed = mem.extracted_data or {}
            content = ed.get("content") or ""
            if not age:
                age_match = _re.search(r"\bage\s*[:=-]?\s*(\d{1,3})\b", content, _re.IGNORECASE)
                if not age_match:
                    age_match = _re.search(r"\b(\d{1,3})\s*(?:years?\s*old|yo)\b", content, _re.IGNORECASE)
                if age_match:
                    age = int(age_match.group(1))

            if not sex:
                sex_match = _re.search(
                    r"\b(?:sex|biological sex|gender)\s*[:=-]?\s*(male|female|m|f|man|woman)\b",
                    content,
                    _re.IGNORECASE,
                )
                if sex_match:
                    sex = normalise_sex(sex_match.group(1))

            if age and sex:
                break

    return {
        "age": age,
        "sex": sex,
        "missing": [key for key, value in (("age", age), ("sex", sex)) if not value],
    }

def format_snapshot_flag_details(flags: dict | None) -> list[dict]:
    if not flags:
        return []
    details = []
    for key, value in flags.items():
        if isinstance(value, dict):
            detail = {"key": key, **value}
        else:
            detail = {"key": key}
        details.append(detail)
    return details

def compute_flag_valence(flags: dict | None) -> str:
    if not flags:
        return "neutral"
    interpretations = set()
    for value in flags.values():
        if isinstance(value, dict):
            interp = value.get("interpretation")
            if interp:
                interpretations.add(interp)
    if not interpretations:
        return "neutral"
    if interpretations == {"improving"}:
        return "positive"
    if interpretations == {"concerning"}:
        return "negative"
    if "improving" in interpretations and "concerning" in interpretations:
        return "mixed"
    return "neutral"

async def validate_upload(file: UploadFile, max_size: int) -> tuple[bytes, str]:
    if file.headers:
        content_length = file.headers.get("content-length")
        if content_length and int(content_length) > max_size:
            raise HTTPException(status_code=413, detail=f"File too large ({int(content_length) / 1024 / 1024:.0f}MB). Max {max_size / 1024 / 1024:.0f}MB")

    content = await file.read()
    if len(content) > max_size:
        raise HTTPException(status_code=413, detail=f"File too large ({len(content) / 1024 / 1024:.0f}MB). Max {max_size / 1024 / 1024:.0f}MB")

    file_sha256 = (await asyncio.to_thread(hashlib.sha256, content)).hexdigest()
    return content, file_sha256

_PRIMARY_VALUE_KEYS = (
    "systolic", "resting", "total_steps", "score", "total",
    "avg", "active_time_minutes", "drop_60s", "duration_minutes",
)

def extract_scalar_value(raw_value: Any, metric_type: str) -> float:
    if isinstance(raw_value, (int, float)):
        return float(raw_value)
    if isinstance(raw_value, dict):
        for key in _PRIMARY_VALUE_KEYS:
            v = raw_value.get(key)
            if isinstance(v, (int, float)):
                return float(v)
        for v in raw_value.values():
            if isinstance(v, (int, float)):
                return float(v)
    return 0.0

def detect_export_format_from_bytes(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
            names = [n.lower() for n in zf.namelist()]
            if any("com.samsung.health." in n or "com.samsung.shealth." in n for n in names):
                return "samsung_health"
            if any(n.endswith("export.xml") for n in names):
                return "apple_health"
            if any(n.endswith(".fit") for n in names):
                return "garmin"
            if any("fitbit" in n for n in names):
                return "fitbit"
            db_names = [n for n in zf.namelist() if n.lower().endswith(".db")]
            if db_names:
                with zf.open(db_names[0]) as dbfile:
                    db_bytes = dbfile.read()
                with tempfile.NamedTemporaryFile(delete=False, suffix=".db") as tmp:
                    tmp.write(db_bytes)
                    tmp_path = tmp.name
                try:
                    conn = sqlite3.connect(tmp_path)
                    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                    conn.close()
                    if "steps_record_table" in tables and "heart_rate_record_table" in tables:
                        return "health_connect"
                except (sqlite3.DatabaseError, sqlite3.OperationalError):
                    pass
                finally:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
    except (zipfile.BadZipFile, OSError):
        pass
    return "unknown"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".xml", ".html"}
PDF_EXTENSIONS = {".pdf"}

_EXT_MIME_MAP = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".pdf": "application/pdf",
}

def classify_file_ext(ext: str) -> tuple[str, str | None]:
    if ext in TEXT_EXTENSIONS:
        return "text", None
    if ext in IMAGE_EXTENSIONS:
        return "image", _EXT_MIME_MAP.get(ext, "image/jpeg")
    if ext in PDF_EXTENSIONS:
        return "pdf", "application/pdf"
    return "text", None

def build_research_preview_from_record(record, source: str) -> dict[str, Any]:
    return {
        "canonical_name": record.canonical_name,
        "aliases": record.aliases or [],
        "scientific_rating": record.scientific_rating,
        "rating_source": source,
        "quick_summary": record.quick_summary,
        "researched_at": record.researched_at.isoformat() if record.researched_at else None,
    }

def build_research_preview_from_suggestion(suggestion: dict, fallback: str) -> dict[str, Any]:
    return {
        "canonical_name": suggestion.get("canonical") or suggestion.get("name") or fallback,
        "aliases": suggestion.get("aliases") or [],
        "scientific_rating": suggestion.get("scientific_rating"),
        "rating_source": suggestion.get("rating_source") or ("autocomplete" if suggestion.get("scientific_rating") else None),
        "quick_summary": suggestion.get("quick_summary") or suggestion.get("description") or "",
        "in_research_db": suggestion.get("in_research_db", False),
    }
