# Lifespan Codebase Audit — Daily Rules Check

Run a deep scan of the full `E:\LifeSpan` codebase and flag every violation of the rules below. Group by severity: **CRITICAL** (architecture/SSOT/blocking), **WARNING** (naming/convention), **INFO** (cleanup/dead code).

---

## Rule 1: SSOT — Single Source of Truth

Every logical operation has exactly ONE implementation. If two paths need the same thing, they call the same function. Never copy-paste logic.

**Shared factories / helpers (must be the only way to do each thing):**
- `create_health_document()` in `services/document_sync.py` — every HealthDocument creation
- `is_duplicate_file()` in `services/document_sync.py` — content-hash dedup
- `import_samsung_health_zip()` in `services/export_parser/samsung_health.py` — Samsung ZIP import
- `normalise_name()` in `services/health_utils.py` — supplement/medication name comparison
- `parse_llm_json()` in `core/llm.py` — LLM JSON parsing (handles markdown fences + truncated repair)
- `classify_file_ext()` in `services/health_utils.py` — file extension → (category, mime)
- `upsert_integration()` / `disconnect_integration()` in `services/integration_helpers.py` — OAuth token storage
- `start_integrations_{service}_sync()` in each `services/{service}/sync.py` — background sync trigger
- Google OAuth: `services/google_oauth.py` — scopes passed as parameter, used by both gmail + drive

**Flag:**
- Two functions doing the same thing with different parameter types
- Copy-pasted blocks of logic across files (especially: EmailSearchProfile creation, HealthDocument construction, OAuth token handling, extension-to-MIME mapping, content dedup)
- The shared factory exists but someone wrote a raw `HealthDocument(...)` + `db.add()` instead

---

## Rule 2: ORM Event Watchers — No Inline Cross-Cutting Calls

Post-processing and cross-cutting behaviour use SQLAlchemy ORM events. Services that mutate data do NOT import or call post-processing functions. Watchers fire automatically on database changes.

**Two watchers registered in `main.py`:**
- `services/document_sync.py` — listens for `HealthDocument` INSERT. Dispatches by document category: supplement → AI classify → SupplementStack, integrations → Gmail sync
- `services/processing_hub.py` — listens for any mutation on watched tables (HealthMetric, SupplementStack, HealthDocument, EmailArchive, EmailSearchProfile, InsightRun). Emits `job.completed` WebSocket nudge.

**Two-phase pattern (both watchers use this):**
- `after_flush` — collect IDs while `session.new`/`session.dirty`/`session.deleted` are populated
- `after_commit` — drain collected IDs and schedule async processing
- **`after_commit` alone does NOT work** — session.new/dirty/deleted are already empty

**Flag:**
- Any `from services.document_sync import ...` or `from services.processing_hub import ...` inside router/service files (these should only be imported in `main.py` for side-effects — importing `create_health_document` or `is_duplicate_file` is fine, they're plain utility functions)
- Any manual `hub.emit(..., "job.completed", ...)` call outside `processing_hub.py` — use `ProgressTracker` for lifecycle events, never emit mutation nudges manually
- Any inline supplement sync, Gmail sync, or document post-processing call that should be handled by a watcher
- `RefreshNudgeMiddleware` must be a thin skeleton only — no `hub.emit` inside it

---

## Rule 3: Fully Async — No Blocking the Event Loop

Zero blocking I/O or CPU-heavy work in async endpoints.

**Rules:**
- **File reads/writes**: `aiofiles` for local filesystem. `asyncio.to_thread()` for S3 (boto3 is sync).
- **CPU-heavy**: `asyncio.to_thread()` for hashing (sha256), ZIP parsing, CSV processing, format detection.
- **File metadata**: `asyncio.to_thread(os.remove, ...)` and `asyncio.to_thread(os.makedirs, ...)`.
- **AI calls**: Native async `client.aio.models.generate_content()`.
- **DB**: `AsyncSession` throughout.
- **FastAPI UploadFile**: `await file.read()` — it's async.

**Flag:**
- Any `open()` in an async context not wrapped in `asyncio.to_thread()` or `aiofiles`
- Any `os.remove()` / `os.makedirs()` / `shutil.*` not wrapped in `asyncio.to_thread()`
- Any `hashlib.sha256()` not wrapped in `asyncio.to_thread()`
- Any `json.loads()` on large payloads (LLM responses are small, OK inline)
- Any sync `boto3` call not wrapped in `asyncio.to_thread()`

---

## Rule 4: No Inline Imports

All imports at the top of the file. No `import x` inside function bodies.

**Flag:**
- Any `import` statement inside a function body (except `from __future__ import`)

---

## Rule 5: Errors Must Log

Every `except Exception:` must either log, re-raise, or have a comment explaining why silence is correct. "pass" alone is never acceptable.

**Legitimate silence (must have comment):**
- Temp file cleanup in finally blocks (`except Exception: pass  # Windows file lock`)
- WebSocket send failures in emit loops
- OAuth redirect safety nets

**Flag:**
- Any `except Exception: pass` without a comment
- Any `except Exception: return/continue` that discards diagnostic info — add `logger.warning()` or `logger.exception()`

---

## Rule 6: Naming Conventions

### Integration naming: `integrations_{service}_{action}`
All integration functions, tools, and router endpoints use this prefix.

**Correct:**
- `integrations_gmail_search`, `integrations_drive_search`
- `integrations_fitbit_sync`, `integrations_oura_sync`, `integrations_withings_sync`
- `start_integrations_gmail_sync()`, `start_integrations_drive_sync()`
- `start_integrations_fitbit_sync()`, `start_integrations_oura_sync()`, `start_integrations_withings_sync()`

**Flag any function name starting with `gmail_`, `fitbit_`, `oura_`, `withings_`, `drive_` that is NOT prefixed with `integrations_` or `start_integrations_`.**

### File naming: domain, not action
Files named for WHAT they are, not what one function does.
- `document_sync.py` not `supplement_sync.py`
- `health_utils.py` not `extraction_helpers.py`

### Chat tool naming
Tools exposed to Gemini follow the same `integrations_*` prefix rules.

### General naming
- Backend: `snake_case` files, functions, variables, DB columns
- Frontend: `camelCase` JS variables, `PascalCase` components
- API routes: `kebab-case`
- DB roles: `user`, `assistant`, `tool` (never `model`)

---

## Rule 7: Middleware & Performance

- `GZipMiddleware` must be registered (responses > 1KB compressed)
- `RefreshNudgeMiddleware` must be a skeleton only — no `hub.emit`
- LLM calls should use `asyncio.Semaphore` if concurrency could exceed provider limits (future)

---

## Rule 8: Dead Code

- No files with zero imports from the rest of the codebase
- No functions defined but never called
- No `_legacy` files unless actively being migrated (with a plan)

---

## Rule 9: Frontend Rules

- No `window.confirm()` — use `useConfirm()` hook
- No `.chat-fab` querySelector — use `lifespan:open-chat` custom event
- WebSocket: `ProcessingContext` must clear stale jobs on reconnect (`setJobs({})`)
- Accordion state in `localStorage` with key `accordion-{id}`

---

## Specific Files to Audit

| File | What to check |
|------|---------------|
| `main.py` | Two watcher imports present. `RefreshNudgeMiddleware` is skeleton only. `GZipMiddleware` registered. |
| `routers/documents.py` | Uses `create_health_document`, `is_duplicate_file`, `classify_file_ext`. No raw `HealthDocument(...)` or `open()`. |
| `routers/imports.py` | Uses `import_samsung_health_zip`. No raw Samsung parsing. No raw `HealthDocument(...)`. |
| `routers/gmail.py` | No inline `EmailSearchProfile()` creation. Uses `upsert_integration`/`disconnect_integration`. Sync via shared trigger. |
| `routers/drive.py` | Same as gmail. Sync via `start_integrations_drive_sync()`. |
| `routers/integrations.py` | Sync endpoints use shared triggers. Uses `upsert_integration`/`disconnect_integration`. |
| `services/chat_tools.py` | No inline `_start_integrations_*_sync` functions. Tool names use `integrations_` prefix. No inline imports. `execute_tool` logs errors. |
| `services/document_sync.py` | Watcher uses two-phase `after_flush` + `after_commit`. Has `create_health_document`, `is_duplicate_file`, `on_document_created`. |
| `services/processing_hub.py` | Watcher uses two-phase. `ProgressTracker` used by all job lifecycle code. |
| `services/health_utils.py` | Has `normalise_name`, `classify_file_ext`, `detect_export_format_from_bytes`, `CANONICAL_METRICS`. |
| `services/storage_service.py` | `aiofiles` for local writes. `asyncio.to_thread()` for S3. No sync `open()`. |
| `services/google_oauth.py` | All Google OAuth logic, scopes parameterized. No per-service oauth files in `gmail/` or `drive/`. |
| `services/integration_helpers.py` | Has `upsert_integration` and `disconnect_integration`. All providers use these. |
| `core/llm.py` | Has `parse_llm_json` with truncation repair. All JSON parsing paths use it. |
| `services/supplement_research.py` | Uses `ProgressTracker` for lifecycle events. No raw `hub.emit`. |
| `frontend/src/context/ProcessingContext.jsx` | `setJobs({})` on WebSocket reconnect. `bumpRefresh` debounce. |

---

## Deliverable

For each violation: file path, line number, what's wrong, and the fix. Group by severity.
