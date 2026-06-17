from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from core.config import get_settings
from core.scraper_transport import ScraperBlockedError


ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


class ProductProvider(Protocol):
    provider_name: str
    search_cache_ttl_hours: int
    detail_cache_ttl_hours: int

    async def search_products(self, query: str, locale: str, progress_callback: ProgressCallback | None = None) -> list[dict[str, Any]]:
        ...

    async def get_product_detail(self, product_id: str, locale: str) -> dict[str, Any]:
        ...


BAD_STOCK_WORDS = ("out of stock", "unavailable", "sold out", "discontinued")


GOOD_STOCK_WORDS = ("in stock", "available")


def provider_error_status(error: Exception) -> str:
    if isinstance(error, ScraperBlockedError):
        return "blocked"
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {401, 403, 407, 408, 409, 425, 429, 451, 503}:
        return "blocked"
    text = str(error).lower()
    if any(token in text for token in ("challenge", "blocked", "forbidden", "too many requests", "captcha", "cloudflare")):
        return "blocked"
    return "error"


def provider_config(provider_name: str) -> dict[str, Any]:
    settings = get_settings()
    profiles = settings.PROCUREMENT_PROVIDER_CONFIG or {}
    base = dict(profiles.get("default") or {})
    override = dict(profiles.get(provider_name) or {})
    return {**base, **override}


def provider_config_int(provider_name: str, key: str, default: int) -> int:
    try:
        return int(provider_config(provider_name).get(key, default))
    except (TypeError, ValueError):
        return default


def provider_config_float(provider_name: str, key: str, default: float) -> float:
    try:
        return float(provider_config(provider_name).get(key, default))
    except (TypeError, ValueError):
        return default


def provider_config_str(provider_name: str, key: str, default: str) -> str:
    value = provider_config(provider_name).get(key, default)
    return str(value) if value is not None else default


def coerce_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def coerce_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None


def as_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
