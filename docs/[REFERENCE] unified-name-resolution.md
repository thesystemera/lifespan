# Unified Name Resolution System

## Overview

Every user input — a typed supplement name, an uploaded file, a chat message — flows through the same identity resolution pipeline. The system answers one question: "what is this thing, and do we already know about it?"

The answer comes from a layered cascade: **normalise → find → fuzzy-match → research → cache-back**.

```
User input "L-Glutathione"
  │
  ├─ 1. normalise_name("L-Glutathione") → "l glutathione"
  │     Strips all non-alphanumeric chars (via regex), collapses whitespace,
  │     removes common filler words (capsules, extract, complex, etc.).
  │     Returns a portable canonical key. Location: services/health_utils.py
  │
  ├─ 2. find_canonical(db, "L-Glutathione")
  │     Normalises both the search term AND the DB column via regexp_replace
  │     to strip special chars (+, &, /, -, etc.) before comparing — so
  │     "Vitamin D3 & K2" and "Vitamin D3 K2" resolve to the same row.
  │     Falls back through alias matching, initial research lookup, ILIKE.
  │     Returns SupplementResearch row or None. Location: services/supplement_research.py
  │     ~1ms. No LLM.
  │
  ├─ 3. initial_research_service.suggest("L-Glutathione", category="supplements")
  │     Three-tier cache lookup (no LLM unless cache misses):
  │     a. Exact hash — MD5 of normalised query → in-memory dict. <1ms.
  │     b. Semantic — cosine similarity on cached embeddings. ~5ms.
  │     c. Trigram — character n-gram overlap on cached query texts. ~2ms.
  │     d. LLM generation — Gemini flash-lite structured output. ~300ms.
  │     Returns [{ name, canonical, rating, quick_summary, suggested_form, ... }]
  │     Location: services/initial_research.py
  │
  ├─ 4. get_or_research("L-Glutathione", db)
  │     Orchestrator. Calls find_canonical → if miss, checks _inflight dedup,
  │     then calls research_supplement(). New results are pushed back into
  │     the initial research cache. Location: services/supplement_research.py
  │
  └─ 5. research_supplement("L-Glutathione", db)
        Full LLM + web search. Returns SupplementResearch row with:
        - canonical_name, aliases, scientific_rating, quick_summary
        - benefits, mechanisms, safety, sources, dosage_range
        - drug_interactions, contraindications, evidence_level
        Location: services/supplement_research.py
```

## The Two-Database Symbiosis

Two separate PostgreSQL tables work together, each feeding the other:

| Table | Purpose | Key Fields |
|-------|---------|------------|
| `supplement_research` | Authoritative knowledge base | `canonical_name`, `aliases`, `scientific_rating`, `quick_summary`, `benefits`, `mechanisms`, `safety` |
| `autocomplete_cache` | Fast lookup cache | `query_hash`, `query_text`, `embedding` (pgvector), `suggestions` (JSONB) |

**They feed each other:**

```
User searches "glycine"
  → AutocompleteCache hit → returns rating + summary instantly
  → Frontend seeds the research card with cache data
  → No spinner — user sees data immediately

New supplement researched
  → research_supplement() completes
  → _push_research_to_initial_cache() updates the cache
  → Next user typing "glyc" gets the cached result
  → No LLM call needed
```

**The bridge function** (`_push_research_to_initial_cache` in `supplement_research.py`):
- Takes the newly researched `SupplementResearch` row
- Formats suggestions matching the initial research response schema
- Calls `initial_research_service.push_research(...)` which updates:
  - In-memory `self.cache` dict (instant)
  - PostgreSQL `autocomplete_cache` table (persistent)
  - JSON backup file (survives DB wipes)

## Deduplication: In-Flight Request Coalescing

`get_or_research()` uses a module-level `_inflight: dict[str, asyncio.Event]` to prevent duplicate research calls for the same supplement:

```
Request A: "Vitamin D3 & K2" → norm="vitamin d3 k2"
  → find_canonical() = None
  → norm not in _inflight → creates Event, becomes researcher
  → research_supplement() starts (yields)

Request B: "Vitamin D3 K2" → norm="vitamin d3 k2" (same key)
  → find_canonical() = None
  → norm IN _inflight → waits on Event
  → wakes when A completes → find_canonical() → hits → returns
```

**Special character gotcha (2026-05-10):** `normalise_name()` strips `&`, `+`, `/`, `-` and other special chars, but the original `find_canonical()` compared the normalised search term against the raw DB column via `func.lower()`. For names like "Vitamin D3 & K2", the search term became `"vitamin d3 k2"` but the DB had `"vitamin d3 & k2"` — these never matched. Every lookup was a cache miss, triggering fresh (expensive) LLM research each time. Fixed by applying `regexp_replace('[^a-z0-9\\s]', '', 'g')` to the DB column in the WHERE clause so both sides go through the same normalisation.

**Race condition fix (2026-05-10):** The original implementation used `if norm in _inflight` followed by `_inflight[norm] = asyncio.Event()`. When N waiters woke from the same Event and all failed `find_canonical`, the second waiter would overwrite the first's new Event in `_inflight`, causing a `KeyError` when the first's `finally` block tried to `.set()` the already-popped key.

The fix: capture the Event in a local variable, `pop` before `set`, and use a `while` loop for re-checking:

```python
while norm in _inflight:
    await _inflight[norm].wait()
    existing = await find_canonical(db, name)
    if existing:
        return existing

event = asyncio.Event()
_inflight[norm] = event
try:
    return await research_supplement(name, db, user_id=user_id)
finally:
    _inflight.pop(norm, None)
    event.set()
```

## Quick Data First, Deep Research Later (Rule 13)

The principle across the entire app:

| Layer | What shows first | What upgrades later |
|-------|-----------------|--------------------|
| Autocomplete dropdown | Cached rating + one-liner | (n/a — dropdown is instant) |
| Supplement card on add | Autocomplete cache data | `fetchResearch()` in background |
| Chat tool `query_supplement_research` | `find_canonical()` + initial research cache | Full research only when `auto_research=true` AND no cache hit |

Never gate the user on the slow path when the fast path has already resolved.

## File Upload → Name Resolution Integration

When a file is dropped (Dashboard or Chat), the upload pipeline classifies it and extracts structured data. The extracted supplement names, medication names, and lab markers all flow through the name resolution system:

```
Drop PDF → POST /documents/upload
  → process_multimodal() → Gemini extracts structured data
  → create_health_document() → DB insert
  → ORM after_commit watcher fires
  → on_document_created()
    → _promote_supplements() → Gemini classifies supplement names
    → normalise_name() on each supplement
    → upserts into SupplementStack
    → Each name now resolvable via find_canonical() + autocomplete
```

## Chat Dropzone → Document → AI Integration

Files dropped into the chat panel follow the same upload pipeline, then notify the AI:

```
Drop file in chat → same POST /documents/upload pipeline
  → Progress bubble shows in chat (session-only)
  → Upload completes → system notification "Uploaded filename"
  → doSend() with attachments: [{ doc_id, file_name, document_type }]
  → Backend persists ChatMessage(content=..., attachments=[...])
  → AI sees text message: "I just uploaded filename..."
  → AI uses query_documents tool to fetch extracted metadata
  → File card persists in chat history via ChatMessage.attachments JSONB
  → Reload chat → file card renders with DocThumbnail
  → Click file card → DocumentViewer modal
```

**Key design decisions:**
- No new AI tool — `query_documents` already handles document lookup
- No multimodal — AI queries extracted DB data via tools
- `ChatMessage.attachments` stores only `{ doc_id, file_name, document_type }` — no extracted_data bloat
- `DocThumbnail` (existing SSOT component) handles thumbnail loading + fallback
- Deleted documents → thumbnail 404 → fallback icon (no crash)
- `auto_migrate()` added the `attachments` JSONB column automatically

## Key Files

| File | Role |
|------|------|
| `services/health_utils.py` | `normalise_name()` — canonical key generation |
| `services/supplement_research.py` | `find_canonical()`, `get_or_research()`, `research_supplement()`, `_push_research_to_initial_cache()`, `_inflight` dedup |
| `services/initial_research.py` | `InitialResearchService` — 3-tier cache + LLM generation |
| `services/document_processor.py` | `process_multimodal()`, `process_text()` — AI extraction |
| `services/document_sync.py` | `create_health_document()`, ORM watchers, post-processing |
| `models/health_record.py` | `SupplementResearch`, `SupplementStack` |
| `models/autocomplete.py` | `AutocompleteCache` |
| `models/chat.py` | `ChatMessage.attachments` JSONB |
| `models/document.py` | `HealthDocument` (universal event log) |
| `frontend/src/hooks/useFileUpload.js` | Shared upload hook (Dashboard + Chat) |
| `frontend/src/components/ChatWidget.jsx` | Chat dropzone + upload orchestration |
| `frontend/src/components/ChatMessages.jsx` | File card rendering via `DocThumbnail` |
| `frontend/src/design-language/DocThumbnail.jsx` | Auth-aware thumbnail + fallback |
| `frontend/src/design-language/DocumentViewer.jsx` | Universal document detail modal |
