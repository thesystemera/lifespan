from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from models.user import User
from routers.auth import RateLimiter, get_current_user
from services.health_utils import normalise_name
from services.processing_hub import ProgressTracker, emit_data_changed, make_group_key
from services.procurement import (
    ProductCriteria,
    find_best_value_product,
    get_product_detail,
    list_saved_recommendations,
    locale_from_user,
    next_best_purchase_options,
    remove_saved_recommendation,
    save_recommendation,
    search_products,
)
from services.research_seed import initial_research_service
from services.research_supplement import find_canonical


router = APIRouter(prefix="/procurement", tags=["procurement"])


class SaveRecommendationIn(BaseModel):
    provider_product_id: str
    locale: str | None = None
    supplement_name: str
    canonical_name: str | None = None
    canonical_key: str | None = None
    requested_form: str | None = None
    reason: str | None = None
    ranking_snapshot: dict[str, Any] | None = Field(default=None)


async def _resolve_supplement_identity(name: str, db: AsyncSession) -> dict[str, str | None]:
    research = await find_canonical(db, name)
    if research:
        return {
            "canonical_name": research.canonical_name,
            "canonical_key": normalise_name(research.canonical_name),
            "identity_source": "research",
        }
    ac = await initial_research_service.suggest(name, "supplements", db, limit=1)
    suggestions = ac.get("suggestions") or []
    if suggestions and suggestions[0].get("canonical"):
        canonical = suggestions[0]["canonical"]
        return {
            "canonical_name": canonical,
            "canonical_key": normalise_name(canonical),
            "identity_source": "autocomplete_cache",
        }
    return {
        "canonical_name": name,
        "canonical_key": normalise_name(name),
        "identity_source": "raw_name",
    }


def _make_procurement_progress(user: User, title: str):
    tracker = ProgressTracker(
        str(user.id),
        f"shopping-{uuid4()}",
        "shopping",
        title,
        group_key=make_group_key("shopping", "catalog"),
    )
    state = {"started": False}

    async def progress(event: dict[str, Any]):
        if not state["started"]:
            state["started"] = True
            await tracker.started({"source": "procurement"})
        event_type = event.get("event")
        if event_type == "stack_item":
            total = max(1, int(event.get("total") or 1))
            index = max(1, int(event.get("index") or 1))
            percent = min(90, 8 + round(((index - 1) / total) * 72))
            await tracker.stage(f"Cataloging {event.get('supplement_name') or 'stack item'}", percent=percent, detail=event)
            return
        if event_type == "search_start":
            await tracker.stage(f"Opening iHerb catalog for {event.get('query') or 'query'}", percent=6, detail=event)
            return
        if event_type == "search_page":
            max_pages = max(1, int(event.get("max_pages") or 1))
            page = max(1, int(event.get("page") or 1))
            percent = min(94, 18 + round((page / max_pages) * 70))
            total_products = event.get("total_products") or 0
            query = event.get("query") or "catalog"
            await tracker.stage(f"{query}: iHerb page {page}, {total_products} products", percent=percent, detail=event)

    return tracker, state, progress


async def _complete_procurement_progress(tracker: ProgressTracker, state: dict[str, bool], user: User, result: dict[str, Any]):
    if not state.get("started"):
        return
    status = result.get("status") or result.get("search_status")
    if status in {"blocked", "error"}:
        await tracker.failed(result.get("error") or f"Provider returned {status}", detail={"status": status, "cache": result.get("cache")})
        return
    await tracker.completed({"status": status, "cache": result.get("cache")}, stage="Shopping catalog updated")
    await emit_data_changed(str(user.id), {"shopping"})


async def _fail_procurement_progress(tracker: ProgressTracker, state: dict[str, bool], error: Exception):
    if state.get("started"):
        await tracker.failed(str(error))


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
    tracker, state, progress = _make_procurement_progress(current_user, f"Shopping search: {query}")
    try:
        if require_known:
            identity = await _resolve_supplement_identity(query, db)
            if identity["identity_source"] == "raw_name":
                raise HTTPException(status_code=422, detail="Pick a known supplement match before searching products")
            query = identity["canonical_name"] or query
        result = await search_products(
            db,
            query,
            locale_from_user(current_user, locale),
            refresh=refresh,
            allow_fetch=not cached_only,
            progress_callback=progress if not cached_only else None,
        )
        await _complete_procurement_progress(tracker, state, current_user, result)
        return result
    except Exception as e:
        await _fail_procurement_progress(tracker, state, e)
        raise


@router.get("/products/{provider_product_id}")
async def get_procurement_product_detail(
    provider_product_id: str,
    locale: str | None = None,
    refresh: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    return await get_product_detail(db, provider_product_id, locale_from_user(current_user, locale), refresh=refresh)


@router.get("/best-value")
async def get_best_value_product(
    supplement: str = Query(..., min_length=2),
    form: str | None = None,
    target_dose_mg: float | None = Query(None, ge=0),
    ranking_mode: str = Query("overall", pattern="^(overall|best_value|best_reviewed|lowest_price|relevance)$"),
    locale: str | None = None,
    refresh: bool = False,
    cached_only: bool = False,
    require_known: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    tracker, state, progress = _make_procurement_progress(current_user, f"Shopping: {supplement}")
    try:
        identity = await _resolve_supplement_identity(supplement, db)
        if require_known and identity["identity_source"] == "raw_name":
            raise HTTPException(status_code=422, detail="Pick a known supplement match before searching products")
        result = await find_best_value_product(
            db,
            ProductCriteria(
                supplement_name=supplement,
                canonical_name=identity["canonical_name"],
                canonical_key=identity["canonical_key"],
                requested_form=form,
                target_dose_mg=target_dose_mg,
                ranking_mode=ranking_mode,
                locale=locale_from_user(current_user, locale),
            ),
            refresh=refresh,
            allow_fetch=not cached_only,
            progress_callback=progress if not cached_only else None,
        )
        result["identity_source"] = identity["identity_source"]
        await _complete_procurement_progress(tracker, state, current_user, result)
        return result
    except Exception as e:
        await _fail_procurement_progress(tracker, state, e)
        raise


@router.get("/next-purchases")
async def get_next_purchase_options(
    locale: str | None = None,
    refresh: bool = False,
    cached_only: bool = False,
    limit: int = Query(12, ge=1, le=25),
    ranking_mode: str = Query("overall", pattern="^(overall|best_value|best_reviewed|lowest_price|relevance)$"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(RateLimiter("searches")),
):
    tracker, state, progress = _make_procurement_progress(current_user, "Shopping catalog")
    try:
        result = await next_best_purchase_options(
            db,
            current_user,
            locale=locale,
            refresh=refresh,
            allow_fetch=not cached_only,
            limit=limit,
            ranking_mode=ranking_mode,
            progress_callback=progress,
        )
        await _complete_procurement_progress(tracker, state, current_user, result)
        return result
    except Exception as e:
        await _fail_procurement_progress(tracker, state, e)
        raise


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
    identity = await _resolve_supplement_identity(data.canonical_name or data.supplement_name, db)
    return await save_recommendation(
        db,
        user_id=str(current_user.id),
        provider_product_id=data.provider_product_id,
        locale=locale_from_user(current_user, data.locale),
        supplement_name=data.supplement_name,
        canonical_name=data.canonical_name or identity["canonical_name"],
        canonical_key=data.canonical_key or identity["canonical_key"],
        requested_form=data.requested_form,
        reason=data.reason,
        ranking_snapshot=data.ranking_snapshot,
        source="api",
    )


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
    await emit_data_changed(str(current_user.id), {"shopping"})
    return result
