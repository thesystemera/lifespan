import asyncio
from core.background import spawn
import uuid as _uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import event, select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from services.llm_service import llm_json
from db.database import async_session_maker
from models.document import HealthDocument
from services.document_schemas import PROVENANCE_RESEARCHED
from services.health_utils import normalise_name
from services.processing_hub import ProgressTracker, make_group_key, emit_data_changed, make_thinking_callback
from services.research_seed import initial_research_service, _parse_dosage_hints
from services import logger

@dataclass
class ResearchDomain:
    name: str
    category: str
    label: str
    research_model: type
    stack_model: type
    stack_name_attr: str
    research_scopes: set[str]
    prompt_template: str
    use_dosage_hints: bool = False
    stack_active_filter: Any = None
    post_research_hook: Callable | None = None

async def _emit_safe(coro):
    try:
        await coro
    except (OSError, RuntimeError):
        pass

def make_find_canonical(domain):
    Model = domain.research_model
    category = domain.category

    async def resolve_name(name: str, db: AsyncSession) -> str | None:
        ac = await initial_research_service.suggest(name, category, db, limit=1)
        for s in ac.get("suggestions", []):
            if s.get("canonical"):
                n = normalise_name(s["canonical"])
                if n:
                    return n
        return None

    async def find_canonical(db: AsyncSession, name: str):
        norm = normalise_name(name)
        if not norm:
            return None

        normalised_col = func.regexp_replace(
            func.regexp_replace(
                func.lower(Model.canonical_name),
                '[^a-z0-9\\s]', '', 'g'
            ),
            '\\s+', ' ', 'g'
        )
        result = await db.execute(
            select(Model).where(normalised_col == norm)
        )
        entry = result.scalar_one_or_none()
        if entry:
            return entry

        result = await db.execute(select(Model))
        all_rows = result.scalars().all()
        for row in all_rows:
            for alias in (row.aliases or []):
                if normalise_name(alias) == norm:
                    return row

        resolved = await resolve_name(name, db)
        if resolved:
            result = await db.execute(
                select(Model).where(normalised_col == resolved)
            )
            entry = result.scalar_one_or_none()
            if entry:
                logger.cache("autocomplete match: %r -> %r in research DB", name, resolved)
                return entry

        result = await db.execute(
            select(Model)
            .where(normalised_col.ilike(f"%{norm}%"))
            .order_by(func.length(Model.canonical_name).asc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    return find_canonical, resolve_name

def _identity_keys(research, requested_name):
    names = {research.canonical_name, requested_name}
    names.update(research.aliases or [])
    keys = set()
    for name in names:
        if not isinstance(name, str):
            continue
        key = normalise_name(name)
        if key:
            keys.add(key)
    return keys

async def _enrich_document_identity(db, doc_id, array_key, keys, scientific_name, aliases) -> bool:
    """Research feedback loop: write the resolved scientific_name + aliases back into the source
    document's extracted item, so a document is self-contained when the AI reads it. The readable
    `name` extracted from the document is left untouched — research adds, never overwrites."""
    doc = await db.get(HealthDocument, doc_id)
    if not doc or not isinstance(doc.extracted_data, dict):
        return False
    inner = doc.extracted_data.get("extracted")
    items = inner.get(array_key) if isinstance(inner, dict) else None
    if not isinstance(items, list):
        return False
    changed = False
    for item in items:
        if not isinstance(item, dict) or normalise_name(item.get("name", "")) not in keys:
            continue
        prov = dict(item.get("field_provenance") or {})
        item_changed = False
        if item.get("scientific_name") != scientific_name:
            item["scientific_name"] = scientific_name
            prov["scientific_name"] = PROVENANCE_RESEARCHED
            item_changed = True
        if item.get("aliases") != aliases:
            item["aliases"] = aliases
            prov["aliases"] = PROVENANCE_RESEARCHED
            item_changed = True
        if item_changed:
            item["field_provenance"] = prov
            changed = True
    if changed:
        flag_modified(doc, "extracted_data")
    return changed

def make_link_research_identity(domain):
    Model = domain.stack_model
    name_attr = domain.stack_name_attr
    active_filter = domain.stack_active_filter
    array_key = domain.category

    async def link_research_identity(db, user_id, research, requested_name):
        if user_id == "shared":
            return
        keys = _identity_keys(research, requested_name)
        if not keys:
            return
        result = await db.execute(
            select(Model).where(Model.user_id == user_id, active_filter)
        )
        rows = []
        for row in result.scalars().all():
            row_keys = {
                row.canonical_key,
                normalise_name(row.canonical_name or ""),
                normalise_name(getattr(row, name_attr, "")),
            }
            if keys & {k for k in row_keys if k}:
                rows.append(row)
        if not rows:
            return

        canonical_key = normalise_name(research.canonical_name)
        aliases = list(research.aliases or [])
        changed = False
        doc_ids: set = set()
        for row in rows:
            if len(getattr(row, "ingredients", None) or []) > 1:
                continue
            if row.canonical_name != research.canonical_name:
                row.canonical_name = research.canonical_name
                changed = True
            if row.canonical_key != canonical_key:
                row.canonical_key = canonical_key
                changed = True
            if row.source_document_id:
                doc_ids.add(row.source_document_id)

        for doc_id in doc_ids:
            if await _enrich_document_identity(db, doc_id, array_key, keys, research.canonical_name, aliases):
                changed = True

        if changed:
            await db.commit()

    return link_research_identity

def make_push_cache(domain):
    category = domain.category
    use_dosage = domain.use_dosage_hints

    async def push_cache(canonical_name, aliases, rating, quick_summary, db, data=None):
        kwargs = {}
        if use_dosage and data:
            form, dose_mg, freq = _parse_dosage_hints(data)
            kwargs = {"form": form, "dose_mg": dose_mg, "frequency": freq}
        try:
            await initial_research_service.push_research(
                canonical_name, aliases, rating, quick_summary, category, db, **kwargs)
        except (OSError, RuntimeError, ValueError):
            pass

    return push_cache

def make_emit_changed(domain):
    scopes = domain.research_scopes
    model_name = domain.research_model.__name__
    label = domain.label

    async def emit_changed(user_id, name, status):
        if user_id == "shared":
            return
        await _emit_safe(emit_data_changed(user_id, scopes, models={
            model_name: {
                "label": label,
                "title": name,
                "actions": [status],
                "scopes": sorted(scopes),
            },
        }))

    return emit_changed

def make_research(domain, push_cache, emit_changed):
    Model = domain.research_model
    prompt_template = domain.prompt_template
    post_hook = domain.post_research_hook
    task_name = f"research.{domain.name}"

    async def research(name: str, db: AsyncSession, user_id: str = "shared", force: bool = False):
        job_id = f"research-{_uuid.uuid4().hex[:8]}"
        tracker = ProgressTracker(user_id, job_id, "research", f"Researching: {name}",
                                  group_key=make_group_key("task", "research"))

        await _emit_safe(tracker.started())
        _on_thinking = make_thinking_callback(tracker)

        prompt = prompt_template.format(name=name)

        try:
            await _emit_safe(tracker.stage("Running research model", percent=20))
            data = await llm_json(prompt, task=task_name, on_thinking=_on_thinking)
            if not data:
                await _emit_safe(tracker.failed(
                    "LLM returned empty response — check API key and model availability"))
                return None

            await _emit_safe(tracker.stage("Parsing research", percent=65))
            canonical = data.get("canonical_name", name)
            canon_norm = normalise_name(canonical)

            normalised_col = func.regexp_replace(
                func.regexp_replace(
                    func.lower(Model.canonical_name),
                    '[^a-z0-9\\s]', '', 'g'
                ),
                '\\s+', ' ', 'g'
            )
            existing = await db.execute(
                select(Model).where(normalised_col == canon_norm)
            )
            existing = existing.scalar_one_or_none()
            all_aliases = data.get("aliases", [])
            attrs = {
                "canonical_name": canonical,
                "aliases": all_aliases,
                "scientific_rating": data.get("scientific_rating"),
                "quick_summary": data.get("quick_summary", ""),
                "benefits": data.get("benefits", []),
                "formulations": data.get("formulations", []),
                "mechanism": data.get("mechanism", ""),
                "typical_dosage": data.get("typical_dosage", ""),
                "dosage_tiers": data.get("dosage_tiers", []),
                "practical_protocol": data.get("practical_protocol", {}),
                "safety": data.get("safety", ""),
                "interactions": data.get("interactions", ""),
                "research_quality": data.get("research_quality", ""),
                "summary": data.get("summary", ""),
                "sources": data.get("sources", []),
                "researched_at": datetime.now(timezone.utc),
            }
            valid = {c.name for c in Model.__table__.columns}
            if existing and not force:
                await _emit_safe(tracker.stage("Updating initial cache", percent=85))
                await push_cache(
                    existing.canonical_name, existing.aliases or [],
                    existing.scientific_rating, existing.quick_summary, db,
                    data=existing)
                if post_hook:
                    await post_hook(db, user_id, existing, name)
                rating = existing.scientific_rating
                stage = f"Rated {rating}" if rating else "Research saved"
                await _emit_safe(tracker.completed(
                    {"rating": existing.scientific_rating, "message": stage},
                    stage=stage))
                await emit_changed(user_id, existing.canonical_name, "updated")
                return existing
            if existing:
                await _emit_safe(tracker.stage("Refreshing research", percent=80))
                for key, value in attrs.items():
                    if key in valid:
                        setattr(existing, key, value)
                await db.commit()
                await db.refresh(existing)
                await _emit_safe(tracker.stage("Updating initial cache", percent=90))
                await push_cache(
                    existing.canonical_name, existing.aliases or [],
                    existing.scientific_rating, existing.quick_summary, db,
                    data=data)
                if post_hook:
                    await post_hook(db, user_id, existing, name)
                rating = existing.scientific_rating
                stage = f"Rated {rating}" if rating else "Research refreshed"
                await _emit_safe(tracker.completed(
                    {"rating": existing.scientific_rating, "message": stage},
                    stage=stage))
                await emit_changed(user_id, existing.canonical_name, "updated")
                return existing

            await _emit_safe(tracker.stage("Saving research", percent=80))
            obj = Model(**{k: v for k, v in attrs.items() if k in valid})
            db.add(obj)
            await db.commit()
            await db.refresh(obj)

            await _emit_safe(tracker.stage("Updating initial cache", percent=90))
            await push_cache(
                obj.canonical_name, obj.aliases or [],
                obj.scientific_rating, obj.quick_summary, db,
                data=data)
            if post_hook:
                await post_hook(db, user_id, obj, name)

            rating = obj.scientific_rating
            stage = f"Rated {rating}" if rating else "Research saved"
            await _emit_safe(tracker.completed(
                {"rating": obj.scientific_rating, "message": stage},
                stage=stage))
            await emit_changed(user_id, obj.canonical_name, "added")

            return obj
        except (OSError, ValueError, RuntimeError):
            await _emit_safe(tracker.failed("Unable to complete research"))
            return None

    return research

def make_get_or_research(find_fn, research_fn, resolve_fn):

    _inflight: dict[str, asyncio.Event] = {}
    _inflight_lock = asyncio.Lock()

    async def get_or_research(name: str, db: AsyncSession, user_id: str = "shared", force: bool = False):
        norm = normalise_name(name)
        if not norm:
            return None

        existing = await find_fn(db, name)
        if existing and not force:
            return existing

        canonical = await resolve_fn(name, db) or norm
        if canonical != norm:
            logger.cache("identity resolved: %r -> canonical=%r", name, canonical)

        async with _inflight_lock:
            inflight_event = _inflight.get(canonical)
            owns_research = inflight_event is None
            if owns_research:
                inflight_event = asyncio.Event()
                _inflight[canonical] = inflight_event

        if not owns_research:
            logger.cache("in-flight dedup: awaiting %r", canonical)
            await inflight_event.wait()
            return await find_fn(db, name)

        try:
            return await research_fn(name, db, user_id=user_id, force=force)
        finally:
            async with _inflight_lock:
                _inflight.pop(canonical, None)
                inflight_event.set()

    return get_or_research

def make_research_for(domain, get_or_research_fn):
    Model = domain.stack_model
    name_attr = domain.stack_name_attr
    entity_name = domain.name

    async def research_for(entry_id: str):
        async with async_session_maker() as db:
            try:
                obj = await db.get(Model, entry_id)
                if not obj or not getattr(obj, name_attr, None):
                    return
                name = getattr(obj, name_attr)
                logger.info(
                    "%s watcher: get_or_research(%r) for user %s",
                    entity_name.capitalize(), name, obj.user_id,
                )
                await get_or_research_fn(name, db, user_id=str(obj.user_id))
            except (OSError, ValueError, RuntimeError):
                logger.exception("Background %s research failed for %s", entity_name, entry_id)

    return research_for

def make_sweep(domain, find_fn, research_for_fn):
    Model = domain.stack_model
    name_attr = domain.stack_name_attr
    entity_name = domain.name
    active_filter = domain.stack_active_filter

    async def sweep() -> int:
        async with async_session_maker() as db:
            result = await db.execute(
                select(Model).where(active_filter)
            )
            active = result.scalars().all()

            seen_norms: set[str] = set()
            unresearched = []
            for item in active:
                item_name = getattr(item, name_attr, None)
                if not item_name:
                    continue
                norm = normalise_name(item_name)
                if not norm or norm in seen_norms:
                    continue
                existing = await find_fn(db, item_name)
                if existing:
                    continue
                seen_norms.add(norm)
                unresearched.append(item)

        if not unresearched:
            return 0

        logger.info(
            "%s research sweep: %d unresearched %ss found, queuing background research",
            entity_name.capitalize(), len(unresearched), entity_name,
        )
        for item in unresearched:
            spawn(research_for_fn(str(item.id)))
        return len(unresearched)

    return sweep

def make_watchers(domain, research_for_fn):
    Model = domain.stack_model

    pending_ids: set[str] = set()

    @event.listens_for(Model, "after_insert")
    def _on_inserted(_mapper, _connection, target):
        pending_ids.add(str(target.id))

    @event.listens_for(Session, "after_commit")
    def _on_commit(_session):
        if not pending_ids:
            return
        ids = pending_ids.copy()
        pending_ids.clear()
        try:
            loop = asyncio.get_running_loop()
            for eid in ids:
                loop.create_task(research_for_fn(eid))
        except RuntimeError:
            pass

    return pending_ids