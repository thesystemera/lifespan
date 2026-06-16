import json
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from services.health_utils import clean_text
from services.procurement.common import BAD_STOCK_WORDS, GOOD_STOCK_WORDS, coerce_float, coerce_int
from services.procurement.ranking import extract_forms, extract_ingredient_hints, parse_product_form


DEFAULT_CURRENCY_SYMBOLS = {
    "NZ$": "NZD",
    "AU$": "AUD",
    "US$": "USD",
    "CA$": "CAD",
    "$": "USD",
    "£": "GBP",
    "€": "EUR",
}


def parse_price(text: str, default_currency: str, symbol_map: dict[str, str] | None = None) -> tuple[float | None, str | None]:
    symbols = symbol_map or DEFAULT_CURRENCY_SYMBOLS
    clean = clean_text(text)
    match = re.search("(NZ\\$|AU\\$|US\\$|CA\\$|\\$|\\u00a3|\\u20ac)\\s*([\\d,]+(?:\\.\\d{1,2})?)", clean)
    if not match:
        match = re.search(r"\b([A-Z]{3})\s*([\d,]+(?:\.\d{1,2})?)", clean)
        if match:
            return coerce_float(match.group(2).replace(",", "")), match.group(1)
        return None, None
    symbol = match.group(1)
    currency = symbols.get(symbol) or default_currency
    if symbol == "$":
        currency = default_currency
    return coerce_float(match.group(2).replace(",", "")), currency


def parse_rating(text: str) -> float | None:
    clean = text.lower()
    match = re.search(r"([0-5](?:\.\d+)?)\s*(?:out of 5|/5|stars?)", clean)
    if match:
        return coerce_float(match.group(1))
    return None


def parse_review_count(text: str) -> int | None:
    clean = text.lower()
    match = re.search(r"([\d,]+)\s*(?:reviews?|ratings?)", clean)
    return coerce_int(match.group(1).replace(",", "")) if match else None


def parse_availability(text: str) -> str | None:
    clean = text.lower()
    for word in BAD_STOCK_WORDS:
        if word in clean:
            return word
    for word in GOOD_STOCK_WORDS:
        if word in clean:
            return word
    return None


def availability_from_offer(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).split("/")[-1].replace("_", " ").lower()
    return text or None


def parse_servings(text: str) -> tuple[int | None, str | None]:
    patterns = (
        r"\b(\d{1,4})\s*(?:veg(?:gie|etable|etarian)?\s*)?(capsules?|caps|softgels?|tablets?|servings?|gummies|vcaps?|vegcaps?)\b",
        r"\b(\d{1,4})\s*(count|ct)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text.lower())
        if match:
            unit = match.group(2) if len(match.groups()) >= 2 and match.group(2) else match.group(1)
            return coerce_int(match.group(1)), unit
    return None, None


def parse_dose(text: str) -> tuple[float | None, str | None]:
    match = re.search("\\b(\\d[\\d,]*(?:\\.\\d+)?)\\s*(mcg|\\u00b5g|ug|mg|g|iu)\\b", text.lower())
    if not match:
        return None, None
    amount = coerce_float(match.group(1).replace(",", ""))
    unit = match.group(2)
    if amount is None:
        return None, unit
    if unit in {"mcg", "µg", "ug"}:
        return round(amount / 1000, 6), "mcg"
    if unit == "g":
        return amount * 1000, "g"
    if unit == "iu":
        return None, "IU"
    return amount, "mg"


def product_from_text(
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
    barcode: str | None = None,
) -> dict[str, Any]:
    text = " ".join([title or "", brand or "", raw_data.get("text") or ""])
    serving_count, serving_unit = parse_servings(text)
    dose_amount_mg, dose_unit = parse_dose(text)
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
        "product_form": parse_product_form(text),
        "forms": extract_forms(text),
        "ingredients": extract_ingredient_hints(text),
        "availability": availability,
        "rating": rating,
        "review_count": review_count,
        "barcode": barcode,
        "raw_data": raw_data,
    }


def first_text(node: Any, selectors: tuple[str, ...]) -> str | None:
    if node is None:
        return None
    for selector in selectors:
        found = node.select_one(selector)
        if found:
            text = clean_text(found.get("content") or found.get("title") or found.get_text(" ", strip=True))
            if text:
                return text
    return None


def rating_text(node: Any) -> str | None:
    if node is None:
        return None
    for selector in ("a[title*='/5']", "a[title*='Review']", "[title*='/5']", "[aria-label*='/5']"):
        found = node.select_one(selector)
        if not found:
            continue
        text = clean_text(found.get("title") or found.get("aria-label") or found.get_text(" ", strip=True))
        if text:
            return text
    return None


def nearest_product_card(anchor: Any) -> Any:
    node = anchor
    for _ in range(7):
        node = node.parent
        if node is None:
            return anchor.parent
        classes = " ".join(node.get("class") or []).lower()
        if "product" in classes or "cell" in classes or "list" in classes or "tile" in classes:
            return node
    return anchor.parent


def image_url(node: Any, base_url: str) -> str | None:
    if node is None:
        return None
    img = node.select_one("img")
    if not img:
        return None
    for attr in ("src", "data-src", "data-original", "data-image-src", "data-lazy-src"):
        value = normalise_asset_url(img.get(attr), base_url)
        if value:
            return value
    for attr in ("srcset", "data-srcset", "data-lazy-srcset"):
        value = best_srcset_url(img.get(attr), base_url)
        if value:
            return value
    return None


def meta_image(soup: BeautifulSoup, base_url: str) -> str | None:
    for selector in ("meta[property='og:image']", "meta[name='twitter:image']", "link[rel='image_src']"):
        node = soup.select_one(selector)
        if not node:
            continue
        value = normalise_asset_url(node.get("content") or node.get("href"), base_url)
        if value:
            return value
    return None


def best_srcset_url(srcset: str | None, base_url: str) -> str | None:
    if not srcset:
        return None
    candidates = []
    for part in str(srcset).split(","):
        bits = part.strip().split()
        if bits:
            candidates.append(bits[0])
    for candidate in reversed(candidates):
        value = normalise_asset_url(candidate, base_url)
        if value:
            return value
    return None


def normalise_asset_url(value: Any, base_url: str) -> str | None:
    text = str(value or "").strip()
    if not text or text.startswith("data:"):
        return None
    if text.startswith("//"):
        return f"https:{text}"
    return urljoin(base_url, text)


def json_ld_product(soup: BeautifulSoup) -> dict[str, Any] | None:
    for script in soup.select("script[type='application/ld+json']"):
        text = script.string or script.get_text()
        if not text:
            continue
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        for obj in flatten_json_ld(data):
            if isinstance(obj, dict) and json_type_is(obj, "Product"):
                return obj
    return None


def flatten_json_ld(data: Any) -> list[Any]:
    if isinstance(data, list):
        out = []
        for item in data:
            out.extend(flatten_json_ld(item))
        return out
    if isinstance(data, dict):
        graph = data.get("@graph")
        return [data, *flatten_json_ld(graph)] if graph else [data]
    return []


def json_type_is(data: dict[str, Any], name: str) -> bool:
    raw = data.get("@type")
    if isinstance(raw, list):
        return name in raw
    return raw == name


def json_value(data: dict[str, Any] | None, key: str) -> Any:
    return data.get(key) if isinstance(data, dict) else None


def json_ld_offer(product: dict[str, Any] | None) -> dict[str, Any]:
    offers = json_value(product, "offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    return offers if isinstance(offers, dict) else {}


def json_ld_aggregate(product: dict[str, Any] | None) -> dict[str, Any]:
    aggregate = json_value(product, "aggregateRating") or {}
    return aggregate if isinstance(aggregate, dict) else {}


def json_ld_brand(product: dict[str, Any] | None) -> str | None:
    brand = json_value(product, "brand")
    if isinstance(brand, dict):
        brand = brand.get("name")
    return clean_text(brand) if brand else None


def json_ld_image(product: dict[str, Any] | None) -> str | None:
    image = json_value(product, "image")
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get("url")
    return image or None


def json_ld_barcode(product: dict[str, Any] | None) -> str | None:
    for key in ("gtin14", "gtin13", "gtin12", "gtin8", "gtin", "ean", "upc", "isbn"):
        value = json_value(product, key)
        code = normalise_gtin(value)
        if code:
            return code
    return None


def canonical_url(soup: BeautifulSoup) -> str | None:
    link = soup.select_one("link[rel='canonical']")
    return link.get("href") if link else None


def section_after_heading(text: str, heading: str, limit: int) -> str | None:
    idx = text.lower().find(heading.lower())
    if idx < 0:
        return None
    return text[idx:idx + limit]


def normalise_gtin(value: Any) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) not in (8, 12, 13, 14):
        return None
    code = digits.zfill(14)
    if not _gtin_check_digit_ok(code):
        return None
    return code


def _gtin_check_digit_ok(code: str) -> bool:
    if len(code) < 2 or not code.isdigit():
        return False
    body, check = code[:-1], int(code[-1])
    total = 0
    for i, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return (10 - (total % 10)) % 10 == check
