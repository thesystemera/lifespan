import argparse
import asyncio
import json
import os
import site
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for extra_path in os.environ.get("SCRAPER_EXTRA_SITE_PACKAGES", "").split(os.pathsep):
    if extra_path:
        site.addsitedir(extra_path)

import httpx

from core.scraper_transport import RenderedScraperUnavailableError, ScraperBlockedError, ScraperTransport
from services.procurement.registry import get_provider, known_providers


DEFAULT_LOCALES = {
    "iherb": "NZ",
    "vitacost": "US",
    "myprotein": "GB",
    "chemistwarehouse": "NZ",
}


def _product_preview(product: dict[str, Any]) -> dict[str, Any]:
    raw = product.get("raw_data") if isinstance(product.get("raw_data"), dict) else {}
    return {
        "provider_product_id": product.get("provider_product_id"),
        "title": product.get("title"),
        "brand": product.get("brand"),
        "price_amount": product.get("price_amount"),
        "currency": product.get("currency"),
        "rating": product.get("rating"),
        "review_count": product.get("review_count"),
        "image_url": product.get("image_url"),
        "serving_count": product.get("serving_count"),
        "dose_amount_mg": product.get("dose_amount_mg"),
        "product_form": product.get("product_form"),
        "barcode": product.get("barcode"),
        "canonical_url": product.get("canonical_url"),
        "page": raw.get("page"),
        "source_position": raw.get("source_position"),
        "rating_text": raw.get("rating_text"),
    }


async def _probe_detail(provider, products: list[dict[str, Any]], locale: str, mode: str) -> dict[str, Any] | None:
    target = next((p for p in products if p.get("provider_product_id")), None)
    if not target:
        return None
    product_id = target["provider_product_id"]
    url = provider.detail_url(product_id, locale)
    try:
        response = await provider.transport.fetch_text(
            url, locale=locale, blocked_markers=getattr(provider, "blocked_markers", ()), mode=mode,
        )
    except (ScraperBlockedError, RenderedScraperUnavailableError, httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
        return {"product_id": product_id, "url": url, "status": e.__class__.__name__, "error": str(e)}
    parsed = provider._parse_detail(response.text, product_id, locale)
    detail_data = parsed.get("detail_data") or {}
    return {
        "product_id": product_id,
        "url": url,
        "status": "ok",
        "http_status": response.status_code,
        "mode": response.mode,
        "html_chars": len(response.text),
        "title": parsed.get("title"),
        "price_amount": parsed.get("price_amount"),
        "currency": parsed.get("currency"),
        "rating": parsed.get("rating"),
        "review_count": parsed.get("review_count"),
        "barcode": parsed.get("barcode"),
        "has_json_ld": bool(detail_data.get("json_ld")),
        "has_supplement_facts": bool(detail_data.get("supplement_facts_text")),
    }


async def probe(provider_name: str, query: str, locale: str, pages: int, sample: int, mode: str, detail: bool) -> dict[str, Any]:
    provider = get_provider(provider_name)
    markers = getattr(provider, "blocked_markers", ())
    seen = set()
    all_products: list[dict[str, Any]] = []
    page_results = []
    for page in range(1, pages + 1):
        url = provider.search_url(query, locale, page)
        try:
            response = await provider.transport.fetch_text(url, locale=locale, blocked_markers=markers, mode=mode)
        except ScraperBlockedError as e:
            page_results.append({"page": page, "url": url, "status": "blocked", "status_code": e.status_code, "profile": e.profile, "error": str(e)})
            break
        except RenderedScraperUnavailableError as e:
            page_results.append({"page": page, "url": url, "status": "rendered_unavailable", "error": str(e)})
            break
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as e:
            page_results.append({"page": page, "url": url, "status": "error", "error": str(e)})
            break
        products = provider._parse_search(response.text, query, locale, page)
        new_products = []
        for product in products:
            product_id = product.get("provider_product_id")
            if not product_id or product_id in seen:
                continue
            seen.add(product_id)
            all_products.append(product)
            new_products.append(product)
        page_results.append({
            "page": page,
            "url": url,
            "status": "ok",
            "http_status": response.status_code,
            "mode": response.mode,
            "profile": response.profile,
            "attempt": response.attempt,
            "elapsed_ms": response.elapsed_ms,
            "html_chars": len(response.text),
            "parsed_products": len(products),
            "new_products": len(new_products),
            "with_images": sum(1 for product in products if product.get("image_url")),
            "with_prices": sum(1 for product in products if product.get("price_amount") is not None),
            "with_ratings": sum(1 for product in products if product.get("rating") is not None),
            "with_review_counts": sum(1 for product in products if product.get("review_count") is not None),
        })
        if not products or not new_products:
            break
    result = {
        "provider": provider_name,
        "query": query,
        "locale": locale,
        "mode": mode,
        "requested_pages": pages,
        "pages": page_results,
        "totals": {
            "products": len(all_products),
            "with_images": sum(1 for product in all_products if product.get("image_url")),
            "with_prices": sum(1 for product in all_products if product.get("price_amount") is not None),
            "with_ratings": sum(1 for product in all_products if product.get("rating") is not None),
            "with_review_counts": sum(1 for product in all_products if product.get("review_count") is not None),
            "with_barcodes": sum(1 for product in all_products if product.get("barcode")),
        },
        "sample": [_product_preview(product) for product in all_products[:sample]],
    }
    if detail:
        result["detail"] = await _probe_detail(provider, all_products, locale, mode)
    return result


def _verdict(result: dict[str, Any]) -> str:
    pages = result.get("pages") or []
    if any(page.get("status") == "blocked" for page in pages):
        return "BLOCKED"
    if any(page.get("status") in {"error", "rendered_unavailable"} for page in pages) and not result["totals"]["products"]:
        return "ERROR"
    products = result["totals"]["products"]
    if products == 0:
        return "NO PRODUCTS (selector/URL likely needs tuning)"
    fields = result["totals"]
    flags = []
    if not fields["with_prices"]:
        flags.append("no prices")
    if not fields["with_images"]:
        flags.append("no images")
    if not fields["with_ratings"]:
        flags.append("no ratings")
    return f"OK ({products} products)" + (f" — check: {', '.join(flags)}" if flags else " — clean")


def main():
    parser = argparse.ArgumentParser(description="Probe a procurement provider's scraping through Lifespan's scraper transport.")
    parser.add_argument("query", nargs="?", default="Glycine")
    parser.add_argument("--provider", default="iherb", help="Provider name or 'all'")
    parser.add_argument("--locale", default=None, help="2-letter country (defaults to a sensible region per provider)")
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--sample", type=int, default=8)
    parser.add_argument("--mode", choices=("http", "rendered", "auto"), default="auto")
    parser.add_argument("--detail", action="store_true", help="Also probe the first product's detail page (price/barcode/JSON-LD)")
    args = parser.parse_args()

    targets = known_providers() if args.provider == "all" else [args.provider]

    async def run():
        results = []
        try:
            for name in targets:
                locale = args.locale or DEFAULT_LOCALES.get(name, "US")
                results.append(await probe(name, args.query, locale, max(1, args.pages), max(0, args.sample), args.mode, args.detail))
        finally:
            await ScraperTransport.close_rendered_browser()
            await ScraperTransport.close_http_clients()
        return results

    results = asyncio.run(run())
    for result in results:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    print("\n=== Verdict ===")
    for result in results:
        print(f"{result['provider']:18} {result['locale']:>3}  {_verdict(result)}")


if __name__ == "__main__":
    main()
