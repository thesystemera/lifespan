# Lifespan voice: VoicePipeline orchestrator. Sentence splitter, paralanguage extraction, proximity parsing,
# vector cache lookup, TTS dispatch, gate chain for serial sentence ordering. Streams via _on_stream_event → WebSocket.
import re
import os
import uuid
import random
import time
import asyncio
import contextlib

import soundfile as sf
from core.config import get_settings
from db.database import async_session_maker
from services.chat_history import build_context_text
from services.voice import get_instance
from services.voice.playback_gate import PlaybackGate
from services.voice.text_utils import split_tts_units
from services import logger

settings = get_settings()
AUDIO_DIRS = {name: os.path.join(settings.VOICE_DATA_DIR, "audio", name) for name in settings.VOICE_AUDIO_SUBDIRS}

class VoicePipeline:

    def __init__(self, vector_service, tts_service):
        self.vector = vector_service
        self.tts = tts_service
        self.gate = PlaybackGate()
        self.sentence_queue = asyncio.Queue()
        self._sentence_final_gate = None
        self._turn_start_gate = None
        self._tts_semaphore = asyncio.Semaphore(settings.VOICE_TTS_CONCURRENCY)
        self._bg_gen_sem = asyncio.Semaphore(settings.VOICE_BG_GEN_CONCURRENCY)
        self._worker_task = asyncio.create_task(self.sentence_processor_worker())
        self._interlude_task = asyncio.create_task(self._interlude_monitor())
        self._active = False
        self._active_user_id = None
        self._prelude_played = False
        self._streaming_sem = asyncio.Semaphore(settings.VOICE_STREAMING_CONCURRENCY)
        self._streaming_count = 0
        self._last_audio_sent_at: float = time.time()
        self._last_audio_duration: float = 0.0
        self._audio_busy_until: float = time.time()
        self._last_user_text: str | None = None
        self._waiting_on_response = False
        self._active_tool_context = ""
        self._interlude_in_flight = False
        self._turn_interlude_count = 0
        self._on_stream_event = None
        self._on_json_message = None
        self._sentence_tasks: set[asyncio.Task] = set()
        self._voice_sessions: set[str] = set()
        self._audio_buffers: dict[str, bytearray] = {}
        self._last_impulse_text: dict[str, str] = {}
        self._last_tts_text: dict[str, str] = {}
        self._ai_utterances: dict[str, list] = {}
        self._realtime_text_parts: dict[str, list] = {}
        self._last_interject_time: dict[str, float] = {}
        self._last_transcript_at: dict[str, float] = {}
        self._active_conversation_id: dict[str, str] = {}
        self._tts_tasks: set[asyncio.Task] = set()
        self._user_tts_tasks: dict[str, set[asyncio.Task]] = {}
        self._tts_stream_id: str | None = None
        self._streaming_response_open = False
        self._stream_last_clean: str | None = None
        self._stream_last_proximity: float | None = None
        self._stream_t_session_start = 0.0
        self._last_chunk_at: float = time.time()

    def set_stream_handler(self, handler):
        self._on_stream_event = handler

    def set_json_handler(self, handler):
        self._on_json_message = handler

    def is_connected(self, user_id: str) -> bool:
        return user_id in self._voice_sessions

    def set_active_conversation(self, user_id: str, conversation_id: str):
        if user_id and conversation_id:
            self._active_conversation_id[user_id] = conversation_id

    async def _build_turn_context(self, user_id: str | None, current_text_override: str | None = None) -> str:
        conversation_id = self._active_conversation_id.get(user_id) if user_id else None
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

    def pop_utterances(self, user_id: str) -> list:
        return self._ai_utterances.pop(user_id, [])

    def note_tool_activity(self, tool_calls: list[dict]):
        self._active_tool_context = self._describe_tool_activity(tool_calls)

    def clear_tool_activity(self):
        self._active_tool_context = ""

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
            elif name in {"query_supplements", "manage_supplement"}:
                labels.append("checking your supplement stack")
            elif name == "manage_medication":
                labels.append("checking your medication list")
            elif name == "manage_diagnosis":
                labels.append("checking your diagnoses")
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

    async def play_prelude(self, user_id=None):
        self._active_user_id = user_id
        self._prelude_played = True
        logger.prelude("turn start")
        await self._play_cached('prelude')

    @contextlib.contextmanager
    def _track_streaming(self):
        self._streaming_count += 1
        try:
            yield
        finally:
            self._streaming_count -= 1

    def _mark_audio_queued(self, duration_s: float):
        now = time.time()
        start = max(now, self._audio_busy_until)
        self._audio_busy_until = start + max(0.0, duration_s)
        self._last_audio_sent_at = now
        self._last_audio_duration = max(0.0, self._audio_busy_until - now)

    async def _stream_cached_audio(self, file_path, stream_id=None):
        if not os.path.exists(file_path):
            logger.warning("Missing cached audio file: %s", file_path)
            return False
        pcm_array, sample_rate = await asyncio.to_thread(
            sf.read, file_path, dtype='int16', always_2d=False
        )
        pcm = pcm_array.tobytes()

        own_stream = stream_id is None
        if own_stream:
            stream_id = uuid.uuid4().hex[:8]
            if self._on_stream_event:
                await self._on_stream_event({"type": "start", "stream_id": stream_id, "sample_rate": sample_rate})
        chunk_size = settings.VOICE_AUDIO_CHUNK_SIZE
        for offset in range(0, len(pcm), chunk_size):
            if self._on_stream_event:
                chunk_data = pcm[offset:offset + chunk_size]
                await self._on_stream_event({
                    "type": "chunk", "stream_id": stream_id,
                    "data": chunk_data,
                    "sample_rate": sample_rate,
                })
                self._mark_audio_queued(len(chunk_data) / (sample_rate * 2))
        if own_stream and self._on_stream_event:
            await self._on_stream_event({"type": "end", "stream_id": stream_id})
        return True

    async def _lookup_cached(self, domain, query_text, bg_query=None):
        cache_key = query_text or uuid.uuid4().hex
        matches = await self.vector.query(cache_key, domain=domain, threshold=0.0, force_best=True)
        refresh_key = bg_query if bg_query is not None else query_text

        if matches:
            eligible = self.gate.filter_eligible(matches, self._active_user_id)
            if not eligible:
                self._schedule_refresh(domain, refresh_key)
                return None
            eligible.sort(key=lambda r: (-r[3], r[5] or "", r[6] if r[6] is not None else 0))
            fname, _, description, sim, emoji, _seq_group, _seq_idx = eligible[0]
            self.gate.mark_played(fname, self._active_user_id)
            if sim < settings.TTS_CACHE_SIMILARITY_THRESHOLD:
                self._schedule_refresh(domain, refresh_key)
            return fname, description, sim, emoji

        self._schedule_refresh(domain, refresh_key)
        return None

    def _schedule_refresh(self, domain, query_text):
        if domain == "prelude":
            asyncio.create_task(self._generate_prelude())
        elif domain == "paralanguage":
            if settings.VOICE_GENERATE_PARA_FOR_CACHE:
                asyncio.create_task(self._cache_paralanguage(query_text))
        else:
            asyncio.create_task(self._gen_low_prio_background(domain, query_text))

    async def _wait_for_background_voice_slot(self):
        await self.tts.wait_for_low_priority()

    async def _play_cached(self, domain, query_text="", bg_query=None, proximity=None, stream_id=None):
        if proximity is not None:
            spatial_proc = get_instance("spatial")
            if spatial_proc:
                spatial_proc.set_target_mix(proximity)
        for _ in range(3):
            result = await self._lookup_cached(domain, query_text, bg_query=bg_query)
            if not result or not self._on_stream_event:
                return
            fname = result[0]
            file_path = os.path.join(AUDIO_DIRS[domain], fname)
            with self._track_streaming():
                ok = await self._stream_cached_audio(file_path, stream_id)
            if ok:
                return
            self.vector.delete_embedding(fname, domain)

    async def _generate_prelude(self):
        brain = get_instance("brain")
        async with self._bg_gen_sem:
            try:
                await self._wait_for_background_voice_slot()
                common_outputs = self.vector.get_common_generated_responses("prelude")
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
            if not self._active or not self._waiting_on_response or self._streaming_count > 0:
                continue
            if not self.sentence_queue.empty():
                continue
            if self._interlude_in_flight:
                continue
            now = time.time()
            if 0 < settings.VOICE_INTERLUDE_MAX_PER_TURN <= self._turn_interlude_count:
                continue
            audio_end = self._audio_busy_until
            if now < audio_end + settings.VOICE_INTERLUDE_SILENCE_THRESHOLD:
                continue

            query_text = await self._build_interlude_query()
            self._interlude_in_flight = True
            try:
                await self._play_low_prio("interlude", query_text, self._active_user_id)
                self._turn_interlude_count += 1
            finally:
                self._interlude_in_flight = False

    async def _build_interlude_query(self) -> str:
        context_text = await self._build_turn_context(self._active_user_id)
        if not context_text:
            context_text = self._last_user_text or "thinking"
        if self._active_tool_context:
            return f"User asked:\n{context_text}\nTool activity: {self._active_tool_context}"
        return context_text

    async def _cache_paralanguage(self, para_tag):
        brain = get_instance("brain")
        if brain is None:
            return
        async with self._bg_gen_sem:
            try:
                await self._wait_for_background_voice_slot()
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

    async def _handle_sentence(self, clean, proximity, para_tags, prev_gate, my_gate, next_proximity=None, breath_context=None):
        try:
            if clean == '__BREATH__':
                breath_lookup = asyncio.create_task(
                    self._lookup_cached('breath', breath_context or "")
                )
                await prev_gate.wait()
                logger.breath("between sentences")
                breath_result = await breath_lookup
                if breath_result and self._on_stream_event:
                    fname = breath_result[0]
                    file_path = os.path.join(AUDIO_DIRS['breath'], fname)
                    with self._track_streaming():
                        ok = await self._stream_cached_audio(file_path, self._tts_stream_id)
                    if not ok:
                        self.vector.delete_embedding(fname, 'breath')
                my_gate.set()
                return

            spatial_proc = get_instance("spatial")
            if spatial_proc and clean:
                duration_hint = len(clean) / 15 if clean else None
                spatial_proc.set_target_mix(proximity, next_mix=next_proximity, duration_hint=duration_hint)

            tts_domain = self._current_domain
            tts_task = asyncio.create_task(
                self.vector.query(clean, domain=tts_domain, threshold=settings.TTS_SIMILARITY_THRESHOLD)
            ) if clean else None

            tts_job = None
            tts_matches = None
            if tts_task:
                tts_matches = await tts_task
                if tts_matches:
                    eligible = self.gate.filter_eligible(tts_matches, self._active_user_id)
                    if eligible:
                        top_sim = eligible[0][3]
                        pool = [r for r in eligible if abs(r[3] - top_sim) < 0.01]
                        tts_matches = [random.choice(pool)]
                        self.gate.mark_played(tts_matches[0][0], self._active_user_id)
                    else:
                        tts_matches = None
                if not tts_matches:
                    logger.tts("%s -> generating", logger.preview(clean, limit=120))
                    async with self._tts_semaphore:
                        tts_job = await self.tts.generate(clean, tts_domain, description=clean, priority="high")

            await prev_gate.wait()

            for tag, tag_prox in para_tags:
                await self._play_cached('paralanguage', tag, proximity=tag_prox, stream_id=self._tts_stream_id)

            if clean:
                session_sid = self._tts_stream_id
                if tts_matches:
                    fname, _, m_description, m_sim, _, _, _ = tts_matches[0]
                    logger.tts("%s -> cached", logger.preview(clean, limit=120))
                    file_path = os.path.join(AUDIO_DIRS[tts_domain], fname)
                    cache_ok = True
                    if self._on_stream_event:
                        with self._track_streaming():
                            if session_sid:
                                cache_ok = await self._stream_cached_audio(file_path, session_sid)
                            else:
                                stream_id = uuid.uuid4().hex[:8]
                                await self._on_stream_event({"type": "start", "stream_id": stream_id, "sample_rate": settings.TTS_SAMPLE_RATE})
                                cache_ok = await self._stream_cached_audio(file_path, stream_id)
                                if cache_ok:
                                    await self._on_stream_event({"type": "end", "stream_id": stream_id})
                    if not cache_ok:
                        self.vector.delete_embedding(fname, tts_domain)
                        tts_matches = None
                if not tts_matches and not tts_job and self._on_stream_event:
                    logger.tts("%s -> generating (fallback)", logger.preview(clean, limit=120))
                    async with self._tts_semaphore:
                        tts_job = await self.tts.generate(clean, tts_domain, description=clean, priority="high")
                if tts_job and self._on_stream_event:
                    with self._track_streaming():
                        if session_sid:
                            await self._drain_job(tts_job, session_sid)
                        else:
                            stream_id = uuid.uuid4().hex[:8]
                            await self._on_stream_event({"type": "start", "stream_id": stream_id, "sample_rate": settings.TTS_SAMPLE_RATE})
                            await self._drain_job(tts_job, stream_id)
                            await self._on_stream_event({"type": "end", "stream_id": stream_id})

        except (OSError, ValueError, RuntimeError) as e:
            logger.error("_handle_sentence crashed: %s", e)
        finally:
            my_gate.set()

    async def _drain_job(self, job, stream_id=None):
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
                    await self._emit_chunk(bytes(acc), job.sample_rate, stream_id)
                    acc.clear()
                    t_acc_start = None
                if job.finished and acc:
                    await self._emit_chunk(bytes(acc), job.sample_rate, stream_id)
                    acc.clear()
                continue
            if chunk is None:
                if acc:
                    await self._emit_chunk(bytes(acc), job.sample_rate, stream_id)
                break
            total_bytes += len(chunk)
            if t_acc_start is None:
                t_acc_start = time.time()
                dt_first = (time.time() - t_drain_start) * 1000
                logger.stream("drain start dt=%.0fms sid=%s", dt_first, stream_id)
            acc.extend(chunk)
            if len(acc) >= settings.VOICE_AUDIO_CHUNK_SIZE:
                await self._emit_chunk(bytes(acc), job.sample_rate, stream_id)
                acc.clear()
                t_acc_start = None

        dt_total = (time.time() - t_drain_start) * 1000
        audio_dur = total_bytes / (settings.TTS_SAMPLE_RATE * 2)
        rate = audio_dur / (dt_total / 1000) if dt_total > 0 else 0
        logger.stream("drain done %.1fs dt=%.0fms (%.1fx) sid=%s", audio_dur, dt_total, rate, stream_id)

    async def _emit_chunk(self, pcm_bytes, sample_rate, stream_id=None):
        if self._on_stream_event and stream_id:
            try:
                await self._on_stream_event({"type": "chunk", "stream_id": stream_id, "data": pcm_bytes, "sample_rate": sample_rate})
                self._mark_audio_queued(len(pcm_bytes) / (sample_rate * 2))
            except (OSError, RuntimeError, ValueError) as e:
                logger.error("stream handler failed: %s", e)

    async def sentence_processor_worker(self):
        while True:
            gate = asyncio.Event()
            gate.set()
            while True:
                item = await self.sentence_queue.get()
                if item is None:
                    self.sentence_queue.task_done()
                    break
                clean, proximity, para_tags, next_proximity = item[0], item[1], item[2], item[3]
                breath_context = item[4] if len(item) > 4 else None
                if self._turn_start_gate is not None:
                    gate = self._turn_start_gate
                    self._turn_start_gate = None
                next_gate = asyncio.Event()
                task = asyncio.create_task(self._handle_sentence(clean, proximity, para_tags, gate, next_gate, next_proximity, breath_context))
                self._sentence_tasks.add(task)
                task.add_done_callback(self._sentence_tasks.discard)
                self._sentence_final_gate = next_gate
                gate = next_gate
                self.sentence_queue.task_done()

    def cancel_active_sentences(self):
        for task in list(self._sentence_tasks):
            if not task.done():
                task.cancel()
        self._sentence_tasks.clear()
        while True:
            try:
                self.sentence_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                self.sentence_queue.task_done()

    async def begin_chat_tts_stream(self, user_id: str):
        if self._streaming_response_open:
            return True
        if not self._on_stream_event:
            logger.error("begin_chat_tts_stream: no stream handler set")
            return False
        transcript_at = self._last_transcript_at.get(user_id)
        if transcript_at is not None:
            logger.latency("voice brain-to-tts dispatch user=%s dt=%.0fms", user_id, (time.time() - transcript_at) * 1000)
        await self._streaming_sem.acquire()
        try:
            self._active = True
            self._current_domain = "tts"
            self._active_user_id = user_id
            self._waiting_on_response = False
            self._active_tool_context = ""
            self._turn_start_gate = None
            self._sentence_final_gate = None
            self.cancel_active_sentences()

            self._tts_stream_id = uuid.uuid4().hex[:8]
            self._stream_t_session_start = time.time()
            self._streaming_response_open = True
            self._stream_last_clean = None
            self._stream_last_proximity = None
            self._last_audio_sent_at = time.time()

            await self._on_stream_event({"type": "start", "stream_id": self._tts_stream_id, "sample_rate": settings.TTS_SAMPLE_RATE})
            logger.stream("session start sid=%s", self._tts_stream_id)
            if not self._prelude_played:
                logger.prelude("turn start")
                await self._play_cached('prelude', stream_id=self._tts_stream_id)
            self._prelude_played = False
            return True
        except (OSError, RuntimeError, ValueError):
            self._streaming_response_open = False
            self._tts_stream_id = None
            self._streaming_sem.release()
            raise

    async def queue_chat_tts_fragment(self, text: str):
        if not self._streaming_response_open or not text:
            return
        entries = split_tts_units(text, settings.VOICE_DEFAULT_MIC_PROXIMITY)
        queued = []
        for clean, proximity, para_tags in entries:
            if self._stream_last_clean and clean:
                prev_prox = self._stream_last_proximity or proximity
                queued.append(('__BREATH__', (prev_prox + proximity) / 2, [], self._stream_last_clean))
            queued.append((clean, proximity, para_tags))
            if clean:
                self._stream_last_clean = clean
                self._stream_last_proximity = proximity
                if self._active_user_id:
                    self._last_tts_text[self._active_user_id] = clean

        for i, item in enumerate(queued):
            clean, proximity, para_tags = item[0], item[1], item[2]
            breath_context = item[3] if len(item) > 3 else None
            next_proximity = queued[i + 1][1] if i + 1 < len(queued) else None
            await self.sentence_queue.put((clean, proximity, para_tags, next_proximity, breath_context))
            if clean == '__BREATH__':
                logger.breath("between sentences")
            elif clean:
                tag_names = [t for t, _p in para_tags]
                meta_suffix = f" + {tag_names}" if tag_names else ""
                logger.tts("%s prox=%s%s", logger.preview(clean, limit=120), proximity, meta_suffix)
            else:
                tag_names = [t for t, _p in para_tags]
                logger.para("%s", tag_names)

    async def finish_chat_tts_stream(self):
        if not self._streaming_response_open:
            return
        try:
            await self.sentence_queue.put(None)
            await self.sentence_queue.join()
            if self._sentence_final_gate:
                await self._sentence_final_gate.wait()
            session_sid = self._tts_stream_id
            if self._on_stream_event and session_sid:
                await self._on_stream_event({"type": "end", "stream_id": session_sid})
            dt_session = (time.time() - self._stream_t_session_start) * 1000
            logger.stream("session done sid=%s dt=%.0fms", session_sid, dt_session)
        finally:
            if self._streaming_response_open:
                self._tts_stream_id = None
                self._streaming_response_open = False
                self._stream_last_clean = None
                self._stream_last_proximity = None
                self._active = False
                self._waiting_on_response = False
                self._active_tool_context = ""
                self._audio_busy_until = time.time()
                self.tts.allow_low_priority()
                self._streaming_sem.release()
        await self._emit_session_end()

    def feed_pcm(self, user_id: str, pcm_bytes: bytes):
        buf = self._audio_buffers.get(user_id)
        if buf is None:
            return
        if len(buf) + len(pcm_bytes) > settings.VOICE_MAX_AUDIO_BUFFER_BYTES:
            buf.clear()
        buf.extend(pcm_bytes)
        stt_service = get_instance("transcription")
        if stt_service is not None:
            stt_service.feed_raw_audio(pcm_bytes)

    def _create_tracked_task(self, async_fn, *args, user_id=None):
        if user_id and len(self._user_tts_tasks.get(user_id, set())) >= settings.VOICE_MAX_TASKS_PER_USER:
            return None
        task = asyncio.create_task(async_fn(*args))
        self._tts_tasks.add(task)
        task.add_done_callback(self._tts_tasks.discard)
        if user_id:
            self._user_tts_tasks.setdefault(user_id, set()).add(task)
            task.add_done_callback(lambda t: self._user_tts_tasks.get(user_id, set()).discard(t))
        return task

    async def _push_message(self, text: str):
        if not self._on_json_message:
            return
        try:
            content = await self._render_paralanguage_emojis(text)
            await self._on_json_message({
                "type": "voice_chat_message",
                "id": uuid.uuid4().hex,
                "role": "assistant",
                "content": content,
                "merge": False,
            })
        except (OSError, RuntimeError):
            pass

    async def _render_paralanguage_emojis(self, text: str) -> str:
        return await self.vector.render_paralanguage_emojis(text)

    def handle_voice_start(self, user_id: str):
        self._voice_sessions.add(user_id)
        self._audio_buffers[user_id] = bytearray()
        self._realtime_text_parts[user_id] = []
        stt_service = get_instance("transcription")
        if stt_service is not None:
            stt_service.clear_full_buffer()
            loop = asyncio.get_running_loop()
            stt_service.set_chunk_handler(lambda chunk: asyncio.run_coroutine_threadsafe(
                self._on_vad_chunk(chunk, user_id), loop))

    async def handle_voice_end(self, user_id: str):
        audio_bytes = bytes(self._audio_buffers.pop(user_id, bytearray()))
        stt_service = get_instance("transcription")
        if stt_service is not None:
            stt_service.set_chunk_handler(None)

        for t in list(self._user_tts_tasks.get(user_id, set())):
            if not t.done():
                t.cancel()

        self.tts.block_low_priority()
        self._active = True
        self._active_user_id = user_id
        self._waiting_on_response = True
        self._active_tool_context = ""
        self._interlude_in_flight = False
        self._turn_interlude_count = 0
        self._last_audio_sent_at = time.time()
        self._last_audio_duration = 0.0
        self._audio_busy_until = time.time()

        if len(audio_bytes) > 0:
            self._prelude_played = True
            logger.prelude("turn start")
            await self._play_cached('prelude')

        if len(audio_bytes) == 0:
            self._active = False
            self._waiting_on_response = False
            return

        stt_service = get_instance("transcription")
        if stt_service is None:
            if self._on_json_message:
                await self._on_json_message({"type": "voice_error", "message": "Voice engine not configured"})
            self._active = False
            self._waiting_on_response = False
            return

        parts = self._realtime_text_parts.pop(user_id, [])
        fast_text = " ".join(parts).strip()
        if not fast_text:
            try:
                fast_text = await stt_service.transcribe(audio_bytes, mode="realtime")
            except (OSError, ValueError, RuntimeError):
                fast_text = ""

        if fast_text and fast_text.lower() not in ("n/a", "[n/a]"):
            if self._on_json_message:
                await self._on_json_message({"type": "voice_transcript", "text": fast_text, "draft": True})
            if fast_text != self._last_impulse_text.get(user_id):
                self._last_impulse_text[user_id] = fast_text
                impulse_query = await self._build_turn_context(user_id, current_text_override=fast_text)
                await self._create_tracked_task(self._play_low_prio, "impulse", impulse_query, user_id, user_id=user_id)

        try:
            accurate_text = await stt_service.transcribe(audio_bytes, mode="accurate")
        except (OSError, ValueError, RuntimeError):
            accurate_text = fast_text

        final_text = accurate_text or fast_text
        if final_text:
            self._last_user_text = final_text
            self._last_transcript_at[user_id] = time.time()
            logger.transcript("%s", logger.preview(final_text, limit=400))
            if self._on_json_message:
                await self._on_json_message({"type": "voice_transcript", "text": final_text})
        else:
            self._active = False
            self._waiting_on_response = False

    async def handle_interrupt(self, user_id: str):
        was_active = self._active
        for t in list(self._user_tts_tasks.get(user_id, set())):
            if not t.done():
                t.cancel()
        self.cancel_active_sentences()
        try:
            await self.tts.abort_all()
        except (OSError, RuntimeError):
            pass
        self._last_impulse_text.pop(user_id, None)
        self._ai_utterances.pop(user_id, None)
        self._active = False
        self._waiting_on_response = False
        self._active_tool_context = ""
        self._audio_busy_until = time.time()
        self.tts.allow_low_priority()

        if self._streaming_response_open:
            self._streaming_response_open = False
            self._tts_stream_id = None
            self._stream_last_clean = None
            self._stream_last_proximity = None
            self._streaming_sem.release()
            await self._emit_session_end()

        if was_active:
            last_text = self._last_tts_text.pop(user_id, None)
            if last_text:
                first_sentence = re.split(r'[.!?]', last_text)[0].strip()
                if first_sentence:
                    await self._create_tracked_task(self._send_interrupt_reaction, first_sentence, user_id,
                                                    user_id=user_id)

    def handle_disconnect(self, user_id: str):
        self._voice_sessions.discard(user_id)
        self._audio_buffers.pop(user_id, None)
        self._last_impulse_text.pop(user_id, None)
        self._last_tts_text.pop(user_id, None)
        self._ai_utterances.pop(user_id, None)
        self._realtime_text_parts.pop(user_id, None)
        self._waiting_on_response = False
        self._active_tool_context = ""
        self._audio_busy_until = time.time()
        self._last_interject_time.pop(user_id, None)
        self._last_transcript_at.pop(user_id, None)
        self._active_conversation_id.pop(user_id, None)
        self.gate.reset_user(user_id)
        if self._streaming_response_open:
            self.cancel_active_sentences()
            self._streaming_response_open = False
            self._tts_stream_id = None
            self._stream_last_clean = None
            self._stream_last_proximity = None
            self._streaming_sem.release()

    async def _on_vad_chunk(self, chunk, user_id: str):
        if not self.is_connected(user_id):
            return
        now = time.time()
        if now - self._last_interject_time.get(user_id, 0) < settings.VOICE_INTERJECTION_COOLDOWN:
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
        self._last_interject_time[user_id] = now
        parts = self._realtime_text_parts.get(user_id, [])
        parts.append(text)
        self._realtime_text_parts[user_id] = parts
        await self._create_tracked_task(self._play_low_prio, "interject", text, user_id, user_id=user_id)

    async def _emit_session_end(self):
        if self._on_json_message:
            try:
                await self._on_json_message({"type": "tts_session_end"})
            except (OSError, RuntimeError):
                pass

    async def _play_low_prio(self, domain, query_text, user_id):
        for _ in range(3):
            result = await self._lookup_cached(domain, query_text)
            if result is None:
                logger.info("%s: %s -> miss or cooldown", domain, logger.preview(query_text, limit=60))
                return
            fname, description, sim, _emoji = result
            if description.upper() == "SILENCE":
                logger.info("%s: %s -> SILENCE (sim=%.2f)", domain, logger.preview(query_text, limit=60), sim)
                return
            logger.info("%s: %s (cache sim=%.2f)", domain, logger.preview(description, limit=200), sim)
            self._ai_utterances.setdefault(user_id, []).append(description)
            await self._push_message(description)
            if not self._on_stream_event:
                return
            file_path = os.path.join(AUDIO_DIRS[domain], fname)
            with self._track_streaming():
                ok = await self._stream_cached_audio(file_path)
            if ok:
                return
            self.vector.delete_embedding(fname, domain)

    async def _send_interrupt_reaction(self, text, user_id):
        await self._play_low_prio("interrupt", text, user_id)
        await self._emit_session_end()

    async def _gen_low_prio_background(self, domain, query_text):
        brain = get_instance("brain")
        if brain is None:
            return
        async with self._bg_gen_sem:
            try:
                await self._wait_for_background_voice_slot()
                para_tags_str = self.vector.get_random_paralanguage_tags(10)
                common_outputs = self.vector.get_common_generated_responses(domain)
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

