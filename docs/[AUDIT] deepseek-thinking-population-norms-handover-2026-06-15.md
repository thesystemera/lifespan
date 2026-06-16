# DeepSeek Thinking + Population Norms Handover

Date: 2026-06-15

Scope: DeepSeek V4 thinking exposure, population norms research, context brain latency, JSON reliability, and stale progress toasts.

## Summary

Population norms are working again. A successful run populated the `metric_norms` cache and the frontend lab cards/charts showed norm markers again.

The unresolved issue is performance: enabling visible DeepSeek thinking made research/context work dramatically slower. Do not treat this as settled. The next pass needs controlled benchmarking before changing routing policy broadly.

Observed successful norms run:

- `Norms research - got 68/68 metrics from research model`
- `Norms - inserted 68, updated 0 rows for 31-50/male`
- `norms.lookup OK - 36710 chars text`
- `thinking [49247 chars (~12311 tok)]`
- `chunks=28512`
- `total=315501ms`

That is about 5m15s for one population-norm research call. The final JSON was large, but the exposed thinking stream was larger.

## What Was Broken

The original symptom looked like a frontend/chart issue because norm lookups appeared to run, but the UI did not show norms.

Actual failure chain:

1. `metric_norms` table was empty.
2. `query_metric_norms` cache-missed and called DeepSeek research.
3. DeepSeek response failed JSON parsing or returned unusable data.
4. The tool returned apparent success with empty norms instead of failing loudly.
5. Chat history compressed tool output to `{"tool":"query_metric_norms","status":"ok"}`, hiding the failure.
6. Frontend had no rows to render, so charts/cards showed no norm levers.

Fixes applied during this investigation:

- `backend/core/config.py`
  - `LLM_RESEARCH_MAX_TOKENS` changed from `8192` to `32768`.
- `backend/services/chat_tools/chat_norms.py`
  - Empty DeepSeek output now raises.
  - Invalid JSON now raises with parse detail.
  - No valid rows now raises.
  - Rows must be inserted or updated after research.
  - Returned norms are based on saved/matched requested keys, not loose truthiness.
  - `_save_norms()` returns `(inserted, updated)`.

## Current Thinking Switches

There are two separate concepts that are currently too tightly coupled:

1. UI progress/thinking display
2. Provider-level exposed thinking / `reasoning_content`

Relevant files:

- `backend/core/config.py`
  - `LLM_ACTIVITY_DOMAINS`
  - `LLM_THINKING_DOMAINS`
- `backend/services/llm_service.py`
  - `_thinking_enabled_for()`
  - `_llm_generate_once()`
  - `llm_chat()`
  - `_parse_deepseek_sse_chunk()`
- `backend/services/context.py`
  - `_llm_extract_context()` hard-passes `thinking=True`.
- `backend/services/tool_loop.py`
  - `run_tool_loop(... extended_thinking=True)` by default.
  - Installs scoped LLM activity callbacks around tool execution.
- `backend/services/chat_service.py`
  - Uses context route `needs_thinking` for chat/tool-loop.
  - Creates nested progress trackers for LLM calls inside tools.

Important current behavior:

- `llm_generate()` computes `effective_thinking` as true if:
  - caller passes `thinking=True`, OR
  - the domain is in `LLM_THINKING_DOMAINS` and either `on_thinking` or LLM activity is active.
- Tool execution can install an LLM activity callback so nested research calls can show progress.
- That callback can cause `effective_thinking=True`.
- For DeepSeek, `effective_thinking=True` sends:

```json
{
  "thinking": { "type": "enabled" }
}
```

This means "show progress/thinking in UI" can accidentally become "request exposed DeepSeek thinking mode."

## Important Open Question

The user is correct to challenge the mental model.

DeepSeek V4 may perform internal reasoning by default. The slowdown appeared when we enabled viewing/streaming of thinking. The question is not "does the model think?" The question is:

Does asking DeepSeek to expose `reasoning_content` change latency, token accounting, chunk count, final JSON reliability, or server-side scheduling compared with not exposing it?

Do not answer this from vibes. Benchmark it.

DeepSeek docs to revisit:

- Thinking mode: https://api-docs.deepseek.com/guides/thinking_mode
- Chat completion params: https://api-docs.deepseek.com/api/create-chat-completion
- JSON output: https://api-docs.deepseek.com/guides/json_mode

Docs note as of 2026-06-15:

- `thinking` accepts `enabled` / `disabled`.
- DeepSeek docs list `thinking` default as enabled for current V4 API.
- `reasoning_effort` supports `high` and `max`.
- JSON Output requires `response_format: {"type":"json_object"}` plus prompt instructions.
- JSON mode may occasionally return empty content.

Our code currently sends `thinking: {"type":"enabled"}` when effective thinking is true. It does not clearly send `thinking: {"type":"disabled"}` when false. Benchmark omitted vs explicit disabled.

## JSON Reliability Issue

During this pass, `llm_generate(... json_mode=True ...)` for DeepSeek logged JSON mode, but the request path did not appear to add:

```json
{
  "response_format": { "type": "json_object" }
}
```

Gemini JSON mode is configured via `response_mime_type = "application/json"`, but DeepSeek needs its own `response_format` field.

Candidate fix after benchmarking:

- In the DeepSeek branch of `_llm_generate_once()`, if `json_mode=True`, add:

```python
body["response_format"] = {"type": "json_object"}
```

Also make sure the prompt contains the word `json` and a shape/example, per DeepSeek docs. The norms prompt already strongly asks for a JSON object, but confirm wording after the change.

## Benchmark Plan

Run a small benchmark script or controlled endpoint. Do not use live chat as the only measurement.

Use the same model, prompt, metric list, temperature, max_tokens, and network environment for each case.

Suggested matrix:

1. DeepSeek V4 Pro, norms prompt, 10 metrics
2. DeepSeek V4 Pro, norms prompt, 68 metrics
3. `thinking` omitted
4. `thinking: {"type":"enabled"}`
5. `thinking: {"type":"disabled"}`
6. enabled + `reasoning_effort: "high"`
7. enabled + `reasoning_effort: "max"` only if needed
8. JSON `response_format` absent vs present

Record:

- Request body knobs: model, max_tokens, thinking, reasoning_effort, response_format.
- Time to first SSE chunk.
- Time to first `reasoning_content`.
- Time to first final `content`.
- Total time.
- Chunk count.
- Reasoning char count.
- Final content char count.
- `completion_tokens_details.reasoning_tokens` if returned.
- Finish reason.
- Parse success/failure.
- Number of norm rows matched.
- Number of rows inserted/updated.
- Whether empty content occurred.

Repeat each case at least 3 times. DeepSeek latency variance can otherwise mislead.

## Likely Product Direction

Recommended direction unless benchmark disproves it:

1. Decouple UI progress from provider exposed thinking.
2. Keep progress toasts: "Research model working", "Using tools", "Saving norms".
3. Do not enable DeepSeek exposed thinking automatically just because progress UI exists.
4. Disable exposed thinking for strict JSON/background research jobs by default:
   - `LLM_RESEARCH`
   - population norms
   - autocomplete/cache seeding if affected
5. Consider disabling exposed thinking for `LLM_CONTEXT` brain if latency remains high.
6. Allow exposed thinking for user-facing chat/tool work only when it is worth the latency.

Potential config split:

```python
LLM_ACTIVITY_DOMAINS = [...]
LLM_EXPOSE_THINKING_DOMAINS = [...]
DEEPSEEK_THINKING_MODE_BY_DOMAIN = {
    "LLM_RESEARCH": "disabled",
    "LLM_CONTEXT": "disabled",
    "LLM_ANALYSIS": "enabled",
    "LLM_CHAT": "enabled",
}
```

Naming does not matter as much as the invariant:

UI activity != provider exposed reasoning.

## Progress Toast Issue

Screenshot showed norms visible but an activity toast still said:

- `Activity`
- `2 running`
- `Extraction model via generate insight`
- thinking snippets

Likely explanation:

- Frontend keeps a job active until it sees `job.completed` or `job.failed`.
- If the browser/WebSocket disconnects while away from the tab, the final event can be missed.
- The last `job.stage` then remains active.
- A refresh clears it because active jobs live in frontend state.

Potential fixes:

1. Add stale active-job timeout on frontend for long-idle `job.stage` records.
2. Add backend job status/resume API if we want exact recovery.
3. Emit a final `scope_end`/completion for nested LLM trackers even when the outer tool completes.
4. On WebSocket reconnect, clear stale active LLM jobs or reconcile from server state.

Do not confuse this with the DeepSeek latency issue. It is a separate lifecycle problem.

## Files To Inspect Next

- `backend/services/llm_service.py`
  - DeepSeek request body construction
  - `effective_thinking`
  - JSON response format
  - logging of first content vs first reasoning
- `backend/services/context.py`
  - hard-coded `thinking=True`
  - 60s timeout for context brain
- `backend/services/tool_loop.py`
  - `extended_thinking` default
  - scoped `set_llm_activity_callback()` around tools
- `backend/services/chat_tools/chat_norms.py`
  - norms prompt
  - row matching and parse failure behavior
- `frontend/src/context/ProcessingContext.jsx`
  - stale active jobs
  - WebSocket reconnect behavior

## Guardrails

- Do not remove real provider/system prompts. That is unrelated to old visible `ChatMessage(role="system")` UI messages.
- Do not use chat UI as the benchmark harness. It adds context brain, tool loop, nested LLM trackers, SSE rendering, and frontend state.
- Do not judge DeepSeek exposed thinking by one run. Run a matrix.
- Do not turn off all progress UI just to make DeepSeek faster. The product value is real; decouple it from provider reasoning exposure.

