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

from core.scraper_transport import RenderedScraperUnavailableError, ScraperBlockedError, ScraperTransport
from services.procurement import IHerbProvider, _iherb_search_url


BLOCKED_MARKERS = ("challenge-error-text", "__cf_chl", "enable javascript and cookies")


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
        "canonical_url": product.get("canonical_url"),
        "page": raw.get("page"),
        "source_position": raw.get("source_position"),
        "rating_text": raw.get("rating_text"),
    }


async def probe(query: str, locale: str, pages: int, sample: int, mode: str):
    provider = IHerbProvider()
    seen = set()
    all_products = []
    page_results = []
    for page in range(1, pages + 1):
        url = _iherb_search_url(query, locale, page)
        try:
            response = await provider.transport.fetch_text(
                url,
                locale=locale,
                blocked_markers=BLOCKED_MARKERS,
                mode=mode,
            )
        except ScraperBlockedError as e:
            page_results.append({
                "page": page,
                "url": url,
                "status": "blocked",
                "status_code": e.status_code,
                "profile": e.profile,
                "error": str(e),
            })
            break
        except RenderedScraperUnavailableError as e:
            page_results.append({
                "page": page,
                "url": url,
                "status": "rendered_unavailable",
                "error": str(e),
            })
            break
        except Exception as e:
            page_results.append({
                "page": page,
                "url": url,
                "status": "error",
                "error": str(e),
            })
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
    return {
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
        },
        "sample": [_product_preview(product) for product in all_products[:sample]],
    }


def main():
    parser = argparse.ArgumentParser(description="Probe iHerb scraping through Lifespan's scraper transport.")
    parser.add_argument("query", nargs="?", default="Glycine")
    parser.add_argument("--locale", default="NZ")
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--sample", type=int, default=8)
    parser.add_argument("--mode", choices=("http", "rendered", "auto"), default="auto")
    args = parser.parse_args()
    async def run():
        try:
            return await probe(args.query, args.locale, max(1, args.pages), max(0, args.sample), args.mode)
        finally:
            await ScraperTransport.close_rendered_browser()

    result = asyncio.run(run())
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
