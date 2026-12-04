import asyncio
import uuid as _uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from core.background import spawn
from db.database import async_session_maker
from models.document import HealthDocument
from services.document_schemas import PROVENANCE_RESEARCHED
from services.health_utils import normalise_name, normalised_name_sql
from services.llm_service import llm_json
from services.progress_hub import ProgressTracker, make_group_key, emit_data_changed, make_thinking_callback
from services.suggest_service import suggest_service, _parse_dosage_hints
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

def _merged_aliases(record, candidates) -> list[str]:
    current = [a for a in (record.aliases or []) if isinstance(a, str)]
    seen = {normalise_name(a) for a in current} | {normalise_name(record.canonical_name)}
    merged = list(current)
    for candidate in candidates:
        key = normalise_name(candidate)
        if key and key not in seen:
            seen.add(key)
            merged.append(candidate.strip())
    return merged

def alias_keys_for(canonical_name, aliases) -> list[str]:
    keys = {normalise_name(canonical_name)}
    keys.update(normalise_name(a) for a in (aliases or []) if isinstance(a, str))
    keys.discard("")
    return sorted(keys)

def make_alias_key_watchers(domain):
    """Keep research.alias_keys (GIN-indexed normalised canonical+alias keys) in sync on every ORM write."""
    Model = domain.research_model

    @event.listens_for(Model, "before_insert")
    def _on_research_insert(_mapper, _connection, target):
        target.alias_keys = alias_keys_for(target.canonical_name, target.aliases)

    @event.listens_for(Model, "before_update")
    def _on_research_update(_mapper, _connection, target):
        keys = alias_keys_for(target.canonical_name, target.aliases)
        if keys != (target.alias_keys or []):
            target.alias_keys = keys

def make_lookup_by_key(domain):
    Model = domain.research_model
    normalised_col = normalised_name_sql(Model.canonical_name)

    async def lookup_by_key(db: AsyncSession, key: str):
        """Research row whose canonical name or any alias normalises to `key` (canonical match wins)."""
        if not key:
            return None
        result = await db.execute(
            select(Model)
            .where(Model.alias_keys.contains([key]))
            .order_by((normalised_col == key).desc())
            .limit(1)
        )
        return result.scalars().first()

    return lookup_by_key

def make_find_canonical(domain, lookup_by_key):
    category = domain.category

    async def resolve_name(name: str, db: AsyncSession) -> str | None:
        ac = await suggest_service.suggest(name, category, db, limit=1)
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
        entry = await lookup_by_key(db, norm)
        if entry:
            return entry
        resolved = await resolve_name(name, db)
        if resolved and resolved != norm:
            entry = await lookup_by_key(db, resolved)
            if entry:
                logger.cache("suggest match: %r -> %r in research DB", name, resolved)
                return entry
        # Deliberately no broad substring ilike fallback — it returned wrong entries ("magnesium" -> any magnesium*).
        return None

    return find_canonical, resolve_name

def _identity_keys(research, requested_name):
    keys = set(alias_keys_for(research.canonical_name, research.aliases))
    requested_key = normalise_name(requested_name)
    if requested_key:
        keys.add(requested_key)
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
        if not isinstance(item, dict) or normalise_name(item.get("name")) not in keys:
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
                normalise_name(row.canonical_name),
                normalise_name(getattr(row, name_attr, None)),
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

    async def push_cache(record):
        kwargs = {}
        if use_dosage:
            form, dose_mg, freq = _parse_dosage_hints(record)
            kwargs = {"form": form, "dose_mg": dose_mg, "frequency": freq}
        try:
            await suggest_service.push_research(
                record.canonical_name, record.aliases or [], record.scientific_rating,
                record.quick_summary, category, **kwargs)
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

def make_research(domain, push_cache, emit_changed, lookup_by_key):
    """Research writes on its own session so it never commits the caller's (e.g. mid chat turn).
    Returns the research row id; callers re-load it in their own session."""
    Model = domain.research_model
    prompt_template = domain.prompt_template
    post_hook = domain.post_research_hook
    task_name = f"research.{domain.name}"
    valid = {c.name for c in Model.__table__.columns}

    async def learn_aliases(db: AsyncSession, record, candidates):
        merged = _merged_aliases(record, candidates)
        if merged != (record.aliases or []):
            record.aliases = merged
            await db.commit()
            await db.refresh(record)
        return record

    async def save(db: AsyncSession, name: str, attrs: dict, llm_aliases: list[str], force: bool, tracker):
        canonical = attrs["canonical_name"]
        canon_norm = normalise_name(canonical)
        existing = await lookup_by_key(db, canon_norm)
        if existing and not force:
            # Name missed find_canonical but resolved to a known row: learn it as an alias so the next lookup skips the LLM.
            await _emit_safe(tracker.stage("Linking alias", percent=80))
            return await learn_aliases(db, existing, [name, *llm_aliases]), "updated"
        if existing:
            await _emit_safe(tracker.stage("Refreshing research", percent=80))
            for key, value in attrs.items():
                if key in valid:
                    setattr(existing, key, value)
            await db.commit()
            await db.refresh(existing)
            return existing, "updated"
        await _emit_safe(tracker.stage("Saving research", percent=80))
        obj = Model(**{k: v for k, v in attrs.items() if k in valid})
        db.add(obj)
        try:
            await db.commit()
            await db.refresh(obj)
            return obj, "added"
        except IntegrityError:
            await db.rollback()
            winner = (await db.execute(
                select(Model).where(Model.canonical_name == canonical).limit(1)
            )).scalars().first() or await lookup_by_key(db, canon_norm)
            if winner is None:
                raise RuntimeError(f"research row for {canonical!r} conflicted but could not be reloaded")
            return await learn_aliases(db, winner, [name, *llm_aliases]), "updated"

    async def research(name: str, user_id: str = "shared", force: bool = False):
        job_id = f"research-{_uuid.uuid4().hex[:8]}"
        tracker = ProgressTracker(user_id, job_id, "research", f"Researching: {name}",
                                  group_key=make_group_key("task", "research"))

        await _emit_safe(tracker.started())
        _on_thinking = make_thinking_callback(tracker)

        prompt = prompt_template.format(name=name)

        try:
            await _emit_safe(tracker.stage("Running research model", percent=20))
            data = await llm_json(prompt, task=task_name, on_thinking=_on_thinking)
            if not isinstance(data, dict) or not data:
                await _emit_safe(tracker.failed(
                    "LLM returned empty response — check API key and model availability"))
                return None

            await _emit_safe(tracker.stage("Parsing research", percent=65))
            llm_aliases = [a for a in (data.get("aliases") or []) if isinstance(a, str)]
            attrs = {
                "canonical_name": data.get("canonical_name") or name,
                "aliases": llm_aliases,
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

            async with async_session_maker() as db:
                obj, action = await save(db, name, attrs, llm_aliases, force, tracker)
                await _emit_safe(tracker.stage("Updating initial cache", percent=90))
                await push_cache(obj)
                if post_hook:
                    await post_hook(db, user_id, obj, name)
                research_id = obj.id
                canonical_name = obj.canonical_name
                rating = obj.scientific_rating

            stage = f"Rated {rating}" if rating else "Research saved"
            await _emit_safe(tracker.completed({"rating": rating, "message": stage}, stage=stage))
            await emit_changed(user_id, canonical_name, action)
            return research_id
        except SQLAlchemyError:
            logger.exception("%s research DB write failed for %r", domain.name.capitalize(), name)
            await _emit_safe(tracker.failed("Unable to save research"))
            return None
        except (OSError, ValueError, RuntimeError):
            await _emit_safe(tracker.failed("Unable to complete research"))
            return None

    return research

def make_get_or_research(domain, find_fn, research_fn, resolve_fn):
    Model = domain.research_model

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
            research_id = await research_fn(name, user_id=user_id, force=force)
        finally:
            async with _inflight_lock:
                _inflight.pop(canonical, None)
                inflight_event.set()
        if research_id is None:
            return None
        return await db.get(Model, research_id, populate_existing=True)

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
            except (SQLAlchemyError, OSError, ValueError, RuntimeError):
                logger.exception("Background %s research failed for %s", entity_name, entry_id)

    return research_for

def make_sweep(domain, research_for_fn):
    Model = domain.stack_model
    Research = domain.research_model
    name_attr = domain.stack_name_attr
    entity_name = domain.name
    active_filter = domain.stack_active_filter

    async def drain(entry_ids: list[str]):
        for entry_id in entry_ids:
            await research_for_fn(entry_id)

    async def backfill_alias_keys(db: AsyncSession) -> None:
        missing = (await db.execute(select(Research).where(Research.alias_keys.is_(None)))).scalars().all()
        for record in missing:
            record.alias_keys = alias_keys_for(record.canonical_name, record.aliases)
        if missing:
            await db.commit()
            logger.info("%s research: backfilled alias_keys on %d rows", entity_name.capitalize(), len(missing))

    async def sweep() -> int:
        async with async_session_maker() as db:
            await backfill_alias_keys(db)
            known: set[str] = set()
            for (alias_keys,) in (await db.execute(select(Research.alias_keys))).all():
                known.update(alias_keys or [])
            active = (await db.execute(
                select(Model.id, getattr(Model, name_attr), Model.canonical_key).where(active_filter)
            )).all()

        seen: set[str] = set()
        unresearched: list[str] = []
        for entry_id, item_name, canonical_key in active:
            norm = normalise_name(item_name)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            if norm in known or (canonical_key and canonical_key in known):
                continue
            unresearched.append(str(entry_id))

        if not unresearched:
            return 0

        logger.info(
            "%s research sweep: %d unresearched %ss found, researching sequentially",
            entity_name.capitalize(), len(unresearched), entity_name,
        )
        spawn(drain(unresearched))
        return len(unresearched)

    return sweep

def make_watchers(domain, research_for_fn):
    Model = domain.stack_model
    pending_key = f"research_pending_{Model.__tablename__}"

    @event.listens_for(Session, "after_flush")
    def _on_flush(session, _flush_context):
        inserted = [str(obj.id) for obj in session.new if isinstance(obj, Model)]
        if inserted:
            session.info.setdefault(pending_key, set()).update(inserted)

    @event.listens_for(Session, "after_commit")
    def _on_commit(session):
        ids = session.info.pop(pending_key, None)
        if not ids:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        for eid in ids:
            spawn(research_for_fn(eid))
