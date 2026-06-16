from collections.abc import Callable

from core.config import get_settings
from services.procurement.chemistwarehouse import CHEMIST_WAREHOUSE_PROVIDER, ChemistWarehouseProvider
from services.procurement.common import ProductProvider
from services.procurement.iherb import IHERB_PROVIDER, IHerbProvider
from services.procurement.myprotein import MYPROTEIN_PROVIDER, MyproteinProvider
from services.procurement.vitacost import VITACOST_PROVIDER, VitacostProvider


PROVIDER_FACTORIES: dict[str, Callable[[], ProductProvider]] = {
    IHERB_PROVIDER: IHerbProvider,
    VITACOST_PROVIDER: VitacostProvider,
    MYPROTEIN_PROVIDER: MyproteinProvider,
    CHEMIST_WAREHOUSE_PROVIDER: ChemistWarehouseProvider,
}


_ENABLED_FLAGS = {
    VITACOST_PROVIDER: "VITACOST_ENABLED",
    MYPROTEIN_PROVIDER: "MYPROTEIN_ENABLED",
    CHEMIST_WAREHOUSE_PROVIDER: "CHEMISTWAREHOUSE_ENABLED",
}


def is_provider_available(name: str) -> bool:
    if name not in PROVIDER_FACTORIES:
        return False
    flag = _ENABLED_FLAGS.get(name)
    return True if not flag else bool(getattr(get_settings(), flag, True))


def known_providers() -> list[str]:
    return [name for name in PROVIDER_FACTORIES if is_provider_available(name)]


def get_provider(name: str) -> ProductProvider:
    factory = PROVIDER_FACTORIES.get(name)
    if not factory:
        raise ValueError(f"Unknown procurement provider: {name}")
    return factory()


def provider_search_ttl_hours(name: str) -> int:
    settings = get_settings()
    if name == IHERB_PROVIDER:
        return settings.IHERB_SEARCH_CACHE_TTL_HOURS
    return settings.PROVIDER_SEARCH_CACHE_TTL_HOURS


def provider_detail_ttl_hours(name: str) -> int:
    settings = get_settings()
    if name == IHERB_PROVIDER:
        return settings.IHERB_DETAIL_CACHE_TTL_HOURS
    return settings.PROVIDER_DETAIL_CACHE_TTL_HOURS
