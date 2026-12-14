"""
Login / logout / session introspection.

There is no self-signup route by design (spec section 5): accounts exist only
because an admin created them, so this router can authenticate but never
register.
"""
import datetime as dt

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import (
    REQUIRE_AUTH,
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE,
    SESSION_TTL_MINUTES,
)
from app.database import get_db
from app.models import User
from app.services import device_access
from app.services.serialization import clean_text
from app.security import (
    create_session,
    destroy_session,
    get_current_user,
    verify_password,
    write_audit,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=1, max_length=256)


def _user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "is_admin": user.is_admin,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    username = clean_text(payload.username, max_length=150)
    # Usernames created by the admin route are plain ASCII. Reject a login
    # value that needed database-safety cleanup rather than silently changing
    # it into another user's name (for example ``ad\0min`` -> ``admin``).
    user = (
        db.query(User).filter(User.username == username).first()
        if username and username == payload.username
        else None
    )

    # One generic message for every failure mode, so the response can't be used
    # to enumerate which usernames exist.
    if not user or not verify_password(payload.password, user.password_hash) or not user.is_active:
        write_audit(
            db, action="auth.login_failed", actor=None, request=request,
            detail=f"username={payload.username}",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )

    token, expires_at = create_session(db, user, request)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_MINUTES * 60,
        httponly=True,               # not readable from JavaScript
        secure=SESSION_COOKIE_SECURE,  # set true behind HTTPS in production
        samesite=SESSION_COOKIE_SAMESITE,
        path="/",
    )
    write_audit(db, action="auth.login", actor=user, request=request)
    # Deployment accountability: which machines this software is being run on.
    device_access.record(db, request, user.username, event="login")

    return {
        "user": _user_payload(user),
        "session_expires_at": expires_at.isoformat(),
        "session_ttl_minutes": SESSION_TTL_MINUTES,
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    session_cookie: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
):
    if session_cookie:
        # Resolve the actor before the session is torn down so the audit entry
        # still records who logged out.
        actor = None
        try:
            actor = get_current_user(request, db, session_cookie)
        except HTTPException:
            actor = None
        destroy_session(db, session_cookie)
        write_audit(db, action="auth.logout", actor=actor, request=request)

    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"logged_out": True}


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return {"user": _user_payload(user), "authenticated": True}


@router.get("/status")
def auth_status(
    db: Session = Depends(get_db),
    session_cookie: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
):
    """Unauthenticated probe the frontend calls on load to decide whether to
    show the login screen. Never 401s, and reveals nothing about a failed
    session beyond 'not signed in'."""
    from app.security import _resolve_session_user  # local import: internal helper

    user = _resolve_session_user(db, session_cookie) if session_cookie else None
    return {
        "authenticated": user is not None,
        "auth_required": REQUIRE_AUTH,
        "user": _user_payload(user) if user else None,
        "server_time": dt.datetime.utcnow().isoformat(),
    }
