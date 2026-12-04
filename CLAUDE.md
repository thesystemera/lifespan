# CLAUDE.md — Lifespan.live

## Project Overview

Lifespan.live is a personal health data platform. Users upload blood results, GP notes, wearable exports, photos. Backend processes via AI, extracts structured data, builds longitudinal health profile with trend visualisations and AI-generated insights.

## Architecture

| Layer | Tech |
|-------|------|
| Frontend | React 18 + Vite |
| Backend | FastAPI + Python 3.12 + SQLAlchemy 2.0 (async) |
| Database | PostgreSQL 16 |
| Rate limiting | Redis 7 — quota counters via `core/rate_limit.py`, fail-open when unavailable. Data caching is PostgreSQL + in-memory, not Redis |
| AI | Gemini (flash/pro) + DeepSeek V4 — per-task routing via `core/config.py` (`LLM_PROVIDER_*`) resolved in `services/llm_service.py` |
| Storage | Local filesystem (dev, aiofiles) / S3-compatible (prod, boto3 via asyncio.to_thread) |
| Auth | JWT + OAuth2 (access + refresh tokens) |
| Containerisation | Docker + Docker Compose |
| Voice | Orpheus TTS (single-model BatchEngine) + Whisper STT (int8) + Gemini brain. Per-user `VoiceSession`s share the heavy models. Dual WebSocket: `/ws/voice` (mic/control), `/ws/voice/audio` (TTS bytes). See `docs/voice-system-reference.md` |
| Name Resolution | `normalise_name()` → `find_canonical()` → `suggest_service.suggest()` → `get_or_research()`. See `docs/unified-name-resolution.md` |

## Architecture Principles (non-negotiable)

### 1. main.py Is the Coordinator — Services Never Import Services

`main.py` is the DI container and startup coordinator. It owns `lifespan()`, registers all ORM event watchers via side-effect imports, includes routers. Services never import from other services. Cross-cutting needs use one of:
- **ORM watcher** — register a listener that fires on DB writes (preferred)
- **Shared utility** — `core/`, `services/health_utils.py`, `services/integration_helpers.py`, `services/google_oauth.py`
- **main.py wiring** — main.py passes a callback or factory at import time

Dependency DAG: `routers → services → models/db/core`. Never `service_a → service_b`.

### 2. SSOT — Single Source of Truth

Every logical operation has exactly ONE implementation. See **File Reference** below for the complete inventory.

HealthDocument is the universal event log. Every health event → HealthDocument row. Append-only. Derived views computed at read time.

### 3. File Ingestion Reality — Documents Are Files, Wearables Are Parser Containers

Two byte-to-document paths in `services/document_ingest.py`:
- `ingest_document_bytes()` — generic files (manual uploads, Gmail, Drive): storage, SHA-256 dedup, thumbnail, classification, redaction, AI extraction, other detection, `create_health_document()`.
- `ingest_wearable_export_file()` — Samsung Health, Fitbit, Health Connect: same lifecycle wrapper (store/hash/dedup/create/link/metadata) with format-specific parsers. Do not collapse into generic AI extraction.

`create_health_document()` is valid directly for synthetic documents and manual domain events (metrics, supplements, medications, diagnoses, reports, insights, memories). It validates against `core/document_filesystem.py` — three spaces: `user`, `system`, `shared`. Unknown directories are errors, not fallbacks. Do not hand-roll HealthDocument rows.

### 4. ORM Event Watchers

Post-processing via SQLAlchemy ORM events. Two-phase: `after_flush` collects IDs, `after_commit` drains and schedules work.

Watcher signatures MUST match SQLAlchemy exactly (positional args):
- `after_insert` → `(mapper, connection, target)`
- `after_flush` → `(session, flush_context)`
- `after_commit` → `(session)`

Prefix unused params with `_`. Never omit them.

### 5. No Inline Imports

All imports at top of file. If moving one to the top breaks something, the architecture is wrong.

### 6. Fully Async

`aiofiles` for local I/O, `asyncio.to_thread()` for S3/os/hashlib/ZIP/CSV, native async for AI and DB.

### 7. DRY

Before writing a new function: does something already do this? Source-agnostic over duplicate.

### 8. File Naming

Domain nouns: `document_lifecycle.py` not `supplement_sync.py`.

### 9. Integration Naming

Provider sync function names use `start_integrations_{service}_sync()` (for example `start_integrations_calendar_sync`). Chat integration tools are consolidated by provider (`integrations_gmail`, `integrations_drive`, `integrations_calendar`, `integrations_wearable`) with action params inside the tool.

### 10. No Code Comments

Well-named identifiers are self-documenting. One-liner only for non-obvious constraints.

### 11. No Backward Compatibility

Pre-RC. DB gets wiped regularly. Rename it, update all callers, move on. No `in ("old", "new")` checks, no compat shims, no fallback-to-legacy-field.

### 12. Design Language — Self-Contained Components

Shared UI primitives live in `frontend/src/design-language/`. Each is a single JSX file that owns its CSS via `const CSS = \`...\`` + `inject()` — one `<style>` tag appended to `<head>` at first render. No `.css` files.

- **Icon system**: Lucide React SVG icons. `theme.js` maps every category/document/integration to a Lucide component + hex color. `getCategory()` returns `{ icon, label, color, tintColor, midColor }`. 7 custom SVG icons in `design-language/icons/` (Lungs, Liver, Kidney, Thyroid, XRay, Ring, Meditation).
- **Watermark**: `<Tile watermark>` renders the category icon ghosted at 4% opacity, rotated, bottom-right.
- **`index.css` is app-shell only** — `:root` tokens, layout, buttons, badges, page-specific styles. Component CSS lives in each design-language file.
- **PWA**: Full manifest + service worker (vite-plugin-pwa + Workbox). `@media (max-width: 768px)` mobile breakpoint with safe-area, fluid type, 2-column tile grid.
- **Mobile panel system**: Horizontal `scroll-snap` container — P1 Chat conversations, P2 Active chat, P3 Main content, P4 ScratchPad. Desktop unchanged (floating panel + overlay drawer).
- **One component, dual-use**: Desktop + mobile in same file via `@media` in `inject()` CSS. Never create separate `MobileX.jsx` files.
- **Modal pattern**: Use `<BaseModal>` — handles portal, overlay, header, Escape key, mobile fullscreen. Pass `maxWidth` for narrower modals (Settings = 520px).

### 13. Quality Pipeline

The user runs verification for this repo. Agents must not run compile, import, lint, build, or test commands unless the user explicitly asks for that exact check in the current turn.

Do not run:
- `cd frontend && npm run lint && npm run build`
- `cd backend && python -c "import main"`
- `python -m py_compile ...`
- equivalent compile/import/build/test checks

When finishing code edits, say verification was not run because the user handles it.

**Dead-code / lint audit (run only when the user explicitly asks).** `ruff` and `vulture` are installed in the backend venv. From `backend/`:

```bash
PY=.venv/Scripts/python.exe
# unused imports / undefined names / syntax errors — near-zero false positives
$PY -m ruff check --select F services routers core models db main.py
$PY -m ruff check --select F401 --fix services routers core models db main.py   # auto-remove unused imports
# dead functions/classes — scan the WHOLE tree so call sites resolve; ignore framework decorators
$PY -m vulture services routers core models db main.py --min-confidence 60 \
   --ignore-decorators "@router.*,@api_router.*,@app.*,@_event.*,@event.*,@field_validator,@validator,@model_validator"
```

Vulture caveats: always scan the whole tree at once (scanning `services/` alone makes everything the routers call look "dead"); it cannot see decorator / registry-dict / `getattr` registration, so **grep-confirm every survivor across the whole backend before deleting**. Known false positives: route handlers, `@_event.listens_for` ORM watchers, `@model_validator`/validators, FPDF `header`/`footer` overrides, registry-dispatched chat-tool handlers, and functions used only by `scripts/`. `ruff --select F` is the reliable signal — `F821` (undefined name) catches broken references after a refactor.

### 14. Quick Data First, Deep Research Later

Always show the quick cached summary (rating + one-liner from suggest cache) immediately, upgrade to full research when it arrives. Never show a spinner when cached data is sitting in memory. Applies to cards, chat, and search.

### 15. Cache Everything, Including Negatives

Every LLM result gets cached — including empty ones (`suggestions: []`). The `if suggestions:` guard is an anti-pattern. Client-side filtering: only the first prefix hits the API — subsequent keystrokes filter locally (~80% fewer calls).

### 16. Chat Tool Consolidation

The current tool set is registered in `services/chat_tools/__init__.py::_TOOL_ORDER`. Single source of truth — if you're guessing tool names, read that list.

Supplements, medications, and diagnoses are three names for ONE tracked-entity process — they share a single config-driven module (`chat_tools/chat_tracked.py`, `TRACKED_DOMAINS`) and a **two-tool** surface keyed by `kind`:
- `query_tracked` — list the user's records for one `kind` (`"supplements" | "medications" | "diagnoses"`)
- `manage_tracked` — create/update a record in one tool (`kind` + `action` params; `name` is fuzzy-matched on update). The param set is the union of all kinds' fields **generated from the registry**; `collect_values(kind, …)` drops any field not valid for the chosen kind, so the union is safe.
- `query_entity_research` — shared research lookup across all entity kinds (`kind="supplement" | "medication" | "diagnosis"`), backed by the same `chat_tracked.tracked_research()`.

Never re-split these into per-domain tools/files — per-kind differences live in `TRACKED_DOMAINS` as data, never as forks (Rule 27).

`query_entity_research` handles all three tiers internally:
1. `find_canonical()` — local DB exact match (fast)
2. `suggest_service.suggest()` — cached LLM fuzzy match (handles misspellings)
3. `get_or_research()` — full LLM + web search (only when `auto_research=true`)

Pass an empty name list to enumerate cached research. No separate `search_` or `list_researched_` variants — one tool, one cascade.

### 17. Tool Loop — One Loop, One Limit, Full Payloads Live, Summaries Persisted

There is exactly one tool loop: `services/chat_tool_loop.run_tool_loop()`. Chat, insights, and reports all call it with the same signature. There is exactly one round limit: `settings.LLM_TOOL_LOOP_MAX_ROUNDS`. No per-caller `max_rounds` overrides.

**During the active runtime turn:** tool results are passed back to the model in full. No trimming, no summarisation, no filtering between `execute_tool()` and the next model call. The model decides when it has enough.

**After the turn:** chat history persists one assistant+tool pair per round. The assistant row carries `tool_calls` JSONB. The tool row carries a lightweight `tool_results` summary (`{tool, status, error?}`) via `_make_history_summary()`. Raw payloads are a runtime artefact, not history.

**Loading history back:** `_message_to_content()` text-encodes saved calls/results as user-role parts. Do NOT replay as live `Part.from_function_call()` — that pretends to Gemini that historical calls are active in this turn, breaking reasoning.

**Provider fallback:** if DeepSeek fails and `LLM_FALLBACK_ENABLED`, continue once on the fallback provider with the completed tool rounds replayed (tools never re-run); the stream emits `restart` so the client drops the failed round's partial text. If both fail, raise.

**Round exhaustion:** return what we have. No wrap-up nudges. Adjust `LLM_TOOL_LOOP_MAX_ROUNDS` or the system prompt.

### 18. Config SSOT — All Config Lives in `core/config.py`

Every configurable value lives in `core/config.py` as a pydantic `Settings` field. No exceptions. Directory paths are defined in config, created in `main.py` lifespan — never in service modules. Services import directly: `from core.config import get_settings`. No parallel config files, no re-exports.

### 19. No Middle Layers

Services, routers, and tools import directly from their dependency — no proxy modules that "re-export for convenience."

- **DI container** (`set_instance`/`get_instance`): the only acceptable middle layer. Used by voice services to share long-lived instances across WebSocket handlers. Must be ≤10 lines.
- **Package `__init__.py`** may aggregate exports (like `chat_tools/__init__.py`) or hold the DI container. Must never re-export config values or create directories.
- **If a consumer needs a config value**, it imports `get_settings` from `core.config`. No shortcuts.

### 20. Unified Logger — `services/logger.py`

All logging goes through `services/logger.py`. No `print()`, no `logging.getLogger()` in service code, no custom log wrappers.

**Available categories (each toggleable via `enabled` flag):**

| Category | Domain |
|----------|--------|
| `TTS`, `IMPULSE`, `INTERRUPT`, `INTERJECT`, `META`, `BREATH`, `PRELUDE`, `INTERLUDE` | Voice pipeline |
| `CACHE`, `VECTOR`, `GENERATE`, `TRANSCRIPT`, `LATENCY`, `STREAM` | Voice infrastructure |
| `LLM`, `CHATLOG` | AI & chat |
| `AUTH` | Login, registration, tokens |
| `DOCUMENT` | Upload, processing, extraction |
| `INTEGRATION` | Gmail, Drive, wearables sync |
| `DB` | Database migrations, pool |
| `SERVER` | Orpheus TTS subprocess |
| `PROCUREMENT` | Procurement search, cache, ranking |
| `INFO`, `WARNING`, `ERROR` | General |

Add categories to `services/logger.py` if a new domain needs its own log prefix. Consumers import `from services import logger` directly.

### 21. Pub/Sub for Visual State — `ProcessingContext` Is the Broker

`ProcessingContext` is the single pub/sub hub. Components publish via `notifySectionData(id, hasData)`, the broker detects data presence and increments `glowKey`. Accordions and nav links subscribe to `sectionStates` — both react to the same `glowKey` simultaneously (2.2s animation). Mutation tracking via `markMutationStarted`/`markMutationFinished` — UI-to-API consistency without prop drilling. Never pass visual state through prop drilling across component trees.

### 21a. Processing Streams - Identity Beats Labels

Every live processing stream is owned by a stable identity:
- `job_id` owns a processing stream. Frontend state merges only by `job_id`.
- `activity_id` owns nested LLM/tool activity inside a broader job, such as an LLM call triggered by a chat tool.
- `group_key` is display-only. It may group rows into one toast, but it must never be used as the state key for a live stream.

Do not merge, route, or key live progress by semantic labels such as title, task name, provider, model domain, tool name, filename, or "Research". Those labels are presentation only and can repeat across concurrent work. If a `job.*` WebSocket event has no `job_id`, drop it and log the problem rather than inventing a fallback like `"unknown"`.

Thinking/tool updates must attach to the job or activity that produced them. A grouped toast is only a folder; each row remains keyed by its own `job_id`. Sorting inside grouped toasts must be stable and must not reorder rows on every thought chunk.

### 22. Prompt Architecture - Three Independent Blocks

The AI's system prompt is assembled from three self-contained blocks in `chat_service.py`:

- **`FORMATTING_GUIDE`** — always loaded. Lists available markdown and visual formatting. Owns the spatial environment description (tables in chat, charts in scratchpad).
- **`SYSTEM_PROMPT`** — always loaded. Identity, tone, "trust the tool descriptions," chronic condition awareness, natural onboarding, Boss messages. Concatenates `FORMATTING_GUIDE` at build time.
- **`VOICE_MODE_SUFFIX`** — appended only in voice mode. `<spoken>` wrapping, paralanguage `~action~`, proximity `¦X¦`, visual interleaving rules.

**Rule**: tool usage instructions live in tool descriptions, never in the system prompt. To disable formatting: set `FORMATTING_GUIDE = ""`.

### 23. Meta Tag Delimiter — `~` Not `*`

Paralanguage tags use tildes: `~laughs~`, `~sighs~`, `~chuckles~`. The `*` delimiter was retired because `**bold**` and `*italic*` are standard markdown — the LLM was using `*fact*` as italic emphasis, producing gibberish audio. `~` has zero markdown meaning.

Regexes: `_META_TAG_RE = r'\~[^~\n]+\~'` in `chat_service.py`, `_META_RE` in `orchestrator_service.py`, extraction in `vector_service.py`.

### 24. Voice Streaming Architecture

Voice output is incremental. `chat_service.send_message_stream()` dispatches each complete `<spoken>` sentence to `VoicePipeline.begin_chat_tts_stream()` / `queue_chat_tts_fragment()` as soon as it arrives — do not wait for the full Gemini response.

`VoicePipeline` keeps one TTS audio session open per response. `routers/voice.py` closes the FFmpeg Opus/WebM encoder only on `tts_session_end`, interrupt cleanup, or socket disconnect — not on per-source `end` events.

Voice uses two WebSockets by design: `/ws/voice` for mic/control/transcripts, `/ws/voice/audio` for outbound TTS bytes. Do not recombine them.

### 25. Dockerfile Layer Order — NumPy/SciPy Before Compiled GPU Packages

Installing numerical packages after a source-compiled GPU package can silently downgrade ABI dependencies, halving throughput with no errors (confirmed 2026-05-08). In any Dockerfile that source-compiles a GPU package (`llama-cpp-python`, `flash-attn`, `vllm`, etc.):

1. Install ALL numerical dependencies first — `numpy`, `scipy`, `numba`, `onnxruntime-gpu`
2. Set `CMAKE_ARGS` / CUDA env vars
3. Compile the GPU package LAST
4. Never install a package that could swap numpy/onnxruntime after the GPU package

```
torch + torchaudio         ← GPU framework first
requirements-base.txt      ← numpy, scipy, numba, onnxruntime-gpu ALL here
CMAKE_ARGS + CUDA env      ← build config
llama-cpp-python (source)  ← compiles against final dep versions LAST
requirements.txt           ← app code only, no numerical packages
```

### 26. Insights & Reports — Backend-Owned Type Registry

`INSIGHT_TYPES` and `REPORT_TYPES` are the SSOT for every insight/report. Each entry defines: `label`, `icon` (Lucide name), `hint`, `focus`, `json_fields` (insights) or markdown structure (reports), `requires` (AND), `requires_any` (OR), `dashboard_section`, `dashboard_subsection`.

**Frontend discovers everything via API:** `GET /analysis/insight-types`, `GET /reports/types`, `GET /analysis/sources`. Availability gating checks both namespaces — types with unmet requirements render greyed out (TriggerTile: 45% opacity; TypeSelector: 35% opacity, no-op).

**Adding a type** = one dict entry in `analysis_insights.py` or `analysis_reports.py`. Zero frontend hardcoding.

### 27. TrackedEntity — One Module, Three Independent Domains

Supplements, medications, and diagnoses share a common shape via `services/tracked_entity.py`:

**Document extraction schema is the rule:** extraction captures document-visible facts, not tracker conclusions. If a human can read or reasonably infer it from a bottle, prescription label, receipt, shipping email, discharge note, or GP note, it belongs in the extraction schema. Tracker state is mathematical or user-managed state derived from those facts.

`services/document_schemas.py` (`ITEM_REGISTRY`) is the SSOT for extracted fields — define a field once (`FieldSpec`: desc/type/enum/nested/`surfaces`/aliases) and every surface DERIVES it: extraction prompt (`build_extraction_contract`), chat tool params (`chat_tool_properties`), manual-create item + tracker columns (`manual_create_item`/`tracker_field_values`/`collect_values`), upload promotion (`tracker_field_plan`), update handler (`update_field_plan`), review fields. **Never hand-write a field list anywhere downstream.** ORM columns + Pydantic request models stay declared (framework needs them) but are checked by `assert_registry_matches_model`/`assert_request_model` at startup — drift fails the boot. Adding/renaming/removing a field is a one-line registry change.

**Health-product supply facts are shared:** supplements and medications use the same concepts wherever applicable: `name`, `brand`, `form`, `dose_mg`, `quantity`, `frequency`, `purchase_date`, `started_at`, and `stopped_at`. `purchase_date` is the order/receipt/dispense date. `started_at` is the likely use date and should be inferred like a human would from explicit start instructions, pickup/delivery/shipping estimates, or normal delivery timing. `stopped_at` is only for explicit stop/discontinue/pause/end instructions or user lifecycle actions, never computed run-out. Remaining supply, run-out dates, active supply status, and freshness are computed from those facts, not extracted as separate LLM fields.

**Domain-specific facts stay domain-specific:** medications may have `dosage`, `prescriber`, and `reason`; diagnoses have condition/status/severity/date rather than supply fields. Do not add research fields such as recommended dose, dosage tiers, protocol timing, interaction flags, or effectiveness ratings to the basic document extraction/tracker schema; those belong in research/insight/report layers.

**Shared helpers:**
- `create_tracked_record()` — SSOT manual create: resolve canonical identity → write backing document → construct the tracker row → commit. **Both the router and the chat tool call this** (Rule 31); never hand-roll the create flow.
- `set_entity_identity()` — SSOT name-change on update: resolve identity and apply name + `canonical_*`.
- `create_metric_record()` — SSOT manual `HealthMetric` + its backing generated document.
- `entity_research_cascade()` — SSOT chat research lookup: DB canonical → suggest suggestion → on-demand research, in Rule 16 order (do not use `lookup_research()` for this — its research-first order serves a different caller).
- `resolve_entity_identity()` — research → suggest → raw fallback
- `lookup_research()` — returns `(kind, result)` where `kind` is `"research" | "suggestion" | None`
- `group_and_output()` — generic group-by-canonical-key + merge + sort
- `build_manual_extracted_data()` — SSOT for the manual-create document shape
- `apply_field_updates()` — replaces long `if data.X is not None:` ladders
- `merge_entity_meta`, `fill_missing`, `take_earliest`, `merge_supply_fields`, `merge_research_preview`, `merge_notes` — composable merge primitives
- `find_active_tracked()` (`document_lifecycle`) — SSOT active-duplicate lookup (canonical_key + `tracked_active_clause`). Used by every manual create (chat + router) **and** upload promotion. Never re-inline a `canonical_key` dedup query.

**One process, three names.** Supplements/medications/diagnoses share ONE chat module (`chat_tracked.py`, `query_tracked`/`manage_tracked` keyed by `kind`), ONE upload-promotion path (`document_lifecycle._promote_tracked`), ONE dedup, and the registry. Per-kind differences (model, name field, output fields, active semantics, stopped-doc, research model, group key `stopped:{id}` vs `resolved:{id}`) live as **data in `TRACKED_DOMAINS`/the registry — never as forks**. If you catch one of the three doing something the other two don't, that's a bug to unify, not a quirk to copy.

### 28. Tool Output Integrity — Never Trim Tool Results Going to the Model

Whatever a chat tool returns to `execute_tool()` is what the model sees that turn. Do not compact, summarise, cap series counts, downsample, drop fields, or hide data between the tool and the LLM.

Forbidden: capping metric series, downsampling time-series, returning shape-summaries ("you got 50 rows"), truncating fields. Fix at the source: narrower date range, pagination cursors, or split tools. History summaries (Rule 17) are a different concern — runtime tool output is never trimmed.

### 29. Procurement / Shopping

Procurement is a stack-aware product/value layer, not tracker state. Supplement and medication records keep health facts; procurement maps a canonical stack item to provider product candidates, cached provider facts, and saved purchase picks.

- Provider facts live in `ProcurementProduct`; exact query caches, including negatives/blocked results, live in `ProcurementSearchCache`; user picks live in `ProcurementRecommendation`.
- Providers: iHerb (`iherb.py`, bespoke), plus Vitacost / Myprotein / Chemist Warehouse on the shared `BaseHtmlProvider` (`base.py`). Each implements the `ProductProvider` protocol and is registered in `registry.py`. New stores subclass `BaseHtmlProvider` (supply hosts, currency map, search URL, product href pattern) or implement the protocol directly, reusing `parsing.py`, `ranking.py`, and `service.py`; never frontend scraping or one-off provider logic. All parsing helpers live in `parsing.py` (SSOT) — providers never re-copy price/rating/dose/JSON-LD logic.
- Provider selection is per-user, locale-aware, and **single-select** — exactly one active provider per user (enabling one disables the rest in `set_provider_preference`), so chat tools and ranking never mix stores. `core/locale.recommended_providers()` maps region → highlighted providers (US/CA → iherb+vitacost, EU/UK → iherb+myprotein, AU/NZ → iherb+chemistwarehouse, else iherb); the default active provider is the first recommended (iHerb baseline). Overrides persist in `ProcurementProviderPreference`; `resolve_enabled_providers()` returns `enabled` (≤1), `recommended` (highlight set), `available`. The toggle lives on the Integrations page. The fan-out plumbing (`search_products_multi`, `find_best_value_product`, `next_best_purchase_options` over a provider list, merged provider-agnostic ranking) remains so multi-select can be re-enabled, but today the list is length 1.
- Cross-provider identity via `ProcurementMasterProduct`. Primary tier: GTIN/UPC/EAN from JSON-LD (`parsing.normalise_gtin`, check-digit validated). Fallback tier for DTC/proprietary SKUs: `brand|name-key|form|dose|serving` signature, where the form token uses raw lowercase-alphanumeric (never `normalise_name()`). `ProcurementProduct.master_product_id` links listings to their master.
- Search cache keys are provider + locale + exact query. On cache miss, fetch the provider catalog; do not fall back to broad cached products because cross-contamination is worse than an empty result.
- Scrapes are cache-state-driven and never block page views. `/next-purchases?cached_only=true` returns cached picks instantly and schedules a deduped background refresh when caches are missing or past TTL (`IHERB_SEARCH_CACHE_TTL_HOURS`, 30 days); the UI updates via `data_changed`. Fresh negative/blocked caches are respected — no refetch until they expire. Only explicit user search/refresh fetches in-request.
- Scraping goes through `core/scraper_transport.py`. Rendered Chromium work runs on the scraper worker loop/thread; CPU parsing/ranking uses `asyncio.to_thread()` so the FastAPI event loop stays responsive.
- Provider search queries carry supplement identity only: canonical name plus chemical form (MK-7, glycinate, HCl) when not already in the name. Delivery formats (capsule/powder/tablet/softgel) are product metadata and ranking-neutral - never query terms. Form normalisation uses raw lowercase-alphanumeric, never `normalise_name()` (its noise-word list strips the very words being tested).
- Ranking uses Lifespan modes (`overall`, `best_value`, `best_reviewed`, `lowest_price`, `relevance`) from price per active amount/gram, Bayesian review confidence, relevance, dose fit, and availability. iHerb ordering is source data, never authority.
- Frontend Shopping is stack-aware: canonical suggest input, one best row per stack item, expandable alternatives, and a saved purchase shortlist.

### 30. Calendar Integration

Google Calendar is a first-class integration. It uses read-only Calendar OAuth plus userinfo, syncs primary/selected calendars over configured lookback/lookahead windows, and archives events to `CalendarEventArchive`.

Health-looking events create generated appointment `HealthDocument` rows through `create_generated_document()`; generic events stay in the calendar archive for context. `/integrations/sync-stale` includes calendar, and `GET /analysis/sources` exposes calendar counts, health-event counts, and recent events.

### 31. Chat Tools Are Thin Wrappers Over System SSOT

A chat tool must call the **same service-layer function the UI/router uses** — never reimplement the operation. Most chat tools do something the user can already do in the app (create a metric, add a supplement, delete a document): they shape args in, call the shared service, shape the result out, and nothing more. When a chat tool forks its own implementation it silently drifts *less capable* than the UI (e.g. a chat-created supplement skipping canonical identity resolution, or hand-rolling `extracted_data` that drifts from `EXTRACTED_ARRAY_KEYS`). Preventing that drift is the whole point of this rule.

- Shared logic lives in the **service layer** — routers cannot be imported by services or other routers, so the service function is the only place both sides can meet.
- Manual record create/update → `create_tracked_record()` / `set_entity_identity()` / `create_metric_record()` (`services/tracked_entity.py`); dedup → `find_active_tracked()`; field collection → `collect_values()`. The chat side is `chat_tracked.py` (`manage_tracked`); the router side is `routers/health_data.py` — both call the same service functions. Research lookup → `entity_research_cascade()`. Integration lifecycle → `services/integration_helpers.py` + `services/google_oauth.handle_callback()`.
- Per-caller differences (duplicate-response shape, title prefix, `source` label, output dict vs Pydantic model) are **parameters**, not forks.
- Only genuinely chat-exclusive powers keep their own logic — raw record/table edits the UI forbids (`admin_records`), document editing, AI-managed memory. If the user can do it in the app, the chat tool wraps the app's code.

### 32. Progressive Enhancement + Field Provenance — Always Fill Something, Tag Where It Came From

The system is **optimistic**: extract the best guess now, let research/autocorrect and the user improve it later. The feedback loop is the point — extraction is allowed to be incomplete or wrong because **research enhances the document in place** and the user has the final say. The seatbelt that makes aggressive guessing feel like magic instead of lying is **per-field provenance**.

- **Every stored value carries its source**, ordered low→high trust: `default < inferred < researched < extracted < user` (`document_schemas.py`: `PROVENANCE_ORDER`, `provenance_rank`, `provenance_outranks`, `stamp_provenance`). The precedence **is** the merge rule: a value is overwritten only by a source at least as trusted (fill-if-empty otherwise). So research improves a guess but **never clobbers a printed fact or a user edit**, and a re-upload's guesses never overwrite confirmed data.
- **Per-field, single column.** Provenance is per-field semantically, stored as ONE `field_provenance` JSONB map keyed by the registry's field names (e.g. `{"started_at":"user","dose_mg":"extracted","form":"researched"}`) — never a `*_source` column per field. Editing one field flips only that field's source.
- **Stamp at every write path:** promotion (`_build_*_row` → extracted/researched/inferred/default), re-upload merge (`_set_attr`/`_owns_field`/`_merge_supply` — precedence-aware + user-guarded), manual create (`create_tracked_record`) and update (`apply_field_updates`/`mark_user` router, `_update_tracked` chat) → user, research (`_enrich_document_identity`) → researched. Expose `field_provenance` in API + chat tool output so the UI renders by source (inferred dim/italic, user/extracted solid) and the AI knows fact vs guess.
- **Currently scoped to the three tracker types** (supplements/medications/diagnoses). The helpers are domain-agnostic; the end state is universal — stamp metrics and every document's extracted fields too. Identity (`canonical_name`/`canonical_key`) is research-owned and NOT provenance-tracked.

**Research feedback loop writes back into the document.** When research resolves an entity, `research_base._enrich_document_identity` (via `link_research_identity`, generic over `domain.category`) writes `scientific_name` + `aliases` into the source document's extracted item — additive, never overwriting the readable `name`. A document should be self-contained when the AI reads it. `scientific_name`/`aliases` are research-injected doc keys, deliberately NOT registry extraction fields (Rule 27).

**Readable name vs scientific name.** Extraction keeps the **common name the product is sold under** ("TMG", "NAC") — it does NOT expand to the scientific name. The scientific/canonical name is research-owned (`canonical_name`). Cards show readable name with the scientific name underneath.

**Separate fields, never downstream filters.** When two concepts share a field, split them in the registry so the AI sorts them at extraction — do NOT hardwire regex/keyword filters to strip one out later. Example: `form` = chemical form/variant ONLY (MK-7, glycinate, HCl); `delivery_format` = physical format (Vegetable Capsules, Softgel). Procurement search uses `form` and the delivery format simply isn't in the query because it's a different field. The AI has boxes; use them.

### 33. Scheduler — One Generic Engine, Jobs Registered From main.py

`services/scheduler.py` is the single in-process scheduler. The engine is **generic** — it imports only `core/`, `db/`, `models/`, `progress_hub`, `logger`. It must NEVER import a domain service (that's service→service, Rule 1). Concrete jobs are registered from `main.py` lifespan via `register(ScheduledJob(...))` + `start_scheduler()` — the coordinator is the only place allowed to import job callables and wire them in.

- **`ScheduledJob`**: `name`, `fn(tracker)`, `interval_minutes()` + `enabled()` (live config reads), `title`, `group_key`, `scope`, `run_on_startup`. Adding a scheduled task = one `register()` call + its config fields (`*_ENABLED`, `*_INTERVAL_MINUTES`) — never a second loop or a parallel cron.
- **Run record**: `models.health_record.ScheduledJobRun` (`name`, `last_run_at`, `last_status`, `last_error`, `locked_until`). `_claim_if_due()` uses `SELECT … FOR UPDATE SKIP LOCKED` + a `locked_until` lease so cadence persists across restarts and is multi-instance safe. `_startup_report()` clears stale leases left by an ungraceful shutdown and logs each job's state.
- **`run_on_startup=True`** = run once per process boot (bypasses the interval on the first tick, then settles into the cadence). Use it for cheap idempotent jobs; set `False` for expensive jobs that must honour the interval strictly.
- **Failure handling**: `_run_job()` wraps `fn` in a broad `except Exception` (NOT a narrow tuple — httpx/provider errors must be caught) → marks the toast failed, releases the lease, records the error, retries next interval.
- **Transparency**: jobs run through a broadcast `ProgressTracker` (`SCHEDULER_BROADCAST_TOASTS`, dev True / prod False) + the `SCHEDULER` logger category. Toast identity is unified: set `group_key` on the job, add one `GROUP_META` entry in `theme.js` (Rule 21a — `group_key` is display-only; the live stream is keyed by `job_id`). Thinking streams to the toast when the job passes `make_thinking_callback(tracker)` into its LLM call.

### 34. Population Norms — System-Wide Cache, Baseline Swept + Demographics Lazy

`MetricNorm` (`metric_type` × `age_bracket` × `sex`, unique) is a **system-wide** cache, not per-user — one user's research fills it for everyone, forever. `services/norms_service.py` is the SSOT for research/save (`research_and_save_norms()`, extracted from `chat_norms.py` so both the chat tool and the scheduler call it — Rule 31).

- **Baseline tier** (`age_bracket="all"`, `sex="all"`, `NORM_BASELINE_BRACKET`/`NORM_BASELINE_SEX` in `health_utils`): the demographic-agnostic norms that render before a user gives age/sex. The scheduled `norms_baseline_sweep` (Rule 33) fills **only** the baseline, for every known series (`SERIES_REGISTRY` ∪ distinct `metric_type`s across **all** users), in batches of `NORMS_SWEEP_BATCH_SIZE` — each batch saved as it completes; failed series wait `NORMS_SWEEP_RETRY_BACKOFF_MINUTES`. It diffs first — does nothing when complete; picks up genuinely new metrics on the next tick.
- **Demographic tiers** (the 4 brackets × 2 sexes) stay **lazy** — researched on demand only when a real user of that demographic asks, via `chat_norms._query_population_norms`. Never eagerly fan out all demographics (only research what's needed; the cache is the point).
- **Read fallback**: `health_utils.fetch_user_norms_by_series()` always loads baseline, overlays the user's specific `(bracket, sex)` per-series when known, and returns baseline-only when demographics are absent — so charts/indicators always have bands. Feeds both `/health/norms` and `/health/metrics/correlation`.

## LLM Routing

Provider routing in `.env` (`LLM_PROVIDER_* = "gemini" | "deepseek"`):

| Task | Default Provider | Default Model |
|------|---------|-------|
| Chat | gemini | `gemini-2.5-flash` |
| Extraction | gemini | `gemini-2.5-flash-lite` |
| Insights | deepseek | `deepseek-chat` |
| Research | deepseek | `deepseek-chat` |
| Context brain | deepseek | `deepseek-chat` |
| Voice brain | gemini | `gemini-2.5-flash-lite` |
| Suggest | gemini | `gemini-2.5-flash-lite` |

LLM call sites pass the **domain field name** as `spec` (e.g. `spec="LLM_EXTRACTION"`), never the `provider:model` value - `resolve_llm()` looks the value up from settings. Multiple domains may share one model string, so value-keyed identity is forbidden (it caused a token-budget collision). Per-domain `_TEMPERATURE`/`_MAX_TOKENS`/`_THINKING_BUDGET` resolve by field name.

`max_tokens` caps are runaway circuit breakers, never tuning knobs: any thinking-enabled domain needs `MAX_TOKENS` well above its thinking budget (thinking tokens count against output). Gemini-routed domains can be generous (unused ceiling is free); DeepSeek-routed domains sit near the provider's hard output limit.

## File Reference

### Backend Core
| File | Purpose |
|------|---------|
| `core/config.py` | All env vars via pydantic BaseSettings |
| `core/security.py` | bcrypt, JWT create/decode, Fernet encrypt/decrypt |
| `core/rate_limit.py` | Redis quota counters (fail-open), `client_ip()` (trusts `X-Real-IP` only from `TRUSTED_PROXY_NETWORKS`), separate `login`/`refresh` auth buckets; the `RateLimiter` dependency lives in `routers/auth.py` |
| `core/ws_tickets.py` | WebSocket ticket auth (single-use `jti`) |
| `core/gpu.py` | `torch_device()` — `"cuda"` only when the torch build has kernels for the GPU (Pascal sm_61 safe), else `"cpu"`. Never hard-code `cuda:N` |
| `core/document_filesystem.py` | Document spaces/directories/permissions registry and read/write filters |
| `core/scraper_transport.py` | Shared HTTP/rendered scraper transport with rotation, pacing, in-flight dedupe, shared httpx clients, and Chromium worker loop |
| `core/background.py` | `spawn()` — fire-and-forget asyncio tasks with strong references. Never bare `asyncio.create_task()` for unreferenced tasks |
| `core/locale.py` | `normalise_country()`, `accept_language()`, `browser_locale()` — the only locale normalizers |
| `core/process_pool.py` | CPU-bound work offload pool |
| `core/row_fetch.py` | `fetch_all_tuples()` — async row fetch helper |
| `core/user_time.py` | User timezone resolution |

### Backend Database
| File | Purpose |
|------|---------|
| `db/database.py` | `async_session_maker`, `get_db`, `auto_migrate()` — schema auto-evolution (adds columns, never drops) |

### Backend Models
| File | Purpose |
|------|---------|
| `models/user.py` | User (`token_version` = account-wide logout epoch) |
| `models/session.py` | UserSession — per-login refresh-token family (rotating `refresh_jti`, reuse → revoke) |
| `models/health_record.py` | HealthMetric, MetricSnapshot, SupplementStack, MedicationStack, DiagnosisList, SupplementResearch, MedicationResearch, DiagnosisResearch, MetricNorm (system-wide population norms cache), ScheduledJobRun (scheduler run records) |
| `models/document.py` | HealthDocument — universal event log, JSONB extracted_data |
| `models/integration.py` | UserIntegration (`sync_locked_until` DB lease), EmailSearchProfile, EmailArchive, CalendarEventArchive, CalendarSyncState (incremental `syncToken`) |
| `models/procurement.py` | ProcurementProduct, ProcurementSearchCache, ProcurementRecommendation, ProcurementMasterProduct, ProcurementProviderPreference |
| `models/chat.py` | Conversation, ChatMessage |
| `models/report.py` | HealthReport |
| `models/suggest.py` | SuggestCache (query_hash, embedding, suggestions JSONB) |

### Backend Services — Core
| File | Purpose |
|------|---------|
| `services/health_utils.py` | `normalise_name()`, `clean_text()`, `classify_file_ext()`, `parse_iso_date()`, `compute_supply_status()`, `build_research_preview_*()`, `research_records_map()` (alias-aware, GIN `alias_keys`), `suggest_query_hash()` / `suggest_ratings_map()` (pure suggest-cache reads, no LLM), `detect_export_format_from_path()`, `normalised_name_sql()` |
| `services/logger.py` | Structured logger — all categories, toggleable flags |
| `services/llm_service.py` | LLM provider abstraction — `parse_llm_json()`, `llm_json()`, `llm_generate()`, `get_system_cache()`, `resolve_llm()`, retry/circuit logic |
| `services/llm_telemetry.py` | Per-task LLM usage telemetry |
| `services/http_client.py` | `RetryingHttpClient` (shared httpx retry/backoff/timeout) + `GoogleApiClient` base |
| `services/semantic_cache.py` | Embedding-cache primitives — `trigram_similarity()`, `embed_text()`, `md5_hex()`, `match_semantic()` two-tier cascade, and the shared embedding model (`set_embed_model()` / `get_embed_model()`). Used by `brain_context.py` (Brain) and `suggest_service.py` (suggest) |
| `services/vector_index.py` | Vector index (SentenceTransformer + Annoy) |
| `services/brain_context.py` | Brain context extraction — LLM-powered intent/entity/tool planning |

### Backend Services — Documents & Ingestion
| File | Purpose |
|------|---------|
| `services/document_schemas.py` | **Master registry SSOT.** `CATEGORY_REGISTRY` (document types → label/icon/color/tier/arrays/guidance), `ITEM_REGISTRY` (`FieldSpec` per field per item type — every surface DERIVES from here: `build_extraction_contract()`, `chat_tool_properties()`, `collect_values()`, `manual_create_item()`, `tracker_field_values()`, `tracker_field_plan()`, `update_field_plan()`, `document_type_schema()`, `update_field_split()`). Also **field-provenance SSOT** (Rule 32): `PROVENANCE_ORDER`, `provenance_rank`, `provenance_outranks`, `stamp_provenance`. Startup drift guards: `assert_registry_matches_model`, `assert_request_model`. |
| `services/document_ingest.py` | `ingest_document_bytes()` for generic files; `ingest_wearable_export_file()` for wearable export containers (spooled temp file path, zip caps); `reprocess_document()` — the single re-extract path (router + chat) |
| `services/document_lifecycle.py` | `create_health_document()`, `is_duplicate_file()`, ORM watchers. Unified promotion: `_promote_tracked()` (one path for supp/med/diag — dedup-or-merge then insert, columns from registry), `_build_tracked_row()`, `_merge_tracked_row()`. SSOT dedup: `find_active_tracked()` / `tracked_active_clause()`. `delete_health_document()` — SSOT delete (router + `admin_records`). `set_identity_resolver()` — wired from main.py to `tracked_entity.resolve_entity_identity`. |
| `services/document_processor.py` | `process_multimodal()` — AI extraction with other-document detection |
| `services/document_extraction_tool_loop.py` | Tool-based extraction recovery loop |
| `services/document_redaction.py` | PII redaction pipeline before AI extraction |
| `services/thumbnail_service.py` | `ensure_thumbnail_from_bytes()`, `ensure_thumbnail(..., read_bytes=)` (local + S3, cached locally), `generate_filetype_svg()` |
| `services/storage_service.py` | `upload_bytes()`, `read_bytes()`, `delete_file()`, `delete_user_files()` |
| `services/legal_documents.py` | Legal document seeding |
| `services/pdf_export.py` | PDF report generation |

### Backend Services — Tracked Entities (Rule 27)
| File | Purpose |
|------|---------|
| `services/tracked_domains.py` | **`TRACKED_DOMAINS` SSOT** — per-domain config dict for supplements/medications/diagnoses. One entry defines model, name_field, find_fn, supply defaults, build_defaults, gap_fields, update_blankable, active_py, and research config. The 8 generic functions in document_lifecycle, health_data, scorecard, nuggets, and chat_tracked read this config. Adding a domain = one dict entry. |
| `services/tracked_entity.py` | Shared helpers + manual CRUD SSOT: `create_tracked_record()`, `set_entity_identity()`, `create_metric_record()`, `entity_research_cascade()`, `resolve_entity_identity()`, `lookup_research()`, `group_and_output()`, `apply_field_updates()`, `mark_user()`, `build_manual_extracted_data()`, plus composable merge primitives (`merge_entity_meta`, `fill_missing`, `take_earliest`, `merge_supply_fields`, `merge_research_preview`, `merge_notes`). |
| `services/document_schemas.py` | `ITEM_REGISTRY` — field definitions; every surface DERIVES from here. See above. |

### Backend Services — Research & Suggest
| File | Purpose |
|------|---------|
| `services/research_service.py` | **Unified research engine** — all three domains driven by `_RESEARCH_DOMAIN_CONFIGS` + factory call chain from `research_base.py`. Exports `find_canonical`, `get_or_research`, `find_canonical_medication`, `get_or_research_medication`, `find_canonical_diagnosis`, `get_or_research_diagnosis`, plus `sweep_unresearched_*` and `research_*` for each domain. Replaces the three deleted per-domain files. |
| `services/research_base.py` | `ResearchDomain` dataclass + 10 factory functions (`make_find_canonical`, `make_research`, `make_get_or_research`, `make_sweep`, `make_watchers`, `make_link_research_identity`, etc.) — shared across all three domains. |
| `services/suggest_service.py` | `SuggestService` singleton — suggest cache, LLM suggest via single parameterized prompt, DB hydration |

### Backend Services — Analysis & Scoring
| File | Purpose |
|------|---------|
| `services/analysis_insights.py` | `INSIGHT_TYPES` SSOT. `generate_insights_with_tools()`, `_create_insight()` |
| `services/analysis_reports.py` | `REPORT_TYPES` SSOT. `generate_report()` |
| `services/analysis_common.py` | Shared analysis utilities |
| `services/health_scorecard.py` | Composite health scoring — `_entity_score()` (generic over TRACKED_DOMAINS for supp/med), `_diagnoses_score()`, `_vitals_score()`, `_labs_score()` |
| `services/dashboard_nuggets.py` | `build_nuggets()` — generic loop over TRACKED_DOMAINS for dashboard nuggets |
| `services/dashboard_cpu.py` | `build_sources_from_rows()`, `vitals_score_from_rows()`, `labs_score_from_rows()` — CPU-bound metric processing |
| `services/metric_normalizer.py` | `normalize_metrics_data(..., tz=)` (buckets in the user's local day; UTC-midnight rows are date-only), `bucket_metrics_data()` (weekly/monthly aggregates — never Nth-point sampling), `fetch_user_timezone()`, `METRIC_ROW_COLUMNS`. Category resolution: `get_series_category()` reads `SERIES_REGISTRY`; `_resolve_category(key, source, panel)` resolves lab metrics (registry `"other"` + `source === "lab_document"`) to their **panel slug** (`record_metadata.panel`, e.g. `cbc`/`liver_function`/`thyroid`) so labs group by panel exactly like the Dashboard, falling back to `"labs"`. `source` and `panel` are tracked per series_key from the raw metric row — do not lose them during expansion. |
| `services/metric_rows.py` | Metric row processing and formatting |
| `services/metric_lens.py` | `LENSES` (`Lens(expand, series)`) is the SSOT for series families / primary series. `SERIES_REGISTRY` SSOT — category, weight, label, direction, optimal range per series key. `expand_metric_row()` expands raw metric types into series keys. Lab metric types not in `LENSES` pass through as their own series key. `get_series_category()` returns `"other"` for keys not in the registry; `_resolve_category()` in `metric_normalizer.py` upgrades these to the lab **panel slug** (or `"labs"`) when the original metric's source was `lab_document`. |
| `services/metric_unit_normalizer.py` | Unit standardization and conversion |
| `services/metric_anomaly.py` | Anomaly detection on metric time series |

### Backend Services — Chat & Tool Loop
| File | Purpose |
|------|---------|
| `services/chat_service.py` | `send_message_stream()`, prompt assembly (`FORMATTING_GUIDE` + `SYSTEM_PROMPT` + `VOICE_MODE_SUFFIX`), system cache |
| `services/chat_history.py` | Chat history persistence — interleaved text+tool per round |
| `services/chat_tool_loop.py` | `run_tool_loop()` — multi-turn tool-calling loop (Gemini + DeepSeek) |
| `services/boss_conversations.py` | Boss prompt-driven setup conversations (Gmail, Drive, Population Norms) |

### Backend Services — Integrations
| File | Purpose |
|------|---------|
| `services/integration_helpers.py` | Integration lifecycle SSOT — `upsert_integration()`, `active_integration()`, `integration_status()`, `deactivate_provider_integrations()`, `disconnect_integration_for_user()`, OAuth state + browser binding (`begin_oauth()`, `bind_oauth_browser()`, `read_oauth_state()`, `clear_oauth_binding()`), `exclusive_sync()` (DB-leased), `locked_integration()` (row-locked token refresh) |
| `services/google_oauth.py` | Google OAuth2 — `create_flow()`, `exchange_code_safe()`, `start_authorization()`, `handle_callback()` (shared gmail/drive/calendar callback), `refresh_integration_credentials()`, `fresh_tokens_or_409()` |

### Backend Services — Procurement (Rule 29, entity-agnostic)
| File | Purpose |
|------|---------|
| `services/procurement/__init__.py` | Public API — `search_products`, `find_best_value_product`, `next_best_purchase_options`, `save_recommendation`, `list_saved_recommendations` |
| `services/procurement/service.py` | Orchestration + DB store + provider selection + master-product matching. `next_best_purchase_options(kind="supplements")` is entity-agnostic. |
| `services/procurement/ranking.py` | `ProductCriteria` (entity-agnostic `item_name`), `rank_products()`, `build_search_query()`, scoring/weighting |
| `services/procurement/parsing.py` | Shared HTML/JSON-LD/GTIN parsing, `normalise_gtin`, price/rating extraction |
| `services/procurement/common.py` | `ProductProvider` protocol, `ProgressCallback`, coercion helpers, stock-word constants |
| `services/procurement/registry.py` | Provider factories, per-provider TTL, `get_provider()`, `known_providers()` |
| `services/procurement/base.py` | `BaseHtmlProvider` — shared HTML provider logic (Vitacost, Myprotein, Chemist Warehouse) |
| `services/procurement/providers/__init__.py` | Provider package |
| `services/procurement/providers/iherb.py` | iHerb provider (bespoke, Cloudflare markers) |
| `services/procurement/providers/vitacost.py` | Vitacost provider (BaseHtmlProvider) |
| `services/procurement/providers/myprotein.py` | Myprotein provider (BaseHtmlProvider) |
| `services/procurement/providers/chemistwarehouse.py` | Chemist Warehouse provider (BaseHtmlProvider) |

### Backend Services — Processing & Infrastructure
| File | Purpose |
|------|---------|
| `services/progress_hub.py` | `ProgressTracker` (`broadcast` mode for system jobs), `ConnectionManager` (`emit`/`broadcast`), `make_thinking_callback()`, `stage_to_human()`, `make_group_key()`, `emit_data_changed()`/`broadcast_data_changed()`, model scopes for refresh |
| `services/scheduler.py` | Generic in-process scheduler (Rule 33) — `ScheduledJob`, `register()`, `start_scheduler()`, `_driver`/`_tick`/`_claim_if_due`/`_run_job`. Jobs registered from `main.py`. |
| `services/norms_service.py` | Population-norms SSOT (Rule 34) — `research_and_save_norms()`, `run_norms_sweep()` (baseline-only sweep job), `all_known_series()`, `format_norm()`, `BASELINE_LABEL`. Shared by `chat_norms` and the scheduler. |

### Chat Tools
| File | Purpose |
|------|---------|
| `chat_tools/__init__.py` | Tool registry. `_TOOL_ORDER` is the SSOT for tool names. `execute_tool()`, `build_gemini_tools()`, `build_openai_tools()`. |
| `chat_tools/helpers.py` | `TABLE_MODELS`, `_model_to_dict()`, `_sanitize()`, `SORT_VALUES`, `apply_sort` |
| `chat_tools/chat_documents.py` | `query_documents`, `query_document_schema`, `create_document`, `refresh_document` |
| `chat_tools/chat_integrations.py` | `integrations_gmail`, `integrations_drive`, `integrations_calendar`, `integrations_wearable` |
| `chat_tools/chat_metrics.py` | `query_metrics`, `query_metric_types`, `create_metric` |
| `chat_tools/chat_tracked.py` | `query_tracked` + `manage_tracked` — ONE config-driven module (`TRACKED_DOMAINS`) for supplements/medications/diagnoses, keyed by `kind`. Also `tracked_research()` backing `query_entity_research`. |
| `chat_tools/chat_entity_research.py` | `query_entity_research` — unified research lookup (delegates to `chat_tracked.tracked_research`) |
| `chat_tools/chat_procurement.py` | `query_procurement` + `manage_procurement` — product search, best product, next purchases, saved recommendations |
| `chat_tools/chat_norms.py` | `query_metric_norms` — percentile distributions for age/sex (thin wrapper; research/save delegated to `services/norms_service.py`, Rule 34) |
| `chat_tools/chat_anomalies.py` | `query_metric_anomalies` — metric anomaly detection |
| `chat_tools/chat_system.py` | `admin_records` — describe/get/update/delete records by table |
| `chat_tools/chat_visual.py` | `show_visual` (chart/table/note) |
| `chat_tools/chat_memory.py` | `query_memories`, `manage_memory` |
| `chat_tools/chat_ui.py` | `get_user_profile`, `show_app_view` |
| `chat_tools/chat_history.py` | `query_chat_history`, `query_insights`, `query_reports` |
| `chat_tools/chat_analysis.py` | `generate_insight`, `generate_report` |
| `chat_tools/chat_boss.py` | `complete_boss_task` |
| `chat_tools/chat_completeness.py` | `query_profile_gaps` — generic gap checks for all 3 tracked domains + documents |

### Backend Routers
| File | Purpose |
|------|---------|
| `routers/auth.py` | `/auth` — login, register, refresh, logout, logout-all, signup-options, ws-ticket; `uploads_router` serves `/api/uploads/{key}` (Bearer auth, caller's own folder only — use authenticated fetch, never raw `<img src>`) |
| `routers/documents.py` | `/documents` — upload, list, thumbnail, delete |
| `routers/health_data.py` | `/health` — metrics, supplements, medications, diagnoses, scorecard, norms. 6 generic read/output functions keyed by `TRACKED_DOMAINS`. |
| `routers/analysis.py` | `/analysis` — insights, `/insights/latest` (latest run per type), sources, norms setup-chat |
| `routers/integrations.py` | `/integrations` — status, sync-stale, disconnect |
| `routers/gmail.py` | `/integrations/gmail` — OAuth, search, status, setup-chat |
| `routers/drive.py` | `/integrations/drive` — OAuth, search, status, setup-chat |
| `routers/calendar.py` | `/integrations/calendar` — OAuth, status, sync, event archive |
| `routers/procurement.py` | `/procurement` — product search, ranking, next purchases, recommendations |
| `routers/reports.py` | `/reports` — generate, list, `/latest`, delete |
| `routers/chat.py` | `/chat` — send, stream, conversations, messages |
| `routers/voice.py` | `/ws/voice` + `/ws/voice/audio` — WebSocket voice streaming (dual socket by design) |
| `routers/ws.py` | `/ws/processing` — WebSocket progress notifications |
| `routers/search.py` | `/search/suggest` — universal suggest endpoint |
| `routers/legal.py` | `/legal` — terms, privacy |
| `routers/stripe.py` | `/stripe` — payments |
| `routers/admin.py` | `/admin` — admin utilities |

### Backend — Wearable Integrations
| File | Purpose |
|------|---------|
| `services/wearable/oauth.py` | PKCE OAuth2 shared across providers |
| `services/wearable/clients.py` | `FitbitClient`, `OuraClient`, `WithingsClient` |
| `services/wearable/helpers.py` | Shared wearable utilities |
| `services/wearable/sync_fitbit.py` | `start_integrations_fitbit_sync()` |
| `services/wearable/sync_oura.py` | `start_integrations_oura_sync()` |
| `services/wearable/sync_withings.py` | `start_integrations_withings_sync()` |

### Backend — Export Parsers
| File | Purpose |
|------|---------|
| `services/export_parser/base_parser.py` | `BaseExportParser` ABC — detect + parse + aggregate |
| `services/export_parser/samsung_health.py` | `SamsungHealthParser` + `import_samsung_health_zip()` |
| `services/export_parser/fitbit.py` | Fitbit export parser |
| `services/export_parser/health_connect.py` | Health Connect export parser |
| `services/export_parser/wearable_import.py` | Shared wearable import utilities |

### Backend — Calendar / Gmail / Drive
| File | Purpose |
|------|---------|
| `services/calendar/client_calendar.py` | Google Calendar client — calendars and events |
| `services/calendar/sync_calendar.py` | Calendar archive sync and health-event document promotion |
| `services/gmail/client_gmail.py` | `GmailClient` — search, get_message, get_attachment |
| `services/gmail/parsers.py` | `email_to_markdown()`, `parse_email_date()` |
| `services/gmail/sync_gmail.py` | `start_integrations_gmail_sync()`, ORM watcher |
| `services/drive/client_drive.py` | `DriveClient` — list_health_files, download_file |
| `services/drive/sync_drive.py` | `start_integrations_drive_sync()` |

### Backend — Voice
| File | Purpose |
|------|---------|
| `services/voice/__init__.py` | DI container — `set_instance`/`get_instance` |
| `services/voice/orchestrator_service.py` | `VoicePipeline` — sentence split, meta/proximity parse, cache dispatch, gate chain |
| `services/voice/tts_service.py` | `TTSService` + `AudioJob` — Orpheus HTTP client |
| `services/voice/tts_normalizer.py` | Text normalisation for TTS |
| `services/voice/brain_service.py` | Gemini prompt generation (interject, impulse, interrupt, meta, prelude, breath, interlude) |
| `services/voice/transcription_service.py` | Silero VAD + Whisper STT dispatch |
| `services/voice/whisper_service.py` | faster-whisper (distil-small.en + large-v3-turbo) |
| `services/voice/vector_service.py` | Shared SentenceTransformer embed model + Annoy index |
| `services/voice/spatial_audio_service.py` | `StreamingSpatialProcessor` — compressor, EQ, reverb, pan, limiter |
| `services/voice/room_tone_service.py` | Ambiance loop player |
| `services/voice/playback_gate.py` | `PlaybackGate` — per-file cooldown to prevent repetition |
| `services/voice/text_utils.py` | Voice text processing utilities |

### Backend — Scripts & Tools
| File | Purpose |
|------|---------|
| `scripts/migrate_cache_to_flac.py` | Cache format migration |
| `scripts/probe_provider_scrape.py` | Provider scraping diagnostics |
| `scripts/seed_paralanguage_emojis.py` | Paralamaguage emoji seeding |
| `tools/generate_pwa_assets.py` | PWA icon/splash generation |
| `tools/meta_data_editor.py` | Metadata editing utility |
| `tools/tts_cache_management.py` | TTS cache management |

### Frontend — Design Language
| File | Purpose |
|------|---------|
| `design-language/theme.js` | `getCategory()`, `getCategoryColor()`, `getCategoryIcon()` — all icons, labels, colours |
| `design-language/Tile.jsx` | `Tile`, `TileGrid`, `DeleteButton` — universal card chrome |
| `design-language/BaseModal.jsx` | `BaseModal`, `CloseButton`, `GeneratingIndicator` — portal modal |
| `design-language/AccordionSection.jsx` | Expandable section — mute/glow/auto-expand, localStorage persisted |
| `design-language/DocThumbnail.jsx` | Thumbnail with skeleton loader + fallback icon |
| `design-language/DocumentViewer.jsx` | Universal document detail modal — markdown, extracted tables, thumbnail |
| `design-language/HealthGauge.jsx` | SVG arc gauge with color coding |
| `design-language/ScratchPad.jsx` | AI visuals panel — chart, table, note |
| `design-language/ScratchPadVisual.jsx` | Individual visual item renderer |
| `design-language/TriggerTile.jsx` | One-click generate tile — insights + reports, progress bar |
| `design-language/TypeSelector.jsx` | Chip-button type selector |
| `design-language/Nav.jsx` | Left navigation — sections, links, glow indicators |
| `design-language/Topbar.jsx` | Top bar — breadcrumbs, user menu |
| `design-language/ConfirmDialog.jsx` | Confirmation dialog |
| `design-language/InstallBanner.jsx` | PWA install prompt banner |
| `design-language/OfflineBanner.jsx` | Offline detection banner |
| `design-language/NormsIndicator.jsx` | Population norms percentile indicator |
| `design-language/SettingsModal.jsx` | Settings — profile, storage, plans, audio, danger zone |
| `design-language/LlmUsageModal.jsx` | LLM usage / token cost modal |
| `design-language/ChartCard.jsx` | Normalized time-series chart — Recharts, multi-series, annotations |
| `design-language/ChartShell.jsx` | Chart wrapper shell |
| `design-language/MarkdownRenderer.jsx` | Markdown→HTML — headings, lists, bold, pipe tables |
| `design-language/TableRenderer.jsx` | Structured table — columns/rows |
| `design-language/StepSelector.jsx` | Compact range/smoothing selector — ‹ value ▾ › with arrows, click-to-open inline menu, and touch swipe. SSOT for date-range/smoothing controls across all charts (correlation, metric tiles, ChartCard). |
| `design-language/ChartSection.jsx` | Chart with header + chip controls |
| `design-language/BodyCompositionTile.jsx` | Body composition visualization |
| `design-language/CompositionBar.jsx` | Stacked composition bar |
| `design-language/DashboardLoading.jsx` | Dashboard skeleton loader |
| `design-language/EmptyState.jsx` | Dashed border empty state card |
| `design-language/ErrorState.jsx` | Red alert error state with retry |
| `design-language/LoadingState.jsx` | Centred muted text spinner |
| `design-language/ExtractedViews.jsx` | Structured extraction views |
| `design-language/IntegrationTile.jsx` | Integration connection card |
| `design-language/NightDetailModal.jsx` | Night/sleep detail modal |
| `design-language/NormChartOverlay.jsx` | Population norm chart overlay |
| `design-language/ToggleLegend.jsx` | Toggleable chart legend |
| `design-language/ToggleSwitch.jsx` | Toggle switch component |
| `design-language/Tooltip.jsx` | Tooltip component |
| `design-language/TrackedItemPage.jsx` | Unified config-driven page — Stack, Medications, Diagnoses |
| `design-language/TrackedFields.jsx` | Per-field form fields with provenance display |
| `design-language/TaskSignal.jsx` | Background task signal indicator |
| `design-language/SignalBadge.jsx` | Signal strength badge |
| `design-language/UploadProgressList.jsx` | Upload progress list |
| `design-language/UploadResultTile.jsx` | Upload result card |
| `design-language/UploadResultsTray.jsx` | Upload results tray |
| `design-language/AutocompleteInput.jsx` | Debounced suggest with mini info cards |
| `design-language/MetaStrip.jsx` | Metadata strip display |
| `design-language/ProviderToggleTile.jsx` | Provider toggle for procurement |
| `design-language/RotatingWords.jsx` | Rotating word animation |
| `design-language/motion.js` | Shared animation primitives |
| `design-language/icons/` | 7 custom SVG icons: Kidney, Liver, Lungs, Meditation, Ring, Thyroid, XRay |
| `design-language/logos/ProviderLogo.jsx` | Provider logo component |

### Frontend — Components
| File | Purpose |
|------|---------|
| `components/Layout.jsx` | Top bar, nav, user dropdown, scratchpad, chat widget |
| `components/ChatWidget.jsx` | Floating chat FAB/panel/fullscreen + voice controls, `onDrop()` |
| `components/ChatMessages.jsx` | Message list — streaming, thinking blocks, tool results |
| `components/ChatSidebar.jsx` | Conversation list + delete |
| `components/ScorecardCard.jsx` | Composite health scoring gauge card |
| `components/MetricTile.jsx` | Metric chart tile — value, trend, sparkline, expanded chart |
| `components/DashboardTiles.jsx` | `NuggetTile`, `DataSourcesSummary`, `DocumentCard`, `LabPanelTile` |
| `components/ProcessingStatusBar.jsx` | Live processing status bar |
| `components/PageShell.jsx` | Shared embedded/page wrapper |
| `components/DeviceTester.jsx` | Mic/speaker test bar |
| `components/ErrorBoundary.jsx` | React error boundary |

### Frontend — Hooks
| File | Purpose |
|------|---------|
| `hooks/useFileUpload.js` | `uploadFile()`, `uploadFiles()` — FormData, toast progress, 409/413/timeout |
| `hooks/useChat.js` | Conversations, messages, SSE streaming, transcripts |
| `hooks/useChatUploads.js` | Chat panel file upload/paste handling |
| `hooks/useDashboardUploads.js` | Dashboard page file upload/dropzone handling |
| `hooks/useVoiceStream.js` | WebSocket voice streaming, recording, TTS, mic levels |
| `hooks/useDeviceSelector.js` | MediaDevice enumeration and selection |
| `hooks/useLocalStorage.js` | Generic localStorage hook with JSON serialisation |
| `hooks/useTriggerTile.js` | Insight/report trigger tile logic — load, generate, remove |
| `hooks/useAnalysis.js` | Analysis/insight state management |
| `hooks/useIsMobile.js` | Mobile breakpoint detection |
| `hooks/useOnlineStatus.js` | Online/offline detection |
| `hooks/useHover.js` | Delayed mouse-only hover state for hover-expand tiles |
| `hooks/useDragReorder.js` | Drag-to-reorder with localStorage persistence (ScratchPad) |
| `hooks/useImagePalette.js` | Image color palette extraction |

### Frontend — Pages
| File | Purpose |
|------|---------|
| `pages/Dashboard.jsx` | Main dashboard — tiles, upload dropzone, accordions |
| `pages/Login.jsx` | Login/register page |
| `pages/Insights.jsx` | AI insights — generate, list, view |
| `pages/Stack.jsx` | Supplement stack management |
| `pages/Medications.jsx` | Medication tracking |
| `pages/Diagnoses.jsx` | Diagnosis tracking |
| `pages/Integrations.jsx` | Integration management — Gmail, Drive, Calendar, wearables |
| `pages/Shopping.jsx` | Stack-aware procurement and product recommendation workspace |
| `pages/HealthCorrelation.jsx` | Metric correlation explorer |
| `pages/Reports.jsx` | AI reports — generate, list, view |
| `pages/About.jsx` | About / legal pages |

### Frontend — Infrastructure
| File | Purpose |
|------|---------|
| `services/api.js` | Axios instance — auth + 429 interceptors |
| `services/authBus.js` | Auth event bus, `performLogout`, `fetchWsTicket` |
| `services/logger.js` | Console wrapper (`[app]` prefix) |
| `context/AuthContext.jsx` | Auth state provider |
| `context/ProcessingContext.jsx` | Pub/sub broker — `notifySectionData()`, `sectionStates`, mutation tracking |
| `context/ConfirmContext.jsx` | Confirmation dialog provider |
| `context/DocumentTypesContext.jsx` | Document type metadata context |
| `voice/audioEngine.js` | `VoiceAudioEngine` — MediaSource queue, sequential stream playback, FFT |
| `voice/audioInteractionManager.js` | AudioContext unlock on user gesture |
| `voice/safeStorage.js` | Try/catch localStorage wrapper |
| `utils/metrics.js` | `METRIC_LABELS`, `METRIC_CATEGORIES`, `getDisplayValue()`, `smoothSMA()` |
| `utils/unitConvert.js` | Unit conversion utilities |
| `utils/clientIds.js` | OAuth client ID configuration |
| `utils/analysis.js` | Analysis/shared insight utilities |
| `utils/chartMath.js` | Chart math/computation helpers. `timeAxisProps(data)` is the **universal X-axis SSOT** — every chart's `<XAxis>` spreads it. ≤95d: `preserveStartEnd` sampling, `13 Apr`. Longer: month-anchored `ticks` (monthly ≤18mo, quarterly beyond) labelled month-only with the year shown only at January (`Jan 2025`), so the year marker never gets thinned out. `fmtTimeTick`/`fmtChartDate` share one `parseTickDate`. |
| `utils/processing.js` | Processing/progress utilities |
| `utils/userEnvironment.js` | User environment detection |

## Key Patterns

### Document Ingestion

Generic files (uploads, Gmail, Drive) → `ingest_document_bytes(db, user_id, content, filename, notes?, recorded_at?, full_name?)`. Returns `None` if duplicate; caller commits. `create_health_document()` is valid directly for synthetic documents and manual domain events. Do not hand-roll HealthDocument rows.

### Progress / WebSocket

`ProgressTracker(user_id, job_id, "insights", "Full Analysis")` from `services/progress_hub.py`. Call `.started()`, `.stage(msg, percent)`, `.completed(result)`, `.failed(msg)`. Mutation nudges are automatic — never call `hub.emit()` manually.

### Thumbnail Pipeline

Two async paths → same cache file `{upload_dir}/{user_id}/{doc_id}.thumb.jpg`. Upload path: fire-and-forget `asyncio.create_task(asyncio.to_thread(...ensure_thumbnail_from_bytes...))`. Universal path: `await ensure_thumbnail(..., read_bytes=storage_service.read_bytes_or_none)` (works for S3). `DocThumbnail` fetches via authenticated Axios — never raw `<img src>`.

### Unified Upload — Two Dropzones

Dashboard (primary) and Chat panel (secondary) share the same `useFileUpload` hook and `/documents/upload` endpoint. Chat drop injects file cards via `ChatMessage.attachments` JSONB and auto-sends an AI message. Supports drag-and-drop and paste (Ctrl+V).

### Chat Tool Handler

`async def _tool_name(args: dict, user_id: str, db: AsyncSession) -> dict | list:` — unused params use `_` prefix. Never remove them, they're called positionally.

### Universal Suggest Cache

Three-tier lookup: exact hash (MD5, <1ms) → semantic (cosine ≥0.95, ~5ms) → trigram (n-gram ≥0.80, ~2ms) → Gemini flash-lite on miss. Persisted in PostgreSQL + JSON backups. Survives DB wipes. `GET /api/search/suggest?q=&category=&limit=`.

## Frontend Conventions

### Unified Theme System (SSOT)

`design-language/theme.js` is the SSOT for every icon, label, and colour. `getCategory(id)` returns `{ icon, label, color }`. `<Tile category="iron_studies">` sets `data-category` and `--tile-color`. CSS has ONE rule via `[data-category]` with `color-mix()`. Adding a category requires zero CSS changes.

**Deleted — never reintroduce:** `RATING_COLORS`, `icons.js`, `PANEL_META`, `PANEL_LABELS`, `CATEGORY_EMOJI`, `getDocIcon()`, hardcoded hex colours, per-category CSS.

### Tile Design System (SSOT)

Every card uses `Tile` + `TileGrid`. All tiles MUST pass a `category` prop. Widths: `quarter` (default), `half`, `full`. `TileGrid` accepts `minTileWidth` (default 280px) and `gap`. Optional `onRemove` (DeleteButton, hover-only) and `onClick`. Before writing any card, ask "Can this be a Tile?"

**Hover-to-expand grids use `hoverable`.** Pass `hoverable` to `TileGrid` for any grid whose tiles grow on hover (metric tiles, document tiles, TriggerTiles). It switches the container to a no-wrap flex row (`.tile-grid-hoverable`) where every tile is `flex:1 1 0%`, so a tile widens in place instead of wrapping to a new row. The hovered tile gets `.tile-hovered` (from `useHover`, 300ms enter delay, mouse pointers only) which raises its `flex-grow`; siblings shrink proportionally. `useHover` also gates the expanded *content* (the chart). On mobile the hovered tile takes the full row.

### Content-Driven UI — Mute, Glow, Auto-Expand

Panels grey out until prerequisite data exists. No empty-state messages — the muted state IS the indicator.

**Accordion states:** Muted (no data → 45% opacity, always collapsed), Active (expandable), Glow (transition → green pulse via `glowKey`). `isOpen = muted ? false : localStorage[accordion-{id}]`. `defaultExpanded = hasData`.

### Unified CSS Variables

All colours/spacing/borders use CSS custom properties from `:root`: `--text`, `--text-secondary`, `--text-muted`, `--border`, `--border-visible`, `--surface`, `--surface-raised`, `--accent`, `--danger`, `--warning`, `--success`, `--font-mono` plus semantic variants (`--danger-surface`, `--danger-border`, `--danger-text`, etc.). Tile tints use `--tile-color` — not `--cat-*` directly.

### Unified Feedback States

| Class | Purpose |
|-------|---------|
| `.loading` | Centred muted text spinner — data is fetching |
| `.empty-state` | Dashed border card — no data exists yet |
| `.alert .alert-error` | Red alert banner — fetch/operation failed |

Loading states must be shown for every async fetch. Error states must show a message + Retry button. Never silently swallow errors with just `logger.error()`.

### Page Pattern

`<PageShell embedded={embedded} pageClass="my-page">` wraps page content. Modals go as siblings outside PageShell.

## CRITICAL Conventions

- **Roles**: DB stores `role="assistant"` (never `"model"`). Gemini API maps assistant→model, tool→user.
- **System prompt**: Pass via `system_instruction` in `GenerateContentConfig`, NOT as a Content part.
- **auto_migrate()**: Runs on startup. Only adds columns, never drops/alters.
- **ORM event signatures**: SQLAlchemy passes args positionally. Unused params → `_` prefix. Never omit.
- **Exception handling**: Narrowed tuples only — `(ValueError, RuntimeError, OSError)`, not bare `except Exception`.
- **Imports**: Never `from backend.*` — Docker root is `backend/`. Use `from core.*`, `from models.*`, etc.

## Naming Conventions

- Backend: `snake_case` files, functions, variables, DB columns
- Frontend: `camelCase` variables, `PascalCase` components
- API routes: `kebab-case`
- DB roles: `user`, `assistant`, `tool`
- Integration functions: `integrations_{service}_{action}`
- ORM event handlers: `_on_` prefix (`_on_doc_inserted`, `_on_commit`, `_on_flush`)

## Key Reminders

- Check sync function signatures before wiring — wearables take `(user_id, integration_id)`; Google syncs differ.
- **GPU portability:** the stack must run on both the Quadro P6000 (Pascal sm_61) and Turing+. Whisper uses `WHISPER_COMPUTE_TYPE` (default int8), llama.cpp builds for `61;75;…`, torch stays on a build that ships sm_61 kernels (cu124), torch models pick their device via `core/gpu.torch_device()`, and GPUs are selected with `CUDA_DEVICE_ORDER=PCI_BUS_ID` + `LIFESPAN_GPU_DEVICE` / `TTS_CUDA_VISIBLE_DEVICES`. Never hard-code `cuda:N` or fp16.
- WebSocket completion events fire AFTER `db.commit()`.
- NamedTemporaryFile on Windows: `delete=False`, wrap `os.remove()` in try/except.
- Accordion state: localStorage key `accordion-{id}`. **Muted sections are always collapsed regardless of localStorage.**
