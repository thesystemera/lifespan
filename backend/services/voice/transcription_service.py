import copy
import queue
import threading
import numpy as np
import torch
import samplerate
from core.config import get_settings
from core.gpu import torch_device
from services import logger

settings = get_settings()

_TARGET_SAMPLE_RATE = 16000
_FRAME_DURATION_MS = 32
_VAD_FRAME_LENGTH = 512


class VadStream:
    def __init__(self, model, on_chunk=None):
        self.model = model
        self.on_chunk = on_chunk
        self.generation = 0
        self.closed = False
        self.state_generation = -1
        self.reset_state()

    def reset_state(self):
        self.accumulated_audio = np.array([], dtype=np.float32)
        self.speech_segments = []
        self.speech_frame_count = 0
        self.last_speech_time = 0.0
        self.buffer_start_time = 0.0
        self.current_time = 0.0

    def reset(self):
        self.generation += 1

    def close(self):
        self.closed = True
        self.on_chunk = None


class TranscriptionService:
    def __init__(self, whisper_service=None):
        self.device = torch.device(torch_device())
        logger.transcript("TranscriptionService: loading Silero VAD v5 on %s...", self.device)
        vad_model, _ = torch.hub.load(
            repo_or_dir='snakers4/silero-vad',
            model='silero_vad',
            trust_repo=True,
        )
        self.vad_model = vad_model.to(self.device)
        self.vad_model.eval()
        self._resample_ratio = _TARGET_SAMPLE_RATE / settings.VOICE_FS

        self.input_queue = queue.Queue()
        self.whisper = whisper_service

        self._vad_thread = threading.Thread(target=self._vad_worker, daemon=True, name="vad-processor")
        self._vad_thread.start()

        logger.transcript("TranscriptionService: Silero VAD ready on %s (per-session state).", self.device)

    def open_stream(self, on_chunk=None) -> VadStream:
        return VadStream(copy.deepcopy(self.vad_model), on_chunk)

    def feed_raw_audio(self, stream: VadStream, pcm_bytes: bytes):
        if stream.closed:
            return
        audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        self.input_queue.put((stream, stream.generation, audio))

    def _vad_worker(self):
        while True:
            item = self.input_queue.get()
            if item is None:
                break
            stream, generation, indata = item
            if stream.closed or generation != stream.generation:
                continue
            if stream.state_generation != generation:
                stream.model.reset_states()
                stream.reset_state()
                stream.state_generation = generation

            if self._resample_ratio == 1.0:
                resampled = indata
            else:
                try:
                    resampled = samplerate.resample(indata, self._resample_ratio, 'linear').astype(np.float32)
                except (ValueError, RuntimeError):
                    continue

            try:
                realtime_jobs = self._process_frames(stream, resampled)
            except (RuntimeError, ValueError) as e:
                logger.error("VAD frame processing failed: %s", e)
                continue

            handler = stream.on_chunk
            if handler and not stream.closed:
                for chunk in realtime_jobs:
                    handler(chunk)

    def _process_frames(self, stream: VadStream, resampled) -> list:
        stream.accumulated_audio = np.concatenate((stream.accumulated_audio, resampled))
        realtime_jobs = []
        while len(stream.accumulated_audio) >= _VAD_FRAME_LENGTH:
            frame = stream.accumulated_audio[:_VAD_FRAME_LENGTH]
            stream.accumulated_audio = stream.accumulated_audio[_VAD_FRAME_LENGTH:]

            if self.check_vad(stream.model, frame) and self._frame_has_energy(frame):
                if not stream.speech_segments:
                    stream.buffer_start_time = stream.current_time
                stream.speech_segments.append(frame)
                stream.speech_frame_count += 1
                stream.last_speech_time = stream.current_time

            stream.current_time += _FRAME_DURATION_MS / 1000.0

            if stream.speech_segments and (
                (stream.current_time - stream.last_speech_time) * 1000 >= settings.VOICE_MIN_BUFFER_DURATION_MS or
                (stream.current_time - stream.buffer_start_time) * 1000 >= settings.VOICE_MAX_BUFFER_DURATION_MS
            ):
                speech_ms = stream.speech_frame_count * _FRAME_DURATION_MS
                min_duration = settings.VOICE_MIN_SPEECH_DURATION_MS
                if speech_ms >= min_duration:
                    chunk = np.concatenate(stream.speech_segments)
                    rms = float(np.sqrt(np.mean(chunk ** 2)))
                    if rms >= settings.VOICE_MIN_CHUNK_RMS:
                        realtime_jobs.append(chunk)
                    else:
                        logger.transcript("VAD: rejected low-RMS chunk (%dms, rms=%.4f).", speech_ms, rms)
                else:
                    logger.transcript("VAD: rejected short chunk (%dms < %dms).", speech_ms, min_duration)
                stream.speech_segments = []
                stream.speech_frame_count = 0
        return realtime_jobs

    @staticmethod
    def _frame_has_energy(frame_float32):
        rms = float(np.sqrt(np.mean(frame_float32 ** 2)))
        return rms >= settings.VOICE_MIN_FRAME_RMS

    async def transcribe(self, audio_data, mode="realtime"):
        if isinstance(audio_data, (bytes, bytearray)):
            audio_data = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0
        return await self.whisper.transcribe(audio_data, mode=mode)

    def check_vad(self, model, frame_float32):
        with torch.no_grad():
            tensor = torch.from_numpy(frame_float32).float().to(self.device)
            prob = model(tensor, _TARGET_SAMPLE_RATE).item()
        return prob >= settings.VOICE_VAD_SPEECH_THRESHOLD
