from datetime import datetime, timezone

from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from core.row_fetch import fetch_all_tuples
from models.document import HealthDocument
from models.health_record import HealthMetric, SupplementStack
from models.integration import UserIntegration
from models.report import HealthReport
from services.health_utils import get_user_demographics, normalise_name, parse_iso_date, research_records_map, suggest_ratings_map
from services.tracked_domains import TRACKED_DOMAINS

def _low_confidence(raw: str | None) -> bool:
    if raw is None:
        return False
    try:
        return float(raw) < 0.5
    except (TypeError, ValueError):
        return False

async def build_nuggets(user_id: str, db: AsyncSession) -> dict:
    now = datetime.now(timezone.utc)
    nuggets = []

    lab_docs = await fetch_all_tuples(
        await db.execute(
            select(
                HealthDocument.document_type,
                HealthDocument.extracted_data["document_category"].astext,
                HealthDocument.extracted_data["document_date"].astext,
                HealthDocument.extracted_data["follow_up_required"].astext,
                HealthDocument.extracted_data["confidence"].astext,
                HealthDocument.recorded_at,
                HealthDocument.created_at,
            )
            .where(HealthDocument.user_id == user_id)
            .order_by(HealthDocument.recorded_at.desc())
        )
    )

    def _lab_date(doc):
        raw = doc[2]
        if raw:
            try:
                return parse_iso_date(raw)
            except (ValueError, TypeError):
                pass
        return doc[5]

    last_lab = None
    last_lab_date = None
    for d in lab_docs:
        cat = d[1] or d[0] or ""
        if cat == "lab_results":
            d_date = _lab_date(d)
            if d_date and (last_lab_date is None or d_date > last_lab_date):
                last_lab = d
                last_lab_date = d_date

    if last_lab and last_lab_date:
        months = max(0, (now - last_lab_date).days // 30)
        if months == 0:
            nuggets.append({"icon": "labs", "key": "Your last lab results were this month", "detail": "you're up to date."})
        elif months <= 6:
            nuggets.append({"icon": "labs", "key": f"Your last lab results were {months} month{'s' if months > 1 else ''} ago."})
        else:
            nuggets.append({"icon": "labs", "key": f"Your last lab results were {months} months ago", "detail": "consider scheduling a follow-up panel."})
    else:
        nuggets.append({"icon": "labs", "key": "No lab results found.", "detail": "Upload blood work to track biomarkers over time."})

    latest_flags = await fetch_all_tuples(await db.execute(
        select(
            HealthMetric.metric_type,
            HealthMetric.record_metadata["flag"].astext,
            HealthMetric.recorded_at,
        )
        .where(
            HealthMetric.user_id == user_id,
            HealthMetric.record_metadata["flag"].astext.isnot(None),
        )
        .order_by(HealthMetric.metric_type, HealthMetric.recorded_at.desc())
        .distinct(HealthMetric.metric_type)
    ))
    flagged_metrics = sorted(
        (m for m in latest_flags if m[1] in ("high", "low", "critical")),
        key=lambda m: m[2],
        reverse=True,
    )[:5]

    if flagged_metrics:
        items = []
        for m in flagged_metrics:
            flag = m[1]
            name = m[0].replace("_", " ").title()
            items.append(f"{name} ({flag})")
        if len(flagged_metrics) == 1:
            nuggets.append({"icon": "labs", "key": "1 biomarker out of range", "detail": f"{items[0]}."})
        else:
            nuggets.append({"icon": "labs", "key": f"{len(flagged_metrics)} biomarkers out of range", "detail": f"{', '.join(items)}."})

    follow_up_count = sum(1 for d in lab_docs if d[3] == "true")
    if follow_up_count:
        nuggets.append({"icon": "documents", "key": f"{follow_up_count} document{'s' if follow_up_count > 1 else ''} ha{'ve' if follow_up_count > 1 else 's'} follow-up actions pending."})

    supp_gap_count = (await db.execute(
        select(func.count()).select_from(SupplementStack).where(
            SupplementStack.user_id == user_id,
            SupplementStack.stopped_at.is_(None),
            or_(
                SupplementStack.form.is_(None),
                SupplementStack.dose_mg.is_(None),
            )
        )
    )).scalar() or 0

    doc_gap_count = sum(1 for d in lab_docs if _low_confidence(d[4]))

    total_gaps = supp_gap_count + doc_gap_count
    if total_gaps:
        parts = []
        if supp_gap_count:
            parts.append(f"{supp_gap_count} supplement{'s' if supp_gap_count > 1 else ''} missing details")
        if doc_gap_count:
            parts.append(f"{doc_gap_count} document{'s' if doc_gap_count > 1 else ''} with low confidence")
        nuggets.append({"icon": "documents", "key": f"{total_gaps} data gap{'s' if total_gaps > 1 else ''} found", "detail": ", ".join(parts) + "."})

    _EMPTY_MESSAGES = {
        "supplements": ("No supplements tracked.", "Add your stack to see evidence ratings."),
        "medications": ("No medications tracked.", "Add your prescriptions to check for interactions and evidence quality."),
        "diagnoses": ("No conditions tracked.", "Add diagnoses to build your complete health picture."),
    }
    _LONGEST_ICONS = {"supplements": "stack", "medications": "medications"}

    for _kind, _domain in TRACKED_DOMAINS.items():
        _model = _domain["model"]
        _name_field = _domain["name_field"]
        _research_model = _domain["research"]["model"]
        _icon = _kind
        _empty_key, _empty_detail = _EMPTY_MESSAGES[_kind]

        _all_rows = (await db.execute(select(_model).where(_model.user_id == user_id))).scalars().all()
        _active = [r for r in _all_rows if _domain["active_py"](r)]

        if not _active:
            nuggets.append({"icon": _icon, "key": _empty_key, "detail": _empty_detail})
            continue

        _unique: dict[str, object] = {}
        for _row in _active:
            _unique.setdefault(_row.canonical_key or normalise_name(getattr(_row, _name_field)), _row)
        _unique_active = list(_unique.values())
        _research_map = await research_records_map(db, _research_model, _unique.keys())
        _researched = sum(1 for _ckey in _unique if _ckey in _research_map)
        _suggest_ratings = await suggest_ratings_map(db, _kind, {
            _ckey: [getattr(_row, _name_field), _row.canonical_name] for _ckey, _row in _unique.items()
            if not (_ckey in _research_map and _research_map[_ckey].scientific_rating)
        })
        _ratings = {
            _ckey: (_research_map[_ckey].scientific_rating if _ckey in _research_map and _research_map[_ckey].scientific_rating else _suggest_ratings.get(_ckey))
            for _ckey in _unique
        }
        _strong = sum(1 for _rating in _ratings.values() if _rating == "Strong")
        _suggested = len(_suggest_ratings)

        _noun = _domain["noun"]
        _parts = [f"{len(_unique_active)} active {_noun}{'s' if len(_unique_active) != 1 else ''}"]
        _extra = []
        if _researched:
            _extra.append(f"{_researched} researched")
        if _strong:
            _extra.append(f"{_strong} with strong evidence")
        if _suggested:
            _extra.append(f"{_suggested} rated from quick lookup")
        nuggets.append({"icon": _icon, "key": _parts[0], "detail": ", ".join(_extra) + "." if _extra else None})

        if _icon in _LONGEST_ICONS:
            _with_dates = [r for r in _unique_active if getattr(r, "started_at", None)]
            if _with_dates:
                _longest = max(_with_dates, key=lambda r: (now - r.started_at).days)
                _months_on = max(1, (now - _longest.started_at).days // 30)
                _longest_name = getattr(_longest, _name_field)
                nuggets.append({"icon": _LONGEST_ICONS[_icon], "key": f"Longest in stack: {_longest_name}", "detail": f"{_months_on} month{'s' if _months_on > 1 else ''} and counting."})

    reports = await fetch_all_tuples(await db.execute(
        select(HealthReport.title, HealthReport.created_at)
        .where(HealthReport.user_id == user_id)
        .order_by(HealthReport.created_at.desc())
    ))

    if reports:
        latest = reports[0]
        latest_date = f"{latest[1].strftime('%b')} {latest[1].day}" if latest[1] else ""
        suffix = f" ({latest_date})" if latest_date else ""
        nuggets.append({"icon": "reports", "key": f"{len(reports)} health report{'s' if len(reports) > 1 else ''}", "detail": f"latest: {latest[0]}{suffix}." if latest[0] else None})

    metric_agg = (await db.execute(
        select(
            func.min(HealthMetric.recorded_at).label("earliest"),
            func.max(HealthMetric.recorded_at).label("latest"),
            func.count().label("total"),
            func.count(func.distinct(HealthMetric.metric_type)).label("types"),
        ).where(HealthMetric.user_id == user_id)
    )).one_or_none()

    if metric_agg and metric_agg.total:
        days = max(1, (now - metric_agg.earliest).days)
        nuggets.append({
            "icon": "metrics",
            "key": f"{metric_agg.total:,} data points across {metric_agg.types} metric types",
            "detail": f"spanning {days:,} days."
        })
    else:
        nuggets.append({"icon": "metrics", "key": "No health metrics yet.", "detail": "Connect a wearable or upload health data to start tracking."})

    if lab_docs:
        last_doc = max(lab_docs, key=lambda d: d[6] or datetime.min.replace(tzinfo=timezone.utc))
        days_ago = max(0, (now - (last_doc[6] or now)).days)
        if days_ago == 0:
            ago = "today"
        elif days_ago == 1:
            ago = "yesterday"
        elif days_ago < 30:
            ago = f"{days_ago} days ago"
        else:
            weeks = days_ago // 7
            ago = f"{weeks} week{'s' if weeks > 1 else ''} ago"
        type_label = (last_doc[0] or "document").replace("_", " ").title()
        nuggets.append({"icon": "documents", "key": f"Last upload {ago}", "detail": f"{type_label}."})

    integrations = await fetch_all_tuples(await db.execute(
        select(UserIntegration.provider).where(
            UserIntegration.user_id == user_id,
            UserIntegration.is_active == True,
        )
    ))

    if integrations:
        names = [i[0].title() for i in integrations]
        nuggets.append({"icon": "integrations", "key": f"Connected to {', '.join(names)}."})
    else:
        nuggets.append({"icon": "integrations", "key": "No wearables connected.", "detail": "Link Fitbit, Oura, or Withings for automatic data sync."})

    doc_count = len(lab_docs)
    if doc_count:
        by_type = {}
        for d in lab_docs:
            t = d[0] or "other"
            by_type[t] = by_type.get(t, 0) + 1
        top_type = max(by_type, key=by_type.get)
        type_label = top_type.replace("_", " ").title()
        nuggets.append({"icon": "documents", "key": f"{doc_count} documents uploaded.", "detail": f"Most: {type_label} ({by_type[top_type]})."})

    demographics = await get_user_demographics(db, user_id)
    if demographics["missing"]:
        nuggets.append({"icon": "metrics", "key": "Add your age and sex", "detail": "to unlock population norms for your metrics."})

    return {"nuggets": nuggets, "generated_at": now.isoformat()}