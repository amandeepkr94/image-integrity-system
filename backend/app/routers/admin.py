"""
Admin panel API (spec section 5).

Covers the four things the spec asks for: admin-provisioned user accounts,
the audit log, report retention inside the TTL window, and visibility into
the session/report lifecycle.
"""
import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.cache import is_redis_active
from app.config import REPORT_TTL_HOURS, SESSION_TTL_MINUTES, TRACK_DEVICE_ACCESS
from app.database import get_db
from app.models import AuditLog, CaseSource, DeviceAccess, ImageRecord, Session as SessionModel, User
from app.security import hash_password, require_admin, write_audit
from app.services import device_access
from app.services.lifecycle import is_record_live
from app.services.serialization import clean_text

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _source_search_status() -> str:
    """Which reverse-image providers will actually run. "Key present" is not
    the same as "working" for SerpAPI, so the panel says how it will reach the
    image too."""
    from app.config import PUBLIC_BASE_URL, SERPAPI_ENGINE
    from app.services import source_search

    ready = source_search.configured_providers()
    if not ready:
        return "not configured"

    names = {"serpapi": f"SerpAPI {SERPAPI_ENGINE}", "tineye": "TinEye",
             "pimeyes": "PimEyes face search"}
    listed = ", ".join(names[p] for p in ready)
    if "serpapi" in ready:
        origin = PUBLIC_BASE_URL
        reach = f"via {origin}" if origin else "direct image upload"
        return f"configured ({listed}; {reach})"
    return f"configured ({listed})"


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=150, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=8, max_length=256)
    full_name: str | None = Field(default=None, max_length=200)
    role: str = Field(default="investigator", pattern=r"^(investigator|admin)$")


class UpdateUserRequest(BaseModel):
    password: str | None = Field(default=None, min_length=8, max_length=256)
    full_name: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, pattern=r"^(investigator|admin)$")
    is_active: bool | None = None


def _user_row(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


# ---------------------------------------------------------------------------
# Users - provisioning is admin-only; there is no public signup route anywhere.
# ---------------------------------------------------------------------------
@router.get("/users")
def list_users(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    users = db.query(User).order_by(User.created_at.desc()).all()
    return [_user_row(u) for u in users]


@router.post("/users", status_code=201)
def create_user(
    payload: CreateUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status_code=409, detail="That username already exists.")

    user = User(
        username=payload.username,
        full_name=clean_text(payload.full_name, max_length=200),
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    write_audit(
        db, action="admin.user_created", actor=admin, request=request,
        detail=f"username={user.username}, role={user.role}",
    )
    return _user_row(user)


@router.patch("/users/{user_id}")
def update_user(
    user_id: int,
    payload: UpdateUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    changes = []
    if payload.password:
        user.password_hash = hash_password(payload.password)
        changes.append("password reset")
    if payload.full_name is not None:
        user.full_name = clean_text(payload.full_name, max_length=200)
        changes.append("full_name")
    if payload.role is not None:
        # Don't let an admin strip their own admin rights and lock the panel.
        if user.id == admin.id and payload.role != "admin":
            raise HTTPException(status_code=400, detail="You cannot remove your own admin role.")
        user.role = payload.role
        changes.append(f"role={payload.role}")
    if payload.is_active is not None:
        if user.id == admin.id and not payload.is_active:
            raise HTTPException(status_code=400, detail="You cannot deactivate your own account.")
        user.is_active = payload.is_active
        changes.append(f"is_active={payload.is_active}")
        if not payload.is_active:
            # Revoking access means killing live sessions too, not just the flag.
            db.query(SessionModel).filter(SessionModel.user_id == user.id).delete(
                synchronize_session=False
            )

    db.commit()
    write_audit(
        db, action="admin.user_updated", actor=admin, request=request,
        detail=f"username={user.username}: {', '.join(changes) or 'no changes'}",
    )
    return _user_row(user)


@router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Permanently removes an account.

    Deactivating is usually the better move - it keeps the account's history
    attributable. This exists for accounts created by mistake.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")

    # Deleting the last admin would lock everyone out of this panel.
    if user.is_admin:
        other_admins = (
            db.query(User)
            .filter(User.role == "admin", User.is_active.is_(True), User.id != user.id)
            .count()
        )
        if other_admins == 0:
            raise HTTPException(
                status_code=400,
                detail="This is the only active administrator. Promote another account first.",
            )

    username = user.username

    # Cases outlive their owner: null the link rather than cascading, or
    # deleting a user would delete evidence.
    db.query(ImageRecord).filter(ImageRecord.owner_id == user.id).update(
        {ImageRecord.owner_id: None}, synchronize_session=False)
    db.query(ImageRecord).filter(ImageRecord.retained_by_id == user.id).update(
        {ImageRecord.retained_by_id: None}, synchronize_session=False)

    # The audit log keeps actor_username separately, so dropping the id leaves
    # the history readable and still attributed.
    db.query(AuditLog).filter(AuditLog.actor_id == user.id).update(
        {AuditLog.actor_id: None}, synchronize_session=False)

    # Confirmed sources keep the denormalized username for attribution, just
    # like the audit log. Null the optional foreign key before deleting the
    # account or PostgreSQL correctly rejects deletion of any examiner who has
    # ever confirmed a source.
    db.query(CaseSource).filter(CaseSource.added_by_id == user.id).update(
        {CaseSource.added_by_id: None}, synchronize_session=False)

    db.query(SessionModel).filter(SessionModel.user_id == user.id).delete(
        synchronize_session=False)

    db.delete(user)
    db.commit()

    write_audit(
        db, action="admin.user_deleted", actor=admin, request=request,
        detail=f"username={username} (cases and audit entries kept)",
    )
    return {"deleted": True, "user_id": user_id, "username": username}


# ---------------------------------------------------------------------------
# Audit log - append-only; there is intentionally no delete/edit route.
# ---------------------------------------------------------------------------
@router.get("/audit-log")
def audit_log(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    action: str | None = None,
    case_id: int | None = None,
):
    query = db.query(AuditLog)
    if action:
        query = query.filter(AuditLog.action == action)
    if case_id is not None:
        query = query.filter(AuditLog.case_id == case_id)

    total = query.count()
    rows = query.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "entries": [
            {
                "id": r.id,
                "actor": r.actor_username,
                "actor_id": r.actor_id,
                "action": r.action,
                "case_id": r.case_id,
                "detail": r.detail,
                "ip_address": r.ip_address,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------------------
# Report lifecycle - retain inside the window, or expire on demand.
# ---------------------------------------------------------------------------
@router.post("/reports/{case_id}/retain")
def retain_report(
    case_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    record = db.query(ImageRecord).filter(ImageRecord.id == case_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Case not found.")
    if not is_record_live(record):
        raise HTTPException(
            status_code=410,
            detail="This case report has expired and can no longer be retained.",
        )

    record.retained = True
    record.retained_by_id = admin.id
    record.retained_at = dt.datetime.utcnow()
    record.expires_at = None  # retained reports are exempt from the reaper
    db.commit()

    write_audit(
        db, action="admin.report_retained", actor=admin, case_id=case_id, request=request,
        detail=f"{record.original_filename} retained indefinitely",
    )
    return {
        "case_id": case_id,
        "retained": True,
        "retained_at": record.retained_at.isoformat(),
        "retained_by": admin.username,
    }


@router.post("/reports/{case_id}/release")
def release_report(
    case_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Undoes a retain: the report goes back under the TTL clock, timed from
    now so there is still a review window rather than instant destruction."""
    record = db.query(ImageRecord).filter(ImageRecord.id == case_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Case not found.")
    if not is_record_live(record):
        raise HTTPException(status_code=410, detail="This case report has expired.")
    if not record.retained:
        raise HTTPException(status_code=409, detail="This case report is not retained.")

    record.retained = False
    record.retained_by_id = None
    record.retained_at = None
    record.expires_at = dt.datetime.utcnow() + dt.timedelta(hours=REPORT_TTL_HOURS)
    db.commit()

    write_audit(
        db, action="admin.report_released", actor=admin, case_id=case_id, request=request,
        detail=f"back under the {REPORT_TTL_HOURS:g}h TTL, expires {record.expires_at.isoformat()}",
    )
    return {
        "case_id": case_id,
        "retained": False,
        "expires_at": record.expires_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Devices & access - which machines this deployment has been used from
# ---------------------------------------------------------------------------
@router.get("/devices")
def list_access_devices(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Every system that has signed in or created a case, newest activity
    first. See services/device_access for what an IP does and does not prove."""
    devices = device_access.list_devices(db)
    return {
        "tracking_enabled": TRACK_DEVICE_ACCESS,
        "devices": devices,
        "totals": {
            "devices": len(devices),
            "remote_devices": sum(1 for d in devices if not d["is_local"]),
            "logins": sum(d["login_count"] for d in devices),
            "cases": sum(d["case_count"] for d in devices),
        },
        "note": (
            "A device is identified by its IP address plus browser user-agent string. Neither "
            "is proof of identity: an office shares one public IP behind NAT, a laptop's address "
            "changes with the network, and the user-agent is self-reported by the browser and "
            "can be forged. Read this as a record of where the software ran, not of who used it."
        ),
    }


@router.delete("/devices/{device_id}")
def delete_access_device(
    device_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    row = db.query(DeviceAccess).filter(DeviceAccess.id == device_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Device record not found.")

    # The audit log keeps its own IP per event, so removing the rolled-up row
    # tidies the list without erasing the underlying history.
    detail = f"{row.ip_address} ({row.browser or 'unknown browser'})"
    db.delete(row)
    db.commit()
    write_audit(db, action="admin.device_removed", actor=admin, request=request, detail=detail)
    return {"deleted": True, "device_id": device_id}


@router.get("/system")
def system_status(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """What the admin dashboard header shows: counts plus which optional
    services are actually live in this deployment."""
    from app.config import (
        ENABLE_REVERSE_GEOCODING,
        GOOGLE_MAPS_API_KEY,
        SIGHTENGINE_API_USER,
        SIGHTENGINE_API_SECRET,
        SOURCE_SEARCH_REGIONS,
    )
    from app.services.ocr import _tesseract_available

    now = dt.datetime.utcnow()
    ocr_ok, ocr_detail = _tesseract_available()
    google_key = GOOGLE_MAPS_API_KEY

    return {
        "counts": {
            "users": db.query(User).count(),
            "cases": db.query(ImageRecord).count(),
            "cases_retained": db.query(ImageRecord).filter(ImageRecord.retained.is_(True)).count(),
            "cases_expiring": db.query(ImageRecord)
                .filter(ImageRecord.retained.is_(False), ImageRecord.expires_at.isnot(None))
                .count(),
            "audit_entries": db.query(AuditLog).count(),
            "active_sessions": db.query(SessionModel).filter(SessionModel.expires_at > now).count(),
        },
        "lifecycle": {
            "report_ttl_hours": REPORT_TTL_HOURS,
            "session_ttl_minutes": SESSION_TTL_MINUTES,
        },
        "integrations": {
            "redis": "connected" if is_redis_active() else "not configured (using database fallback)",
            "ocr_tesseract": ocr_detail if ocr_ok else f"unavailable - {ocr_detail}",
            "reverse_geocoding": (
                "disabled" if not ENABLE_REVERSE_GEOCODING
                else ("configured (Google Geocoding, Nominatim fallback)" if google_key
                      else "configured (OpenStreetMap Nominatim)")
            ),
            "maps_embed": (
                "configured (Google Maps Embed)" if google_key
                else "not configured (OpenStreetMap embed in use)"
            ),
            "source_search": _source_search_status(),
            "source_search_regions": ", ".join(SOURCE_SEARCH_REGIONS) or "none",
            "ai_detection": (
                "configured (Sightengine AI + deepfake)" if SIGHTENGINE_API_USER and SIGHTENGINE_API_SECRET
                else "not configured (no score is reported - there is no local fallback)"
            ),
        },
        "server_time": now.isoformat(),
    }
