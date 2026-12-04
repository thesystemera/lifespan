from collections import defaultdict
from datetime import tzinfo
from typing import Any

from services.health_utils import normalise_name
from services.metric_rows import metric_row_attr, metric_row_to_dict
from services.metric_normalizer import normalize_metrics_data

_FLAG_WEIGHT = {
    "normal": 1.0,
    "high": 0.5,
    "low": 0.5,
    "critical": 0.0,
}

def score_label(pct: float | None) -> str:
    if pct is None:
        return "No data"
    if pct >= 80:
        return "Strong"
    if pct >= 60:
        return "Good"
    if pct >= 40:
        return "Mixed"
    if pct >= 20:
        return "Watch"
    return "Concern"

def metric_rows_to_output(rows: list[tuple]) -> list[dict[str, Any]]:
    return [metric_row_to_dict(row) for row in rows]

def vitals_score_from_rows(rows: list[tuple], norms: dict | None = None, tz: tzinfo | None = None) -> dict[str, Any]:
    if not rows:
        return {"score": None, "contributors": 0, "label": score_label(None)}

    normalized = normalize_metrics_data(rows, smooth_days=14, norms=norms, tz=tz)
    composite = normalized.get("composite") or []
    if not composite:
        return {"score": None, "contributors": len(set(metric_row_attr(r, "metric_type") for r in rows)), "label": score_label(None)}

    latest = composite[-1]
    return {
        "score": round(float(latest["score"]), 1),
        "contributors": int(latest.get("contributors") or 0),
        "label": score_label(float(latest["score"])),
    }

def labs_score_from_rows(rows: list[tuple]) -> dict[str, Any]:
    if not rows:
        return {"score": None, "marker_count": 0, "flagged_count": 0, "label": score_label(None), "panels": []}

    latest_per_type: dict[str, tuple] = {}
    for row in rows:
        metric_type = metric_row_attr(row, "metric_type")
        if metric_type not in latest_per_type:
            latest_per_type[metric_type] = row

    by_panel: dict[str, list[tuple]] = defaultdict(list)
    for row in latest_per_type.values():
        panel = (metric_row_attr(row, "record_metadata") or {}).get("panel") or "other"
        by_panel[panel].append(row)

    total_weight = 0.0
    total_count = 0
    flagged = 0
    panels_out: list[dict[str, Any]] = []

    for panel, items in sorted(by_panel.items()):
        p_weight = 0.0
        p_flagged = 0
        for item in items:
            flag = (metric_row_attr(item, "record_metadata") or {}).get("flag")
            w = _FLAG_WEIGHT.get(flag, 1.0) if flag else 1.0
            p_weight += w
            if flag in ("high", "low", "critical"):
                p_flagged += 1
        p_score = round((p_weight / len(items)) * 100, 1) if items else None
        panels_out.append({
            "panel": panel,
            "score": p_score,
            "marker_count": len(items),
            "flagged_count": p_flagged,
        })
        total_weight += p_weight
        total_count += len(items)
        flagged += p_flagged

    overall = round((total_weight / total_count) * 100, 1) if total_count else None
    return {
        "score": overall,
        "marker_count": total_count,
        "flagged_count": flagged,
        "label": score_label(overall),
        "panels": panels_out,
    }

def build_sources_from_rows(
    sources: dict[str, Any],
    metric_type_rows: list[tuple],
    doc_count_rows: list[tuple],
    recent_doc_rows: list[tuple],
    key_doc_rows: list[tuple],
    supp_rows: list[tuple],
    med_rows: list[tuple],
    diag_rows: list[tuple],
    email_rows: list[tuple],
    calendar_rows: list[tuple],
) -> dict[str, Any]:
    sources["metrics"]["types"] = [r[0] for r in metric_type_rows]

    by_cat: dict[str, int] = defaultdict(int)
    for document_type, count in doc_count_rows:
        by_cat[document_type or "other"] += count
    sources["documents"]["count"] = sum(by_cat.values())
    sources["documents"]["by_category"] = dict(by_cat)
    sources["documents"]["recent_dates"] = [
        recorded_at.isoformat() if recorded_at else None for recorded_at, in recent_doc_rows
    ]

    key_metrics = []
    for document_type, extracted in key_doc_rows:
        cat = document_type or "other"
        extracted = extracted if isinstance(extracted, dict) else {}
        for m in (extracted.get("metrics") or [])[:5]:
            if not isinstance(m, dict):
                continue
            key_metrics.append({
                "name": m.get("name"),
                "value": m.get("value"),
                "unit": m.get("unit"),
                "flag": m.get("flag"),
                "date": m.get("date"),
                "source_doc": cat,
            })
        for diag in (extracted.get("diagnoses") or [])[:3]:
            if not isinstance(diag, dict):
                continue
            key_metrics.append({
                "type": "diagnosis",
                "condition": diag.get("condition"),
                "status": diag.get("status"),
                "source_doc": cat,
            })
        for med in (extracted.get("medications") or [])[:3]:
            if not isinstance(med, dict):
                continue
            key_metrics.append({
                "type": "medication",
                "name": med.get("name"),
                "dosage": med.get("dosage"),
                "source_doc": cat,
            })
        if len(key_metrics) >= 15:
            break
    sources["documents"]["key_metrics"] = key_metrics[:15]

    supp_seen = set()
    supps_out = []
    for canonical_name, supplement_name, brand, form, dose_mg, frequency, quantity, purchase_date, started_at, stopped_at, notes in supp_rows:
        key = normalise_name(canonical_name or supplement_name)
        if stopped_at is None and key in supp_seen:
            continue
        if stopped_at is None:
            supp_seen.add(key)
        supps_out.append({
            "name": canonical_name or supplement_name,
            "brand": brand,
            "form": form,
            "dose_mg": float(dose_mg) if dose_mg else None,
            "frequency": frequency,
            "quantity": quantity,
            "purchase_date": purchase_date.isoformat() if purchase_date else None,
            "started_at": started_at.isoformat() if started_at else None,
            "stopped_at": stopped_at.isoformat() if stopped_at else None,
            "active": stopped_at is None,
            "notes": notes,
        })
    sources["supplements"]["count"] = len(supps_out)
    sources["supplements"]["all"] = supps_out

    meds_out = []
    for canonical_name, medication_name, brand, dose_mg, frequency, prescriber, reason, started_at, stopped_at in med_rows:
        meds_out.append({
            "name": canonical_name or medication_name,
            "brand": brand,
            "dose_mg": float(dose_mg) if dose_mg else None,
            "frequency": frequency,
            "prescriber": prescriber,
            "reason": reason,
            "started_at": started_at.isoformat() if started_at else None,
            "stopped_at": stopped_at.isoformat() if stopped_at else None,
            "active": stopped_at is None,
        })
    sources["medications"]["count"] = len(meds_out)
    sources["medications"]["all"] = meds_out

    diags_out = []
    for canonical_name, diagnosis_name, status, severity, diagnosed_at in diag_rows:
        diags_out.append({
            "name": canonical_name or diagnosis_name,
            "status": status,
            "severity": severity,
            "diagnosed_at": diagnosed_at.isoformat() if diagnosed_at else None,
        })
    sources["diagnoses"]["count"] = len(diags_out)
    sources["diagnoses"]["all"] = diags_out

    for ai_extracted, in email_rows:
        cat = ai_extracted.get("document_category", "other") if isinstance(ai_extracted, dict) else "other"
        sources["emails"]["extracted_categories"][cat] = sources["emails"]["extracted_categories"].get(cat, 0) + 1

    sources["calendar"]["recent"] = [
        {
            "title": title,
            "start_at": start_at.isoformat() if start_at else None,
            "event_type": event_type,
            "is_health_related": is_health_related,
        }
        for title, start_at, event_type, is_health_related in calendar_rows
    ]

    return sources