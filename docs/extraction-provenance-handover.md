# Handover — Extraction, Field Provenance & the Research Feedback Loop

**Date:** 2026-06-18
**Status:** Backend implemented & ruff-clean. Frontend card rendering in progress (separate AI). Not yet stress-tested end-to-end — needs a DB purge + re-upload pass.
**Read alongside:** `CLAUDE.md` Rules 14 (Quick Data First), 16 (Chat Tool Consolidation), 27 (TrackedEntity), 29 (Procurement), 31 (Thin Wrappers), and the new **Rule 32 (Progressive Enhancement + Field Provenance)**, plus the memory note `document-schema-registry-ssot.md`.

---

## The premise (the thing to preserve)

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
