# Voice System Reference — Lifespan.live

Last updated: 2026-05-19 - dual voice WebSockets, incremental Gemini-to-TTS dispatch, session-level audio encoder.

## Domain Glossary

Every audio event belongs to exactly one domain. Priority is either HIGH (jumps the queue, blocks LOWs) or LOW (parks when TTS is coming, drains after).

| Domain | Priority | Triggers | Plays | Cache miss | Function |
|--------|----------|----------|-------|------------|----------|
| **tts** | HIGH | AI response arrives | Cached FLAC or live Orpheus | Generate live at HIGH | `_handle_sentence` |
| **interject** | LOW | VAD detects speech during mic hold | Cached FLAC (mm-hmm, yeah) | Nothing plays, gated bg-gen for next time | `_on_vad_chunk` -> `_play_low_prio` |
| **impulse** | LOW | Mic release, fast transcript ready | Cached FLAC (got it, one sec) | Nothing plays, gated bg-gen for next time | `handle_voice_end` -> `_play_low_prio` |
| **interrupt** | LOW | User presses mic while TTS is playing | Cached FLAC (oh-sorry) | Nothing plays, gated bg-gen for next time | `_send_interrupt_reaction` -> `_play_low_prio` |
| **prelude** | LOW | Mic release (covers STT gap) | Cached FLAC (breath, hmm) | Nothing plays, gated bg-gen for next time | `_play_cached('prelude')` |
| **breath** | LOW | Between TTS sentences in gate chain | Cached FLAC (short breath) | Nothing plays, gated bg-gen for next time | `_play_cached('breath')` |
| **interlude** | LOW | Timer: system idle, no streaming, queue empty | Cached FLAC + paralanguage tags | Nothing plays, gated bg-gen for next time | `_interlude_monitor` -> `_play_low_prio` |
| **paralanguage** | LOW | Paralanguage tags in TTS text (~chuckles~, ~sighs~) | Cached FLAC with emoji | Nothing plays, gated bg-gen for next time | `_play_cached('paralanguage')` -> `_cache_paralanguage` |

Key rule: **Only TTS is HIGH. Everything else is LOW.** LOWs park behind the priority gate from mic release until TTS finishes.

## Two-Tier Architecture

Every audio source falls into exactly one of two lanes:

### TTS — the VIP lane (high priority)

The main AI response. Text → split into sentences → each sentence played in order via gate chain.

```
Sentence text
  ├─ vector cache lookup (threshold: TTS_SIMILARITY_THRESHOLD = 0.75)
  ├─ HIT  → play cached FLAC
  └─ MISS → generate live TTS at priority="high"
```

- Acquires `_streaming_sem` (only one response at a time)
- LOWs already parked from mic release
- On finish: `allow_low_priority()` releases parked LOWs
- Logged as `[GENERATE] [HIGH]` in TTS logs

### Everything else — the backburner (low priority)

Interjections, impulses, interrupt reactions, paralanguage sounds, breaths, preludes, interludes. All in `VOICE_BEST_MATCH_DOMAINS`.

```
Query text
  ├─ vector cache lookup (threshold: 0.0, force_best=True)  ← always gets best match
  ├─ HIT,  sim ≥ 0.60 → play cached FLAC
  ├─ HIT,  sim < 0.60 → play cached FLAC AND background-gen a better one
  ├─ HIT,  SILENCE   → skip, background-gen if sim < 0.60
  ├─ HIT,  on cooldown (PlaybackGate) → skip
  └─ MISS → nothing plays, background-gen for next time
```

**The threshold never gates playback.** A 0.1 match still plays. The 0.60 threshold (`TTS_CACHE_SIMILARITY_THRESHOLD`) only decides whether to queue a background regeneration for next time.

Logged as `[GENERATE] [LOW]` in TTS logs.

### Priority gate lifecycle

```python
# TTSService (tts_service.py)
_PRIO_HIGH = 0   # TTS sentences — skips gate
_PRIO_LOW  = 10  # Everything else — parks when gate cleared

block_low_priority()   # clears the gate → LOW parks
allow_low_priority()   # sets the gate → LOW proceeds

# In _dispatch():
if prio >= _PRIO_LOW and not gate.is_set():
    await gate.wait()  # park until TTS is done
```

Gate timeline:
```
Mic hold        → gate OPEN     (interject bg-gens may start, they're small)
Mic release     → gate BLOCKED  (handle_voice_end calls block_low_priority)
TTS session     → gate BLOCKED  (HIGH skips, LOW parks)
TTS done        → gate OPEN     (allow_low_priority, parked LOWs drain)
```

### Background generation (`_gen_low_prio_background` / `_cache_paralanguage`)

Cache misses trigger `asyncio.create_task()` - fire-and-forget, parked by the low-priority gate while voice is hot:
1. Background task waits for `wait_for_low_priority()` if the gate is blocked.
2. Brain generates the text (Gemini, cached prompts).
3. TTS generates the audio at `priority="low"`.
4. Saved to FLAC + vector DB for next time.

SILENCE results also cached (via `generate_silence()`) so repeated misses don't hammer the LLM.

Paralanguage tags use a separate path: `_cache_paralanguage` → `brain.generate_paralanguage_prompt(para_tag)` → returns `EMOJI:😊 PROMPT:hhhhaaa...` format → `tts.generate(prompt, "paralanguage", ...)`.

### Paralanguage tag fallback

When the paralanguage cache is empty, `get_random_paralanguage_tags()` falls back to hardcoded examples so the AI prompt always has paralanguage tag references to work from:
```
laughs, sighs, chuckles, groans, scoffs, clears throat, whispers, gasps, yawns, snickers
```

## Full Turn Sequence

```
User holds mic
  │
  ├─ PCM fed to TranscriptionService via feed_raw_audio()
  │   └─ Silero VAD detects speech segments → _chunk_handler fires
  │       └─ _on_vad_chunk() → fast Whisper transcribes chunk
  │           ├─ text accumulated in _realtime_text_parts
  │           └─ _send_interject() → cache lookup → play or silent
  │               └─ cooldown: VOICE_INTERJECTION_COOLDOWN (2s)
  │
  └─ Mic release → handle_voice_end()
       ├─ Cancel pending interject TTS tasks
       ├─ set_chunk_handler(None)
       ├─ block_low_priority()   ← gate blocks, all LOWs park from here
       ├─ prelude plays (covers fast whisper gap)
       ├─ _realtime_text_parts stitched together → fast_text
       │   └─ _send_impulse() → cache lookup → play impulse
       │       (covers accurate whisper + Gemini + TTS gap)
       ├─ Accurate STT → full transcript
       └─ Chat AI → Gemini stream
            ├─ chat_service extracts complete <spoken> sentence prefixes as chunks arrive
            ├─ begin_chat_tts_stream() opens one TTS audio session
            ├─ queue_chat_tts_fragment() feeds each spoken sentence into the gate chain immediately
            │   ├─ each sentence: vector cache → cached FLAC or HIGH Orpheus generation
            │   ├─ paralanguage tags → cached sound or gated background regeneration
            │   ├─ breath between consecutive TTS sentences (cached)
            │   └─ gate.set() → next sentence
            ├─ finish_chat_tts_stream() closes the session after queued sentences finish
            └─ allow_low_priority() → parked LOWs drain

User interrupts (mic press while TTS is playing)
  └─ Only fires if _active=True (TTS is actually playing — does nothing otherwise)
       ├─ cancel in-flight TTS tasks
       ├─ cancel_active_sentences()
       ├─ abort Orpheus
       ├─ _active = False, allow_low_priority()
       └─ _send_interrupt_reaction() → cache lookup → play interrupt sound
```

## Config Reference

| Setting | Value | Used for |
|---------|-------|----------|
| `TTS_SIMILARITY_THRESHOLD` | 0.75 | TTS cache match floor |
| `TTS_CACHE_SIMILARITY_THRESHOLD` | 0.60 | Non-TTS background regeneration trigger |
| `VOICE_INTERJECTION_COOLDOWN` | 2.0 | Seconds between interjections |
| `VOICE_INTERLUDE_MONITOR_INTERVAL` | 1.5 | Interlude poll interval |
| `VOICE_DOMAINS` | tts, impulse, paralanguage, interrupt, interject, prelude, breath, interlude | All vector domains |
| `VOICE_BEST_MATCH_DOMAINS` | impulse, interrupt, interject, paralanguage, prelude, breath, interlude | Everything except TTS — always picks best match |
| `VOICE_DOMAIN_MAX_TOKENS` | interject=100, impulse=150, interrupt=100, paralanguage=150, prelude=150, breath=100, interlude=200 | Per-domain output token budgets |
| `VOICE_GENERATE_PARA_FOR_CACHE` | True | Background-gen paralanguage sounds on miss |
| `VOICE_PLAY_RANDOM_IDLE_SOUND` | True | Interlude monitor enabled |
| `VOICE_VAD_SPEECH_THRESHOLD` | 0.4 | Silero VAD speech probability floor |
| `VOICE_MIN_FRAME_RMS` | 0.003 | Minimum frame energy |
| `VOICE_MIN_CHUNK_RMS` | 0.005 | Minimum chunk energy |
| `VOICE_MIN_SPEECH_DURATION_MS` | 150 | Minimum speech segment (ms) |
| `VOICE_MIN_BUFFER_DURATION_MS` | 250 | Minimum silence before cutting (ms) |
| `VOICE_MAX_BUFFER_DURATION_MS` | 5000 | Maximum buffer before forcing cut (ms) |
| `TTS_SAMPLE_RATE` | 24000 | Orpheus native rate, entire pipeline runs at this |
| `VOICE_EMBED_MODEL` | `all-MiniLM-L6-v2` | Shared embed model — loaded once, used by VectorService + InitialResearchService |
| `AUTOCOMPLETE_MAX_TOKENS` | 2048 | Autocomplete LLM output budget |

## Gate Chain (TTS sentence ordering)

```
Gemini stream yields complete spoken sentence prefixes
    │
    ├─ begin_chat_tts_stream() opens one response audio session
    │
    ├─ Sentence 1 → queued as soon as available
    │   ├─ paralanguage tags → query complete → if miss, _cache_paralanguage fires as low-priority bg task
    │   ├─ breath (if previous event was TTS)
    │   └─ TTS/cache → play → gate.set() → unblocks Sentence 2
    │
    ├─ Sentence 2 → queued when its Gemini chunk completes
    │   └─ ... → gate.set()
    │
    └─ finish_chat_tts_stream() waits for final gate
        └─ _active = False → allow_low_priority()
```

## Streaming Pipeline

Voice uses two WebSockets:
- `/ws/voice` carries mic audio, control JSON, transcripts, and assistant text updates.
- `/ws/voice/audio` carries outbound TTS/audio JSON plus binary Opus/WebM chunks.

All outbound audio sources converge at `_on_stream_event` and then flow through `/ws/voice/audio`. 24kHz native end-to-end:

```
Any audio source
  │
  ▼
_on_stream_event(event)          ← routers/voice.py
  │
  ├─ start  → create encoder if no session is open
  ├─ chunk  → spatial_proc.process(pcm) → _mix_room_tone() → enc.feed(pcm)
  ├─ end    → per-source no-op inside an open session
  └─ tts_session_end / interrupt / disconnect → enc.finish() drains remaining Opus
```

Main responses keep one FFmpeg encoder open for the whole voice audio session. Cached fillers, breaths, paralanguage, cached TTS, and live Orpheus output all share the same session when they belong to the same response.

Spatial DSP: `StreamingSpatialProcessor` is the master insert. One `set_target_mix(proximity, next_mix=...)` call per sentence. Spline engine cosine-interpolates between proximity values across sentence boundaries. Perlin noise adds organic micro-variation.

## File Map

```
backend/services/voice/
  orchestrator_service.py   — VoicePipeline: VAD callback, incremental TTS session, sentence splitting, gate chain, cache dispatch
                               Key functions:
                                 begin_chat_tts_stream  — open one response audio session
                                 queue_chat_tts_fragment — enqueue streamed Gemini spoken sentences
                                 finish_chat_tts_stream — wait final gate, close audio session
                                 _handle_sentence        — TTS sentence (HIGH), cache → play or generate
                                 _play_low_prio          — interject/impulse/interrupt/interlude cached playback
                                 _gen_low_prio_background — gated bg-gen for low-priority domains
                                 _play_cached            — prelude/breath/paralanguage/cache playback
                                 _cache_paralanguage     — bg-gen paralanguage sounds (LOW)
  tts_service.py            — TTSService + AudioJob: Orpheus HTTP client, priority gate [HIGH]/[LOW]
  brain_service.py          — BrainService: Gemini prompt generation (interject, impulse, interrupt, paralanguage, prelude, breath, interlude) — all token limits from config
  transcription_service.py  — Silero VAD + Whisper STT dispatch, feed_raw_audio, set_chunk_handler
  whisper_service.py        — faster-whisper (distil-small.en + large-v3-turbo)
  vector_service.py         — Shared SentenceTransformer embed model (loaded once in main.py) + Annoy index, paralanguage tag fallback
  spatial_audio_service.py  — StreamingSpatialProcessor: compressor, EQ, reverb, pan, limiter, spline engine
  room_tone_service.py      — Ambiance loop player
  tts_normalizer.py         — Text normalisation for TTS
  playback_gate.py          — PlaybackGate: per-file cooldown to prevent repetition

backend/orpheus/
  tts_server_orpheus.py     — Flask HTTP server: /tts (PCM), /health, /abort. 2x OrpheusCpp CUDA engines
  tts_server_bootstrap.py   — Process lifecycle: start, wait_ready, stop
  llama_patches.py          — llama.cpp monkey-patches

frontend/src/
  voice/audioEngine.js           — VoiceAudioEngine: MediaSource queue, sequential playback, FFT
  voice/audioInteractionManager.js — AudioContext unlock on user gesture
  voice/safeStorage.js           — localStorage try/catch wrapper
  hooks/useVoiceStream.js        — dual WebSocket bridge: mic/control socket, audio socket, TTS receive, FFT levels
```

## Data Directories

```
data/voice/
  audio/
    ambiance/          ← looping background noise
    breath/            ← pre-generated breath sounds
    interject/         ← cached interject TTS
    interlude/         ← random interlude sounds
    interrupt/         ← cached interrupt TTS
    paralanguage/      ← cached paralanguage tag TTS (emoji + prompt)
    prelude/           ← random prelude sounds
    tts/               ← cached TTS (TTS_YYYYMMDDHHMMSS.flac)
  vector/
    {domain}_embeddings.db         ← SQLite: filename, title, description, embedding, emoji (paralanguage only)
    {domain}_embeddings_index.ann  ← Annoy index (384-dim, angular)
```

## Reference Codebases

| Project | Path | Purpose |
|---------|------|---------|
| **AMANDA** | `E:\Amanda` | Original voice pipeline. Desktop app (sounddevice + pygame). The priority system, cache-only filler pattern, and VAD→chunk→interject pattern were ported from here. |
| **AI_RADIO** | `E:\AI_RADIO` | Web-based radio/DJ app. Frontend MediaSource streaming patterns ported from here. |

---

## Chat → Voice Streaming (added 2026-05-20)

The chat pipeline and the voice pipeline are stitched together in `chat_service.send_message_stream`. There is now **one** TTS pathway end-to-end. The legacy `send_chat_tts` / `process_response` fallback has been deleted.

### Streaming pipeline

```
Gemini stream chunk arrives
  │
  └─► chat_service._on_text(chunk)
        ├─ streamed_text_parts.append(chunk)
        └─ _dispatch_voice_stream():
              raw_so_far = normalize_voice_markup("".join(streamed_text_parts))
              ├─ if _SPOKEN_OPEN_RE matches → extract complete <spoken> sentence prefixes
              │    └─ voice_pipeline.begin_chat_tts_stream(user_id)   (once per turn)
              │    └─ voice_pipeline.queue_chat_tts_fragment(spoken_fragment)
              │    └─ event_queue.put(("speech", display_fragment))   ← SSE display
              └─ extract unspoken text outside <spoken> blocks
                   └─ event_queue.put(("text", display_fragment))     ← SSE display

force=True dispatch (after Gemini done):
  └─ same logic but extract_spoken_stream_text falls back to the entire raw text
     when there are no <spoken> tags. So responses without tags still stream.

After loop_task done:
  └─ voice_pipeline.finish_chat_tts_stream()  waits sentence queue, emits tts_session_end
```

### The two voice channels

Voice has **two** WebSockets and they carry different things. They do not overlap.

| Channel | Direction | Carries |
|---------|-----------|---------|
| `/ws/voice` (control) | bi-directional | `voice_start`, `voice_end`, `voice_interrupt` from client; `voice_transcript`, `voice_chat_message` (filler descriptions) from server |
| `/ws/voice/audio` (audio) | server → client | `tts_stream_start` / `tts_stream_end` / `tts_session_end` JSON, then raw Opus/WebM bytes |
| SSE `/chat/send/stream` | server → client | `text`, `speech`, `thinking`, `tool_start`, `tool_end`, `error`, `done` events |

**Critical:** the chat-side display (speech bubbles, text bubbles, thinking blocks, tool cards) is **always** delivered over SSE. The `voice_chat_message` JSON on `/ws/voice` is **only** for the filler descriptions (impulse, interlude, interject, prelude, interrupt-reaction). Frontend marks these with `voice_filler: true`, and `ChatMessages.StreamingEvents` renders them at the top of the turn bubble regardless of their arrival order.

### Frontend turn binding

```
voice_chat_message arrives via /ws/voice
  └─ useVoiceStream.queueVoiceMessage (no rAF — call synchronously to preserve order)
       └─ useChat.addVoiceMessage(content, msgId)
             ├─ generates/reuses pendingVoiceTurnIdRef.current
             ├─ appends { voice_filler: true } event to pendingVoiceEventsRef.current
             └─ writes message into messages array
SSE turn starts via _sendToAI
  ├─ streamTurnId = pendingVoiceTurnIdRef.current  (binds to the filler turn)
  ├─ streamEvents = [...pendingVoiceEventsRef.current]
  └─ appendEvent('speech'|'text'|'thinking', ...) appends as SSE events arrive
SSE done event
  └─ pendingVoiceTurnIdRef.current = null
     pendingVoiceEventsRef.current = []
```

### Text cleaning is in ONE file

All structural voice-text cleaning lives in `backend/services/voice/text_utils.py`. TTS pronunciation prep (mg → milligrams, etc.) lives in `backend/services/voice/tts_normalizer.py`. Nowhere else.

Public helpers in `text_utils.py`:

- `normalize_voice_markup(text)` — fix spaced proximity, collapse adjacent spoken tags
- `strip_voice_tags(text)` — drop everything (display-safe)
- `strip_stray_markup(text)` — defensive scrub before TTS (formerly orchestrator's private `_strip_stray_tags`)
- `extract_spoken_stream_text(text)` — pull `<spoken>` segments (falls back to raw if none)
- `extract_unspoken_text(text)` — pull non-`<spoken>` segments **(returns "" if no `<spoken>` tag exists — asymmetric on purpose, see audit below)**
- `split_spoken_visible(text)` — returns `(spoken, visible)` tuple
- `safe_display_prefix(text)` — truncate at unterminated `&`, `~`, `<` for safe incremental display
- `clean_for_display(text, vector_svc=None)` — normalize + render paralanguage emojis + strip + collapse whitespace
- `PROXIMITY_RE`, `PROXIMITY_VALUE_RE` — canonical proximity regexes

The orchestrator and `chat_service` do **not** define their own cleaning functions. They import from `text_utils`.

### Orchestrator state — one session at a time

`VoicePipeline._streaming_response_open` and `VoicePipeline._streaming_sem` together represent "is a chat TTS session currently active." These are touched in exactly four places:

| Function | What it does to the session |
|----------|---|
| `begin_chat_tts_stream(user_id)` | Acquires sem, sets flag True, mints `_tts_stream_id`, emits `start` event, plays prelude |
| `queue_chat_tts_fragment(text)` | Splits + enqueues sentences; writes `_last_tts_text[user_id]` so interrupt has fresh context |
| `finish_chat_tts_stream()` | Drains queue, emits `end`, releases sem, flag False (guarded by `if self._streaming_response_open:`) |
| `handle_interrupt(user_id)` | Cancels sentences, aborts Orpheus, flips flag False, releases sem, emits `tts_session_end` |
| `handle_disconnect(user_id)` | Same reset as interrupt but sync (no emit, the WS is gone anyway) |

The guard `if self._streaming_response_open:` in `finish` and `handle_interrupt` prevents double-release of the semaphore. **Do not remove that guard.**

---

## Audit Expectation for the Next AI

If you're auditing this system for stability/bugs/cleanliness:

### Hot files (read in this order)

1. `backend/services/chat_service.py` — `send_message_stream` is the conductor
2. `backend/services/voice/orchestrator_service.py` — TTS dispatch + filler playback
3. `backend/routers/voice.py` — WebSocket plumbing + ffmpeg encoder
4. `backend/services/voice/text_utils.py` — every voice-text helper
5. `frontend/src/hooks/useChat.js` — SSE consumer + turn binding
6. `frontend/src/hooks/useVoiceStream.js` — dual WS bridge
7. `frontend/src/components/ChatMessages.jsx` — render layer

### Invariants — do NOT break these

- **Streaming is the only TTS path.** There is no fallback. If `begin_chat_tts_stream` doesn't get called for a voice turn, the user hears nothing. The `force=True` pass in `_dispatch_voice_stream` at end of turn covers the no-`<spoken>`-tag case.
- **`_last_tts_text` is written by `queue_chat_tts_fragment` per sentence.** Interrupt reaction depends on this. If you change the dispatch path, keep this write.
- **`voice_chat_message` is only for fillers.** Never use it for the main response display. Main response goes via SSE.
- **`_streaming_response_open` guards the sem release.** Don't remove that check in `finish_chat_tts_stream` — it prevents double-release races with `handle_interrupt`.
- **`pendingVoiceTurnIdRef` and `pendingVoiceEventsRef` are cleared in `cancelStream`.** If you change cancel handling, keep this. Without it, the next turn's filler binds to the dead previous turn.
- **`voice_filler: true` events render at the top of the turn bubble** via `ChatMessages.StreamingEvents`. This is intentional — the audio plays before the response, so the display matches.

### Things deliberately not changed (don't reintroduce)

- **No per-message dedupe on `voice_chat_message` or `display_visual` events.** Backend `PlaybackGate` already prevents duplicate filler audio; the model is free to call `display_visual` as it pleases. Earlier audit added frontend dedupes — they were removed because they masked legitimate repeats.
- **No `send_chat_tts` legacy fallback** in `routers/chat.py`. The post-stream "if not already_spoken: send_chat_tts(text)" block was deleted along with `already_spoken` / `spoken_text` plumbing.
- **No `push_display=True` path** in orchestrator's `_handle_sentence`. With SSE handling the chat display, the orchestrator never pushes TTS sentence text into chat. `_push_message` only handles fillers (merge=False, fresh uuid every time).
- **No `requestAnimationFrame` wrapper around voice WS callbacks.** It deferred fillers to next frame while SSE applied immediately — caused observable ordering bugs.

### Known asymmetries / open items

- `extract_spoken_stream_text` falls back to raw when no `<spoken>` tags exist, but `extract_unspoken_text` returns "" in that case. This is intentional for the force-dispatch flow but tripped earlier audits. If you change one, understand why the other behaves differently.
- `_PARA_RE` in `text_utils` is `r'~[^~\n]+~'` (no newlines). The orchestrator's local `_PARA_RE` is `r'~[^~]+~'` (allows newlines). Unified consolidation was considered and skipped — the orchestrator wants permissive matching for `_split_response` so any stray newline-spanning tag still gets stripped, not played as audio.
- The `_dispatch_voice_stream` function does `normalize_voice_markup("".join(streamed_text_parts))` on every chunk. With long responses that's O(N²) total. Not measured as a problem yet, but flagged if you see TTS dispatch slow toward the end of long responses.

### History of bugs squashed (so you don't go hunting for them again)

- Second-turn voice would play audio but no visuals: `handle_interrupt` wasn't resetting `_streaming_response_open` / `_streaming_sem`. Fixed.
- Interrupt reaction stopped firing: `_last_tts_text` was only written by the legacy `send_chat_tts` path which streaming bypasses. Fixed by writing from `queue_chat_tts_fragment`.
- Fillers arriving after main response: combination of `requestAnimationFrame` deferral (now removed) and append-only event merging (now sorted at render time via `voice_filler` flag).
- Live brain routing was ignored unless cache hit: `_chat_route_from_context` fell back to default whenever `cache_hit !== True`. Fixed — now honors live brain too, defaults only when no brain ran.
- Multiple processing WS connections per user: `ConnectionManager` appended to a list. Changed to a dict, new connection closes old (code 4002).
