# AI UI Control — Vision & Architecture

The AI can control the Lifespan UI. Chat tools emit typed events via the WebSocket hub; the frontend ProcessingContext picks them up and drives app state. This doc maps what exists, what's next, and the endgame.

## Architecture

```
AI tool call → hub.emit(user_id, {type: "ui.<verb>_<noun>", payload: {...}})
                    ↓
       ProcessingContext.onmessage → state update
                    ↓
       Layout / pages re-render with new state
```

Every UI command is the same two-step. No per-command Layout wiring needed beyond the initial event handler. The `hub.emit()` pattern is the universal bridge — same mechanism that powers `display_visual` (scratchpad) and `open_document` (document viewer).

## Current Capabilities

| Tool | Event | Scope | Frontend work |
|------|-------|-------|--------------|
| `open_document` | `ui.open_document` | Global — opens DocumentViewer from any page | 6 lines ProcessingContext |
| `navigate_to` | `ui.navigate_to` | Global — navigates browser + optional section scroll | 17 lines ProcessingContext |
| `display_visual` | `visual.push` | Global — chart/table/note to scratchpad | Pre-existing |
| `clear_scratchpad` | `visual.clear` | Global — clears scratchpad | Pre-existing |

## Planned Tiers

### Tier 1 — Navigation & Focus (next)

Granular page/section targeting beyond basic routing:

```
navigate_to(route="/", section="section-metrics")
  → navigates to dashboard, expands Metrics accordion, scrolls into view

focus_section(section="section-stack")
  → expands Supplement Stack accordion, scrolls into view
  → no navigation needed if already on dashboard
```

**Frontend work**: zero. The `navigate_to` handler already does same-page section expansion. If the user is already on `/`, `focus_section` is just `navigate_to(route="/", section="section-stack")` — no new tool needed.

### Tier 2 — Panel Control

Open specific panels/modals from anywhere:

| Tool | What it does |
|------|-------------|
| `open_settings` | Opens Settings modal |
| `open_chat` | Expands chat widget to fullscreen |
| `open_upload` | Triggers file upload dropzone highlight |
| `open_scratchpad` | Opens scratchpad panel |

**Frontend work**: each panel needs a flag in ProcessingContext or its parent component. `SettingsModal` is already in Layout (lazy) — adding a `settingsOpen` flag driven by WebSocket is one line. `ChatWidget` already has an `initialFullscreen` concept. Upload is trickier — needs a custom event dispatch since the dropzone is inside Dashboard.

### Tier 3 — Data Selection

Pre-configure charts and views so the user lands on exactly the right data:

```
open_metric(metric_type="sleep_score", range="3m", resolution="daily")
  → navigates to dashboard, scrolls to Metrics section,
    pre-selects Sleep Score chart with 3-month daily view

open_supplement(supplement_name="Magnesium Glycinate")
  → navigates to Stack page, scrolls to that supplement card

open_report(report_type="supplement_report")
  → navigates to Reports page, triggers supplement report generation
```

**Frontend work**: significant. Each target component (MetricTile, Stack card, Report builder) needs to accept an external "selection" signal. This is a command bus pattern — components register intent handlers, the WebSocket event dispatches to them.

A lightweight approach: use URL search params as the selection transport.

```
/metrics?selected=sleep_score&range=3m&resolution=daily
/stack?selected=Magnesium%20Glycinate
/reports?type=supplement_report
```

Then `navigate_to` with a full URL does everything — no new tools, no component wiring. Each page reads its search params on mount and selects accordingly. The AI just constructs URLs.

**This is the pragmatic path.** Rather than building a component command bus, let the URL be the selection protocol. Every page already has `useSearchParams` available. One `navigate_to` tool + URL convention = all of Tier 3 with zero new architecture.

### Tier 4 — Full OS

The AI as app shell — controlling layout, focus, input:

| Capability | Example |
|-----------|---------|
| Split view | "Show my sleep chart next to my step chart" |
| Cross-referencing | "Pull up my blood panel while I review this supplement" |
| Guided workflow | "Let's review your stack — I'll open each supplement one at a time" |
| Context-aware defaults | AI knows user is looking at Dashboard → `focus_section` skips navigation |
| Multi-document compare | Two DocumentViewers side by side |

**Frontend work**: major. Requires a layout manager that can render multiple panels in split/stack configurations. Likely a new `Workspace` component that Layout delegates to when the AI is in "OS mode."

## What Stays in Scratchpad vs. What Moves to UI Control

| Data | Where | Why |
|------|-------|-----|
| Ad-hoc charts | Scratchpad (`display_visual`) | Ephemeral, AI-generated, no saved state |
| Saved documents | DocumentViewer (`open_document`) | Persistent, editable, has thumbnail/file |
| Pages | Navigation (`navigate_to`) | Full app views with multiple components |
| Quick comparisons | Scratchpad (table type) | Two metrics side by side, not worth a page |

Rule: if the data has a permanent home in the DB (HealthDocument), open it in its native viewer. If it's AI-synthesized on the fly, put it in the scratchpad.

## Implementation Priority

1. **Done** — `open_document`, `navigate_to`
2. **Low-hanging** — `open_chat`, `open_settings` (panels already in Layout, just need flags)
3. **URL convention** — document the `/metrics?selected=...` pattern, update pages to read search params
4. **Later** — `open_metric`, `open_supplement`, `open_report` (thin wrappers around `navigate_to` with constructed URLs)
5. **Distant** — split view, workspace manager, multi-document compare

## Adding a New UI Command — Recipe

1. Add tool schema + handler in `backend/services/chat_tools/chat_ui.py`
2. Handler calls `hub.emit(user_id, {type: "ui.<name>", payload: {...}})`
3. Add `if (msg.type === 'ui.<name>')` block in `ProcessingContext.jsx` onmessage
4. If global (Layout-scoped): set state in ProcessingContext, read in Layout
5. If page-scoped: set state in ProcessingContext, page reads from context
6. If component-scoped: use URL search params via `navigate_to` (preferred) or custom event dispatch

No new files needed for most commands. The architecture is already in place.
