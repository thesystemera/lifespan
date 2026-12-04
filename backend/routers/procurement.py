from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy.exc import SQLAlchemyError

from core.background import spawn
from db.database import AsyncSessionLocal, get_db
from services import logger
from models.user import User
from routers.auth import RateLimiter, get_current_user
from services.progress_hub import ProgressTracker, emit_data_changed, make_group_key
from services.procurement.common import provider_error_status
from services.procurement import (
    ProductCriteria,
    RANKING_MODE_PATTERN,
    find_best_value_product,
    get_product_detail,
    get_provider,
    list_saved_recommendations,
    locale_from_user,
    next_best_purchase_options,
    remove_saved_recommendation,
    resolve_enabled_providers,
    save_recommendation,
    search_products_multi,
    set_provider_preference,
)
from services.research_service import find_canonical
from services.tracked_entity import resolve_entity_identity

router = APIRouter(prefix="/procurement", tags=["procurement"])

class SaveRecommendationIn(BaseModel):
    provider_product_id: str
    provider: str = "iherb"
    locale: str | None = None
    supplement_name: str
    canonical_name: str | None = None
    canonical_key: str | None = None
    requested_form: str | None = None
    reason: str | None = None
    ranking_snapshot: dict[str, Any] | None = Field(default=None)

class ProviderPreferenceIn(BaseModel):
    enabled: bool

def _identity_aliases(identity: dict[str, Any]) -> tuple[str, ...]:
    return tuple((identity.get("research_preview") or {}).get("aliases") or [])

def _make_procurement_progress(user_id: str, title: str):
    tracker = ProgressTracker(
        user_id,
        f"procurement-{uuid4()}",
        "procurement",
        title,
        group_key=make_group_key("procurement", "catalog"),
    )
    state = {"percent": 0}

    async def stage(stage_text: str, *, percent: int, detail: dict[str, Any]):
        state["percent"] = max(state["percent"], percent)
        await tracker.stage(stage_text, percent=state["percent"], detail=detail)

    async def progress(event: dict[str, Any]):
        if not tracker.has_started:
            await tracker.started({"source": "procurement"})
        event_type = event.get("event")
        if event_type == "item_cached":
            await emit_data_changed(user_id, {"procurement"})
            return
        if event_type == "stack_item":
            total = max(1, int(event.get("total") or 1))
            index = max(1, int(event.get("index") or 1))
            percent = min(90, 8 + round(((index - 1) / total) * 72))
            await stage(f"Cataloging {event.get('item_name') or 'stack item'} ({index}/{total})", percent=percent, detail=event)
            return
        if event_type == "search_start":
            await stage(f"Opening catalog for {event.get('query') or 'query'}", percent=6, detail=event)
            return
        if event_type == "search_page":
            max_pages = max(1, int(event.get("max_pages") or 1))
            page = max(1, int(event.get("page") or 1))
            percent = min(94, 18 + round((page / max_pages) * 70))
            total_products = event.get("total_products") or 0
            query = event.get("query") or "catalog"
            await stage(f"{query}: page {page}, {total_products} products", percent=percent, detail=event)

    return tracker, progress

async def _complete_procurement_progress(tracker: ProgressTracker, user_id: str, result: dict[str, Any]):
    if not tracker.has_started:
        return
    status = result.get("status") or result.get("search_status")
    if status in {"blocked", "error"}:
        await tracker.failed(result.get("error") or f"Provider returned {status}", detail={"status": status, "cache": result.get("cache")})
        return
    await tracker.completed({"status": status, "cache": result.get("cache")}, stage="Shopping catalog updated")
    await emit_data_changed(user_id, {"procurement"})

_active_catalog_refreshes: set[str] = set()

def _schedule_catalog_refresh(user_id: str, locale: str | None, ranking_mode: str, limit: int) -> bool:
    if user_id in _active_catalog_refreshes:
        return True
    _active_catalog_refreshes.add(user_id)
    tracker, progress = _make_procurement_progress(user_id, "Shopping catalog refresh")

    async def _run():
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(select(User).where(User.id == user_id))
                user = result.scalar_one_or_none()
                if not user:
                    return
                enabled = await resolve_enabled_providers(session, user, locale)
                refreshed = await next_best_purchase_options(
                    session,
                    user,
                    locale=locale,
                    providers=enabled["enabled"],
                    allow_fetch=True,
                    limit=limit,
                    ranking_mode=ranking_mode,
                    progress_callback=progress,
                )
                await _complete_procurement_progress(tracker, user_id, refreshed)
        except (OSError, RuntimeError, ValueError, SQLAlchemyError) as e:
            logger.procurement("catalog refresh FAILED user=%s error=%r", user_id, e)
            logger.exception("Procurement catalog refresh failed for %s", user_id)
            if tracker.has_started:
                await tracker.failed(str(e))
        finally:
            _active_catalog_refreshes.discard(user_id)

    spawn(_run())
    return True

@router.get("/products/search")
async def search_procurement_products(
    query: str = Query(..., min_length=2),
    locale: str | None = None,
    refresh: bool = False,
    cached_only: bool = False,
    require_known: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    tracker, progress = _make_procurement_progress(str(current_user.id), f"Shopping search: {query}")
    async with tracker.guard():
        if require_known:
            identity = await resolve_entity_identity(query, "supplements", db, find_canonical)
            if identity["identity_source"] == "raw_name":
                raise HTTPException(status_code=422, detail="Pick a known supplement match before searching products")
            query = identity["canonical_name"] or query
        enabled = await resolve_enabled_providers(db, current_user, locale)
        result = await search_products_multi(
            db,
            query,
            enabled["locale"],
            enabled["enabled"],
            refresh=refresh,
            allow_fetch=not cached_only,
            progress_callback=progress if not cached_only else None,
        )
        await _complete_procurement_progress(tracker, str(current_user.id), result)
        return result

@router.get("/products/{provider_product_id:path}")
async def get_procurement_product_detail(
    provider_product_id: str,
    provider: str = "iherb",
    locale: str | None = None,
    refresh: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    try:
        provider_impl = get_provider(provider)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        return await get_product_detail(db, provider_product_id, locale_from_user(current_user, locale), refresh=refresh, provider=provider_impl)
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        logger.procurement("%s product detail failed product=%s error=%s", provider, provider_product_id, exc)
        raise HTTPException(status_code=502, detail=f"Provider returned {provider_error_status(exc)}: {exc}") from exc

@router.get("/best-value")
async def get_best_value_product(
    supplement: str = Query(..., min_length=2),
    form: str | None = None,
    target_dose_mg: float | None = Query(None, ge=0),
    ranking_mode: str = Query("overall", pattern=RANKING_MODE_PATTERN),
    locale: str | None = None,
    refresh: bool = False,
    cached_only: bool = False,
    require_known: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    tracker, progress = _make_procurement_progress(str(current_user.id), f"Shopping: {supplement}")
    async with tracker.guard():
        identity = await resolve_entity_identity(supplement, "supplements", db, find_canonical)
        if require_known and identity["identity_source"] == "raw_name":
            raise HTTPException(status_code=422, detail="Pick a known supplement match before searching products")
        enabled = await resolve_enabled_providers(db, current_user, locale)
        result = await find_best_value_product(
            db,
            ProductCriteria(
                item_name=supplement,
                canonical_name=identity["canonical_name"],
                canonical_key=identity["canonical_key"],
                aliases=_identity_aliases(identity),
                requested_form=form,
                target_dose_mg=target_dose_mg,
                ranking_mode=ranking_mode,
                locale=enabled["locale"],
            ),
            providers=enabled["enabled"],
            refresh=refresh,
            allow_fetch=not cached_only,
            progress_callback=progress if not cached_only else None,
        )
        result["identity_source"] = identity["identity_source"]
        await _complete_procurement_progress(tracker, str(current_user.id), result)
        return result

@router.get("/next-purchases")
async def get_next_purchase_options(
    locale: str | None = None,
    refresh: bool = False,
    cached_only: bool = False,
    limit: int = Query(12, ge=1, le=25),
    ranking_mode: str = Query("overall", pattern=RANKING_MODE_PATTERN),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    enabled = await resolve_enabled_providers(db, current_user, locale)
    if cached_only and not refresh:
        result = await next_best_purchase_options(
            db,
            current_user,
            locale=locale,
            providers=enabled["enabled"],
            allow_fetch=False,
            limit=limit,
            ranking_mode=ranking_mode,
        )
        result["refresh_scheduled"] = bool(result.get("stale_count")) and _schedule_catalog_refresh(
            str(current_user.id), locale, ranking_mode, limit,
        )
        return result
    tracker, progress = _make_procurement_progress(str(current_user.id), "Shopping catalog")
    async with tracker.guard():
        result = await next_best_purchase_options(
            db,
            current_user,
            locale=locale,
            providers=enabled["enabled"],
            refresh=refresh,
            allow_fetch=True,
            limit=limit,
            ranking_mode=ranking_mode,
            progress_callback=progress,
        )
        await _complete_procurement_progress(tracker, str(current_user.id), result)
        return result

@router.get("/recommendations")
async def get_saved_recommendations(
    locale: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await list_saved_recommendations(db, str(current_user.id), locale=locale_from_user(current_user, locale))

@router.post("/recommendations", status_code=201)
async def create_saved_recommendation(
    data: SaveRecommendationIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    identity = await resolve_entity_identity(data.canonical_name or data.supplement_name, "supplements", db, find_canonical)
    saved = await save_recommendation(
        db,
        user_id=str(current_user.id),
        provider_product_id=data.provider_product_id,
        provider=data.provider,
        locale=locale_from_user(current_user, data.locale),
        item_name=data.supplement_name,
        canonical_name=data.canonical_name or identity["canonical_name"],
        canonical_key=data.canonical_key or identity["canonical_key"],
        requested_form=data.requested_form,
        reason=data.reason,
        ranking_snapshot=data.ranking_snapshot,
        source="api",
    )
    await emit_data_changed(str(current_user.id), {"procurement"})
    return saved

@router.delete("/recommendations/{recommendation_id}")
async def delete_saved_recommendation(
    recommendation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await remove_saved_recommendation(db, str(current_user.id), recommendation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await emit_data_changed(str(current_user.id), {"procurement"})
    return result

@router.get("/providers")
async def get_procurement_providers(
    locale: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await resolve_enabled_providers(db, current_user, locale)

@router.put("/providers/{provider}")
async def update_procurement_provider(
    provider: str,
    data: ProviderPreferenceIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await set_provider_preference(db, current_user.id, provider, data.enabled)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await emit_data_changed(str(current_user.id), {"procurement"})
    return result