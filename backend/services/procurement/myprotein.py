import re
from urllib.parse import quote_plus

from services.procurement.base import BaseHtmlProvider


MYPROTEIN_PROVIDER = "myprotein"


class MyproteinProvider(BaseHtmlProvider):
    provider_name = MYPROTEIN_PROVIDER
    hosts = {
        "GB": "https://www.myprotein.com",
        "IE": "https://www.myprotein.ie",
        "US": "https://us.myprotein.com",
        "AU": "https://www.myprotein.com.au",
        "NZ": "https://www.myprotein.co.nz",
    }
    default_country = "GB"
    currency_by_country = {"GB": "GBP", "IE": "EUR", "US": "USD", "AU": "AUD", "NZ": "NZD"}
    default_currency = "GBP"
    product_href_pattern = re.compile(r"(/p/[^?#\s]+/\d{6,})/?")
    search_link_selector = "a[href*='/p/']"

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        url = f"{self.base_url(locale)}/search/?q={quote_plus(query)}"
        return url if page <= 1 else f"{url}&pageNumber={page}"
