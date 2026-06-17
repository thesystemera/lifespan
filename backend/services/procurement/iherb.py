import re
from typing import Any
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from core.locale import normalise_country
from services.health_utils import clean_text
from services.procurement.base import BaseHtmlProvider
from services.procurement.common import coerce_float, coerce_int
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


class IHerbProvider(BaseHtmlProvider):
    provider_name = IHERB_PROVIDER
    hosts = _IHERB_HOSTS
    default_country = "US"
    currency_by_country = _LOCALE_CURRENCY
    default_currency = "USD"
    product_href_pattern = re.compile(r"/pr/(?:[^/?#]+/)?(\d+)(?:[/?#]|$)")
    search_link_selector = "a[href*='/pr/']"
    blocked_markers = ("challenge-error-text", "__cf_chl", "enable javascript and cookies")

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        return iherb_search_url(query, locale, page)

    def detail_url(self, product_id: str, locale: str) -> str:
        return f"{self.base_url(locale)}/pr/{quote_plus(product_id)}"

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
                title = first_text(card, (".product-title", "[class*='product-title']", "[data-test*='product-title']")) or title
            if len(title) < 8:
                continue
            card_text = card.get_text(" ", strip=True) if card is not None else anchor.get_text(" ", strip=True)
            price_text = first_text(card, ("[class*='price']", "[data-test*='price']", ".price")) if card is not None else ""
            price_amount, currency = parse_price(price_text or card_text, self.locale_currency(locale))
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
        base = self.base_url(locale)
        product = json_ld_product(soup)
        title = clean_text(
            json_value(product, "name")
            or first_text(soup, ("h1", "[data-test*='product-title']", ".product-title"))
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
            "ingredients_text": section_after_heading(body_text, "Other Ingredients", 1200),
        }
        return detail


def _iherb_base(locale: str) -> str:
    return _IHERB_HOSTS.get(normalise_country(locale), _IHERB_HOSTS["US"])


def iherb_search_url(query: str, locale: str, page: int = 1) -> str:
    url = f"{_iherb_base(locale)}/search?kw={quote_plus(query)}"
    return url if page <= 1 else f"{url}&p={page}"
