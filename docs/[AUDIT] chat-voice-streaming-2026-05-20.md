# Chat + Voice Streaming Audit — Lifespan.live

Date: 2026-05-20
Scope: chat_service, tool_loop, voice orchestrator, voice/audio routers, useChat, useVoiceStream, ChatMessages, ScratchPad, ProcessingContext, chat_visual.

## A. State machine maps

### 1. Typed chat turn (no voice WS, or `voice=false`)

```
ChatWidget.doSend(content)
└─► useChat._sendToAI(content, voice=false)
    │   streamAbortRef.current = new AbortController()
    │   setMessages(prev => [...prev, userMsg])
    │   pendingVoiceTurnIdRef is null → streamTurnId = "stream-…", streamEvents=[]
    │
    └─► fetch("/api/chat/send/stream") -> SSE reader loop
        │
        backend chat.py `_chat_event_stream`
        ├─ voice_mode = False (force_text=false, voice=false, pipeline.is_connected may be False)
        │
        └─► chat_service.send_message_stream(voice=False, voice_pipeline=None)
            │   skip_user_message=False -> persist user ChatMessage
            │   utterance_messages = [] (no prior_utterances)
            │   context_intelligence_start, context_intelligence
            │   load last 20 ChatMessage rows -> _message_to_content -> Gemini contents
            │   loop_task = asyncio.create_task(run_tool_loop(... on_text, on_thinking,
            │                                                   on_retry, on_tool_start,
            │                                                   on_tool_end))
            │
            │   while loop running:
            │     event_queue items pulled → yield as SSE  (text|thinking|tool_start|tool_end|error)
            │   drain queue (711–724)
            │   await loop_task
            │   persist per-round assistant + tool rows
            │   raw_text = final_text or "".join(streamed_text_parts)
            │   final_text = _strip_voice_tags(raw_text)
            │   persist final assistant row (spoken_content=None)
            │   yield "done"
            │
            frontend SSE handler
            ├─ on each event → appendXxxEvent → syncStreamTurn (updates messages[idx] in place)
            └─ on "done" → updateConversationFromIntelligence; if pendingVoiceTurnIdRef matches, clear refs
```

### 2. Voice turn

```
ChatWidget mic press
├─ startPushToTalk: chat.cancelStream() → controller.abort(); startRecording()
│
useVoiceStream.startRecording
├─ engineRef.current.abort() (silence any in-flight audio engine playback)
├─ ws.send("voice_interrupt")   ◄── always sent, even if no TTS is playing
├─ ws.send("voice_start")
├─ recorder.start(20)  → ondataavailable sends WebM/Opus chunks over /ws/voice
│
backend /ws/voice
├─ "voice_interrupt"  → audio["cleanup"]() then pipeline.handle_interrupt(user_id)
│                       handle_interrupt: cancel tracked user TTS tasks,
│                                         cancel_active_sentences, tts.abort_all,
│                                         _active=False, allow_low_priority(),
│                                         play interrupt reaction (_last_tts_text)
├─ "voice_start"      → handle_voice_start, spawn _StreamDecoder (ffmpeg webm->pcm),
│                       feed PCM into pipeline.feed_pcm -> TranscriptionService -> Silero VAD
│                       VAD chunks → _on_vad_chunk → realtime Whisper → interject filler
│
mic release → recorder.onstop → ws.send("voice_end")
backend "voice_end" → pipeline.handle_voice_end:
├─ cancel any pending interject TTS, clear chunk handler
├─ tts.block_low_priority(); _active=True; _waiting_on_response=True
├─ _play_cached('prelude')                        ◄── covers Whisper gap
├─ realtime Whisper "fast_text"
├─ if fast_text: emit voice_transcript draft, _play_low_prio('impulse', fast_text)
├─ accurate Whisper "final_text"
└─ emit voice_transcript final
   (this fires via /ws/voice → ws.onmessage in frontend → onTranscript(text))

frontend onTranscript
└─► useChat.finalizeTranscript(text):
    setMessages(...) (commit user message)
    _sendToAI(text, { skipUserMsg: true, voice: true })

_sendToAI for voice
├─ streamAbortRef.current.abort()  ◄── re-aborts any in-flight stream
├─ pendingVoiceTurnId = pendingVoiceTurnIdRef.current  (set by impulse `voice_chat_message`)
├─ streamTurnId = pendingVoiceTurnId || new
├─ streamEvents = [...pendingVoiceEventsRef.current]   (impulse already in there)
│
fetch /api/chat/send/stream {voice:true}
│
backend chat.py: voice_mode = data.voice or pipeline.is_connected(user_id) = True
│   pipeline.pop_utterances(user_id)  → fed back as prior_utterances
│
chat_service.send_message_stream(voice=True, voice_pipeline=pipeline)
├─ persist user ChatMessage
├─ persist each utterance from prior_utterances as assistant filler rows
├─ _utterance_completes_voice_turn: tiny-turn fast path — if last filler already
│   covered "hi"/"thanks" etc, skip the model entirely and yield done.
├─ run_tool_loop(...)
│   on_text(chunk):
│     streamed_text_parts.append(chunk)
│     _dispatch_voice_stream(): normalize markup, locate complete spoken-sentence prefixes,
│       voice_pipeline.begin_chat_tts_stream(user_id, message_id, push_display=False)
│       voice_pipeline.queue_chat_tts_fragment(<spoken text>)
│       event_queue.put(("speech", display_fragment))   ◄ display via SSE, NOT voice_chat_message
│     non-spoken-prefix → event_queue.put(("text", …))  for between-spoken markdown
│   on_tool_start/_on_tool_end notify orchestrator + event_queue
│
├─ drain queue, await loop_task
├─ persist assistant+tool rows per round
├─ _dispatch_voice_stream(force=True)  flushes any remainder, drains queue again
├─ voice_pipeline.finish_chat_tts_stream()  waits sentence queue, emits tts_session_end
├─ split_spoken_visible(raw_text) → persist final assistant row (spoken_content set)
├─ if !voice_display_streamed: yield {"type":"text", text=final_text} as a fallback
└─ yield done

frontend voice WS audio path (parallel):
/ws/voice/audio → _on_stream_event chunks fed to ffmpeg opus encoder
                → opus bytes binary-sent → engineRef.current.appendChunk(streamId, …)
                → MediaSource decodes → audio plays
tts_stream_start, tts_stream_end, tts_session_end are control JSON on /ws/voice/audio

frontend voice WS control path:
/ws/voice → voice_transcript (draft/final), voice_chat_message (impulse/interlude/interject/prelude descriptions),
            voice_error
voice_chat_message → useVoiceStream.queueVoiceMessage → callbacksRef.onChatMessage
                  → useChat.addVoiceMessage(content, msgId, merge)
                    binds event into pendingVoiceEventsRef so the next SSE turn can render it
```

---

## B. Confirmed bugs

### B1. `handle_interrupt` does not clear streaming session state — stuck `_streaming_response_open` and leaked semaphore

`backend/services/voice/orchestrator_service.py:839-863` cancels sentence tasks and aborts Orpheus, but never touches:

- `self._streaming_response_open` (set True in `begin_chat_tts_stream:563`)
- `self._streaming_sem` (acquired at `:550`, released only by `finish_chat_tts_stream:640`)
- `self._tts_stream_id`
- `self._prelude_played`

Consequence: any interrupt during an in-flight chat-TTS stream leaves the orchestrator in a half-open state. The next call to `begin_chat_tts_stream` hits the guard at `:542-543` (`if self._streaming_response_open: return True`) and short-circuits — it does **not** acquire the sem, does **not** mint a new `_tts_stream_id`, does **not** emit a `start` event, and does **not** play the prelude. Subsequently `finish_chat_tts_stream` (called from `chat_service:795`) releases the sem that the next turn never acquired (release without acquire on `asyncio.Semaphore(1)` raises the value above 1 silently, so the next concurrency guard becomes loose).

This is the most plausible cause of the second-turn symptoms (no clean `start` event, encoder must restart implicitly via the first `chunk`, prelude skipped, `_voice_chat_msg_id` not refreshed).

### B2. Interrupt reaction never plays anymore — `_last_tts_text` not populated by the streaming path

The streaming flow `begin_chat_tts_stream → queue_chat_tts_fragment → finish_chat_tts_stream` never writes `self._last_tts_text[user_id]`. Only the legacy fallback `send_chat_tts:982` does. Now that nearly every voice response goes through the streaming path, `handle_interrupt:858` reads `_last_tts_text.pop(user_id, None) → None → no interrupt reaction generated`. Matches the user's symptom "interrupt audio/reaction has not been heard for a while."

### B3. Push-to-talk fires `voice_interrupt` unconditionally — but interrupt reaction guard depends on `was_active`

`useVoiceStream.startRecording:280-282` sends `voice_interrupt` on every press, even when no TTS is playing. Backend `handle_interrupt:857` is gated by `if was_active:` (which depends on `self._active`). When the first turn ever, `_active=False` → reaction skipped (correct). Combined with B2 this looks intentional — but the `voice_interrupt` always also calls `audio["cleanup"]()` in `routers/voice.py:355`, which calls `end_turn()` and closes the ffmpeg opus encoder even when nothing is playing. That's a needless encoder thrash, but more importantly: if the encoder was mid-flush from the previous turn's `tts_session_end`, this second close is a no-op (encoder already None) — so this one is benign. The B1 + B2 pair, not this, is the real story.

### B4. Voice display fallback fires only if model used `<spoken>` tags during streaming

`chat_service._dispatch_voice_stream:593-628`:
- Spoken branch requires `_SPOKEN_OPEN_RE.search(raw_so_far)` (unless `force=True`).
- Unspoken branch calls `extract_unspoken_text(raw_so_far)` which (`text_utils.py:30-35`) **returns "" if no `<spoken>` tag exists anywhere in `raw`**.

So during a model response that emits raw `&0.3& text` with no `<spoken>` wrapper, the incremental dispatcher emits nothing — no TTS queued, no SSE "speech"/"text" events. The final `force=True` pass at `chat_service:779` does pick this case up via `split_spoken_visible` returning `(raw, visible)` when no tags are present, and the line at `:810-811` (`if not voice_display_streamed: yield text final_text`) emits a single text event. **But the streaming UX is lost**: the user hears one big blob of TTS at the end (because TTS only starts when the force-dispatch first fires `begin_chat_tts_stream`), not interleaved with the chat.

This matches "Gemini sometimes emits voice output with `<spoken>...</spoken>`, sometimes raw `&0.3& text` without wrapper. Both must display and speak consistently."

### B5. Voice display fragment dedupe is naive

`useChat.addVoiceMessage:502` checks `prev.slice(-6).some((m) => m.id !== turnId && m.role === 'assistant' && messageDisplayText(m) === incoming)`. After the first turn, the previous assistant turn's `messageDisplayText` may equal a short impulse description on the next turn ("got it", "one sec"), causing the impulse on turn 2 to be silently dropped. Acceptable for one-shot repeats, but it also drops legitimate fillers.

### B6. `frontend/src/hooks/useChat.js:175` `streamAbortRef.current?.abort()` is called at the start of `_sendToAI` — but stream events queued by the previous turn into `pendingVoiceEventsRef` are NOT reconciled on abort

If push-to-talk aborts the in-flight SSE before `done` arrives (the `if (controller.signal.aborted) return` at `:358` and `:434`), `pendingVoiceTurnIdRef` and `pendingVoiceEventsRef` from the **previous** turn never get cleared (only the `done` block at `:428-430` clears them). Next turn's impulse `voice_chat_message` then binds to the previous turn's `turnId`, and the next SSE turn opens with `streamEvents = [...pendingVoiceEventsRef.current]` containing the old turn's text/speech segments. The new turn's content gets appended into the old visual bubble.

Combined with the in-place `setMessages[idx] = {...}` in `syncStreamTurn:274-281`, the old message is mutated with the new content — the new turn is visible but visually attached to the previous one. Plausible contributor to "looks like the previous response continued".

### B7. Voice text repair is duplicated across at least five sites with subtly different semantics

| Site | What it does |
|------|--------------|
| `services/voice/text_utils.normalize_voice_markup` | spaced proximity → tight; `</spoken><spoken>` → blank line; collapse adjacent open/close pairs; strip trailing proximity inside `<spoken>`. **Inputs raw model text.** |
| `services/voice/text_utils.strip_voice_tags` | calls normalize, drops spoken tags, drops ~para~, drops `&prox&`, collapses ws. **Display path.** |
| `services/voice/text_utils.extract_spoken_stream_text` | normalize, return joined `<spoken>…</spoken>` segments; **falls back to raw whole text if no segments**. |
| `services/voice/text_utils.extract_unspoken_text` | normalize, but **returns "" if no `<spoken>` tag exists at all** — asymmetric with `extract_spoken_stream_text`. |
| `services/voice/orchestrator_service.VoicePipeline._split_response` | own `_PARA_RE`, `_PROX_RE`, `_PROX_VAL` — calls normalize and then re-parses. |
| `services/voice/tts_normalizer.normalize_for_tts` | calls `strip_voice_tags` then runs ~90 substitution rules. Used only from `send_chat_tts` and the no-vector fallback in `chat_service:804-808`. |
| `services/voice/orchestrator_service._strip_stray_tags:197-210` | yet another regex layer that strips any `~$%@&` leftovers — defensive but means `_split_response` does not fully trust upstream cleaning. |
| `chat_service._clean_voice_display_text:434-439` | normalize → render paralanguage emojis → strip voice tags → collapse spaces. Used in the streaming display path. |
| `chat_service._complete_voice_display_prefix:418-432` | locates the last unterminated `&`/`~`/`<` and truncates display to before it. Stream-only. |

So a single voice fragment can be normalized 3–5 times along the same stream, and the asymmetry between `extract_spoken_stream_text` (fallback) and `extract_unspoken_text` (no-fallback) directly drives B4.

### B8. Proximity-tag repair regex pattern is now inconsistent across two regexes that look identical

The uncommitted diff updated `_PROX_RE` to `r'&\s*\d+\s*(?:\.\s*\d+)?\s*&'` and `_PROX_VAL` to `r'&\s*(\d+(?:\s*\.\s*\d+)?)\s*&'`. `_PROX_VAL.match(part).group(1)` returns the number block which can still contain whitespace ("0 . 2"); the diff handles it with `re.sub(r'\s+', '', ...).group(1)` before `float()`. Good. But the equivalent regex `_SPACED_PROXIMITY_RE` in `text_utils.py:7` is `r'&\s*(\d+)\s*(?:\.\s*(\d+))?\s*&'` — it splits int and frac as separate groups, then reconstructs `f"&{m.group(1)}{'.' + m.group(2) if m.group(2) else ''}&"`. So `& 0 . 2 &` becomes `&0.2&` in `normalize_voice_markup` BUT only if the whole "0 . 2" actually matches `\d+\s*\.\s*\d+`. If the model writes `&0. 2 &` the int-frac split fires correctly. The two regexes diverge in what they accept — there's no single canonical proximity repair. Risk: a corner case where one site accepts and the next site doesn't.

### B9. SSE generator may not run `finish_chat_tts_stream` when the client aborts

When `streamAbortRef.current.abort()` (called from `startPushToTalk:259`) closes the SSE connection mid-turn, FastAPI cancels the generator. The `await loop_task` is then inside a finally-less try, so it never reaches the `voice_pipeline and spoken_stream_started: finish_chat_tts_stream()` calls at `:731` (the exception handler) and `:795`. Combined with B1 — orchestrator state stays open, sem stays held — every cancel-then-restart leaves the orchestrator slightly more broken. This is the abort path of the same root state-machine bug.

### B10. `_voice_chat_msg_id` is reset by `handle_voice_start`, but message_ids for filler pushes are random `uuid.uuid4().hex` (orchestrator `:742`)

The `_push_message` path uses `self._voice_chat_msg_id` only when `append=True` (TTS streamed sentences). For `merge=False` (impulses/interludes/interjects) it always generates a fresh id. So `_voice_chat_msg_id` is effectively only the streaming-TTS id. That ID is currently set on `begin_chat_tts_stream:566` with `message_id or self._voice_chat_msg_id or uuid.uuid4()` — but chat_service passes a fresh `assistant_message_id` per turn, so it's fine. **However**, when B1 short-circuits begin_chat_tts_stream, the previous turn's `_voice_chat_msg_id` is reused for the streamed TTS pushes of turn 2 — which is fine because chat_service has `push_display=False`, so it doesn't actually push. Not a current bug, just a footgun.

### B11. `chat_service._chat_route_from_context` requires `cache_hit is True` to use route-from-context model

`chat_service:263-282` will fall back to `GEMINI_MODEL_CHAT` and `extended_thinking=True` whenever `context_intelligence.cache_hit` is not exactly `True`. Live-brain results never get to influence the model selection. Probably intentional (only route-from-cache), but worth flagging if you wanted live route selection to flow into the model choice.

### B12. `display_visual` timestamp-based dedupe key cannot dedupe two LLM-emitted calls

`processing_hub.hub.emit` fans out to all WS connections for the user. `ProcessingContext.visualKey` JSON-stringifies `{type,title,timestamp,series,annotations,columns,rows,content}`. Backend `_display_visual:99` sets `visual["timestamp"] = time.time()`. So:
- One backend call to two WSes → identical timestamp → dedupe works.
- Two backend calls to one WS → distinct timestamps → not deduped.

So **the dedupe is only protecting against fan-out to multiple connections, not against the LLM calling the tool twice**. The "duplicate charts" report is most likely the LLM calling `display_visual` twice (e.g., in two tool-loop rounds). That's not a frontend bug; the tool description should explicitly tell the LLM not to re-emit.

### B13. Multiple processing WebSocket connections can persist briefly

`ConnectionManager.register` (`processing_hub.py:21-23`) appends without de-duping by user. The frontend `ProcessingContext.connect:557-718` checks for `[CONNECTING, OPEN]` and skips reconnecting if active, but it does not close-and-reregister when reconnecting from a different cause (token refresh, etc.). On the server side, `disconnect` removes only the specific WS that raised. A half-dead WS that hasn't yet thrown will stay registered, and visuals will fan out to it. Failed sends mark the WS dead, but only at next emit. Not catastrophic but explains why duplicates can leak across reconnect windows in single-tab usage.

### B14. Voice WS audio router has a stale-prelude / single-encoder-per-session race

`routers/voice.py:_make_handlers` (per audio WS, lines 160–278) intentionally keeps one encoder per "turn" and treats per-source `start`/`end` from the orchestrator as no-ops once an encoder exists (`start_turn` skips if `encoder is not None`, `end` is `pass`). The encoder is closed by `tts_session_end` (from `_emit_session_end`) **or** `voice_interrupt` (cleanup). If B1 leaves the orchestrator stuck, the encoder may stay open across what the user perceives as turn boundaries; turn 2's chunks then ride the same opus stream and frontend `currentTtsStreamIdRef.current` is only updated when a new `tts_stream_start` JSON arrives, which is sent inside `start_turn` and only the first time. The frontend assumes one stream-id per "turn", but the backend can deliver many sentences over a single sid if the encoder never closed.

---

## C. Risky complexity (not a bug right now, but the surface area is too big)

- **C1.** `VoicePipeline` carries 30+ instance variables tracking session, audio busy, suppress flags, turn ids, message ids, utterance lists, transcript timings, plus four task sets. Many overlapping concerns. The `_previous_suppress_tts_display` save/restore (lines 568, 583, 639, 993) is a pop-the-stack pattern that only works for non-nested calls.
- **C2.** Two entry points for sending TTS into the pipeline — `send_chat_tts` (full-text fallback) and `begin/queue/finish_chat_tts_stream` (streaming). They have different invariants (the streaming one fires the prelude inside `begin`, the full-text one fires it inside `_process_response_impl`). `send_chat_tts` is the only one writing `_last_tts_text`, which is why interrupt reaction died (B2).
- **C3.** `_chat_event_stream` (`routers/chat.py:40-101`) duplicates the SSE drain loop in three places (the `while not loop_task.done()` loop in `chat_service`, the drain at 711, and the drain at 780). All three switch on the same event-type strings. Adding a new event-type means editing three sites.
- **C4.** `useChat.appendTextEvent / appendSpeechEvent / appendThinkingEvent` (`useChat.js:285-325`) each have their own "merge with last if same type" rule, but the merge concatenation rules differ (`speech` adds a space, `text` and `thinking` don't, `speech` calls `.trim()`). Why does speech merge with a space and text not? Probably accidental — the join behavior should be uniform or per-type-deliberate.
- **C5.** `_split_response` re-implements sentence splitting/proximity parsing in the orchestrator instead of using `text_utils`. Result: the model output is normalized in `_dispatch_voice_stream` (chat_service), then again in `queue_chat_tts_fragment → _split_response → normalize_voice_markup`, then `_strip_stray_tags` runs another defensive layer.
- **C6.** `_streaming_sem` and `_streaming_response_open` together represent the same "is the chat-TTS streaming open" state. Either is sufficient. Two variables for one truth invites the kind of half-open state in B1.
- **C7.** `pendingVoiceTurnIdRef` is shared mutable state across `addVoiceMessage` and `_sendToAI`. Lifecycle is fragile: set on first impulse, cleared on `done`, never cleared on abort. Reconcile by tying it to `streamAbortRef.current` lifecycle.

---

## D. Possible cleanup

- **D1.** Define one `clean_for_display(text, *, render_emojis: bool=False)` and one `clean_for_tts(text)` in `text_utils`. Every site that today calls `normalize → strip → emoji → collapse_ws` should call the single helper.
- **D2.** Drop `extract_unspoken_text`'s "no spoken tag → empty" branch (text_utils.py:30-35). Make it symmetric with `extract_spoken_stream_text`: return whatever is outside `<spoken>` blocks, even if there are no blocks (i.e., return empty when the text is entirely a single block, return the text otherwise).
- **D3.** Replace `_streaming_response_open` + `_streaming_sem` with a single `current_chat_tts_session: ChatTTSSession | None`. `handle_interrupt` would `if session: session.cancel(); session = None`. `begin_chat_tts_stream` becomes `assert session is None; session = ChatTTSSession(...)`.
- **D4.** Have the streaming TTS path write `_last_tts_text[user_id]` whenever a sentence is queued (or simpler: keep a running buffer of cleaned spoken text on the session, and on interrupt, take its first sentence). Cures B2 directly.
- **D5.** Remove the `voice_chat_message` channel for TTS-sentence display entirely. Voice display is already coming via SSE `speech` events; the merge=True path in `_push_message` is dead now that streaming is the default (`push_display=False` from chat_service). The only `voice_chat_message` traffic that matters is the merge=False filler descriptions (impulse/interlude/interject) for the pre-SSE-bind window.
- **D6.** Frontend: clear `pendingVoiceTurnIdRef` / `pendingVoiceEventsRef` in `cancelStream` and in the abort path of `_sendToAI`. They are owned by an in-flight voice turn; if that turn is cancelled, the bindings are stale.
- **D7.** Tighten `addVoiceMessage` dedupe to compare against assistant messages **within an active turn window** only (e.g., recent N seconds, not last 6 entries).
- **D8.** Add explicit `display_visual` idempotency: store last `(type,title)` hash for the conversation; on second emit with same hash within X seconds, return `{pushed:false, reason:"duplicate"}` to the LLM so it learns to skip the repeat. Don't dedupe on timestamp.
- **D9.** Document the invariant: "the SSE stream is the only source of text/speech/thinking events on the chat side; `voice_chat_message` only carries filler descriptions for impulse/interlude/interject/prelude/interrupt-reaction".

---

## E. Smallest safe fixes, priority order

1. **B1 + B9 fix (orchestrator state)** — in `handle_interrupt`, after the existing cleanup, also do:
   ```python
   if self._streaming_response_open:
       self._streaming_response_open = False
       self._tts_stream_id = None
       self._suppress_tts_display = self._previous_suppress_tts_display
       try:
           self._streaming_sem.release()
       except ValueError:
           pass
       await self._emit_session_end()
   ```
   And in the chat_service exception handler, ensure `finish_chat_tts_stream` is called inside a `finally` so client-cancellation always closes the orchestrator session.

2. **B2 fix (interrupt reaction)** — in `queue_chat_tts_fragment`, after splitting entries, update `self._last_tts_text[self._active_user_id] = clean` whenever `clean` is non-empty. One-line addition.

3. **B6 fix (frontend abort leak)** — in `useChat.cancelStream`, also reset:
   ```js
   pendingVoiceTurnIdRef.current = null
   pendingVoiceEventsRef.current = []
   ```

4. **B4 + D2 fix (voice display without `<spoken>` tags)** — remove the `if not _SPOKEN_TAG_RE.search(...): return ""` line in `extract_unspoken_text`. That alone makes the no-tag case emit text events incrementally instead of one blob at the end. Then in `_dispatch_voice_stream`, treat the no-tag case as "all spoken": if `_SPOKEN_OPEN_RE` does not match but the model has emitted proximity/paralanguage tags or the user requested voice mode, route the entire prefix through the spoken branch with a synthesized open tag. Or: in chat_service, on first chunk of a voice turn, if no `<spoken>` has been seen and there's text accumulated, treat the rest as one implicit spoken block.

5. **B12 fix (display_visual duplicates)** — tighten the tool description to say "do not call display_visual twice with the same title and chart series", and on the backend keep a short-lived `(user_id, type, title)` set scoped to the current chat turn; reject duplicates with `{pushed:false}`.

6. **B5 fix (impulse dropped on echo)** — scope the dedupe in `addVoiceMessage` to "same content within the last 10 seconds AND not the current turn" rather than "any of last 6 messages".

7. **B14 cleanup** — once B1 is fixed, the encoder lifetime self-corrects; no separate change needed.

8. **B13** — make `ConnectionManager.register` close any existing WS for that user before appending (or keep a `dict[str, WebSocket]` instead of a list, since the frontend only opens one processing WS per tab).

---

## F. What I did not propose

No broad refactor of the prompt/tag system, the SSE protocol, or the voice pipeline class. The streaming ethos (event-ordered, no final repack) is intact in the current code path; the bugs above are local state-machine and asymmetry bugs, not architectural ones. The two-WS split, the SSE shape, the orchestrator gate chain, and the frontend stream-turn rendering all look correct in principle.

The biggest single source of pain is B1+B2: interrupt has been silently leaving the orchestrator half-open, and the streaming path stopped feeding the interrupt-reaction lookup. Fixing those two restores most of the lost behavior. B4 is the second-largest, and it explains the "no chat visuals" reports whenever the model forgets `<spoken>` tags.
