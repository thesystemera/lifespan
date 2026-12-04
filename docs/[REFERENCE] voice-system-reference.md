# Voice System Reference — Lifespan.live

Last updated: 2026-09-28 - per-user voice sessions, client-side TTS engine slots with priority ranks + per-job abort, TTS server shared-secret token and config-driven constants, Pascal (P6000, sm_61) support with int8 Whisper, stateful soft limiter, paralanguage emoji seed writes FLAC tags. Earlier: 2026-05-19 dual voice WebSockets, incremental Gemini-to-TTS dispatch, session-level audio encoder.

## What Changed (audit rounds 1 + 2, 2026-09)

| Area | Change |
|------|--------|
| TTS server | `backend/orpheus/tts_server_orpheus.py` runs PLAiR's single-model **BatchEngine**: one llama.cpp context with one KV sequence + sampler per stream (`TTS_NUM_WORKERS` streams), SNAC decoding on its own thread. Two streams share one `llama_decode` only while both KV caches are <= 512 cells, which keeps tokens bit-identical to solo decoding. |
| TTS server | `POST /abort/<job_id>` cancels one job (a running job stops within one token); `POST /abort` still cancels everything but the backend no longer calls it. Every `/tts` response carries `X-Job-Id`. |
| TTS server | Runaway takes are cut by a per-request **duration cap** (`TTS_DURATION_CAP*`: floor 5 s, 3 s + 1 s/word + 2 s/emotion tag) on top of `TTS_REQUEST_MAX_TOKENS`; generation stops at the end-of-speech token (`TTS_STOP_ON_END_OF_SPEECH`). All former module constants (temperature, top-k, queue depth, cap, flash-attn) are `core/config.py` fields. |
| TTS server | Shared-secret auth: when `TTS_SERVER_TOKEN` is set, every route except `/health` requires header `X-TTS-Token`; `tts_service` sends it. Empty token = open server + startup warning. Bind host `TTS_SERVER_HOST` (default `0.0.0.0` so Docker's `host.docker.internal` can reach it); the port is the port of `TTS_SERVER_URL` (server bind, bootstrap kill queries and health poll all derive it). |
| GPU | `TTS_CUDA_VISIBLE_DEVICES` (fallback `CUDA_VISIBLE_DEVICES`) with `CUDA_DEVICE_ORDER=PCI_BUS_ID` selects the TTS GPU in `llama_patches.py`, before onnxruntime/llama.cpp load. Whisper uses `WHISPER_COMPUTE_TYPE` (default `int8`, required on Pascal which has no fast fp16). Torch models (Silero VAD, SentenceTransformer fallback) use `core.gpu.torch_device()`, which falls back to CPU when the torch build ships no kernels for the GPU. No code hard-codes `cuda:N` or fp16. |
| Backend | `VoicePipeline` is a coordinator over **per-user `VoiceSession`s** (see below). Chat-side calls take `user_id`. |
| Backend | `TTSService` owns **engine slots** (a priority limiter sized `TTS_NUM_WORKERS`): live sentences rank ahead of background cache generation, a user's turn starts with `TTS_TURN_PARALLEL_START` (1) concurrent sentence and widens once its first sentence is audible, background generations park while any user is live and running ones are aborted via `/abort/<job_id>`. |
| Backend | `StreamingSpatialProcessor` ends in a stateful block soft limiter (`VOICE_SPATIAL_LIMITER`: ceiling + release) instead of per-chunk renormalisation (which pumped the gain). |
| Protocol | `voice_start` carries `format` (`webm` or `mp4`, from the browser's MediaRecorder) and the router picks the ffmpeg demuxer from it. The control socket answers `{"type":"ping"}` with `{"type":"pong"}`. Outbound stream events carry `channels` so the per-connection Opus encoder matches the session's DSP output. |
| Frontend | `useVoiceStream` exposes `playbackSupported` (MediaSource WebM/Opus); `ChatWidget` shows a notice when voice is on but streamed playback is impossible. |
| Tools | `scripts/seed_paralanguage_emojis.py` uses the `LLM_VOICE` spec and writes emojis into the paralanguage FLAC `EMOJI` tags (the source of truth `tools/tts_cache_management.py --rebuild` reads) plus the live SQLite row. |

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

### Priority gate + engine slots

The Orpheus server queues FIFO, so prioritisation happens client-side in `TTSService` (ported from PLAiR's `PriorityLimiter`):

```python
# TTSService (tts_service.py)
EngineSlots(capacity=TTS_NUM_WORKERS)   # never more requests in flight than the server has streams
_RANK_HIGH = (0,)   # live sentences, grouped by owner (user_id)
_RANK_LOW  = (1,)   # background cache generation (no owner)

block_low_priority(owner)   # owner enters a live turn -> gate closes
allow_low_priority(owner)   # gate reopens when NO owner is live
open_turn(owner)            # group limit TTS_TURN_PARALLEL_START (1) -> first sentence gets the GPU alone
widen_turn(owner)           # first sentence audible -> limit lifted (capacity only)
abort_owner(owner)          # interrupt/disconnect: cancel waiting jobs, POST /abort/<job_id> for running ones
abort_low_priority()        # live turn starts: POST /abort/<job_id> for running background jobs
```

A LOW job waits for the gate, then for a slot, and re-checks the gate once it holds the slot (it releases the slot and parks again if a live turn started meanwhile). Aborted or failed takes are never cached.

Gate timeline (per owner; the gate is global and open only when nobody is live):
```
Mic hold        → gate OPEN     (interject bg-gens may start, they're small)
Mic release     → gate BLOCKED  (handle_voice_end → _enter_live: block + abort running LOW jobs)
TTS session     → gate BLOCKED  (begin_chat_tts_stream also enters live, e.g. typed input in voice mode)
TTS done        → gate OPEN     (finish / interrupt / disconnect / empty transcript → _leave_live)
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
  ├─ PCM fed to the session VadStream via TranscriptionService.feed_raw_audio(session.vad, pcm)
  │   └─ Silero VAD detects speech segments → session.vad.on_chunk fires
  │       └─ _on_vad_chunk() → fast Whisper transcribes chunk
  │           ├─ text accumulated in session.realtime_text_parts
  │           └─ _send_interject() → cache lookup → play or silent
  │               └─ cooldown: VOICE_INTERJECTION_COOLDOWN (2s)
  │
  └─ Mic release → handle_voice_end()
       ├─ Cancel pending interject TTS tasks
       ├─ session.vad.on_chunk = None
       ├─ _enter_live(): block_low_priority(user_id) + abort running LOW jobs ← LOWs park from here (skipped when nothing was recorded)
       ├─ prelude plays (covers fast whisper gap)
       ├─ session.realtime_text_parts stitched together → fast_text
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
            ├─ finish_chat_tts_stream(user_id) closes the session after queued sentences finish
            └─ _leave_live(): widen_turn + allow_low_priority(user_id) → parked LOWs drain once no user is live

User interrupts (mic press while TTS is playing)
  └─ handle_interrupt(user_id) — touches only that user's session
       ├─ cancel the session's filler tasks + _cancel_active_sentences(session)
       ├─ tts.abort_owner(user_id) → POST /abort/<job_id> per running job (other users keep talking)
       ├─ close the response (release streaming_sem), emit tts_session_end, _leave_live
       └─ if the session was active: _send_interrupt_reaction() → cache lookup → play interrupt sound
```

## Config Reference

| Setting | Value | Used for |
|---------|-------|----------|
| `TTS_SIMILARITY_THRESHOLD` | 0.9 | TTS cache match floor |
| `TTS_CACHE_SIMILARITY_THRESHOLD` | 0.60 | Non-TTS background regeneration trigger |
| `TTS_SERVER_URL` | `http://localhost:8080` | Backend → TTS server; its port is also the server's bind port |
| `TTS_SERVER_HOST` | `0.0.0.0` | TTS server bind address (`127.0.0.1` when Docker does not need it) |
| `TTS_SERVER_TOKEN` | `""` | Shared secret sent as `X-TTS-Token`; empty disables auth (startup warning) |
| `TTS_CUDA_VISIBLE_DEVICES` | `""` | TTS GPU (PCI bus order); falls back to `CUDA_VISIBLE_DEVICES` |
| `TTS_NUM_WORKERS` | 2 | Server streams (KV sequences) AND the backend's engine-slot capacity |
| `TTS_TURN_PARALLEL_START` | 1 | Live sentences per user generated concurrently until the first one is audible |
| `TTS_REQUEST_MAX_TOKENS` | 2000 | Default per-request token budget |
| `TTS_DURATION_CAP` / `_FLOOR_S` / `_BASE_S` / `_PER_WORD_S` / `_PER_TAG_S` | True / 5 / 3 / 1 / 2 | Runaway-take cap from the text length |
| `TTS_STOP_ON_END_OF_SPEECH` | True | Stop at Orpheus' end-of-speech token |
| `TTS_TEMPERATURE` / `TTS_TOP_K` / `TTS_TOP_P` / `TTS_MIN_P` | 0.8 / 40 / 0.9 / 0.1 | Server sampling defaults |
| `TTS_MAX_QUEUE_DEPTH` | 16 | Server returns 503 beyond this |
| `TTS_FLASH_ATTN` | True | llama.cpp flash attention |
| `WHISPER_COMPUTE_TYPE` | `int8` | CTranslate2 compute type for both Whisper models (Pascal-safe) |
| `VOICE_SPATIAL_LIMITER` | ceiling 0.95, release 120 ms | Soft limiter at the end of the spatial chain |
| `VOICE_INTERJECTION_COOLDOWN` | 2.0 | Seconds between interjections |
| `VOICE_INTERLUDE_MONITOR_INTERVAL` | 0.5 | Interlude poll interval |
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
    └─ finish_chat_tts_stream(user_id) waits for final gate
        └─ _active = False → allow_low_priority()
```

## Streaming Pipeline

Voice uses two WebSockets:
- `/ws/voice` carries mic audio, control JSON, transcripts, and assistant text updates.
- `/ws/voice/audio` carries outbound TTS/audio JSON plus binary Opus/WebM chunks.

All outbound audio sources converge at `VoicePipeline._emit_audio(session, ...)`, get the session's room tone + spatial DSP, and then flow through that user's `/ws/voice/audio`. 24kHz native end-to-end:

```
Any audio source (cached FLAC, live Orpheus job)
  │
  ▼
_emit_audio(session, stream_id, pcm)          ← orchestrator_service.py (per user)
  ├─ session.room_tone.mix_pcm(pcm)            (forked player: shared loop data, own cursor)
  ├─ session.spatial.process(pcm) → stereo     (forked processor: own reverb/compressor/limiter state)
  └─ session.on_stream_event({"type": "chunk", ..., "channels": session.channels})
        │
        ▼
on_stream_event(event)                          ← routers/voice.py (_make_handlers, per audio socket)
  ├─ start  → create encoder (sample_rate, channels) if no turn is open
  ├─ chunk  → enc.feed(pcm)
  ├─ end    → per-source no-op inside an open session
  └─ tts_session_end / interrupt / disconnect → enc.finish() drains remaining Opus
```

Main responses keep one FFmpeg encoder open for the whole voice audio session. Cached fillers, breaths, paralanguage, cached TTS, and live Orpheus output all share the same session when they belong to the same response.

Spatial DSP: each session forks the `StreamingSpatialProcessor` registered in main.py (`spatial.fork()`), so two users never share filter state or proximity. One `set_target_mix(proximity, next_mix=...)` call per sentence. Spline engine cosine-interpolates between proximity values across sentence boundaries. Perlin noise adds organic micro-variation. The chain ends in a look-ahead-free soft limiter: per 64-sample block the gain drops instantly to what keeps the peak under the ceiling and recovers with the `release_ms` time constant, interpolated per sample and carried across chunks; a tanh knee above the ceiling catches the residual overshoot, so output never clips and never pumps per chunk.

## File Map

```
backend/services/voice/
  orchestrator_service.py   — VoiceSession (per-user state) + VoicePipeline (coordinator over sessions): VAD callback,
                               incremental TTS session, sentence splitting, gate chain, cache dispatch
                               Key functions:
                                 connect / disconnect    — create/reuse / tear down a user's VoiceSession (router)
                                 begin_chat_tts_stream(user_id)          — open one response audio session
                                 queue_chat_tts_fragment(user_id, text)  — enqueue streamed Gemini spoken sentences
                                 finish_chat_tts_stream(user_id)         — wait final gate, close audio session
                                 note_tool_activity(user_id, calls) / clear_tool_activity(user_id)
                                 _handle_sentence        — TTS sentence (HIGH), cache → play or generate
                                 _play_low_prio          — interject/impulse/interrupt/interlude cached playback
                                 _gen_low_prio_background — gated bg-gen for low-priority domains
                                 _play_cached            — prelude/breath/paralanguage/cache playback
                                 _cache_paralanguage     — bg-gen paralanguage sounds (LOW)
  tts_service.py            — TTSService + AudioJob + EngineSlots: Orpheus HTTP client (X-TTS-Token), ranked engine slots,
                               owner-scoped low-priority gate, per-turn group limit, per-job abort via /abort/<job_id>
  brain_service.py          — BrainService: Gemini prompt generation (interject, impulse, interrupt, paralanguage, prelude, breath, interlude) — all token limits from config
  transcription_service.py  — Silero VAD + Whisper STT dispatch. Shared VAD model + one worker thread; open_stream() gives each
                               session a VadStream (own model copy/state, generation counter for resets, on_chunk handler)
  whisper_service.py        — faster-whisper (distil-small.en + large-v3-turbo), compute type WHISPER_COMPUTE_TYPE (int8)
  vector_service.py         — Shared SentenceTransformer embed model (loaded once in main.py) + Annoy index, paralanguage tag fallback
  spatial_audio_service.py  — StreamingSpatialProcessor: compressor, EQ, reverb, pan, soft limiter, spline engine; fork() per session
  room_tone_service.py      — Ambiance loop player; fork() shares the decoded loop, own cursor per session
  tts_normalizer.py         — Text normalisation for TTS
  playback_gate.py          — PlaybackGate: per-user, per-file cooldown to prevent repetition

backend/orpheus/
  tts_server_orpheus.py     — Flask HTTP server: /tts (PCM, X-Job-Id), /health (open), /abort, /abort/<job_id>; token check in
                               before_request. Single-model BatchEngine (one KV sequence per stream, SNAC on its own thread; ported from PLAiR)
  tts_server_bootstrap.py   — Process lifecycle: start, wait_ready, stop; kills stale servers on the TTS_SERVER_URL port
  llama_patches.py          — GPU selection (TTS_CUDA_VISIBLE_DEVICES, PCI order), CUDA/cuDNN DLL dirs, llama.cpp defaults

start_tts_server.bat        — runs the server natively from backend\.venv (cwd backend so ../.env loads); host venv install steps

backend/scripts/seed_paralanguage_emojis.py — LLM_VOICE maps paralanguage tags → emojis, written to FLAC EMOJI tags + SQLite
backend/tools/tts_cache_management.py      — dud audit/clean + vector rebuild from FLAC tags (TITLE/DESCRIPTION/EMOJI/SEQUENCE_*)

frontend/src/
  voice/audioEngine.js           — VoiceAudioEngine: MediaSource queue, sequential playback, FFT; isStreamPlaybackSupported()
  voice/audioInteractionManager.js — AudioContext unlock on user gesture
  voice/safeStorage.js           — localStorage try/catch wrapper
  hooks/useVoiceStream.js        — dual WebSocket bridge: mic/control socket (voice_start.format), audio socket, TTS receive,
                                   FFT levels, playbackSupported
  components/ChatWidget.jsx      — voice buttons, voice error banner, unsupported-playback notice
```

## Per-User Voice Sessions

`VoicePipeline` holds only shared machinery: the vector index, the TTS client, the `PlaybackGate`, the background-generation semaphore and one interlude monitor loop. Everything that belongs to a conversation lives in a `VoiceSession` keyed by `user_id`:

| Session state | Purpose |
|---------------|---------|
| `on_stream_event` / `on_json_message` | Router callbacks for this user's audio and control sockets |
| `spatial`, `room_tone`, `channels` | Forked DSP chain (own filter/limiter state and proximity) |
| `vad` | `VadStream` from `TranscriptionService.open_stream()` |
| `sentence_queue`, `worker_task`, `sentence_tasks`, `sentence_final_gate` | The gate chain for this user's response |
| `streaming_sem`, `streaming_response_open`, `tts_stream_id`, `turn_audible` | One open response session at a time |
| `tasks` | Filler tasks (interject/impulse/interlude/interrupt), capped by `VOICE_MAX_TASKS_PER_USER` |
| `audio_buffer`, `realtime_text_parts`, `last_*`, `ai_utterances`, `active_conversation_id` | Turn and context state |

Lifecycle: the control socket calls `pipeline.connect(user_id, stream_handler, json_handler)` (a replacement socket for the same user reuses the session and swaps handlers) and `pipeline.disconnect(user_id)` when the current socket closes (cancels tasks and sentences, closes the VAD stream, releases the response, reopens the low-priority gate for that user, aborts the user's engine jobs). Heavy singletons stay shared: Whisper (one worker thread, requests serialised), the Silero weights, the embed model/vector index, the TTS HTTP client and engine slots.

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

## GPU Placement & TTS Server Setup (Quadro P6000 / RTX 6000)

The owner switches GPUs between projects; the voice stack must run on either card.

- **Selection:** `CUDA_DEVICE_ORDER=PCI_BUS_ID`; `0` = Quadro P6000 (Pascal, sm_61), `1` = Quadro RTX 6000 (Turing, sm_75). The backend follows `CUDA_VISIBLE_DEVICES`; the TTS server follows `TTS_CUDA_VISIBLE_DEVICES`, falling back to `CUDA_VISIBLE_DEVICES`. Code never names `cuda:N`.
- **Whisper:** CTranslate2 with `WHISPER_COMPUTE_TYPE=int8` for both models (Pascal has no efficient fp16; int8 needs sm_61+).
- **Torch models:** Silero VAD and the SentenceTransformer fallback use `core.gpu.torch_device()`, which returns `"cpu"` if the installed torch build has no kernels for the GPU. The container's torch 2.6 cu124 build includes Pascal-compatible kernels.
- **llama.cpp:** built with `CMAKE_CUDA_ARCHITECTURES=61;75` (host: `start_tts_server.bat` instructions; container: the Dockerfile). `GGML_CUDA_FORCE_MMQ=1` (dp4a, fine on sm_61). Flash attention works on Pascal (`TTS_FLASH_ATTN`).
- **SNAC (onnxruntime-gpu 1.26):** pin `nvidia-cudnn-cu12==9.10.2.21`; cuDNN 9.26 fails every SNAC conv on sm_61 with `CUDNN_BACKEND_API_FAILED`. Reinstall the pin with `--no-deps` whenever pip upgrades it.
- **Host server:** `start_tts_server.bat` runs `backend\orpheus\tts_server_orpheus.py` from `backend\.venv` with cwd `backend` (so `../.env` loads). The server itself needs no torch (the torch/lib DLL dir is only added to PATH if present). Set `TTS_SERVER_EXTERNAL=true` so the backend does not launch a second copy.
- **Security:** set `TTS_SERVER_TOKEN` to the same value for the backend container and the host server. Bind `TTS_SERVER_HOST=127.0.0.1` when the backend is not in Docker.
- **Throughput (P6000, Q4_K_M, from PLAiR):** one stream ~RTF 1.2 (~74 tok/s; real time needs ~82), two streams ~1.0-1.15 s of audio per second combined. `TTS_TURN_PARALLEL_START=1` gives the first sentence of a response the GPU alone; the cache and fillers absorb the rest.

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
              │    └─ voice_pipeline.queue_chat_tts_fragment(user_id, spoken_fragment)
              │    └─ event_queue.put(("speech", display_fragment))   ← SSE display
              └─ extract unspoken text outside <spoken> blocks
                   └─ event_queue.put(("text", display_fragment))     ← SSE display

force=True dispatch (after Gemini done):
  └─ same logic but extract_spoken_stream_text falls back to the entire raw text
     when there are no <spoken> tags. So responses without tags still stream.

After loop_task done:
  └─ voice_pipeline.finish_chat_tts_stream(user_id)  waits sentence queue, emits tts_session_end
```

### The two voice channels

Voice has **two** WebSockets and they carry different things. They do not overlap.

| Channel | Direction | Carries |
|---------|-----------|---------|
| `/ws/voice` (control) | bi-directional | `voice_start` (`format`: `webm`/`mp4`), `voice_end`, `voice_interrupt`, `ping` from client; `voice_transcript`, `voice_chat_message` (filler descriptions), `voice_error`, `pong` from server; binary frames = recorded mic audio |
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

### Orchestrator state — one response per user

`session.streaming_response_open` and `session.streaming_sem` together represent "is a chat TTS session currently active for this user." They are touched in exactly these places:

| Function | What it does to the session |
|----------|---|
| `begin_chat_tts_stream(user_id)` | Acquires sem, enters live (gate + abort LOW), opens the engine turn, sets flag True, mints `tts_stream_id`, emits `start`, plays prelude |
| `queue_chat_tts_fragment(user_id, text)` | Splits + enqueues sentences; writes `session.last_tts_text` so interrupt has fresh context |
| `finish_chat_tts_stream(user_id)` | Drains queue, emits `end`, `close_response()` (releases sem), leaves live (guarded by `if session.streaming_response_open:`) |
| `handle_interrupt(user_id)` | Cancels sentences, `abort_owner`, `close_response()`, emits `tts_session_end`, leaves live |
| `disconnect(user_id)` | Same reset as interrupt but sync (no emit, the WS is gone), then drops the session |

The guard `if session.streaming_response_open:` before `close_response()` prevents double-release of the semaphore. **Do not remove that guard.** `finish_chat_tts_stream` cannot hang on a disconnected session: `disconnect` drains the sentence queue (so `join()` returns) and cancelled sentence tasks still set their gates.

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
- **`session.last_tts_text` is written by `queue_chat_tts_fragment` per sentence.** Interrupt reaction depends on this. If you change the dispatch path, keep this write.
- **`voice_chat_message` is only for fillers.** Never use it for the main response display. Main response goes via SSE.
- **`session.streaming_response_open` guards the sem release.** Don't remove that check in `finish_chat_tts_stream` — it prevents double-release races with `handle_interrupt`.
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
