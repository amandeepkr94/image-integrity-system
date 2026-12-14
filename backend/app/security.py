"""
Authentication, scoped sessions and audit logging (spec sections 5 & 6).

Passwords are bcrypt-hashed; sessions are opaque server-side tokens in an
HttpOnly SameSite cookie (no JWT in localStorage), held in Redis when
available and in the `sessions` table otherwise so they survive a restart.
Accounts are admin-provisioned only - the bootstrap admin exists purely so
there is something to sign in with.
"""
import datetime as dt
import logging
import secrets

import bcrypt
from fastapi import Cookie, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session as DbSession

from app.cache import cache_delete, cache_get, cache_set
from app.config import (
    ADMIN_FULL_NAME,
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    REQUIRE_AUTH,
    SESSION_COOKIE_NAME,
    SESSION_TTL_MINUTES,
)
from app.database import SessionLocal, get_db
from app.models import AuditLog, Session as SessionModel, User
from app.services.serialization import clean_text

logger = logging.getLogger(__name__)

_SESSION_PREFIX = "iiads:session:"


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    # bcrypt caps at 72 bytes; truncate explicitly rather than erroring out.
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
def create_session(db: DbSession, user: User, request: Request | None = None) -> tuple[str, dt.datetime]:
    token = secrets.token_urlsafe(32)
    expires_at = dt.datetime.utcnow() + dt.timedelta(minutes=SESSION_TTL_MINUTES)

    db.add(SessionModel(
        token=token,
        user_id=user.id,
        expires_at=expires_at,
        user_agent=clean_text(
            request.headers.get("user-agent") if request else None, max_length=2000
        ),
        ip_address=clean_text(
            request.client.host if request and request.client else None, max_length=100
        ),
    ))
    user.last_login_at = dt.datetime.utcnow()
    db.commit()

    cache_set(f"{_SESSION_PREFIX}{token}", str(user.id), ttl_seconds=SESSION_TTL_MINUTES * 60)
    return token, expires_at


def destroy_session(db: DbSession, token: str) -> None:
    cache_delete(f"{_SESSION_PREFIX}{token}")
    db.query(SessionModel).filter(SessionModel.token == token).delete()
    db.commit()


def _resolve_session_user(db: DbSession, token: str) -> User | None:
    # Redis first (authoritative TTL), then the database fallback.
    user_id = cache_get(f"{_SESSION_PREFIX}{token}")
    if user_id is None:
        record = db.query(SessionModel).filter(SessionModel.token == token).first()
        if not record:
            return None
        if record.expires_at < dt.datetime.utcnow():
            db.delete(record)
            db.commit()
            return None
        user_id = str(record.user_id)
        # Re-warm the cache for the remaining window.
        remaining = int((record.expires_at - dt.datetime.utcnow()).total_seconds())
        if remaining > 0:
            cache_set(f"{_SESSION_PREFIX}{token}", user_id, ttl_seconds=remaining)

    user = db.query(User).filter(User.id == int(user_id)).first()
    if user and user.is_active:
        return user
    return None


def purge_expired_sessions(db: DbSession) -> int:
    deleted = (
        db.query(SessionModel)
        .filter(SessionModel.expires_at < dt.datetime.utcnow())
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------
def get_current_user(
    request: Request,
    db: DbSession = Depends(get_db),
    session_cookie: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> User:
    """Requires a valid session. With REQUIRE_AUTH=false this falls back to the
    bootstrap admin so the API can be exercised without logging in (local
    experiments only - the spec requires auth in any real deployment)."""
    if session_cookie:
        user = _resolve_session_user(db, session_cookie)
        if user:
            request.state.current_user = user
            return user

    if not REQUIRE_AUTH:
        fallback = db.query(User).filter(User.username == ADMIN_USERNAME).first()
        if fallback:
            request.state.current_user = fallback
            return fallback

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated. Please sign in.",
    )


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires an administrator account.",
        )
    return user


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
def write_audit(
    db: DbSession,
    *,
    action: str,
    actor: User | None = None,
    case_id: int | None = None,
    detail: str | None = None,
    request: Request | None = None,
    commit: bool = True,
) -> None:
    """Appends one immutable audit row. Never raises into the caller - losing a
    request because logging failed would be worse than a gap in the log, which
    is surfaced in the server log instead."""
    try:
        db.add(AuditLog(
            actor_id=actor.id if actor else None,
            actor_username=clean_text(actor.username if actor else "anonymous", max_length=150),
            action=clean_text(action, max_length=200) or "unknown",
            case_id=case_id,
            detail=clean_text(detail, max_length=10000),
            ip_address=clean_text(
                request.client.host if request and request.client else None, max_length=100
            ),
        ))
        if commit:
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to write audit entry %s: %s", action, exc)
        db.rollback()


# ---------------------------------------------------------------------------
# First-run bootstrap
# ---------------------------------------------------------------------------
def ensure_bootstrap_admin() -> None:
    """Creates the single seed admin if no users exist at all. Password comes
    from ADMIN_PASSWORD, or is generated and logged exactly once so it can be
    copied out of the server log on first boot."""
    db = SessionLocal()
    try:
        if db.query(User).count() > 0:
            return
        password = ADMIN_PASSWORD or secrets.token_urlsafe(12)
        db.add(User(
            username=ADMIN_USERNAME,
            full_name=ADMIN_FULL_NAME,
            password_hash=hash_password(password),
            role="admin",
            is_active=True,
        ))
        db.commit()
        if ADMIN_PASSWORD:
            logger.warning(
                "Bootstrap admin '%s' created using the ADMIN_PASSWORD from the environment.",
                ADMIN_USERNAME,
            )
        else:
            logger.warning(
                "=" * 72 + "\n"
                "Bootstrap admin created - no ADMIN_PASSWORD was set, so one was generated.\n"
                "    username: %s\n"
                "    password: %s\n"
                "Copy it now; it is not stored anywhere in clear text and will not be shown again.\n"
                + "=" * 72,
                ADMIN_USERNAME, password,
            )
    finally:
        db.close()
