import asyncio
import re
from typing import Any
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from core.config import get_settings
from core.locale import normalise_country
from core.scraper_transport import ScraperTransport
from services import logger
from services.health_utils import clean_text
from services.procurement.common import ProgressCallback, coerce_float, coerce_int
from services.procurement.parsing import (
    availability_from_offer,
    canonical_url,
    first_text,
    image_url,
    json_ld_aggregate,
    json_ld_barcode,
    json_ld_brand,
    json_ld_image,
    json_ld_offer,
    json_ld_product,
    json_value,
    meta_image,
    nearest_product_card,
    parse_availability,
    parse_price,
    parse_rating,
    parse_review_count,
    product_from_text,
    rating_text,
    section_after_heading,
)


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


class IHerbProvider:
    provider_name = IHERB_PROVIDER
    blocked_markers = ("challenge-error-text", "__cf_chl", "enable javascript and cookies")

    def __init__(self):
        self.settings = get_settings()
        self.transport = ScraperTransport(self.provider_name, timeout=self.settings.IHERB_HTTP_TIMEOUT)
        self.search_cache_ttl_hours = self.settings.IHERB_SEARCH_CACHE_TTL_HOURS
        self.detail_cache_ttl_hours = self.settings.IHERB_DETAIL_CACHE_TTL_HOURS

    def base_url(self, locale: str) -> str:
        return _iherb_base(locale)

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        return iherb_search_url(query, locale, page)

    def detail_url(self, product_id: str, locale: str) -> str:
        return f"{_iherb_base(locale)}/pr/{quote_plus(product_id)}"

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
        html = await self._fetch(iherb_search_url(query, locale, page), locale)
        return await asyncio.to_thread(self._parse_search, html, query, locale, page)

    async def get_product_detail(self, product_id: str, locale: str) -> dict[str, Any]:
        html = await self._fetch(self.detail_url(product_id, locale), locale)
        return await asyncio.to_thread(self._parse_detail, html, product_id, locale)

    async def _fetch(self, url: str, locale: str) -> str:
        response = await self.transport.fetch_text(
            url,
            locale=locale,
            blocked_markers=self.blocked_markers,
            mode=self.settings.IHERB_SCRAPER_MODE,
        )
        logger.shopping("iHerb fetch OK url=%s mode=%s status=%s profile=%s attempt=%d ms=%d", url, response.mode, response.status_code, response.profile, response.attempt, response.elapsed_ms)
        return response.text

    def _parse_search(self, html: str, query: str, locale: str, page: int = 1) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        base = _iherb_base(locale)
        found: dict[str, dict[str, Any]] = {}
        for source_position, anchor in enumerate(soup.select("a[href*='/pr/']"), start=1):
            href = anchor.get("href") or ""
            provider_product_id = _extract_product_id(href)
            if not provider_product_id or provider_product_id in found:
                continue
            card = nearest_product_card(anchor)
            title = clean_text(anchor.get("title") or anchor.get("aria-label") or anchor.get_text(" ", strip=True))
            if len(title) < 8 and card is not None:
                title = first_text(card, (".product-title", "[class*='product-title']", "[data-test*='product-title']")) or title
            if len(title) < 8:
                continue
            card_text = card.get_text(" ", strip=True) if card is not None else anchor.get_text(" ", strip=True)
            price_text = first_text(card, ("[class*='price']", "[data-test*='price']", ".price")) if card is not None else ""
            price_amount, currency = parse_price(price_text or card_text, _locale_currency(locale))
            rating_label = rating_text(card) if card is not None else ""
            rating = parse_rating(rating_label or card_text)
            review_count = parse_review_count(rating_label or card_text)
            absolute_url = urljoin(base, href)
            product = product_from_text(
                provider_product_id=provider_product_id,
                locale=locale,
                title=title,
                brand=first_text(card, ("[class*='brand']", "[data-test*='brand']")) if card is not None else None,
                canonical_url=absolute_url,
                image_url=image_url(card, base),
                price_amount=price_amount,
                currency=currency,
                rating=rating,
                review_count=review_count,
                availability=parse_availability(card_text),
                raw_data={
                    "source": "search",
                    "query": query,
                    "page": page,
                    "source_position": source_position,
                    "url": iherb_search_url(query, locale, page),
                    "rating_text": rating_label,
                    "text": card_text[:2000],
                },
            )
            found[provider_product_id] = product
        return list(found.values())

    def _parse_detail(self, html: str, product_id: str, locale: str) -> dict[str, Any]:
        soup = BeautifulSoup(html, "html.parser")
        base = _iherb_base(locale)
        product = json_ld_product(soup)
        title = clean_text(
            json_value(product, "name")
            or first_text(soup, ("h1", "[data-test*='product-title']", ".product-title"))
        )
        body_text = soup.get_text(" ", strip=True)
        offers = json_ld_offer(product)
        aggregate = json_ld_aggregate(product)
        price_amount = coerce_float(json_value(offers, "price"))
        currency = json_value(offers, "priceCurrency") or _locale_currency(locale)
        rating = coerce_float(json_value(aggregate, "ratingValue")) or parse_rating(body_text)
        review_count = coerce_int(json_value(aggregate, "reviewCount")) or parse_review_count(body_text)
        availability = availability_from_offer(json_value(offers, "availability")) or parse_availability(body_text)
        image = json_ld_image(product) or meta_image(soup, base)
        detail = product_from_text(
            provider_product_id=product_id,
            locale=locale,
            title=title or product_id,
            brand=json_ld_brand(product),
            canonical_url=canonical_url(soup) or f"{base}/pr/{quote_plus(product_id)}",
            image_url=image,
            price_amount=price_amount,
            currency=currency,
            rating=rating,
            review_count=review_count,
            availability=availability,
            barcode=json_ld_barcode(product),
            raw_data={"source": "detail", "text": body_text[:4000]},
        )
        detail["detail_data"] = {
            "json_ld": product,
            "supplement_facts_text": section_after_heading(body_text, "Supplement Facts", 2500),
            "ingredients_text": section_after_heading(body_text, "Other Ingredients", 1200),
        }
        return detail


def _iherb_base(locale: str) -> str:
    return _IHERB_HOSTS.get(normalise_country(locale), _IHERB_HOSTS["US"])


def iherb_search_url(query: str, locale: str, page: int = 1) -> str:
    url = f"{_iherb_base(locale)}/search?kw={quote_plus(query)}"
    return url if page <= 1 else f"{url}&p={page}"


def _locale_currency(locale: str) -> str:
    return _LOCALE_CURRENCY.get(normalise_country(locale), "USD")


def _extract_product_id(href: str) -> str | None:
    match = re.search(r"/pr/(?:[^/?#]+/)?(\d+)(?:[/?#]|$)", href)
    return match.group(1) if match else None
