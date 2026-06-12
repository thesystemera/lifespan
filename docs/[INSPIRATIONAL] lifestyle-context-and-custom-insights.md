# Lifestyle Context & Custom Insights

Some AI insights need context that metrics alone can't provide — when the user fasts, how they take their supplements, what their meal patterns look like. This doc outlines the pattern for collecting that context and opens the door to user-defined custom insights.

## The Pattern Already Exists — Population Norms

Population norms solved the exact same problem: the insight needs data the system doesn't have (age + sex). The flow:

```
User clicks "Generate" on Population Norms tile
       ↓
POST /analysis/norms/setup-chat
       ↓
Check memory for age + sex
       ↓
   ┌─ Found → return {status: "ready"} → generate insight
   │
   └─ Missing → create setup conversation → open chat
                   ↓
              AI asks: "What's your age and sex?"
              User answers → AI calls write_memory
                   ↓
              Chat closes → generate insight with demographics
```

Every insight that needs lifestyle context can follow this same flow. The infrastructure is already generic — `start_setup_conversation` in `integration_setup.py`, the memory system, the chat widget's `watch` mode. Nothing new to build.

## What Context to Collect

| Field | Example | Derivable from metrics? |
|-------|---------|------------------------|
| Wake time | "10:00 AM" | Yes — sleep data has wake times |
| Bed time | "1:00 AM" | Yes — sleep data has bed times |
| Fasting window | "1:00 PM – 8:00 PM" or "I fast until 4:00 PM" | No |
| Meal pattern | "One large dinner", "3 meals", "graze all day" | No |
| Dietary fat timing | "Breakfast is high-fat", "dinner is my biggest meal" | No |
| How supplements are taken | "All with coffee in the morning", "spread across day" | No |
| Caffeine cutoff | "No coffee after 2:00 PM" | No |
| Exercise timing | "Morning runs", "evening gym" | Partially — HR data shows activity but not type/preference |
| Sleep routine | "Read in bed for an hour", "screens until sleep" | No |

The key insight: **wake time and bed time are derivable.** The system should compute averages from sleep metrics rather than asking. Same for exercise timing if the user has HR data with timestamps.

## Two Principles

### 1. Extract from metrics first

Never ask the user for something the data already answers. Before triggering a setup chat, check:

- **Sleep metrics** → average wake time, average bed time, sleep consistency
- **Activity metrics** → typical exercise windows, step patterns
- **Heart metrics** → resting HR trends, HRV patterns
- **Supplement stack** → current doses, forms, timing if the user noted it in `notes`

The prerequisite checker queries metrics FIRST, then only flags what's genuinely missing.

### 2. Passive collection — ask when the insight is requested

Don't proactively ask users to fill out a lifestyle questionnaire. The muted empty state on a trigger tile IS the indicator that data exists — same principle as the rest of the UI. When the user clicks Generate:

1. Check prerequisites (metrics + memory)
2. If all covered → generate immediately
3. If gaps → open a focused chat: "To build your stack protocol, I need to know a few things..."

This is the norms pattern exactly. The user initiated the action, so the questions feel relevant, not like a survey.

## Architecture

```
┌─ TriggerTile generates insight ─────────────────────────────────┐
│                                                                  │
│  POST /analysis/insights/{type}/prerequisites                    │
│       ↓                                                          │
│  check_prerequisites(insight_type, user_id, db)                  │
│       │                                                          │
│       ├─ Query metrics for derivable context                     │
│       ├─ Query memory for stored lifestyle context               │
│       └─ Return {ready: true} or {missing: [...fields]}          │
│                                                                  │
│  If ready → generate_insights_with_tools()                       │
│  If missing → setup chat → collect → store in memory → generate  │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

### Where context lives

**Memory system** — same as norms demographics. A `lifestyle_context` memory file:

```markdown
---
name: lifestyle-context
description: User lifestyle patterns for insight personalization
metadata:
  type: user
---

wake_time: 10:00 (derived from sleep metrics — average over 90 days)
bed_time: 01:00 (derived)
fasting_window: 13:00–20:00 (user-reported 2026-05-15)
meal_pattern: one large dinner, light lunch (user-reported)
supplement_routine: all with morning coffee (user-reported)
caffeine_cutoff: 14:00 (user-reported)
exercise_timing: evenings, typically 18:00–19:00 (derived from HR data)
```

Some fields are marked `derived` — the system computed them. Others are `user-reported` — collected via setup chat. The insight prompt gets both, annotated with source so the LLM can weigh them appropriately.

### Prerequisite declarations

Each insight type declares what context it needs and what it can derive:

```python
INSIGHT_PREREQUISITES = {
    "stack_protocol": {
        "derive": ["wake_time", "bed_time", "exercise_timing"],
        "require": ["fasting_window", "supplement_routine", "meal_pattern"],
    },
    "sleep": {
        "derive": ["wake_time", "bed_time"],
        "require": [],  # everything derivable — no setup chat needed
    },
    "full": {
        "derive": ["wake_time", "bed_time", "exercise_timing"],
        "require": ["fasting_window", "supplement_routine", "dietary_fat_timing"],
    },
}
```

## Insights That Benefit

| Insight | Derivable context | Needs user input | Impact |
|---------|------------------|------------------|--------|
| **Stack Protocol** | Wake time, bed time (sleep data), exercise windows (HR data) | Fasting window, how supplements are currently taken, meal timing | High — protocol quality depends on knowing when the user eats and how they take things |
| **Sleep Deep-Dive** | Wake/bed times, sleep consistency, HR during sleep | Bedtime routine habits, caffeine cutoff, screen use | Moderate — metrics cover the "what," user context covers the "why" |
| **Supplement Review** | Metric trends around supplement start/stop dates | Meal timing (for fat-soluble absorption context), dietary patterns | Moderate — interaction and absorption analysis improves with meal context |
| **Cardiovascular Check** | All HR/BP/exercise data from wearables | Exercise type (strength vs cardio split), perceived exertion | Low — wearables already capture most cardiac context |
| **Full Analysis** | Everything derivable above | Everything user-reported above | High — comprehensive picture needs comprehensive context |

## Custom User-Defined Insights

The insight system is already generic: a type key, a label, a focus prompt, and the tool loop runs it. There's no reason users can't define their own.

### What a custom insight looks like

```json
{
  "name": "iron_tracking",
  "label": "Iron Status Deep-Dive",
  "focus": "Analyze my iron intake from supplements and diet, cross-referenced with ferritin and hemoglobin lab results. Look at vitamin C timing (enhances absorption) and calcium/tannin timing (inhibits absorption). Check for symptoms of deficiency in my metrics (fatigue via step count drops, restless legs via sleep data)."
}
```

That's it. The user writes a focus prompt (or the AI helps draft one). The system wraps it in the standard tool-loop harness — same system prompt template, same tools, same JSON output schema. The result is saved as a `HealthDocument` with `document_type: "analysis_insight"` and `_insight_type: "custom:iron_tracking"`.

### Why the existing prompt template works for custom insights

The system prompt template in `analysis_service.py` is domain-agnostic:

- "Use tools to gather data systematically"
- "Batch aggressively"
- "Produce this JSON structure"
- "Be calibrated and nuanced"

The custom focus prompt slots into the `{type_config['focus']}` placeholder. The LLM follows the same gathering → analysis → synthesis loop. No new code needed for each custom insight type.

### UI surface

Same `TriggerTile` component, same `useTriggerTile` hook. The only difference: a "Create custom insight" flow that collects the name and focus prompt, saves it to a `user_insight_types` table (or memory), and surfaces it in the Insights page type selector alongside the built-in types.

```
TypeSelector chips:
  [Full Analysis] [Sleep] [Supplement] [Cardiovascular] [Lab] [Norms] [Stack Protocol]
  [+ Custom] ← opens a prompt field
```

Custom insights appear in the insights history with their custom label, can be regenerated, and can be deleted.

### Storage

A `user_insight_types` table (or JSONB on User, or a memory file):

```python
class UserInsightType(Base):
    __tablename__ = "user_insight_types"
    id = Column(UUID, primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID, ForeignKey("users.id"), nullable=False)
    key = Column(Text, nullable=False)  # e.g. "custom:iron_tracking"
    label = Column(Text, nullable=False)
    focus_prompt = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)
```

Or keep it lighter — a `custom_insights` JSONB field on User, or a memory file the AI reads. The memory approach has the advantage of being AI-editable (the user can say "update my iron insight to also track B12" and the AI edits the memory).

## Implementation Sequence

1. **Lifestyle context schema** — define the fields and what "derive" vs "require" looks like
2. **Prerequisite check endpoint** — `POST /analysis/insights/{type}/prerequisites` — queries metrics + memory, returns `{ready, missing}`
3. **Wire into Stack Protocol** — first consumer; update the Dashboard + Stack trigger tiles to check prerequisites before generating
4. **Setup chat flow** — reuse `integration_setup.py` pattern; the "Boss" prompt asks targeted lifestyle questions
5. **Custom insights CRUD** — `POST /analysis/insights/custom` to create, `DELETE /analysis/insights/custom/{key}` to remove
6. **Custom insight UI** — "+ Custom" in TypeSelector, simple prompt field, preview before saving
