# AI Capability Roadmap

## Already Covered (existing tools)

| Capability | How |
|-----------|-----|
| Metric comparison across time windows | Two `get_metrics` calls, compare in reasoning |
| Supplement interaction checking | `query_supplement_research` returns `interactions` field per supplement |
| Anomaly / trend detection | Insights system — periodic scheduled runs cover this |
| Structural health reporting | Reports system — doctor visit, specialist referral, supplement report, etc. |
| Missing data surfacing | `query_missing_data` — supplements, document gaps |
| Document reprocessing | `reprocess_document` — re-run AI extraction on bad OCR |
| Goal setting | Memories system — write goal to `health_context.md`, reference in future conversations |
| UI control | `open_document`, `navigate_to` — AI opens documents, navigates pages |

## Scheduled Automation (planned)

Periodic insight + report runs driven by cron/scheduler:
- Weekly: sleep deep-dive, supplement review
- Monthly: full analysis, cardiovascular check
- On data change: re-run relevant insights when new labs/stack changes arrive

This effectively covers anomaly detection, trend comparison, and interaction checking without dedicated tools.

## Genuine Gaps

### Population Norms (next)

The AI has no reference data. It can say "your Vitamin D is 22 ng/mL" but not "22 is in the 15th percentile for men your age — 85% of your peers have higher levels." Samsung Health does this well; the motivational impact is real. Also essential for insight/report quality — a "low" flag from a lab is less useful than a population percentile.

**Approach**: AI-researched norms, cached per metric type. Same pattern as `SupplementResearch` — Gemini + web search → structured data → DB cache → tool-accessible. Age and sex stratified where research supports it.

### Goal Tracking (later)

Write-only today. A `user_goals` table + periodic check against incoming metrics would close the loop. "Your resting HR hit 58 this week — that's below your 60 target. Nice work."

### Raw File Re-check (speculative)

When extraction confidence is low, the AI could re-examine the original file with a fresh Gemini vision call focused on the specific ambiguous field. Different from `reprocess_document` which re-runs the entire extraction prompt. This is targeted: "look at this specific region of the image and tell me if that number is 4 or 7."
