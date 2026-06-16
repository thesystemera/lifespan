# Infamous Bugs — Do Not Repeat

A running log of bugs that were non-obvious, expensive to debug, or easy to reintroduce. Each entry has a root cause and a rule.

---

## LoadingState recursion (2026-05-15)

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

---

## Garbled Unicode in theme.js (2026-05-15)

Commit e770186 introduced ~27KB of garbled Unicode across theme.js — em-dash characters (`—`) in lab panel summary fields, emoji characters in MOOD/TONE entries, and separator comments all corrupted into thousand-character garbage strings. Theme.js ballooned from 18KB → 45KB. Every `getCategory()` call processed these massive strings.

**Causes OOM** because theme.js is imported by every component. The corrupted strings pollute the entire module graph.

**Rule**: After any commit that touches theme.js comments, emoji fields, or summary/description strings with special Unicode characters (em-dash `—`, smart quotes, etc.), verify: `wc -c frontend/src/design-language/theme.js` should be ~18KB. If it's >20KB, something got corrupted.

---

## Gmail/Drive bypassed the unified ingestion pipeline (2026-05-18)

Gmail sync and Drive sync each had their own inline classify→extract→create chain, skipping redaction entirely (PII sent raw to AI), using `gmail://` pseudo-URIs instead of real stored files (thumbnails broken, PDF export broken, re-processing broken), and Drive hardcoding `file_size=0`. Three separate code paths for the same operation.

**Rule**: All non-wearable sources (upload, Gmail, Drive) → `ingest_document_bytes()` in `services/document_ingest.py`. All wearable exports → `ingest_wearable_export_bytes()`. Never recreate the classify/redact/extract/create chain in sync services; never recreate the store/hash/create/parse metadata chain in wearable routes.

**ESLint max-len guard** (2000 chars) was added specifically to catch these mega-lines. Never lower or remove this guard.

---

## DeepSeek exposed thinking coupled to background research (2026-06-15)

Population norms looked broken because DeepSeek research was failing JSON parse or returning unusable rows while the tool still looked successful. After failing loudly and increasing research output budget, a successful run inserted 68 norms, but exposed DeepSeek thinking made the job take ~315s and streamed ~49k chars of thinking plus ~36k chars of final JSON.

**Rule**: UI progress is not the same as provider exposed reasoning. Do not enable DeepSeek `reasoning_content` merely because the UI wants activity updates. For strict JSON/background jobs, benchmark `thinking` omitted vs explicit disabled vs enabled, and use DeepSeek `response_format: {"type":"json_object"}` when `json_mode=True`.

Full handover: `docs/[AUDIT] deepseek-thinking-population-norms-handover-2026-06-15.md`
