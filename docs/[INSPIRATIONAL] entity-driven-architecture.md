# Entity-Driven Architecture — Unified Data & Schema Model

Status: **design — not yet implemented**
Last updated: 2026-05-07 (merged from unified-document-model.md, document-schema-centralisation.md, schema-ssot.md)

## Philosophy: HealthDocument as Universal Event Log

Every health event is a `HealthDocument`. Supplements, metrics, diagnoses, appointments — they're all just document types. No parallel tables, no dual systems that drift.

```
Every health event is a HealthDocument.
                                            ┌─────────────────────┐
  upload receipt.pdf ──┬──→ HealthDocument  │                     │
  chat: "started mag" ─┘   (type=supplement)│   Document Stream    │
  chat: "stopped mag" ────→ HealthDocument  │   (append-only)      │
  chat: "diagnosed MCAS" ─→ HealthDocument  │                     │
  chat: "weighed 82kg" ───→ HealthDocument  └─────────────────────┘
                                                      │
                                            ┌─────────▼──────────┐
                                            │  Derived Views      │
                                            │  (computed on read) │
                                            │                     │
                                            │  Current stack =    │
                                            │  most recent start  │
                                            │  per supplement     │
                                            │  where no stop      │
                                            └────────────────────┘
```

One tool to create them all: `create_document`. The AI picks the document type, fills the extracted data. Corrections append a new document rather than mutating a row — full audit trail.

## The Problem: Multi-File Drift

Today, adding a field to a document type touches 5-6 files, each with an independent definition:

| Layer | Representation | Example file |
|-------|---------------|------|
| AI extraction schema | Pydantic + JSON Schema text | `document_schemas.py` |
| Storage model | SQLAlchemy Column | `health_record.py` |
| Chat tool schema | Plain dict (OpenAI function schema) | `chat_tools/chat_supplements.py` |
| REST API schema | Pydantic BaseModel | `routers/health_data.py` |
| Frontend form | React state + JSX | `Stack.jsx` |

Five copies. Zero derivation. Manual sync only. Fields that exist in the extraction schema but NOT in the storage model get silently dropped (brand, quantity, purchase_date, etc.).

## The Vision: Define Once, Generate Everything

Define a domain entity in ONE Pydantic model. Everything downstream is generated from it at import time:

```
services/entities/supplement.py   (THE source — define once)
    │
    ├── auto-columns → SQLAlchemy table (indexed columns + JSONB data)
    ├── auto-routes → POST/PUT/GET/DELETE on /health/{table}
    ├── auto-tool-schemas → OpenAI function definitions for chat
    ├── auto-extraction-prompt → LLM extraction instructions (single-schema, not dump-all)
    └── auto-frontend-types → TypeScript .d.ts (via JSON Schema export)
```

Adding a field becomes a one-line change. No manual sync. No drift.

### Why Pydantic

Pydantic models are fully introspectable at runtime:

```python
from pydantic import BaseModel, Field

class SupplementEntity(BaseEntity):
    supplement_name: str = Field(..., description="Name of the supplement")
    form: str | None = Field(None, description="Form/variant, e.g. MK-7, glycinate")
    dose_mg: float | None = Field(None, description="Dose in milligrams")

# Runtime introspection — available to factory code:
for name, field in SupplementEntity.model_fields.items():
    print(f"{name}: {field.annotation} | required={field.is_required()} | default={field.default} | description={field.description}")
```

Every factory function reads `model_fields` and generates output. No code generation step. No build tool. Just Python reading Python at import time.

## Entity Registry

A single module discovers every domain entity. Each entity is a thin Pydantic model with config telling the factories what to generate:

```
services/entities/
    __init__.py          # EntityRegistry — discovers all entities
    base.py              # BaseEntity, field type mapping
    supplement.py        # SupplementEntity
    metric.py            # MetricEntity
    medication.py        # MedicationEntity
    diagnosis.py         # DiagnosisEntity
    appointment.py       # AppointmentEntity
    ...
```

### BaseEntity

```python
# services/entities/base.py

from datetime import datetime
from uuid import UUID
from typing import ClassVar
from pydantic import BaseModel

# Python type → SQLAlchemy Column type
_TYPE_TO_SQL = {
    str: "Text",
    int: "Integer",
    float: "Float",
    bool: "Boolean",
    datetime: "DateTime(timezone=True)",
    UUID: "UUID(as_uuid=True)",
}

class BaseEntity(BaseModel):
    model_config = {"extra": "allow", "use_attribute_docstrings": True}

    __index_fields__: ClassVar[set[str]] = set()   # real DB columns (for SQL WHERE)
    __table_name__: ClassVar[str] = ""              # DB table name
    __entity_label__: ClassVar[str] = ""            # human-readable label
    __entity_icon__: ClassVar[str] = ""             # emoji icon
```

### Example Entity — the only file you edit

```python
# services/entities/supplement.py

class SupplementEntity(BaseEntity):
    __table_name__ = "supplement_stack"
    __entity_label__ = "Supplement"
    __entity_icon__ = "💊"
    __index_fields__ = {"supplement_name", "dose_mg", "started_at", "stopped_at", "user_id"}

    supplement_name: str
    form: str | None = None
    dose_mg: float | None = None
    quantity: int | None = None
    brand: str | None = None
    purchase_date: str | None = None
    notes: str | None = None
```

Add `country_of_origin: str | None = None`. On next startup:
- `auto_migrate()` adds it to JSONB (or `ALTER TABLE ADD COLUMN` if indexed)
- API routes include it in request/response schemas
- Chat tools include it in `create_supplement` / `update_supplement` parameters
- Extraction prompt includes it in the LLM instructions
- Frontend types include it on next build

**One line. Five outputs. Zero drift.**

### Storage: Hybrid Column + JSONB

`__index_fields__` → real SQL columns for querying. Everything else → `data` JSONB column with `extra="allow"`:

```python
class SupplementStack(Base):
    __tablename__ = "supplement_stack"
    id = Column(UUID, primary_key=True, default=uuid4)
    user_id = Column(UUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # __index_fields__ → real columns
    supplement_name = Column(Text, nullable=False)
    dose_mg = Column(Numeric, nullable=True)
    started_at = Column(DateTime(timezone=True))
    stopped_at = Column(DateTime(timezone=True))
    # Everything else — no migration needed
    data = Column(JSONB, nullable=True)  # form, brand, quantity, AI extras...
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
```

Fields you query on → indexed columns, fast WHERE. Fields you display → JSONB, no migration. AI-returned fields beyond the schema → survive in JSONB via `extra="allow"`.

### Extraction: Single-Schema Prompts (not dump-all)

Instead of dumping every document type's schema into one prompt and asking the AI to both classify AND extract, split into two phases:

**Phase 1 — Classifier (cheap/fast):**
Uses `gemini-2.5-flash-lite`. Just picks a category:
```json
{"document_category": "lab_results"}
```

**Phase 2 — Extractor (category-specific):**
Receives ONLY that category's schema, generated from the entity:
```
This is a lab_results document. Extract ONLY these fields:
- metrics: [{name, value, unit, reference_range, flag}]
- diagnoses: [{condition, status, date}]
- provider: str
```

The extractor AI sees one schema. No confusion. Cheaper tokens (shorter prompt). More consistent output shape.

```python
async def process_document(content, schemas, hint=None):
    category = await classify_document(content)  # cheap model, fast
    schema = schemas[category]
    prompt = build_single_schema_prompt(category, schema)  # from entity model_fields
    return await extract_structured(content, prompt)  # better model, focused
```

### How It Connects at Import Time

```python
# services/entities/__init__.py

import importlib
import pkgutil

_registry: dict[str, type[BaseEntity]] = {}

def discover_entities():
    import services.entities as pkg
    for _, name, _ in pkgutil.iter_modules(pkg.__path__):
        mod = importlib.import_module(f"services.entities.{name}")
        for attr in dir(mod):
            obj = getattr(mod, attr)
            if isinstance(obj, type) and issubclass(obj, BaseEntity) and obj is not BaseEntity:
                _registry[obj.__table_name__ or name] = obj

def get_entity(name: str) -> type[BaseEntity]:
    return _registry[name]

def all_entities() -> dict[str, type[BaseEntity]]:
    return dict(_registry)
```

`main.py` calls `discover_entities()` once in `lifespan()`. Then every factory iterates `all_entities()` and generates routes, tools, prompts.

## Current State vs Target

| Layer | Today | Target |
|-------|-------|--------|
| Data model | `HealthDocument` + parallel `SupplementStack` table with own API | HealthDocument as universal event log. SupplementStack is a write-through cache, read path goes through documents. |
| Extraction | `document_schemas.py` has base types only. AI gets dump-all prompt. | Entity registry drives schema-per-category. Two-phase classify→extract. |
| API routes | Hand-written per-entity CRUD in `routers/health_data.py` | Auto-generated from entity `model_fields` |
| Chat tools | Hand-written dict schemas in `chat_tools.py` (~1800 lines) | Auto-generated from entity `model_fields`. Handlers stay custom where they do real logic. |
| Frontend types | Manually kept in sync | JSON Schema export from entity → TypeScript |
| Field changes | Edit 5-6 files, hope nothing is missed | Add one line to the entity |

### What exists today

- `create_document` chat tool (Phase 1 of unified document model — done)
- `document_schemas.py` with base categories and types (scaffold only — no field schemas, no prompt builder)
- `SupplementStack` still has its own REST API and chat tools
- `Stack.jsx` still directly mutates supplement rows

### Migration Path

**Phase 1: Entity registry backbone**
1. Create `services/entities/` with `base.py`, `__init__.py`
2. Implement `discover_entities()` — walks the package, finds BaseEntity subclasses
3. Implement `auto_migrate_entities()` — creates tables/columns from entity definitions
4. Wire into `main.py` lifespan

**Phase 2: First entity (prove the pattern)**
5. Define `SupplementEntity` with all fields + `__index_fields__`
6. Implement `auto_routes()` — generic CRUD against hybrid model
7. Implement `auto_tool_schemas()` — generic query/create/update tools
8. Implement `auto_extraction_fragment()` — single-schema prompt text from model_fields
9. Implement two-phase extraction (classify → extract)
10. Remove old: supplement endpoints in `health_data.py`, tool schemas in `chat_supplements.py`, manual extraction schema text

**Phase 3: Roll out**
11. Convert remaining entities: MetricEntity, MedicationEntity, DiagnosisEntity, AppointmentEntity
12. Frontend: build script to export JSON Schema → TypeScript types
13. Migrate `GET /health/supplements` to compute current stack from documents (filter, group by name, latest event = current state)
14. Collapse `create_supplement` / `update_supplement` into thin wrappers around `create_document`
15. Frontend supplement editing appends correction documents instead of mutating rows

### What doesn't change

- `main.py` — still the coordinator, just calls factory functions instead of manual imports
- `auto_migrate()` — still runs on startup, now driven by entity registry
- ORM watchers (`document_sync.py`, `processing_hub.py`) — unchanged
- All architecture principles in CLAUDE.md — still apply
- Chat tool handlers that do real logic (not just CRUD) — stay custom, only schemas auto-generate
- `create_health_document()` — remains the SSOT factory for all HealthDocument creation

## Why Not Jump to Full Entity Registry Now

The frontend supplement editing UX (`Stack.jsx`) directly mutates rows via `PUT /health/supplements/:id`. That UX must be redesigned to append correction documents instead. Non-trivial frontend work. The path is: entity backbone → prove with supplements → then roll out.
