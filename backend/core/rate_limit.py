import asyncio
import time
from fastapi import HTTPException
import redis.asyncio as aioredis

from core.config import get_settings
from services import logger

_redis = None
_redis_failed = False
_redis_fail_time = 0.0
_REDIS_RETRY_INTERVAL = get_settings().REDIS_RETRY_INTERVAL


async def _get_redis():
    global _redis, _redis_failed, _redis_fail_time
    if _redis_failed:
        if time.time() - _redis_fail_time < _REDIS_RETRY_INTERVAL:
            return None
        _redis_failed = False
    if _redis is None:
        try:
            settings = get_settings()
            _redis = aioredis.from_url(
                settings.REDIS_URL,
                socket_connect_timeout=3,
                socket_keepalive=True,
                retry_on_timeout=True,
            )
        except (asyncio.TimeoutError, OSError, ConnectionError) as e:
            _redis_failed = True
            _redis_fail_time = time.time()
            logger.warning("Redis unavailable — rate limiting degraded (fail-open): %s", e)
            return None
    return _redis

TIER_LIMITS = {
    "free":    {"chat_messages": 200,  "insights": 20,  "reports": 10,  "documents": 50,  "searches": 500,  "ws_tickets": 200},
    "basic":   {"chat_messages": 1000, "insights": 100, "reports": 50,  "documents": 200, "searches": 2000, "ws_tickets": 1000},
    "premium": {"chat_messages": -1,   "insights": -1,  "reports": -1,  "documents": -1,  "searches": -1,   "ws_tickets": -1},
}

AUTH_ATTEMPTS_MAX = get_settings().AUTH_ATTEMPTS_MAX
AUTH_ATTEMPTS_WINDOW = get_settings().AUTH_ATTEMPTS_WINDOW

def _end_of_day_utc():
    now = time.time()
    return int(now - (now % 86400) + 86400)

async def check_rate_limit(user_id: str, tier: str, limit_key: str, email: str = ""):
    settings = get_settings()
    if email and email.lower() in (e.lower() for e in settings.ADMIN_EMAIL_WHITELIST):
        return

    tier = tier or "free"
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    max_count = limits.get(limit_key)

    if max_count is None or max_count == -1:
        return

    redis = await _get_redis()
    if redis is None:
        return

    today = time.strftime("%Y-%m-%d", time.gmtime())
    key = f"rate:{user_id}:{today}:{limit_key}"

    current = await redis.incr(key)
    if current == 1:
        await redis.expire(key, 48 * 3600)

    if current > max_count:
        raise HTTPException(
            status_code=429,
            detail={
                "message": f"Daily limit reached for {limit_key}",
                "limit": max_count,
                "remaining": 0,
                "reset": _end_of_day_utc(),
            },
        )

async def check_auth_rate_limit(ip: str):
    redis = await _get_redis()
    if redis is None:
        return

    window = int(time.time()) // AUTH_ATTEMPTS_WINDOW
    key = f"rate:auth:{ip}:{window}"

    current = await redis.incr(key)
    if current == 1:
        await redis.expire(key, AUTH_ATTEMPTS_WINDOW + 60)

    if current > AUTH_ATTEMPTS_MAX:
        raise HTTPException(
            status_code=429,
            detail={
                "message": "Too many login attempts. Try again in a few minutes.",
                "retry_after": AUTH_ATTEMPTS_WINDOW,
            },
        )