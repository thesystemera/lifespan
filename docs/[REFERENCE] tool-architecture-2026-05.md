# Tool Architecture — May 2026

## Core Discovery

Tool descriptions across `chat_tools/` contained **process instructions** — telling the AI *when* to call a tool, *what to do before/after*, and *how to interact with the user*. Meanwhile, `integration_setup.py` boss prompts and `context.py` brain were also issuing process instructions. Three systems fighting for control of the same workflow.

**Example of the anti-pattern (now removed):**

```
"Call this FIRST for any metric, trend, score, or comparison question."
"This is a user-choice barrier: present the options, stop and ask."
"ALWAYS use to validate before saving."
"Call this RIGHT AFTER get_metrics — don't wait."
"Use this BEFORE get_metrics — check anomalies first."
```

## Architecture Principle

| Layer | Role | Example |
|-------|------|---------|
| **Tool schema** | Dry DOS manual — what it does, params, returns | `"Returns health metric time-series data with control over resolution, smoothing, and normalization."` |
| **Boss prompts** (`integration_setup.py`) | Workflow scripts for onboarding/refinement flows | "STEP 1 — GREET. STEP 2 — DISCOVER. STEP 3 — VALIDATE & TIGHTEN." |
| **Brain** (`context.py`) | Reads all tool schemas, produces execution plan (roadmap + tool_hints) | `1. get_available_metric_types()` `2. get_metrics(metric_types=<from_step_1>)` |

Tools describe capabilities. Boss prompts script workflows. Brain decides execution order. None bleed into the others.

## Tool Schema Fields

Every tool now has:

```json
{
  "name": "get_metrics",
  "cost": "low",
  "requires": "metric_types from get_available_metric_types",
  "description": "...",
  "parameters": {...}
}
```

- **cost**: `low` (DB/WS), `medium` (LLM call), `high` (LLM research, sync). Brain uses this to match tool cost to request depth.
- **requires**: Data dependencies. Brain gates roadmap steps on these. `get_metrics` needs metric types from discovery. `query_population_norms` needs age/sex.

## Brain Pipeline

1. DeepSeek with thinking enabled reads 46 tool schemas (with cost/requires/descriptions/parameters)
2. Produces JSON: `title`, `summary`, `mood`, `tone`, `intent`, `domains`, `entities`, `preferred_tools`, `tool_hints`, `roadmap`, `confidence`, `intelligence_required`, `extended_thinking`
3. Roadmap uses placeholders (`<metric_types>`, `<from_step_1>`) for runtime-discovered values — never invents names
4. Injected into chat as `EXECUTION PLAN — use this exact sequence:`
5. Chat execution chooses model/thinking from cached Brain context only. No cache hit means default chat behaviour.

## Chat Model Routing

`context.py` now emits two independent routing hints:

| Field | Values | Meaning |
|-------|--------|---------|
| `intelligence_required` | `low`, `medium`, `high` | How capable the next chat model needs to be. |
| `extended_thinking` | `true`, `false` | Whether the next chat response should request extra thinking time. |

The chat service only trusts these for cached Brain hits (`cache_hit=true`). If context is missing, disabled, live-generated, stale, or suppressed by Boss mode, chat uses the existing default route.

Current config SSOT in `core/config.py`:

| Setting | Default | Role |
|---------|---------|------|
| `GEMINI_MODEL_CHAT` | `gemini-2.5-flash` | Default chat model and fallback when no cached Brain route exists. |
| `GEMINI_MODEL_CHAT_LOW` | `gemini-2.5-flash-lite` | Simple/no-tool or very low reasoning turns. |
| `GEMINI_MODEL_CHAT_MEDIUM` | `gemini-2.5-flash` | Normal chat/tool execution. |
| `GEMINI_MODEL_CHAT_HIGH` | `gemini-2.5-pro` | Deep synthesis, research-like questions, complex multi-step reasoning. |
| `GEMINI_THINKING_BUDGET` | `2048` | Shared budget used when `extended_thinking=true`. |

Translation happens in `core/llm.py::gemini_thinking_config()`, not in service code:

- `extended_thinking=true` -> Gemini thinking config with `thinking_budget=GEMINI_THINKING_BUDGET` and `include_thoughts=true`.
- `extended_thinking=false` + Flash/Flash Lite -> `thinking_budget=0`.
- `extended_thinking=false` + Pro -> no explicit thinking config, because Pro may not support turning thinking off. Do not special-case this in callers.

This keeps the architecture expandable: Brain decides `low|medium|high` and `true|false`; config maps levels to concrete models; the provider adapter handles provider-specific thinking knobs.

## Model Findings

| Model | Role | Verdict |
|-------|------|---------|
| **deepseek-v4-pro with thinking** | Brain | Works. Reads schemas, respects `requires`, uses placeholders, matches resolution to date span. |
| **gemini-2.5-flash** | Chat execution | Default/medium route. Works. Executes brain plan, calls tools correctly. |
| **gemini-2.5-flash** | Brain (old) | Failed. Pattern-matched metric names, ignored parameter constraints, invented values. |
| **gemini-2.5-flash-lite** | Chat execution | Low route only. Useful for simple/no-tool turns; do not rely on it for tool-heavy plans unless re-tested. |
| **gemini-2.5-pro** | Chat execution | High route. Intended for deep synthesis and complex multi-step questions. |

## Key Design Rules

- **Never invent names.** Metric types, supplement names, medication names, diagnosis names are runtime values. Brain uses placeholders; chat model fills from discovery tool results.
- **Resolution must match date span.** `daily` for <3 months. `weekly` for 3-12 months. `monthly` for 1yr+. Hard-coded in `get_metrics` description because wrong resolution causes 504 timeouts.
- **Cost gates expensive tools.** Brief/summary/thoughts requests → low cost only. Deep/full/extensive → high cost OK. Brain enforces this.
- **Cache is invisible to brain.** `query_population_norms` first call is expensive; subsequent calls hit cache. Cost reflects worst case; brain doesn't need to track cache state.
- **Model routing is cache-gated.** Dynamic chat model/thinking changes only come from cached Brain context. No cache hit keeps `GEMINI_MODEL_CHAT` with extended thinking enabled.
- **Keep model and thinking separate.** `intelligence_required` selects the model tier; `extended_thinking` is a boolean. Do not collapse them into a single enum or budget policy in service code.
- **No rules in brain prompt that duplicate tool schema info.** The tool schema IS the rule. Brain prompt has only cross-cutting concerns (cost matching, placeholder use, requires gating).
