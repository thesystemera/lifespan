import re
from urllib.parse import quote_plus

from services.procurement.base import BaseHtmlProvider


CHEMIST_WAREHOUSE_PROVIDER = "chemistwarehouse"


class ChemistWarehouseProvider(BaseHtmlProvider):
    provider_name = CHEMIST_WAREHOUSE_PROVIDER
    hosts = {
        "AU": "https://www.chemistwarehouse.com.au",
        "NZ": "https://www.chemistwarehouse.co.nz",
    }
    default_country = "AU"
    currency_by_country = {"AU": "AUD", "NZ": "NZD"}
    default_currency = "AUD"
    product_href_pattern = re.compile(r"(/buy/\d+/[^?#\s]+)")
    search_link_selector = "a[href*='/buy/']"

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        url = f"{self.base_url(locale)}/search?searchtext={quote_plus(query)}"
        return url if page <= 1 else f"{url}&page={page}"
