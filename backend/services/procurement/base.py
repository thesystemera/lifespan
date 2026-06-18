import asyncio
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from core.locale import normalise_country
from core.scraper_transport import ScraperTransport
from services import logger
from services.health_utils import clean_text
from services.procurement.common import (
    ProgressCallback,
    coerce_float,
    coerce_int,
    provider_config_float,
    provider_config_int,
    provider_config_str,
)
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

class BaseHtmlProvider:
    provider_name: str = ""
    hosts: dict[str, str] = {}
    default_country: str = "US"
    currency_by_country: dict[str, str] = {}
    default_currency: str = "USD"
    product_href_pattern: re.Pattern = re.compile(r"/(\d+)(?:[/?#]|$)")
    search_link_selector: str = "a[href]"
    blocked_markers: tuple[str, ...] = ("__cf_chl", "cf-challenge", "challenge-platform", "challenge-error-text", "_incapsula_", "incapsula incident", "px-captcha", "perimeterx", "datadome", "enable javascript and cookies")

    def __init__(self):
        self.transport = ScraperTransport(self.provider_name, timeout=provider_config_float(self.provider_name, "http_timeout", 15.0))
        self.search_cache_ttl_hours = provider_config_int(self.provider_name, "search_cache_ttl_hours", 720)
        self.detail_cache_ttl_hours = provider_config_int(self.provider_name, "detail_cache_ttl_hours", 2160)
        self.max_search_results = provider_config_int(self.provider_name, "max_search_results", 240)
        self.max_search_pages = provider_config_int(self.provider_name, "max_search_pages", 6)
        self.search_page_concurrency = provider_config_int(self.provider_name, "search_page_concurrency", 3)
        self.scraper_mode = provider_config_str(self.provider_name, "scraper_mode", "rendered")

    def base_url(self, locale: str) -> str:
        return self.hosts.get(normalise_country(locale), self.hosts.get(self.default_country) or next(iter(self.hosts.values()), ""))

    def locale_currency(self, locale: str) -> str:
        return self.currency_by_country.get(normalise_country(locale), self.default_currency)

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        raise NotImplementedError

    def detail_url(self, product_id: str, locale: str) -> str:
        path = product_id if product_id.startswith("/") else f"/{product_id}"
        return urljoin(self.base_url(locale), path)

    def extract_product_id(self, href: str) -> str | None:
        match = self.product_href_pattern.search(href or "")
        return match.group(1) if match else None

    async def search_products(self, query: str, locale: str, progress_callback: ProgressCallback | None = None) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        page_stats = []
        max_pages = max(1, self.max_search_pages)
        concurrency = max(1, min(self.search_page_concurrency, max_pages))
        max_results = self.max_search_results
        if progress_callback:
            await progress_callback({"event": "search_start", "query": query, "locale": locale, "max_pages": max_pages})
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
                    logger.procurement("%s search page failed query=%r locale=%s page=%d error=%s", self.provider_name, query, locale, page, result)
                    should_stop = True
                    break
                new_count = 0
                for product in result:
                    product_id = str(product.get("provider_product_id") or "")
                    if not product_id or product_id in found:
                        continue
                    found[product_id] = product
                    new_count += 1
                    if len(found) >= max_results:
                        break
                page_stats.append({"page": page, "products": len(result), "new": new_count})
                logger.procurement("%s search page query=%r locale=%s page=%d products=%d new=%d total=%d", self.provider_name, query, locale, page, len(result), new_count, len(found))
                if progress_callback:
                    await progress_callback({
                        "event": "search_page",
                        "query": query,
                        "locale": locale,
                        "page": page,
                        "max_pages": max_pages,
                        "products": len(result),
                        "new_products": new_count,
                        "total_products": len(found),
                    })
                if not result or new_count == 0 or len(found) >= max_results:
                    should_stop = True
                    break
            if should_stop:
                break
        products = list(found.values())[:max_results]
        for product in products:
            raw = product.setdefault("raw_data", {})
            raw["search_pages"] = page_stats
            raw["search_total_products"] = len(products)
        return products

    async def _fetch_search_page(self, query: str, locale: str, page: int) -> list[dict[str, Any]]:
        html = await self._fetch(self.search_url(query, locale, page), locale)
        return await asyncio.to_thread(self._parse_search, html, query, locale, page)

    async def get_product_detail(self, product_id: str, locale: str) -> dict[str, Any]:
        html = await self._fetch(self.detail_url(product_id, locale), locale)
        return await asyncio.to_thread(self._parse_detail, html, product_id, locale)

    async def _fetch(self, url: str, locale: str) -> str:
        response = await self.transport.fetch_text(
            url,
            locale=locale,
            blocked_markers=self.blocked_markers,
            mode=self.scraper_mode,
        )
        logger.procurement("%s fetch OK url=%s mode=%s status=%s profile=%s attempt=%d ms=%d", self.provider_name, url, response.mode, response.status_code, response.profile, response.attempt, response.elapsed_ms)
        return response.text

    def _parse_search(self, html: str, query: str, locale: str, page: int = 1) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        base = self.base_url(locale)
        found: dict[str, dict[str, Any]] = {}
        for source_position, anchor in enumerate(soup.select(self.search_link_selector), start=1):
            href = anchor.get("href") or ""
            provider_product_id = self.extract_product_id(href)
            if not provider_product_id or provider_product_id in found:
                continue
            card = nearest_product_card(anchor)
            title = clean_text(anchor.get("title") or anchor.get("aria-label") or anchor.get_text(" ", strip=True))
            if len(title) < 8 and card is not None:
                title = first_text(card, (".product-title", "[class*='product-title']", "[class*='productName']", "[data-test*='product-title']", "h2", "h3")) or title
            if len(title) < 8:
                continue
            card_text = card.get_text(" ", strip=True) if card is not None else anchor.get_text(" ", strip=True)
            price_text = first_text(card, ("[class*='price']", "[data-test*='price']", ".price")) if card is not None else ""
            price_amount, currency = parse_price(price_text or card_text, self.locale_currency(locale))
            rating_label = rating_text(card) if card is not None else ""
            rating = parse_rating(rating_label or card_text)
            review_count = parse_review_count(rating_label or card_text)
            product = product_from_text(
                provider_product_id=provider_product_id,
                locale=locale,
                title=title,
                brand=first_text(card, ("[class*='brand']", "[data-test*='brand']")) if card is not None else None,
                canonical_url=urljoin(base, href),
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
                    "url": self.search_url(query, locale, page),
                    "rating_text": rating_label,
                    "text": card_text[:2000],
                },
            )
            found[provider_product_id] = product
        return list(found.values())

    def _parse_detail(self, html: str, product_id: str, locale: str) -> dict[str, Any]:
        soup = BeautifulSoup(html, "html.parser")
        base = self.base_url(locale)
        product = json_ld_product(soup)
        title = clean_text(
            json_value(product, "name")
            or first_text(soup, ("h1", "[data-test*='product-title']", "[class*='productName']", ".product-title"))
        )
        body_text = soup.get_text(" ", strip=True)
        offers = json_ld_offer(product)
        aggregate = json_ld_aggregate(product)
        price_amount = coerce_float(json_value(offers, "price"))
        currency = json_value(offers, "priceCurrency") or self.locale_currency(locale)
        rating = coerce_float(json_value(aggregate, "ratingValue")) or parse_rating(body_text)
        review_count = coerce_int(json_value(aggregate, "reviewCount")) or parse_review_count(body_text)
        availability = availability_from_offer(json_value(offers, "availability")) or parse_availability(body_text)
        image = json_ld_image(product) or meta_image(soup, base)
        detail = product_from_text(
            provider_product_id=product_id,
            locale=locale,
            title=title or product_id,
            brand=json_ld_brand(product),
            canonical_url=canonical_url(soup) or self.detail_url(product_id, locale),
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
            "ingredients_text": section_after_heading(body_text, "Ingredients", 1200),
        }
        return detail