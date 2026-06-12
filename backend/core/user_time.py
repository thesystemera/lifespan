from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = "UTC"
SOUTHERN_HEMISPHERE_COUNTRIES = {
    "AR", "AU", "BO", "BR", "CL", "FJ", "ID", "MG", "MU", "MZ", "NA",
    "NZ", "PY", "PE", "RE", "WS", "ZA", "ZM", "ZW",
}
SOUTHERN_HEMISPHERE_TIMEZONES = {
    "Pacific/Auckland", "Pacific/Chatham", "Pacific/Fiji", "Pacific/Apia",
    "Africa/Johannesburg", "Africa/Maputo", "Africa/Windhoek",
    "America/Santiago", "America/Argentina/Buenos_Aires", "America/Sao_Paulo",
}
SOUTHERN_HEMISPHERE_TIMEZONE_PREFIXES = ("Australia/", "Antarctica/")
SEASONS_NORTH = {
    12: "winter", 1: "winter", 2: "winter",
    3: "spring", 4: "spring", 5: "spring",
    6: "summer", 7: "summer", 8: "summer",
    9: "autumn", 10: "autumn", 11: "autumn",
}
SEASONS_SOUTH = {
    12: "summer", 1: "summer", 2: "summer",
    3: "autumn", 4: "autumn", 5: "autumn",
    6: "winter", 7: "winter", 8: "winter",
    9: "spring", 10: "spring", 11: "spring",
}
SEASON_PHASE = {
    12: "early", 3: "early", 6: "early", 9: "early",
    1: "mid", 4: "mid", 7: "mid", 10: "mid",
    2: "late", 5: "late", 8: "late", 11: "late",
}


def valid_timezone_name(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        ZoneInfo(value)
        return value
    except (ZoneInfoNotFoundError, ValueError):
        return None


def timezone_name_for_user(user: Any) -> str:
    return valid_timezone_name(getattr(user, "timezone", None)) or DEFAULT_TIMEZONE


def timezone_for_user(user: Any) -> ZoneInfo:
    return ZoneInfo(timezone_name_for_user(user))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_now_for_user(user: Any, now: datetime | None = None) -> datetime:
    current = now or utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone_for_user(user))


def offset_label(dt: datetime) -> str:
    offset = dt.utcoffset()
    if offset is None:
        return "UTC+00:00"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    total_minutes = abs(total_minutes)
    hours, minutes = divmod(total_minutes, 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def location_parts_for_user(user: Any) -> list[str]:
    parts = []
    for attr in ("city", "region"):
        value = (getattr(user, attr, None) or "").strip()
        if value and value.lower() not in {p.lower() for p in parts}:
            parts.append(value)
    country = (getattr(user, "country_code", None) or "").strip().upper()
    label = (getattr(user, "location_label", None) or "").strip()
    if label:
        return [label]
    if country:
        parts.append(country)
    return parts


def location_label_for_user(user: Any) -> str | None:
    parts = location_parts_for_user(user)
    return ", ".join(parts) if parts else None


def season_for_user(user: Any, local_now: datetime | None = None) -> str | None:
    local = local_now or local_now_for_user(user)
    country = (getattr(user, "country_code", None) or "").strip().upper()
    timezone_name = timezone_name_for_user(user)
    southern = (
        country in SOUTHERN_HEMISPHERE_COUNTRIES
        or timezone_name in SOUTHERN_HEMISPHERE_TIMEZONES
        or timezone_name.startswith(SOUTHERN_HEMISPHERE_TIMEZONE_PREFIXES)
    )
    seasons = SEASONS_SOUTH if southern else SEASONS_NORTH
    season = seasons.get(local.month)
    phase = SEASON_PHASE.get(local.month)
    return f"{phase} {season}" if phase and season else season


def user_time_context(user: Any, now: datetime | None = None) -> dict:
    utc = now or utc_now()
    local = local_now_for_user(user, utc)
    return {
        "utc_time": utc.isoformat(),
        "local_time": local.isoformat(),
        "local_date": local.date().isoformat(),
        "local_weekday": local.strftime("%A"),
        "timezone": timezone_name_for_user(user),
        "utc_offset": offset_label(local),
        "locale": getattr(user, "locale", None),
        "country_code": getattr(user, "country_code", None),
        "region": getattr(user, "region", None),
        "city": getattr(user, "city", None),
        "location": location_label_for_user(user),
        "season": season_for_user(user, local),
    }


def format_user_time_context(user: Any, now: datetime | None = None) -> str:
    context = user_time_context(user, now)
    lines = [
        f"Current UTC time: {context['utc_time']}",
        f"User local time: {context['local_time']} ({context['local_weekday']}, {context['timezone']}, {context['utc_offset']})",
        f"User local date: {context['local_date']}",
    ]
    if context.get("locale"):
        lines.append(f"User locale: {context['locale']}")
    if context.get("location"):
        lines.append(f"User location: {context['location']}")
    if context.get("season"):
        lines.append(f"User local season: {context['season']}")
    return "\n".join(lines)
