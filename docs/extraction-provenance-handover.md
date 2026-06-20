# Handover — Extraction, Field Provenance, the Research Feedback Loop & the Pigeonholing Problem

**Original date:** 2026-06-18
**Updated:** 2026-06-20 — **Extraction prompt stripped, frontend provenance rendering, toast icon system, naming cleanup.** See sessions below.
**Status:** Backend refactored. Frontend provenance rendering added. Toast icon system built. Ready for DB purge + restart.
**Read alongside:** `CLAUDE.md` Rules 2, 16, 27, 29, 31, 32, and the memory note `document-schema-registry-ssot.md`.

---

## Session 2026-06-19 — Pigeonholing Refactor Complete

### All pigeonholing items resolved

| # | Item | Status |
|---|------|--------|
| 1 | Build/merge forks (`document_lifecycle.py`) | ✅ `_build_tracked_row` + `_merge_tracked_row` (7→2 functions) |
| 2 | Read/output forks (`health_data.py`) | ✅ 6 generic functions keyed by `TRACKED_DOMAINS` (18→6) |
| 3 | `direct_fields`/`blankable_fields` tuples | ✅ Registry-derived via `update_field_split()` |
| 4 | Domain branches (`chat_tracked.py`) | ✅ Already config-driven |
| 5 | Thin forks (pkey/group_key) | ✅ Collapsed into generic helpers |
| 6 | Procurement field drilling | ✅ Entity-agnostic: `ProductCriteria.item_name`, `_entity_alias_map`, `kind` param |
| 7 | Research module boilerplate | ✅ 3 files → `research_service.py` + 3 deleted shims |
| 8 | Scorecard `_stack_score`/`_medications_score` | ✅ → `_entity_score(kind)` |
| 9 | Nuggets 3 parallel blocks | ✅ → 1 generic loop over `TRACKED_DOMAINS` |
| 10 | `chat_completeness` supplement-only | ✅ → all 3 domains get gap checks |
| 11 | `main.py` `_sweep_*_safe` ×3 | ✅ → 1 dispatch loop |
| 12 | Autocomplete naming mess | ✅ `research_seed`→`suggest_service`, all `autocomplete`→`suggest` (config/API/DB) |
| 13 | Provenance naming | ✅ `PROVENANCE_ESTIMATED`→`PROVENANCE_INFERRED` |
| 14 | File naming cleanup | ✅ `nuggets`→`dashboard_nuggets`, `context`→`brain_context`, `scorecard`→`health_scorecard`, `llm_usage`→`llm_telemetry`, `document_sync`→`document_lifecycle`, `processing_hub`→`progress_hub`, `tool_loop`→`chat_tool_loop`, `system_documents`→`legal_documents` |
| 15 | Rule 8 simplification | ✅ Guess everything, tag guesses in `inferred[]`, no clinical carve-outs |
| 16 | Frontend render-by-provenance | ✅ Card-level: dim/italic with `~` for inferred values. `provClass()` utility. |

### New files created
- `services/tracked_domains.py` — shared SSOT config for all 3 tracked domains
- `services/research_service.py` — unified research engine (replaces 3 per-domain files)
- `services/suggest_service.py` — renamed from `research_seed.py`

### Files deleted
- `services/research_supplement.py`, `research_medication.py`, `research_diagnosis.py` — replaced by `research_service.py`

### Remaining (future work)
- **Universalize provenance to metrics and document `extracted_data`** — helpers are domain-agnostic, just need applying at those write paths
- **Document-level provenance rendering in DocumentViewer** — currently only card-level
- **`METRIC_ROW_COLUMNS`** — still a hand-tuple in `metric_normalizer.py`, could be registry-derived
- **Back-of-bottle procurement extraction** — iHerb product pages as ground truth

### Breaking changes (needs DB purge + .env update)
- `autocomplete_cache` table → `suggest_cache`
- `LLM_AUTOCOMPLETE` config → `LLM_SUGGEST`, `AUTOCOMPLETE_*` → `SUGGEST_*`
- `/autocomplete` API route → `/suggest`
- `PROVENANCE_ESTIMATED` → `PROVENANCE_INFERRED` (DB values changed from `"estimated"` to `"inferred"`)

---

## CRITICAL — The Architect's Ethos (the thing to preserve, stated plainly)

> We are not writing a thousand different rules for a bunch of different JSON files. We are building an architecture that is robust enough to throw it messy data and have it essentially repair itself and improve where it feels it may be missing something. Everything is metadata. One engine iterates the registry. Per-field/per-domain differences are **data**, never branches.

Key corollaries:

- **Document is SSOT.** Every health event → HealthDocument. Append-only. User/AI "edits" of a tracked entity are *new facts written onto the document* (with provenance), not direct mutations of a separate record. The tracker is a **materialized projection** folded from documents by provenance precedence — it is a cache, rebuildable by design, never independent truth.
- **Everything has provenance OR nothing has it.** `field_provenance` is the universal per-field confidence layer. No special-cased `started_at_confident` or per-field confidence knobs. If a value exists, it carries its source; consumers derive confidence by reading the provenance map.
- **The AI fills the fields, not hardcoded constants.** No `SUPPLEMENT_DELIVERY_LAG_DAYS`. The extractor infers what it can (Rule 8), marks guesses in `inferred`, and provenance downgrades those to `estimated`. The system doesn't write per-field/per-domain estimation math — the registry defines the fields, the AI populates them, provenance records trust.
- **Separate fields, never downstream filters.** When two concepts share a field (chemical form vs delivery format vs route), split them in the registry so the AI sorts them at extraction. Consumers pick the column they need — no hardcoded regex/keyword filters to strip things.
- **Three names for one process.** Supplements/medications/diagnoses are one engine with per-domain metadata. A function named `_supplement_*` is a red flag — it should be `_tracked_*` keyed by kind.

### The premise (the thing to preserve)

The system is **optimistic / progressive enhancement**: extract the best guess now, let research/autocorrect and the user improve it later. Extraction is *allowed* to be incomplete or wrong because two feedback loops fix it:

1. **Research/autocorrect** resolves canonical identity and enhances the document *in place*.
2. **The user** can correct any field and always wins.

The enabler that makes aggressive guessing feel like magic instead of lying is **per-field provenance** — every value records where it came from, and the trust order governs who may overwrite whom.

> "We can always fill in something, knowing that either the user or the research will correct it." — the guiding principle.

---

## What changed this session

### 1. Supplement stack read-collapse bug (7 → 1) — FIXED
**Symptom:** uploading an iHerb PDF promoted all 7 supplements to the DB, but the stack showed only one.
**Root cause:** the router read path re-resolved canonical identity by *fuzzy matching* (`find_canonical` + autocomplete `suggest`) on every list GET and grouped by the re-resolved key — distinct supplements collided onto one key, non-deterministically as async research ran. It also fired LLM calls on a plain list read.
**Fix:** read paths trust the **stored** `row.canonical_key` / `row.canonical_name`; grouping + display use them directly; `research_preview` comes from one batch DB lookup (`tracked_entity.research_preview_map`) instead of per-row re-resolution. `group_and_output` is now sync (no `identity_fn`).
**Files:** `routers/health_data.py`, `services/tracked_entity.py`.
**Rule:** a read surface trusts the identity already on the row — never re-resolve at read.

### 2. Procurement ("Procurement", not "Shopping")
- **Logging renamed** `SHOPPING` → `PROCUREMENT` (`services/logger.py`, `logger.procurement`), and **enabled**. It was silently disabled, which hid everything.
- **iHerb blocked_markers regression** — when iHerb was collapsed onto the shared `BaseHtmlProvider`, it lost its narrow block-marker override and inherited the broad base set; iHerb's Cloudflare `challenge-platform` script on *every* normal page false-flagged valid 200s as blocked → 900s host cooldown → all queries failed. Restored the narrow markers on `IHerbProvider` (`services/procurement/providers/iherb.py`).
- **Alias matching** — `next_best_purchase_options` now feeds research aliases into `ProductCriteria` (`_supplement_alias_map`), so "TMG" matches a product titled "TMG" even though the canonical is "Trimethylglycine". (The chat `best_product` path already did this.)
- **Search query** based on the **readable name** (`build_search_query`), and the hardcoded delivery-format filter was **removed** (no longer needed — see `delivery_format` below).
- **Diagnostics** — per-item line (`next purchase item=… fetched/matched/discarded/top`) + a "no name match" line dumping sample titles, so empty results are explainable.
- **Background refresh** now logs failures (`routers/procurement.py` `_run` caught a too-narrow tuple and `spawn` never surfaced task exceptions → silent).

### 3. `delivery_format` split from chemical `form` (supplements)
`form` was holding two concepts (chemical variant "MK-7" **and** delivery format "Vegetable Capsules"), which is why delivery formats leaked into search queries. Split into two registry fields:
- `form` = chemical form/variant ONLY (MK-7, glycinate, HCl)
- `delivery_format` = physical format (Vegetable Capsules, Softgel, Powder)

No downstream filters — the AI sorts each into its own box at extraction. **Files:** `document_schemas.py` (registry), `models/health_record.py` (`SupplementStack` column), `routers/health_data.py` (`Supplement{Create,Update,Out}` + row dict + update blank-list), `document_sync.py` (promotion merge), `design-language/TrackedFields.jsx` + `pages/Stack.jsx` (form input + card meta). Scoped to supplements; meds keep `form`=route; diagnoses unaffected.

### 4. Readable-name extraction
Extraction no longer expands abbreviations to the scientific name (`document_schemas.py` — `supplement_name` desc + `build_extraction_contract`). `supplement_name` keeps the common name as sold ("TMG"); research fills `canonical_name` ("Trimethylglycine"). Card shows readable name with scientific name underneath (`secondaryName` in `TrackedItemPage.jsx`, `.supp-sci` style).

### 5. Research feedback loop → document
`research_base._enrich_document_identity` (called from `link_research_identity`, generic over `domain.category`) writes `scientific_name` + `aliases` back into the **source document's** extracted item — additive, readable `name` untouched, `flag_modified` for JSONB. Previously the loop only updated the tracker row. Now a document is self-contained when the AI reads it.

### 6. Field provenance layer (the big one) — Rule 32
Every stored value on the three tracker types now records its source.
- **SSOT helpers** (`document_schemas.py`): `PROVENANCE_ORDER = (default, estimated, researched, extracted, user)`, `provenance_rank`, `provenance_outranks`, `stamp_provenance`.
- **Storage:** one `field_provenance` JSONB column on `SupplementStack`/`MedicationStack`/`DiagnosisList`, keyed by registry field names. Per-field semantics, single column.
- **Precedence = merge rule:** overwrite only with a strictly-higher-trust source (fill-if-empty otherwise); never clobber `user` or printed `extracted` facts.
- **Stamps:** promotion `_build_*_row` (extracted/researched/estimated/default) + precedence-aware merge (`_set_attr`/`_owns_field`/`_merge_supply`/`_merge_stopped`); manual create `create_tracked_record` + update `apply_field_updates`/`mark_user` (router) and `_update_tracked` (chat) → `user`; research → `researched`.
- **Exposed:** `field_provenance` in `*Out`, router row dicts, and chat `_tracked_output`.

### 7. Cleanups
- Read/merge/output field lists derive from the registry where safe (`tracker_merge_fill_columns`, `tracker_display_columns`).
- Deleted inert `*Entry`/`ExtractedData`/`DocumentExtraction` Pydantic models from `document_schemas.py`.

---

## Current state

| Area | State |
|------|-------|
| Stack read (7→1) | Fixed; deterministic grouping by stored `canonical_key` |
| Procurement iHerb | Working (markers restored); searches readable name; alias-matches; `[PROCUREMENT]` logs on |
| `delivery_format` | Live for **supplements** only |
| Readable name + scientific subtitle | Backend done; frontend renders subtitle |
| Research → document feedback | Live for supplements/medications/diagnoses |
| Field provenance | Live for the **three tracker types** only |
| Frontend card render-by-provenance | **In progress** (separate AI) |

**Scoping caveat:** provenance + the feedback loop are wired for supplements/medications/diagnoses. They are **not** yet on metrics or on every document's extracted fields. The helpers are domain-agnostic — extending is "apply the same helpers at those write paths," not new architecture.

---

## Where we want to go (prioritized)

1. **Frontend render-by-provenance** (handed off): estimated = dim/italic with "~"; user/extracted = solid; show `delivery_format`; readable name + scientific subtitle. Then wire the AI to treat `estimated` as soft (don't state guesses as fact).
2. **Universalize provenance** — stamp `HealthMetric` and the document `extracted_data` per-field at every write path (extraction → `extracted`, manual → `user`, research → `researched`, merge → precedence). The home for universal provenance is the document's `extracted_data`; tracker rows mirror it.
3. **DONE (resolved 2026-06-18):** estimation lean-in + the rest of the loose-end list:
   - Best-effort extraction via **Rule 8** — the extractor infers non-clinical fields (frequency, dose, form, delivery_format, started_at) and lists guesses in an `inferred` array; promotion downgrades those to `estimated`. **The AI does the inference — there is NO hardcoded delivery-lag constant** (a `SUPPLEMENT_DELIVERY_LAG_DAYS` knob was added then removed as pigeonholing; `started_at` falls back to `purchase_date` only when nothing is inferred).
   - **Supply confidence** — `compute_supply_status(provenance=...)` returns `confident` derived from ALL its inputs (started_at/quantity/frequency), no field special-cased. Frontend softens the run-out badge when `confident: false`.
   - `delivery_format` added for **medications** too (form → route, physical form separate).
   - `find_canonical` substring fallback removed; `chat_completeness` critical fields derive from a registry `critical` flag; boss-prose mojibake fixed; `AGENTS.md` deleted.
   - Clinical values (med prescribed dose, diagnosis severity, metric value) stay conservative — never guessed.
4. **Universalize provenance + estimation to metrics and document-level fields** (see item 2) — apply the same generic helpers, no per-field special-casing.
5. **Future: back-of-bottle procurement extraction** — iHerb product pages expose the supplement-facts panel and "take N daily". That's *ground truth* that could replace guesses for stack items (dose, frequency) via the same feedback-loop premise. Separate, larger effort.

---

## The Pigeonholing Problem — Full Audit (2026-06-18)

The registry unified **field definitions** (descriptions, types, surfaces), but **field behavior** (build, merge, output, supply, grouping) is still forked per-domain hand-written code. This session we even *added* to those forks. The following is a complete inventory of every soft-roof pigeonhole in the backend, with counts, locations, and the target architecture that collapses them.

### 🔢 Quantified Forking (the numbers)

| Fork type | File | Count | Description |
|-----------|------|-------|-------------|
| Build/merge forks | `document_sync.py` | 7 | `_build_{supplement,medication,diagnosis}_row` + `_merge_{supplement,medication,diagnosis}_row` + `_merge_supply` |
| Read/output forks | `routers/health_data.py` | 14 | `_{supplement,medication,diagnosis}_{pkey,row_dict,supply,group_key}` + `_merge_{supplement,medication,diagnosis}_entries` |
| Domain branches | `chat_tools/chat_tracked.py` | 4 | `if domain["supply"]`, `if domain["has_active"]`, `if domain["date_mode"] == "supply"/"event"`, `if domain["stop_creates_doc"]` |
| Hand-listed field tuples | `routers/health_data.py` | 3 sets | `direct_fields`/`blankable_fields` tuples in the three update functions — these map directly to update-surface registry fields but are hand-copied |
| Hardcoded field-name branches in logic paths | `document_sync.py` | ~208 refs | Field names in attribute, merge, and builder logic |
| `stopped_at`-specific logic | across 3 files | ~40 refs | Hardcoded active/supply/stopped semantics |
| Procurement field-specific refs | `procurement/service.py`, `ranking.py` | ~85 refs | `.supplement_name`, `.canonical_key`, `.form`, `.dose_mg` drilled into procurement criteria/states |
| Thin forks (pkey/group\_key) | `routers/health_data.py` | 3 per domain | Trivially generic — one engine over the config's name field + active\_py |
| Metric columns | `metric_normalizer.py` | 1 hand-tuple | `METRIC_ROW_COLUMNS` — would benefit from the same registry treatment |

### 🧠 Analysis — why forking happened (and why it's the wrong abstraction)

The tracker tables (`SupplementStack`, `MedicationStack`, `DiagnosisList`) became **independent stores** instead of materialized projections. Promotion writes directly to them via per-domain builders; edits mutate them directly via per-domain update handlers. Because the tracker lives alongside the document instead of *being derived from* all documents, every behavior (build, merge, group, output) needs a separate fork.

**What makes this the right abstraction:**

- Document is the SSOT. Every health event → HealthDocument. Append-only.
- Tracked entity "edits" (a user correcting a dose, the AI setting a start date) are **new facts written onto a document** — `create_health_document(extracted_data={dose_mg:..., provenance: user})` — not mutations of a separate table.
- The "current value" of any field for a tracked entity = **fold all documents that mention that entity by canonical_key, take the highest-trust provenance value per field**.
- The tracker table survives as a **materialized cache** rebuileable from documents — never independent truth. Read paths project from it; writes go through the document.

### 🎯 Target Architecture — One Engine, Behavior as Registry Metadata

Extend `FieldSpec` with behavior metadata. Don't worry about the exact schema yet — the point is the principle:

- **merge** strategy: `fill` (first non-blank wins) | `newest` (supply fields) | `earliest` (diagnosis date) | `append` (notes) | `identity` (canonical — not provenance-tracked) | `computed` (supply/run-out — read-time only, never stored)
- **default** value: e.g. `frequency="daily"`, `status="active"`

Then the ~27 forked functions become **four generic, registry-driven functions:**

1. `build_tracked_row(kind, item, provenance)` → iterates the registry, applies defaults, stamps provenance. One call for supplements/medication/diagnosis/metrics/anything.
2. `merge_tracked_row(kind, existing_row, incoming_item)` → iterates the registry, applies merge strategy + provenance precedence. One call.
3. `tracked_row_dict(kind, row, preview)` → iterates the registry's output-surface fields, serializes. One call.
4. `resolve_computed_fields(kind, values, provenance)` → supply/run-out computed at read-time from the folded values.

`TRACKED_DOMAINS` config already encapsulates per-domain differences (name_field, active_py, supply, date_mode, frequency_default). The builder/merger/output-functions become one engine that reads *both* the registry field specs *and* the domain config — zero per-domain code.

**Feed the supply/nuggets/scorecard layer from the folded projection, not from raw tracker table queries.** Because the tracker becomes a cache, read-time computed fields (supply status via `compute_supply_status`) continue as-is — they just read the folded values.

**Procurement** already reads the stack directly (not the router's grouped output), so it's aligned with the target — it just hard-compiles supplement field names. Those should become keyed accessors.

### 🛑 Known Soft-Roof Pigeonholes (not yet fixed — prioritized)

1. **🔴 Build/merge forks** (`document_sync.py` — 7 functions, ~3 per domain × 2): the most egregious. Every new field or default change needs 3 edits. Fix: one `build_tracked_row` + one `merge_tracked_row` over the registry + domain config.
2. **🔴 Read/output forks** (`routers/health_data.py` — 14 functions): every field added needs 3 `_*_row_dict` updates + 3 `_merge_*_entries` updates. Fix: one `tracked_row_dict` + `group_and_output` (already generic).
3. **Orange — `direct_fields`/`blankable_fields` tuples** (`health_data.py` update handlers): these map directly to registry update-surface fields. Drift caught at boot (startup asserts), but they're hand-maintained. Should derive from `surface_field_names("update")`.
4. **Orange — Domain branches in `chat_tracked.py`** (4 branches): each branch is a config flag (`supply`, `has_active`, `date_mode`, `stop_creates_doc`), which is already *data in TRACKED_DOMAINS*. The branching is legitimate — keep the flags, deduplicate the execution paths.
5. **Yellow — Thin forks** (pkey, group\_key): one generic `_tracked_pkey` + `_tracked_group_key` over the config's `name_field` and `active_py`.
6. **Yellow — Procurement supplement field drilling** (~85 refs): supplement-specific field accessors scattered in procurement. Should use a typed config or keyed dict access pattern so procuring a medication works by swapping the config, not copying the module.
7. **Yellow — `METRIC_ROW_COLUMNS`** hand-tuple in `metric_normalizer.py`: same registry-derivation treatment.
8. **Green — Thin-chat domain config branches** (`_finalize_create_dates`, `_stop_document`): the domain config flags already differentiate these; the branching is legitimate. Low priority, already clean.
9. **✅ Resolved — `find_canonical` substring fallback, `chat_completeness` hand-list, `delivery_format` leak, boss-prose mojibake, AGENTS.md.**

### Key design decision already made (2026-06-18)

**`SUPPLEMENT_DELIVERY_LAG_DAYS` was added then immediately removed.** This is the textbook pigeonholing we're fighting — a hardcoded config constant for one field on one domain, redundant with the AI's best-effort inference (Rule 8) and provenance layer. **The rule going forward: the registry defines the fields, the AI populates them, provenance records trust. No per-field estimation math in code.**

---

## How to verify (after a DB purge)

1. Purge procurement + tracker data, re-upload the iHerb supplement PDF.
2. **Extraction:** each supplement keeps its readable name (e.g. `TMG`), `form` = chemical only, `delivery_format` = "Vegetable Capsules".
3. **Promotion:** all items appear in the stack (no 7→1 collapse); `field_provenance` populated (extracted for bottle facts, estimated for `started_at`, default for `frequency`).
4. **Research:** the row's `canonical_name` upgrades to the scientific name; the **document JSON** gains `scientific_name` + `aliases` (stamped `researched`); the card shows readable name + scientific subtitle.
5. **Procurement:** `[PROCUREMENT] next purchase item='Trimethylglycine' … matched>0 top='…TMG…'`; no delivery-format pollution in the query.
6. **Edit a field in chat** (e.g. start date) → that field's provenance flips to `user`; re-uploading the same doc does **not** overwrite it.

Verification is run by the user (CLAUDE.md Rule 13). The repo's own static check is `ruff --select F` from `backend/` (passes clean as of this handover).

---

## Key files

| File | Role |
|------|------|
| `backend/services/document_schemas.py` | Registry SSOT + provenance helpers + `delivery_format` |
| `backend/models/health_record.py` | `field_provenance` + `delivery_format` columns on tracker models |
| `backend/services/document_sync.py` | Promotion: provenance stamps on new rows + precedence-aware merge + research-enrich-tracking |
| `backend/services/research_base.py` | `_enrich_document_identity` — research feedback loop into the document |
| `backend/services/tracked_entity.py` | Manual create/update stamps (`create_tracked_record`, `apply_field_updates`, `mark_user`); `research_preview_map`; sync `group_and_output` |
| `backend/routers/health_data.py` | `*Out` + row dicts expose `field_provenance`; read paths trust stored identity |
| `backend/services/chat_tools/chat_tracked.py` | Chat create/update stamps; `_tracked_output` exposes provenance |
| `backend/services/procurement/` | `ranking.build_search_query` (readable name, no filter), `service._supplement_alias_map`, `providers/iherb.py` markers |
| `frontend/src/design-language/TrackedFields.jsx`, `pages/Stack.jsx`, `design-language/TrackedItemPage.jsx` | Form field + card meta + scientific subtitle (frontend AI extending) |

---

## Session 2026-06-20 — Extraction Prompt & Frontend Polish

### Extraction prompt stripped to essentials
Removed contradictory rules, specific-condition mentions, and the massive name-formatting paragraph. Prompt went from ~25 lines of guardrails to 8 permissive rules. Key change: Rule 4 no longer says "never infer diagnoses" — instead "extract everything, null unknowns, provenance handles trust."

### Frontend render-by-provenance
Added `provClass()` and `provLabel()` utilities to `TrackedFields.jsx`. Inferred fields render dim/italic with `~` prefix on tracker item cards in Stack, Medications, and Diagnoses pages. CSS lives in `TrackedItemPage.jsx`.

### Toast icon system (SSOT in theme.js)
- `STAGE_META` — process stages (Brain/Thinking, Wrench/Tools, Shield/Redaction, FileSearch/Extraction)
- `ACTION_META` — user actions (Trash2/Delete, Plus/Create, Pencil/Update, HardDrive/Upload, RefreshCw/Sync, Sparkles/Generate)
- `GROUP_META` — backend group_key → icon mapping (task:research→Brain, upload:*→HardDrive, sync:*→RefreshCw, etc.)
- Priority: action → stage → group_key → error/done fallback
- Toast CSS moved from `index.css` into `ProcessingStatusBar.jsx` (design-language pattern)
- Design doc: `docs/design-toast-system.md`

### Naming cleanup
- `research_seed.py` → `suggest_service.py` (`AutocompleteService` → `SuggestService`)
- `autocomplete` → `suggest` everywhere (config keys, API route, DB table, LLM task)
- `PROVENANCE_ESTIMATED` → `PROVENANCE_INFERRED`
- `nuggets.py` → `dashboard_nuggets.py`
- `context.py` → `brain_context.py`
- `scorecard.py` → `health_scorecard.py`
- `llm_usage.py` → `llm_telemetry.py`
- `document_sync.py` → `document_lifecycle.py`
- `processing_hub.py` → `progress_hub.py`
- `tool_loop.py` → `chat_tool_loop.py`
- `system_documents.py` → `legal_documents.py`
- `metric_anomaly_service.py` → `metric_anomaly.py`
- `models/autocomplete.py` → `models/suggest.py` (`AutocompleteCache` → `SuggestCache`)
- Shopping → Procurement everywhere (frontend + backend)

### Frontend fixes
- Empty panels (Procurement/Insights/Reports) no longer show on new accounts — system documents excluded from data presence
- Delete-all-documents skips read-only system documents
- `Shopping.jsx` → `Procurement.jsx` with all API keys updated

### Backend fixes
- 503 LLM crashes during upload now return 502 with toast notification instead of 500
- `upload_failed()` called before re-raise so toast shows error state
- Procurement entity-agnostic: `ProductCriteria.item_name`, `_entity_alias_map`, `kind` param
- All `shopping` references → `procurement` (group_keys, data scopes, job_type)

### Still remaining
- Universalize provenance to metrics and document-level fields
- Toast dual-icon system for group+activity display (see `docs/design-toast-system.md`)
- Back-of-bottle procurement extraction
