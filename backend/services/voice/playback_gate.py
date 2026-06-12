import time
import random
from core.config import get_settings

settings = get_settings()

class PlaybackGate:
    def __init__(self):
        self._played: dict[str, dict[str, float]] = {}

    def is_eligible(self, filename: str, user_id: str, cooldown_s: float | None = None) -> bool:
        cd = cooldown_s if cooldown_s is not None else settings.VOICE_COOLDOWN_DURATION
        last = self._played.get(user_id, {}).get(filename, 0)
        return (time.time() - last) >= cd

    def mark_played(self, filename: str, user_id: str):
        self._played.setdefault(user_id, {})[filename] = time.time()

    def pick_random(self, files: list[str], user_id: str, cooldown_s: float | None = None) -> str | None:
        if not files:
            return None
        cd = cooldown_s if cooldown_s is not None else settings.VOICE_COOLDOWN_DURATION
        now = time.time()
        user_cache = self._played.setdefault(user_id, {})

        eligible = [f for f in files if now - user_cache.get(f, 0) >= cd]
        if eligible:
            picked = random.choice(eligible)
        else:
            picked = min(files, key=lambda f: user_cache.get(f, 0))

        user_cache[picked] = now
        return picked

    def filter_eligible(self, results: list, user_id: str, cooldown_s: float | None = None) -> list:
        cd = cooldown_s if cooldown_s is not None else settings.VOICE_COOLDOWN_DURATION
        now = time.time()
        user_cache = self._played.get(user_id, {})
        return [r for r in results if now - user_cache.get(r[0], 0) >= cd]

    def reset_user(self, user_id: str):
        self._played.pop(user_id, None)