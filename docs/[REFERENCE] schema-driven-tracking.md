# Schema-Driven Tracking

## Principle

Document extraction schemas should build as much of the system as is practical. If a field changes in the schema, extraction prompts, generated document descriptions, chat tools, API metadata, and frontend tracker forms should pick it up through shared registries or helpers instead of copied field lists.

The source of truth for extracted document fields is `backend/services/document_schemas.py`, specifically `EXTRACTED_ITEM_SCHEMAS`.

## Extraction vs Tracking

Extraction captures facts visible or reasonably inferable from a document: bottle labels, prescriptions, receipts, shipping emails, GP notes, discharge notes, and similar sources.

Tracking computes state from those facts. Remaining supply, run-out dates, freshness, and active supply status are not document facts. They are derived from fields like `quantity`, `frequency`, `purchase_date`, `started_at`, and `stopped_at`.

Research and insight fields do not belong in the basic extraction/tracker schema. Recommended dosages, dosage tiers, protocols, interactions, effectiveness ratings, and evidence summaries belong in research, insights, or reports.

## Shared Health-Product Shape

Supplements and medications should share common health-product facts unless there is a clear reason not to:

- `name`
- `brand`
- `form`
- `dose_mg`
- `quantity`
- `frequency`
- `purchase_date`
- `started_at`
- `stopped_at`

Use `null` when a shared concept is not applicable or not available. Do not split fields by domain just because one domain often leaves them empty.

Medication-specific fields currently include `dosage`, `prescriber`, and `reason`. Diagnoses use their own shape because they are not supplies: `name`, `date`, `status`, and `severity`.

## Current State

Implemented:

- `EXTRACTED_ITEM_SCHEMAS` defines extracted item fields.
- Upload extraction prompt schema is generated from `EXTRACTED_ITEM_SCHEMAS`.
- Chat `create_document` field summaries are generated from `EXTRACTED_ITEM_SCHEMAS`.
- `/health/tracked-schemas` exposes tracked schema metadata for supplements, medications, and diagnoses.
- `merge_supply_fields()` centralises supply/date merge semantics.
- `compute_supply_status()` centralises remaining-supply math.
- `TrackedFields.jsx` centralises common frontend tracked-form rendering, defaults, payload conversion, and item-to-form mapping.

Still worth doing:

- Make Stack, Medications, and Diagnoses consume `/health/tracked-schemas` or a generated frontend schema module instead of local field arrays.
- Generate chat tool create/update parameter schemas from shared field metadata.
- Reduce duplicated Pydantic create/update/output models where practical, while keeping DB models explicit.
- Add field metadata such as label, input type, nullable, blankable, frontend visibility, chat visibility, and extraction visibility to the backend registry.
- Keep domain-specific behavior declarative: domain name field, research category, extra fields, and display ordering.

## Rule Of Thumb

When adding or changing a tracked field, start at the schema registry. If the next step is editing three separate field lists by hand, stop and add or extend a shared helper instead.
