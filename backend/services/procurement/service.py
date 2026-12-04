import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID as UUIDValue, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.locale import normalise_country, recommended_providers
from models.procurement import (
    ProcurementMasterProduct,
    ProcurementProduct,
    ProcurementProviderPreference,
    ProcurementRecommendation,
    ProcurementSearchCache,
)
from models.user import User
from services import logger
from services.health_utils import clean_text, compute_supply_status, normalise_name, research_records_map
from services.tracked_domains import TRACKED_DOMAINS
from services.procurement.common import ProductProvider, ProgressCallback, as_decimal, coerce_float, coerce_int, provider_config_int, provider_error_status
from services.procurement.providers import IHERB_PROVIDER
from services.procurement.registry import (
    get_provider,
    known_providers,
    provider_detail_ttl_hours,
    provider_search_ttl_hours,
)
from services.procurement.ranking import (
    ProductCriteria,
    build_search_query,
    candidate_to_public,
    criteria_to_dict,
    normalise_ranking_mode,
    rank_products,
    ranking_snapshot_to_public,
)

_query_fetch_locks: dict[tuple[str, str, str], list] = {}

def locale_from_user(user: User | None, explicit_locale: str | None = None) -> str:
    if explicit_locale:
        return normalise_country(explicit_locale)
    if user and user.country_code:
        return normalise_country(user.country_code)
    if user and user.locale:
        return normalise_country(user.locale)
    return "US"

def _default_provider() -> ProductProvider:
    names = _resolve_provider_names(None)
    if not names:
        raise ValueError("No procurement providers available")
    return get_provider(names[0])

async def _load_provider_prefs(db: AsyncSession, user_id: Any) -> dict[str, bool]:
    result = await db.execute(
        select(ProcurementProviderPreference).where(ProcurementProviderPreference.user_id == user_id)
    )
    return {row.provider: row.enabled for row in result.scalars().all()}

async def resolve_enabled_providers(db: AsyncSession, user: User, locale: str | None = None) -> dict[str, Any]:
    locale_key = locale_from_user(user, locale)
    available = known_providers()
    recommended = [name for name in recommended_providers(locale_key) if name in available]
    prefs = await _load_provider_prefs(db, user.id)
    relevant = {name: enabled for name, enabled in prefs.items() if name in available}
    if relevant:
        enabled = [name for name in available if relevant.get(name)][:1]
    else:
        enabled = list(recommended[:1])
    if not enabled:
        enabled = [IHERB_PROVIDER] if IHERB_PROVIDER in available else available[:1]
    return {
        "locale": locale_key,
        "enabled": enabled,
        "recommended": recommended,
        "available": available,
        "prefs": relevant,
    }

async def set_provider_preference(db: AsyncSession, user_id: Any, provider: str, enabled: bool) -> dict[str, Any]:
    available = known_providers()
    if provider not in available:
        raise ValueError(f"Unknown procurement provider: {provider}")
    result = await db.execute(
        select(ProcurementProviderPreference).where(ProcurementProviderPreference.user_id == user_id)
    )
    rows = {row.provider: row for row in result.scalars().all()}
    now = datetime.now(timezone.utc)

    def _set(name: str, value: bool):
        row = rows.get(name)
        if not row:
            row = ProcurementProviderPreference(user_id=user_id, provider=name)
            db.add(row)
            rows[name] = row
        row.enabled = value
        row.source = "manual"
        row.updated_at = now

    if enabled:
        for name in available:
            _set(name, name == provider)
    else:
        _set(provider, False)
    await db.commit()
    return {"provider": provider, "enabled": enabled}

async def search_products(
    db: AsyncSession,
    query: str,
    locale: str | None = None,
    *,
    refresh: bool = False,
    include_raw: bool = False,
    allow_fetch: bool = True,
    provider: ProductProvider | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    clean_query = clean_text(query)
    if not clean_query:
        raise ValueError("query is required")
    locale_key = normalise_country(locale)
    provider = provider or _default_provider()
    query_key = _query_key(clean_query)
    started_at = datetime.now(timezone.utc)
    cache = await _get_search_cache(db, provider.provider_name, locale_key, query_key)
    if cache and (not refresh or not allow_fetch):
        cached = await _fresh_cached_search(db, provider.provider_name, locale_key, clean_query, cache, include_raw=include_raw, allow_stale=not allow_fetch)
        if cached is not None:
            return cached
        logger.procurement(
            "%s search cache stale query=%r locale=%s status=%s; fetching provider",
            provider.provider_name,
            clean_query,
            locale_key,
            cache.status,
        )

    if not allow_fetch:
        logger.procurement("%s search cache miss skipped query=%r locale=%s", provider.provider_name, clean_query, locale_key)
        return {
            "provider": provider.provider_name,
            "locale": locale_key,
            "query": clean_query,
            "status": "not_cached",
            "cache": "miss",
            "error": None,
            "products": [],
        }

    async with _query_fetch_lock(provider.provider_name, locale_key, query_key):
        cache = await _get_search_cache(db, provider.provider_name, locale_key, query_key)
        if cache and cache.fetched_at and cache.fetched_at >= started_at:
            cached = await _fresh_cached_search(db, provider.provider_name, locale_key, clean_query, cache, include_raw=include_raw, allow_stale=False)
            if cached is not None:
                return cached
        logger.procurement("%s search cache miss query=%r locale=%s refresh=%s", provider.provider_name, clean_query, locale_key, refresh)
        try:
            scraped = await provider.search_products(clean_query, locale_key, progress_callback=progress_callback)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
            status = provider_error_status(e)
            logger.procurement("%s search cache miss failed query=%r locale=%s status=%s error=%s", provider.provider_name, clean_query, locale_key, status, e)
            return await _cache_provider_error(
                db,
                provider.provider_name,
                locale_key,
                clean_query,
                status,
                str(e),
                include_raw=include_raw,
            )
        return await _cache_provider_products(
            db,
            provider.provider_name,
            locale_key,
            clean_query,
            scraped,
            include_raw=include_raw,
            cache_state="refresh" if refresh else "miss",
        )

async def _fresh_cached_search(
    db: AsyncSession,
    provider_name: str,
    locale_key: str,
    clean_query: str,
    cache: ProcurementSearchCache,
    *,
    include_raw: bool,
    allow_stale: bool,
) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc)
    fresh = cache.expires_at > now
    if not fresh and not allow_stale:
        return None
    products = await _products_by_ids(db, cache.product_ids or [])
    cache_state = "hit" if fresh else "stale"
    logger.procurement(
        "%s search cache %s query=%r locale=%s status=%s products=%d",
        provider_name,
        cache_state,
        clean_query,
        locale_key,
        cache.status,
        len(products),
    )
    return {
        "provider": provider_name,
        "locale": locale_key,
        "query": clean_query,
        "status": cache.status,
        "cache": cache_state,
        "cached_at": cache.fetched_at.isoformat() if cache.fetched_at else None,
        "expires_at": cache.expires_at.isoformat() if cache.expires_at else None,
        "error": cache.error,
        "products": [_product_to_dict(p, include_raw=include_raw) for p in products],
    }

@asynccontextmanager
async def _query_fetch_lock(provider_name: str, locale_key: str, query_key: str) -> AsyncIterator[None]:
    key = (provider_name, locale_key, query_key)
    entry = _query_fetch_locks.setdefault(key, [asyncio.Lock(), 0])
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if entry[1] == 0 and _query_fetch_locks.get(key) is entry:
            _query_fetch_locks.pop(key, None)

async def _cache_provider_products(
    db: AsyncSession,
    provider_name: str,
    locale_key: str,
    clean_query: str,
    scraped: list[dict[str, Any]],
    *,
    include_raw: bool,
    cache_state: str,
) -> dict[str, Any]:
    rows = []
    items = [item for item in scraped if item.get("provider_product_id")]
    rows_by_product_id = await _ensure_product_rows(
        db,
        provider_name,
        locale_key,
        {str(item["provider_product_id"]): item.get("title") or str(item["provider_product_id"]) for item in items},
    )
    for item in items:
        rows.append(await _upsert_product(
            db,
            provider_name,
            locale_key,
            item,
            clean_query,
            existing=rows_by_product_id[str(item["provider_product_id"])],
            flush=False,
        ))
    await db.flush()
    for row in rows:
        await _link_master_product(db, row)
    await _upsert_search_cache(
        db,
        provider_name,
        locale_key,
        clean_query,
        "ok",
        [str(row.id) for row in rows],
        raw_data=_search_raw_data(scraped, len(rows)),
        error=None,
    )
    await db.commit()
    logger.procurement("%s search cached query=%r locale=%s products=%d", provider_name, clean_query, locale_key, len(rows))
    return {
        "provider": provider_name,
        "locale": locale_key,
        "query": clean_query,
        "status": "ok",
        "cache": cache_state,
        "products": [_product_to_dict(p, include_raw=include_raw) for p in rows],
    }

async def _cache_provider_error(
    db: AsyncSession,
    provider_name: str,
    locale_key: str,
    clean_query: str,
    status: str,
    error: str,
    *,
    include_raw: bool,
) -> dict[str, Any]:
    cache = await _upsert_search_cache(
        db,
        provider_name,
        locale_key,
        clean_query,
        status,
        None,
        raw_data=None,
        error=error,
        ttl_hours=get_settings().SCRAPER_BLOCKED_CACHE_TTL_HOURS if status == "blocked" else max(1, provider_search_ttl_hours(provider_name) // 4),
    )
    await db.commit()
    stale_products = await _products_by_ids(db, cache.product_ids or [])
    return {
        "provider": provider_name,
        "locale": locale_key,
        "query": clean_query,
        "status": status,
        "cache": "stale" if stale_products else "negative",
        "error": error,
        "products": [_product_to_dict(p, include_raw=include_raw) for p in stale_products],
    }

async def get_product_detail(
    db: AsyncSession,
    provider_product_id: str,
    locale: str | None = None,
    *,
    refresh: bool = False,
    provider: ProductProvider | None = None,
) -> dict[str, Any]:
    locale_key = normalise_country(locale)
    provider = provider or _default_provider()
    row = await _product_by_provider_id(db, provider.provider_name, provider_product_id, locale_key)
    now = datetime.now(timezone.utc)
    detail_cutoff = now - timedelta(hours=provider_detail_ttl_hours(provider.provider_name))
    if row and row.detail_data and row.detail_scraped_at and row.detail_scraped_at > detail_cutoff and not refresh:
        return {"provider": provider.provider_name, "locale": locale_key, "cache": "hit", "product": _product_to_dict(row, include_raw=True)}

    detail = await provider.get_product_detail(provider_product_id, locale_key)
    row = await _upsert_product(db, provider.provider_name, locale_key, detail, None, existing=row)
    row.detail_data = detail.get("detail_data") or detail
    row.detail_scraped_at = now
    await _link_master_product(db, row)
    await db.commit()
    await db.refresh(row)
    return {"provider": provider.provider_name, "locale": locale_key, "cache": "refresh" if refresh else "miss", "product": _product_to_dict(row, include_raw=True)}

def _resolve_provider_names(providers: list[str] | None) -> list[str]:
    available = known_providers()
    names = [name for name in (providers or [IHERB_PROVIDER]) if name in available]
    if not names:
        names = [IHERB_PROVIDER] if IHERB_PROVIDER in available else available[:1]
    return names

def _aggregate_search_meta(metas: list[dict[str, Any]], query: str, locale_key: str, provider_names: list[str]) -> dict[str, Any]:
    statuses = [meta.get("status") for meta in metas]
    caches = [meta.get("cache") for meta in metas]
    errors = [f"{meta['__provider']}: {meta.get('error')}" for meta in metas if meta.get("error")]
    if "ok" in statuses:
        status = "ok"
    elif statuses:
        status = next((value for value in statuses if value not in (None, "ok")), statuses[0])
    else:
        status = "not_cached"
    cache = "miss" if "miss" in caches else "stale" if "stale" in caches else "hit" if "hit" in caches else (caches[0] if caches else "miss")
    return {
        "provider": provider_names[0] if len(provider_names) == 1 else provider_names,
        "providers": provider_names,
        "query": query,
        "locale": locale_key,
        "status": status,
        "cache": cache,
        "error": "; ".join(errors) or None,
        "per_provider": {
            meta["__provider"]: {
                "status": meta.get("status"),
                "cache": meta.get("cache"),
                "error": meta.get("error"),
                "count": len(meta.get("products") or []),
            }
            for meta in metas
        },
    }

async def find_best_value_product(
    db: AsyncSession,
    criteria: ProductCriteria,
    *,
    providers: list[str] | None = None,
    refresh: bool = False,
    allow_fetch: bool = True,
    limit: int = 8,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    locale_key = normalise_country(criteria.locale)
    canonical_name = criteria.canonical_name or criteria.item_name
    canonical_key = criteria.canonical_key or normalise_name(canonical_name)
    criteria = ProductCriteria(
        item_name=criteria.item_name,
        canonical_name=canonical_name,
        canonical_key=canonical_key,
        aliases=tuple(criteria.aliases or ()),
        requested_form=criteria.requested_form,
        target_dose_mg=criteria.target_dose_mg,
        ranking_mode=normalise_ranking_mode(criteria.ranking_mode),
        locale=locale_key,
    )
    query = build_search_query(criteria)
    provider_names = _resolve_provider_names(providers)
    all_products: list[dict[str, Any]] = []
    metas: list[dict[str, Any]] = []
    for name in provider_names:
        provider = get_provider(name)
        if allow_fetch:
            search = await search_products(db, query, locale_key, refresh=refresh, include_raw=True, provider=provider, progress_callback=progress_callback)
        else:
            search = await _cached_product_search(db, name, locale_key, query, include_raw=True)
        products = search.get("products") or []
        ranked = await asyncio.to_thread(rank_products, products, criteria)
        hydrated = await _hydrate_ranked_product_details(
            db, provider, locale_key, products, ranked, refresh=refresh, allow_fetch=allow_fetch,
        )
        all_products.extend(hydrated if hydrated is not None else products)
        metas.append({**search, "__provider": name})
    search_meta = _aggregate_search_meta(metas, query, locale_key, provider_names)
    ranked_all = await asyncio.to_thread(rank_products, all_products, criteria)
    return _build_recommendation(locale_key, criteria, search_meta, ranked_all, limit)

def _build_recommendation(
    locale_key: str,
    criteria: ProductCriteria,
    search: dict[str, Any],
    ranked_candidates: list[dict[str, Any]],
    limit: int,
) -> dict[str, Any]:
    matched_candidates = [c for c in ranked_candidates if (c.get("match") or {}).get("name_matched")]
    discarded_count = len(ranked_candidates) - len(matched_candidates)
    if not matched_candidates and ranked_candidates:
        logger.procurement(
            "no name match key=%r form=%r dose=%s from %d candidates; sample titles=%s",
            criteria.canonical_key, criteria.requested_form, criteria.target_dose_mg,
            len(ranked_candidates),
            [(c.get("product") or {}).get("title") for c in ranked_candidates[:3]],
        )
    candidates = [candidate_to_public(candidate) for candidate in matched_candidates]
    top = candidates[0] if candidates else None
    return {
        "mode": "best_value",
        "provider": search["provider"],
        "providers": search.get("providers") or [search["provider"]],
        "per_provider": search.get("per_provider"),
        "locale": locale_key,
        "query": search["query"],
        "search_status": search["status"],
        "provider_status": search.get("provider_status"),
        "cache": search["cache"],
        "error": search.get("error"),
        "criteria": criteria_to_dict(criteria),
        "top_candidate": top,
        "candidates": candidates[:limit],
        "candidate_count": len(candidates),
        "discarded_count": discarded_count,
        "message": _recommendation_message(top, search, discarded_count),
    }

async def search_products_multi(
    db: AsyncSession,
    query: str,
    locale: str | None,
    provider_names: list[str],
    *,
    refresh: bool = False,
    include_raw: bool = False,
    allow_fetch: bool = True,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    locale_key = normalise_country(locale)
    names = _resolve_provider_names(provider_names)
    results: dict[str, Any] = {}
    merged: list[dict[str, Any]] = []
    metas: list[dict[str, Any]] = []
    for name in names:
        provider = get_provider(name)
        search = await search_products(
            db, query, locale_key,
            refresh=refresh, include_raw=include_raw, allow_fetch=allow_fetch,
            provider=provider, progress_callback=progress_callback,
        )
        results[name] = search
        merged.extend(search.get("products") or [])
        metas.append({**search, "__provider": name})
    meta = _aggregate_search_meta(metas, clean_text(query), locale_key, names)
    return {
        "provider": meta["provider"],
        "providers": names,
        "locale": locale_key,
        "query": clean_text(query),
        "status": meta["status"],
        "cache": meta["cache"],
        "error": meta["error"],
        "per_provider": meta["per_provider"],
        "results": results,
        "products": merged,
    }

async def _entity_alias_map(db: AsyncSession, canonical_keys: set[str], research_model) -> dict[str, tuple[str, ...]]:
    records = await research_records_map(db, research_model, canonical_keys)
    return {key: tuple(record.aliases or ()) for key, record in records.items()}

async def next_best_purchase_options(
    db: AsyncSession,
    user: User,
    *,
    kind: str = "supplements",
    locale: str | None = None,
    providers: list[str] | None = None,
    refresh: bool = False,
    allow_fetch: bool = True,
    fetch_limit: int | None = None,
    limit: int = 3,
    ranking_mode: str = "overall",
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    entity = TRACKED_DOMAINS[kind]
    model = entity["model"]
    name_field = entity["name_field"]
    research_model = entity["research"]["model"]
    entity_noun = entity["noun"]
    default_daily = entity.get("default_daily", False)

    locale_key = locale_from_user(user, locale)
    provider_names = _resolve_provider_names(providers)
    default_fetch_limit = max(
        (provider_config_int(name, "stack_background_fetch_limit", 25) for name in provider_names),
        default=25,
    )
    result = await db.execute(
        select(model)
        .where(model.user_id == user.id, model.stopped_at.is_(None))
        .order_by(model.created_at.desc())
    )
    rows = result.scalars().all()
    stack_rows = []
    supply_rows = []
    for row in rows:
        supply = compute_supply_status(
            quantity=row.quantity,
            purchase_date=row.purchase_date,
            started_at=row.started_at,
            frequency=row.frequency,
            default_daily=default_daily,
            provenance=row.field_provenance,
        )
        stack_rows.append((row, supply))
        if supply.get("status") in {"out", "low", "soon"}:
            supply_rows.append((row, supply))
    supply_rows.sort(key=lambda pair: (_supply_priority(pair[1]), pair[1].get("remaining_days") if pair[1].get("remaining_days") is not None else 9999))
    stack_rows.sort(key=lambda pair: (_supply_priority(pair[1]), pair[1].get("remaining_days") if pair[1].get("remaining_days") is not None else 9999))
    logger.procurement("next purchases scan kind=%s locale=%s low_supply=%d limit=%d", kind, locale_key, len(supply_rows), limit)

    fetch_provider = allow_fetch or refresh
    fetch_budget = max(0, min(
        fetch_limit if fetch_limit is not None else default_fetch_limit,
        25,
    )) if fetch_provider else 0
    target_rows = stack_rows
    target_limit = max(1, min(limit, 25))
    target_slice = target_rows[:target_limit]
    alias_lookup = await _entity_alias_map(db, {
        row.canonical_key or normalise_name(row.canonical_name or getattr(row, name_field))
        for row, _ in target_slice
    }, research_model)
    states: list[dict[str, Any]] = []
    for index, (row, supply) in enumerate(target_slice, start=1):
        row_name = getattr(row, name_field)
        ckey = row.canonical_key or normalise_name(row.canonical_name or row_name)
        criteria = ProductCriteria(
            item_name=row_name,
            canonical_name=row.canonical_name or row_name,
            canonical_key=ckey,
            aliases=alias_lookup.get(ckey, ()),
            requested_form=row.form if hasattr(row, "form") else None,
            target_dose_mg=float(row.dose_mg) if hasattr(row, "dose_mg") and row.dose_mg is not None else None,
            ranking_mode=normalise_ranking_mode(ranking_mode),
            locale=locale_key,
        )
        states.append({
            "index": index,
            "row": row,
            "supply": supply,
            "criteria": criteria,
            "query": build_search_query(criteria),
            "best": None,
            "name_field": name_field,
        })
    state_products: dict[int, list[dict[str, Any]]] = {state["index"]: [] for state in states}
    state_metas: dict[int, list[dict[str, Any]]] = {state["index"]: [] for state in states}
    queries = [state["query"] for state in states]
    for name in provider_names:
        provider_searches = await _cached_product_searches(db, name, locale_key, queries, include_raw=True)
        fetch_states = [
            state for state in states
            if fetch_provider and (refresh or provider_searches[state["query"]].get("cache") in {"miss", "stale"})
        ][:fetch_budget]
        if fetch_states:
            fetched = await _fetch_stack_catalogs(
                fetch_states,
                locale_key,
                provider_name=name,
                concurrency=provider_config_int(name, "stack_fetch_concurrency", 3),
                total=len(target_slice),
                progress_callback=progress_callback,
            )
            by_index = {item["index"]: item for item in fetched}
            for state in fetch_states:
                fetched_item = by_index.get(state["index"])
                if not fetched_item:
                    continue
                query = state["query"]
                async with _query_fetch_lock(name, locale_key, _query_key(query)):
                    if fetched_item["status"] == "ok":
                        provider_searches[query] = await _cache_provider_products(
                            db, name, locale_key, query, fetched_item["products"],
                            include_raw=True, cache_state="refresh" if refresh else "miss",
                        )
                    else:
                        provider_searches[query] = await _cache_provider_error(
                            db, name, locale_key, query, fetched_item["status"], fetched_item["error"],
                            include_raw=True,
                        )
                if progress_callback:
                    await progress_callback({"event": "item_cached", "index": state["index"], "item_name": getattr(state["row"], name_field)})
        for state in states:
            search = provider_searches[state["query"]]
            state_products[state["index"]].extend(search.get("products") or [])
            state_metas[state["index"]].append({**search, "__provider": name})

    def _rank_all():
        for state in states:
            meta = _aggregate_search_meta(state_metas[state["index"]], state["query"], locale_key, provider_names)
            ranked = rank_products(state_products[state["index"]], state["criteria"])
            state["best"] = _build_recommendation(locale_key, state["criteria"], meta, ranked, 5)

    if states:
        await asyncio.to_thread(_rank_all)

    recommendations = []
    for state in states:
        best = state["best"]
        best["stack_item"] = _tracked_item_purchase_dict(kind, state["row"], state["supply"])
        crit = state["criteria"]
        top_title = ((best.get("top_candidate") or {}).get("product") or {}).get("title")
        logger.procurement(
            "next purchase item=%r key=%r form=%r query=%r fetched=%d matched=%d discarded=%d cache=%s status=%s top=%r",
            getattr(state["row"], name_field), crit.canonical_key, crit.requested_form, state["query"],
            len(state_products[state["index"]]), best.get("candidate_count", 0), best.get("discarded_count", 0),
            best.get("cache"), best.get("search_status"), top_title or "(none)",
        )
        recommendations.append(best)

    saved = await list_saved_recommendations(db, str(user.id), locale=locale_key)
    stale_count = sum(1 for state in states if state["best"].get("cache") in {"miss", "stale"})
    return {
        "mode": "next_purchases",
        "provider": provider_names[0] if len(provider_names) == 1 else provider_names,
        "providers": provider_names,
        "locale": locale_key,
        "ranking_mode": normalise_ranking_mode(ranking_mode),
        "stale_count": stale_count,
        "low_supply_count": len(supply_rows),
        "stack_items": [_tracked_item_purchase_dict(kind, row, supply) for row, supply in stack_rows],
        "recommendations": recommendations,
        "saved_recommendations": saved["recommendations"],
        "message": f"No active {entity_noun}s in the stack." if not stack_rows else f"No low or soon-running {entity_noun}s with enough supply data." if not supply_rows else None,
    }

async def _fetch_stack_catalogs(
    states: list[dict[str, Any]],
    locale_key: str,
    *,
    provider_name: str,
    concurrency: int,
    total: int,
    progress_callback: ProgressCallback | None,
) -> list[dict[str, Any]]:
    limit = max(1, min(concurrency, len(states)))
    semaphore = asyncio.Semaphore(limit)

    async def fetch_one(state: dict[str, Any]) -> dict[str, Any]:
        criteria = state["criteria"]
        row = state["row"]
        supply = state["supply"]
        query = build_search_query(criteria)
        async with semaphore:
            if progress_callback:
                await progress_callback({
                    "event": "stack_item",
                    "item_name": getattr(row, state.get("name_field", "supplement_name")),
                    "provider": provider_name,
                    "index": state["index"],
                    "total": total,
                    "supply_status": supply.get("status"),
                })
            provider = get_provider(provider_name)
            try:
                products = await provider.search_products(query, locale_key, progress_callback=progress_callback)
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
                status = provider_error_status(e)
                logger.procurement(
                    "%s stack catalog failed query=%r locale=%s status=%s error=%s",
                    provider_name,
                    query,
                    locale_key,
                    status,
                    e,
                )
                return {
                    "index": state["index"],
                    "query": query,
                    "status": status,
                    "error": str(e),
                    "products": [],
                }
            return {
                "index": state["index"],
                "query": query,
                "status": "ok",
                "error": None,
                "products": products,
            }

    return await asyncio.gather(*(fetch_one(state) for state in states))

async def save_recommendation(
    db: AsyncSession,
    *,
    user_id: str,
    provider_product_id: str,
    locale: str,
    item_name: str,
    provider: str = IHERB_PROVIDER,
    canonical_name: str | None = None,
    canonical_key: str | None = None,
    requested_form: str | None = None,
    reason: str | None = None,
    ranking_snapshot: dict[str, Any] | None = None,
    source: str = "chat",
) -> dict[str, Any]:
    locale_key = normalise_country(locale)
    product = await _product_by_provider_id(db, provider, provider_product_id, locale_key)
    if not product:
        raise ValueError("Product must exist in the procurement cache before it can be saved")
    key = canonical_key or normalise_name(canonical_name or item_name)
    result = await db.execute(
        select(ProcurementRecommendation).where(
            ProcurementRecommendation.user_id == user_id,
            ProcurementRecommendation.product_id == product.id,
            ProcurementRecommendation.status == "active",
        )
    )
    row = result.scalars().first()
    if not row:
        row = ProcurementRecommendation(
            user_id=user_id,
            product_id=product.id,
            status="active",
            source=source,
            locale=locale_key,
        )
        db.add(row)
    row.supplement_name = item_name
    row.canonical_name = canonical_name
    row.canonical_key = key
    row.requested_form = requested_form
    row.reason = reason
    row.ranking_snapshot = ranking_snapshot
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    logger.procurement(
        "saved recommendation item=%r product=%s locale=%s source=%s",
        item_name,
        provider_product_id,
        locale_key,
        source,
    )
    return _recommendation_to_dict(row, product)

async def list_saved_recommendations(
    db: AsyncSession,
    user_id: str,
    *,
    locale: str | None = None,
) -> dict[str, Any]:
    query = (
        select(ProcurementRecommendation, ProcurementProduct)
        .join(ProcurementProduct, ProcurementProduct.id == ProcurementRecommendation.product_id)
        .where(ProcurementRecommendation.user_id == user_id, ProcurementRecommendation.status == "active")
        .order_by(ProcurementRecommendation.updated_at.desc())
    )
    if locale:
        query = query.where(ProcurementRecommendation.locale == normalise_country(locale))
    result = await db.execute(query)
    rows = result.all()
    return {
        "mode": "saved_recommendations",
        "locale": normalise_country(locale) if locale else None,
        "recommendations": [_recommendation_to_dict(rec, product) for rec, product in rows],
    }

async def remove_saved_recommendation(
    db: AsyncSession,
    user_id: str,
    recommendation_id: str,
) -> dict[str, Any]:
    result = await db.execute(
        select(ProcurementRecommendation).where(
            ProcurementRecommendation.id == recommendation_id,
            ProcurementRecommendation.user_id == user_id,
            ProcurementRecommendation.status == "active",
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise ValueError("Recommendation not found")
    row.status = "removed"
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    logger.procurement("removed recommendation id=%s user=%s", recommendation_id, user_id)
    return {"id": recommendation_id, "status": row.status}

async def _cached_product_search(
    db: AsyncSession,
    provider: str,
    locale: str,
    query: str,
    *,
    include_raw: bool = False,
) -> dict[str, Any]:
    searches = await _cached_product_searches(db, provider, locale, [query], include_raw=include_raw)
    return searches[query]

async def _cached_product_searches(
    db: AsyncSession,
    provider: str,
    locale: str,
    queries: list[str],
    *,
    include_raw: bool = False,
) -> dict[str, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    key_by_query = {query: _query_key(query) for query in queries}
    caches: dict[str, ProcurementSearchCache] = {}
    if key_by_query:
        result = await db.execute(
            select(ProcurementSearchCache).where(
                ProcurementSearchCache.provider == provider,
                ProcurementSearchCache.locale == locale,
                ProcurementSearchCache.query_key.in_(set(key_by_query.values())),
            )
        )
        caches = {row.query_key: row for row in result.scalars().all()}
    all_product_ids: list[str] = []
    for cache in caches.values():
        all_product_ids.extend(cache.product_ids or [])
    products_by_id = {str(product.id): product for product in await _products_by_ids(db, all_product_ids)}
    searches: dict[str, dict[str, Any]] = {}
    for query, query_key in key_by_query.items():
        cache = caches.get(query_key)
        product_ids = (cache.product_ids or []) if cache else []
        products = [products_by_id[str(pid)] for pid in product_ids if str(pid) in products_by_id]
        cache_state = "hit" if cache and cache.expires_at > now else "stale" if cache else "miss"
        status = "ok" if products else "not_cached"
        logger.procurement(
            "cached product ranking query=%r locale=%s status=%s cache=%s products=%d",
            query,
            locale,
            status,
            cache_state,
            len(products),
        )
        searches[query] = {
            "provider": provider,
            "locale": locale,
            "query": query,
            "status": status,
            "cache": cache_state,
            "cached_at": cache.fetched_at.isoformat() if cache and cache.fetched_at else None,
            "expires_at": cache.expires_at.isoformat() if cache and cache.expires_at else None,
            "error": None,
            "provider_status": cache.status if cache else None,
            "provider_error": cache.error if cache else None,
            "products": [_product_to_dict(product, include_raw=include_raw) for product in products],
        }
    return searches

async def _hydrate_ranked_product_details(
    db: AsyncSession,
    provider: ProductProvider,
    locale: str,
    products: list[dict[str, Any]],
    ranked_candidates: list[dict[str, Any]],
    *,
    refresh: bool,
    allow_fetch: bool,
) -> list[dict[str, Any]] | None:
    hydrate_limit = provider_config_int(provider.provider_name, "detail_hydrate_limit", 0)
    if not allow_fetch or hydrate_limit <= 0 or not ranked_candidates:
        return None
    by_id = {str(product.get("provider_product_id")): product for product in products if product.get("provider_product_id")}
    hydrated: dict[str, dict[str, Any]] = {}
    attempted = 0
    for candidate in ranked_candidates:
        if attempted >= hydrate_limit:
            break
        if not (candidate.get("match") or {}).get("name_matched"):
            continue
        product = candidate.get("product") or {}
        product_id = str(product.get("provider_product_id") or "")
        if not product_id or product_id in hydrated:
            continue
        if product.get("has_detail_data") and not refresh:
            continue
        attempted += 1
        try:
            detail = await get_product_detail(db, product_id, locale, refresh=refresh, provider=provider)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
            status = provider_error_status(e)
            logger.procurement("%s detail hydrate failed product=%s locale=%s status=%s error=%s", provider.provider_name, product_id, locale, status, e)
            if status == "blocked":
                break
        else:
            hydrated_product = detail.get("product")
            if hydrated_product:
                hydrated[product_id] = hydrated_product
                logger.procurement("%s detail hydrated product=%s locale=%s", provider.provider_name, product_id, locale)
    if not hydrated:
        return None
    return [hydrated.get(str(product.get("provider_product_id")), by_id.get(str(product.get("provider_product_id")), product)) for product in products]

async def _get_search_cache(db: AsyncSession, provider: str, locale: str, query_key: str) -> ProcurementSearchCache | None:
    result = await db.execute(
        select(ProcurementSearchCache)
        .where(
            ProcurementSearchCache.provider == provider,
            ProcurementSearchCache.locale == locale,
            ProcurementSearchCache.query_key == query_key,
        )
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()

async def _upsert_search_cache(
    db: AsyncSession,
    provider: str,
    locale: str,
    query: str,
    status: str,
    product_ids: list[str] | None,
    *,
    raw_data: dict[str, Any] | None,
    error: str | None,
    ttl_hours: int | None = None,
) -> ProcurementSearchCache:
    now = datetime.now(timezone.utc)
    ttl = ttl_hours if ttl_hours is not None else provider_search_ttl_hours(provider)
    query_key = _query_key(query)
    await db.execute(
        pg_insert(ProcurementSearchCache)
        .values(
            id=uuid4(),
            provider=provider,
            locale=locale,
            query=query,
            query_key=query_key,
            status=status,
            product_ids=[],
            fetched_at=now,
            expires_at=now + timedelta(hours=ttl),
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(constraint="uq_procurement_search_provider_locale_query")
    )
    row = await _get_search_cache(db, provider, locale, query_key)
    row.query = query
    row.status = status
    if product_ids is not None:
        row.product_ids = product_ids
        row.raw_data = raw_data
    row.error = error
    row.fetched_at = now
    row.expires_at = now + timedelta(hours=ttl)
    row.updated_at = now
    await db.flush()
    return row

def _search_raw_data(products: list[dict[str, Any]], count: int) -> dict[str, Any]:
    pages = []
    seen = set()
    for product in products:
        raw = product.get("raw_data") if isinstance(product, dict) else None
        if not isinstance(raw, dict):
            continue
        for page in raw.get("search_pages") or []:
            key = page.get("page") if isinstance(page, dict) else None
            if key in seen:
                continue
            seen.add(key)
            pages.append(page)
    return {
        "count": count,
        "pages": sorted(pages, key=lambda item: item.get("page", 0)),
    }

async def _upsert_product(
    db: AsyncSession,
    provider: str,
    locale: str,
    data: dict[str, Any],
    query: str | None,
    existing: ProcurementProduct | None = None,
    *,
    flush: bool = True,
) -> ProcurementProduct:
    product_id = str(data["provider_product_id"])
    row = existing or (await _ensure_product_rows(db, provider, locale, {product_id: data.get("title") or product_id}))[product_id]
    now = datetime.now(timezone.utc)
    for field in (
        "title", "brand", "canonical_url", "image_url", "currency", "serving_unit",
        "dose_unit", "product_form", "availability",
    ):
        value = data.get(field)
        if value not in (None, ""):
            setattr(row, field, value)
    row.price_amount = as_decimal(data.get("price_amount")) if data.get("price_amount") is not None else row.price_amount
    row.serving_count = coerce_int(data.get("serving_count")) or row.serving_count
    row.dose_amount_mg = as_decimal(data.get("dose_amount_mg")) if data.get("dose_amount_mg") is not None else row.dose_amount_mg
    row.rating = coerce_float(data.get("rating")) if data.get("rating") is not None else row.rating
    row.review_count = coerce_int(data.get("review_count")) if data.get("review_count") is not None else row.review_count
    if data.get("barcode"):
        row.barcode = data.get("barcode")
    if data.get("forms") is not None:
        row.forms = data.get("forms")
    if data.get("ingredients") is not None:
        row.ingredients = data.get("ingredients")
    if data.get("raw_data") is not None:
        row.raw_data = data.get("raw_data")
    if data.get("detail_data") is not None:
        row.detail_data = data.get("detail_data")
    if query:
        existing_queries = row.search_queries or []
        row.search_queries = sorted({*existing_queries, query})
    row.scraped_at = now
    row.updated_at = now
    if flush:
        await db.flush()
    return row

def _row_match_signature(row: ProcurementProduct) -> str | None:
    brand = normalise_name(row.brand or "")
    key = normalise_name(row.title or "")
    if not (brand and key):
        return None
    forms = "".join(sorted(re.sub(r"[^a-z0-9]", "", str(form).lower()) for form in (row.forms or [])))
    dose = str(round(float(row.dose_amount_mg))) if row.dose_amount_mg is not None else ""
    serving = str(row.serving_count) if row.serving_count else ""
    return "|".join([brand, key, forms, dose, serving])

async def _master_by_barcode(db: AsyncSession, barcode: str) -> ProcurementMasterProduct | None:
    result = await db.execute(select(ProcurementMasterProduct).where(ProcurementMasterProduct.barcode == barcode))
    return result.scalar_one_or_none()

async def _master_by_signature(db: AsyncSession, signature: str) -> ProcurementMasterProduct | None:
    result = await db.execute(
        select(ProcurementMasterProduct).where(ProcurementMasterProduct.match_signature == signature)
    )
    return result.scalars().first()

async def _link_master_product(db: AsyncSession, row: ProcurementProduct) -> None:
    if row.barcode:
        now = datetime.now(timezone.utc)
        await db.execute(
            pg_insert(ProcurementMasterProduct)
            .values(id=uuid4(), barcode=row.barcode, created_at=now, updated_at=now)
            .on_conflict_do_nothing(
                index_elements=[ProcurementMasterProduct.barcode],
                index_where=ProcurementMasterProduct.barcode.isnot(None),
            )
        )
        master = await _master_by_barcode(db, row.barcode)
    else:
        signature = _row_match_signature(row)
        if not signature:
            return
        master = await _master_by_signature(db, signature)
        if not master:
            master = ProcurementMasterProduct(match_signature=signature)
            db.add(master)
    master.brand = master.brand or row.brand
    master.canonical_title = master.canonical_title or row.title
    master.canonical_key = master.canonical_key or normalise_name(row.title or "")
    if not master.forms and row.forms:
        master.forms = row.forms
    if master.dose_amount_mg is None and row.dose_amount_mg is not None:
        master.dose_amount_mg = row.dose_amount_mg
    if not master.serving_count and row.serving_count:
        master.serving_count = row.serving_count
    master.updated_at = datetime.now(timezone.utc)
    await db.flush()
    row.master_product_id = master.id

async def _product_by_provider_id(db: AsyncSession, provider: str, product_id: str, locale: str) -> ProcurementProduct | None:
    result = await db.execute(
        select(ProcurementProduct).where(
            ProcurementProduct.provider == provider,
            ProcurementProduct.provider_product_id == product_id,
            ProcurementProduct.locale == locale,
        )
    )
    return result.scalar_one_or_none()

async def _ensure_product_rows(
    db: AsyncSession,
    provider: str,
    locale: str,
    titles_by_product_id: dict[str, str],
) -> dict[str, ProcurementProduct]:
    if not titles_by_product_id:
        return {}
    now = datetime.now(timezone.utc)
    await db.execute(
        pg_insert(ProcurementProduct)
        .values([
            {
                "id": uuid4(),
                "provider": provider,
                "provider_product_id": product_id,
                "locale": locale,
                "title": title,
                "scraped_at": now,
                "created_at": now,
                "updated_at": now,
            }
            for product_id, title in sorted(titles_by_product_id.items())
        ])
        .on_conflict_do_nothing(constraint="uq_procurement_product_provider_locale")
    )
    result = await db.execute(
        select(ProcurementProduct).where(
            ProcurementProduct.provider == provider,
            ProcurementProduct.locale == locale,
            ProcurementProduct.provider_product_id.in_(list(titles_by_product_id)),
        )
    )
    return {row.provider_product_id: row for row in result.scalars().all()}

async def _products_by_ids(db: AsyncSession, ids: list[str]) -> list[ProcurementProduct]:
    parsed = []
    for value in ids:
        try:
            parsed.append(UUIDValue(str(value)))
        except (ValueError, TypeError):
            continue
    if not parsed:
        return []
    result = await db.execute(select(ProcurementProduct).where(ProcurementProduct.id.in_(parsed)))
    rows = result.scalars().all()
    by_id = {str(row.id): row for row in rows}
    return [by_id[str(pid)] for pid in parsed if str(pid) in by_id]

def _product_to_dict(row: ProcurementProduct, *, include_raw: bool = False) -> dict[str, Any]:
    data = {
        "id": str(row.id),
        "provider": row.provider,
        "provider_product_id": row.provider_product_id,
        "locale": row.locale,
        "master_product_id": str(row.master_product_id) if row.master_product_id else None,
        "barcode": row.barcode,
        "title": row.title,
        "brand": row.brand,
        "canonical_url": row.canonical_url,
        "image_url": row.image_url,
        "price_amount": float(row.price_amount) if row.price_amount is not None else None,
        "currency": row.currency,
        "serving_count": row.serving_count,
        "serving_unit": row.serving_unit,
        "dose_amount_mg": float(row.dose_amount_mg) if row.dose_amount_mg is not None else None,
        "dose_unit": row.dose_unit,
        "product_form": row.product_form,
        "forms": row.forms or [],
        "ingredients": row.ingredients or [],
        "availability": row.availability,
        "rating": row.rating,
        "review_count": row.review_count,
        "has_raw_data": bool(row.raw_data),
        "has_detail_data": bool(row.detail_data),
        "scraped_at": row.scraped_at.isoformat() if row.scraped_at else None,
        "detail_scraped_at": row.detail_scraped_at.isoformat() if row.detail_scraped_at else None,
    }
    if include_raw:
        data["raw_data"] = row.raw_data
        data["detail_data"] = row.detail_data
    return data

def _recommendation_to_dict(row: ProcurementRecommendation, product: ProcurementProduct) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "status": row.status,
        "source": row.source,
        "item_name": row.supplement_name,
        "canonical_name": row.canonical_name,
        "canonical_key": row.canonical_key,
        "requested_form": row.requested_form,
        "locale": row.locale,
        "reason": row.reason,
        "ranking_snapshot": ranking_snapshot_to_public(row.ranking_snapshot),
        "product": _product_to_dict(product),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }

def _tracked_item_purchase_dict(kind: str, row, supply: dict[str, Any]) -> dict[str, Any]:
    domain = TRACKED_DOMAINS[kind]
    name_field = domain["name_field"]
    return {
        "id": str(row.id),
        "item_name": getattr(row, name_field),
        "canonical_name": row.canonical_name,
        "canonical_key": row.canonical_key,
        "form": getattr(row, "form", None),
        "dose_mg": float(row.dose_mg) if hasattr(row, "dose_mg") and row.dose_mg is not None else None,
        "quantity": getattr(row, "quantity", None),
        "frequency": getattr(row, "frequency", None),
        "supply": supply,
        "kind": kind,
    }

def _query_key(query: str) -> str:
    return hashlib.md5(clean_text(query).lower().encode()).hexdigest()

def _supply_priority(supply: dict[str, Any]) -> int:
    return {"out": 0, "low": 1, "soon": 2}.get(supply.get("status"), 9)

def _recommendation_message(top: dict[str, Any] | None, search: dict[str, Any], discarded_count: int = 0) -> str:
    if top:
        return "Top candidate ranked from cached provider data."
    if search.get("error"):
        return f"No candidates because provider search returned {search.get('status')}: {search.get('error')}"
    if search.get("status") == "not_cached":
        return "No cached provider products matched this item yet."
    if discarded_count:
        return f"Provider returned {discarded_count} products but none matched this item closely enough to recommend."
    return "No provider candidates found for this query."