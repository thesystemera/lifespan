import time
import numpy as np
from pedalboard import Pedalboard, Reverb, HighShelfFilter, LowShelfFilter, Compressor  # type: ignore
from noise import pnoise1  # type: ignore
from core.config import get_settings
_settings = get_settings()

_LIMITER_BLOCK = 64

class StreamingSpatialProcessor:

    def __init__(self, sample_rate: int, speaker: str = None, start_mix: float = 0.0):
        self.sample_rate = sample_rate
        self.speaker = speaker
        self.start_mix = float(start_mix)
        self.base_pan = _settings.VOICE_SPEAKER_PAN.get(speaker, 0.0) if speaker else 0.0
        self.current_mix = float(start_mix)
        self._pan_noise_idx = 0.0
        self._mix_noise_idx = 0.0
        self.fx_cfg = {
            'reverb': _settings.VOICE_SPATIAL_REVERB,
            'compressor': _settings.VOICE_SPATIAL_COMPRESSOR,
            'eq': _settings.VOICE_SPATIAL_EQ,
        }

        self._src_start_time = None
        self._src_start_mix = None
        self._src_target_mix = None
        self._src_next_mix = None
        self._src_duration = None
        self._ramp_ratio = 0.25

        fx = self.fx_cfg
        c_cfg = fx['compressor']

        self.dry_board = Pedalboard()
        self.high_shelf = HighShelfFilter(
            cutoff_frequency_hz=fx['eq']['high_cut_freq_near'],
            gain_db=fx['eq']['high_cut_near'],
        )
        self.low_shelf = LowShelfFilter(
            cutoff_frequency_hz=fx['eq']['low_boost_freq_near'],
            gain_db=fx['eq']['low_boost_near'],
        )
        self.dry_board.append(self.high_shelf)
        self.dry_board.append(self.low_shelf)

        self.wet_board = Pedalboard()
        self.reverb = Reverb(
            room_size=fx['reverb']['room_size'],
            damping=fx['reverb']['damping'],
            wet_level=fx['reverb']['wet_level'],
            dry_level=0.0,
        )
        self.wet_board.append(self.reverb)

        self.master_board = Pedalboard()
        self.makeup_gain_linear = 10 ** (-c_cfg['threshold_db'] * (c_cfg['ratio'] - 1) / c_cfg['ratio'] / 20)

        self.compressor = Compressor(
            threshold_db=c_cfg['threshold_db'],
            ratio=c_cfg['ratio'],
            attack_ms=c_cfg['attack_ms'],
            release_ms=c_cfg['release_ms'],
        )
        self.master_board.append(self.compressor)

        l_cfg = _settings.VOICE_SPATIAL_LIMITER
        self._limiter_ceiling = float(l_cfg['ceiling'])
        block_s = _LIMITER_BLOCK / sample_rate
        self._limiter_release = float(1.0 - np.exp(-block_s / (float(l_cfg['release_ms']) / 1000.0)))
        self._limiter_gain = 1.0
        self._limiter_ramp = (np.arange(_LIMITER_BLOCK, dtype=np.float32) + 1.0) / _LIMITER_BLOCK

    def fork(self) -> "StreamingSpatialProcessor":
        return StreamingSpatialProcessor(self.sample_rate, speaker=self.speaker, start_mix=self.start_mix)

    def set_target_mix(self, mix: float, next_mix: float = None, duration_hint: float = None):
        self._src_start_time = time.time()
        self._src_start_mix = float(self.current_mix)
        self._src_target_mix = float(np.clip(mix, 0.0, 1.0))
        self._src_next_mix = float(np.clip(next_mix, 0.0, 1.0)) if next_mix is not None else self._src_target_mix
        self._src_duration = float(duration_hint) if duration_hint is not None else None
        if self._src_duration is None:
            self.current_mix = self._src_target_mix

    def _compute_mix(self):
        if self._src_target_mix is None:
            return self.current_mix
        if self._src_duration is None or self._src_duration <= 0:
            return self.current_mix * 0.88 + self._src_target_mix * 0.12

        elapsed = time.time() - self._src_start_time
        ramp_time = self._src_duration * self._ramp_ratio

        if elapsed < ramp_time:
            t = elapsed / ramp_time
            return self._src_start_mix + (self._src_target_mix - self._src_start_mix) * (0.5 - 0.5 * np.cos(t * np.pi))
        elif elapsed < self._src_duration - ramp_time:
            return self._src_target_mix
        else:
            t = min(1.0, (elapsed - (self._src_duration - ramp_time)) / ramp_time)
            return self._src_target_mix + (self._src_next_mix - self._src_target_mix) * (0.5 - 0.5 * np.cos(t * np.pi))

    def process(self, pcm_mono_bytes: bytes) -> bytes:
        if not pcm_mono_bytes:
            return b""

        self.current_mix = self._compute_mix()
        mix_jitter = pnoise1(self._mix_noise_idx, octaves=1) * 0.04
        pan_jitter = pnoise1(self._pan_noise_idx, octaves=2, persistence=0.3, base=42) * 0.06
        frame_ratio = len(pcm_mono_bytes) / 4096.0
        self._mix_noise_idx += 0.15 * frame_ratio
        self._pan_noise_idx += 0.02 * frame_ratio

        effective_mix = np.clip(self.current_mix + mix_jitter, 0.0, 1.0)
        pan = np.clip(self.base_pan + pan_jitter, -1.0, 1.0)

        fx = self.fx_cfg
        self.high_shelf.gain_db = fx['eq']['high_cut_near'] + (fx['eq']['high_cut_far'] - fx['eq']['high_cut_near']) * effective_mix
        self.high_shelf.cutoff_frequency_hz = fx['eq']['high_cut_freq_near'] + (fx['eq']['high_cut_freq_far'] - fx['eq']['high_cut_freq_near']) * effective_mix
        self.low_shelf.gain_db = fx['eq']['low_boost_near'] + (fx['eq']['low_boost_far'] - fx['eq']['low_boost_near']) * effective_mix
        self.low_shelf.cutoff_frequency_hz = fx['eq']['low_boost_freq_near'] + (fx['eq']['low_boost_freq_far'] - fx['eq']['low_boost_freq_near']) * effective_mix

        samples = np.frombuffer(pcm_mono_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        stereo = np.column_stack((samples, samples))

        left_gain = np.cos((pan + 1) * np.pi / 4)
        right_gain = np.sin((pan + 1) * np.pi / 4)
        stereo[:, 0] *= left_gain
        stereo[:, 1] *= right_gain

        wet = self.wet_board(stereo, sample_rate=self.sample_rate, reset=False)
        dry = self.dry_board(stereo, sample_rate=self.sample_rate, reset=False)

        dry_gain = fx['reverb']['dry_near'] + (fx['reverb']['dry_far'] - fx['reverb']['dry_near']) * effective_mix
        mixed = dry * dry_gain + wet

        proc = self.master_board(mixed, sample_rate=self.sample_rate, reset=False)
        proc *= self.makeup_gain_linear

        proc = self._limit(proc)
        proc = (proc * 32767).astype(np.int16)
        return proc.tobytes()

    def _limit(self, proc: np.ndarray) -> np.ndarray:
        n = proc.shape[0]
        if n == 0:
            return proc
        peaks = np.max(np.abs(proc), axis=1)
        n_blocks = -(-n // _LIMITER_BLOCK)
        padded = np.pad(peaks, (0, n_blocks * _LIMITER_BLOCK - n))
        block_peaks = padded.reshape(n_blocks, _LIMITER_BLOCK).max(axis=1)
        targets = np.minimum(1.0, self._limiter_ceiling / np.maximum(block_peaks, 1e-9))

        gains = np.empty(n_blocks + 1, dtype=np.float32)
        g = self._limiter_gain
        gains[0] = g
        release = self._limiter_release
        for i, target in enumerate(targets.tolist()):
            g = min(target, g + (1.0 - g) * release)
            gains[i + 1] = g
        envelope = (gains[:-1, None] + (gains[1:] - gains[:-1])[:, None] * self._limiter_ramp[None, :]).reshape(-1)[:n]
        self._limiter_gain = float(envelope[-1])
        proc = proc * envelope[:, None]

        knee = self._limiter_ceiling
        magnitude = np.abs(proc)
        over = magnitude > knee
        if over.any():
            headroom = 1.0 - knee
            proc[over] = np.sign(proc[over]) * (knee + headroom * np.tanh((magnitude[over] - knee) / headroom))
        return proc