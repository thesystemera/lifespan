import json
import asyncio
import time
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
from core.config import get_settings
from core.ws_tickets import consume_ticket
from services import logger
from services.voice import get_instance

settings = get_settings()

router = APIRouter()
_log = logger

CLOSE_AUTH_FAILED = 4001
CLOSE_REPLACED = 4002
AUDIO_BLOCK_WARN_SECONDS = 0.25
AUDIO_GAP_WARN_SECONDS = 0.5
FFMPEG_FINISH_TIMEOUT_SECONDS = 5.0
_SEND_ERRORS = (OSError, RuntimeError, WebSocketDisconnect)

_control_connections: dict[str, WebSocket] = {}
_audio_connections: dict[str, WebSocket] = {}
_audio_handlers: dict[str, dict] = {}

async def _finish_ffmpeg(proc, reader_task):
    if proc is None:
        return
    if proc.stdin:
        try:
            proc.stdin.close()
        except OSError:
            pass
    try:
        if reader_task:
            _done, pending = await asyncio.wait({reader_task}, timeout=FFMPEG_FINISH_TIMEOUT_SECONDS)
            if pending:
                raise asyncio.TimeoutError
        await asyncio.wait_for(proc.wait(), FFMPEG_FINISH_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning("ffmpeg did not exit within %.0fs - killing", FFMPEG_FINISH_TIMEOUT_SECONDS)
        await _kill_ffmpeg(proc, reader_task)
    except (OSError, RuntimeError):
        await _kill_ffmpeg(proc, reader_task)

async def _kill_ffmpeg(proc, reader_task):
    if reader_task and not reader_task.done():
        reader_task.cancel()
    if proc is None:
        return
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass
    try:
        await asyncio.wait_for(proc.wait(), FFMPEG_FINISH_TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, OSError, RuntimeError):
        pass

_DECODER_INPUT_ARGS = {
    "webm": ("-probesize", "32", "-analyzeduration", "0", "-f", "webm"),
    "mp4": ("-f", "mp4"),
}

class _StreamDecoder:
    def __init__(self, sample_rate: int, pipeline, user_id: str, input_format: str = "webm"):
        self._sample_rate = sample_rate
        self._pipeline = pipeline
        self._user_id = user_id
        self._input_args = _DECODER_INPUT_ARGS.get(input_format, _DECODER_INPUT_ARGS["webm"])
        self._proc = None
        self._drain_task = None

    async def start(self):
        self._proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y",
            "-fflags", "nobuffer",
            "-flags", "low_delay",
            *self._input_args,
            "-i", "pipe:0",
            "-f", "s16le",
            "-ar", str(self._sample_rate),
            "-ac", "1",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._drain_task = asyncio.create_task(self._drain())

    async def _drain(self):
        carry = b""
        try:
            while True:
                chunk = await self._proc.stdout.read(4096)
                if not chunk:
                    break
                if carry:
                    chunk = carry + chunk
                    carry = b""
                if len(chunk) % 2:
                    carry = chunk[-1:]
                    chunk = chunk[:-1]
                if chunk:
                    self._pipeline.feed_pcm(self._user_id, bytes(chunk))
        except (OSError, RuntimeError):
            pass

    async def feed(self, webm_bytes: bytes):
        if not self._proc or not self._proc.stdin or self._proc.returncode is not None:
            return
        try:
            self._proc.stdin.write(webm_bytes)
            await self._proc.stdin.drain()
        except (OSError, RuntimeError) as e:
            logger.warning("voice decoder feed failed for user %s: %s", self._user_id, e)

    async def finish(self):
        await _finish_ffmpeg(self._proc, self._drain_task)

    async def cancel(self):
        await _kill_ffmpeg(self._proc, self._drain_task)

class _StreamEncoder:
    def __init__(self, sample_rate: int, channels: int, send_fn):
        self._sample_rate = sample_rate
        self._channels = channels
        self._send_fn = send_fn
        self._proc = None
        self._reader_task = None
        self._dead = False

    async def start(self):
        self._proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y",
            "-f", "s16le", "-ar", str(self._sample_rate), "-ac", str(self._channels),
            "-i", "pipe:0",
            "-c:a", "libopus", "-b:a", "64k", "-vbr", "on",
            "-compression_level", "3", "-frame_duration", "20",
            "-flush_packets", "1",
            "-max_delay", "0", "-muxdelay", "0", "-muxpreload", "0",
            "-cluster_time_limit", "20",
            "-f", "webm", "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._reader_task = asyncio.create_task(self._drain_loop())

    async def _drain_loop(self):
        try:
            while True:
                chunk = await self._proc.stdout.read(4096)
                if not chunk:
                    break
                await self._send_fn(chunk)
        except _SEND_ERRORS:
            self._dead = True
            try:
                self._proc.kill()
            except (ProcessLookupError, OSError):
                pass

    async def feed(self, pcm_bytes: bytes):
        if self._dead or not self._proc or not self._proc.stdin or self._proc.returncode is not None:
            return
        try:
            self._proc.stdin.write(pcm_bytes)
            await self._proc.stdin.drain()
        except (OSError, RuntimeError) as e:
            self._dead = True
            logger.warning("voice encoder feed failed: %s", e)

    async def finish(self):
        await _finish_ffmpeg(self._proc, self._reader_task)

    async def cancel(self):
        await _kill_ffmpeg(self._proc, self._reader_task)

def _make_handlers(ws):
    encoder: _StreamEncoder | None = None
    turn_sid: str | None = None
    turn_t_start: float = 0.0
    last_event_at: float | None = None
    last_opus_at: float | None = None
    turn_pcm = 0
    turn_opus = 0
    send_lock = asyncio.Lock()

    async def send_json(data: dict):
        async with send_lock:
            await ws.send_json(data)

    async def send_bytes(data: bytes):
        async with send_lock:
            await ws.send_bytes(data)

    async def send_opus(data: bytes):
        nonlocal turn_opus, last_opus_at
        if turn_sid is None:
            return
        now = time.time()
        if last_opus_at is not None and now - last_opus_at > AUDIO_GAP_WARN_SECONDS:
            logger.latency("audio opus gap sid=%s gap=%.0fms", turn_sid, (now - last_opus_at) * 1000)
        t_send = time.time()
        await send_bytes(data)
        dt_send = time.time() - t_send
        if dt_send > AUDIO_BLOCK_WARN_SECONDS:
            logger.latency("audio websocket send blocked sid=%s dt=%.0fms bytes=%d", turn_sid, dt_send * 1000, len(data))
        last_opus_at = time.time()
        turn_opus += 1

    async def start_turn(sample_rate: int, channels: int):
        nonlocal encoder, turn_sid, turn_t_start, turn_pcm, turn_opus, last_event_at, last_opus_at
        if encoder is not None:
            return
        new_encoder = _StreamEncoder(sample_rate, channels, send_opus)
        await new_encoder.start()
        encoder = new_encoder
        turn_sid = uuid.uuid4().hex[:8]
        turn_t_start = time.time()
        last_event_at = None
        last_opus_at = None
        turn_pcm = 0
        turn_opus = 0
        try:
            await send_json({"type": "tts_stream_start", "stream_id": turn_sid})
        except _SEND_ERRORS:
            await end_turn()

    async def end_turn():
        nonlocal encoder, turn_sid, last_event_at, last_opus_at
        if encoder is None:
            return
        t_finish = time.time()
        await encoder.finish()
        dt_finish = time.time() - t_finish
        if dt_finish > AUDIO_BLOCK_WARN_SECONDS:
            logger.latency("audio encoder finish blocked sid=%s dt=%.0fms", turn_sid, dt_finish * 1000)
        dt = (time.time() - turn_t_start) * 1000
        logger.latency("turn done total=%.0fms pcm=%d opus=%d", dt, turn_pcm, turn_opus)
        sid = turn_sid
        encoder = None
        turn_sid = None
        last_event_at = None
        last_opus_at = None
        if sid is not None:
            try:
                await send_json({"type": "tts_stream_end", "stream_id": sid})
            except _SEND_ERRORS:
                pass

    async def on_stream_event(event):
        nonlocal turn_pcm, last_event_at
        kind = event["type"]
        now = time.time()
        if last_event_at is not None and now - last_event_at > AUDIO_GAP_WARN_SECONDS:
            logger.latency("audio event gap sid=%s kind=%s gap=%.0fms", turn_sid, kind, (now - last_event_at) * 1000)
        last_event_at = now
        if kind == "chunk":
            if encoder is None:
                await start_turn(event.get("sample_rate", settings.VOICE_FS_OUTPUT), event.get("channels", 1))
            pcm_bytes = event["data"]
            turn_pcm += 1
            if encoder:
                t_feed = time.time()
                await encoder.feed(pcm_bytes)
                dt_feed = time.time() - t_feed
                if dt_feed > AUDIO_BLOCK_WARN_SECONDS:
                    logger.latency("audio encoder feed blocked sid=%s dt=%.0fms bytes=%d", turn_sid, dt_feed * 1000, len(pcm_bytes))
        elif kind == "start":
            if encoder is None:
                await start_turn(event.get("sample_rate", settings.VOICE_FS_OUTPUT), event.get("channels", 1))
        elif kind == "end":
            pass

    async def on_json_message(data: dict):
        if data.get("type") == "tts_session_end":
            await end_turn()
        try:
            await send_json(data)
        except _SEND_ERRORS:
            pass

    async def cleanup():
        await end_turn()

    return on_stream_event, on_json_message, cleanup

def _make_control_handlers(user_id: str, ws: WebSocket):
    async def on_stream_event(event):
        audio = _audio_handlers.get(user_id)
        if audio is None:
            return
        await audio["stream"](event)

    async def on_json_message(data: dict):
        if data.get("type") == "tts_session_end":
            audio = _audio_handlers.get(user_id)
            if audio is not None:
                await audio["json"](data)
            return
        try:
            await ws.send_json(data)
        except _SEND_ERRORS:
            pass

    return on_stream_event, on_json_message

@router.websocket("/ws/voice")
async def voice_websocket(ws: WebSocket, ticket: str = Query(...)):
    await ws.accept()
    user_id = consume_ticket(ticket)
    if not user_id:
        await ws.close(code=CLOSE_AUTH_FAILED)
        return

    pipeline = get_instance("pipeline")
    if pipeline is None:
        await ws.close(code=CLOSE_AUTH_FAILED)
        return

    existing = _control_connections.get(user_id)
    if existing is not None and existing is not ws:
        try:
            await existing.close(code=CLOSE_REPLACED)
        except (OSError, RuntimeError):
            pass

    _control_connections[user_id] = ws
    stream_handler, json_handler = _make_control_handlers(user_id, ws)
    pipeline.connect(user_id, stream_handler, json_handler)
    _log.info("Voice control WebSocket connected for user %s", user_id)
    dec: _StreamDecoder | None = None

    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(code=msg.get("code", 1000))

            if "text" in msg:
                try:
                    data = json.loads(msg["text"])
                except ValueError:
                    continue
                msg_type = data.get("type") if isinstance(data, dict) else None

                if msg_type == "voice_start":
                    if dec is not None:
                        await dec.cancel()
                        dec = None
                    pipeline.handle_voice_start(user_id)
                    dec = _StreamDecoder(sample_rate=settings.VOICE_FS, pipeline=pipeline, user_id=user_id,
                                         input_format=str(data.get("format") or "webm"))
                    await dec.start()

                elif msg_type == "voice_end":
                    if dec is not None:
                        await dec.finish()
                        dec = None
                    await pipeline.handle_voice_end(user_id)

                elif msg_type == "voice_interrupt":
                    audio = _audio_handlers.get(user_id)
                    if audio is not None:
                        await audio["cleanup"]()
                    await pipeline.handle_interrupt(user_id)

                elif msg_type == "ping":
                    try:
                        await ws.send_json({"type": "pong"})
                    except _SEND_ERRORS:
                        pass

            elif "bytes" in msg:
                if dec is not None:
                    await dec.feed(msg["bytes"])

    except WebSocketDisconnect:
        _log.info("Voice control WebSocket disconnected for user %s", user_id)
    except (OSError, RuntimeError):
        _log.exception("Voice control WebSocket error for user %s", user_id)
    finally:
        if dec is not None:
            await dec.cancel()
        if _control_connections.get(user_id) is ws:
            _control_connections.pop(user_id, None)
            pipeline.disconnect(user_id)

@router.websocket("/ws/voice/audio")
async def voice_audio_websocket(ws: WebSocket, ticket: str = Query(...)):
    await ws.accept()
    user_id = consume_ticket(ticket)
    if not user_id:
        await ws.close(code=CLOSE_AUTH_FAILED)
        return

    existing = _audio_connections.get(user_id)
    if existing is not None and existing is not ws:
        existing_handler = _audio_handlers.get(user_id)
        if existing_handler is not None:
            await existing_handler["cleanup"]()
        try:
            await existing.close(code=CLOSE_REPLACED)
        except (OSError, RuntimeError):
            pass

    stream_handler, json_handler, stream_cleanup = _make_handlers(ws)
    _audio_connections[user_id] = ws
    _audio_handlers[user_id] = {
        "stream": stream_handler,
        "json": json_handler,
        "cleanup": stream_cleanup,
    }
    _log.info("Voice audio WebSocket connected for user %s", user_id)

    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(code=msg.get("code", 1000))
    except WebSocketDisconnect:
        _log.info("Voice audio WebSocket disconnected for user %s", user_id)
    except (OSError, RuntimeError):
        _log.exception("Voice audio WebSocket error for user %s", user_id)
    finally:
        if _audio_connections.get(user_id) is ws:
            _audio_connections.pop(user_id, None)
            _audio_handlers.pop(user_id, None)
            await stream_cleanup()