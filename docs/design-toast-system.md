# Toast System Design — Icons, Grouping & Activity Display

**Date:** 2026-06-20
**Status:** Backend structured signals in place. Frontend icon mapping built. **Group+activity dual-display not yet solved.**

---

## What we have (working)

### Backend sends structured signals

Every progress event carries:

| Field | Example | Meaning |
|-------|---------|---------|
| `group_key` | `task:research`, `upload:correspondence`, `sync:fitbit`, `mutation:supplements` | What overall job this belongs to |
| `job_type` | `upload`, `insight`, `report` | Broad operation category |
| `stage` | `Beginning document analysis`, `query_tracked`, `Redacting personal information` | What's happening right now |
| `action` | `delete`, `create`, `update` | For mutations — the user action |
| `detail` | `{thought: "...", tools: [...]}` | Structured sub-activity data |

### Frontend maps structured fields to icons

`theme.js` has three SSOT registries:

**`ACTION_META`** — user actions (highest priority)
| Key | Icon | Color |
|-----|------|-------|
| `delete` / `remove` | Trash2 | `#ef4444` |
| `create` | Plus | `#10b981` |
| `update` / `save` / `toggle` | Pencil | `#3b82f6` |
| `upload` | HardDrive | `#10b981` |
| `sync` | RefreshCw | `#06b6d4` |
| `disconnect` | Plug | `#64748b` |
| `generate` | Sparkles | `#f59e0b` |
| `process` | Zap | `#8b5cf6` |
| `error` (fallback) | TriangleAlert | `#ef4444` |
| `done` (fallback) | CircleCheckBig | `#10b981` |

**`STAGE_META`** — current activity (second priority)
| Pattern match | Icon | Color |
|---------------|------|-------|
| `thinking*` | Brain | `#a78bfa` |
| `*tool*` / `*using tools*` | Wrench | `#f59e0b` |
| `*redact*` | Shield | `#64748b` |
| `*extract*` | FileSearch | `#3b82f6` |
| `*upload*` / `*saving*` / `*save*` | HardDrive | `#10b981` |
| `*sync*` | RefreshCw | `#06b6d4` |

**`GROUP_META`** — parent job context (third priority)
| group_key pattern | Icon | Color |
|-------------------|------|-------|
| `task:research` | Brain | `#a78bfa` |
| `task:insights` | Sparkles | `#f59e0b` |
| `task:report` | ClipboardList | `#64748b` |
| `task:snapshot` | ChartNoAxesColumnIncreasing | `#3b82f6` |
| `upload:*` | HardDrive | `#10b981` |
| `sync:*` | RefreshCw | `#06b6d4` |
| `chat:*` | MessageSquare | `#8b5cf6` |
| `document:*` | FileText | `#3b82f6` |
| `mutation:*` | Pencil | `#3b82f6` |
| `procurement:*` | ShoppingCart | `#14b8a6` |

### Current toast layout

```
┌──────┬──────────────────────────┐
│ ICON │ Uploads               ▲  │
│      │ Beginning document...    │
│      │ ████████░░░░  65%        │
│      │ file1.pdf — Done         │
│      │ file2.pdf — Active       │
└──────┴──────────────────────────┘
```

- **Single icon** on the left — changes as the stage text changes (action > stage > group > status)
- **Grouped toasts** show child rows when multiple files upload together
- **Mutation toasts** (delete, create) show action-specific icons

---

## What's broken

### Problem 1: Single icon can't show both group AND activity

A research job that's currently thinking:
- Should show **Brain** (because it's researching, the overall job)
- Should ALSO show that it's currently **thinking** (the current activity)
- One icon can't do both

An upload that's using tools:
- Should show **HardDrive** (because it's uploading)
- Should ALSO show **Wrench** (because it's using tools right now)

### Problem 2: Grouped toasts have no per-row icons

When 3 files upload as a group, the parent toast shows one icon. The child rows show text only with no visual differentiation between "Redacting", "Extracting", "Done", "Failed".

### Problem 3: icon changes are jarring

When the stage text changes from "Redacting personal information" to "Extracting health data" to "Beginning document analysis", the icon flips Shield → FileSearch → Brain. This feels jumpy. Should the icon change with every stage, or should it settle on the dominant activity?

---

## What we've tried

1. **Pattern-matching stage strings** — fragile, English-dependent, missed Research icon entirely
2. **group_key only** — lost Thinking/Tool use icons during uploads
3. **stage over group_key** — loses the parent context (upload vs research)
4. **action > stage > group_key > status** — current state, best so far but single-icon limitation remains

---

## Ideas for solving the dual-display problem

### Option A: Stacked icons (user's suggestion)

Two icons side by side in the thumb area — left = group context, right = current activity.

```
┌────┬───┬──────────────────────────┐
│ 🧠 │ 🔧│ Research                 │
│    │   │ query_tracked...         │
└────┴───┴──────────────────────────┘
```

- Primary (larger) = group icon from GROUP_META
- Secondary (smaller, overlaid) = stage icon from STAGE_META, only when it differs from group
- When they're the same (research + thinking both = Brain), show only one

### Option B: Icon + badge

The group icon stays fixed. A small colored dot/badge in the corner indicates current activity.

```
┌──────┬──────────────────────────┐
│ 🧠●  │ Research                 │
│      │ Thinking...              │
└──────┴──────────────────────────┘
```

- Brain icon stays throughout (it's a research job)
- Purple dot = thinking, amber dot = tool use, green dot = done
- Less jumpy, but less informative than Option A

### Option C: Row-level icons in grouped toasts

The parent toast keeps the group icon. Each child row gets its own stage icon.

```
┌──────┬──────────────────────────┐
│ 💾   │ Uploads (3 files)        │
│      │ ████████████  78%        │
│      │ 🛡️ file1.pdf — Redacting │
│      │ 🔍 file2.pdf — Extracting│
│      │ ✅ file3.pdf — Done       │
└──────┴──────────────────────────┘
```

- Parent icon = group (HardDrive for uploads)
- Each child row = its own stage icon
- Solves Problem 2 but not Problem 1 (parent still can't show current activity)

### Option D: Icon transitions with animation

When the stage changes, animate the icon transition. The group icon morphs/slides to reveal the stage icon behind it.

```
Frame 1: [💾] → slides right
Frame 2: [🧠] → slides in from left  
Frame 3: [💾 🧠] → both visible briefly
Frame 4: [🧠] → stage takes over
```

Complex to implement, possibly over-engineered.

---

## Recommendation

**Short term (Option A lite):** Keep the single-icon approach but add the group icon as a fixed background/watermark that doesn't change, with the stage icon overlaid. When they're the same, show only one.

**Long term:** Full Option A — two distinct icon slots. The backend already has the structured data for both (`group_key` + `stage`). The frontend just needs a second `<Icon>` in the thumb component.

**Also short term:** Add Option C (row-level icons) for grouped toasts. Each child row already has its stage text — adding the matching icon is a one-line change.

---

## Files involved

| File | Role |
|------|------|
| `backend/services/progress_hub.py` | Emits `stage`, `group_key`, `job_type`, `detail` via WebSocket |
| `backend/routers/documents.py` | Upload progress with `upload_*` helpers |
| `backend/routers/procurement.py` | Procurement progress |
| `frontend/src/design-language/theme.js` | `GROUP_META`, `STAGE_META`, `ACTION_META` — icon/color SSOT |
| `frontend/src/components/ProcessingStatusBar.jsx` | Toast rendering, `ToastThumb` component |
| `frontend/src/utils/processing.js` | `titleFromGroup`, `summaryForGroup`, `getStageLabel` |
| `frontend/src/context/ProcessingContext.jsx` | Mutation toasts, `addToast` |
