# O1 — Stored `canonical_norm` + `aliases_norm` Refactor

> **Status: NOT IMPLEMENTED — needs Claude Opus 4.7 / Claude Code review**
>
> **Surface scan (2026-05-15):** `make_find_canonical` in `research_base.py:54-93` still uses the inline `regexp_replace` towers, O(N) Python alias scan, and Tier 4 ILIKE fallback this doc proposed deleting. Zero stored norm columns exist in the codebase. The autocomplete↔research bridge (via `initial_research_service.suggest()` at line 46) handles fuzzy matching, but the "does this already exist?" existence gate is still broken — Python `normalise_name` strips stopwords, SQL regexp doesn't, so they disagree and create duplicate research rows. Estimated ~80 lines added, ~100 lines deleted, net faster and more correct. Full audit below.

## The Problem

Right now we have two diverging normalisation paths:

1. **Python** — `services/health_utils.py:normalise_name()` strips special chars, collapses whitespace, removes stopwords (capsules, premium, HCI, reduced, etc.).
2. **SQL** — `func.regexp_replace(func.lower(canonical_name), '[^a-z0-9\\s]', '', 'g')` then collapse whitespace, computed inline in every query that needs it.

The SQL version is only an *approximation* of the Python version — it strips special chars and casing but doesn't apply the stopword filter. Every query that wants normalised matching has to duplicate this regex inline. `find_canonical` runs four tiers, three of which now use this inline regex; `_enrich_with_research` uses the same regex; `research_supplement` duplicates it again on its existence check.

This costs us:

- **Performance** — every lookup runs `regexp_replace` against the whole column, defeating any index on `canonical_name`.
- **O(N) alias scan** — Tier 2 of `find_canonical` does `select(SupplementResearch)` then iterates *every row* in Python and normalises each alias. Fine at 50 supplements; awful at 5000.
- **Stopword drift** — Python normalisation removes `"capsules"`, `"premium"`, `"reduced"`, `"hci"`, etc. SQL doesn't. So `"Glutathione (Reduced)"` Python-normalises to `"glutathione"` but SQL normalises to `"glutathione reduced"`. They don't agree.
- **Divergent canonicals → duplicate rows** — two LLM runs returning slightly different canonical strings for the same molecule (`"Vitamin C"` vs `"Ascorbic Acid"`) both pass the existence check and both get inserted. UNIQUE on `canonical_name` doesn't help because the strings differ.
- **Bug surface** — every new lookup tempts a developer to write the regex one more time and forget the stopword pass. Guaranteed bug factory.

## The Fix

Persist the normalised values as columns. One source of truth, indexed, populated by a single function (`normalise_name`).

```python
class SupplementResearch(Base):
    __tablename__ = "supplement_research"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    canonical_name = Column(Text, nullable=False, unique=True, index=True)
    canonical_norm = Column(Text, nullable=False, unique=True, index=True)   # NEW
    aliases = Column(JSONB, nullable=True)
    aliases_norm = Column(ARRAY(Text), nullable=True)                         # NEW
    ...
```

Populate both `_norm` columns from a SQLAlchemy `before_insert`/`before_update` event listener that calls `normalise_name`. Single point of normalisation, no drift.

```python
@event.listens_for(SupplementResearch, "before_insert")
@event.listens_for(SupplementResearch, "before_update")
def _normalise_on_write(_mapper, _connection, target):
    target.canonical_norm = normalise_name(target.canonical_name)
    target.aliases_norm = [
        n for n in (normalise_name(a) for a in (target.aliases or [])) if n
    ]
```

Add a GIN index on `aliases_norm`:

```sql
CREATE INDEX idx_supplement_aliases_norm ON supplement_research USING GIN (aliases_norm);
```

## The Payoff

### `find_canonical` collapses from 4 tiers to 1

```python
async def find_canonical(db, name):
    norm = normalise_name(name)
    if not norm:
        return None
    result = await db.execute(
        select(SupplementResearch).where(
            or_(
                SupplementResearch.canonical_norm == norm,
                SupplementResearch.aliases_norm.any(norm),
            )
        ).limit(1)
    )
    return result.scalar_one_or_none()
```

- One indexed query. Single round-trip.
- No `regexp_replace` defeating the index.
- No O(N) Python alias loop. The `aliases_norm.any(norm)` hits the GIN index.
- No autocomplete-LLM-as-fallback inside `find_canonical`. (Move autocomplete fuzzy matching into `get_or_research` if you still want it for misspellings — keeps `find_canonical` cheap and pure.)

### Kills H5

The O(N) alias scan is gone. `aliases_norm.any(norm)` is GIN-indexed. Fast at any scale.

### Kills M4

Add `aliases_norm` to the existence check inside `research_supplement`. Now if LLM returns canonical `"Ascorbic Acid"` and a row already exists with `aliases_norm` containing `"vitamin c"`, the second research call finds it. Insert side: the new `canonical_norm UNIQUE` catches direct duplicates. Together: one row per molecule, regardless of input phrasing.

### Kills the diverging Python/SQL normalisation

Every consumer reads from the indexed column. Nothing computes regex inline. If you change `normalise_name`, a single `UPDATE supplement_research SET canonical_norm = normalise_name(canonical_name)` backfill brings everything back into agreement.

### `_enrich_with_research` simplifies

```python
async def _enrich_with_research(self, suggestions, db):
    norms = [normalise_name(s["canonical"]) for s in suggestions]
    norms = [n for n in norms if n]
    rows = await db.execute(
        select(SupplementResearch).where(
            SupplementResearch.canonical_norm.in_(norms)
        )
    )
    ...
```

No regex, no `func.lower`, no two-call regexp_replace tower.

## Migration Plan

1. **Schema** — add `canonical_norm` and `aliases_norm` columns. `auto_migrate()` handles add-only — perfect for this. Add the GIN index manually (auto_migrate doesn't do indexes).
2. **Backfill** — one-shot script: `UPDATE supplement_research SET canonical_norm = normalise_name(canonical_name), aliases_norm = ...`. Or do it as a startup task on first deploy.
3. **Listener** — register the `before_insert`/`before_update` event listener in `services/supplement_research.py` (so it loads via the existing `import services.supplement_research` side-effect in `main.py`).
4. **Set `nullable=False` on `canonical_norm`** — only after backfill completes. Or stage it: nullable initially, backfill, then alter.
5. **Add UNIQUE on `canonical_norm`** — after backfill confirms no duplicates. If duplicates exist, dedup them first (merge aliases into the keeper, delete the rest). This is the audit step that finally normalises any historical drift.
6. **Rip out the inline regex** — once the columns exist and are populated, delete the `regexp_replace` towers from `find_canonical` (lines 31-37, 60), `_enrich_with_research` (lines 542-548), `research_supplement` (lines 162-168). Replace with simple `canonical_norm == norm` lookups.
7. **Delete Tier 4 ILIKE entirely** — with proper indexed normalisation, it adds nothing. Tier 1 already catches normalised matches; Tier 4 only existed to handle "almost-matches" that the regex couldn't.
8. **Delete the `_enrich_with_research` Python alias-merge loop** — `aliases_norm` lookup catches alias matches at the SQL level.

## Knock-on cleanups (do these in the same PR)

- **`research_supplement`'s existing-row check** — currently rebuilds the regex tower (line 162-168). Replace with `find_canonical(db, canonical)`. One implementation, one set of bugs.
- **`SupplementStack` could get the same treatment** — add `supplement_norm` column. Then `_has_active_supplement` becomes `WHERE supplement_norm = norm AND stopped_at IS NULL`. Indexed, no Python loop. (Currently does `select all rows then iterate normalise_name(row.supplement_name)` — same antipattern.)

## What this doesn't fix

- **M6** (Unicode strip) — `normalise_name` still nukes accented chars. Fix `normalise_name` to call `unicodedata.normalize("NFKD")` first; the stored columns automatically pick up the better normalisation on next write. Backfill once.
- **M7** (dose tokens) — same story. Add `\b\d+\s*(mg|mcg|iu|g|ml)\b` strip to `normalise_name`, backfill, done. The point is: once normalisation is centralised in one function and persisted in indexed columns, improving it means changing one place + one backfill.
- **M8** (failed research retry storms) — orthogonal to this refactor; needs a negative cache.

## Estimated scope

- **~80 lines added** (model columns + listener + migration script + index)
- **~100 lines deleted** (4 separate regex towers, 2 Python normalisation loops, Tier 4 ILIKE, the in-Python alias scan)
- **Net:** less code, faster, more correct.

## Why this is the cleanup that pays back forever

Right now, every time someone touches name resolution, they have to remember:
- Apply the regex pattern in the SQL query
- Match it against `normalise_name` in Python
- Don't forget the stopwords (Python only)
- Don't break the alias loop (which is also doing normalisation)
- Don't forget to update both `find_canonical` AND `_enrich_with_research` AND `research_supplement` AND chat tools when the rules change

After this refactor: change `normalise_name`, run the backfill, done. One function, one column type, one index. The architectural rule "every logical operation has exactly ONE implementation" (CLAUDE.md SSOT) is finally true for normalised name resolution.
