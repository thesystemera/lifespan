from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from core.config import get_settings
from core.security import ALGORITHM

settings = get_settings()

def create_ticket(user_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(seconds=settings.WS_TICKET_TTL_SECONDS)
    payload = {"exp": expire, "sub": str(user_id), "type": "ws"}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)

def consume_ticket(ticket: str) -> Optional[str]:
    try:
        payload = jwt.decode(ticket, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None
    if payload.get("type") != "ws":
        return None
    user_id = payload.get("sub")
    return str(user_id) if user_id else None