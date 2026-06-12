# Frontend State & Design-Language Audit — 2026-05-12

## Design-Language Component Inventory

### `frontend/src/design-language/`

| Component | Status | Notes |
|-----------|--------|-------|
| `Tile.jsx` | Core | `Tile`, `TileGrid`, `DeleteButton`. `edgeSpectrum`, `spectrumTitle`, `category`, `watermark`. |
| `Tooltip.jsx` | Core | Portal-based (`document.body`), 250ms delay, max-width `min(280px, 58vw)`. All native `title` attributes replaced except Tile.jsx:95 (spectrum edge bar — needs portal trigger). |
| `BaseModal.jsx` | Core | Portal modal, `CloseButton`, `GeneratingIndicator`. |
| `AccordionSection.jsx` | Core | Expandable section, muted/glow states, localStorage persist. |
| `NormsIndicator.jsx` | Core | Spectrum bar + dot. `spectrumPosition()` is SSOT for percentile-to-position math. |
| `CompositionBar.jsx` | Core | Horizontal stacked bar + legend. `RangeBar` variant. |
| `TypeSelector.jsx` | Core | Chip-button selector. |
| `DocThumbnail.jsx` | Core | Auth-aware thumbnail with skeleton + fallback icon. |
| `DocumentViewer.jsx` | Core | Universal document detail modal. |
| `HealthGauge.jsx` | Core | SVG arc gauge. |
| `TriggerTile.jsx` | Core | CTA tile for insight/report generation. |
| `BodyCompositionTile.jsx` | Core | Body metrics composite. |
| `NightDetailModal.jsx` | Core | Sleep stage detail modal. |
| `IntegrationTile.jsx` | Core | Integration card with accounts, queries, actions. |
| `InstallBanner.jsx` | Core | PWA install prompt. |
| `Topbar.jsx` | Core | App top bar. |
| `SettingsModal.jsx` | Core | User settings modal. |
| `Nav.jsx` | Core | Side navigation. |
| `OfflineBanner.jsx` | Core | Offline detection banner. |
| `ConfirmDialog.jsx` | Core | Confirmation dialog. |
| `theme.js` | Core | **SSOT** for icons, colors, labels. `MASTER` + `SUBS`, `getCategory()`, `CHART`, `SMOOTH_OPTIONS`, `DATE_RANGE_OPTIONS`. |

### Key Shared Components Outside Design-Language

| Component | Notes |
|-----------|-------|
| `MetricTile.jsx` | Heaviest component (~850 lines). 5 expanded chart variants, norm bands/lines, NormSidebar, date/smoothing chips. Needs decomposition. |
| `DashboardTiles.jsx` | `LabPanelTile` (2-col grid + summary at full), `DocumentCard`, `NuggetTile`, `DataSourcesSummary`. |
| `ScorecardCard.jsx` | Composite health scoring gauge. |
| `UploadResults.jsx` | Upload result tile + extracted data tables. |

---

## Three State Lanes (Core Principle)

| Lane | Owner | Rule |
|------|-------|------|
| Durable data | API/backend or page-local loader | Fetch once per real invalidation. Don't refresh because a visual state changed. |
| Cross-component visual events | `ProcessingContext` broker | Publish/subscribe through context. Don't prop-drill visual triggers across trees. |
| Pure local UI state | Component itself | Keep local unless another component must react to the same event. |

If two components react to the same event → `ProcessingContext`. If one component owns it → local state. If it must survive reload → URL search params.

---

## Technical Debt

### MetricTile.jsx Decomposition

~850 lines handling: 5 expanded chart renderers, 6 rich panel types, norm bands/lines/sidebar, date/smoothing chips, sleep timeline. Extract `Expanded*` components into `components/metric-tiles/`, keep shared utilities (`NormBands`, `NormLines`, `NormSidebar`, `DateRangeChips`, `SmoothingChips`, `avgKey`) in `MetricTile.jsx` or a shared util.

### Duplicate Chart Boilerplate

Each `Expanded*` repeats: `expanded-chart-wrap` div → `ResponsiveContainer` → grid/axes/tooltip → `<NormBands>` → data series → `<NormLines>`. Extract a `<ChartShell>` wrapper.

### Lab Panel Summaries — Static Only

12 lab panel summaries in `theme.js` are hardcoded. `MetricNorm` has AI-generated summaries — wire these in.

### Spectrum Edge Tooltip

Last remaining native `title` at `Tile.jsx:95`. Add portal-based tooltip via `onMouseEnter`/`onMouseLeave` on the tile wrapper.

---

## Effect Dependency Loop Audit Plan

Triggered by a repeated integrations request loop during large-file upload testing.

Flag any effect that:
- Depends on an object that changes identity every render (`searchParams`, inline arrays/objects)
- Calls a state setter for state in its own dependency list
- Fetches a full batch on every `refreshKey` when only one section changed
- Mounts embedded pages that each fetch their full standalone data set
- Starts intervals/sockets/listeners without cleanup

Reference fix — `Integrations.jsx`: depend on `searchParams.toString()`, fetch provider details only after connected.

### Hotspots

| File | Risk |
|------|------|
| `pages/Integrations.jsx` | Recently fixed request loop; use as reference |
| `pages/Dashboard.jsx` | Embeds multiple pages, reacts to `refreshKey`; largest invalidation fan-out |
| `pages/HealthCorrelation.jsx` | Fetches correlation + timeline + anomalies together on `days`, `smooth`, `refreshKey` |
| `pages/Chat.jsx` + `hooks/useChat.js` | Conversation loading + streaming state; existing new-chat bug |
| `components/ChatWidget.jsx` | Mobile portals, upload orchestration, voice controls |
| `context/ProcessingContext.jsx` | Broker is correct, but new events should be typed + documented |
| `components/Layout.jsx` | App shell sync loop, modals, document viewer, chat/scratchpad portals |

---

## DRY Extraction Candidates

| Candidate | Target |
|-----------|--------|
| MetricTile expanded chart renderers | `components/metric-tiles/ChartShell.jsx` + per-metric renderers |
| NormSidebar layout | `design-language/WithSidebar.jsx` |
| Integration fetch loaders | `hooks/useIntegrationsStatus.js` with stable invalidation |
| Dashboard embedded pages | `embedded` contract: accept data or fetch only section essentials |
| Chart controls | Keep `ChipSelector` in design-language; remove ad hoc chip rows |

---

## Priority Order

| Priority | Item |
|----------|------|
| P0 | Effect dependency loop audit — stops API storms during uploads |
| P0 | Embedded page fetch audit — prevents dashboard multiplying page costs |
| P1 | `ProcessingContext` event map — explicit pub/sub wiring |
| P1 | Integration status hook — single source for provider state |

| P2 | MetricTile decomposition |
| P2 | `index.css` ownership audit |
| P3 | Dynamic lab/norm summaries from AI cache |

## Acceptance Criteria

- Dashboard produces one bounded request batch, not repeated integration loops
- Large file upload doesn't trigger unrelated integration fetch storms
- `ProcessingContext` owns cross-component visual state; prop drilling limited to parent-child data rendering
- Every reusable visual primitive has one implementation
- Every design-language component owns its CSS inline; `index.css` is app-shell/global/layout only
- `npm run lint && npm run build` pass
