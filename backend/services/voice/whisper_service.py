import queue
import threading
import asyncio
from faster_whisper import WhisperModel
from core.config import get_settings
from services import logger

settings = get_settings()

def _resolve_future(future, result):
    if not future.done():
        future.set_result(result)

class WhisperService:
    def __init__(self):
        compute_type = settings.WHISPER_COMPUTE_TYPE
        logger.transcript("WhisperService: loading distil-small.en + large-v3-turbo on CUDA (%s)...", compute_type)
        self.model_realtime = WhisperModel("distil-small.en", device="cuda", compute_type=compute_type)
        self.model_accurate = WhisperModel("large-v3-turbo", device="cuda", compute_type=compute_type)

        self._request_queue = queue.Queue()
        self._worker_thread = threading.Thread(target=self._worker, daemon=True, name="whisper-worker")
        self._worker_thread.start()

        logger.transcript("WhisperService: GPU OK (distil-small.en + large-v3-turbo, %s).", compute_type)

    async def transcribe(self, audio_data, mode="realtime"):
        future = asyncio.get_running_loop().create_future()
        self._request_queue.put((audio_data, mode, future))
        return await future

    def _worker(self):
        while True:
            item = self._request_queue.get()
            if item is None:
                break
            audio_data, mode, future = item
            if future.done():
                continue
            try:
                model = self.model_realtime if mode == "realtime" else self.model_accurate
                vad_filter = mode != "realtime"
                segments, _ = model.transcribe(
                    audio_data,
                    vad_filter=vad_filter,
                    no_speech_threshold=0.6,
                    condition_on_previous_text=False,
                    beam_size=1,
                )
                text = " ".join([s.text for s in segments]).strip()
            except (OSError, ValueError, RuntimeError) as e:
                logger.error("Whisper error (%s): %s", mode, e)
                text = ""

            loop = future.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(_resolve_future, future, text)
