import os
import time
import uuid
import asyncio
import datetime
import itertools
from contextlib import asynccontextmanager

import numpy as np
import soundfile as sf
import httpx
from mutagen.flac import FLAC
from core.background import spawn
from core.config import get_settings
from services import logger
from services.voice.tts_normalizer import normalize_for_tts

settings = get_settings()
AUDIO_DIRS = {name: os.path.join(settings.VOICE_DATA_DIR, "audio", name) for name in settings.VOICE_AUDIO_SUBDIRS}
AUDIO_DIR = os.path.join(settings.VOICE_DATA_DIR, "audio")

class AudioJob:
    def __init__(self, sample_rate=None, emoji="", title="", description="", folder="", owner=None, priority="low"):
        self.sample_rate = sample_rate if sample_rate is not None else settings.TTS_SAMPLE_RATE
        self.emoji = emoji
        self.title = title
        self.description = description
        self.folder = folder
        self.owner = owner
        self.priority = priority
        self.queue = asyncio.Queue()
        self.pcm_accumulator = bytearray()
        self.finished = False
        self.aborted = False
        self.server_id: str | None = None
        self.task: asyncio.Task | None = None

    async def feed(self, chunk: bytes):
        await self.queue.put(chunk)
        self.pcm_accumulator.extend(chunk)

    def finish(self):
        if self.finished:
            return
        self.finished = True
        self.queue.put_nowait(None)

_RANK_HIGH = (0,)
_RANK_LOW = (1,)
_ABORT_HTTP_TIMEOUT = 3.0
TOKEN_HEADER = "X-TTS-Token"

class EngineSlots:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.active = 0
        self._group_active: dict[str, int] = {}
        self._group_limits: dict[str, int] = {}
        self._waiters: list[tuple[tuple, int, asyncio.Future, str | None]] = []
        self._order = itertools.count()

    def set_group_limit(self, group: str, limit: int | None):
        if limit is None:
            self._group_limits.pop(group, None)
        else:
            self._group_limits[group] = limit
        self._dispatch()

    def _eligible(self, group: str | None) -> bool:
        if self.active >= self.capacity:
            return False
        limit = self._group_limits.get(group) if group is not None else None
        return limit is None or self._group_active.get(group, 0) < limit

    def _grant(self, group: str | None):
        self.active += 1
        if group is not None:
            self._group_active[group] = self._group_active.get(group, 0) + 1

    def _release(self, group: str | None):
        self.active -= 1
        if group is not None:
            remaining = self._group_active.get(group, 1) - 1
            if remaining > 0:
                self._group_active[group] = remaining
            else:
                self._group_active.pop(group, None)
        self._dispatch()

    def _dispatch(self):
        self._waiters.sort(key=lambda waiter: (waiter[0], waiter[1]))
        for waiter in list(self._waiters):
            future, group = waiter[2], waiter[3]
            if future.done():
                self._waiters.remove(waiter)
                continue
            if self._eligible(group):
                self._waiters.remove(waiter)
                self._grant(group)
                future.set_result(True)
            elif self.active >= self.capacity:
                break

    @asynccontextmanager
    async def slot(self, rank: tuple, group: str | None = None):
        future = asyncio.get_running_loop().create_future()
        waiter = (rank, next(self._order), future, group)
        self._waiters.append(waiter)
        self._dispatch()
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                self._release(group)
            else:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                self._dispatch()
            raise
        try:
            yield
        finally:
            self._release(group)

class TTSService:
    def __init__(self, vector_service=None):
        logger.tts("TTSService: OK -> %s (voice=%s, engine slots=%d).",
                   settings.TTS_SERVER_URL, settings.TTS_VOICE, max(1, settings.TTS_NUM_WORKERS))
        headers = {TOKEN_HEADER: settings.TTS_SERVER_TOKEN} if settings.TTS_SERVER_TOKEN else None
        self.client = httpx.AsyncClient(timeout=settings.TTS_HTTP_TIMEOUT, headers=headers)
        self._slots = EngineSlots(max(1, settings.TTS_NUM_WORKERS))
        self._low_priority_gate = asyncio.Event()
        self._low_priority_gate.set()
        self._live_owners: set[str] = set()
        self._jobs: set[AudioJob] = set()
        self.vector_service = vector_service

    def block_low_priority(self, owner: str):
        self._live_owners.add(owner)
        self._low_priority_gate.clear()

    def allow_low_priority(self, owner: str):
        self._live_owners.discard(owner)
        if not self._live_owners:
            self._low_priority_gate.set()

    async def wait_for_low_priority(self):
        await self._low_priority_gate.wait()

    def open_turn(self, owner: str):
        self._slots.set_group_limit(owner, max(1, settings.TTS_TURN_PARALLEL_START))

    def widen_turn(self, owner: str):
        self._slots.set_group_limit(owner, None)

    async def abort_owner(self, owner: str):
        await self._abort([job for job in self._jobs if job.owner == owner])

    async def abort_low_priority(self):
        await self._abort([job for job in self._jobs
                          if job.priority != "high" and job.server_id is not None and not job.aborted])

    async def _abort(self, jobs: list[AudioJob]):
        if not jobs:
            return
        server_ids = []
        for job in jobs:
            job.aborted = True
            if job.server_id is not None:
                server_ids.append(job.server_id)
            elif job.task is not None and not job.task.done():
                job.task.cancel()
        if server_ids:
            await asyncio.gather(*(self._post_abort(server_id) for server_id in server_ids))
        logger.generate("aborted %d job(s) (%d running on the engine)", len(jobs), len(server_ids))

    async def _post_abort(self, server_id: str):
        try:
            r = await self.client.post(f"{settings.TTS_SERVER_URL}/abort/{server_id}", timeout=_ABORT_HTTP_TIMEOUT)
            if r.status_code not in (200, 404):
                logger.error("TTS abort %s -> HTTP %s", server_id, r.status_code)
        except (OSError, httpx.HTTPError) as e:
            logger.error("TTS abort %s failed: %s", server_id, e)

    @staticmethod
    def _clean_metadata(value) -> str:
        if value is None:
            return ""
        return " ".join(str(value).split())

    def _cache_metadata(self, folder, text, tts_text, transcribed_text=None, title=None, description=None):
        source_text = self._clean_metadata(text)
        spoken_text = self._clean_metadata(tts_text)
        explicit_description = self._clean_metadata(description)
        tag_title = (
            self._clean_metadata(title)
            or self._clean_metadata(transcribed_text)
            or source_text
            or settings.VOICE_DOMAIN_FALLBACK_TITLES.get(folder, folder)
        )
        tag_description = explicit_description or spoken_text or source_text or tag_title
        return tag_title, tag_description

    async def generate(self, text, folder, transcribed_text=None, title=None, description=None, priority="low",
                       emoji="", sequence_group=None, sequence_index=None, owner=None):
        tts_text = normalize_for_tts(text) if folder != "paralanguage" else text
        tag_title, tag_description = self._cache_metadata(folder, text, tts_text, transcribed_text, title, description)
        job = AudioJob(
            sample_rate=settings.TTS_SAMPLE_RATE,
            emoji=emoji,
            title=tag_title,
            description=tag_description,
            folder=folder,
            owner=owner,
            priority=priority,
        )
        self._jobs.add(job)
        job.task = spawn(self._dispatch(job, tts_text, sequence_group, sequence_index))
        job.task.add_done_callback(lambda _t, j=job: self._jobs.discard(j))
        await asyncio.sleep(0)
        return job

    async def _dispatch(self, job, text, sequence_group=None, sequence_index=None):
        high = job.priority == "high"
        rank = _RANK_HIGH if high else _RANK_LOW
        group = job.owner if high else None
        try:
            while not job.aborted:
                if not high:
                    await self._low_priority_gate.wait()
                async with self._slots.slot(rank, group):
                    if not high and not self._low_priority_gate.is_set():
                        continue
                    if not job.aborted:
                        await self._fetch_stream(job, text, sequence_group, sequence_index)
                    return
        finally:
            job.finish()

    async def generate_silence(self, folder, title):
        silence_bytes = int(settings.TTS_SAMPLE_RATE * settings.VOICE_SILENCE_CACHE_DURATION) * 2
        silence_pcm = b'\x00' * silence_bytes
        tag_title = self._clean_metadata(title) or settings.VOICE_DOMAIN_FALLBACK_TITLES.get(folder, folder)
        spawn(asyncio.to_thread(self._save_cache, silence_pcm, tag_title, "SILENCE", folder))

    async def _fetch_stream(self, job, text, sequence_group=None, sequence_index=None):
        max_tokens = settings.TTS_REQUEST_MAX_TOKENS
        complete = False
        prio_label = "HIGH" if job.priority == "high" else "LOW"
        try:
            t_post = time.time()
            logger.generate("[%s] %s (%d tokens)", prio_label, logger.preview(text, limit=80), max_tokens)
            async with self.client.stream("POST", f"{settings.TTS_SERVER_URL}/tts",
                                         json={
                                             "text": text,
                                             "voice": settings.TTS_VOICE,
                                             "max_tokens": max_tokens,
                                             "min_p": settings.TTS_MIN_P,
                                         }) as r:
                if r.status_code != 200:
                    logger.error("TTS HTTP %s: %s", r.status_code, logger.preview(text, limit=80))
                    return
                job.server_id = r.headers.get("X-Job-Id")
                if job.aborted:
                    if job.server_id:
                        await self._post_abort(job.server_id)
                    return
                first_byte = True
                total_bytes = 0
                carry = b""
                async for chunk in r.aiter_bytes():
                    if job.aborted:
                        break
                    if carry:
                        chunk = carry + chunk
                        carry = b""
                    if len(chunk) % 2:
                        carry = chunk[-1:]
                        chunk = chunk[:-1]
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if first_byte:
                        first_byte = False
                        logger.generate("[%s] ttfb=%.0fms", prio_label, (time.time() - t_post) * 1000)
                    await job.feed(chunk)
                dt_total = (time.time() - t_post) * 1000
                audio_dur = total_bytes / (settings.TTS_SAMPLE_RATE * 2)
                rate = audio_dur / (dt_total / 1000) if dt_total > 0 else 0
                logger.generate("[%s] done %.1fs in %.0fms (%.1fx)", prio_label, audio_dur, dt_total, rate)
                complete = not job.aborted
        except (OSError, httpx.HTTPError) as e:
            logger.error("TTS stream failed: %s", e)
        finally:
            job.finish()
            if complete and job.pcm_accumulator:
                spawn(asyncio.to_thread(
                    self._save_cache, job.pcm_accumulator, job.title, job.description, job.folder, job.emoji,
                    sequence_group, sequence_index))
            elif job.pcm_accumulator:
                logger.generate("[%s] %s - partial take not cached", prio_label, "aborted" if job.aborted else "failed")

    def _save_cache(self, pcm_data, title, description, folder, emoji="",
                    sequence_group=None, sequence_index=None):
        try:
            title = self._clean_metadata(title) or settings.VOICE_DOMAIN_FALLBACK_TITLES.get(folder, folder)
            description = self._clean_metadata(description) or title
            pcm_bytes = bytes(pcm_data) if isinstance(pcm_data, (bytearray, memoryview)) else pcm_data
            samples = np.frombuffer(pcm_bytes, dtype=np.int16)

            folder_path = AUDIO_DIRS.get(folder, os.path.join(AUDIO_DIR, folder))
            os.makedirs(folder_path, exist_ok=True)

            ts = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
            uid = uuid.uuid4().hex[:6]
            fname = os.path.join(folder_path, f"{folder.upper()}_{ts}_{uid}.flac")
            sf.write(fname, samples, settings.TTS_SAMPLE_RATE, subtype='PCM_16', format='FLAC')

            try:
                tags = FLAC(fname)
                tags["TITLE"] = title
                tags["DESCRIPTION"] = description
                tags["GENRE"] = folder
                if emoji:
                    tags["EMOJI"] = emoji
                if sequence_group is not None:
                    tags["SEQUENCE_GROUP"] = str(sequence_group)
                    tags["SEQUENCE_INDEX"] = str(sequence_index if sequence_index is not None else 0)
                tags.save()
            except (OSError, ValueError, RuntimeError):
                pass

            logger.cache("[%s] %s", folder, logger.preview(description, limit=80))

            if self.vector_service:
                self.vector_service.save_embedding(fname, title, description, folder, emoji=emoji,
                                                   sequence_group=sequence_group, sequence_index=sequence_index)

            max_files = settings.VOICE_MAX_FILES.get(folder)
            if max_files:
                files = sorted(
                    (f for f in os.listdir(folder_path) if f.lower().endswith('.flac')),
                    key=lambda f: os.path.getmtime(os.path.join(folder_path, f)),
                )
                for old in files[:-max_files]:
                    os.remove(os.path.join(folder_path, old))
        except (OSError, ValueError, RuntimeError) as e:
            logger.error("cache save failed (%s): %s", folder, e)