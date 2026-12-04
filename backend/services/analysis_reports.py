import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.analysis_common import check_cooldown
from services.llm_service import LLMTask
from models.document import HealthDocument
from models.health_record import SupplementStack, SupplementResearch, MedicationStack, DiagnosisList
from models.report import HealthReport
from services.document_ingest import create_generated_document
from services.progress_hub import ProgressTracker, make_group_key, make_llm_activity_callback, make_thinking_callback, make_tool_start_callback
from services.health_utils import normalise_name, research_records_map
from services.chat_tool_loop import run_tool_loop
from services.chat_tools import register_tool

_FENCED_RE = re.compile(r"^```[\w-]*\s*\n(.*?)\n?```$", re.DOTALL)

REPORT_TYPES: dict[str, dict[str, str]] = {
    "doctor_visit": {
        "label": "Doctor Visit Summary",
        "icon": "Stethoscope",
        "hint": "GP appointment summary with concerns, labs, and questions",
        "cooldown_days": 30,
        "dashboard_section": None,
        "requires_any": ["metrics", "lab_results", "gp_notes", "imaging", "discharge_summary", "appointment", "supplements", "medications", "diagnoses"],
        "focus": """You are preparing a DOCTOR VISIT SUMMARY for the user to bring to their GP or specialist.

SCOPE: Everything relevant — current supplements/medications, abnormal lab results, key metric trends over the last 3-6 months, and especially recent concerns the user has discussed in chat conversations.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN — this will be printed or emailed to a healthcare provider. Use ## sections, bullet lists, and **bold** for key findings.

STRUCTURE:
1. **Patient Summary** — 2-3 sentences on the user's overall health profile
2. **Current Supplements & Medications** — table format (name, dose, status, started)
3. **Key Concerns** — what the user has been worried about recently (from chat), what they should bring up
4. **Lab Results** — abnormal or trending biomarkers with reference ranges if known
5. **Metric Trends** — sleep, heart, activity, body metrics with direction (improving/stable/worsening)
6. **Questions for Doctor** — 3-5 specific, well-formulated questions based on the data
7. **Disclaimer** — "This summary is AI-generated and not a substitute for professional medical judgment."

Be CALIBRATED. Don't dramatize minor fluctuations. Flag real signals. If data is sparse, say so. This is a professional document for a time-pressured consultation — make every line count.""",
    },
    "specialist_referral": {
        "label": "Specialist Referral",
        "icon": "UserRound",
        "hint": "Focused referral packet for a specific specialty",
        "cooldown_days": 60,
        "dashboard_section": None,
        "requires_any": ["metrics", "lab_results", "gp_notes", "imaging", "discharge_summary", "appointment", "supplements", "medications", "diagnoses"],
        "focus": """You are preparing a SPECIALIST REFERRAL packet. The user will specify the specialty (e.g., cardiologist, endocrinologist, sleep specialist, neurologist, rheumatologist, gastroenterologist).

FILTER YOUR FOCUS to the metrics, labs, and documents relevant to that specialty. A cardiologist doesn't need sleep stage breakdowns. A sleep specialist doesn't need liver enzymes.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN — this will be printed or given to the specialist.

STRUCTURE:
1. **Referral Context** — 2 sentences: why this specialty, what the user wants evaluated
2. **Relevant History** — timeline of relevant symptoms, diagnoses, or concerns from documents and chat
3. **Current Stack** — only supplements/medications relevant to this specialty
4. **Specialty-Specific Metrics** — only the metrics this specialist cares about, with trends
5. **Relevant Labs** — only lab results this specialist would review
6. **Prior Treatments & Outcomes** — what's been tried, what's worked or hasn't
7. **Questions for Specialist** — 3-5 targeted questions
8. **Disclaimer** — "This referral summary is AI-generated."

Be SELECTIVE. Only include what's relevant to the specialty. A focused one-pager is more valuable than a data dump.""",
    },
    "annual_review": {
        "label": "Annual Health Review",
        "icon": "CalendarCheck",
        "hint": "Year-over-year health wrap-up across all metrics",
        "cooldown_days": 365,
        "dashboard_section": None,
        "requires": ["metrics"],
        "focus": """You are preparing an ANNUAL HEALTH REVIEW — like a "Spotify Wrapped" for the user's health over the past year.

SCOPE: Every metric category, all supplements, all labs, all documents. This is comprehensive and celebratory in tone — highlight progress, not just problems.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN.

STRUCTURE:
1. **Year in Review** — 3-4 sentence narrative summary of the year's health journey
2. **Metric Highlights** — for each major category (Heart, Sleep, Activity, Body, Labs), show:
   - Starting value → current value
   - Direction (improving/stable/worsening)
   - Notable events or changes
3. **Supplement Impact** — which supplements correlated with metric improvements
4. **Lab Work Summary** — biomarkers checked, key results, reference ranges
5. **Biggest Changes** — top 3 most significant health changes this year
6. **Goals for Next Year** — 3-5 evidence-informed suggestions
7. **Disclaimer** — standard AI disclaimer

Be POSITIVE but HONEST. Celebrate real wins. Don't sugarcoat concerning trends — frame them as actionable.""",
    },
    "supplement_report": {
        "label": "Supplement Effectiveness Report",
        "icon": "PillBottle",
        "hint": "Per-supplement effectiveness vs research and metrics",
        "cooldown_days": 60,
        "dashboard_section": "supplements",
        "requires": ["supplements"],
        "focus": """You are preparing a SUPPLEMENT EFFECTIVENESS REPORT. For each supplement in the user's stack, evaluate the evidence of effectiveness using BOTH the scientific research AND the user's own health data.

This is the most rigorous report type — cross-reference every supplement against both external research and internal metrics.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN.

STRUCTURE:
1. **Stack Overview** — table of all supplements with brand, form, dose, quantity, frequency, purchase date, start date, and research rating
2. **Per-Supplement Analysis** — for each active supplement:
   - Research rating (Strong/Moderate/Limited/Insufficient)
   - What the science says (1-2 sentences from research)
   - Personal data correlation: before/after metrics that are relevant, any observable changes
   - Verdict: "Evidence-aligned" / "No detectable signal" / "Insufficient data to assess"
3. **Combination Notes** — any known synergies or interactions in the current stack
4. **Suggested Adjustments** — based on both research and personal data, any supplements to consider adding, adjusting dose, or discontinuing
5. **Disclaimer** — "This report combines scientific research with personal health data. Consult a healthcare provider before making changes to your supplement regimen."

Be RUTHLESSLY HONEST. If a supplement has Insufficient research AND no detectable personal benefit, say so clearly. The user is paying for this analysis — don't waste their money on ineffective supplements.""",
    },
    "medication_report": {
        "label": "Medication Effectiveness Report",
        "icon": "PillBottle",
        "hint": "Per-medication evidence quality, personal data correlation, and interaction analysis",
        "cooldown_days": 90,
        "dashboard_section": "medications",
        "requires": ["medications"],
        "focus": """You are preparing a MEDICATION EFFECTIVENESS REPORT. For each medication in the user's list, evaluate the evidence of effectiveness using BOTH the scientific research AND the user's own health data correlations.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN.

STRUCTURE:
1. **Medication Overview** — table of all medications with name, dose, frequency, duration, prescriber, reason, and research rating
2. **Per-Medication Analysis** — for each active medication:
   - Research rating (Strong/Moderate/Limited/Insufficient)
   - What the clinical evidence says
   - Personal data correlation: before/after metrics relevant to the indication
   - Verdict: "Evidence-aligned" / "No detectable signal" / "Insufficient data to assess"
3. **Interaction Analysis** — drug-drug, drug-supplement interactions
4. **Polypharmacy Assessment** — if 4+ concurrent medications, flag risks
5. **Alignment with Diagnoses** — which medications map to which conditions, any gaps
6. **Disclaimer** — "This report combines scientific research with personal health data. Consult a healthcare provider before making changes to your medication regimen."

Be HONEST about evidence quality. Flag medications with weak evidence. Highlight when the user's own data doesn't show expected benefits.""",
    },
    "condition_summary": {
        "label": "Condition Summary",
        "icon": "Stethoscope",
        "hint": "Diagnosis overview with treatment coverage, comorbidity analysis, and management gaps",
        "cooldown_days": 90,
        "dashboard_section": "diagnoses",
        "requires": ["diagnoses"],
        "focus": """You are preparing a CONDITION SUMMARY. Provide a clear overview of all tracked diagnoses, their research context, treatment coverage, and management recommendations.

FORMAT YOUR OUTPUT AS CLEAN MARKDOWN.

STRUCTURE:
1. **Condition Overview** — table of all diagnoses with status, severity, diagnosed date, and research quality
2. **Per-Condition Analysis** — for each diagnosis:
   - Pathophysiology summary (from research)
   - Standard treatment guidelines
   - Current treatment coverage (which medications/supplements address this)
   - Relevant biomarker trends
   - Management gaps
3. **Comorbidity Map** — how conditions relate to and compound each other
4. **Treatment Gaps** — conditions without adequate tracked treatment
5. **Monitoring Recommendations** — specific tests, specialist referrals, or metrics to track
6. **Disclaimer** — "This summary is AI-generated and not a substitute for professional medical judgment."

Be clinically precise. Use standard medical terminology. Flag diagnostic uncertainty where guidelines differ.""",
    },
    "emergency_card": {
        "label": "Emergency Card",
        "icon": "CircleAlert",
        "hint": "One-page critical info: conditions, allergies, meds",
        "cooldown_days": 1,
        "dashboard_section": None,
        "requires_any": ["supplements", "medications", "diagnoses"],
        "focus": "",
    },
}

def _build_report_system_prompt(type_config: dict, specialty_hint: str = "") -> str:
    return f"""You are a health analytics assistant preparing a {type_config['label']}.

You have access to the user's complete health database through tools. Use them systematically:
- query_metric_types FIRST to see what data exists
- query_metrics with ALL relevant types in ONE call
- query_chat_history to see recent chat topics and concerns
- query_chat_history to read full conversation content if relevant
- query_tracked (kind='supplements'), query_documents — call each ONCE
- admin_records(action="describe") if you need to understand any schema

{type_config['focus']}{specialty_hint}

CRITICAL RULES:
- Output CLEAN MARKDOWN with ## sections. No JSON wrapping, no code fences.
- This is EXTERNAL-FACING — professional tone, no casual language.
- Be concise. A doctor has 15 minutes. Make every section scannable.
- Tables use markdown table syntax (| col | col |).
- If data is missing for a section, write "No data available" rather than fabricating.
- NEVER invent lab values, reference ranges, or diagnoses.
- Always include a disclaimer.
- After 3-4 rounds of data gathering, compile the final report."""

async def generate_report(
    report_type: str,
    user_id: str,
    db: AsyncSession,
    specialty: str | None = None,
    on_thinking=None,
    on_tool_start=None,
    on_llm_activity=None,
) -> dict[str, Any]:

    type_config = REPORT_TYPES[report_type]

    if report_type == "emergency_card":
        return await _build_emergency_card(user_id, db)

    specialty_hint = ""
    if specialty:
        specialty_hint = f"\nThe user has selected the specialty: **{specialty}**. Focus ONLY on data relevant to this specialty. Filter ruthlessly."

    system_prompt = _build_report_system_prompt(type_config, specialty_hint)

    user_message = f"Prepare a {type_config['label']} for my health data. Use the available tools to gather all relevant information, then compile a clean markdown report."

    initial_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]

    result = await run_tool_loop(
        system_prompt=system_prompt,
        initial_messages=initial_messages,
        spec="LLM_ANALYSIS",
        user_id=user_id,
        db=db,
        task=LLMTask.REPORTS_GENERATE.value,
        on_thinking=on_thinking,
        on_tool_start=on_tool_start,
        on_llm_activity=on_llm_activity,
    )

    content_md = (result.get("final_text") or "").strip()
    fenced = _FENCED_RE.match(content_md)
    if fenced:
        content_md = fenced.group(1).strip()
    if not content_md:
        raise ValueError(f"{type_config['label']} generation returned no content")

    return {
        "report_type": report_type,
        "title": type_config["label"],
        "content_md": content_md,
        "tool_calls": [c["name"] for c in result["tool_calls"]],
    }

async def _build_emergency_card(user_id: str, db: AsyncSession) -> dict[str, Any]:
    active_supps = (await db.execute(
        select(SupplementStack).where(
            SupplementStack.user_id == user_id,
            SupplementStack.stopped_at.is_(None),
        )
    )).scalars().all()

    supp_keys = {s.id: s.canonical_key or normalise_name(s.canonical_name or s.supplement_name) for s in active_supps}
    research_map = await research_records_map(db, SupplementResearch, supp_keys.values())
    supp_lines = []
    for s in active_supps:
        research = research_map.get(supp_keys[s.id])
        dose = f"{float(s.dose_mg)}mg" if s.dose_mg else "—"
        freq = s.frequency or "—"
        rating = (research.scientific_rating if research else None) or "—"
        supp_lines.append(f"| {s.supplement_name} | {dose} | {freq} | {rating} |")

    supp_table = "\n".join(supp_lines) if supp_lines else "| — | — | — | — |"

    active_meds = (await db.execute(
        select(MedicationStack).where(
            MedicationStack.user_id == user_id,
            MedicationStack.stopped_at.is_(None),
        )
    )).scalars().all()

    med_lines = []
    for m in active_meds:
        dose = f"{float(m.dose_mg)}mg" if m.dose_mg else "—"
        freq = m.frequency or "—"
        reason = m.reason or "—"
        med_lines.append(f"| {m.medication_name} | {dose} | {freq} | {reason} |")

    med_table = "\n".join(med_lines) if med_lines else "| — | — | — | — |"

    all_diags = (await db.execute(
        select(DiagnosisList).where(DiagnosisList.user_id == user_id)
    )).scalars().all()

    diag_lines = []
    for d in all_diags:
        status = d.status or "—"
        severity = d.severity or "—"
        diag_lines.append(f"| {d.diagnosis_name} | {status} | {severity} |")

    diag_table = "\n".join(diag_lines) if diag_lines else "| — | — | — |"

    latest_docs = (await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type.in_(["lab_results", "gp_notes", "discharge_summary"]),
        ).order_by(HealthDocument.recorded_at.desc()).limit(10)
    )).scalars().all()

    conditions = []
    allergies = []
    blood_type = "Unknown"
    for d in latest_docs:
        ext = d.extracted_data or {}
        extracted = ext.get("extracted") or {}
        for diag in extracted.get("diagnoses") or []:
            if isinstance(diag, dict) and diag.get("status") == "active":
                condition = diag.get("name") or diag.get("condition")
                if condition:
                    conditions.append(str(condition))
        for allergy in extracted.get("allergies") or []:
            if isinstance(allergy, str):
                allergies.append(allergy)
            elif isinstance(allergy, dict):
                allergies.append(allergy.get("name") or allergy.get("substance") or str(allergy))
        for lab in extracted.get("metrics") or []:
            if not isinstance(lab, dict):
                continue
            if blood_type == "Unknown" and str(lab.get("name") or "").lower() in ("blood type", "blood_type", "abo", "abo_group"):
                blood_type = lab.get("value") or "Unknown"

    conditions_str = ", ".join(set(conditions)) if conditions else "None recorded"
    allergies_str = ", ".join(set(allergies)) if allergies else "None recorded"

    content_md = f"""# Emergency Health Card

## Personal Information
**Blood Type:** {blood_type}

## Active Conditions
{conditions_str}

## Known Allergies
{allergies_str}

## Current Medications
| Medication | Dose | Frequency | Reason |
|---|---|---|---|
{med_table}

## Current Supplements
| Supplement | Dose | Frequency | Evidence Rating |
|---|---|---|---|
{supp_table}

## Tracked Conditions
| Condition | Status | Severity |
|---|---|---|
{diag_table}

---
*Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d')}. Show this to emergency responders.*
"""

    return {
        "report_type": "emergency_card",
        "title": "Emergency Card",
        "content_md": content_md,
        "tool_calls": [],
    }

async def run_report_job(
    report_type: str,
    user_id: str,
    db: AsyncSession,
    specialty: str | None = None,
) -> tuple[dict[str, Any], HealthReport]:
    type_config = REPORT_TYPES[report_type]
    label = type_config["label"]
    tracker = ProgressTracker(
        user_id=user_id,
        job_id=f"report_{uuid.uuid4().hex[:8]}",
        job_type="report",
        title=label,
        group_key=make_group_key("task", "report"),
    )
    await tracker.started()
    async with tracker.guard():
        data = await generate_report(
            report_type=report_type,
            user_id=user_id,
            db=db,
            specialty=specialty,
            on_thinking=make_thinking_callback(tracker),
            on_tool_start=make_tool_start_callback(tracker),
            on_llm_activity=make_llm_activity_callback(tracker),
        )

        report = HealthReport(
            user_id=user_id,
            report_type=report_type,
            title=data["title"],
            content_md=data["content_md"],
            metadata_={"specialty": specialty} if specialty else None,
        )
        db.add(report)
        await db.flush()

        generated_at = datetime.now(timezone.utc)
        await create_generated_document(db,
            user_id=user_id,
            document_type="analysis_report",
            title=data["title"],
            extracted_data={
                "document_category": "analysis_report",
                "report_type": report_type,
                "title": data["title"],
                "content_md": data["content_md"],
                "raw_summary": data["title"],
                "_report_id": str(report.id),
            },
            content_md=data["content_md"],
            raw_notes=f"{label} generated on {generated_at.strftime('%Y-%m-%d %H:%M')}",
            recorded_at=generated_at,
        )
        await db.commit()
        await db.refresh(report)

        await tracker.completed({
            "report_type": report_type,
            "report_id": str(report.id),
            "message": f"{label} ready",
        }, stage=f"{label} ready")
    return data, report

async def _create_report(args: dict, user_id: str, db: AsyncSession) -> dict:
    report_type = args.get("report_type") or "doctor_visit"
    if report_type not in REPORT_TYPES:
        raise ValueError(f"Unknown report_type: {report_type}. Valid: {', '.join(REPORT_TYPES)}")
    type_config = REPORT_TYPES[report_type]

    if not args.get("force"):
        status = await check_cooldown(
            db, user_id, "report", report_type,
            int(type_config.get("cooldown_days", 90)),
        )
        if status.blocked:
            return {
                "status": "cooldown_active",
                "message": (
                    f"'{type_config['label']}' was generated {status.days_remaining} day(s) ago "
                    f"(cooldown {status.cooldown_days} days). Call query_reports to surface the existing one, "
                    f"or pass force=true if the user explicitly asks for a fresh report."
                ),
                "cooldown": status.to_dict(),
                "report_type": report_type,
            }

    data, report = await run_report_job(report_type, user_id, db, args.get("specialty"))
    return {
        "report_id": str(report.id),
        "report_type": report_type,
        "title": data["title"],
        "content_md": data["content_md"],
    }

register_tool("generate_report", _create_report)