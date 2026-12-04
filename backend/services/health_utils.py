import hashlib
import os
import re as _re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import date, datetime, timezone, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import Text, func, select
from sqlalchemy.dialects.postgresql import array as pg_array

from core.config import get_settings
from models.document import HealthDocument
from models.health_record import HealthMetric, MetricNorm
from models.suggest import SuggestCache
from services.metric_lens import get_series_unit
from services.metric_unit_normalizer import scale_norm_for_display

NORM_BASELINE_BRACKET = "all"
NORM_BASELINE_SEX = "all"

_NAME_NOISE_WORDS = (
    "premium", "advanced formula", "best seller", "veggie capsules",
    "veg capsules", "capsules", "capsule", "tablets", "powder",
    "reduced", "hci", "hcl", "complex", "extract", "supplement",
)
_NAME_NOISE_RE = _re.compile(r"\b(?:" + "|".join(_re.escape(w) for w in _NAME_NOISE_WORDS) + r")\b")
_NAME_NOISE_SQL = r"\y(" + "|".join(_NAME_NOISE_WORDS) + r")\y"

@lru_cache(maxsize=65536)
def _normalise_str(name: str) -> str:
    n = _re.sub(r"\s+", " ", _re.sub(r"[^a-z0-9\s]", "", name.lower()))
    n = _NAME_NOISE_RE.sub("", n)
    return _re.sub(r"\s+", " ", n).strip()

def normalise_name(name: str | None) -> str:
    return _normalise_str(name) if isinstance(name, str) else ""

def normalised_name_sql(column):
    """SQL twin of normalise_name — keep both driven by _NAME_NOISE_WORDS so DB and Python keys agree."""
    stripped = func.regexp_replace(
        func.regexp_replace(func.lower(column), r"[^a-z0-9\s]", "", "g"), r"\s+", " ", "g",
    )
    denoised = func.regexp_replace(stripped, _NAME_NOISE_SQL, "", "g")
    return func.btrim(func.regexp_replace(denoised, r"\s+", " ", "g"))

def _as_aware(value: datetime | date | None) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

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
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # The estimate is only as trustworthy as its inputs: confident when the fields driving the math
    # (started_at, quantity, frequency) are user-confirmed or read from the document, not guesses.
    # The UI softens run-out badges ("likely…") when not confident (Rule 32). No field is special-cased.
    prov = provenance or {}
    confident = all(prov.get(f) in ("user", "extracted") for f in ("started_at", "quantity", "frequency"))
    duration = estimate_supply_duration_days(quantity, frequency, default_daily=default_daily)
    start = _as_aware(started_at or purchase_date)
    if not duration or not start:
        return {"status": "unknown", "duration_days": duration, "remaining_days": None, "remaining_percent": None, "confident": confident}
    now = _as_aware(now) or datetime.now(timezone.utc)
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
        "confident": confident,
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

async def fetch_user_norms_by_series(db, user_id, demographics: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    demographics = demographics or await get_user_demographics(db, user_id)
    age = demographics["age"]
    sex = demographics["sex"]

    lookups = [(NORM_BASELINE_BRACKET, NORM_BASELINE_SEX)]
    if age and sex:
        lookups.append((resolve_age_bracket(age), sex))

    raw: dict[str, dict[str, Any]] = {}
    for bracket, lookup_sex in lookups:
        rows = (await db.execute(
            select(MetricNorm).where(
                MetricNorm.age_bracket == bracket,
                MetricNorm.sex == lookup_sex,
            )
        )).scalars().all()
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


def _extract_demographics_from_text(content: str, age: int | None = None, sex: str | None = None) -> tuple[int | None, str | None]:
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

    return age, sex

async def get_user_demographics(db, user_id) -> dict[str, Any]:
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
        age = parse_optional_int(age_row[0])
        meta = age_row[1] or {}
        if isinstance(meta, dict):
            sex = normalise_sex(meta.get("sex"))

    if not age or not sex:
        mem_result = await db.execute(
            select(HealthDocument.extracted_data).where(
                HealthDocument.user_id == user_id,
                HealthDocument.document_type == "memory_note",
            ).order_by(HealthDocument.recorded_at.desc())
        )
        for ed in mem_result.scalars().all():
            content = (ed.get("content") or "") if isinstance(ed, dict) else ""
            age, sex = _extract_demographics_from_text(content, age, sex)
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

_SQLITE_HEADER = b"SQLite format 3\x00"

def _sqlite_tables(zf: zipfile.ZipFile, member: str) -> set[str]:
    if zf.getinfo(member).file_size > get_settings().ZIP_MAX_UNCOMPRESSED_BYTES:
        return set()
    with zf.open(member) as src:
        if src.read(len(_SQLITE_HEADER)) != _SQLITE_HEADER:
            return set()
    with tempfile.NamedTemporaryFile(delete=False, suffix=".db") as tmp:
        tmp_path = tmp.name
        with zf.open(member) as src:
            shutil.copyfileobj(src, tmp, length=1024 * 1024)
    try:
        conn = sqlite3.connect(tmp_path)
        try:
            return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    except (sqlite3.DatabaseError, sqlite3.OperationalError):
        return set()
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

def _detect_export_format(zf: zipfile.ZipFile) -> str:
    members = zf.namelist()
    names = [n.lower() for n in members]
    if any("com.samsung.health." in n or "com.samsung.shealth." in n for n in names):
        return "samsung_health"
    if any(n.endswith("export.xml") for n in names):
        return "apple_health"
    if any(n.endswith(".fit") for n in names):
        return "garmin"
    if any("fitbit" in n for n in names):
        return "fitbit"
    db_members = [m for m in members if m.lower().endswith(".db")]
    if db_members:
        tables = _sqlite_tables(zf, db_members[0])
        if "steps_record_table" in tables and "heart_rate_record_table" in tables:
            return "health_connect"
    return "unknown"

def detect_export_format_from_path(path: str) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            return _detect_export_format(zf)
    except (zipfile.BadZipFile, OSError):
        return "unknown"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".xml", ".html"}
PDF_EXTENSIONS = {".pdf"}
UNSUPPORTED_BINARY_EXTENSIONS = {
    ".docx", ".doc", ".xlsx", ".xls", ".rtf", ".odt", ".ods", ".odp", ".pptx", ".ppt",
}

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
    if ext in UNSUPPORTED_BINARY_EXTENSIONS:
        return "unsupported_binary", None
    return "text", None

async def research_records_map(db, research_model, canonical_keys) -> dict[str, Any]:
    """Batch lookup: normalised key -> research row, matched on canonical name or any alias via the
    GIN-indexed alias_keys column. DB-only (no suggest/LLM) so read paths trust stored identity."""
    keys = sorted({k for k in canonical_keys if k})
    if not keys:
        return {}
    result = await db.execute(
        select(research_model).where(research_model.alias_keys.has_any(pg_array(keys, type_=Text)))
    )
    records = result.scalars().all()
    wanted = set(keys)
    out: dict[str, Any] = {}
    for record in records:
        canonical_key = normalise_name(record.canonical_name)
        if canonical_key in wanted:
            out[canonical_key] = record
    for record in records:
        for key in record.alias_keys or []:
            if key in wanted:
                out.setdefault(key, record)
    return out

def suggest_query_hash(query: str, category: str) -> str:
    return hashlib.md5(f"{category}:{normalise_name(query)}".encode()).hexdigest()

async def suggest_ratings_map(db, category: str, names: dict[str, list[str]]) -> dict[str, str]:
    candidates = {
        key: [suggest_query_hash(name, category) for name in dict.fromkeys(n for n in key_names if n)]
        for key, key_names in names.items()
    }
    hashes = {h for key_hashes in candidates.values() for h in key_hashes}
    if not hashes:
        return {}
    result = await db.execute(
        select(SuggestCache.query_hash, SuggestCache.suggestions).where(SuggestCache.query_hash.in_(list(hashes)))
    )
    ratings: dict[str, str] = {}
    for query_hash, suggestions in result.all():
        top = suggestions[0] if isinstance(suggestions, list) and suggestions else None
        rating = top.get("suggested_rating") if isinstance(top, dict) else None
        if rating:
            ratings[query_hash] = rating
    return {
        key: rating
        for key, key_hashes in candidates.items()
        if (rating := next((ratings[h] for h in key_hashes if h in ratings), None))
    }

def build_research_preview_from_record(record, source: str) -> dict[str, Any]:
    return {
        "canonical_name": record.canonical_name,
        "aliases": record.aliases or [],
        "scientific_rating": record.scientific_rating,
        "rating_source": source,
        "quick_summary": record.quick_summary,
        "in_research_db": True,
        "researched_at": record.researched_at.isoformat() if record.researched_at else None,
    }

def build_research_preview_from_suggestion(suggestion: dict, fallback: str) -> dict[str, Any]:
    return {
        "canonical_name": suggestion.get("canonical") or suggestion.get("name") or fallback,
        "aliases": suggestion.get("aliases") or [],
        "scientific_rating": suggestion.get("scientific_rating"),
        "rating_source": suggestion.get("rating_source") or ("suggest" if suggestion.get("scientific_rating") else None),
        "quick_summary": suggestion.get("quick_summary") or suggestion.get("description") or "",
        "in_research_db": suggestion.get("in_research_db", False),
        "researched_at": None,
    }