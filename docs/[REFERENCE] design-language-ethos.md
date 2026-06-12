# Design Language Ethos — Lifespan.live

## What we did

Migrated from OS-inconsistent emoji icons to cross-platform Lucide React SVG icons, then extracted all shared UI primitives into a `design-language/` folder where each component owns its CSS via an injected `<style>` tag. Shrunk `index.css` from ~4100 to ~2800 lines through extraction + dead code audit.

## Where everything lives

```
frontend/src/design-language/
  theme.js              — icon config, categories, colors, hexToRgba(), getCategory()
  Tile.jsx              — universal card chrome + grid + watermark
  AccordionSection.jsx  — glass panel with mute/glow states
  BaseModal.jsx         — modal overlay + CloseButton + GeneratingIndicator
  TypeSelector.jsx      — chip-button type selector
  DocThumbnail.jsx      — thumbnail with skeleton loader + fallback icon
  HealthGauge.jsx       — SVG arc gauge (colored by score)
  ScratchPad.jsx        — floating AI visual panel (slide-out sidebar)
  TriggerTile.jsx       — CTA/history card + inline progress + supplement card CSS
  DocumentViewer.jsx    — universal document detail modal with structured views
```

## Pattern: self-contained component with inline CSS

Every design-language component follows this exact pattern:

```jsx
const CSS = `...minified css...`

let _injected = false
function inject() {
  if (_injected || typeof document === 'undefined') return
  const el = document.createElement('style')
  el.textContent = CSS
  document.head.appendChild(el)
  _injected = true
}

export default function MyComponent(props) {
  inject()
  return <div className="my-component">...</div>
}
```

**Rules:**
- CSS is minified, no line breaks in the template literal
- `inject()` is called at the top of every exported component (including sub-components like CloseButton, GeneratingIndicator)
- Never create standalone `.css` files for design-language components
- Never add design-language CSS to `index.css`
- If a component's CSS is in `index.css`, it should be extracted into the component

## Icon system

- All icons are Lucide React components imported in `theme.js`
- Categories (MASTER), sub-categories (SUBS), and file types (FILE_ICON) all map to Lucide icons
- Each entry has: `{ icon: ComponentRef, label: string, color: '#hex' }`
- `getCategory(id)` returns `{ icon, label, color, tintColor, midColor }` — tints auto-derived via `hexToRgba()`
- 7 custom SVG icons in `components/icons/`: Lungs, Liver, Kidney, Thyroid, XRay, Ring, Meditation
- Custom icons follow Lucide conventions: 24×24 viewBox, strokeWidth 2, stroke="currentColor", fill="none"
- Backend sends category keys (not emoji), frontend resolves via `getCategory()`

## Tile system

- `<Tile category="..." width="quarter|half|full" watermark onRemove={fn}>`
- Category drives `--tile-color` CSS custom property → gradient background, accent strip, icon/heading color
- Watermark: `<Tile watermark>` renders the category icon as a ghosted (4%) rotated (-8°) background element
- Current watermark usage: TriggerTiles, ScorecardCards, DocumentCards, IntegrationCards, DocumentViewer modal

## What's left in index.css (~2800 lines)

Page-specific layouts and shared tokens that haven't been extracted yet:
- **Buttons** (`.btn-ghost`, `.btn-primary`, `.btn-secondary`, `.btn-small`) — used everywhere, ~20 lines
- **Alerts** (`.alert`, `.alert-error`, etc.) — ~28 lines
- **Badges** (`.badge`, `.tool-chip-mono`, `.card-glass`) — ~15 lines
- **ConfirmDialog** (`.confirm-overlay`, `.confirm-dialog`) — ~68 lines
- **Dashboard** — dropzone, upload tiles, metric tiles, document groups (~500 lines)
- **Chat** — chat layout, messages, widget (~350 lines)
- **Health Correlation** — chart + rug plot (~200 lines)
- **Settings** — (~150 lines)
- **Autocomplete** — (~200 lines)
- **Login, Stack, Integrations, Reports pages** — (~400 lines)
- **Print/media queries** — (~50 lines)

## Quality pipeline

```bash
cd frontend && npm run lint && npm run build
cd backend && python -c "import main"
```

Both must pass before committing. Zero tolerance for errors.

## Migration playbook (for continuing extraction)

1. Pick a component with CSS in `index.css`
2. Read its full CSS section + the component JSX
3. Create `design-language/ComponentName.jsx` with the pattern above
4. Delete old `components/ComponentName.jsx`
5. Update all imports across the codebase
6. Remove the CSS block from `index.css`, replace with a comment pointer
7. Build + verify
