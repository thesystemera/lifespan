import asyncio
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.document_ingest import create_generated_document
from services.document_schemas import (
    PROVENANCE_USER,
    chat_tool_properties,
    collect_values,
    manual_create_item,
    surface_field_names,
    tracker_display_columns,
    tracker_field_values,
    update_field_plan,
)
from services.document_sync import find_active_tracked
from services.health_utils import compute_supply_status, normalise_name, parse_iso_date
from services.research_supplement import find_canonical as find_canonical_supplement, get_or_research as research_supplement
from services.research_medication import find_canonical as find_canonical_medication, get_or_research as research_medication
from services.research_diagnosis import find_canonical as find_canonical_diagnosis, get_or_research as research_diagnosis
from services.tracked_entity import build_manual_extracted_data, create_tracked_record, entity_research_cascade, resolve_entity_identity

from models.health_record import (
    SupplementStack, MedicationStack, DiagnosisList,
    SupplementResearch, MedicationResearch, DiagnosisResearch,
)
from .helpers import SORT_VALUES, apply_sort

# Supplements, medications, diagnoses are three names for ONE tracked-entity process.
# Per-domain differences live here as data; the handlers below are generic.
TRACKED_DOMAINS: dict[str, dict] = {
    "supplements": {
        "category": "supplement", "noun": "supplement", "model": SupplementStack,
        "name_field": "supplement_name", "find_fn": find_canonical_supplement, "title_prefix": "Chat Supplement",
        "supply": True, "has_active": True, "date_mode": "supply", "stop_creates_doc": True,
        "active_py": lambda r: r.stopped_at is None,
        "research": {"model": SupplementResearch, "research_fn": research_supplement, "notfound_noun": "supplement"},
    },
    "medications": {
        "category": "medication", "noun": "medication", "model": MedicationStack,
        "name_field": "medication_name", "find_fn": find_canonical_medication, "title_prefix": "Chat Medication",
        "supply": True, "has_active": True, "date_mode": "supply", "frequency_default": "daily", "stop_creates_doc": True,
        "active_py": lambda r: r.stopped_at is None,
        "research": {"model": MedicationResearch, "research_fn": research_medication, "notfound_noun": "medication"},
    },
    "diagnoses": {
        "category": "diagnosis", "noun": "diagnosis", "model": DiagnosisList,
        "name_field": "diagnosis_name", "find_fn": find_canonical_diagnosis, "title_prefix": "Chat Diagnosis",
        "supply": False, "has_active": False, "date_mode": "event", "stop_creates_doc": False,
        "active_py": lambda r: r.status != "resolved",
        "research": {"model": DiagnosisResearch, "research_fn": research_diagnosis, "notfound_noun": "condition"},
    },
}

# Read-surface output columns derive from the registry (SSOT) — a new tracker field auto-surfaces.
for _kind, _domain in TRACKED_DOMAINS.items():
    _domain["output_fields"] = tracker_display_columns(_kind)

_KIND_BY_SINGULAR = {"supplement": "supplements", "medication": "medications", "diagnosis": "diagnoses"}

_TRACKED_FIELD_PROPS: dict = {}
for _kind, _domain in TRACKED_DOMAINS.items():
    for _action in ("create", "update"):
        _props, _ = chat_tool_properties(_kind, _action)
        for _fname, _fprop in _props.items():
            if _fname != _domain["name_field"]:
                _TRACKED_FIELD_PROPS.setdefault(_fname, _fprop)

def _kind_field_help() -> str:
    parts = []
    for kind, domain in TRACKED_DOMAINS.items():
        fields = [f for f in surface_field_names(kind, "create") if f != domain["name_field"]]
        parts.append(f"{kind}: name, {', '.join(fields)}")
    return " | ".join(parts)

TRACKED_SCHEMAS = [
    {
        "name": "query_tracked",
        "cost": "low",
        "description": "List the user's tracked health entities of one kind. kind='supplements' (the stack), 'medications', or 'diagnoses'. Returns document facts plus supply status (supplements/medications) or status/severity (diagnoses).",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(TRACKED_DOMAINS.keys()), "description": "Which tracked entity to list."},
                "sort": {"type": "string", "enum": SORT_VALUES, "description": "Sort order. Default 'recent' (newest first)."},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "manage_tracked",
        "cost": "low",
        "description": (
            "Create or update a tracked health entity — supplement, medication, or diagnosis are three variants "
            "of one record. Set `kind` and `action`, and `name`. Fields by kind — " + _kind_field_help() +
            ". Only fields valid for the chosen kind are applied; others are ignored. Setting stopped_at "
            "(supplements/medications) marks it inactive; for diagnoses use status='resolved' with resolved_at. "
            "On update, name is fuzzy-matched ('mag' -> 'Magnesium Glycinate')."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(TRACKED_DOMAINS.keys()), "description": "Which tracked entity: supplements, medications, or diagnoses."},
                "action": {"type": "string", "enum": ["create", "update"], "description": "create adds a new entity; update modifies or stops an existing one."},
                "name": {"type": "string", "description": "Entity name. On create it's the new name; on update it's fuzzy-matched against existing entities of this kind."},
                **_TRACKED_FIELD_PROPS,
            },
            "required": ["kind", "action", "name"],
        },
    },
]

def _serialize(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value

def _tracked_output(row, domain: dict) -> dict:
    out = {
        "id": str(row.id),
        "name": getattr(row, domain["name_field"]),
        "canonical_name": row.canonical_name,
        "field_provenance": row.field_provenance or {},
    }
    for col in domain["output_fields"]:
        out[col] = _serialize(getattr(row, col))
    if domain["supply"]:
        out["supply"] = compute_supply_status(
            quantity=row.quantity, purchase_date=row.purchase_date,
            started_at=row.started_at, frequency=row.frequency,
            provenance=row.field_provenance,
        )
    if domain["has_active"]:
        out["active"] = row.stopped_at is None
    return out

async def _query_tracked(args: dict, user_id: str, db: AsyncSession) -> list[dict] | dict:
    domain = TRACKED_DOMAINS.get(args.get("kind"))
    if not domain:
        return {"error": "kind must be supplements, medications, or diagnoses"}
    model = domain["model"]
    query = apply_sort(
        select(model).where(model.user_id == user_id),
        args.get("sort", "recent"), model.created_at, getattr(model, domain["name_field"]),
    )
    rows = (await db.execute(query)).scalars().all()
    return [_tracked_output(r, domain) for r in rows]

def _finalize_create_dates(domain: dict, values: dict) -> datetime:
    now = datetime.now(timezone.utc)
    if domain["date_mode"] == "supply":
        purchase_date = values.get("purchase_date")
        started_at = values.get("started_at") or purchase_date or now
        values["started_at"] = started_at
        if domain.get("frequency_default") and not values.get("frequency"):
            values["frequency"] = domain["frequency_default"]
        return started_at
    diagnosed_at = values.get("diagnosed_at") or now
    values["diagnosed_at"] = diagnosed_at
    values["status"] = values.get("status") or "active"
    return diagnosed_at

async def _create_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict) -> dict:
    name = (args.get("name") or "").strip()
    if not name or len(name) < 2:
        raise ValueError(f"{domain['noun']} name is too short or invalid")
    identity = await resolve_entity_identity(name, kind, db, domain["find_fn"])
    existing = await find_active_tracked(db, domain["model"], user_id, identity["canonical_key"])
    if existing:
        out = _tracked_output(existing, domain)
        out["duplicate"] = True
        out["message"] = f"'{name}' is already tracked as '{getattr(existing, domain['name_field'])}'. Use manage_tracked action='update' to modify it."
        return out
    values = collect_values(kind, "create", {**args, domain["name_field"]: name}, date_parser=parse_iso_date)
    values[domain["name_field"]] = name
    recorded_at = _finalize_create_dates(domain, values)
    record = await create_tracked_record(
        db,
        user_id=user_id,
        name=name,
        category=domain["category"],
        array_key=kind,
        model_cls=domain["model"],
        find_fn=domain["find_fn"],
        identity=identity,
        item=manual_create_item(kind, values),
        field_values=tracker_field_values(kind, values),
        recorded_at=recorded_at,
        title_prefix=domain["title_prefix"],
        raw_summary=f"{domain['title_prefix']}: {name}",
        content_md=f"# {domain['title_prefix']}: {name}\n\n{args.get('notes', '')}".strip(),
        raw_notes=args.get("notes", f"AI-created: {name}"),
        source="chat",
        confidence=0.9,
    )
    out = _tracked_output(record, domain)
    out["timeline_document_id"] = str(record.source_document_id)
    return out

async def _stop_document(db: AsyncSession, user_id: str, domain: dict, kind: str, row, stopped_at: datetime) -> None:
    label = domain["noun"].title()
    entity_name = getattr(row, domain["name_field"])
    await create_generated_document(
        db,
        user_id=user_id,
        document_type=domain["category"],
        title=f"Stopped {label}: {entity_name}",
        extracted_data=build_manual_extracted_data(
            category=domain["category"], array_key=kind,
            item={"name": entity_name}, recorded_at=stopped_at,
            raw_summary=f"Stopped {entity_name}", confidence=0.9, source="chat",
            extra_meta={"action": "stopped", f"{domain['noun']}_id": str(row.id)},
        ),
        content_md=f"# Stopped {label}: {entity_name}",
        raw_notes=f"AI-updated: stopped {entity_name}",
        recorded_at=stopped_at,
    )

async def _update_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict) -> dict:
    name = (args.get("name") or "").strip()
    if not name or len(name) < 2:
        raise ValueError(f"{domain['noun']} name is too short or invalid")
    model = domain["model"]
    name_field = domain["name_field"]
    norm = normalise_name(name)
    all_rows = (await db.execute(select(model).where(model.user_id == user_id))).scalars().all()
    matches = []
    for row in all_rows:
        row_norm = normalise_name(getattr(row, name_field))
        if row_norm == norm or norm in row_norm or row_norm in norm:
            matches.append(row)
    if len(matches) > 1:
        exact = [m for m in matches if normalise_name(getattr(m, name_field)) == norm]
        if exact:
            matches = exact
    if not matches:
        active_names = [getattr(r, name_field) for r in all_rows if domain["active_py"](r)]
        return {
            "found": False, "name": name, "active": active_names,
            "message": f"'{name}' is not in your {kind}. Active: {', '.join(active_names) if active_names else '(none)'}. Re-run query_tracked if you need exact names.",
        }
    if len(matches) > 1:
        return {
            "found": True, "multiple": True, "name": name,
            "matches": [{"id": str(m.id), "name": getattr(m, name_field), "active": domain["active_py"](m)} for m in matches],
            "message": f"Multiple {kind} match '{name}'. Ask the user which one they mean.",
        }
    row = matches[0]
    changes: dict = {}
    prov = dict(row.field_provenance or {})
    for field, column, fkind in update_field_plan(kind):
        if field == name_field or field not in args:
            continue
        value = args[field]
        if fkind == "date":
            if value is None:
                continue
            try:
                value = parse_iso_date(value.strip()) if isinstance(value, str) else value
            except (ValueError, AttributeError):
                value = datetime.now(timezone.utc)
        elif fkind in ("text", "array"):
            value = value or None
        changes[field] = {"from": _serialize(getattr(row, column)), "to": _serialize(value)}
        setattr(row, column, value)
        prov[column] = PROVENANCE_USER
        if field == "stopped_at" and value and domain["stop_creates_doc"]:
            await _stop_document(db, user_id, domain, kind, row, value)
    if not changes:
        return {"id": str(row.id), "name": getattr(row, name_field), "message": "No changes provided."}
    row.field_provenance = prov
    await db.commit()
    await db.refresh(row)
    out = _tracked_output(row, domain)
    out["changes"] = changes
    return out

async def _manage_tracked(args: dict, user_id: str, db: AsyncSession) -> dict:
    kind = args.get("kind")
    domain = TRACKED_DOMAINS.get(kind)
    if not domain:
        return {"error": "kind must be supplements, medications, or diagnoses"}
    action = args.get("action")
    if action == "create":
        return await _create_tracked(args, user_id, db, kind, domain)
    if action == "update":
        return await _update_tracked(args, user_id, db, kind, domain)
    raise ValueError("action must be create or update")

def _research_to_dict(result, source: str, **extra) -> dict:
    out = {
        "found": True,
        "source": source,
        "canonical_name": result.canonical_name,
        "aliases": result.aliases,
        "scientific_rating": result.scientific_rating,
        "quick_summary": result.quick_summary,
        "benefits": result.benefits,
        "formulations": result.formulations,
        "mechanism": result.mechanism,
        "typical_dosage": result.typical_dosage,
        "safety": result.safety,
        "interactions": result.interactions,
        "research_quality": result.research_quality,
        "summary": result.summary,
        "sources": result.sources,
        "researched_at": result.researched_at.isoformat() if result.researched_at else None,
    }
    for opt in ("dosage_tiers", "practical_protocol"):
        if hasattr(result, opt):
            out[opt] = getattr(result, opt)
    out.update(extra)
    return out

async def tracked_research(kind_singular: str, args: dict, user_id: str, db: AsyncSession) -> dict:
    """Shared research lookup for query_entity_research (supplement/medication/diagnosis)."""
    plural = _KIND_BY_SINGULAR.get(kind_singular)
    domain = TRACKED_DOMAINS.get(plural)
    if not domain:
        raise ValueError("kind must be supplement, medication, or diagnosis")
    rconf = domain["research"]
    names = args.get("names") or []
    if not names:
        query = apply_sort(select(rconf["model"]), args.get("sort", "name"), rconf["model"].researched_at, rconf["model"].canonical_name)
        rows = (await db.execute(query)).scalars().all()
        return {
            "mode": "list_all",
            "total": len(rows),
            "results": [
                {"name": r.canonical_name, "aliases": r.aliases, "scientific_rating": r.scientific_rating, "quick_summary": r.quick_summary}
                for r in rows
            ],
        }
    auto_research = args.get("auto_research", False)
    resolved = await asyncio.gather(*[
        entity_research_cascade(
            n, category=plural, find_fn=domain["find_fn"], research_fn=rconf["research_fn"],
            record_formatter=_research_to_dict, name_key=domain["name_field"],
            failed_noun=domain["noun"], notfound_noun=rconf["notfound_noun"],
            auto_research=auto_research, user_id=user_id, db=db,
        )
        for n in names
    ])
    if len(resolved) == 1:
        return resolved[0]
    return {"mode": "batch", "total": len(resolved), "results": resolved}

TRACKED_HANDLERS = {
    "query_tracked": _query_tracked,
    "manage_tracked": _manage_tracked,
}
