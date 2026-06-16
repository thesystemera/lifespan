# AGENTS.md — Lifespan.live

## Project Overview

Lifespan.live is a personal health data platform. Users upload blood results, GP notes, wearable exports, photos. Backend processes via AI, extracts structured data, builds longitudinal health profile with trend visualisations and AI-generated insights.

## Architecture

| Layer | Tech |
|-------|------|
| Frontend | React 18 + Vite |
| Backend | FastAPI + Python 3.12 + SQLAlchemy 2.0 (async) |
| Database | PostgreSQL 16 |
| Cache | Redis 7 |
| AI | Gemini (flash/pro) + DeepSeek V4 — per-task routing via `core/llm.py` |
| Storage | Local filesystem (dev, aiofiles) / S3-compatible (prod, boto3 via asyncio.to_thread) |
| Auth | JWT + OAuth2 (access + refresh tokens) |
| Containerisation | Docker + Docker Compose |
| Voice | Orpheus TTS (24kHz native) + Whisper STT + Gemini brain + WebSocket streaming. Mic: MediaRecorder Opus (32kbps) → FFmpeg decode → PCM. TTS: PCM → FFmpeg Opus (64kbps). Binary WS for mic, JSON for control. See `docs/voice-system-reference.md` |
| Name Resolution | `normalise_name()` → `find_canonical()` → `autocomplete_service.suggest()` → `get_or_research()` → `research_supplement()`. Layered cascade with in-flight dedup. See `docs/unified-name-resolution.md` |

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

Current document ingestion state: `services/document_ingest.py` owns the document lifecycle doors. `ingest_document_bytes()` handles generic files for manual uploads, Gmail, and Drive. `ingest_wearable_export_bytes()` handles Samsung Health, Fitbit, and Health Connect export containers with shared storage/hash/document lifecycle and format-specific parsers. `create_generated_document()` handles preparsed/generated documents like bug reports, reports, and insights by storing markdown bytes then creating the `HealthDocument`. The target is shared file lifecycle around distinct parsers, not pretending every format has the same parser.

Document filesystem state: `core/document_filesystem.py` is the SSOT for document spaces, directories, aliases, and read/write filters. There are three spaces: `user` (`/users/{user_id}/documents/...`, owner read/write), `system` (`/system/legal`, public read/system write), and `shared` (`/shared/bug_reports`, authenticated read/submit-only write). `create_health_document()` validates every document against this registry. Unknown directories or spaces are errors, not fallbacks.

### 3. ORM Event Watchers

Post-processing via SQLAlchemy ORM events. Two-phase: `after_flush` collects IDs, `after_commit` drains and schedules work.

Watcher signatures MUST match SQLAlchemy exactly (positional args):
- `after_insert` → `(mapper, connection, target)`
- `after_flush` → `(session, flush_context)`
- `after_commit` → `(session)`

Prefix unused params with `_`. Never omit them.

### 4. No Inline Imports

All imports at top of file. If moving one to the top breaks something, the architecture is wrong.

### 5. Fully Async

`aiofiles` for local I/O, `asyncio.to_thread()` for S3/os/hashlib/ZIP/CSV, native async for AI and DB.

### 6. DRY

Before writing a new function: does something already do this? Source-agnostic over duplicate.

### 7. File Naming

Domain nouns: `document_sync.py` not `supplement_sync.py`.

### 8. Integration Naming

Provider sync function names use `start_integrations_{service}_sync()` (for example `start_integrations_calendar_sync`). Chat integration tools are consolidated by provider (`integrations_gmail`, `integrations_drive`, `integrations_calendar`, `integrations_wearable`) with action params inside the tool.

### 9. No Code Comments

Well-named identifiers are self-documenting. One-liner only for non-obvious constraints.

### 10. No Backward Compatibility

Pre-RC. DB gets wiped regularly. Rename it, update all callers, move on. No `in ("old", "new")` checks, no compat shims, no fallback-to-legacy-field.

### 11. Design Language — Self-Contained Components

Shared UI primitives live in `frontend/src/design-language/`. Each is a single JSX file that owns its CSS:

- **CSS is inline** — every component uses `const CSS = `...`` + `inject()` — one `<style>` tag appended to `<head>` at first render. No `.css` files.
- **See File Reference** for the full component inventory (40+ files).
- **Icon system**: Lucide React SVG icons. `theme.js` maps every category/document/integration to a Lucide component + hex color. `getCategory()` returns `{ icon, label, color, tintColor, midColor }`. `hexToRgba()` derives tints from one color. 7 custom SVG icons in `design-language/icons/` for health-domain gaps (Lungs, Liver, Kidney, Thyroid, XRay, Ring, Meditation).
- **Watermark**: `<Tile watermark>` renders the category icon ghosted at 4% opacity, rotated, bottom-right. Used on TriggerTiles, ScorecardCards, DocumentCards, IntegrationCards, and DocumentViewer modals.
- **`index.css` is app-shell only** — `:root` tokens, layout, buttons, badges, page-specific styles. ~2450 lines (down from ~4100 after extractions + dead code audit). Topbar, Nav, Settings, Confirm, and chat component CSS all moved to their design-language files.
- **PWA**: Full manifest + service worker (vite-plugin-pwa + Workbox). 22 icon/splash assets in `public/icons/`. Runtime caching (5 routes), offline detection banner, install prompt. `@media (max-width: 768px)` mobile breakpoint with safe-area, fluid type, 2-column tile grid.
- **Mobile panel system**: Horizontal `scroll-snap` container with 4 panels — Chat conversations (P1), Active chat (P2), Main content (P3), ScratchPad (P4). ChatWidget portals sidebar/body into P1/P2 on mobile. Desktop unchanged (floating panel + overlay drawer).
- **One component, dual-use**: Desktop + mobile in same file via `@media` in `inject()` CSS. Never create separate MobileX.jsx files.
- **Modal pattern**: Use `<BaseModal>` — handles portal, overlay, header, Escape key, mobile fullscreen. Pass `maxWidth` for narrower modals (Settings = 520px). Documents/Confirm/Settings all use this.

### 12. Quality Pipeline

The user runs verification for this repo. Agents must not run compile, import, lint, build, or test commands unless the user explicitly asks for that exact check in the current turn.

Do not run:
- `cd frontend && npm run lint && npm run build`
- `cd backend && python -c "import main"`
- `python -m py_compile ...`
- equivalent compile/import/build/test checks

When finishing code edits, say verification was not run because the user handles it.

### 13. Quick Data First, Deep Research Later

Always show the quick cached summary (rating + one-liner from autocomplete cache) immediately, upgrade to full research when it arrives. Never show a spinner when cached data is sitting in memory. Applies to cards, chat, and search.

### 14. Cache Everything, Including Negatives

Every LLM result gets cached — including empty ones (`suggestions: []`). The `if suggestions:` guard is an anti-pattern. Client-side filtering: only the first prefix hits the API — subsequent keystrokes filter locally (~80% fewer calls).

### 15. Chat Tool Consolidation

The current tool set is registered in `services/chat_tools/__init__.py::_TOOL_ORDER`. Single source of truth - if you're guessing tool names, read that list.

Per-domain entity tools follow the same shape:
- `query_<domain>` - list/query the user's records (supplements, medications, diagnoses)
- `manage_<domain>` - create/update/delete a record in one tool (`action` param)
- `query_entity_research` - shared research lookup across all entity kinds (`kind="supplement" | "medication" | "diagnosis"`)

`query_entity_research` handles all three tiers internally: local canonical match, cached autocomplete fuzzy match, then full research only when `auto_research=true`. Pass an empty name list to enumerate cached research. No separate `search_` or `list_researched_` variants - one tool, one cascade.

### 16. Chat History — Function Calls Are Messages Too

When saving/loading chat history, `ChatMessage.tool_calls` JSONB must be reconstructed as `Part.from_function_call()` parts in the model content. Without them, Gemini sees function responses without preceding function calls and throws 400.

Save one assistant+tool pair per tool loop round — never flatten all rounds' tool_calls into one message. Consecutive `role="tool"` messages in history are a bug, not a format to support.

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
| Autocomplete | gemini | `gemini-2.5-flash-lite` |

`core/llm.py` provides: `research_json()`, `deepseek_tool_chat()`, `parse_llm_json()`.

### 17. Config SSOT — All Config Lives in `core/config.py`

Every configurable value lives in `core/config.py` as a pydantic `Settings` field. No exceptions. Directory paths are defined in config, created in `main.py` lifespan — never in service modules. Services import directly: `from core.config import get_settings`. No parallel config files, no re-exports.

### 18. No Middle Layers

Services, routers, and tools import directly from their dependency — no proxy modules that "re-export for convenience."

- **DI container** (`set_instance`/`get_instance`): the only acceptable middle layer. Used by voice services to share long-lived instances across WebSocket handlers. Must be ≤10 lines. Nothing else.
- **Package `__init__.py`** may aggregate exports (like `chat_tools/__init__.py` combining tool schemas) or hold the DI container. Must never re-export config values or create directories.
- **If a consumer needs a config value**, it imports `get_settings` from `core.config`. No shortcuts.

### 19. Unified Logger — `services/logger.py`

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
| `INFO`, `WARNING`, `ERROR` | General |

- Add categories to `services/logger.py` if a new domain needs its own log prefix.
- Consumers import `from services import logger` directly. `custom_print` is dead — use `logger.info()` / `logger.error()`.

### 20. Pub/Sub for Visual State — `ProcessingContext` Is the Broker

`ProcessingContext` is the single pub/sub hub. Components publish via `notifySectionData(id, hasData)`, the broker detects data presence and increments `glowKey`. Accordions and nav links subscribe to `sectionStates` — both react to the same `glowKey` simultaneously (2.2s animation). Mutation tracking via `markMutationStarted`/`markMutationFinished` — UI-to-API consistency without prop drilling. Never pass visual state through prop drilling across component trees.

### 21. Prompt Architecture — Three Independent Blocks

The AI's system prompt is assembled from three self-contained blocks in `chat_service.py`:

- **`FORMATTING_GUIDE`** — always loaded. Lists available markdown and visual formatting (headings, bold, lists, pipe tables, `display_visual`). Owns the spatial environment description (tables appear in chat below, charts in scratchpad to the left).
- **`SYSTEM_PROMPT`** — always loaded. Identity, tone, "trust the tool descriptions," chronic condition awareness, natural onboarding, Boss messages. Concatenates `FORMATTING_GUIDE` at build time.
- **`VOICE_MODE_SUFFIX`** — appended only in voice mode. `<spoken>` wrapping, paralanguage `~action~`, proximity `¦X¦`, visual interleaving rules, syntax examples.

**Rule**: tool usage instructions live in tool descriptions, never in the system prompt. The system prompt says "trust the tool descriptions" and defers entirely — no mention of specific tools, no workflow sequences. Every tool description is self-contained: `get_metrics` says to call `get_available_metric_types` first, `list_memories` says to call it at conversation start, `write_memory` and `create_document` cross-reference each other.

To disable formatting: set `FORMATTING_GUIDE = ""`.

### 22. Meta Tag Delimiter — `~` Not `*`

Paralanguage tags use tildes: `~laughs~`, `~sighs~`, `~chuckles~`. The `*` delimiter was retired because `**bold**` and `*italic*` are standard markdown — the LLM was using `*fact*` as italic emphasis, which the system interpreted as paralanguage producing gibberish audio. `~` has zero markdown meaning (`~~strikethrough~~` is double-tilde, no collision).

Regexes: `_META_TAG_RE = r'\~[^~\n]+\~'` in `chat_service.py`, `_META_RE` in `orchestrator_service.py`, extraction in `vector_service.py`.

### 23. Dockerfile Layer Order — NumPy/SciPy Before Compiled GPU Packages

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

### 24. Insights & Reports — Backend-Owned Type Registry

`INSIGHT_TYPES` and `REPORT_TYPES` are the SSOT for every insight/report in the app. Each entry defines: `label`, `icon` (Lucide name), `hint`, `focus`, `json_fields` (insights) or markdown structure (reports), `requires` (AND — all domains must have data), `requires_any` (OR — at least one), `dashboard_section`, and `dashboard_subsection`.

**Frontend discovers everything via API:**
- `GET /analysis/insight-types` — full registry with all fields
- `GET /reports/types` — full registry with all fields
- `GET /analysis/sources` — user's current data counts per domain + per document category

**Availability gating** checks both namespaces — `sources[domain].count` and `sources.documents.by_category[cat]`. Types with unmet requirements render greyed out (TriggerTile: 45% opacity, no Generate button. TypeSelector: 35% opacity, dashed, no-op on click).

**Adding a type** = one dict entry in `analysis_insights.py` or `analysis_reports.py`. Pages (Insights.jsx, Reports.jsx) and Dashboard tiles auto-discover via API. Zero frontend hardcoding.

### 25. Procurement / Shopping

Procurement is a stack-aware product/value layer, not tracker state. Supplement and medication records keep health facts; procurement maps a canonical stack item to provider product candidates, cached provider facts, and saved purchase picks.

- Provider facts live in `ProcurementProduct`; exact query caches, including negatives/blocked results, live in `ProcurementSearchCache`; user picks live in `ProcurementRecommendation`.
- iHerb is the current provider. Future stores should follow the provider/ranking flow in `services/procurement.py`, not add frontend scraping or one-off provider logic.
- Search cache keys are provider + locale + exact query. On cache miss, fetch the provider catalog; do not fall back to broad cached products because cross-contamination is worse than an empty result.
- Scraping goes through `core/scraper_transport.py`. Rendered Chromium work runs on the scraper worker loop/thread; CPU parsing/ranking uses `asyncio.to_thread()` so the FastAPI event loop stays responsive.
- Ranking uses Lifespan modes (`overall`, `best_value`, `best_reviewed`, `lowest_price`, `relevance`) from price per active amount/gram, Bayesian review confidence, relevance, dose fit, and availability. iHerb ordering is source data, never authority.
- Frontend Shopping is stack-aware: canonical autocomplete input, one best row per stack item, expandable alternatives, and a saved purchase shortlist.

### 26. Calendar Integration

Google Calendar is a first-class integration. It uses read-only Calendar OAuth plus userinfo, syncs primary/selected calendars over configured lookback/lookahead windows, and archives events to `CalendarEventArchive`.

Health-looking events create generated appointment `HealthDocument` rows through `create_generated_document()`; generic events stay in the calendar archive for context. `/integrations/sync-stale` includes calendar, and `GET /analysis/sources` exposes calendar counts, health-event counts, and recent events.

## File Reference

### Backend Core
| File | Purpose |
|------|---------|
| `core/config.py` | All env vars via pydantic BaseSettings |
| `core/security.py` | bcrypt, JWT create/decode, Fernet encrypt/decrypt |
| `core/gemini.py` | `get_gemini_client()` shared factory |
| `core/llm.py` | `parse_llm_json()`, `deepseek_tool_chat()`, `research_json()` |
| `core/rate_limit.py` | `RateLimiter` FastAPI dependency |
| `core/ws_tickets.py` | WebSocket ticket auth |
| `core/document_filesystem.py` | Document spaces/directories/permissions registry and read/write filters |
| `core/scraper_transport.py` | Shared HTTP/rendered scraper transport with rotation, pacing, in-flight dedupe, and Chromium worker loop |

### Backend Models
| File | Purpose |
|------|---------|
| `models/user.py` | User |
| `models/health_record.py` | HealthMetric, SupplementStack, SupplementResearch |
| `models/document.py` | HealthDocument — universal event log, JSONB extracted_data |
| `models/integration.py` | UserIntegration, EmailSearchProfile, EmailArchive, CalendarEventArchive |
| `models/procurement.py` | ProcurementProduct, ProcurementSearchCache, ProcurementRecommendation |
| `models/chat.py` | Conversation, ChatMessage |
| `models/report.py` | HealthReport |
| `models/autocomplete.py` | AutocompleteCache (query_hash, embedding, suggestions JSONB) |

### Backend Services
| File | Purpose |
|------|---------|
| `services/health_utils.py` | `normalise_name()`, `classify_file_ext()`, `extract_scalar_value()`, `parse_iso_date()`, `validate_upload()` |
| `services/document_ingest.py` | `ingest_document_bytes()` for generic files; `ingest_wearable_export_bytes()` for Samsung Health, Fitbit, and Health Connect exports; `create_generated_document()` for preparsed/generated markdown-backed documents. |
| `services/document_sync.py` | `create_health_document()`, `is_duplicate_file()`, ORM watchers |
| `services/integration_helpers.py` | `upsert_integration()`, `disconnect_integration()` |
| `services/google_oauth.py` | Google OAuth2 — `create_flow()`, `exchange_code_safe()`, `refresh_credentials()` |
| `services/processing_hub.py` | `ProgressTracker`, `stage_to_human()`, `ConnectionManager`, `make_group_key()` |
| `services/thumbnail_service.py` | `ensure_thumbnail_from_bytes()`, `ensure_thumbnail_from_storage()`, `generate_filetype_svg()` |
| `services/research_supplement.py` | `get_or_research()`, `find_canonical()`, `research_supplement()` |
| `services/procurement.py` | Provider catalog fetch, product normalization, ranking, next-purchase and shortlist logic |
| `services/autocomplete_service.py` | Universal autocomplete — exact hash + semantic + trigram + LLM, JSON backups |
| `services/semantic_cache.py` | Shared embedding-cache primitives (`trigram_similarity`, `embed_text`, `md5_hex`, `match_semantic` cascade) reused by Brain context cache and autocomplete |
| `services/chat_service.py` | `send_message_stream()`, prompt assembly, system cache |
| `services/tool_loop.py` | `run_tool_loop()` — multi-turn tool-calling loop (Gemini + DeepSeek) |
| `services/analysis_insights.py` | `INSIGHT_TYPES` — 9 types with label, icon, hint, requires, dashboard_section. `generate_insights_with_tools()`, `_create_insight()` |
| `services/analysis_reports.py` | `REPORT_TYPES` — 7 types with label, icon, hint, requires, dashboard_section. `generate_report()` |
| `services/metric_normalizer.py` | `normalize_metrics_data()` |
| `services/nuggets.py` | `build_nuggets()` — 13 dashboard nuggets from PSQL aggregates |
| `services/scorecard.py` | Composite health scoring |
| `services/metric_anomaly_service.py` | Anomaly detection on metric time series |
| `services/context.py` | Brain context extraction — LLM-powered intent/entity/tool planning |
| `services/research_diagnosis.py` | Diagnosis research pipeline (DeepSeek + web search) |
| `services/research_medication.py` | Medication research pipeline |
| `services/research_base.py` | Shared research pipeline base class |
| `services/tracked_entity.py` | Shared helpers for supplement/medication/diagnosis grouping, merging, and manual document shapes |
| `services/boss_conversations.py` | Boss prompt-driven setup conversations (Gmail, Drive, Population Norms) |
| `services/initial_research.py` | Seed research cache from JSON backups + DB hydration |
| `services/system_documents.py` | Legal document seeding |
| `services/unit_normalizer.py` | Unit standardization |
| `services/storage_service.py` | `upload()`, `upload_bytes()`, `delete_user_files()` |
| `services/document_processor.py` | `process_text()`, `process_multimodal()` with other detection |
| `services/document_schemas.py` | Document type definitions, extraction helpers |
| `services/pdf_export.py` | PDF report generation |
| `services/logger.py` | Structured logger — all categories, toggleable flags |

### Chat Tools
| File | Purpose |
|------|---------|
| `chat_tools/__init__.py` | Tool registry, `execute_tool()`, `register_tool()` |
| `chat_tools/helpers.py` | `TABLE_MODELS`, `_model_to_dict()`, `_sanitize()` |
| `chat_tools/chat_documents.py` | `query_documents`, `create_document`, `refresh_document` |
| `chat_tools/chat_integrations.py` | `integrations_gmail`, `integrations_drive`, `integrations_calendar`, `integrations_wearable` |
| `chat_tools/chat_metrics.py` | `query_metrics`, `query_metric_types`, `create_metric` |
| `chat_tools/chat_supplements.py` | `query_supplements`, `manage_supplement` |
| `chat_tools/chat_medications.py` | `query_medications`, `manage_medication` |
| `chat_tools/chat_diagnoses.py` | `query_diagnoses`, `manage_diagnosis` |
| `chat_tools/chat_entity_research.py` | `query_entity_research` — unified research lookup across supplement/medication/diagnosis |
| `chat_tools/chat_procurement.py` | `query_procurement` — product search, product detail, best product, next purchases, saved recommendations; `manage_procurement` — save/remove a saved purchase pick |
| `chat_tools/chat_norms.py` | `query_metric_norms` — percentile distributions for age/sex |
| `chat_tools/chat_anomalies.py` | `query_metric_anomalies` — metric anomaly detection |
| `chat_tools/chat_system.py` | `admin_records` — describe/get/update/delete records by table |
| `chat_tools/chat_visual.py` | `show_visual` (chart/table/note) |
| `chat_tools/chat_memory.py` | `query_memories`, `manage_memory` |
| `chat_tools/chat_ui.py` | `get_user_profile`, `show_app_view` |
| `chat_tools/chat_history.py` | `query_chat_history`, `query_insights`, `query_reports` |
| `chat_tools/chat_analysis.py` | `generate_insight`, `generate_report` |
| `chat_tools/chat_boss.py` | `complete_boss_task` |
| `chat_tools/chat_completeness.py` | `query_profile_gaps` |

### Backend Routers
| File | Purpose |
|------|---------|
| `routers/auth.py` | `/auth` — login, register, refresh, ws-ticket |
| `routers/documents.py` | `/documents` — upload, list, thumbnail, delete |
| `routers/health_data.py` | `/health` — metrics, supplements, medications, diagnoses, scorecard, norms |
| `routers/analysis.py` | `/analysis` — insights, sources, norms setup-chat |
| `routers/integrations.py` | `/integrations` — status, sync-stale, disconnect |
| `routers/gmail.py` | `/integrations/gmail` — OAuth, search, status, setup-chat |
| `routers/drive.py` | `/integrations/drive` — OAuth, search, status, setup-chat |
| `routers/calendar.py` | `/integrations/calendar` — OAuth, status, sync, event archive |
| `routers/procurement.py` | `/procurement` — product search, ranking, next purchases, recommendations |
| `routers/reports.py` | `/reports` — generate, list, delete |
| `routers/chat.py` | `/chat` — send, stream, conversations, messages |
| `routers/voice.py` | `/ws/voice` — WebSocket voice streaming |
| `routers/ws.py` | `/ws/processing` — WebSocket progress notifications |
| `routers/search.py` | `/search/autocomplete` — universal autocomplete endpoint |
| `routers/legal.py` | `/legal` — terms, privacy |
| `routers/stripe.py` | `/stripe` — payments |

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

### Backend — Calendar / Gmail / Drive / Voice
| File | Purpose |
|------|---------|
| `services/calendar/client_calendar.py` | Google Calendar client — calendars and events |
| `services/calendar/sync_calendar.py` | Calendar archive sync and health-event document promotion |
| `services/gmail/client_gmail.py` | `GmailClient` — search, get_message, get_attachment |
| `services/gmail/parsers.py` | `email_to_markdown()`, `parse_email_date()` |
| `services/gmail/sync_gmail.py` | `start_integrations_gmail_sync()`, ORM watcher |
| `services/drive/client_drive.py` | `DriveClient` — list_health_files, download_file |
| `services/drive/sync_drive.py` | `start_integrations_drive_sync()` |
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
| `design-language/TriggerTile.jsx` | One-click generate tile — insights + reports, progress bar |
| `design-language/TypeSelector.jsx` | Chip-button type selector |
| `design-language/Nav.jsx` | Left navigation — sections, links, glow indicators |
| `design-language/Topbar.jsx` | Top bar — breadcrumbs, user menu |
| `design-language/ConfirmDialog.jsx` | Confirmation dialog |
| `design-language/InstallBanner.jsx` | PWA install prompt banner |
| `design-language/OfflineBanner.jsx` | Offline detection banner |
| `design-language/NormsIndicator.jsx` | Population norms percentile indicator |
| `design-language/SettingsModal.jsx` | Settings — profile, storage, plans, audio, danger zone |
| `design-language/ChartCard.jsx` | Normalized time-series chart — Recharts, multi-series, annotations |
| `design-language/MarkdownRenderer.jsx` | Markdown→HTML — headings, lists, bold, pipe tables |
| `design-language/TableRenderer.jsx` | Structured table — columns/rows |
| `design-language/ChipSelector.jsx` | Chip/filter selector |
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
| `design-language/TaskSignal.jsx` | Background task signal indicator |
| `design-language/AutocompleteInput.jsx` | Debounced autocomplete with portal dropdown and mini info cards |
| `design-language/UploadProgressList.jsx` | Upload progress list |
| `design-language/UploadResultTile.jsx` | Upload result card |
| `design-language/UploadResultsTray.jsx` | Upload results tray |
| `design-language/motion.js` | Shared animation primitives |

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
| `components/UploadResults.jsx` | `UploadResultTile` + `CategoryBadge` + extracted data tables |
| `components/PageShell.jsx` | Shared embedded/page wrapper |
| `components/DeviceTester.jsx` | Mic/speaker test bar |
| `components/ErrorBoundary.jsx` | React error boundary |

### Frontend — Hooks
| File | Purpose |
|------|---------|
| `hooks/useFileUpload.js` | `uploadFile()`, `uploadFiles()` — FormData, toast progress, 409/413/timeout |
| `hooks/useChat.js` | Conversations, messages, SSE streaming, transcripts |
| `hooks/useVoiceStream.js` | WebSocket voice streaming, recording, TTS, mic levels |
| `hooks/useDeviceSelector.js` | MediaDevice enumeration and selection |
| `hooks/useLocalStorage.js` | Generic localStorage hook with JSON serialisation |
| `hooks/useTriggerTile.js` | Insight/report trigger tile logic — load, generate, remove |
| `hooks/useIsMobile.js` | Mobile breakpoint detection |
| `hooks/useOnlineStatus.js` | Online/offline detection |
| `hooks/useTileHoverExpansion.js` | Tile hover expansion behaviour |

### Frontend — Pages
| File | Purpose |
|------|---------|
| `pages/Dashboard.jsx` | Main dashboard — tiles, upload dropzone, accordions |
| `pages/Login.jsx` | Login/register page |
| `pages/Chat.jsx` | Full-page chat view |
| `pages/Insights.jsx` | AI insights — generate, list, view |
| `pages/Stack.jsx` | Supplement stack management |
| `pages/Integrations.jsx` | Integration management — Gmail, Drive, Calendar, wearables |
| `pages/Shopping.jsx` | Stack-aware procurement and product recommendation workspace |
| `pages/HealthCorrelation.jsx` | Metric correlation explorer |
| `pages/Reports.jsx` | AI reports — generate, list, view |
| `pages/Diagnoses.jsx` | Diagnosis tracking |
| `pages/Medications.jsx` | Medication tracking |
| `pages/About.jsx` | About / legal pages |

### Frontend — Infrastructure
| File | Purpose |
|------|---------|
| `services/api.js` | Axios instance — auth + 429 interceptors |
| `services/authBus.js` | Auth event bus, `performLogout`, `fetchWsTicket` |
| `services/logger.js` | Console wrapper (`[app]` prefix) |
| `context/AuthContext.jsx` | Auth state provider |
| `context/ProcessingContext.jsx` | Pub/sub broker — `notifySectionData()`, `sectionStates`, mutation tracking (`markMutationStarted`/`markMutationFinished`), `mutationKey()` |
| `context/ConfirmContext.jsx` | Confirmation dialog provider |
| `voice/audioEngine.js` | `VoiceAudioEngine` — MediaSource queue, sequential stream playback, FFT |
| `voice/audioInteractionManager.js` | AudioContext unlock on user gesture |
| `voice/safeStorage.js` | Try/catch localStorage wrapper |
| `utils/metrics.js` | `METRIC_LABELS`, `METRIC_CATEGORIES`, `getDisplayValue()`, `smoothSMA()` |
| `utils/unitConvert.js` | Unit conversion utilities |
| `utils/clientIds.js` | OAuth client ID configuration |

## Key Patterns

### Document Factory
```python
from services.document_sync import create_health_document
doc = create_health_document(db, user_id=..., document_type=..., file_key=...,
    extracted_data=..., raw_notes=..., recorded_at=...)
await db.commit()
# Watcher handles post-processing automatically.
```

`create_health_document()` assigns `document_space`, `directory`, `title`, `permissions`, and `created_by_user_id` from `core/document_filesystem.py`. Do not hand-roll HealthDocument rows except system bootstrapping. Do not add legacy fallbacks for missing filesystem columns; the database is pre-RC and may be wiped.

### Integration Helpers
```python
from services.integration_helpers import upsert_integration, disconnect_integration
await upsert_integration(db, user_id=..., provider="fitbit",
    access_token=..., refresh_token=..., token_expiry=..., scope=...)
await disconnect_integration(db, user_id, "fitbit")
```

### Google OAuth
```python
from services import google_oauth
auth_url, state = google_oauth.get_authorization_url(scopes, redirect_uri, state=...)
result = google_oauth.exchange_code_safe(scopes, redirect_uri, code, state=...)
if result.error:
    raise HTTPException(status_code=400, detail=result.error)
credentials = result.credentials
```

### Progress / WebSocket
```python
from services.processing_hub import ProgressTracker
tracker = ProgressTracker(user_id, job_id, "insights", "Full Analysis")
await tracker.started()
await tracker.stage("Gathering data", percent=40)
await tracker.completed({"result": "ok"})
await tracker.failed("error message")
# Mutation nudges are automatic — never call hub.emit() manually.
```

### Thumbnail Pipeline

Two paths → same cache file `{upload_dir}/{user_id}/{doc_id}.thumb.jpg`:

- **Upload path**: `asyncio.create_task(asyncio.to_thread(thumbnail_service.ensure_thumbnail_from_bytes, ...))` — fire-and-forget
- **Universal path**: `await asyncio.to_thread(thumbnail_service.ensure_thumbnail_from_storage, ...)` — called by `create_health_document` and `GET /documents/{id}/thumbnail`
- **Images**: Pillow → JPEG Q70. **PDFs**: PyMuPDF first page → Pillow → JPEG Q70. **Other**: SVG badge with gradient + label
- **Auth-aware**: `DocThumbnail` fetches via `api.get(url, { responseType: 'blob' })` — Axios injects Bearer token. Never raw `<img src>`.
- **Fallback**: `DocThumbnail` shows emoji icon from `getCategory()` on load error

### Document Viewer — Universal Detail View

```jsx
{selectedDoc && <DocumentViewer title={...} content={...} extractions={...} thumbnailUrl={...} onClose={...} onDelete={...} />}
```
Renders thumbnail, markdown body, structured extraction tables (metrics, medications, supplements, diagnoses, appointments, recommendations, orders). Uses `DocThumbnail` internally.

### Unified Upload — Two Dropzones

The Dashboard dropzone is the **primary** upload entry point. `Upload.jsx` was deleted — it was an orphaned duplicate with no route.

The Chat panel is the **second** dropzone — same pipeline, same `useFileUpload` hook, same `/documents/upload` endpoint. See `docs/unified-name-resolution.md` for the full name resolution pipeline and chat integration.

Dashboard: drop files → `getFileIcon()` resolves per-file badge → tiles appear with progress fill bar → `useFileUpload` sends in parallel → results render as `UploadResultTile` → click opens `DocumentViewer` → `loadData()` refreshes all sections.

Chat: drop/paste files → progress bubble → same upload pipeline → completion injects file card via `ChatMessage.attachments` → auto-sends AI message → AI uses `query_documents` tool → file cards persist in history → click opens `DocumentViewer`. Attachments stored as `[{ doc_id, file_name, document_type }]` JSONB. AI never sees them — `_message_to_content()` only reads `content`. Supports drag-and-drop, paste (Ctrl+V), and programmatic upload via `react-dropzone`.

### Chat Tool Handler
```python
async def _tool_name(args: dict, user_id: str, db: AsyncSession) -> dict | list:
```
Unused params use `_` prefix (`_args`, `_user_id`, `_db`). Never remove — called positionally.

### Universal Autocomplete Cache

Three-tier cache lookup (no LLM): exact hash (MD5, <1ms) → semantic (cosine ≥0.95, ~5ms) → trigram (n-gram overlap ≥0.80, ~2ms). Falls through to Gemini flash-lite on triple miss. Persisted in PostgreSQL + `data/autocomplete/cache/*.json` backups + in-memory dict. Survives DB wipes.

Client-side filtering: only the first prefix hits the API — subsequent keystrokes filter locally (~80% fewer calls). `GET /api/search/autocomplete?q=&category=&limit=`.

## Frontend Conventions

### Unified Theme System (SSOT)

**`design-language/theme.js` is the single source of truth for every icon, label, and colour.** Each entry in `MASTER` or `SUBS` has: `icon` (Lucide component), `label`, `master` (parent fallback, subs only), `color` (hex override — 95% of entries inherit from master).

**`getCategory(id)`** is the universal lookup — returns `{ icon, label, color }`. `<Tile category="iron_studies">` sets `data-category` and `--tile-color`.

**CSS has ONE rule** via `[data-category]` with `color-mix()`. Adding a category requires zero CSS changes.

**Deleted — never reintroduce:** `RATING_COLORS`, `icons.js`, `PANEL_META`, `PANEL_LABELS`, `CATEGORY_EMOJI`, `getDocIcon()`, hardcoded hex colours, per-category CSS. Use `getCategory()` and `[data-category]`.

### Tile Design System (SSOT)

**Every card, result, preview, and panel uses `Tile` + `TileGrid`.** Never build a card from scratch — expand the existing template. All tiles MUST pass a `category` prop that resolves via `getCategory()`.

```jsx
import { Tile, TileGrid } from '../design-language/Tile'
import { getCategory } from '../design-language/theme'

<TileGrid minTileWidth="220px" gap="0.65rem">
  <Tile width="quarter" category="lab_results" onRemove={handleRemove} onClick={handleView}>
    {/* content */}
  </Tile>
</TileGrid>
```

Widths: `quarter` (default), `half`, `full`. `TileGrid` accepts `minTileWidth` (default 280px) and `gap`. Tiles auto-tint from their `category` prop via `getCategory()`. Every tile can carry an optional `onRemove` (DeleteButton, hidden until hover) and `onClick` (DocumentViewer). Before writing any card, ask "Can this be a Tile?"

### Content-Driven UI — Mute, Glow, Auto-Expand

Per `docs/ui-content-driven.md`: panels are greyed out until their prerequisite data exists. No empty-state messages — the muted state IS the indicator.

**Accordion states:** Muted (no data → 45% opacity, no chevron, always collapsed), Active (has data → full opacity, expandable), Glow (empty→data transition → green pulse via `glowKey` pub/sub). Key: `isOpen = muted ? false : localStorage[accordion-{id}]`. `defaultExpanded = hasData`. Glow fires once per transition.

### Unified CSS Variables

All colours, spacing, and borders use CSS custom properties from `:root`. Key tokens: `--text`, `--text-secondary`, `--text-muted`, `--border`, `--border-visible`, `--surface`, `--surface-raised`, `--accent`, `--danger`, `--warning`, `--success`, `--font-mono` plus semantic variants (`--danger-surface`, `--danger-border`, `--danger-text`, etc.).

Category accent colours (`--cat-heart`, `--cat-sleep`, etc.) exist in `:root` for non-tile usage. Tile tints use `--tile-color` via the theme system — not `--cat-*` directly.

### Unified Feedback States

Every page uses the same three CSS classes for data states:

| Class | Purpose |
|-------|---------|
| `.loading` | Centred muted text spinner — data is fetching |
| `.empty-state` | Dashed border card — no data exists yet |
| `.alert .alert-error` | Red alert banner — fetch/operation failed |

Loading states must be shown for every async fetch. Error states must show a message + Retry button. Never silently swallow errors with just `logger.error()`.

### Page Pattern
```jsx
import PageShell from '../components/PageShell'

export default function MyPage({ embedded }) {
  const content = (
    <>
      {/* page content */}
    </>
  )
  return (
    <>
      <PageShell embedded={embedded} pageClass="my-page">{content}</PageShell>
      {/* any modals go here as siblings */}
    </>
  )
}
```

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

- `start_integrations_drive_sync(user_id, access_token, refresh_token, db=None, integration_id=None)`; `start_integrations_fitbit_sync(user_id, access_token, refresh_token, db=None)`. Check each signature before wiring.
- Known current inline-import violations exist in document thumbnail/redaction paths. Do not copy that pattern; fix them when touching those modules.
- WebSocket completion events fire AFTER `db.commit()`.
- NamedTemporaryFile on Windows: `delete=False`, wrap `os.remove()` in try/except.
- Accordion state: localStorage key `accordion-{id}`. **Muted sections are always collapsed regardless of localStorage.** `isOpen = muted ? false : expanded`.

## Infamous Bugs — Do Not Repeat

### LoadingState recursion (2026-05-15)

LoadingState.jsx rendered `<LoadingState>` inside itself — infinite recursive renders, OOM crash on any page load.

```jsx
// WRONG — renders itself forever
export default function LoadingState({ children }) {
  return <LoadingState>{children || 'Loading...'}</LoadingState>
}
// RIGHT — renders the CSS class, not the component
export default function LoadingState({ children }) {
  return <div className="loading">{children || 'Loading...'}</div>
}
```

**Rule**: A shared state component (LoadingState, EmptyState, ErrorState) must render a DOM element with its CSS class, never its own component name. The component IS the state — it replaces the `<div className="loading">` pattern, it doesn't wrap it.

### Garbled Unicode in theme.js (2026-05-15)

Commit e770186 introduced ~27KB of garbled Unicode across theme.js — em-dash characters (`—`) in lab panel summary fields, emoji characters in MOOD/TONE entries, and separator comments all corrupted into thousand-character garbage strings. Theme.js ballooned from 18KB → 45KB. Every `getCategory()` call processed these massive strings.

**Causes OOM** because theme.js is imported by every component. The corrupted strings pollute the entire module graph.

**Rule**: After any commit that touches theme.js comments, emoji fields, or summary/description strings with special Unicode characters (em-dash `—`, smart quotes, etc.), verify: `wc -c frontend/src/design-language/theme.js` should be ~18KB. If it's >20KB, something got corrupted.

**ESLint max-len guard** (2000 chars) was added specifically to catch these mega-lines. Never lower or remove this guard.
