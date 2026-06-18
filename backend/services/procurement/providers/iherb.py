import re
from urllib.parse import quote_plus

from services.procurement.base import BaseHtmlProvider

IHERB_PROVIDER = "iherb"

class IHerbProvider(BaseHtmlProvider):
    provider_name = IHERB_PROVIDER
    hosts = {
        "NZ": "https://nz.iherb.com",
        "AU": "https://au.iherb.com",
        "US": "https://www.iherb.com",
        "CA": "https://ca.iherb.com",
        "GB": "https://uk.iherb.com",
    }
    default_country = "US"
    currency_by_country = {"NZ": "NZD", "AU": "AUD", "US": "USD", "CA": "CAD", "GB": "GBP"}
    default_currency = "USD"
    product_href_pattern = re.compile(r"/pr/(?:[^/?#]+/)?(\d+)(?:[/?#]|$)")
    search_link_selector = "a[href*='/pr/']"
    # iHerb is Cloudflare-fronted and injects /cdn-cgi/challenge-platform/ on EVERY normal page,
    # so the broad base markers (challenge-platform, cf-challenge) false-positive as a block.
    # Narrow to markers that only appear on an actual challenge interstitial.
    blocked_markers = ("challenge-error-text", "__cf_chl", "enable javascript and cookies")

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        url = f"{self.base_url(locale)}/search?kw={quote_plus(query)}"
        return url if page <= 1 else f"{url}&p={page}"

    def detail_url(self, product_id: str, locale: str) -> str:
        return f"{self.base_url(locale)}/pr/{quote_plus(product_id)}"
