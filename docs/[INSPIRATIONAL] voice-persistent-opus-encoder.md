# Persistent Opus Encoder — Future Alternative to Per-Stream FFmpeg

Status: **Design doc — not implemented.** Session-level ffmpeg (one per AI response) was chosen instead as the simpler immediate fix. This doc preserves the persistent-encoder approach for when ffmpeg process overhead becomes the bottleneck.

## Problem

Every audio stream spawns a new ffmpeg subprocess (PCM → libopus → WebM). Per-sentence: 30-80ms spawn + teardown. With 10-15 streams per turn (sentences, breaths, meta sounds, preludes), that's 300ms–1.2s of cumulative dead air from process management alone.

Session-level streaming (current fix) reduces this to one ffmpeg per AI response. Non-TTS sounds still use short-lived ffmpeg processes. The persistent encoder eliminates ffmpeg entirely.

## Approach

Replace ffmpeg subprocess with in-process Opus encoding via `pyogg` (Python ctypes wrapper around libopus). One encoder per WebSocket connection, lifetime. PCM in, Opus packets out. Wrap Opus packets in minimal WebM segments for the browser's MediaSource.

```
Current:   PCM → [ffmpeg subprocess] → WebM chunks → WebSocket → browser
Proposed:  PCM → [pyogg encode 0.1ms] → WebM mux → WebSocket → browser
```

## Key components

### 1. Persistent encoder (`pyogg.opus`)
- `opus_encoder_create(24000, 1, OPUS_APPLICATION_VOIP)` — 24kHz mono, low-latency mode
- `opus_encode()` per 20ms frame (480 samples) — ~0.1ms per frame
- One encoder per WebSocket, destroyed on disconnect

### 2. WebM muxing (pure Python, ~60 lines)
- Init segment: 461 bytes, pre-computed once (EBML + Segment + Info + Tracks for 24kHz mono Opus)
- Media segment: Cluster + SimpleBlock per batch of Opus packets
- VINT encoding for EBML variable-length integers (track number, sizes)
- No container library needed — the format is simple enough

### 3. Router integration
- `_StreamEncoder` class deleted
- `_make_stream_handler` modified: on `chunk` event, encode PCM → Opus → WebM segment → WebSocket
- First chunk of each session prepends init segment (browser MediaSource requirement)
- `needs_init` flag reset on `tts_session_end` and interrupt

## What was implemented (now reverted)

`backend/services/voice/opus_encoder.py` contained:
- `PersistentOpusEncoder` — wraps pyogg, `encode(pcm_bytes)` → list[Opus packets], `build_media_segment(packets)` → WebM Cluster bytes
- `get_init_segment()` — loads/generates 461-byte WebM init segment
- EBML helpers — `_ebml_vint()`, `_ebml_element()`, `_simple_block()`, `_cluster_timecode_ms()`

`backend/routers/voice.py` was modified to use it instead of per-stream ffmpeg.

## Dependency

`pyogg` — `pip install pyogg` (bundles libopus for all platforms). Tested working on Windows with Python 3.12. Encoding verified: 1s of 24kHz PCM → 50 Opus frames → valid WebM media segment.

## Why not now

- Adds a dependency (pyogg) vs zero-dependency ffmpeg approach
- Session-level streaming already eliminates the main pain point (between-sentence stuttering)
- WebM muxing code is maintenance surface

## When to revisit

- When per-session ffmpeg spawn (at the start of each AI response) becomes the bottleneck
- When non-TTS sounds (interjections, preludes, breaths) accumulate enough per-turn to matter
- When first-audio-byte latency from ffmpeg startup (~30ms) matters more than code simplicity
- Could also use this to move Orpheus TTS output through the same encoder, unifying the pipeline

## Test results (from development session)

```
1 frame: 960B PCM -> 135B Opus
1s audio: 50 frames encoded
Media segment: 1344 bytes (10 Opus packets in one Cluster)
Init segment: 461 bytes, valid EBML header
```
