from fastapi import APIRouter, Depends, HTTPException, status

from core.config import get_settings
from models.user import User
from routers.auth import get_current_user
from services.llm_usage import get_snapshot, get_user_snapshot, reset as reset_usage

router = APIRouter(prefix="/admin", tags=["admin"])


def _require_admin(user: User) -> None:
    settings = get_settings()
    whitelist = [e.lower() for e in settings.ADMIN_EMAIL_WHITELIST]
    user_email = (user.email or "").lower()
    if not user_email or user_email not in whitelist:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin only")


@router.get("/llm-usage")
async def llm_usage(user_id: str | None = None, current_user: User = Depends(get_current_user)):
    _require_admin(current_user)
    return {
        "global": get_snapshot(),
        "by_user": get_user_snapshot(user_id),
    }


@router.post("/llm-usage/reset")
async def llm_usage_reset(current_user: User = Depends(get_current_user)):
    _require_admin(current_user)
    reset_usage()
    return {"status": "ok"}
