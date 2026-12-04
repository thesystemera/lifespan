import re
from services.metric_lens import parse_optimal_range

SI_PREFIX = {
    "f": -15,
    "p": -12,
    "n": -9,
    "u": -6,
    "µ": -6,
    "mc": -6,
    "m": -3,
    "c": -2,
    "d": -1,
    "": 0,
    "k": 3,
}

SI_BASE = {"g", "l", "m", "mol", "cal"}

_UNICODE_SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_IMPLICIT_DENOM = re.compile(r"/(cell|day)$")
_SAME_DIMENSION = re.compile(r"^(g|mol|l|m)/\1$")
_TIME_SECONDS = {"seconds": 1, "minutes": 60, "hours": 3600}
_TIME_ALIASES = {
    "sec": "seconds",
    "secs": "seconds",
    "second": "seconds",
    "seconds": "seconds",
    "min": "minutes",
    "mins": "minutes",
    "minute": "minutes",
    "minutes": "minutes",
    "hr": "hours",
    "hrs": "hours",
    "hour": "hours",
    "hours": "hours",
}
_MASS_ALIASES = {
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "ozs": "oz",
    "ounce": "oz",
    "ounces": "oz",
}
_IMPERIAL_MASS_GRAMS = {"lb": 453.59237, "oz": 28.349523125}
_TEMPERATURE_UNITS = {"celsius", "fahrenheit"}
_TEMP_ALIASES = {
    "c": "celsius",
    "celsius": "celsius",
    "centigrade": "celsius",
    "f": "fahrenheit",
    "fahrenheit": "fahrenheit",
}

def normalise_unit_string(unit: str | None) -> str | None:
    if not unit or not isinstance(unit, str):
        return None
    s = unit.lower().strip()
    s = re.sub(r"\s+", "", s)
    s = s.replace("°", "").replace("º", "").replace("Â°", "")
    s = s.translate(_UNICODE_SUPER)
    s = s.replace("µ", "u")
    s = _IMPLICIT_DENOM.sub("", s)
    if _SAME_DIMENSION.match(s):
        s = "ratio"
    s = _TIME_ALIASES.get(s, s)
    s = _TEMP_ALIASES.get(s, s)
    s = _MASS_ALIASES.get(s, s)
    return s if s else None

def _parse_component(s: str) -> dict | None:
    for p, exp in SI_PREFIX.items():
        if p and s.startswith(p) and s[len(p):] in SI_BASE:
            return {"base": s[len(p):], "exp": exp}
    if s in SI_BASE:
        return {"base": s, "exp": 0}
    return None

def _parse_unit(unit: str) -> dict | None:
    parts = unit.strip().lower().split("/")
    if len(parts) > 2:
        return None
    num = _parse_component(parts[0])
    if not num:
        return None
    den = _parse_component(parts[1]) if len(parts) == 2 else None
    return {"num": num, "den": den}

def _factor(parsed: dict | None) -> float | None:
    if not parsed:
        return None
    n = parsed["num"]["exp"]
    d = parsed["den"]["exp"] if parsed["den"] else 0
    return 10 ** (n - d)

def _grams_per_unit(unit: str) -> float | None:
    if unit in _IMPERIAL_MASS_GRAMS:
        return _IMPERIAL_MASS_GRAMS[unit]
    parsed = _parse_unit(unit)
    if parsed and not parsed["den"] and parsed["num"]["base"] == "g":
        return 10 ** parsed["num"]["exp"]
    return None

def _convert_temperature(value: float, from_unit: str, to_unit: str) -> float:
    celsius = (value - 32) * 5 / 9 if from_unit == "fahrenheit" else value
    return celsius * 9 / 5 + 32 if to_unit == "fahrenheit" else celsius

def convert_unit(value: float, from_unit: str, to_unit: str) -> float | None:
    if value is None:
        return None
    fu = normalise_unit_string(from_unit)
    tu = normalise_unit_string(to_unit)
    if not fu or not tu:
        return None
    if fu == tu:
        return value
    if fu in _TIME_SECONDS and tu in _TIME_SECONDS:
        return value * (_TIME_SECONDS[fu] / _TIME_SECONDS[tu])
    if fu in _TEMPERATURE_UNITS and tu in _TEMPERATURE_UNITS:
        return _convert_temperature(value, fu, tu)
    if fu in _TEMPERATURE_UNITS or tu in _TEMPERATURE_UNITS:
        return None
    if fu in _IMPERIAL_MASS_GRAMS or tu in _IMPERIAL_MASS_GRAMS:
        from_grams = _grams_per_unit(fu)
        to_grams = _grams_per_unit(tu)
        if from_grams is None or not to_grams:
            return None
        return value * (from_grams / to_grams)
    f = _parse_unit(fu)
    t = _parse_unit(tu)
    if not f or not t:
        return None
    if f["num"]["base"] != t["num"]["base"]:
        return None
    fdb = f["den"]["base"] if f["den"] else None
    tdb = t["den"]["base"] if t["den"] else None
    if fdb != tdb:
        return None
    ff = _factor(f)
    tf = _factor(t)
    if ff is None or tf is None or tf == 0:
        return None
    return value * (ff / tf)

def convert_unit_with_conversions(value: float, from_unit: str, to_unit: str, conversions: dict | None = None) -> float | None:
    if value is None:
        return None
    fu = normalise_unit_string(from_unit)
    tu = normalise_unit_string(to_unit)
    if not fu or not tu:
        return None
    if fu == tu:
        return value
    si = convert_unit(value, fu, tu)
    if si is not None:
        return si
    if conversions:
        norm_conv = {}
        for k, v in conversions.items():
            nk = normalise_unit_string(k)
            if nk:
                norm_conv[nk] = v
        if fu in norm_conv:
            return value / norm_conv[fu]
    return None


def scale_norm_to_metric(norm_value: float | None, norm_unit: str | None,
                         metric_unit: str | None, conversions: dict | None = None) -> float | None:
    if norm_value is None:
        return None
    nu = normalise_unit_string(norm_unit)
    mu = normalise_unit_string(metric_unit)
    if not nu or not mu:
        return None
    if nu == mu:
        return norm_value
    si = convert_unit(norm_value, nu, mu)
    if si is not None:
        return si
    if conversions:
        norm_conv = {}
        for k, v in conversions.items():
            nk = normalise_unit_string(k)
            if nk:
                norm_conv[nk] = v
        if mu in norm_conv:
            return norm_value * norm_conv[mu]
    return None

def scale_norm_for_display(norm: dict, display_unit: str | None) -> dict:
    if not isinstance(norm, dict):
        return norm
    src_unit = norm.get("unit")
    if not display_unit or not src_unit or normalise_unit_string(src_unit) == normalise_unit_string(display_unit):
        return _attach_optimal_bounds(norm, src_unit)

    conversions = norm.get("conversions") if isinstance(norm.get("conversions"), dict) else None
    scaled_percentiles: dict[str, float | None] = {}
    p = norm.get("percentiles") or {}
    for k, v in p.items():
        if isinstance(v, (int, float)):
            scaled = scale_norm_to_metric(float(v), src_unit, display_unit, conversions)
            scaled_percentiles[k] = scaled
        else:
            scaled_percentiles[k] = v

    out = dict(norm)
    if any(v is not None for v in scaled_percentiles.values()):
        out["percentiles"] = scaled_percentiles
        out["unit"] = display_unit
        return _attach_optimal_bounds(out, display_unit, conversions=conversions, source_unit=src_unit)
    return _attach_optimal_bounds(norm, src_unit)


def _attach_optimal_bounds(norm: dict, value_unit: str | None,
                           conversions: dict | None = None,
                           source_unit: str | None = None) -> dict:
    out = dict(norm)
    parsed = parse_optimal_range(norm.get("optimal_range"))
    if not parsed:
        out.setdefault("optimal_lo", None)
        out.setdefault("optimal_hi", None)
        return out
    lo, hi = parsed
    if source_unit and value_unit and normalise_unit_string(source_unit) != normalise_unit_string(value_unit):
        if lo is not None:
            lo = scale_norm_to_metric(lo, source_unit, value_unit, conversions)
        if hi is not None:
            hi = scale_norm_to_metric(hi, source_unit, value_unit, conversions)
    out["optimal_lo"] = lo
    out["optimal_hi"] = hi
    return out