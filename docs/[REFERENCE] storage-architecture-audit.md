# Storage Architecture Audit

## Rule

**Structured data lives in PostgreSQL. Filesystem stores only binary blobs and their cached derivatives.** Every component must be able to query every other component without crossing the DB/filesystem boundary.

## Current state

### Database (PostgreSQL)

| Model | Table | Purpose |
|-------|-------|---------|
| User | `users` | Auth, profile |
| HealthMetric | `health_metrics` | All metrics including age, steps, labs, wearables |
| MetricNorm | `metric_norms` | Population percentile cache per metric/age/sex |
| HealthDocument | `health_documents` | Universal event log — every upload, insight, supplement change |
| SupplementStack | `supplement_stack` | Active supplement tracking |
| SupplementResearch | `supplement_research` | AI-researched supplement data |
| Conversation | `conversations` | Chat sessions |
| ChatMessage | `chat_messages` | Chat history with tool calls/results |
| UserMemory | `user_memories` | AI memory notes (migrated from filesystem 2026-05-09) |
| UserIntegration | `user_integrations` | OAuth connections (Gmail, Fitbit, Oura, Withings) |
| EmailSearchProfile | `email_search_profiles` | Gmail search query configs |
| EmailArchive | `email_archives` | Synced email records |
| AutocompleteCache | `autocomplete_cache` | LLM autocomplete query cache |
| HealthReport | `health_reports` | Generated health reports |

### Filesystem

| Path | What | Justification |
|------|------|--------------|
| `uploads/{user_id}/*` | Original uploaded files (PDF, image, CSV, ZIP) | Binary blobs, need re-processing, users may want originals |
| `uploads/{user_id}/*.thumb.jpg` | Thumbnail cache | Derived from originals, ephemeral cache |
| `uploads/memories/{user_id}/*.md` | **DEPRECATED** — migrated to `user_memories` table | Old files may still exist, new writes go to DB |
| `voice/` | TTS audio cache | Ephemeral, regenerated on demand |

### Both (DB row + filesystem file)

| Item | DB | Filesystem | Status |
|------|----|-----------|--------|
| HealthDocument | `health_documents` row with `file_key` pointing to original | Original file at `uploads/{file_key}` | Correct — document is the DB row, file is the source blob |
| Thumbnails | No dedicated row — implied by `{doc_id}.thumb.jpg` convention | `uploads/{user_id}/{doc_id}.thumb.jpg` | Questionable — should thumbnails have a DB row? Currently a caching convention. |

## Inconsistencies resolved

| Issue | Before | After (2026-05-09) |
|-------|--------|---------------------|
| Memory storage | Markdown files in `uploads/memories/` | `user_memories` table + `memory_note` HealthDocument |
| Norms endpoint | Required age/sex from localStorage | Reads age from `health_metrics`, falls back to `user_memories` |
| auto_migrate | Column-level only, new tables silently skipped | `Base.metadata.create_all` + column migration |
| Memory lookup | File I/O with `os.listdir`, `aiofiles` | SQLAlchemy `select(UserMemory)` |

## Inconsistencies remaining

| Issue | What | Priority |
|-------|------|----------|
| **File system config** | `LOCAL_UPLOAD_DIR` handles uploads AND some structured data. Should be purely for blobs. | Medium |
| **Thumbnail persistence** | Thumbnails have no DB row — they exist by convention. If a file is deleted, the thumbnail might persist or be orphaned. | Low |
| **Voice audio cache** | Voice TTS generates files to disk. Should these be in a DB table for cache management? | Low |
| **Export parsers** | Samsung Health ZIP import writes intermediate files. These are processing artifacts, should be temp-only. | Low |
| **No migration path** | If DB is wiped, filesystem blobs survive but all structured data is gone. Backup strategy needs both layers. | High |
| **Memory file migration** | Old `.md` memory files still on disk. New code ignores them — they're dead data. Could run a one-time import. | Low |

## Access patterns — who reads what

| Reader | Reads from | Boundary crossing? |
|--------|-----------|-------------------|
| Chat AI (all tools) | DB only | No |
| Insight generator | DB only | No |
| Norms endpoint | DB only (metrics + user_memories) | No |
| Document viewer | DB (document row) + filesystem (thumbnail) | Yes — necessary, thumbnails are image blobs |
| Upload endpoint | Filesystem (write blob) + DB (create document row) | Yes — necessary, upload is filesystem→DB |
| Thumbnail service | Filesystem (read original → write thumbnail) + DB (update document) | Yes — necessary |
| Export parsers | Filesystem (read uploaded ZIP) → DB (create metrics) | Yes — necessary |
| Gmail sync | External API (Gmail) → DB (EmailArchive + HealthDocument) | No (filesystem only for attachment blobs) |

All DB↔filesystem crossings are for binary blobs (uploads, thumbnails, attachments). No structured data crosses the boundary.

## Migration & backup implications

Keeping original files on disk alongside DB rows is the correct pattern:
- If DB is corrupted, originals can be re-processed
- If filesystem is lost, extracted data survives in `extracted_data` JSONB
- Full backup requires both PostgreSQL dump + `uploads/` directory

A migration or DB restore would:
1. Restore PostgreSQL dump (all structured data)
2. Restore `uploads/` directory (originals + thumbnails)
3. Thumbnails can be regenerated from originals if lost
4. Memories, metrics, documents, norms all live in the DB dump
