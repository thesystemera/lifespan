# [REVISIT] Tile hover-expand "focus bounce" — needs fresh eyes

**Status:** Unresolved. Multiple attempts made (see below), none fully fix it. Parked 2026-06-15 at the user's request.

## The desired behaviour (plain language)

On the dashboard, metric tiles (and TriggerTiles) sit in a grid, ~4 per row. Hovering a tile should **expand that one tile** (to show a chart / more detail) while the **other tiles in the same row squash to make room**, so the hovered tile grows *in place* and the row stays one row. The hovered tile must **stay under the cursor** the whole time.

User's own words: *"if we have four tiles in a row, we just squash the other three to allow the fourth to expand."* And: *"all we really need is for the others to be flexible and give up the space."*

## The actual bug

When you hold the mouse still over a tile, it **perpetually bounces** in and out of its expanded state (expand → collapse → expand …), i.e. it keeps losing hover focus. The user calls it the "losing focus issue."

### Root cause

Expansion changes the tile's **layout size**, which **reflows the grid and moves the tile's own box relative to the stationary cursor**:

1. Hover → tile grows.
2. Growth makes the tile **wrap/relocate** (it pushes to the next column/row because there isn't room on the current row).
3. The tile's box is now no longer under the cursor → `pointerleave` fires → it collapses.
4. Collapsed, the tile snaps back under the cursor → `pointerenter` → it expands again.
5. Loop forever.

The core problem is **"it's still pushing to the next column."** Even after the changes below, the expanding tile does not reliably grow *in place by squashing its row-mates* — it still tries to claim more total width than the row has, so something wraps.

## What has been tried (and why each is insufficient)

### 1. Hysteresis on the hover hook — `frontend/src/hooks/useTileHoverExpansion.js`
Added a delayed collapse (`CLOSE_DELAY_MS`, currently 120ms) that cancels if the pointer returns. Absorbs the transient leave/enter from a quick reflow.
**Why insufficient:** only masks fast oscillation. If the expanded geometry genuinely doesn't contain the cursor (the wrap case), it still oscillates at the delay frequency, or settles wrong.

### 2. `flow` layout mode on `TileGrid` — `frontend/src/design-language/Tile.jsx`
Added an opt-in `flow` prop that switches the grid container from CSS Grid (`grid-template-columns: repeat(auto-fill, minmax(...))`, `grid-auto-flow: dense`) to a **flexbox** row (`.tile-grid-flow{display:flex;flex-wrap:wrap}`). Applied to the metric grids and TriggerTile grids (Dashboard, Insights, Reports). Idea: a flex item widening via `flex-grow` doesn't grab a whole new column, so it shouldn't wrap.
**Why insufficient:** `flex-grow` only distributes the row's **leftover** space, and the leftover after wrapping N items is always **less than one tile width**. So on a packed row the hovered tile barely grows — not the desired ~half width. It doesn't visibly "squash the others."

### 3. Shrink the *following* siblings — `Tile.jsx` CSS
```css
.tile-grid-flow>.tile:hover{flex-grow:5}
.tile-grid-flow>.tile:hover~.tile{flex-basis:calc(var(--tile-min,280px) * .5)}
```
Idea: shrink only the siblings **after** the hovered tile (`:hover ~ .tile`) so their freed `flex-basis` gives the hovered tile real room to grow, while tiles **before** it never move (so the hovered tile's left edge stays pinned under the cursor).
**Why insufficient (per user):** still pushes to the next column / still bounces. Likely because:
- Reducing the following siblings' `flex-basis` can let a tile from a **later row pull up**, changing wrap counts and moving boxes.
- If the hovered tile is **last in its row**, there are no following siblings to shrink, so it grabs leftover space or wraps.
- A wrapping flex container has **no concept of "this tile's row,"** so CSS cannot cleanly redistribute width *within just that row*.

## Why this is genuinely hard in pure CSS

- **CSS Grid** with uniform tracks: "wider" = "span another whole column," which overflows and wraps at the row edge.
- **Flexbox wrap:** `flex-grow` is capped at the row's leftover space (< 1 tile). Increasing the hovered tile's `flex-basis` to force real growth makes the line's total basis exceed the container → **wrap happens before shrink applies** (line-breaking uses flex-basis *before* `flex-shrink`). So you can't "grow one, shrink the rest, stay on one line" in a multi-row wrapping container via CSS alone.
- The only way to "grow one item and shrink its row-mates with the row total held constant (no wrap)" is to operate **within a single, known row** — which a single auto-wrapping container doesn't expose.

## Leading candidate solutions for the next person

Pick one; all deliver true in-row redistribution with the hovered tile's left edge pinned (no bounce):

1. **JS-measured in-row redistribution (most faithful to the user's mental model).**
   On hover: measure the hovered tile's row (group siblings by `offsetTop`), compute `rowWidth`, set the hovered tile to a target width (~half the row) and set the **same-row** siblings to share the remainder via explicit `flex-basis`/width so the row total is unchanged → no wrap, no relocation. Recompute on `ResizeObserver`/window resize. Clear on leave. Pairs with the existing `flow` flex container. Watch interaction with the FLIP animation and drag-reorder in `TileGrid`.

2. **Row-chunked `flex-wrap: nowrap` containers.**
   Chunk tiles into explicit rows of N (N from container width / min tile width), each row a `nowrap` flex line. Within a nowrap line, raising the hovered tile's `flex-basis` makes siblings `flex-shrink` to fit with **no wrap**. Cost: changes DOM structure; must re-chunk on resize; complicates `TileGrid`'s reorder + FLIP (which assume a flat child list).

3. **Vertical expansion instead of horizontal (cheapest, but changes the UX).**
   Expand the hovered tile **downward** (`grid-row: span 2`, the existing `h-tall`) instead of wider. A taller tile never wraps horizontally, so the top-left stays pinned under the cursor → no bounce. Works in the existing grid with almost no new code. Downside: the chart renders in a same-width, taller tile rather than a wider one — not what the user pictured (they want horizontal squash), but it reliably kills the bounce.

## Relevant files

- `frontend/src/hooks/useTileHoverExpansion.js` — hover state + close-delay hysteresis. Now only gates *content* (the expanded chart); was also intended to be safe against bounce.
- `frontend/src/design-language/Tile.jsx` — `Tile`, `TileGrid` (incl. the `flow` prop), the FLIP reflow animation (`ResizeObserver` `play()`), drag-reorder, and all tile CSS (search `tile-grid-flow`, `w-half`, `:hover ~ .tile`).
- `frontend/src/pages/Dashboard.jsx` — `HoverTile` render-prop wrapper sets `viewSize = expanded ? 'full' : isHovered ? 'half' : 'quarter'`; metric + insight grids pass `flow`.
- `frontend/src/pages/Insights.jsx`, `frontend/src/pages/Reports.jsx` — TriggerTile history grids pass `flow`.
- `components/MetricTile.jsx`, `design-language/TriggerTile.jsx` — consume `viewSize`/`isHovered` to render expanded content.

## Acceptance test for the fix

Hold the mouse **completely still** over:
- a tile in the **middle** of a full row, and
- the tile at the **right edge / last in its row**, and
- a tile in a **partially-filled last row**.

In all three: the tile expands once, the other tiles in its row squash to make room, the row does **not** wrap to a new line, the hovered tile stays put under the cursor, and there is **zero** expand/collapse oscillation.
