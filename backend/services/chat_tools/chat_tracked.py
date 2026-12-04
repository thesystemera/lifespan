from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.document_schemas import (
    PROVENANCE_USER,
    chat_tool_properties,
    collect_values,
    surface_field_names,
    update_field_plan,
)
from services.health_utils import normalise_name, parse_iso_date
from services.tracked_domains import TRACKED_DOMAINS, _KIND_BY_SINGULAR
from services.tracked_entity import (
    create_manual_tracked,
    entity_research_cascade,
    reconcile_resolution,
    record_stop_event,
    restart_tracked,
    tracked_supply,
)

from .helpers import SORT_VALUES, apply_sort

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
            "Create, update, or restart a tracked health entity — supplement, medication, or diagnosis are three variants "
            "of one record. Set `kind` and `action`, and `name`. Fields by kind — " + _kind_field_help() +
            ". Only fields valid for the chosen kind are applied; others are ignored. Setting stopped_at "
            "(supplements/medications) marks it inactive; for diagnoses set status='resolved' (resolved_at defaults to "
            "today unless given). action='restart' resumes a stopped supplement/medication or reopens a resolved "
            "diagnosis. On update/restart, name is fuzzy-matched ('mag' -> 'Magnesium Glycinate')."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(TRACKED_DOMAINS.keys()), "description": "Which tracked entity: supplements, medications, or diagnoses."},
                "action": {"type": "string", "enum": ["create", "update", "restart"], "description": "create adds a new entity; update modifies or stops an existing one; restart resumes a stopped/resolved one."},
                "name": {"type": "string", "description": "Entity name. On create it's the new name; on update/restart it's fuzzy-matched against existing entities of this kind."},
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
        out["supply"] = tracked_supply(domain, row)
    if domain["has_active"]:
        out["active"] = domain["active_py"](row)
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

async def _create_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict) -> dict:
    name = (args.get("name") or "").strip()
    if len(name) < 2 or not normalise_name(name):
        raise ValueError(f"{domain['noun']} name is too short or invalid")
    values = collect_values(kind, "create", {**args, domain["name_field"]: name}, date_parser=parse_iso_date)
    record, existing = await create_manual_tracked(
        db,
        kind=kind,
        domain=domain,
        user_id=user_id,
        name=name,
        values=values,
        origin="Chat",
        notes=args.get("notes"),
        raw_notes=args.get("notes", f"AI-created: {name}"),
        source="chat",
        confidence=0.9,
    )
    if existing:
        out = _tracked_output(existing, domain)
        out["duplicate"] = True
        out["message"] = f"'{name}' is already tracked as '{getattr(existing, domain['name_field'])}'. Use manage_tracked action='update' to modify it."
        return out
    out = _tracked_output(record, domain)
    out["timeline_document_id"] = str(record.source_document_id)
    return out

async def _match_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict):
    """Fuzzy-match one existing row by name. Returns (row, None) or (None, response for the model)."""
    name = (args.get("name") or "").strip()
    norm = normalise_name(name)
    if len(name) < 2 or not norm:
        raise ValueError(f"{domain['noun']} name is too short or invalid")
    model = domain["model"]
    name_field = domain["name_field"]
    all_rows = (await db.execute(select(model).where(model.user_id == user_id))).scalars().all()
    matches = []
    for row in all_rows:
        row_norm = normalise_name(getattr(row, name_field))
        if row_norm and (row_norm == norm or norm in row_norm or row_norm in norm):
            matches.append(row)
    if len(matches) > 1:
        exact = [m for m in matches if normalise_name(getattr(m, name_field)) == norm]
        if exact:
            matches = exact
    if not matches:
        active_names = [getattr(r, name_field) for r in all_rows if domain["active_py"](r)]
        return None, {
            "found": False, "name": name, "active": active_names,
            "message": f"'{name}' is not in your {kind}. Active: {', '.join(active_names) if active_names else '(none)'}. Re-run query_tracked if you need exact names.",
        }
    if len(matches) > 1:
        return None, {
            "found": True, "multiple": True, "name": name,
            "matches": [{"id": str(m.id), "name": getattr(m, name_field), "active": domain["active_py"](m)} for m in matches],
            "message": f"Multiple {kind} match '{name}'. Ask the user which one they mean.",
        }
    return matches[0], None

def _serialize_changes(changes: dict) -> dict:
    return {field: {"from": _serialize(before), "to": _serialize(after)} for field, (before, after) in changes.items()}

async def _update_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict) -> dict:
    row, miss = await _match_tracked(args, user_id, db, kind, domain)
    if miss:
        return miss
    name_field = domain["name_field"]
    lifecycle = domain["lifecycle"]
    status_field = lifecycle.get("status_field")
    previous_status = getattr(row, status_field) if status_field else None
    updates: list[tuple[str, str, object]] = []
    for field, column, fkind in update_field_plan(kind):
        if field == name_field or field not in args:
            continue
        value = args[field]
        if fkind == "date":
            if value is None:
                continue
            try:
                value = parse_iso_date(value.strip()) if isinstance(value, str) else value
            except ValueError as exc:
                raise ValueError(f"{field} must be an ISO date (YYYY-MM-DD), got {value!r}") from exc
        elif fkind in ("text", "array"):
            value = value or None
        updates.append((field, column, value))

    changes: dict = {}
    prov = dict(row.field_provenance or {})
    for field, column, value in updates:
        previous = getattr(row, column)
        changes[field] = {"from": _serialize(previous), "to": _serialize(value)}
        setattr(row, column, value)
        prov[column] = PROVENANCE_USER
        if field == "stopped_at" and value and value != previous and domain["stop_creates_doc"]:
            await record_stop_event(
                db, user_id=user_id, kind=kind, domain=domain, row=row, stopped_at=value,
                source="chat", raw_notes=f"AI-updated: stopped {getattr(row, name_field)}",
            )
    if not changes:
        return {"id": str(row.id), "name": getattr(row, name_field), "message": "No changes provided."}
    row.field_provenance = prov
    end_given = args.get(lifecycle["end_field"]) is not None
    changes.update(_serialize_changes(reconcile_resolution(row, domain, previous_status, end_date_given=end_given)))
    await db.commit()
    await db.refresh(row)
    out = _tracked_output(row, domain)
    out["changes"] = changes
    return out

async def _restart_tracked(args: dict, user_id: str, db: AsyncSession, kind: str, domain: dict) -> dict:
    row, miss = await _match_tracked(args, user_id, db, kind, domain)
    if miss:
        return miss
    changes = restart_tracked(row, domain)
    if not changes:
        return {"id": str(row.id), "name": getattr(row, domain["name_field"]), "message": "Already active; nothing to restart."}
    await db.commit()
    await db.refresh(row)
    out = _tracked_output(row, domain)
    out["changes"] = _serialize_changes(changes)
    return out

_ACTIONS = {
    "create": _create_tracked,
    "update": _update_tracked,
    "restart": _restart_tracked,
}

async def _manage_tracked(args: dict, user_id: str, db: AsyncSession) -> dict:
    kind = args.get("kind")
    domain = TRACKED_DOMAINS.get(kind)
    if not domain:
        return {"error": "kind must be supplements, medications, or diagnoses"}
    handler = _ACTIONS.get(args.get("action"))
    if not handler:
        raise ValueError(f"action must be one of: {', '.join(_ACTIONS)}")
    return await handler(args, user_id, db, kind, domain)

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
    resolved = []
    for n in names:
        resolved.append(await entity_research_cascade(
            n, category=plural, find_fn=domain["find_fn"], research_fn=rconf["research_fn"],
            record_formatter=_research_to_dict, name_key=domain["name_field"],
            failed_noun=domain["noun"], notfound_noun=rconf["notfound_noun"],
            auto_research=auto_research, user_id=user_id, db=db,
        ))
    if len(resolved) == 1:
        return resolved[0]
    return {"mode": "batch", "total": len(resolved), "results": resolved}

TRACKED_HANDLERS = {
    "query_tracked": _query_tracked,
    "manage_tracked": _manage_tracked,
}
