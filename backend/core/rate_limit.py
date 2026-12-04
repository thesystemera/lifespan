import asyncio
import functools
import ipaddress
import time
from fastapi import HTTPException, Request
import redis.asyncio as aioredis
from redis.exceptions import RedisError

from core.config import get_settings
from core.security import is_admin_email
from services import logger

_redis = None
_redis_failed = False
_redis_fail_time = 0.0
_REDIS_RETRY_INTERVAL = get_settings().REDIS_RETRY_INTERVAL

_REDIS_ERRORS = (RedisError, asyncio.TimeoutError, OSError)

def _mark_redis_failed(error: Exception) -> None:
    global _redis_failed, _redis_fail_time
    _redis_failed = True
    _redis_fail_time = time.time()
    logger.warning("Redis unavailable — rate limiting degraded (fail-open): %s", error)

async def _get_redis():
    global _redis, _redis_failed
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
                socket_timeout=3,
                socket_keepalive=True,
                retry_on_timeout=True,
            )
        except _REDIS_ERRORS as e:
            _mark_redis_failed(e)
            return None
    return _redis

async def _incr_with_ttl(key: str, ttl_seconds: int) -> int | None:
    redis = await _get_redis()
    if redis is None:
        return None
    try:
        async with redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, ttl_seconds)
            current, _ = await pipe.execute()
    except _REDIS_ERRORS as e:
        _mark_redis_failed(e)
        return None
    return int(current)

async def close_redis() -> None:
    global _redis
    if _redis is None:
        return
    client, _redis = _redis, None
    try:
        await client.aclose()
    except _REDIS_ERRORS:
        pass

TIER_LIMITS = {
    "free":    {"chat_messages": 200,  "insights": 20,  "reports": 10,  "documents": 50,  "searches": 500,  "ws_tickets": 200},
    "basic":   {"chat_messages": 1000, "insights": 100, "reports": 50,  "documents": 200, "searches": 2000, "ws_tickets": 1000},
    "premium": {"chat_messages": -1,   "insights": -1,  "reports": -1,  "documents": -1,  "searches": -1,   "ws_tickets": -1},
}

def _end_of_day_utc():
    now = time.time()
    return int(now - (now % 86400) + 86400)

async def check_rate_limit(user_id: str, tier: str, limit_key: str, email: str = ""):
    if is_admin_email(email):
        return

    tier = tier or "free"
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    max_count = limits.get(limit_key)

    if max_count is None or max_count == -1:
        return

    today = time.strftime("%Y-%m-%d", time.gmtime())
    current = await _incr_with_ttl(f"rate:{user_id}:{today}:{limit_key}", 48 * 3600)
    if current is None:
        return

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

@functools.lru_cache(maxsize=1)
def _trusted_proxy_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(ipaddress.ip_network(n, strict=False) for n in get_settings().trusted_proxy_networks)

def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr

def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    peer_addr = _parse_ip(peer)
    if peer_addr is not None and any(peer_addr in net for net in _trusted_proxy_networks()):
        forwarded = _parse_ip(request.headers.get("x-real-ip", ""))
        if forwarded is not None:
            return str(forwarded)
    return str(peer_addr) if peer_addr is not None else (peer or "unknown")

_AUTH_BUCKETS = {
    "login": ("AUTH_ATTEMPTS_MAX", "AUTH_ATTEMPTS_WINDOW", "Too many login attempts. Try again in a few minutes."),
    "refresh": ("AUTH_REFRESH_ATTEMPTS_MAX", "AUTH_REFRESH_ATTEMPTS_WINDOW", "Too many session refreshes. Try again in a few minutes."),
}

async def check_auth_rate_limit(ip: str, bucket: str = "login"):
    settings = get_settings()
    max_field, window_field, message = _AUTH_BUCKETS[bucket]
    max_attempts = getattr(settings, max_field)
    window_seconds = getattr(settings, window_field)
    window = int(time.time()) // window_seconds
    current = await _incr_with_ttl(f"rate:auth:{bucket}:{ip}:{window}", window_seconds + 60)
    if current is None:
        return

    if current > max_attempts:
        raise HTTPException(
            status_code=429,
            detail={
                "message": message,
                "retry_after": window_seconds,
            },
        )