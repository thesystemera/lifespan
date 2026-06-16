def normalise_country(locale: str | None, default: str = "US") -> str:
    raw = (locale or default).strip()
    if not raw:
        return default
    if "-" in raw:
        raw = raw.split("-")[-1]
    raw = raw.upper()
    return raw if len(raw) == 2 else default


def accept_language(locale: str | None) -> str:
    return f"en-{normalise_country(locale)},en;q=0.9"


def browser_locale(locale: str | None) -> str:
    raw = (locale or "").strip()
    if "-" in raw:
        return raw
    return f"en-{normalise_country(locale)}"


_EU_UK_COUNTRIES = {
    "GB", "IE", "DE", "FR", "ES", "IT", "NL", "BE", "AT", "PT",
    "SE", "DK", "FI", "PL", "CZ", "GR", "NO", "CH", "LU", "RO",
    "HU", "SK", "BG", "HR", "SI", "EE", "LV", "LT", "IS",
}


def recommended_providers(locale: str | None) -> tuple[str, ...]:
    country = normalise_country(locale)
    if country in {"US", "CA"}:
        return ("iherb", "vitacost")
    if country in {"AU", "NZ"}:
        return ("iherb", "chemistwarehouse")
    if country in _EU_UK_COUNTRIES:
        return ("iherb", "myprotein")
    return ("iherb",)
