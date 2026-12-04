import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from core.config import get_settings
from core.security import ALGORITHM

settings = get_settings()

_consumed: dict[str, float] = {}

def create_ticket(user_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(seconds=settings.WS_TICKET_TTL_SECONDS)
    payload = {"exp": expire, "sub": str(user_id), "type": "ws", "jti": secrets.token_urlsafe(16)}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)

def _prune_consumed(now: float) -> None:
    for jti in [j for j, exp in _consumed.items() if exp <= now]:
        _consumed.pop(jti, None)

def consume_ticket(ticket: str) -> Optional[str]:
    try:
        payload = jwt.decode(ticket, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None
    if payload.get("type") != "ws":
        return None
    user_id = payload.get("sub")
    jti = payload.get("jti")
    if not user_id or not jti:
        return None
    now = time.time()
    _prune_consumed(now)
    if jti in _consumed:
        return None
    _consumed[jti] = float(payload.get("exp") or now + settings.WS_TICKET_TTL_SECONDS)
    return str(user_id)
