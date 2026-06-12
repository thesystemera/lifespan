# Insight & Report Freshness — Unified Cooldown System

## Problem

Nothing stops the user (or the AI) from generating the same insight or report back-to-back. Every request hits the LLM, burns tokens, and creates a duplicate row. The only guard is a blunt rate limiter.

A cardiovascular insight generated yesterday doesn't need regenerating today. But one generated 6 weeks ago — after new labs and a medication change — probably does.

This applies to both pathways: pressing a TriggerTile in the UI, and the AI calling `create_insight` / `create_report` during chat.

## Design

### Freshness window, not TTL

Nothing is auto-deleted. The window is a **cooldown** — "how recently was one of these generated?" If a non-deleted insight/report of the same type exists within its freshness window, generation is gated. The existing one is either returned directly or the user is prompted before spending LLM tokens on a duplicate.

Insights and reports are never deleted by the system. The user can delete them manually, which clears the cooldown immediately.

### Staleness from new data

Even within the freshness window, an insight is stale if new data arrived after it was generated. Compare the insight's `recorded_at` against `MAX(recorded_at)` from `HealthDocument` and `HealthMetric` for that user. New labs, new metrics, new wearables data → the old insight is out of date. Staleness always overrides freshness — if new data exists, allow regeneration.

### Two pathways, one check

```
TriggerTile → POST /analysis/insights → _check_insight_freshness() → generate or return existing
Chat AI → create_insight tool → _check_insight_freshness() → generate or tell AI "already exists"
Chat AI → create_report tool → _check_report_freshness() → generate or tell AI "already exists"
TriggerTile → POST /reports/generate → _check_report_freshness() → generate or return existing
```

The check functions live in `analysis_insights.py` and `analysis_reports.py` respectively. Both the REST endpoints and the chat tool handlers call the same function before the LLM loop.

### Force override

Every generation endpoint and tool accepts `force: true`. This bypasses the freshness check entirely. The UI exposes this as a "Regenerate" button on existing insights/reports. The AI can pass it when the user explicitly asks for a fresh one.

## Freshness windows

### Insights

| Type | Window | Reasoning |
|------|--------|-----------|
| `full` | 90 days | Comprehensive, expensive. Quarterly is plenty. |
| `sleep` | 7 days | Sleep patterns change week-to-week. |
| `supplement` | 14 days | Stack changes are slower. |
| `stack_protocol` | 30 days | Protocols don't change often. |
| `medication` | 30 days | Medication changes are infrequent. |
| `condition` | 60 days | Diagnoses evolve slowly. |
| `cardiovascular` | 30 days | Monthly check-in cadence. |
| `lab` | 14 days | Labs come in batches; biweekly is reasonable. |
| `population_norms` | 90 days | Population data doesn't change. |

### Reports

| Type | Window | Reasoning |
|------|--------|-----------|
| `doctor_visit` | 7 days | Fresh before each appointment. |
| `specialist_referral` | 7 days | Same — appointment-driven. |
| `annual_review` | 365 days | It's annual. |
| `supplement_report` | 14 days | Same cadence as supplement insight. |
| `medication_report` | 30 days | Same cadence as medication insight. |
| `condition_summary` | 60 days | Same cadence as condition insight. |
| `emergency_card` | 1 day | Always fresh — but it's DB-only, no LLM cost, so the window is just to prevent button-spam. |

## Behavior by pathway

### TriggerTile (REST endpoint)

```
POST /analysis/insights { insight_type: "cardiovascular" }

→ Check freshness: last cardiovascular insight was 3 days ago, window is 30 days.
→ Check staleness: no new metrics or documents since that insight.
→ Return 200 with { status: "fresh", existing_run_id: "...", generated_at: "...", message: "A Cardiovascular Check was generated 3 days ago. View existing?" }
```

If the user presses the tile again with `force: true`:
```
POST /analysis/insights { insight_type: "cardiovascular", force: true }
→ Skip freshness check. Generate.
```

The frontend TriggerTile already knows how to list existing insights. The 200 response with `status: "fresh"` lets it show the existing one instead of spinning up a new generation.

### Chat AI tool

```
AI calls create_insight({ insight_type: "cardiovascular" })

→ Check freshness: last cardiovascular was 3 days ago, window is 30 days.
→ Check staleness: no new data.
→ Return to AI:
  {
    "status": "fresh",
    "message": "A Cardiovascular Check insight already exists (generated 3 days ago). Show this to the user and ask if they want to view it or force a new one.",
    "existing_run_id": "...",
    "generated_at": "..."
  }
```

The AI sees `status: "fresh"` and presents the choice to the user: "You have a Cardiovascular Check from 3 days ago — want me to show that, or generate a fresh one?" If the user says generate a new one, the AI calls `create_insight` again with `force: true`.

If the AI calls with `force: true`:
```
→ Skip freshness check. Generate. Return the new insight.
```

### Staleness override

```
AI calls create_insight({ insight_type: "cardiovascular" })
→ Last cardiovascular was 3 days ago (window is 30).
→ But 5 new HealthMetric rows and 2 new lab documents arrived since then.
→ Staleness detected → proceed with generation. Return new insight.
```

The staleness check is invisible to callers — it just lets the generation through as if the window had expired.

## Implementation

### New config (`core/config.py`)

```python
INSIGHT_FRESHNESS_DAYS: dict = {
    "full": 90, "sleep": 7, "supplement": 14,
    "stack_protocol": 30, "medication": 30, "condition": 60,
    "cardiovascular": 30, "lab": 14, "population_norms": 90,
}
REPORT_FRESHNESS_DAYS: dict = {
    "doctor_visit": 7, "specialist_referral": 7, "annual_review": 365,
    "supplement_report": 14, "medication_report": 30,
    "condition_summary": 60, "emergency_card": 1,
}
```

### Shared check function (`services/analysis_insights.py`)

```python
async def check_insight_freshness(db, user_id, insight_type):
    """Returns {fresh: bool, existing_run_id, generated_at, age_days, stale_due_to_new_data}"""
    window_days = settings.INSIGHT_FRESHNESS_DAYS.get(insight_type, 30)
    cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)

    # Find the most recent non-deleted insight of this type
    existing = await db.execute(
        select(HealthDocument).where(
            HealthDocument.user_id == user_id,
            HealthDocument.document_type == "analysis_insight",
            HealthDocument.extracted_data["_insight_type"].astext == insight_type,
            HealthDocument.recorded_at >= cutoff,
        ).order_by(HealthDocument.recorded_at.desc()).limit(1)
    )
    doc = existing.scalar_one_or_none()
    if not doc:
        return {"fresh": True}

    # Check for new data since this insight was generated
    new_metrics = await db.scalar(
        select(func.count()).where(
            HealthMetric.user_id == user_id,
            HealthMetric.recorded_at > doc.recorded_at,
        )
    )
    new_docs = await db.scalar(
        select(func.count()).where(
            HealthDocument.user_id == user_id,
            HealthDocument.recorded_at > doc.recorded_at,
        )
    )
    stale = (new_metrics or 0) > 0 or (new_docs or 0) > 0

    return {
        "fresh": not stale,
        "existing_run_id": str(doc.id),
        "generated_at": doc.recorded_at.isoformat(),
        "age_days": (datetime.now(timezone.utc) - doc.recorded_at).days,
        "stale_due_to_new_data": stale,
        "new_metrics_count": new_metrics or 0,
        "new_documents_count": new_docs or 0,
    }
```

Same pattern for `check_report_freshness()` in `analysis_reports.py`, querying `HealthReport` instead of `HealthDocument`.

### REST endpoint changes

`POST /analysis/insights` gains a `force: bool = False` field. Before the LLM call:

```python
if not body.force:
    freshness = await check_insight_freshness(db, current_user.id, itype)
    if not freshness["fresh"]:
        return {
            "status": "fresh",
            "existing_run_id": freshness["existing_run_id"],
            "generated_at": freshness["generated_at"],
            "age_days": freshness["age_days"],
            "message": f"A {type_config['label']} was generated {freshness['age_days']} days ago.",
        }
# ... proceed with generation
```

Same for `POST /reports/generate`.

### Chat tool changes

`_create_insight` and `_create_report` gain `force: bool = False` in their tool schemas. Before generation:

```python
if not args.get("force"):
    freshness = await check_insight_freshness(db, user_id, args["insight_type"])
    if not freshness["fresh"]:
        return {
            "status": "fresh",
            "message": f"A {type_config['label']} insight already exists (generated {freshness['age_days']} days ago). Show this to the user and ask if they want to view it or force a new one.",
            "existing_run_id": freshness["existing_run_id"],
            "generated_at": freshness["generated_at"],
        }
# ... proceed with generation
```

### Tool schema updates

`create_insight` and `create_report` schemas get a `force` parameter:

```json
{
  "force": {
    "type": "boolean",
    "description": "Set to true to bypass the freshness check and force a new generation. Use when the user explicitly asks for a fresh insight/report despite having a recent one."
  }
}
```

The tool description mentions: "If a recent insight of this type already exists, you will receive a status: 'fresh' response with the existing insight details. Present this to the user — they can view it or ask you to force a new one."

### Frontend TriggerTile changes

TriggerTile already lists existing insights. On generate click:
- If the API returns `status: "fresh"`, show the existing insight instead of the progress bar. Add a small "Regenerate" link below.
- The "Regenerate" link sends `force: true`.

## Longitudinal continuity — referencing previous insights

When a new insight is generated (freshness window expired, new data arrived, or user forced it), the AI should have access to the previous insight of the same type. Health insights are cumulative — a cardiovascular check today should be aware of what the last one said. Trends spotted last month, flags that resolved, recommendations that were followed.

Two approaches, not mutually exclusive:

### Option A: Auto-inject previous summary into the generation prompt

`_build_insight_system_prompt()` (or `generate_insights_with_tools()`) fetches the most recent insight of the same type and injects its `assessment` + `card_summary` into the system prompt:

```
PREVIOUS INSIGHT (generated 32 days ago):
  Assessment: Good
  Summary: Resting HR stable at 58 bpm. BP slightly elevated at 128/85. Sleep scores averaging 72 with low deep sleep. Recommended magnesium before bed and a BP follow-up.
  Key findings: 3 observations, 2 correlations, 1 flag (BP), 2 trends.
```

This is reliable — the AI can't forget to look. But it adds token cost to every generation. For cheap types (sleep, 7-day window) this adds up.

### Option B: Rely on the AI's `query_insights` tool

The generation prompt already has: "Use the available tools to gather all relevant metrics, documents, supplements, and emails." Adding "and query_insights for previous analyses of this type" puts the onus on the AI. It can fetch the old insight, read the relevant parts, and build on them.

This is cheaper (only costs tokens when the AI actually does it) but less reliable — the AI might skip it. Mitigation: the `INSIGHT_TYPES` focus text for each type could include a line like "Before analysing, call query_insights to review the last cardiovascular check for continuity."

### Option C: Both (recommended)

Auto-inject a one-line context header (cheap, always present):

```
CONTEXT: Your last Cardiovascular Check (32 days ago) rated "Good" — resting HR 58, BP 128/85, sleep scores around 72.
```

Then the AI can use `query_insights` if it wants the full details. The one-liner gives continuity; the tool gives depth on demand.

### Pile-on effect

This is desirable, not a bug. Each insight builds on the last:

1. First cardiovascular check: establishes baseline. "Resting HR 62, BP 132/88. Flag: BP elevated. Recommended: monitor BP weekly."
2. Second check (30 days later): "Resting HR improved to 58. BP now 128/85 — trending down but still elevated. Previous flag partially addressed."
3. Third check (30 days later): "Resting HR stable at 57. BP 122/82 — normalised. Previous flag resolved. Magnesium appears to be helping sleep scores."

The AI can track whether previous flags resolved, whether recommendations were acted on, and whether trends continued or reversed. This is the kind of longitudinal reasoning that makes the product valuable.

### Reports

Same pattern applies. A doctor visit summary should reference the last one: "You saw Dr. Chen on March 12 about your BP. Since then: BP has dropped from 132/88 to 122/82." The auto-injected context header would carry the previous visit date, key concerns raised, and any follow-ups recommended.

## Edge cases

- **Deleted insight**: the freshness query only finds non-deleted documents. Deleting an insight clears the cooldown automatically — no extra logic needed.
- **Different users**: all queries are scoped to `user_id`. No cross-user interference.
- **First generation**: no existing insight → `fresh: true` → proceed normally.
- **Multiple rapid clicks**: rate limiter still applies. The freshness check is an additional semantic guard, not a replacement.
- **emergency_card report**: DB-only construction (no LLM). 1-day window is just to prevent button spam. Could even be 0-day (always allow) since it's cheap.
- **New data staleness**: if `new_metrics_count > 0` or `new_documents_count > 0`, the insight is stale regardless of age. A cardiovascular insight from 2 days ago is stale if the user uploaded new blood work today.
