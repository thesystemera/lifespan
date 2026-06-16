import re
from urllib.parse import quote_plus

from services.procurement.base import BaseHtmlProvider


VITACOST_PROVIDER = "vitacost"


class VitacostProvider(BaseHtmlProvider):
    provider_name = VITACOST_PROVIDER
    hosts = {
        "US": "https://www.vitacost.com",
        "CA": "https://www.vitacost.com",
    }
    default_country = "US"
    currency_by_country = {"US": "USD", "CA": "CAD"}
    default_currency = "USD"
    product_href_pattern = re.compile(r"(/[a-z0-9][a-z0-9\-]{12,})(?:[?#]|$)")
    search_link_selector = "a[href]"

    def search_url(self, query: str, locale: str, page: int = 1) -> str:
        url = f"{self.base_url(locale)}/productResults.aspx?ntt={quote_plus(query)}"
        return url if page <= 1 else f"{url}&No={(page - 1) * 24}"
