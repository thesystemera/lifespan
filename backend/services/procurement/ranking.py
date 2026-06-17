import math
import re
from dataclasses import dataclass
from typing import Any

from services.health_utils import normalise_name
from services.procurement.common import BAD_STOCK_WORDS, GOOD_STOCK_WORDS, coerce_float, coerce_int


@dataclass
class ProductCriteria:
    supplement_name: str
    canonical_name: str | None = None
    canonical_key: str | None = None
    aliases: tuple[str, ...] = ()
    requested_form: str | None = None
    target_dose_mg: float | None = None
    ranking_mode: str = "overall"
    locale: str = "US"


_FORM_PATTERNS = {
    "MK-7": ("mk-7", "mk7", "mk 7", "menaquinone-7", "menaquinone 7"),
    "MK-4": ("mk-4", "mk4", "mk 4", "menaquinone-4", "menaquinone 4"),
    "D3": ("d3", "cholecalciferol"),
    "D2": ("d2", "ergocalciferol"),
    "Glycinate": ("glycinate", "bisglycinate"),
    "Citrate": ("citrate",),
    "Malate": ("malate",),
    "Oxide": ("oxide",),
    "L-Threonate": ("l-threonate", "threonate", "magtein"),
    "Methylcobalamin": ("methylcobalamin", "methyl b12", "methyl-b12"),
    "Cyanocobalamin": ("cyanocobalamin",),
    "Ubiquinol": ("ubiquinol",),
    "Ubiquinone": ("ubiquinone",),
    "Palmitoylethanolamide": ("palmitoylethanolamide", "pea"),
}


_PRODUCT_FORMS = {
    "powder": ("powder",),
    "capsule": ("capsule", "capsules", "cap", "caps", "vcap", "vcaps"),
    "tablet": ("tablet", "tablets"),
    "softgel": ("softgel", "softgels"),
    "liquid": ("liquid", "drops", "spray"),
    "gummy": ("gummy", "gummies"),
}


_REVIEW_PRIOR_RATING = 4.2


_REVIEW_PRIOR_COUNT = 80


RANKING_MODES = ("overall", "best_value", "best_reviewed", "lowest_price", "relevance")
RANKING_MODE_PATTERN = "^(" + "|".join(RANKING_MODES) + ")$"


def rank_products(products: list[dict[str, Any]], criteria: ProductCriteria) -> list[dict[str, Any]]:
    mode = normalise_ranking_mode(criteria.ranking_mode)
    candidates = []
    price_key = "price_per_gram"
    for product in products:
        candidate = _base_candidate(product, criteria)
        candidates.append(candidate)
    if mode == "lowest_price":
        price_key = "price_amount"
    elif not any(candidate["value"].get(price_key) is not None for candidate in candidates):
        price_key = "price_per_serving"
    value_weight = _ranking_value_weight(mode)
    prices = [candidate["value"].get(price_key) for candidate in candidates if candidate["value"].get(price_key) is not None]
    if prices:
        low = min(prices)
        high = max(prices)
        for candidate in candidates:
            price = candidate["value"].get(price_key)
            if price is None:
                candidate["score"] -= 8
                candidate["warnings"].append("No comparable price/amount value could be parsed.")
            elif high == low:
                candidate["score"] += round(value_weight * 0.55, 2)
                candidate["reasons"].insert(0, "Tied for best parsed value in this catalog slice.")
            else:
                value_score = value_weight * ((high - price) / (high - low))
                candidate["score"] += value_score
                if price == low:
                    label = "sticker price" if price_key == "price_amount" else "gram" if price_key == "price_per_gram" else "serving"
                    candidate["reasons"].insert(0, f"Lowest parsed price per {label} in this catalog slice.")
    for candidate in candidates:
        _apply_ranking_mode_bonus(candidate, mode)
    for candidate in candidates:
        candidate["score"] = round(candidate["score"], 2)
        candidate["reason"] = _candidate_reason(candidate)
    candidates.sort(key=lambda item: item["score"], reverse=True)
    for index, candidate in enumerate(candidates, start=1):
        candidate["rank"] = index
    return candidates


def _base_candidate(product: dict[str, Any], criteria: ProductCriteria) -> dict[str, Any]:
    text = _product_text(product)
    score = 0.0
    reasons: list[str] = []
    warnings: list[str] = []
    canonical_key = normalise_name(criteria.canonical_key or criteria.canonical_name or criteria.supplement_name)
    identity_keys = _identity_keys(criteria, canonical_key)
    matched_key = next((key for key in identity_keys if key in text), None)
    token_coverage = max((_token_coverage(key, text) for key in identity_keys), default=0.0)
    name_matched = bool(matched_key) or token_coverage >= 0.5
    if matched_key:
        score += 44
        reasons.append(f"Title/label text matches {criteria.canonical_name or criteria.supplement_name}.")
    elif name_matched:
        score += 26 * token_coverage
        reasons.append("Most supplement name tokens are present in the product text.")
    else:
        score -= 46
        warnings.append("Weak supplement name match.")
    trap_penalty, trap_warning = _compound_trap_penalty(text, canonical_key)
    if trap_penalty:
        score -= trap_penalty
        warnings.append(trap_warning)

    requested_form_key = _normalise_form(criteria.requested_form)
    product_form_keys = _product_form_keys(product)
    requested_form_is_delivery = _is_delivery_form(criteria.requested_form)
    if requested_form_key and not requested_form_is_delivery:
        if requested_form_key in product_form_keys or requested_form_key in text.replace(" ", ""):
            score += 26
            reasons.append(f"Matches requested form: {criteria.requested_form}.")
        elif _wrong_form_conflict(requested_form_key, product_form_keys):
            score -= 48
            warnings.append(f"Conflicts with requested form: {criteria.requested_form}.")
        else:
            score -= 16
            warnings.append(f"Requested form not confirmed: {criteria.requested_form}.")

    target = criteria.target_dose_mg
    dose = product.get("dose_amount_mg")
    if target and dose:
        ratio = min(dose, target) / max(dose, target)
        score += 18 * ratio
        if ratio >= 0.8:
            reasons.append("Dose is close to the target dose.")
        elif ratio < 0.35:
            warnings.append("Parsed dose is far from the target dose.")
    elif target:
        warnings.append("No parseable dose for target-dose comparison.")

    availability = (product.get("availability") or "").lower()
    if any(word in availability for word in BAD_STOCK_WORDS):
        score -= 70
        warnings.append("Product appears unavailable.")
    elif any(word in availability for word in GOOD_STOCK_WORDS):
        score += 8
        reasons.append("Product appears available.")

    rating = product.get("rating")
    review_count = product.get("review_count")
    review_score = _bayesian_review_score(rating, review_count)
    review_confidence = _review_confidence(review_count)
    if review_score is not None:
        score += max(0.0, min(1.0, (review_score - 3.8) / 1.0)) * 14
        score += review_confidence * 8
        if review_score >= 4.45 and review_confidence >= 0.45:
            reasons.append("Strong review signal after confidence adjustment.")
    else:
        warnings.append("No parseable review score.")

    if _looks_like_bundle_or_complex(text, requested_form_key or canonical_key):
        score -= 6
        warnings.append("Looks like a blend, complex, or bundle; inspect the label before buying.")

    serving_count = product.get("serving_count")
    price = product.get("price_amount")
    price_per_serving = round(float(price) / serving_count, 4) if price is not None and serving_count else None
    dose_amount = product.get("dose_amount_mg")
    estimated_total_mg = _estimated_total_mg(product)
    price_per_mg = round(float(price) / estimated_total_mg, 8) if price is not None and estimated_total_mg else None
    price_per_gram = round(price_per_mg * 1000, 4) if price_per_mg is not None else None
    if estimated_total_mg:
        reasons.append("Total active amount could be estimated from the listing.")
    else:
        warnings.append("Total active amount could not be estimated from the listing.")

    return {
        "rank": None,
        "score": score,
        "product": product,
        "match": {
            "canonical_name": criteria.canonical_name,
            "canonical_key": criteria.canonical_key,
            "name_matched": name_matched,
            "matched_key": matched_key,
            "requested_form": criteria.requested_form,
            "requested_form_confirmed": bool(requested_form_key and not requested_form_is_delivery and (requested_form_key in product_form_keys or requested_form_key in text.replace(" ", ""))),
            "requested_form_is_delivery": requested_form_is_delivery,
            "product_forms": product.get("forms") or [],
            "product_form": product.get("product_form"),
            "target_dose_mg": criteria.target_dose_mg,
            "parsed_dose_mg": dose_amount,
        },
        "value": {
            "price_amount": price,
            "currency": product.get("currency"),
            "servings": serving_count,
            "serving_unit": product.get("serving_unit"),
            "price_per_serving": price_per_serving,
            "price_per_mg": price_per_mg,
            "price_per_gram": price_per_gram,
            "estimated_total_mg": estimated_total_mg,
            "review_score": review_score,
            "review_confidence": review_confidence,
        },
        "reasons": reasons,
        "warnings": warnings,
    }


def criteria_to_dict(criteria: ProductCriteria) -> dict[str, Any]:
    return {
        "supplement_name": criteria.supplement_name,
        "canonical_name": criteria.canonical_name,
        "canonical_key": criteria.canonical_key,
        "aliases": list(criteria.aliases or ()),
        "requested_form": criteria.requested_form,
        "target_dose_mg": criteria.target_dose_mg,
        "ranking_mode": normalise_ranking_mode(criteria.ranking_mode),
        "locale": criteria.locale,
    }


def _identity_keys(criteria: ProductCriteria, canonical_key: str) -> list[str]:
    keys = [canonical_key]
    for name in (criteria.supplement_name, *(criteria.aliases or ())):
        key = normalise_name(name or "")
        if key and key not in keys:
            keys.append(key)
    return [key for key in keys if key]


def _token_coverage(key: str, text: str) -> float:
    tokens = [t for t in key.split() if len(t) > 1]
    if not tokens:
        return 0.0
    hits = [t for t in tokens if t in text]
    return len(hits) / len(tokens)


def _product_text(product: dict[str, Any]) -> str:
    bits = [
        product.get("title"),
        product.get("brand"),
        product.get("product_form"),
        " ".join(product.get("forms") or []),
        " ".join(product.get("ingredients") or []),
        product.get("availability"),
    ]
    raw = product.get("raw_data") or {}
    if isinstance(raw, dict):
        bits.append(raw.get("text"))
    return normalise_name(" ".join(str(bit or "") for bit in bits))


def build_search_query(criteria: ProductCriteria) -> str:
    name = criteria.canonical_name or criteria.supplement_name
    parts = [name]
    form_key = _normalise_form(criteria.requested_form)
    if form_key and not _is_delivery_form(criteria.requested_form) and form_key not in _normalise_form(name):
        parts.append(criteria.requested_form)
    return " ".join(part for part in parts if part)


def _normalise_form(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _product_form_keys(product: dict[str, Any]) -> set[str]:
    values = [*(product.get("forms") or []), product.get("product_form")]
    return {_normalise_form(value) for value in values if value}


def _is_delivery_form(value: str | None) -> bool:
    key = _normalise_form(value)
    if not key:
        return False
    delivery_keys = {_normalise_form(label) for label in _PRODUCT_FORMS}
    for patterns in _PRODUCT_FORMS.values():
        delivery_keys.update(_normalise_form(pattern) for pattern in patterns)
    return key in delivery_keys


def _compound_trap_penalty(text: str, canonical_key: str) -> tuple[int, str]:
    if canonical_key == "glycine" and "glycinate" in text:
        return 34, "Looks like a glycinate compound rather than standalone glycine."
    if canonical_key in {"vitamin c", "ascorbic acid"} and "complex" in text and "ascorbic" not in text and "vitamin c" not in text:
        return 18, "Looks like a broad complex rather than a clear vitamin C listing."
    return 0, ""


def _bayesian_review_score(rating: Any, review_count: Any) -> float | None:
    rating_value = coerce_float(rating)
    if rating_value is None:
        return None
    count = max(0, coerce_int(review_count) or 0)
    score = ((rating_value * count) + (_REVIEW_PRIOR_RATING * _REVIEW_PRIOR_COUNT)) / (count + _REVIEW_PRIOR_COUNT)
    return round(score, 3)


def _review_confidence(review_count: Any) -> float:
    count = max(0, coerce_int(review_count) or 0)
    if count <= 0:
        return 0.0
    return round(min(1.0, math.log10(count + 1) / 4.0), 3)


def normalise_ranking_mode(value: str | None) -> str:
    mode = normalise_name(value or "overall").replace(" ", "_")
    return mode if mode in RANKING_MODES else "overall"


def _ranking_value_weight(mode: str) -> float:
    return {
        "overall": 42.0,
        "best_value": 72.0,
        "best_reviewed": 18.0,
        "lowest_price": 54.0,
        "relevance": 16.0,
    }.get(mode, 42.0)


def _apply_ranking_mode_bonus(candidate: dict[str, Any], mode: str):
    value = candidate.get("value") or {}
    match = candidate.get("match") or {}
    if mode == "best_reviewed":
        review_score = coerce_float(value.get("review_score"))
        confidence = coerce_float(value.get("review_confidence")) or 0
        if review_score is not None:
            candidate["score"] += max(0.0, review_score - 3.5) * 24 + confidence * 18
            candidate["reasons"].insert(0, "Prioritised by review quality and review count confidence.")
    elif mode == "best_value":
        if value.get("price_per_gram") is not None:
            candidate["reasons"].insert(0, "Prioritised by parsed price per gram of active amount.")
    elif mode == "lowest_price":
        if value.get("price_amount") is not None:
            candidate["reasons"].insert(0, "Prioritised by lowest listed price.")
    elif mode == "relevance":
        if match.get("canonical_name"):
            candidate["score"] += 18
            candidate["reasons"].insert(0, "Prioritised by supplement label relevance.")


def _estimated_total_mg(product: dict[str, Any]) -> float | None:
    serving_count = coerce_int(product.get("serving_count"))
    dose_amount = coerce_float(product.get("dose_amount_mg"))
    if serving_count and dose_amount:
        return round(serving_count * dose_amount, 4)
    if product.get("product_form") == "powder" and dose_amount:
        return round(dose_amount, 4)
    return None


def _wrong_form_conflict(requested_form_key: str, product_form_keys: set[str]) -> bool:
    conflicts = {
        "mk7": {"mk4"},
        "mk4": {"mk7"},
        "glycinate": {"oxide"},
        "bisglycinate": {"oxide"},
        "methylcobalamin": {"cyanocobalamin"},
        "cyanocobalamin": {"methylcobalamin"},
    }
    return bool(conflicts.get(requested_form_key, set()) & product_form_keys)


def _looks_like_bundle_or_complex(text: str, requested_form_key: str) -> bool:
    if not requested_form_key:
        return False
    return any(word in text for word in (" complex", " blend", " bundle", " multi ", " with "))


def _candidate_reason(candidate: dict[str, Any]) -> str:
    reasons = candidate.get("reasons") or []
    warnings = candidate.get("warnings") or []
    if reasons:
        return " ".join(reasons[:2])
    if warnings:
        return warnings[0]
    return "Ranked from parsed price, serving, stock, rating, and label match data."


def candidate_to_public(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "rank": candidate.get("rank"),
        "score": candidate.get("score"),
        "product": _product_dict_to_public(candidate.get("product") or {}),
        "match": candidate.get("match") or {},
        "value": candidate.get("value") or {},
        "reasons": candidate.get("reasons") or [],
        "warnings": candidate.get("warnings") or [],
        "reason": candidate.get("reason"),
    }


def _product_dict_to_public(product: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in product.items()
        if key not in {"raw_data", "detail_data"}
    }


def ranking_snapshot_to_public(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(snapshot, dict):
        return snapshot
    if "product" not in snapshot:
        return snapshot
    return candidate_to_public(snapshot)


def parse_product_form(text: str) -> str | None:
    clean = text.lower()
    for label, patterns in _PRODUCT_FORMS.items():
        if any(re.search(rf"\b{re.escape(pattern)}\b", clean) for pattern in patterns):
            return label
    return None


def extract_forms(text: str) -> list[str]:
    clean = text.lower()
    compact = normalise_name(text).replace(" ", "")
    forms = []
    for label, patterns in _FORM_PATTERNS.items():
        for pattern in patterns:
            pattern_key = normalise_name(pattern).replace(" ", "")
            if pattern.lower() in clean or (pattern_key and pattern_key in compact):
                forms.append(label)
                break
    return sorted(set(forms))


def extract_ingredient_hints(text: str) -> list[str]:
    forms = extract_forms(text)
    return forms[:]
