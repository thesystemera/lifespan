from datetime import datetime, timedelta, timezone
from typing import Optional
import secrets

from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel
from cryptography.fernet import Fernet
import base64
import hashlib

from core.config import get_settings

settings = get_settings()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

ALGORITHM = "HS256"

class TokenData(BaseModel):
    user_id: Optional[str] = None
    token_type: Optional[str] = None
    token_version: Optional[str] = None
    session_id: Optional[str] = None
    jti: Optional[str] = None

def _truncate_password(password: str) -> str:
    return password.encode("utf-8")[:72].decode("utf-8", errors="ignore")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return pwd_context.verify(_truncate_password(plain_password), hashed_password)
    except (ValueError, TypeError):
        return False

def get_password_hash(password: str) -> str:
    return pwd_context.hash(_truncate_password(password))

_DUMMY_PASSWORD_HASH = get_password_hash(secrets.token_hex(16))

def verify_password_constant_time(plain_password: str, hashed_password: Optional[str]) -> bool:
    if hashed_password is None:
        verify_password(plain_password, _DUMMY_PASSWORD_HASH)
        return False
    return verify_password(plain_password, hashed_password)

def new_token_id() -> str:
    return secrets.token_urlsafe(24)

def normalise_email(email: str) -> str:
    return (email or "").strip().lower()

def is_admin_email(email: Optional[str]) -> bool:
    return bool(email) and normalise_email(email) in get_settings().admin_emails

def create_access_token(user_id: str, token_version: str, session_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode = {"exp": expire, "sub": str(user_id), "type": "access", "ver": token_version, "sid": session_id}
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)

def create_refresh_token(user_id: str, token_version: str, session_id: str, jti: str, expires_at: datetime) -> str:
    to_encode = {
        "exp": expires_at,
        "sub": str(user_id),
        "type": "refresh",
        "ver": token_version,
        "sid": session_id,
        "jti": jti,
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=ALGORITHM)

def decode_token(token: str) -> Optional[TokenData]:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None
    user_id = payload.get("sub")
    if user_id is None:
        return None
    return TokenData(
        user_id=user_id,
        token_type=payload.get("type"),
        token_version=payload.get("ver") or "",
        session_id=payload.get("sid"),
        jti=payload.get("jti"),
    )

def _get_fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest())
    return Fernet(key)

def encrypt_token(plain: str) -> str:
    return _get_fernet().encrypt(plain.encode()).decode()

def decrypt_token(encrypted: str) -> str:
    return _get_fernet().decrypt(encrypted.encode()).decode()
