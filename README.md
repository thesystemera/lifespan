# LifeSpan

A personal health-data platform. People upload blood results, GP letters, wearable exports and photos; AI extracts the
values into one long-term health profile with trend charts, insights and a voice assistant that knows that history.

**Status:** ran live with real users in 2026. It is no longer hosted; this is the full source as it stood, published as a
portfolio piece. Built solo by Simon Che de Boer.

> Not medical advice. LifeSpan organises a person's own records; it does not diagnose or treat anything.

## What it does

- **Document extraction:** PDFs, scans and photos go through OCR (PyMuPDF, EasyOCR) and an LLM extraction loop that maps each
  value onto one field registry. Every value keeps its provenance (default, inferred, researched, extracted or entered by the
  user), and provenance decides which value wins when sources disagree.
- **One field registry:** the same registry drives the extraction prompts, the chat tools and the trackers. Startup fails if
  they drift apart.
- **Voice assistant:** streams the model's answer to text-to-speech sentence by sentence over WebSockets, with per-user voice
  sessions and priority-ranked speech slots (batched Orpheus TTS, faster-whisper for speech in).
- **Integrations:** Gmail (scoped queries that keep invoices and clinic letters and drop newsletters), Google Drive and
  Calendar, Fitbit, Oura, Withings and Samsung Health.
- **Supplement procurement:** compares prices across retailers by cost per active gram.
- **Accounts and billing:** JWT/OAuth2 sign-in, Stripe subscriptions, legal pages served from `backend/legal/`.

## Stack

| Part | Technology |
|------|------------|
| Backend | Python, FastAPI, async SQLAlchemy 2.0, PostgreSQL 16, Redis 7 |
| AI | Gemini and DeepSeek routed per task, SentenceTransformers, faster-whisper, Orpheus TTS |
| Frontend | React 18 PWA, Vite, Recharts |
| Infrastructure | Docker Compose with NVIDIA GPU, S3 storage, Playwright for scraping |

Roughly 36,000 lines of Python and 18,000 of React/JavaScript.

## Layout

```
backend/    FastAPI app: routers/, services/ (extraction, voice, integrations), models/, core/ (config, security)
frontend/   React PWA
docs/       design notes and architecture references
```

## Running it

1. Create a `.env` in the project root with `POSTGRES_PASSWORD` (any password for the local database) and the settings
   `backend/core/config.py` reads (`SECRET_KEY`, `GEMINI_API_KEY`, and the OAuth / Stripe keys for any integration you want to use).
2. `docker compose up --build` (the database container creates the database itself).
3. Running PostgreSQL yourself instead of in Docker: set `POSTGRES_PASSWORD` and `DATABASE_URL`, then `python init_db.py`
   creates the database once.
