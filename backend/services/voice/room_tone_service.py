import threading
import numpy as np
from pydub import AudioSegment

class RoomTonePlayer:

    def __init__(self, path: str, sample_rate: int = 24000, volume_db: float = -6):
        self.path = path
        self.sample_rate = sample_rate
        self._base_volume = 10 ** (volume_db / 20)
        self._target_volume = self._base_volume
        self._current_volume = self._base_volume
        self._volume_lock = threading.Lock()
        self._data: np.ndarray | None = None
        self._idx = 0
        self._load()

    def _load(self):
        audio = AudioSegment.from_file(self.path)
        if audio.frame_rate != self.sample_rate:
            audio = audio.set_frame_rate(self.sample_rate)
        if audio.channels == 1:
            audio = audio.set_channels(2)

        samples = np.array(audio.get_array_of_samples()).astype(np.float32) / 32768.0
        if audio.channels == 2:
            self._data = samples.reshape((-1, 2))
        else:
            self._data = samples.reshape(-1, 1)
        self._data = np.ascontiguousarray(self._data, dtype=np.float32)

    def mix_pcm(self, pcm_bytes: bytes, channels: int = 1) -> bytes:
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if channels == 2:
            samples = samples.reshape(-1, 2)
            n_frames = samples.shape[0]
            tone = self.get_chunk(n_frames)
            tone_mono = tone.mean(axis=1) if tone.ndim == 2 else tone.flatten()
            tone_mono = tone_mono[:n_frames] * 0.5
            samples[:, 0] += tone_mono
            samples[:, 1] += tone_mono
        else:
            n_frames = len(samples)
            tone = self.get_chunk(n_frames)
            tone_mono = tone.mean(axis=1) if tone.ndim == 2 else tone.flatten()
            samples = samples + tone_mono[:n_frames] * 0.5
        samples = np.clip(samples, -1.0, 1.0)
        return (samples * 32767).astype(np.int16).tobytes()

    def get_chunk(self, n_frames: int) -> np.ndarray:
        if self._data is None:
            return np.zeros((n_frames, 1), dtype=np.float32)
        ramp_coeff = 0.06
        with self._volume_lock:
            target = self._target_volume
        self._current_volume = self._current_volume * (1.0 - ramp_coeff) + target * ramp_coeff
        vol = self._current_volume
        result = np.zeros((n_frames, self._data.shape[1]), dtype=np.float32)
        pos = 0
        while pos < n_frames:
            avail = min(n_frames - pos, len(self._data) - self._idx)
            result[pos:pos + avail] = self._data[self._idx:self._idx + avail] * vol
            pos += avail
            self._idx = (self._idx + avail) % len(self._data)
        return result