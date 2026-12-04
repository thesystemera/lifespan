import re
import os
import uuid
import random
import time
import asyncio
import contextlib

import soundfile as sf
from core.background import spawn
from core.config import get_settings
from db.database import async_session_maker
from services.chat_history import build_context_text
from services.voice import get_instance
from services.voice.playback_gate import PlaybackGate
from services.voice.text_utils import split_tts_units
from services import logger

settings = get_settings()
AUDIO_DIRS = {name: os.path.join(settings.VOICE_DATA_DIR, "audio", name) for name in settings.VOICE_AUDIO_SUBDIRS}
_EMIT_ERRORS = (OSError, RuntimeError, ValueError)


class VoiceSession:

    def __init__(self, user_id: str, spatial=None, room_tone=None):
        self.user_id = user_id
        self.spatial = spatial
        self.room_tone = room_tone
        self.channels = 2 if spatial else 1
        self.on_stream_event = None
        self.on_json_message = None
        self.vad = None
        self.worker_task: asyncio.Task | None = None
        self.sentence_queue: asyncio.Queue = asyncio.Queue()
        self.sentence_final_gate: asyncio.Event | None = None
        self.sentence_tasks: set[asyncio.Task] = set()
        self.tasks: set[asyncio.Task] = set()
        self.streaming_sem = asyncio.Semaphore(settings.VOICE_STREAMING_CONCURRENCY)
        self.streaming_count = 0
        self.active = False
        self.waiting_on_response = False
        self.current_domain: str | None = None
        self.prelude_played = False
        self.audio_busy_until = time.time()
        self.active_tool_context = ""
        self.interlude_in_flight = False
        self.turn_interlude_count = 0
        self.audio_buffer: bytearray | None = None
        self.realtime_text_parts: list[str] = []
        self.ai_utterances: list[str] = []
        self.last_user_text: str | None = None
        self.last_impulse_text: str | None = None
        self.last_tts_text: str | None = None
        self.last_interject_time = 0.0
        self.last_transcript_at: float | None = None
        self.active_conversation_id: str | None = None
        self.tts_stream_id: str | None = None
        self.streaming_response_open = False
        self.turn_audible = False
        self.stream_last_clean: str | None = None
        self.stream_last_proximity: float | None = None
        self.stream_t_session_start = 0.0

    def close_response(self):
        self.tts_stream_id = None
        self.streaming_response_open = False
        self.turn_audible = False
        self.stream_last_clean = None
        self.stream_last_proximity = None
        self.streaming_sem.release()


class VoicePipeline:

    def __init__(self, vector_service, tts_service):
        self.vector = vector_service
        self.tts = tts_service
        self.gate = PlaybackGate()
        self._bg_gen_sem = asyncio.Semaphore(settings.VOICE_BG_GEN_CONCURRENCY)
        self._sessions: dict[str, VoiceSession] = {}
        self._interlude_task = asyncio.create_task(self._interlude_monitor())

    def connect(self, user_id: str, on_stream_event, on_json_message):
        session = self._sessions.get(user_id)
        if session is None:
            spatial = get_instance("spatial")
            room_tone = get_instance("room_tone")
            session = VoiceSession(
                user_id,
                spatial=spatial.fork() if spatial else None,
                room_tone=room_tone.fork() if room_tone else None,
            )
            session.worker_task = asyncio.create_task(self._sentence_worker(session))
            self._sessions[user_id] = session
        session.on_stream_event = on_stream_event
        session.on_json_message = on_json_message
        logger.stream("voice session open user=%s (%d active)", user_id, len(self._sessions))

    def disconnect(self, user_id: str):
        session = self._sessions.pop(user_id, None)
        if session is None:
            return
        session.on_stream_event = None
        session.on_json_message = None
        self._cancel_tasks(session)
        self._cancel_active_sentences(session)
        if session.worker_task is not None:
            session.worker_task.cancel()
        if session.vad is not None:
            session.vad.close()
        if session.streaming_response_open:
            session.close_response()
        self._leave_live(session)
        self.gate.reset_user(user_id)
        spawn(self.tts.abort_owner(user_id))
        logger.stream("voice session closed user=%s (%d active)", user_id, len(self._sessions))

    def is_connected(self, user_id: str) -> bool:
        return user_id in self._sessions

    def set_active_conversation(self, user_id: str, conversation_id: str):
        session = self._sessions.get(user_id)
        if session is not None and conversation_id:
            session.active_conversation_id = conversation_id

    def pop_utterances(self, user_id: str) -> list:
        session = self._sessions.get(user_id)
        if session is None:
            return []
        utterances, session.ai_utterances = session.ai_utterances, []
        return utterances

    def note_tool_activity(self, user_id: str, tool_calls: list[dict]):
        session = self._sessions.get(user_id)
        if session is not None:
            session.active_tool_context = self._describe_tool_activity(tool_calls)

    def clear_tool_activity(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is not None:
            session.active_tool_context = ""

    async def _build_turn_context(self, session: VoiceSession, current_text_override: str | None = None) -> str:
        conversation_id = session.active_conversation_id
        if not conversation_id:
            return current_text_override or ""
        try:
            async with async_session_maker() as db:
                return await build_context_text(
                    conversation_id,
                    db,
                    settings.CONTEXT_MESSAGE_WINDOW,
                    current_text_override=current_text_override,
                )
        except (OSError, ValueError, RuntimeError) as e:
            logger.warning("voice context build failed: %s", e)
            return current_text_override or ""

    @staticmethod
    def _describe_tool_activity(tool_calls: list[dict]) -> str:
        names = [c.get("name", "") for c in tool_calls if c.get("name")]
        if not names:
            return ""
        labels = []
        for name in names:
            if name in {"query_metrics", "query_metric_types", "query_metric_anomalies", "query_metric_norms"}:
                labels.append("checking your health metrics")
            elif name in {"query_documents", "show_app_view", "refresh_document"}:
                labels.append("looking through your health documents")
            elif name in {"query_tracked", "manage_tracked"}:
                labels.append("checking your supplements, medications and conditions")
            elif name == "query_entity_research":
                labels.append("checking the health research")
            elif name in {"integrations_gmail", "integrations_drive", "integrations_calendar", "integrations_wearable"}:
                labels.append("checking your connected data")
            elif name == "show_visual":
                labels.append("preparing the visual")
            elif name in {"query_memories", "query_chat_history"}:
                labels.append("checking the conversation context")
            elif name in {"generate_report", "query_insights", "query_reports", "generate_insight"}:
                labels.append("pulling together your analysis")
            elif name in {"query_profile_gaps", "get_user_profile"}:
                labels.append("checking your profile context")
            else:
                labels.append("working through the request")
        deduped = list(dict.fromkeys(labels))
        return ", ".join(deduped[:2])

    def _enter_live(self, session: VoiceSession):
        self.tts.block_low_priority(session.user_id)
        spawn(self.tts.abort_low_priority())

    def _leave_live(self, session: VoiceSession):
        self.tts.widen_turn(session.user_id)
        self.tts.allow_low_priority(session.user_id)

    @contextlib.contextmanager
    def _track_streaming(self, session: VoiceSession):
        session.streaming_count += 1
        try:
            yield
        finally:
            session.streaming_count -= 1

    @staticmethod
    def _mark_audio_queued(session: VoiceSession, duration_s: float):
        start = max(time.time(), session.audio_busy_until)
        session.audio_busy_until = start + max(0.0, duration_s)

    async def _send_stream_event(self, session: VoiceSession, event: dict):
        handler = session.on_stream_event
        if handler is None:
            return
        try:
            await handler(event)
        except _EMIT_ERRORS as e:
            logger.error("stream handler failed: %s", e)

    async def _start_stream(self, session: VoiceSession, stream_id: str, sample_rate: int):
        await self._send_stream_event(session, {
            "type": "start", "stream_id": stream_id, "sample_rate": sample_rate, "channels": session.channels,
        })

    async def _end_stream(self, session: VoiceSession, stream_id: str):
        await self._send_stream_event(session, {"type": "end", "stream_id": stream_id})

    async def _emit_audio(self, session: VoiceSession, stream_id: str, pcm_bytes: bytes, sample_rate: int):
        if session.on_stream_event is None or not stream_id or not pcm_bytes:
            return
        duration_s = len(pcm_bytes) / (sample_rate * 2)
        if session.room_tone is not None:
            pcm_bytes = session.room_tone.mix_pcm(pcm_bytes, 1)
        if session.spatial is not None:
            pcm_bytes = session.spatial.process(pcm_bytes)
        await self._send_stream_event(session, {
            "type": "chunk", "stream_id": stream_id, "data": pcm_bytes,
            "sample_rate": sample_rate, "channels": session.channels,
        })
        self._mark_audio_queued(session, duration_s)

    def _mark_turn_audible(self, session: VoiceSession):
        if session.streaming_response_open and not session.turn_audible:
            session.turn_audible = True
            self.tts.widen_turn(session.user_id)

    async def _stream_cached_audio(self, session: VoiceSession, file_path, stream_id=None):
        try:
            pcm_array, sample_rate = await asyncio.to_thread(
                sf.read, file_path, dtype='int16', always_2d=False
            )
        except (OSError, RuntimeError, ValueError) as e:
            logger.warning("Unreadable cached audio file %s: %s", file_path, e)
            return False
        pcm = pcm_array.tobytes()

        own_stream = stream_id is None
        if own_stream:
            stream_id = uuid.uuid4().hex[:8]
            await self._start_stream(session, stream_id, sample_rate)
        chunk_size = settings.VOICE_AUDIO_CHUNK_SIZE
        for offset in range(0, len(pcm), chunk_size):
            await self._emit_audio(session, stream_id, pcm[offset:offset + chunk_size], sample_rate)
        if own_stream:
            await self._end_stream(session, stream_id)
        return True

    async def _lookup_cached(self, user_id, domain, query_text, bg_query=None):
        cache_key = query_text or uuid.uuid4().hex
        matches = await self.vector.query(cache_key, domain=domain, threshold=0.0, force_best=True)
        refresh_key = bg_query if bg_query is not None else query_text

        if matches:
            eligible = self.gate.filter_eligible(matches, user_id)
            if not eligible:
                self._schedule_refresh(domain, refresh_key)
                return None
            eligible.sort(key=lambda r: (-r[3], r[5] or "", r[6] if r[6] is not None else 0))
            fname, _, description, sim, emoji, _seq_group, _seq_idx = eligible[0]
            self.gate.mark_played(fname, user_id)
            if sim < settings.TTS_CACHE_SIMILARITY_THRESHOLD:
                self._schedule_refresh(domain, refresh_key)
            return fname, description, sim, emoji

        self._schedule_refresh(domain, refresh_key)
        return None

    def _schedule_refresh(self, domain, query_text):
        if domain == "prelude":
            spawn(self._generate_prelude())
        elif domain == "paralanguage":
            if settings.VOICE_GENERATE_PARA_FOR_CACHE:
                spawn(self._cache_paralanguage(query_text))
        else:
            spawn(self._gen_low_prio_background(domain, query_text))

    async def _play_cached(self, session: VoiceSession, domain, query_text="", bg_query=None, proximity=None,
                           stream_id=None):
        if proximity is not None and session.spatial is not None:
            session.spatial.set_target_mix(proximity)
        for _ in range(3):
            result = await self._lookup_cached(session.user_id, domain, query_text, bg_query=bg_query)
            if not result or session.on_stream_event is None:
                return
            fname = result[0]
            file_path = os.path.join(AUDIO_DIRS[domain], fname)
            with self._track_streaming(session):
                ok = await self._stream_cached_audio(session, file_path, stream_id)
            if ok:
                return
            await asyncio.to_thread(self.vector.delete_embedding, fname, domain)

    async def _generate_prelude(self):
        brain = get_instance("brain")
        async with self._bg_gen_sem:
            try:
                await self.tts.wait_for_low_priority()
                common_outputs = await asyncio.to_thread(self.vector.get_common_generated_responses, "prelude")
                text = await brain.generate_prelude_prompt(common_outputs=common_outputs) if brain else ""
                prompt = (text or random.choice(settings.VOICE_PRELUDE_FALLBACK_PROMPTS)).strip()
                if prompt:
                    await self.tts.generate(
                        prompt,
                        "prelude",
                        title=settings.VOICE_DOMAIN_FALLBACK_TITLES.get("prelude", "pre-speech filler"),
                        description=prompt,
                        priority="low",
                    )
            except (OSError, ValueError, RuntimeError):
                pass

    async def _interlude_monitor(self):
        while True:
            await asyncio.sleep(settings.VOICE_INTERLUDE_MONITOR_INTERVAL)
            if not settings.VOICE_PLAY_RANDOM_IDLE_SOUND:
                continue
            now = time.time()
            for session in list(self._sessions.values()):
                if not self._interlude_due(session, now):
                    continue
                session.interlude_in_flight = True
                if self._track(session, self._play_interlude(session)) is None:
                    session.interlude_in_flight = False

    @staticmethod
    def _interlude_due(session: VoiceSession, now: float) -> bool:
        if not session.active or not session.waiting_on_response or session.streaming_count > 0:
            return False
        if not session.sentence_queue.empty() or session.interlude_in_flight:
            return False
        if 0 < settings.VOICE_INTERLUDE_MAX_PER_TURN <= session.turn_interlude_count:
            return False
        return now >= session.audio_busy_until + settings.VOICE_INTERLUDE_SILENCE_THRESHOLD

    async def _play_interlude(self, session: VoiceSession):
        try:
            query_text = await self._build_interlude_query(session)
            await self._play_low_prio(session, "interlude", query_text)
            session.turn_interlude_count += 1
        finally:
            session.interlude_in_flight = False

    async def _build_interlude_query(self, session: VoiceSession) -> str:
        context_text = await self._build_turn_context(session)
        if not context_text:
            context_text = session.last_user_text or "thinking"
        if session.active_tool_context:
            return f"User asked:\n{context_text}\nTool activity: {session.active_tool_context}"
        return context_text

    async def _cache_paralanguage(self, para_tag):
        brain = get_instance("brain")
        if brain is None:
            return
        async with self._bg_gen_sem:
            try:
                await self.tts.wait_for_low_priority()
                res = await brain.generate_paralanguage_prompt(para_tag)
                if res:
                    emoji = ""
                    prompt = res
                    m = re.match(r"EMOJI:(.+?)\s+PROMPT:(.+)", res)
                    if m:
                        emoji = m.group(1).strip()
                        prompt = m.group(2).strip()
                    logger.para("~%s~ -> generating prompt: %s", para_tag, logger.preview(prompt, limit=40))
                    await self.tts.generate(prompt, "paralanguage", title=para_tag, description=prompt, priority="low", emoji=emoji)
                else:
                    logger.para("~%s~ -> brain returned empty", para_tag)
            except (OSError, ValueError, RuntimeError) as e:
                logger.error("_cache_paralanguage failed for %s: %s", para_tag, e)

    async def _handle_sentence(self, session: VoiceSession, clean, proximity, para_tags, prev_gate, my_gate,
                               next_proximity=None, breath_context=None):
        try:
            if clean == '__BREATH__':
                breath_lookup = asyncio.create_task(
                    self._lookup_cached(session.user_id, 'breath', breath_context or "")
                )
                await prev_gate.wait()
                logger.breath("between sentences")
                breath_result = await breath_lookup
                if breath_result and session.on_stream_event is not None:
                    fname = breath_result[0]
                    file_path = os.path.join(AUDIO_DIRS['breath'], fname)
                    with self._track_streaming(session):
                        ok = await self._stream_cached_audio(session, file_path, session.tts_stream_id)
                    if not ok:
                        await asyncio.to_thread(self.vector.delete_embedding, fname, 'breath')
                my_gate.set()
                return

            if session.spatial is not None and clean:
                session.spatial.set_target_mix(proximity, next_mix=next_proximity, duration_hint=len(clean) / 15)

            tts_domain = session.current_domain
            tts_job = None
            tts_matches = None
            if clean:
                tts_matches = await self.vector.query(clean, domain=tts_domain, threshold=settings.TTS_SIMILARITY_THRESHOLD)
                if tts_matches:
                    eligible = self.gate.filter_eligible(tts_matches, session.user_id)
                    if eligible:
                        top_sim = eligible[0][3]
                        pool = [r for r in eligible if abs(r[3] - top_sim) < 0.01]
                        tts_matches = [random.choice(pool)]
                        self.gate.mark_played(tts_matches[0][0], session.user_id)
                    else:
                        tts_matches = None
                if not tts_matches:
                    logger.tts("%s -> generating", logger.preview(clean, limit=120))
                    tts_job = await self.tts.generate(clean, tts_domain, description=clean, priority="high",
                                                      owner=session.user_id)

            await prev_gate.wait()

            for tag, tag_prox in para_tags:
                await self._play_cached(session, 'paralanguage', tag, proximity=tag_prox, stream_id=session.tts_stream_id)

            if clean:
                if tts_matches:
                    fname = tts_matches[0][0]
                    logger.tts("%s -> cached", logger.preview(clean, limit=120))
                    file_path = os.path.join(AUDIO_DIRS[tts_domain], fname)
                    cache_ok = True
                    if session.on_stream_event is not None:
                        self._mark_turn_audible(session)
                        with self._track_streaming(session):
                            cache_ok = await self._stream_into_response(
                                session, lambda sid: self._stream_cached_audio(session, file_path, sid))
                    if not cache_ok:
                        await asyncio.to_thread(self.vector.delete_embedding, fname, tts_domain)
                        tts_matches = None
                if not tts_matches and not tts_job and session.on_stream_event is not None:
                    logger.tts("%s -> generating (fallback)", logger.preview(clean, limit=120))
                    tts_job = await self.tts.generate(clean, tts_domain, description=clean, priority="high",
                                                      owner=session.user_id)
                if tts_job and session.on_stream_event is not None:
                    with self._track_streaming(session):
                        await self._stream_into_response(session, lambda sid: self._drain_job(session, tts_job, sid))

        except (OSError, ValueError, RuntimeError) as e:
            logger.error("_handle_sentence crashed: %s", e)
        finally:
            my_gate.set()

    async def _stream_into_response(self, session: VoiceSession, play):
        session_sid = session.tts_stream_id
        if session_sid:
            return await play(session_sid)
        stream_id = uuid.uuid4().hex[:8]
        await self._start_stream(session, stream_id, settings.TTS_SAMPLE_RATE)
        ok = await play(stream_id)
        await self._end_stream(session, stream_id)
        return ok

    async def _drain_job(self, session: VoiceSession, job, stream_id):
        acc = bytearray()
        t_drain_start = time.time()
        t_acc_start = None
        total_bytes = 0
        max_acc_s = settings.VOICE_TTS_FLUSH_MS / 1000

        while True:
            try:
                chunk = await asyncio.wait_for(job.queue.get(), timeout=0.02)
            except asyncio.TimeoutError:
                if acc and t_acc_start and (time.time() - t_acc_start) > max_acc_s:
                    await self._emit_audio(session, stream_id, bytes(acc), job.sample_rate)
                    acc.clear()
                    t_acc_start = None
                if job.finished and acc:
                    await self._emit_audio(session, stream_id, bytes(acc), job.sample_rate)
                    acc.clear()
                continue
            if chunk is None:
                if acc:
                    await self._emit_audio(session, stream_id, bytes(acc), job.sample_rate)
                break
            total_bytes += len(chunk)
            if total_bytes == len(chunk):
                self._mark_turn_audible(session)
            if t_acc_start is None:
                t_acc_start = time.time()
                logger.stream("drain start dt=%.0fms sid=%s", (time.time() - t_drain_start) * 1000, stream_id)
            acc.extend(chunk)
            if len(acc) >= settings.VOICE_AUDIO_CHUNK_SIZE:
                await self._emit_audio(session, stream_id, bytes(acc), job.sample_rate)
                acc.clear()
                t_acc_start = None

        dt_total = (time.time() - t_drain_start) * 1000
        audio_dur = total_bytes / (settings.TTS_SAMPLE_RATE * 2)
        rate = audio_dur / (dt_total / 1000) if dt_total > 0 else 0
        logger.stream("drain done %.1fs dt=%.0fms (%.1fx) sid=%s", audio_dur, dt_total, rate, stream_id)
        return True

    async def _sentence_worker(self, session: VoiceSession):
        while True:
            gate = asyncio.Event()
            gate.set()
            while True:
                item = await session.sentence_queue.get()
                if item is None:
                    session.sentence_queue.task_done()
                    break
                clean, proximity, para_tags, next_proximity, breath_context = item
                next_gate = asyncio.Event()
                task = asyncio.create_task(self._handle_sentence(
                    session, clean, proximity, para_tags, gate, next_gate, next_proximity, breath_context))
                session.sentence_tasks.add(task)
                task.add_done_callback(session.sentence_tasks.discard)
                task.add_done_callback(lambda _t, g=next_gate: g.set())
                session.sentence_final_gate = next_gate
                gate = next_gate
                session.sentence_queue.task_done()

    @staticmethod
    def _cancel_active_sentences(session: VoiceSession):
        for task in list(session.sentence_tasks):
            if not task.done():
                task.cancel()
        session.sentence_tasks.clear()
        while True:
            try:
                session.sentence_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                session.sentence_queue.task_done()

    async def begin_chat_tts_stream(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is None or session.on_stream_event is None:
            logger.error("begin_chat_tts_stream: no voice session for user %s", user_id)
            return False
        if session.streaming_response_open:
            return True
        if session.last_transcript_at is not None:
            logger.latency("voice brain-to-tts dispatch user=%s dt=%.0fms", user_id,
                           (time.time() - session.last_transcript_at) * 1000)
        await session.streaming_sem.acquire()
        try:
            session.active = True
            session.current_domain = "tts"
            session.waiting_on_response = False
            session.active_tool_context = ""
            session.sentence_final_gate = None
            self._cancel_active_sentences(session)
            self._enter_live(session)
            self.tts.open_turn(user_id)

            session.tts_stream_id = uuid.uuid4().hex[:8]
            session.stream_t_session_start = time.time()
            session.streaming_response_open = True
            session.turn_audible = False
            session.stream_last_clean = None
            session.stream_last_proximity = None

            await self._start_stream(session, session.tts_stream_id, settings.TTS_SAMPLE_RATE)
            logger.stream("session start sid=%s user=%s", session.tts_stream_id, user_id)
            if not session.prelude_played:
                logger.prelude("turn start")
                await self._play_cached(session, 'prelude', stream_id=session.tts_stream_id)
            session.prelude_played = False
            return True
        except _EMIT_ERRORS:
            if session.streaming_response_open:
                session.close_response()
            else:
                session.streaming_sem.release()
            self._leave_live(session)
            raise

    async def queue_chat_tts_fragment(self, user_id: str, text: str):
        session = self._sessions.get(user_id)
        if session is None or not session.streaming_response_open or not text:
            return
        entries = split_tts_units(text, settings.VOICE_DEFAULT_MIC_PROXIMITY)
        queued = []
        for clean, proximity, para_tags in entries:
            if session.stream_last_clean and clean:
                prev_prox = session.stream_last_proximity or proximity
                queued.append(('__BREATH__', (prev_prox + proximity) / 2, [], session.stream_last_clean))
            queued.append((clean, proximity, para_tags, None))
            if clean:
                session.stream_last_clean = clean
                session.stream_last_proximity = proximity
                session.last_tts_text = clean

        for i, (clean, proximity, para_tags, breath_context) in enumerate(queued):
            next_proximity = queued[i + 1][1] if i + 1 < len(queued) else None
            await session.sentence_queue.put((clean, proximity, para_tags, next_proximity, breath_context))
            if clean == '__BREATH__':
                logger.breath("between sentences")
            elif clean:
                tag_names = [t for t, _p in para_tags]
                meta_suffix = f" + {tag_names}" if tag_names else ""
                logger.tts("%s prox=%s%s", logger.preview(clean, limit=120), proximity, meta_suffix)
            else:
                logger.para("%s", [t for t, _p in para_tags])

    async def finish_chat_tts_stream(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is None or not session.streaming_response_open:
            return
        try:
            await session.sentence_queue.put(None)
            await session.sentence_queue.join()
            if session.sentence_final_gate:
                await session.sentence_final_gate.wait()
            session_sid = session.tts_stream_id
            if session_sid:
                await self._end_stream(session, session_sid)
            logger.stream("session done sid=%s dt=%.0fms", session_sid,
                          (time.time() - session.stream_t_session_start) * 1000)
        finally:
            if session.streaming_response_open:
                session.close_response()
                session.active = False
                session.waiting_on_response = False
                session.active_tool_context = ""
                session.audio_busy_until = time.time()
                self._leave_live(session)
        await self._emit_session_end(session)

    def feed_pcm(self, user_id: str, pcm_bytes: bytes):
        session = self._sessions.get(user_id)
        if session is None or session.audio_buffer is None:
            return
        buf = session.audio_buffer
        if len(buf) + len(pcm_bytes) > settings.VOICE_MAX_AUDIO_BUFFER_BYTES:
            buf.clear()
        buf.extend(pcm_bytes)
        stt_service = get_instance("transcription")
        if stt_service is not None and session.vad is not None:
            stt_service.feed_raw_audio(session.vad, pcm_bytes)

    def _track(self, session: VoiceSession, coro):
        if len(session.tasks) >= settings.VOICE_MAX_TASKS_PER_USER:
            coro.close()
            return None
        task = asyncio.create_task(coro)
        session.tasks.add(task)
        task.add_done_callback(session.tasks.discard)
        return task

    @staticmethod
    def _cancel_tasks(session: VoiceSession):
        for task in list(session.tasks):
            if not task.done():
                task.cancel()

    async def _push_message(self, session: VoiceSession, text: str):
        handler = session.on_json_message
        if handler is None:
            return
        try:
            content = await self.vector.render_paralanguage_emojis(text)
            await handler({
                "type": "voice_chat_message",
                "id": uuid.uuid4().hex,
                "role": "assistant",
                "content": content,
                "merge": False,
            })
        except (OSError, RuntimeError):
            pass

    async def _send_json(self, session: VoiceSession, data: dict):
        handler = session.on_json_message
        if handler is None:
            return
        try:
            await handler(data)
        except (OSError, RuntimeError):
            pass

    def handle_voice_start(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is None:
            return
        session.audio_buffer = bytearray()
        session.realtime_text_parts = []
        stt_service = get_instance("transcription")
        if stt_service is None:
            return
        if session.vad is None:
            session.vad = stt_service.open_stream()
        session.vad.reset()
        loop = asyncio.get_running_loop()
        session.vad.on_chunk = lambda chunk: asyncio.run_coroutine_threadsafe(self._on_vad_chunk(session, chunk), loop)

    async def handle_voice_end(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is None:
            return
        audio_bytes = bytes(session.audio_buffer or b"")
        session.audio_buffer = None
        if session.vad is not None:
            session.vad.on_chunk = None
        self._cancel_tasks(session)

        if not audio_bytes:
            session.active = False
            session.waiting_on_response = False
            return

        self._enter_live(session)
        session.active = True
        session.waiting_on_response = True
        session.active_tool_context = ""
        session.interlude_in_flight = False
        session.turn_interlude_count = 0
        session.audio_busy_until = time.time()
        session.prelude_played = True
        logger.prelude("turn start")
        await self._play_cached(session, 'prelude')

        stt_service = get_instance("transcription")
        if stt_service is None:
            await self._send_json(session, {"type": "voice_error", "message": "Voice engine not configured"})
            self._end_waiting(session)
            return

        parts, session.realtime_text_parts = session.realtime_text_parts, []
        fast_text = " ".join(parts).strip()
        if not fast_text:
            try:
                fast_text = await stt_service.transcribe(audio_bytes, mode="realtime")
            except (OSError, ValueError, RuntimeError):
                fast_text = ""

        accurate_task = asyncio.create_task(stt_service.transcribe(audio_bytes, mode="accurate"))
        impulse_task = None
        if fast_text and fast_text.lower() not in ("n/a", "[n/a]"):
            await self._send_json(session, {"type": "voice_transcript", "text": fast_text, "draft": True})
            if fast_text != session.last_impulse_text:
                session.last_impulse_text = fast_text
                impulse_query = await self._build_turn_context(session, current_text_override=fast_text)
                impulse_task = self._track(session, self._play_low_prio(session, "impulse", impulse_query))

        try:
            accurate_text = await accurate_task
        except (OSError, ValueError, RuntimeError):
            accurate_text = fast_text
        if impulse_task is not None:
            await asyncio.wait({impulse_task})

        final_text = accurate_text or fast_text
        if final_text:
            session.last_user_text = final_text
            session.last_transcript_at = time.time()
            logger.transcript("%s", logger.preview(final_text, limit=400))
            await self._send_json(session, {"type": "voice_transcript", "text": final_text})
        else:
            self._end_waiting(session)

    def _end_waiting(self, session: VoiceSession):
        session.active = False
        session.waiting_on_response = False
        if not session.streaming_response_open:
            self._leave_live(session)

    async def handle_interrupt(self, user_id: str):
        session = self._sessions.get(user_id)
        if session is None:
            return
        was_active = session.active
        self._cancel_tasks(session)
        self._cancel_active_sentences(session)
        await self.tts.abort_owner(user_id)
        session.last_impulse_text = None
        session.ai_utterances = []
        session.active = False
        session.waiting_on_response = False
        session.active_tool_context = ""
        session.audio_busy_until = time.time()

        if session.streaming_response_open:
            session.close_response()
            await self._emit_session_end(session)
        self._leave_live(session)

        if was_active:
            last_text, session.last_tts_text = session.last_tts_text, None
            if last_text:
                first_sentence = re.split(r'[.!?]', last_text)[0].strip()
                if first_sentence:
                    self._track(session, self._send_interrupt_reaction(session, first_sentence))

    async def _on_vad_chunk(self, session: VoiceSession, chunk):
        if self._sessions.get(session.user_id) is not session:
            return
        now = time.time()
        if now - session.last_interject_time < settings.VOICE_INTERJECTION_COOLDOWN:
            return
        stt_service = get_instance("transcription")
        if stt_service is None:
            return
        try:
            text = await stt_service.transcribe(chunk, mode="realtime")
        except (ValueError, RuntimeError, OSError):
            return
        if not text or text.lower() in ("n/a", "[n/a]", ""):
            return
        logger.interject("%s", logger.preview(text, limit=200))
        session.last_interject_time = now
        session.realtime_text_parts.append(text)
        self._track(session, self._play_low_prio(session, "interject", text))

    async def _emit_session_end(self, session: VoiceSession):
        await self._send_json(session, {"type": "tts_session_end"})

    async def _play_low_prio(self, session: VoiceSession, domain, query_text):
        for _ in range(3):
            result = await self._lookup_cached(session.user_id, domain, query_text)
            if result is None:
                logger.info("%s: %s -> miss or cooldown", domain, logger.preview(query_text, limit=60))
                return
            fname, description, sim, _emoji = result
            if description.upper() == "SILENCE":
                logger.info("%s: %s -> SILENCE (sim=%.2f)", domain, logger.preview(query_text, limit=60), sim)
                return
            logger.info("%s: %s (cache sim=%.2f)", domain, logger.preview(description, limit=200), sim)
            session.ai_utterances.append(description)
            await self._push_message(session, description)
            if session.on_stream_event is None:
                return
            file_path = os.path.join(AUDIO_DIRS[domain], fname)
            with self._track_streaming(session):
                ok = await self._stream_cached_audio(session, file_path)
            if ok:
                return
            await asyncio.to_thread(self.vector.delete_embedding, fname, domain)

    async def _send_interrupt_reaction(self, session: VoiceSession, text):
        await self._play_low_prio(session, "interrupt", text)
        await self._emit_session_end(session)

    async def _gen_low_prio_background(self, domain, query_text):
        brain = get_instance("brain")
        if brain is None:
            return
        async with self._bg_gen_sem:
            try:
                await self.tts.wait_for_low_priority()
                para_tags_str = await asyncio.to_thread(self.vector.get_random_paralanguage_tags, 10)
                common_outputs = await asyncio.to_thread(self.vector.get_common_generated_responses, domain)
                if domain == "interlude":
                    await self._generate_interlude_sequence(brain, query_text, para_tags_str, common_outputs)
                    return
                if domain == "interject":
                    result = await brain.generate_interjection_prompt(query_text, para_tags_str, common_outputs=common_outputs)
                elif domain == "impulse":
                    result = await brain.generate_impulse_prompt(query_text, para_tags_str, common_outputs=common_outputs)
                elif domain == "interrupt":
                    result = await brain.generate_interrupt_prompt(query_text, para_tags_str, common_outputs=common_outputs)
                elif domain == "breath":
                    result = await brain.generate_breath_prompt(query_text, common_outputs=common_outputs)
                else:
                    return
                if result is None:
                    return
                result = result.strip()
                if result.upper() == "SILENCE":
                    await self.tts.generate_silence(domain, title=query_text)
                else:
                    await self.tts.generate(result, domain, title=query_text, description=result, priority="low")
            except (ValueError, RuntimeError, OSError):
                pass

    async def _generate_interlude_sequence(self, brain, query_text, para_tags_str, common_outputs):
        tool_context = ""
        user_context = query_text
        if "\nTool activity:" in query_text:
            user_context, tool_context = query_text.split("\nTool activity:", 1)
            user_context = user_context.replace("User asked:", "").strip()
            tool_context = tool_context.strip()
        sequence_texts = await brain.generate_interlude_sequence(
            user_context,
            para_tags_str,
            tool_context=tool_context,
            common_outputs=common_outputs,
            count=settings.VOICE_INTERLUDE_SEQUENCE_COUNT,
        )
        if not sequence_texts:
            return
        sequence_group = uuid.uuid4().hex[:12]
        logger.info("interlude sequence: generated %d fillers group=%s", len(sequence_texts), sequence_group)
        for idx, text in enumerate(sequence_texts):
            await self.tts.generate(
                text,
                "interlude",
                title=query_text,
                description=text,
                priority="low",
                sequence_group=sequence_group,
                sequence_index=idx,
            )
