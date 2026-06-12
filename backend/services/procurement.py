import asyncio
import hashlib
import json
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from urllib.parse import quote_plus, urljoin
from uuid import UUID as UUIDValue

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.scraper_transport import ScraperBlockedError, ScraperTransport
from models.health_record import SupplementStack
from models.procurement import ProcurementProduct, ProcurementRecommendation, ProcurementSearchCache
from models.user import User
from services import logger
from services.health_utils import compute_supply_status, normalise_name


IHERB_PROVIDER = "iherb"
_IHERB_HOSTS = {
    "NZ": "https://nz.iherb.com",
    "AU": "https://au.iherb.com",
    "US": "https://www.iherb.com",
    "CA": "https://ca.iherb.com",
    "GB": "https://uk.iherb.com",
}
_LOCALE_CURRENCY = {
    "NZ": "NZD",
    "AU": "AUD",
    "US": "USD",
    "CA": "CAD",
    "GB": "GBP",
}
_CURRENCY_SYMBOLS = {
    "NZ$": "NZD",
    "AU$": "AUD",
    "US$": "USD",
    "CA$": "CAD",
    "$": "USD",
    "\u00a3": "GBP",
    "\u20ac": "EUR",
}
_FORM_PATTERNS = {
    "MK-7": ("mk-7", "mk7", "mk 7", "menaquinone-7", "menaquinone 7"),
    "MK-4": ("mk-4", "mk4", "mk 4", "menaquinone-4", "menaquinone 4"),
    "D3": ("d3", "cholecalciferol"),
    "D2": ("d2", "ergocalciferol"),
    "Glycinate": ("glycinate", "bisglycinate"),
    "Citrate": ("citrate",),
    "Malate": ("malate",),
    "Oxide": ("oxide",),
    "L-Threonate": ("l-threonate", "threonate", "magtein"),
    "Methylcobalamin": ("methylcobalamin", "methyl b12", "methyl-b12"),
    "Cyanocobalamin": ("cyanocobalamin",),
    "Ubiquinol": ("ubiquinol",),
    "Ubiquinone": ("ubiquinone",),
    "Palmitoylethanolamide": ("palmitoylethanolamide", "pea"),
}
_PRODUCT_FORMS = {
    "powder": ("powder",),
    "capsule": ("capsule", "capsules", "cap", "caps", "vcap", "vcaps"),
    "tablet": ("tablet", "tablets"),
    "softgel": ("softgel", "softgels"),
    "liquid": ("liquid", "drops", "spray"),
    "gummy": ("gummy", "gummies"),
}
_BAD_STOCK_WORDS = ("out of stock", "unavailable", "sold out", "discontinued")
_GOOD_STOCK_WORDS = ("in stock", "available")
_REVIEW_PRIOR_RATING = 4.2
_REVIEW_PRIOR_COUNT = 80
_RANKING_MODES = {"overall", "best_value", "best_reviewed", "lowest_price", "relevance"}

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


class ProductProvider(Protocol):
    provider_name: str

    async def search_products(self, query: str, locale: str, progress_callback: ProgressCallback | None = None) -> list[dict[str, Any]]:
        ...

    async def get_product_detail(self, product_id: str, locale: str) -> dict[str, Any]:
        ...


@dataclass
class ProductCriteria:
    supplement_name: str
    canonical_name: str | None = None
    canonical_key: str | None = None
    requested_form: str | None = None
    target_dose_mg: float | None = None
    ranking_mode: str = "overall"
    locale: str = "US"


class IHerbProvider:
    provider_name = IHERB_PROVIDER

    def __init__(self):
        self.settings = get_settings()
        self.transport = ScraperTransport(self.provider_name, timeout=self.settings.IHERB_HTTP_TIMEOUT)

    async def search_products(self, query: str, locale: str, progress_callback: ProgressCallback | None = None) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        page_stats = []
        max_pages = max(1, self.settings.IHERB_MAX_SEARCH_PAGES)
        concurrency = max(1, min(self.settings.IHERB_SEARCH_PAGE_CONCURRENCY, max_pages))
        if progress_callback:
            await progress_callback({
                "event": "search_start",
                "query": query,
                "locale": locale,
                "max_pages": max_pages,
            })
        for batch_start in range(1, max_pages + 1, concurrency):
            batch_pages = list(range(batch_start, min(max_pages, batch_start + concurrency - 1) + 1))
            page_results = await asyncio.gather(
                *(self._fetch_search_page(query, locale, page) for page in batch_pages),
                return_exceptions=True,
            )
            should_stop = False
            for page, result in zip(batch_pages, page_results):
                if isinstance(result, Exception):
                    if page == 1 or not found:
                        raise result
                    logger.shopping("iHerb search page failed query=%r locale=%s page=%d error=%s", query, locale, page, result)
                    should_stop = True
                    break
                page_products = result
                new_count = 0
                for product in page_products:
                    product_id = str(product.get("provider_product_id") or "")
                    if not product_id or product_id in found:
                        continue
                    found[product_id] = product
                    new_count += 1
                    if len(found) >= self.settings.IHERB_MAX_SEARCH_RESULTS:
                        break
                page_stats.append({"page": page, "products": len(page_products), "new": new_count})
                logger.shopping("iHerb search page query=%r locale=%s page=%d products=%d new=%d total=%d", query, locale, page, len(page_products), new_count, len(found))
                if progress_callback:
                    await progress_callback({
                        "event": "search_page",
                        "query": query,
                        "locale": locale,
                        "page": page,
                        "max_pages": max_pages,
                        "products": len(page_products),
                        "new_products": new_count,
                        "total_products": len(found),
                    })
                if not page_products or new_count == 0 or len(found) >= self.settings.IHERB_MAX_SEARCH_RESULTS:
                    should_stop = True
                    break
            if should_stop:
                break
        products = list(found.values())[: self.settings.IHERB_MAX_SEARCH_RESULTS]
        for product in products:
            raw = product.setdefault("raw_data", {})
            raw["search_pages"] = page_stats
            raw["search_total_products"] = len(products)
        return products

    async def _fetch_search_page(self, query: str, locale: str, page: int) -> list[dict[str, Any]]:
        html = await self._fetch(_iherb_search_url(query, locale, page), locale)
        return await asyncio.to_thread(self._parse_search, html, query, locale, page)

    async def get_product_detail(self, product_id: str, locale: str) -> dict[str, Any]:
        html = await self._fetch(f"{_iherb_base(locale)}/pr/{quote_plus(product_id)}", locale)
        return await asyncio.to_thread(self._parse_detail, html, product_id, locale)

    async def _fetch(self, url: str, locale: str) -> str:
        response = await self.transport.fetch_text(
            url,
            locale=locale,
            blocked_markers=("challenge-error-text", "__cf_chl", "enable javascript and cookies"),
            mode=self.settings.IHERB_SCRAPER_MODE,
        )
        logger.shopping("iHerb fetch OK url=%s mode=%s status=%s profile=%s attempt=%d ms=%d", url, response.mode, response.status_code, response.profile, response.attempt, response.elapsed_ms)
        return response.text

    def _parse_search(self, html: str, query: str, locale: str, page: int = 1) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        found: dict[str, dict[str, Any]] = {}
        for source_position, anchor in enumerate(soup.select("a[href*='/pr/']"), start=1):
            href = anchor.get("href") or ""
            provider_product_id = _extract_product_id(href)
            if not provider_product_id or provider_product_id in found:
                continue
            card = _nearest_product_card(anchor)
            title = _clean_text(anchor.get("title") or anchor.get("aria-label") or anchor.get_text(" ", strip=True))
            if len(title) < 8 and card is not None:
                title = _first_text(card, (".product-title", "[class*='product-title']", "[data-test*='product-title']")) or title
            if len(title) < 8:
                continue
            card_text = card.get_text(" ", strip=True) if card is not None else anchor.get_text(" ", strip=True)
            price_text = _first_text(card, ("[class*='price']", "[data-test*='price']", ".price")) if card is not None else ""
            price_amount, currency = _parse_price(price_text or card_text, locale)
            rating_text = _rating_text(card) if card is not None else ""
            rating = _parse_rating(rating_text or card_text)
            review_count = _parse_review_count(rating_text or card_text)
            absolute_url = urljoin(_iherb_base(locale), href)
            product = _product_from_text(
                provider_product_id=provider_product_id,
                locale=locale,
                title=title,
                brand=_first_text(card, ("[class*='brand']", "[data-test*='brand']")) if card is not None else None,
                canonical_url=absolute_url,
                image_url=_image_url(card, locale),
                price_amount=price_amount,
                currency=currency,
                rating=rating,
                review_count=review_count,
                availability=_parse_availability(card_text),
                raw_data={
                    "source": "search",
                    "query": query,
                    "page": page,
                    "source_position": source_position,
                    "url": _iherb_search_url(query, locale, page),
                    "rating_text": rating_text,
                    "text": card_text[:2000],
                },
            )
            found[provider_product_id] = product
        return list(found.values())

    def _parse_detail(self, html: str, product_id: str, locale: str) -> dict[str, Any]:
        soup = BeautifulSoup(html, "html.parser")
        json_product = _json_ld_product(soup)
        title = _clean_text(
            _json_value(json_product, "name")
            or _first_text(soup, ("h1", "[data-test*='product-title']", ".product-title"))
        )
        body_text = soup.get_text(" ", strip=True)
        offers = _json_value(json_product, "offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        aggregate = _json_value(json_product, "aggregateRating") or {}
        price_amount = _coerce_float(_json_value(offers, "price"))
        currency = _json_value(offers, "priceCurrency") or _locale_currency(locale)
        rating = _coerce_float(_json_value(aggregate, "ratingValue")) or _parse_rating(body_text)
        review_count = _coerce_int(_json_value(aggregate, "reviewCount")) or _parse_review_count(body_text)
        availability = _availability_from_offer(_json_value(offers, "availability")) or _parse_availability(body_text)
        brand = _json_value(json_product, "brand")
        if isinstance(brand, dict):
            brand = brand.get("name")
        image = _json_value(json_product, "image")
        if isinstance(image, list):
            image = image[0] if image else None
        image = image or _meta_image(soup, locale)
        detail = _product_from_text(
            provider_product_id=product_id,
            locale=locale,
            title=title or product_id,
            brand=_clean_text(brand),
            canonical_url=_canonical_url(soup) or f"{_iherb_base(locale)}/pr/{quote_plus(product_id)}",
            image_url=image,
            price_amount=price_amount,
            currency=currency,
            rating=rating,
            review_count=review_count,
            availability=availability,
            raw_data={"source": "detail", "text": body_text[:4000]},
        )
        detail["detail_data"] = {
            "json_ld": json_product,
            "supplement_facts_text": _section_after_heading(body_text, "Supplement Facts", 2500),
            "ingredients_text": _section_after_heading(body_text, "Other Ingredients", 1200),
        }
        return detail


def locale_from_user(user: User | None, explicit_locale: str | None = None) -> str:
    if explicit_locale:
        return _normalise_locale(explicit_locale)
    if user and user.country_code:
        return _normalise_locale(user.country_code)
    if user and user.locale:
        return _normalise_locale(user.locale)
    return "US"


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
    clean_query = _clean_text(query)
    if not clean_query:
        raise ValueError("query is required")
    locale_key = _normalise_locale(locale)
    provider = provider or IHerbProvider()
    now = datetime.now(timezone.utc)
    query_key = _query_key(clean_query)
    cache = await _get_search_cache(db, provider.provider_name, locale_key, query_key)
    if cache and not refresh:
        products = await _products_by_ids(db, cache.product_ids or [])
        cache_state = "hit" if cache.expires_at > now else "stale"
        if (products and cache.expires_at > now) or not allow_fetch:
            logger.shopping(
                "iHerb search cache %s query=%r locale=%s status=%s products=%d",
                cache_state,
                clean_query,
                locale_key,
                cache.status,
                len(products),
            )
            return {
                "provider": provider.provider_name,
                "locale": locale_key,
                "query": clean_query,
                "status": cache.status,
                "cache": cache_state,
                "cached_at": cache.fetched_at.isoformat() if cache.fetched_at else None,
                "expires_at": cache.expires_at.isoformat() if cache.expires_at else None,
                "error": cache.error,
                "products": [_product_to_dict(p, include_raw=include_raw) for p in products],
            }
        if products:
            logger.shopping(
                "iHerb search cache stale query=%r locale=%s products=%d; fetching provider",
                clean_query,
                locale_key,
                len(products),
            )
        blocked_until = (cache.fetched_at or now) + timedelta(hours=get_settings().SCRAPER_BLOCKED_CACHE_TTL_HOURS)
        if cache.status == "blocked" and blocked_until > now:
            logger.shopping(
                "iHerb search blocked cache query=%r locale=%s expires=%s",
                clean_query,
                locale_key,
                blocked_until.isoformat(),
            )
            return {
                "provider": provider.provider_name,
                "locale": locale_key,
                "query": clean_query,
                "status": cache.status,
                "cache": cache_state,
                "cached_at": cache.fetched_at.isoformat() if cache.fetched_at else None,
                "expires_at": blocked_until.isoformat(),
                "error": cache.error,
                "products": [],
            }
        logger.shopping(
            "iHerb search cache empty query=%r locale=%s status=%s; fetching provider",
            clean_query,
            locale_key,
            cache.status,
        )

    if not allow_fetch:
        logger.shopping("iHerb search cache miss skipped query=%r locale=%s", clean_query, locale_key)
        return {
            "provider": provider.provider_name,
            "locale": locale_key,
            "query": clean_query,
            "status": "not_cached",
            "cache": "miss",
            "error": None,
            "products": [],
        }

    logger.shopping("iHerb search cache miss query=%r locale=%s refresh=%s", clean_query, locale_key, refresh)
    try:
        scraped = await provider.search_products(clean_query, locale_key, progress_callback=progress_callback)
        rows = []
        existing_by_product_id = await _products_by_provider_ids(
            db,
            provider.provider_name,
            locale_key,
            [str(item.get("provider_product_id") or "") for item in scraped],
        )
        for item in scraped:
            product_id = str(item.get("provider_product_id") or "")
            rows.append(await _upsert_product(
                db,
                provider.provider_name,
                locale_key,
                item,
                clean_query,
                existing=existing_by_product_id.get(product_id),
                flush=False,
            ))
        await db.flush()
        await _upsert_search_cache(
            db,
            provider.provider_name,
            locale_key,
            clean_query,
            "ok",
            [str(row.id) for row in rows],
            raw_data=_search_raw_data(scraped, len(rows)),
            error=None,
        )
        await db.commit()
        logger.shopping("iHerb search cached query=%r locale=%s products=%d", clean_query, locale_key, len(rows))
        return {
            "provider": provider.provider_name,
            "locale": locale_key,
            "query": clean_query,
            "status": "ok",
            "cache": "refresh" if refresh else "miss",
            "products": [_product_to_dict(p, include_raw=include_raw) for p in rows],
        }
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        status = _provider_error_status(e)
        logger.shopping("iHerb search cache miss failed query=%r locale=%s status=%s error=%s", clean_query, locale_key, status, e)
        await _upsert_search_cache(
            db,
            provider.provider_name,
            locale_key,
            clean_query,
            status,
            [],
            raw_data={"count": 0},
            error=str(e),
            ttl_hours=get_settings().SCRAPER_BLOCKED_CACHE_TTL_HOURS if status == "blocked" else max(1, get_settings().IHERB_SEARCH_CACHE_TTL_HOURS // 4),
        )
        await db.commit()
        return {
            "provider": provider.provider_name,
            "locale": locale_key,
            "query": clean_query,
            "status": status,
            "cache": "negative",
            "error": str(e),
            "products": [],
        }


async def get_product_detail(
    db: AsyncSession,
    provider_product_id: str,
    locale: str | None = None,
    *,
    refresh: bool = False,
    provider: ProductProvider | None = None,
) -> dict[str, Any]:
    locale_key = _normalise_locale(locale)
    provider = provider or IHerbProvider()
    row = await _product_by_provider_id(db, provider.provider_name, provider_product_id, locale_key)
    now = datetime.now(timezone.utc)
    detail_cutoff = now - timedelta(hours=get_settings().IHERB_DETAIL_CACHE_TTL_HOURS)
    if row and row.detail_data and row.detail_scraped_at and row.detail_scraped_at > detail_cutoff and not refresh:
        return {"provider": provider.provider_name, "locale": locale_key, "cache": "hit", "product": _product_to_dict(row, include_raw=True)}

    detail = await provider.get_product_detail(provider_product_id, locale_key)
    row = await _upsert_product(db, provider.provider_name, locale_key, detail, None, existing=row)
    row.detail_data = detail.get("detail_data") or detail
    row.detail_scraped_at = now
    await db.commit()
    await db.refresh(row)
    return {"provider": provider.provider_name, "locale": locale_key, "cache": "refresh" if refresh else "miss", "product": _product_to_dict(row, include_raw=True)}


async def find_best_value_product(
    db: AsyncSession,
    criteria: ProductCriteria,
    *,
    refresh: bool = False,
    allow_fetch: bool = True,
    limit: int = 8,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    locale_key = _normalise_locale(criteria.locale)
    canonical_name = criteria.canonical_name or criteria.supplement_name
    canonical_key = criteria.canonical_key or normalise_name(canonical_name)
    criteria = ProductCriteria(
        supplement_name=criteria.supplement_name,
        canonical_name=canonical_name,
        canonical_key=canonical_key,
        requested_form=criteria.requested_form,
        target_dose_mg=criteria.target_dose_mg,
        ranking_mode=_normalise_ranking_mode(criteria.ranking_mode),
        locale=locale_key,
    )
    query = _build_search_query(criteria)
    provider = IHerbProvider()
    if allow_fetch:
        search = await search_products(db, query, locale_key, refresh=refresh, include_raw=True, provider=provider, progress_callback=progress_callback)
    else:
        search = await _cached_product_search(db, IHERB_PROVIDER, locale_key, query, criteria, include_raw=True)
    products = search.get("products") or []
    ranked_candidates = await asyncio.to_thread(_rank_products, products, criteria)
    hydrated_products = await _hydrate_ranked_product_details(
        db,
        provider,
        locale_key,
        products,
        ranked_candidates,
        refresh=refresh,
        allow_fetch=allow_fetch,
    )
    if hydrated_products is not None:
        products = hydrated_products
        ranked_candidates = await asyncio.to_thread(_rank_products, products, criteria)
    candidates = [_candidate_to_public(candidate) for candidate in ranked_candidates]
    top = candidates[0] if candidates else None
    return {
        "mode": "best_value",
        "provider": search["provider"],
        "locale": locale_key,
        "query": query,
        "search_status": search["status"],
        "provider_status": search.get("provider_status"),
        "cache": search["cache"],
        "error": search.get("error"),
        "criteria": _criteria_to_dict(criteria),
        "top_candidate": top,
        "candidates": candidates[:limit],
        "candidate_count": len(candidates),
        "message": _recommendation_message(top, search),
    }


async def next_best_purchase_options(
    db: AsyncSession,
    user: User,
    *,
    locale: str | None = None,
    refresh: bool = False,
    allow_fetch: bool = True,
    fetch_limit: int | None = None,
    limit: int = 3,
    ranking_mode: str = "overall",
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    locale_key = locale_from_user(user, locale)
    result = await db.execute(
        select(SupplementStack)
        .where(SupplementStack.user_id == user.id, SupplementStack.stopped_at.is_(None))
        .order_by(SupplementStack.created_at.desc())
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
            default_daily=True,
        )
        stack_rows.append((row, supply))
        if supply.get("status") in {"out", "low", "soon"}:
            supply_rows.append((row, supply))
    supply_rows.sort(key=lambda pair: (_supply_priority(pair[1]), pair[1].get("remaining_days") if pair[1].get("remaining_days") is not None else 9999))
    stack_rows.sort(key=lambda pair: (_supply_priority(pair[1]), pair[1].get("remaining_days") if pair[1].get("remaining_days") is not None else 9999))
    logger.shopping("next purchases scan locale=%s low_supply=%d limit=%d", locale_key, len(supply_rows), limit)

    recommendations = []
    fetch_provider = allow_fetch or refresh
    fetch_budget = max(0, min(
        fetch_limit if fetch_limit is not None else settings.IHERB_STACK_BACKGROUND_FETCH_LIMIT,
        25,
    )) if fetch_provider else 0
    target_rows = stack_rows
    target_limit = max(1, min(limit, 25))
    target_slice = target_rows[:target_limit]
    for index, (row, supply) in enumerate(target_slice, start=1):
        criteria = ProductCriteria(
            supplement_name=row.supplement_name,
            canonical_name=row.canonical_name or row.supplement_name,
            canonical_key=row.canonical_key or normalise_name(row.canonical_name or row.supplement_name),
            requested_form=row.form,
            target_dose_mg=float(row.dose_mg) if row.dose_mg is not None else None,
            ranking_mode=ranking_mode,
            locale=locale_key,
        )
        best = await find_best_value_product(
            db,
            criteria,
            refresh=False,
            allow_fetch=False,
            limit=5,
        )
        should_fetch = fetch_provider and fetch_budget > 0 and (refresh or not best.get("top_candidate"))
        if progress_callback and should_fetch:
            await progress_callback({
                "event": "stack_item",
                "supplement_name": row.supplement_name,
                "index": index,
                "total": len(target_slice),
                "supply_status": supply.get("status"),
            })
        if should_fetch:
            best = await find_best_value_product(
                db,
                criteria,
                refresh=refresh,
                allow_fetch=True,
                limit=5,
                progress_callback=progress_callback,
            )
            fetch_budget -= 1
        best["stack_item"] = _stack_item_purchase_dict(row, supply)
        recommendations.append(best)

    saved = await list_saved_recommendations(db, str(user.id), locale=locale_key)
    return {
        "mode": "next_purchases",
        "provider": IHERB_PROVIDER,
        "locale": locale_key,
        "ranking_mode": _normalise_ranking_mode(ranking_mode),
        "low_supply_count": len(supply_rows),
        "stack_items": [_stack_item_purchase_dict(row, supply) for row, supply in stack_rows],
        "recommendations": recommendations,
        "saved_recommendations": saved["recommendations"],
        "message": "No active supplements in the stack." if not stack_rows else "No low or soon-running supplements with enough supply data." if not supply_rows else None,
    }


async def save_recommendation(
    db: AsyncSession,
    *,
    user_id: str,
    provider_product_id: str,
    locale: str,
    supplement_name: str,
    canonical_name: str | None = None,
    canonical_key: str | None = None,
    requested_form: str | None = None,
    reason: str | None = None,
    ranking_snapshot: dict[str, Any] | None = None,
    source: str = "chat",
) -> dict[str, Any]:
    locale_key = _normalise_locale(locale)
    product = await _product_by_provider_id(db, IHERB_PROVIDER, provider_product_id, locale_key)
    if not product:
        raise ValueError("Product must exist in the procurement cache before it can be saved")
    key = canonical_key or normalise_name(canonical_name or supplement_name)
    result = await db.execute(
        select(ProcurementRecommendation).where(
            ProcurementRecommendation.user_id == user_id,
            ProcurementRecommendation.product_id == product.id,
            ProcurementRecommendation.canonical_key == key,
            ProcurementRecommendation.status == "active",
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        row = ProcurementRecommendation(
            user_id=user_id,
            product_id=product.id,
            status="active",
            source=source,
            supplement_name=supplement_name,
            canonical_name=canonical_name,
            canonical_key=key,
            requested_form=requested_form,
            locale=locale_key,
        )
        db.add(row)
    row.reason = reason
    row.ranking_snapshot = ranking_snapshot
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    logger.shopping(
        "saved recommendation supplement=%r product=%s locale=%s source=%s",
        supplement_name,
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
        query = query.where(ProcurementRecommendation.locale == _normalise_locale(locale))
    result = await db.execute(query)
    rows = result.all()
    return {
        "mode": "saved_recommendations",
        "locale": _normalise_locale(locale) if locale else None,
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
    logger.shopping("removed recommendation id=%s user=%s", recommendation_id, user_id)
    return {"id": recommendation_id, "status": row.status}


async def _cached_product_search(
    db: AsyncSession,
    provider: str,
    locale: str,
    query: str,
    criteria: ProductCriteria,
    *,
    include_raw: bool = False,
) -> dict[str, Any]:
    cache = await _get_search_cache(db, provider, locale, _query_key(query))
    products = await _products_by_ids(db, cache.product_ids or []) if cache and cache.product_ids else []
    cache_state = "hit" if cache and cache.expires_at > datetime.now(timezone.utc) else "stale" if cache else "miss"
    status = "ok" if products else "not_cached"
    logger.shopping(
        "cached product ranking query=%r locale=%s status=%s cache=%s products=%d",
        query,
        locale,
        status,
        cache_state,
        len(products),
    )
    return {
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
    settings = get_settings()
    if not allow_fetch or settings.IHERB_DETAIL_HYDRATE_LIMIT <= 0 or not ranked_candidates:
        return None
    by_id = {str(product.get("provider_product_id")): product for product in products if product.get("provider_product_id")}
    hydrated: dict[str, dict[str, Any]] = {}
    attempted = 0
    for candidate in ranked_candidates:
        if attempted >= settings.IHERB_DETAIL_HYDRATE_LIMIT:
            break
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
            status = _provider_error_status(e)
            logger.shopping("iHerb detail hydrate failed product=%s locale=%s status=%s error=%s", product_id, locale, status, e)
            if status == "blocked":
                break
        else:
            hydrated_product = detail.get("product")
            if hydrated_product:
                hydrated[product_id] = hydrated_product
                logger.shopping("iHerb detail hydrated product=%s locale=%s", product_id, locale)
    if not hydrated:
        return None
    return [hydrated.get(str(product.get("provider_product_id")), by_id.get(str(product.get("provider_product_id")), product)) for product in products]


def _rank_products(products: list[dict[str, Any]], criteria: ProductCriteria) -> list[dict[str, Any]]:
    mode = _normalise_ranking_mode(criteria.ranking_mode)
    candidates = []
    price_key = "price_per_gram"
    for product in products:
        candidate = _base_candidate(product, criteria)
        candidates.append(candidate)
    if mode == "lowest_price":
        price_key = "price_amount"
    elif not any(candidate["value"].get(price_key) is not None for candidate in candidates):
        price_key = "price_per_serving"
    value_weight = _ranking_value_weight(mode)
    prices = [candidate["value"].get(price_key) for candidate in candidates if candidate["value"].get(price_key) is not None]
    if prices:
        low = min(prices)
        high = max(prices)
        for candidate in candidates:
            price = candidate["value"].get(price_key)
            if price is None:
                candidate["score"] -= 8
                candidate["warnings"].append("No comparable price/amount value could be parsed.")
            elif high == low:
                candidate["score"] += round(value_weight * 0.55, 2)
                candidate["reasons"].insert(0, "Tied for best parsed value in this catalog slice.")
            else:
                value_score = value_weight * ((high - price) / (high - low))
                candidate["score"] += value_score
                if price == low:
                    label = "sticker price" if price_key == "price_amount" else "gram" if price_key == "price_per_gram" else "serving"
                    candidate["reasons"].insert(0, f"Lowest parsed price per {label} in this catalog slice.")
    for candidate in candidates:
        _apply_ranking_mode_bonus(candidate, mode)
    for candidate in candidates:
        candidate["score"] = round(candidate["score"], 2)
        candidate["reason"] = _candidate_reason(candidate)
    candidates.sort(key=lambda item: item["score"], reverse=True)
    for index, candidate in enumerate(candidates, start=1):
        candidate["rank"] = index
    return candidates


def _base_candidate(product: dict[str, Any], criteria: ProductCriteria) -> dict[str, Any]:
    text = _product_text(product)
    score = 0.0
    reasons: list[str] = []
    warnings: list[str] = []
    canonical_key = normalise_name(criteria.canonical_key or criteria.canonical_name or criteria.supplement_name)
    canonical_tokens = [t for t in canonical_key.split() if len(t) > 1]
    token_hits = [t for t in canonical_tokens if t in text]
    if canonical_key and canonical_key in text:
        score += 44
        reasons.append(f"Title/label text matches {criteria.canonical_name or criteria.supplement_name}.")
    elif canonical_tokens and len(token_hits) / len(canonical_tokens) >= 0.5:
        score += 26 * (len(token_hits) / len(canonical_tokens))
        reasons.append("Most supplement name tokens are present in the product text.")
    else:
        score -= 46
        warnings.append("Weak supplement name match.")
    trap_penalty, trap_warning = _compound_trap_penalty(text, canonical_key)
    if trap_penalty:
        score -= trap_penalty
        warnings.append(trap_warning)

    requested_form_key = _normalise_form(criteria.requested_form)
    product_form_keys = _product_form_keys(product)
    requested_form_is_delivery = _is_delivery_form(criteria.requested_form)
    if requested_form_key and not requested_form_is_delivery:
        if requested_form_key in product_form_keys or requested_form_key in text.replace(" ", ""):
            score += 26
            reasons.append(f"Matches requested form: {criteria.requested_form}.")
        elif _wrong_form_conflict(requested_form_key, product_form_keys):
            score -= 48
            warnings.append(f"Conflicts with requested form: {criteria.requested_form}.")
        else:
            score -= 16
            warnings.append(f"Requested form not confirmed: {criteria.requested_form}.")

    target = criteria.target_dose_mg
    dose = product.get("dose_amount_mg")
    if target and dose:
        ratio = min(dose, target) / max(dose, target)
        score += 18 * ratio
        if ratio >= 0.8:
            reasons.append("Dose is close to the target dose.")
        elif ratio < 0.35:
            warnings.append("Parsed dose is far from the target dose.")
    elif target:
        warnings.append("No parseable dose for target-dose comparison.")

    availability = (product.get("availability") or "").lower()
    if any(word in availability for word in _BAD_STOCK_WORDS):
        score -= 70
        warnings.append("Product appears unavailable.")
    elif any(word in availability for word in _GOOD_STOCK_WORDS):
        score += 8
        reasons.append("Product appears available.")

    rating = product.get("rating")
    review_count = product.get("review_count")
    review_score = _bayesian_review_score(rating, review_count)
    review_confidence = _review_confidence(review_count)
    if review_score is not None:
        score += max(0.0, min(1.0, (review_score - 3.8) / 1.0)) * 14
        score += review_confidence * 8
        if review_score >= 4.45 and review_confidence >= 0.45:
            reasons.append("Strong review signal after confidence adjustment.")
    else:
        warnings.append("No parseable review score.")

    if _looks_like_bundle_or_complex(text, requested_form_key or canonical_key):
        score -= 6
        warnings.append("Looks like a blend, complex, or bundle; inspect the label before buying.")

    serving_count = product.get("serving_count")
    price = product.get("price_amount")
    price_per_serving = round(float(price) / serving_count, 4) if price is not None and serving_count else None
    dose_amount = product.get("dose_amount_mg")
    estimated_total_mg = _estimated_total_mg(product)
    price_per_mg = round(float(price) / estimated_total_mg, 8) if price is not None and estimated_total_mg else None
    price_per_gram = round(price_per_mg * 1000, 4) if price_per_mg is not None else None
    if estimated_total_mg:
        reasons.append("Total active amount could be estimated from the listing.")
    else:
        warnings.append("Total active amount could not be estimated from the listing.")

    return {
        "rank": None,
        "score": score,
        "product": product,
        "match": {
            "canonical_name": criteria.canonical_name,
            "canonical_key": criteria.canonical_key,
            "requested_form": criteria.requested_form,
            "requested_form_confirmed": bool(requested_form_key and not requested_form_is_delivery and (requested_form_key in product_form_keys or requested_form_key in text.replace(" ", ""))),
            "requested_form_is_delivery": requested_form_is_delivery,
            "product_forms": product.get("forms") or [],
            "product_form": product.get("product_form"),
            "target_dose_mg": criteria.target_dose_mg,
            "parsed_dose_mg": dose_amount,
        },
        "value": {
            "price_amount": price,
            "currency": product.get("currency"),
            "servings": serving_count,
            "serving_unit": product.get("serving_unit"),
            "price_per_serving": price_per_serving,
            "price_per_mg": price_per_mg,
            "price_per_gram": price_per_gram,
            "estimated_total_mg": estimated_total_mg,
            "review_score": review_score,
            "review_confidence": review_confidence,
        },
        "reasons": reasons,
        "warnings": warnings,
    }


def _criteria_to_dict(criteria: ProductCriteria) -> dict[str, Any]:
    return {
        "supplement_name": criteria.supplement_name,
        "canonical_name": criteria.canonical_name,
        "canonical_key": criteria.canonical_key,
        "requested_form": criteria.requested_form,
        "target_dose_mg": criteria.target_dose_mg,
        "ranking_mode": _normalise_ranking_mode(criteria.ranking_mode),
        "locale": criteria.locale,
    }


def _stack_item_purchase_dict(row: SupplementStack, supply: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "supplement_name": row.supplement_name,
        "canonical_name": row.canonical_name,
        "canonical_key": row.canonical_key,
        "form": row.form,
        "dose_mg": float(row.dose_mg) if row.dose_mg is not None else None,
        "quantity": row.quantity,
        "frequency": row.frequency,
        "supply": supply,
    }


async def _get_search_cache(db: AsyncSession, provider: str, locale: str, query_key: str) -> ProcurementSearchCache | None:
    result = await db.execute(
        select(ProcurementSearchCache).where(
            ProcurementSearchCache.provider == provider,
            ProcurementSearchCache.locale == locale,
            ProcurementSearchCache.query_key == query_key,
        )
    )
    return result.scalar_one_or_none()


async def _upsert_search_cache(
    db: AsyncSession,
    provider: str,
    locale: str,
    query: str,
    status: str,
    product_ids: list[str],
    *,
    raw_data: dict[str, Any] | None,
    error: str | None,
    ttl_hours: int | None = None,
) -> ProcurementSearchCache:
    now = datetime.now(timezone.utc)
    ttl = ttl_hours if ttl_hours is not None else get_settings().IHERB_SEARCH_CACHE_TTL_HOURS
    query_key = _query_key(query)
    row = await _get_search_cache(db, provider, locale, query_key)
    if not row:
        row = ProcurementSearchCache(
            provider=provider,
            locale=locale,
            query=query,
            query_key=query_key,
            status=status,
            expires_at=now + timedelta(hours=ttl),
        )
        db.add(row)
    row.query = query
    row.status = status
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
    row = existing or await _product_by_provider_id(db, provider, product_id, locale)
    now = datetime.now(timezone.utc)
    if not row:
        row = ProcurementProduct(
            provider=provider,
            provider_product_id=product_id,
            locale=locale,
            title=data.get("title") or product_id,
        )
        db.add(row)
    for field in (
        "title", "brand", "canonical_url", "image_url", "currency", "serving_unit",
        "dose_unit", "product_form", "availability",
    ):
        value = data.get(field)
        if value not in (None, ""):
            setattr(row, field, value)
    row.price_amount = _as_decimal(data.get("price_amount")) if data.get("price_amount") is not None else row.price_amount
    row.serving_count = _coerce_int(data.get("serving_count")) or row.serving_count
    row.dose_amount_mg = _as_decimal(data.get("dose_amount_mg")) if data.get("dose_amount_mg") is not None else row.dose_amount_mg
    row.rating = _coerce_float(data.get("rating")) if data.get("rating") is not None else row.rating
    row.review_count = _coerce_int(data.get("review_count")) if data.get("review_count") is not None else row.review_count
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
        row.search_queries = sorted(set([*existing_queries, query]))
    row.scraped_at = now
    row.updated_at = now
    if flush:
        await db.flush()
    return row


async def _product_by_provider_id(db: AsyncSession, provider: str, product_id: str, locale: str) -> ProcurementProduct | None:
    result = await db.execute(
        select(ProcurementProduct).where(
            ProcurementProduct.provider == provider,
            ProcurementProduct.provider_product_id == product_id,
            ProcurementProduct.locale == locale,
        )
    )
    return result.scalar_one_or_none()


async def _products_by_provider_ids(
    db: AsyncSession,
    provider: str,
    locale: str,
    product_ids: list[str],
) -> dict[str, ProcurementProduct]:
    clean_ids = sorted({str(product_id) for product_id in product_ids if product_id})
    if not clean_ids:
        return {}
    result = await db.execute(
        select(ProcurementProduct).where(
            ProcurementProduct.provider == provider,
            ProcurementProduct.locale == locale,
            ProcurementProduct.provider_product_id.in_(clean_ids),
        )
    )
    rows = result.scalars().all()
    return {row.provider_product_id: row for row in rows}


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
    data["facts"] = _product_facts(data)
    if include_raw:
        data["raw_data"] = row.raw_data
        data["detail_data"] = row.detail_data
    return data


def _product_facts(product: dict[str, Any]) -> dict[str, Any]:
    return {
        "price": {
            "amount": product.get("price_amount"),
            "currency": product.get("currency"),
        },
        "serving": {
            "count": product.get("serving_count"),
            "unit": product.get("serving_unit"),
        },
        "dose": {
            "amount_mg": product.get("dose_amount_mg"),
            "unit": product.get("dose_unit"),
        },
        "delivery": product.get("product_form"),
        "forms": product.get("forms") or [],
        "ingredients": product.get("ingredients") or [],
        "availability": product.get("availability"),
        "rating": product.get("rating"),
        "review_count": product.get("review_count"),
    }


def _recommendation_to_dict(row: ProcurementRecommendation, product: ProcurementProduct) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "status": row.status,
        "source": row.source,
        "supplement_name": row.supplement_name,
        "canonical_name": row.canonical_name,
        "canonical_key": row.canonical_key,
        "requested_form": row.requested_form,
        "locale": row.locale,
        "reason": row.reason,
        "ranking_snapshot": _ranking_snapshot_to_public(row.ranking_snapshot),
        "product": _product_to_dict(product),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _candidate_to_public(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "rank": candidate.get("rank"),
        "score": candidate.get("score"),
        "product": _product_dict_to_public(candidate.get("product") or {}),
        "match": candidate.get("match") or {},
        "value": candidate.get("value") or {},
        "reasons": candidate.get("reasons") or [],
        "warnings": candidate.get("warnings") or [],
        "reason": candidate.get("reason"),
    }


def _product_dict_to_public(product: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in product.items()
        if key not in {"raw_data", "detail_data"}
    }


def _ranking_snapshot_to_public(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(snapshot, dict):
        return snapshot
    if "product" not in snapshot:
        return snapshot
    return _candidate_to_public(snapshot)


def _normalise_locale(locale: str | None) -> str:
    raw = (locale or "US").strip()
    if not raw:
        return "US"
    if "-" in raw:
        raw = raw.split("-")[-1]
    raw = raw.upper()
    return raw if len(raw) == 2 else "US"


def _iherb_base(locale: str) -> str:
    return _IHERB_HOSTS.get(_normalise_locale(locale), _IHERB_HOSTS["US"])


def _iherb_search_url(query: str, locale: str, page: int = 1) -> str:
    url = f"{_iherb_base(locale)}/search?kw={quote_plus(query)}"
    return url if page <= 1 else f"{url}&p={page}"


def _locale_currency(locale: str) -> str:
    return _LOCALE_CURRENCY.get(_normalise_locale(locale), "USD")


def _accept_language(locale: str) -> str:
    country = _normalise_locale(locale)
    return f"en-{country},en;q=0.9"


def _query_key(query: str) -> str:
    return hashlib.md5(normalise_name(query).encode()).hexdigest()


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _extract_product_id(href: str) -> str | None:
    match = re.search(r"/pr/(?:[^/?#]+/)?(\d+)(?:[/?#]|$)", href)
    return match.group(1) if match else None


def _nearest_product_card(anchor) -> Any:
    node = anchor
    for _ in range(7):
        node = node.parent
        if node is None:
            return anchor.parent
        classes = " ".join(node.get("class") or []).lower()
        if "product" in classes or "cell" in classes or "list" in classes:
            return node
    return anchor.parent


def _first_text(node: Any, selectors: tuple[str, ...]) -> str | None:
    if node is None:
        return None
    for selector in selectors:
        found = node.select_one(selector)
        if found:
            text = _clean_text(found.get("content") or found.get("title") or found.get_text(" ", strip=True))
            if text:
                return text
    return None


def _rating_text(node: Any) -> str | None:
    if node is None:
        return None
    for selector in ("a[title*='/5']", "a[title*='Review']", "[title*='/5']", "[aria-label*='/5']"):
        found = node.select_one(selector)
        if not found:
            continue
        text = _clean_text(found.get("title") or found.get("aria-label") or found.get_text(" ", strip=True))
        if text:
            return text
    return None


def _image_url(node: Any, locale: str | None = None) -> str | None:
    if node is None:
        return None
    img = node.select_one("img")
    if not img:
        return None
    for attr in ("src", "data-src", "data-original", "data-image-src", "data-lazy-src"):
        value = _normalise_asset_url(img.get(attr), locale)
        if value:
            return value
    for attr in ("srcset", "data-srcset", "data-lazy-srcset"):
        value = _best_srcset_url(img.get(attr), locale)
        if value:
            return value
    return None


def _meta_image(soup: BeautifulSoup, locale: str | None = None) -> str | None:
    for selector in ("meta[property='og:image']", "meta[name='twitter:image']", "link[rel='image_src']"):
        node = soup.select_one(selector)
        if not node:
            continue
        value = _normalise_asset_url(node.get("content") or node.get("href"), locale)
        if value:
            return value
    return None


def _best_srcset_url(srcset: str | None, locale: str | None = None) -> str | None:
    if not srcset:
        return None
    candidates = []
    for part in str(srcset).split(","):
        bits = part.strip().split()
        if bits:
            candidates.append(bits[0])
    for candidate in reversed(candidates):
        value = _normalise_asset_url(candidate, locale)
        if value:
            return value
    return None


def _normalise_asset_url(value: Any, locale: str | None = None) -> str | None:
    text = str(value or "").strip()
    if not text or text.startswith("data:"):
        return None
    if text.startswith("//"):
        return f"https:{text}"
    return urljoin(_iherb_base(locale or "US"), text)


def _parse_price(text: str, locale: str) -> tuple[float | None, str | None]:
    clean = _clean_text(text)
    match = re.search("(NZ\\$|AU\\$|US\\$|CA\\$|\\$|\\u00a3|\\u20ac)\\s*([\\d,]+(?:\\.\\d{1,2})?)", clean)
    if not match:
        match = re.search(r"\b([A-Z]{3})\s*([\d,]+(?:\.\d{1,2})?)", clean)
        if match:
            return _coerce_float(match.group(2).replace(",", "")), match.group(1)
        return None, None
    symbol = match.group(1)
    currency = _CURRENCY_SYMBOLS.get(symbol) or _locale_currency(locale)
    if symbol == "$":
        currency = _locale_currency(locale)
    return _coerce_float(match.group(2).replace(",", "")), currency


def _parse_rating(text: str) -> float | None:
    clean = text.lower()
    match = re.search(r"([0-5](?:\.\d+)?)\s*(?:out of 5|/5|stars?)", clean)
    if match:
        return _coerce_float(match.group(1))
    return None


def _parse_review_count(text: str) -> int | None:
    clean = text.lower()
    match = re.search(r"([\d,]+)\s*(?:reviews?|ratings?)", clean)
    return _coerce_int(match.group(1).replace(",", "")) if match else None


def _parse_availability(text: str) -> str | None:
    clean = text.lower()
    for word in _BAD_STOCK_WORDS:
        if word in clean:
            return word
    for word in _GOOD_STOCK_WORDS:
        if word in clean:
            return word
    return None


def _availability_from_offer(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).split("/")[-1].replace("_", " ").lower()
    return text or None


def _product_from_text(
    *,
    provider_product_id: str,
    locale: str,
    title: str,
    brand: str | None,
    canonical_url: str | None,
    image_url: str | None,
    price_amount: float | None,
    currency: str | None,
    rating: float | None,
    review_count: int | None,
    availability: str | None,
    raw_data: dict[str, Any],
) -> dict[str, Any]:
    text = " ".join([title or "", brand or "", raw_data.get("text") or ""])
    serving_count, serving_unit = _parse_servings(text)
    dose_amount_mg, dose_unit = _parse_dose(text)
    return {
        "provider_product_id": provider_product_id,
        "locale": locale,
        "title": title,
        "brand": brand,
        "canonical_url": canonical_url,
        "image_url": image_url,
        "price_amount": price_amount,
        "currency": currency,
        "serving_count": serving_count,
        "serving_unit": serving_unit,
        "dose_amount_mg": dose_amount_mg,
        "dose_unit": dose_unit,
        "product_form": _parse_product_form(text),
        "forms": _extract_forms(text),
        "ingredients": _extract_ingredient_hints(text),
        "availability": availability,
        "rating": rating,
        "review_count": review_count,
        "raw_data": raw_data,
    }


def _parse_servings(text: str) -> tuple[int | None, str | None]:
    patterns = (
        r"\b(\d{1,4})\s*(?:veg(?:gie|etable|etarian)?\s*)?(capsules?|caps|softgels?|tablets?|servings?|gummies|vcaps?|vegcaps?)\b",
        r"\b(\d{1,4})\s*(count|ct)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text.lower())
        if match:
            unit = match.group(2) if len(match.groups()) >= 2 and match.group(2) else match.group(1)
            return _coerce_int(match.group(1)), unit
    return None, None


def _parse_dose(text: str) -> tuple[float | None, str | None]:
    match = re.search("\\b(\\d[\\d,]*(?:\\.\\d+)?)\\s*(mcg|\\u00b5g|ug|mg|g|iu)\\b", text.lower())
    if not match:
        return None, None
    amount = _coerce_float(match.group(1).replace(",", ""))
    unit = match.group(2)
    if amount is None:
        return None, unit
    if unit in {"mcg", "\u00b5g", "ug"}:
        return round(amount / 1000, 6), "mcg"
    if unit == "g":
        return amount * 1000, "g"
    if unit == "iu":
        return None, "IU"
    return amount, "mg"


def _parse_product_form(text: str) -> str | None:
    clean = text.lower()
    for label, patterns in _PRODUCT_FORMS.items():
        if any(re.search(rf"\b{re.escape(pattern)}\b", clean) for pattern in patterns):
            return label
    return None


def _extract_forms(text: str) -> list[str]:
    clean = text.lower()
    compact = normalise_name(text).replace(" ", "")
    forms = []
    for label, patterns in _FORM_PATTERNS.items():
        for pattern in patterns:
            pattern_key = normalise_name(pattern).replace(" ", "")
            if pattern.lower() in clean or (pattern_key and pattern_key in compact):
                forms.append(label)
                break
    return sorted(set(forms))


def _extract_ingredient_hints(text: str) -> list[str]:
    forms = _extract_forms(text)
    return forms[:]


def _normalise_form(value: str | None) -> str:
    return normalise_name(value or "").replace(" ", "")


def _product_form_keys(product: dict[str, Any]) -> set[str]:
    values = [*(product.get("forms") or []), product.get("product_form")]
    return {_normalise_form(value) for value in values if value}


def _is_delivery_form(value: str | None) -> bool:
    key = _normalise_form(value)
    if not key:
        return False
    delivery_keys = {_normalise_form(label) for label in _PRODUCT_FORMS}
    for patterns in _PRODUCT_FORMS.values():
        delivery_keys.update(_normalise_form(pattern) for pattern in patterns)
    return key in delivery_keys


def _compound_trap_penalty(text: str, canonical_key: str) -> tuple[int, str]:
    if canonical_key == "glycine" and "glycinate" in text:
        return 34, "Looks like a glycinate compound rather than standalone glycine."
    if canonical_key in {"vitamin c", "ascorbic acid"} and "complex" in text and "ascorbic" not in text and "vitamin c" not in text:
        return 18, "Looks like a broad complex rather than a clear vitamin C listing."
    return 0, ""


def _bayesian_review_score(rating: Any, review_count: Any) -> float | None:
    rating_value = _coerce_float(rating)
    if rating_value is None:
        return None
    count = max(0, _coerce_int(review_count) or 0)
    score = ((rating_value * count) + (_REVIEW_PRIOR_RATING * _REVIEW_PRIOR_COUNT)) / (count + _REVIEW_PRIOR_COUNT)
    return round(score, 3)


def _review_confidence(review_count: Any) -> float:
    count = max(0, _coerce_int(review_count) or 0)
    if count <= 0:
        return 0.0
    return round(min(1.0, math.log10(count + 1) / 4.0), 3)


def _normalise_ranking_mode(value: str | None) -> str:
    mode = normalise_name(value or "overall").replace(" ", "_")
    return mode if mode in _RANKING_MODES else "overall"


def _ranking_value_weight(mode: str) -> float:
    return {
        "overall": 42.0,
        "best_value": 72.0,
        "best_reviewed": 18.0,
        "lowest_price": 54.0,
        "relevance": 16.0,
    }.get(mode, 42.0)


def _apply_ranking_mode_bonus(candidate: dict[str, Any], mode: str):
    value = candidate.get("value") or {}
    match = candidate.get("match") or {}
    if mode == "best_reviewed":
        review_score = _coerce_float(value.get("review_score"))
        confidence = _coerce_float(value.get("review_confidence")) or 0
        if review_score is not None:
            candidate["score"] += max(0.0, review_score - 3.5) * 24 + confidence * 18
            candidate["reasons"].insert(0, "Prioritised by review quality and review count confidence.")
    elif mode == "best_value":
        if value.get("price_per_gram") is not None:
            candidate["reasons"].insert(0, "Prioritised by parsed price per gram of active amount.")
    elif mode == "lowest_price":
        if value.get("price_amount") is not None:
            candidate["reasons"].insert(0, "Prioritised by lowest listed price.")
    elif mode == "relevance":
        if match.get("canonical_name"):
            candidate["score"] += 18
            candidate["reasons"].insert(0, "Prioritised by supplement label relevance.")


def _estimated_total_mg(product: dict[str, Any]) -> float | None:
    serving_count = _coerce_int(product.get("serving_count"))
    dose_amount = _coerce_float(product.get("dose_amount_mg"))
    if serving_count and dose_amount:
        return round(serving_count * dose_amount, 4)
    if product.get("product_form") == "powder" and dose_amount:
        return round(dose_amount, 4)
    return None


def _wrong_form_conflict(requested_form_key: str, product_form_keys: set[str]) -> bool:
    conflicts = {
        "mk7": {"mk4"},
        "mk4": {"mk7"},
        "glycinate": {"oxide"},
        "bisglycinate": {"oxide"},
        "methylcobalamin": {"cyanocobalamin"},
        "cyanocobalamin": {"methylcobalamin"},
    }
    return bool(conflicts.get(requested_form_key, set()) & product_form_keys)


def _looks_like_bundle_or_complex(text: str, requested_form_key: str) -> bool:
    if not requested_form_key:
        return False
    return any(word in text for word in (" complex", " blend", " bundle", " multi ", " with "))


def _product_text(product: dict[str, Any]) -> str:
    bits = [
        product.get("title"),
        product.get("brand"),
        product.get("product_form"),
        " ".join(product.get("forms") or []),
        " ".join(product.get("ingredients") or []),
        product.get("availability"),
    ]
    raw = product.get("raw_data") or {}
    if isinstance(raw, dict):
        bits.append(raw.get("text"))
    return normalise_name(" ".join(str(bit or "") for bit in bits))


def _build_search_query(criteria: ProductCriteria) -> str:
    parts = [criteria.canonical_name or criteria.supplement_name]
    if criteria.requested_form and not _is_delivery_form(criteria.requested_form):
        parts.append(criteria.requested_form)
    return " ".join(part for part in parts if part)


def _supply_priority(supply: dict[str, Any]) -> int:
    return {"out": 0, "low": 1, "soon": 2}.get(supply.get("status"), 9)


def _candidate_reason(candidate: dict[str, Any]) -> str:
    reasons = candidate.get("reasons") or []
    warnings = candidate.get("warnings") or []
    if reasons:
        return " ".join(reasons[:2])
    if warnings:
        return warnings[0]
    return "Ranked from parsed price, serving, stock, rating, and label match data."


def _recommendation_message(top: dict[str, Any] | None, search: dict[str, Any]) -> str:
    if top:
        return "Top candidate ranked from cached provider data."
    if search.get("error"):
        return f"No candidates because provider search returned {search.get('status')}: {search.get('error')}"
    if search.get("status") == "not_cached":
        return "No cached provider products matched this supplement yet."
    return "No provider candidates found for this query."


def _provider_error_status(error: Exception) -> str:
    if isinstance(error, ScraperBlockedError):
        return "blocked"
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {401, 403, 407, 408, 409, 425, 429, 451, 503}:
        return "blocked"
    text = str(error).lower()
    if any(token in text for token in ("challenge", "blocked", "forbidden", "too many requests", "captcha", "cloudflare")):
        return "blocked"
    return "error"


def _json_ld_product(soup: BeautifulSoup) -> dict[str, Any] | None:
    for script in soup.select("script[type='application/ld+json']"):
        text = script.string or script.get_text()
        if not text:
            continue
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        for obj in _flatten_json_ld(data):
            if isinstance(obj, dict) and _json_type_is(obj, "Product"):
                return obj
    return None


def _flatten_json_ld(data: Any) -> list[Any]:
    if isinstance(data, list):
        out = []
        for item in data:
            out.extend(_flatten_json_ld(item))
        return out
    if isinstance(data, dict):
        graph = data.get("@graph")
        return [data, *_flatten_json_ld(graph)] if graph else [data]
    return []


def _json_type_is(data: dict[str, Any], name: str) -> bool:
    raw = data.get("@type")
    if isinstance(raw, list):
        return name in raw
    return raw == name


def _json_value(data: dict[str, Any] | None, key: str) -> Any:
    return data.get(key) if isinstance(data, dict) else None


def _canonical_url(soup: BeautifulSoup) -> str | None:
    link = soup.select_one("link[rel='canonical']")
    return link.get("href") if link else None


def _section_after_heading(text: str, heading: str, limit: int) -> str | None:
    idx = text.lower().find(heading.lower())
    if idx < 0:
        return None
    return text[idx:idx + limit]


def _coerce_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _coerce_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None


def _as_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
