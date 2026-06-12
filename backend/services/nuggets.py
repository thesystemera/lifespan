from datetime import datetime, timezone

from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from core.row_fetch import fetch_all_tuples
from models.document import HealthDocument
from models.health_record import (
    DiagnosisList,
    HealthMetric,
    MedicationStack,
    SupplementResearch,
    SupplementStack,
)
from models.integration import UserIntegration
from models.report import HealthReport
from services.health_utils import normalise_name
from services.research_medication import find_canonical as find_medication_canonical
from services.research_diagnosis import find_canonical as find_diagnosis_canonical

async def build_nuggets(user_id: str, db: AsyncSession) -> dict:
    now = datetime.now(timezone.utc)
    nuggets = []

    lab_docs = await fetch_all_tuples(
        await db.execute(
            select(
                HealthDocument.document_type,
                HealthDocument.extracted_data,
                HealthDocument.recorded_at,
                HealthDocument.created_at,
            )
            .where(HealthDocument.user_id == user_id)
            .order_by(HealthDocument.recorded_at.desc())
        )
    )

    def _lab_date(doc):
        raw = (doc[1] or {}).get("document_date")
        if raw and isinstance(raw, str):
            try:
                return datetime.fromisoformat(raw).replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                pass
        return doc[2]

    last_lab = None
    last_lab_date = None
    for d in lab_docs:
        cat = (d[1] or {}).get("document_category") or d[0] or ""
        if cat == "lab_results":
            d_date = _lab_date(d)
            if last_lab_date is None or d_date > last_lab_date:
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

    flagged_rows = await fetch_all_tuples(await db.execute(
        select(HealthMetric.metric_type, HealthMetric.record_metadata)
        .where(
            HealthMetric.user_id == user_id,
            HealthMetric.record_metadata["flag"].astext.in_(["high", "low", "critical"]),
        )
        .order_by(HealthMetric.recorded_at.desc())
        .limit(50)
    ))

    seen_types = set()
    flagged_metrics = []
    for m in flagged_rows:
        if m[0] not in seen_types:
            seen_types.add(m[0])
            flagged_metrics.append(m)
        if len(flagged_metrics) >= 5:
            break

    if flagged_metrics:
        items = []
        for m in flagged_metrics:
            flag = (m[1] or {}).get("flag", "abnormal")
            name = m[0].replace("_", " ").title()
            items.append(f"{name} ({flag})")
        if len(flagged_metrics) == 1:
            nuggets.append({"icon": "labs", "key": "1 biomarker out of range", "detail": f"{items[0]}."})
        else:
            nuggets.append({"icon": "labs", "key": f"{len(flagged_metrics)} biomarkers out of range", "detail": f"{', '.join(items)}."})

    follow_up_count = sum(
        1 for d in lab_docs
        if (d[1] or {}).get("follow_up_required") is True
    )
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

    doc_gap_count = sum(
        1 for d in lab_docs
        if (d[1] or {}).get("confidence", 1) is not None
        and (d[1] or {}).get("confidence", 1) < 0.5
    )

    total_gaps = supp_gap_count + doc_gap_count
    if total_gaps:
        parts = []
        if supp_gap_count:
            parts.append(f"{supp_gap_count} supplement{'s' if supp_gap_count > 1 else ''} missing details")
        if doc_gap_count:
            parts.append(f"{doc_gap_count} document{'s' if doc_gap_count > 1 else ''} with low confidence")
        nuggets.append({"icon": "documents", "key": f"{total_gaps} data gap{'s' if total_gaps > 1 else ''} found", "detail": ", ".join(parts) + "."})

    all_supps = await fetch_all_tuples(
        await db.execute(
            select(
                SupplementStack.canonical_name,
                SupplementStack.supplement_name,
                SupplementStack.stopped_at,
                SupplementStack.started_at,
            ).where(SupplementStack.user_id == user_id)
        )
    )

    active_by_key = {}
    for s in all_supps:
        if s[2]:
            continue
        key = normalise_name(s[0] or s[1])
        active_by_key.setdefault(key, s)
    active_supps = list(active_by_key.values())
    all_research = await fetch_all_tuples(
        await db.execute(select(
            SupplementResearch.canonical_name,
            SupplementResearch.aliases,
            SupplementResearch.scientific_rating,
        ))
    )

    strong = 0
    researched = 0
    for s in active_supps:
        rating = None
        for r in all_research:
            lookup = normalise_name(s[0] or s[1])
            if normalise_name(r[0]) == lookup:
                rating = r[2]
                break
            if any(normalise_name(a) == lookup for a in (r[1] or [])):
                rating = r[2]
                break
        if rating:
            researched += 1
            if rating == "Strong":
                strong += 1

    if active_supps:
        parts = [f"{len(active_supps)} active supplement{'s' if len(active_supps) != 1 else ''}"]
        extra = []
        if researched:
            extra.append(f"{researched} researched")
        if strong:
            extra.append(f"{strong} with strong evidence")
        nuggets.append({"icon": "supplements", "key": parts[0], "detail": ", ".join(extra) + "." if extra else None})
    else:
        nuggets.append({"icon": "supplements", "key": "No supplements tracked.", "detail": "Add your stack to see evidence ratings."})

    if active_supps:
        with_dates = [s for s in active_supps if s[3]]
        if with_dates:
            longest = max(with_dates, key=lambda s: (now - s[3]).days)
            months_on = max(1, (now - longest[3]).days // 30)
            nuggets.append({"icon": "stack", "key": f"Longest in stack: {longest[1]}", "detail": f"{months_on} month{'s' if months_on > 1 else ''} and counting."})

    all_meds = await fetch_all_tuples(
        await db.execute(
            select(
                MedicationStack.canonical_name,
                MedicationStack.medication_name,
                MedicationStack.stopped_at,
            ).where(MedicationStack.user_id == user_id)
        )
    )

    active_meds = [m for m in all_meds if not m[2]]
    if active_meds:
        researched_meds = 0
        for m in active_meds:
            r = await find_medication_canonical(db, m[0] or m[1])
            if r and r.scientific_rating:
                researched_meds += 1
        parts = [f"{len(active_meds)} active medication{'s' if len(active_meds) != 1 else ''}"]
        extra = []
        if researched_meds:
            extra.append(f"{researched_meds} researched")
        nuggets.append({"icon": "medications", "key": parts[0], "detail": ", ".join(extra) + "." if extra else None})
    else:
        nuggets.append({"icon": "medications", "key": "No medications tracked.", "detail": "Add your prescriptions to check for interactions and evidence quality."})

    all_diags = await fetch_all_tuples(await db.execute(
        select(
            DiagnosisList.canonical_name,
            DiagnosisList.diagnosis_name,
            DiagnosisList.status,
        ).where(DiagnosisList.user_id == user_id)
    ))

    active_diags = [d for d in all_diags if d[2] == "active"]
    if active_diags:
        researched_diags = 0
        for d in all_diags:
            r = await find_diagnosis_canonical(db, d[0] or d[1])
            if r:
                researched_diags += 1
        parts = [f"{len(all_diags)} tracked condition{'s' if len(all_diags) != 1 else ''}"]
        extra = []
        if len(active_diags) and len(active_diags) != len(all_diags):
            extra.append(f"{len(active_diags)} active")
        if researched_diags:
            extra.append(f"{researched_diags} researched")
        nuggets.append({"icon": "diagnoses", "key": parts[0], "detail": ", ".join(extra) + "." if extra else None})
    else:
        nuggets.append({"icon": "diagnoses", "key": "No conditions tracked.", "detail": "Add diagnoses to build your complete health picture."})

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
        last_doc = max(lab_docs, key=lambda d: d[3] or datetime.min.replace(tzinfo=timezone.utc))
        days_ago = max(0, (now - (last_doc[3] or now)).days)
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

    has_age = (await db.execute(
        select(HealthMetric.id).where(
            HealthMetric.user_id == user_id,
            HealthMetric.metric_type == "age",
        ).limit(1)
    )).first() is not None

    if not has_age:
        nuggets.append({"icon": "metrics", "key": "Add your age and sex", "detail": "to unlock population norms for your metrics."})

    return {"nuggets": nuggets, "generated_at": now.isoformat()}
