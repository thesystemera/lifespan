import os
import time
import uuid
import asyncio
import datetime

import numpy as np
import soundfile as sf
import httpx
from mutagen.flac import FLAC
from core.config import get_settings
from services import logger
from services.voice.tts_normalizer import normalize_for_tts

settings = get_settings()
AUDIO_DIRS = {name: os.path.join(settings.VOICE_DATA_DIR, "audio", name) for name in settings.VOICE_AUDIO_SUBDIRS}
AUDIO_DIR = os.path.join(settings.VOICE_DATA_DIR, "audio")

class AudioJob:
    def __init__(self, sample_rate=None, emoji="", title="", description="", folder=""):
        self.sample_rate = sample_rate if sample_rate is not None else settings.TTS_SAMPLE_RATE
        self.emoji = emoji
        self.title = title
        self.description = description
        self.folder = folder
        self.queue = asyncio.Queue()
        self.pcm_accumulator = bytearray()
        self.finished = False

    async def feed(self, chunk: bytes):
        await self.queue.put(chunk)
        self.pcm_accumulator.extend(chunk)

    async def finish(self):
        self.finished = True
        await self.queue.put(None)

_PRIO_HIGH = 0
_PRIO_LOW = 10

class TTSService:
    def __init__(self, vector_service=None):
        logger.tts("TTSService: OK -> %s (voice=%s).", settings.TTS_SERVER_URL, settings.TTS_VOICE)
        self.client = httpx.AsyncClient(timeout=settings.TTS_HTTP_TIMEOUT)
        self._low_priority_gate = asyncio.Event()
        self._low_priority_gate.set()
        self.vector_service = vector_service

    def block_low_priority(self):
        self._low_priority_gate.clear()

    def allow_low_priority(self):
        self._low_priority_gate.set()

    async def wait_for_low_priority(self):
        await self._low_priority_gate.wait()

    async def abort_all(self):
        try:
            await self.client.post(f"{settings.TTS_SERVER_URL}/abort")
        except (OSError, httpx.HTTPError) as e:
            logger.error("TTS abort failed: %s", e)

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
                       emoji="", sequence_group=None, sequence_index=None):
        tts_text = normalize_for_tts(text) if folder != "paralanguage" else text
        tag_title, tag_description = self._cache_metadata(folder, text, tts_text, transcribed_text, title, description)
        job = AudioJob(
            sample_rate=settings.TTS_SAMPLE_RATE,
            emoji=emoji,
            title=tag_title,
            description=tag_description,
            folder=folder,
        )
        prio = _PRIO_HIGH if priority == "high" else _PRIO_LOW
        asyncio.create_task(self._dispatch(prio, tts_text, job, folder, tag_title, tag_description,
                                           sequence_group, sequence_index))
        await asyncio.sleep(0)
        return job

    async def _dispatch(self, prio, text, job, folder, tag_title, tag_description,
                        sequence_group=None, sequence_index=None):
        if prio >= _PRIO_LOW and not self._low_priority_gate.is_set():
            await self._low_priority_gate.wait()
        await self._fetch_stream(text, job, folder, tag_title, tag_description, prio, sequence_group, sequence_index)

    async def generate_silence(self, folder, title):
        silence_bytes = int(settings.TTS_SAMPLE_RATE * settings.VOICE_SILENCE_CACHE_DURATION) * 2
        silence_pcm = b'\x00' * silence_bytes
        tag_title = self._clean_metadata(title) or settings.VOICE_DOMAIN_FALLBACK_TITLES.get(folder, folder)
        asyncio.create_task(asyncio.to_thread(self._save_cache, silence_pcm, tag_title, "SILENCE", folder))

    async def _fetch_stream(self, text, job, folder, tag_title, tag_description, prio=0,
                            sequence_group=None, sequence_index=None):
        max_tokens = settings.TTS_REQUEST_MAX_TOKENS

        try:
            t_post = time.time()
            prio_label = "HIGH" if prio == _PRIO_HIGH else "LOW"
            logger.generate("[%s] %s (%d tokens)", prio_label, logger.preview(text, limit=80), max_tokens)
            async with self.client.stream("POST", f"{settings.TTS_SERVER_URL}/tts",
                                         json={
                                             "text": text,
                                             "voice": settings.TTS_VOICE,
                                             "format": "pcm",
                                             "max_tokens": max_tokens,
                                             "min_p": settings.TTS_MIN_P,
                                         }) as r:
                if r.status_code != 200:
                    logger.error("TTS HTTP %s: %s", r.status_code, logger.preview(text, limit=80))
                    await job.finish()
                    return
                first_byte = True
                total_bytes = 0
                async for chunk in r.aiter_bytes():
                    total_bytes += len(chunk)
                    if first_byte:
                        first_byte = False
                        dt = (time.time() - t_post) * 1000
                        logger.generate("[%s] ttfb=%.0fms", prio_label, dt)
                    await job.feed(chunk)
                dt_total = (time.time() - t_post) * 1000
                audio_dur = total_bytes / (settings.TTS_SAMPLE_RATE * 2)
                rate = audio_dur / (dt_total / 1000) if dt_total > 0 else 0
                logger.generate("[%s] done %.1fs in %.0fms (%.1fx)", prio_label, audio_dur, dt_total, rate)
        except (OSError, httpx.HTTPError) as e:
            logger.error("TTS stream failed: %s", e)
        finally:
            await job.finish()
            if len(job.pcm_accumulator) > 0:
                asyncio.create_task(asyncio.to_thread(
                    self._save_cache, job.pcm_accumulator, tag_title, tag_description, folder, job.emoji,
                    sequence_group, sequence_index))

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
