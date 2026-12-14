"""
Section 4 - Device Model Photo & Specs Lookup endpoints.

The phone icon beside the Device/Camera model calls this. It is deliberately
cheap to call repeatedly: the first call for a model populates the cache table
and every later call is served from it.
"""
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ImageRecord, User
from app.security import get_current_user, write_audit
from app.services import device_lookup
from app.services.lifecycle import is_record_live
from app.services.serialization import clean_text

router = APIRouter(prefix="/api", tags=["device-lookup"])


@router.get("/device-lookup")
def device_lookup_endpoint(
    request: Request,
    model: str = Query(min_length=1, max_length=200, description="Raw EXIF device/camera model string"),
    manufacturer: str | None = Query(default=None, max_length=120),
    refresh: bool = Query(default=False, description="Bypass the cache for this one lookup"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    model = clean_text(model, max_length=200)
    manufacturer = clean_text(manufacturer, max_length=120)
    if not model:
        raise HTTPException(status_code=422, detail="A valid device model is required.")
    result = device_lookup.lookup_device(db, model, manufacturer, force_refresh=refresh)
    write_audit(
        db, action="device.lookup", actor=current_user, request=request,
        detail=f"model={model!r} -> {result.get('model_name') or 'no match'} "
               f"({result.get('source')}{', cached' if result.get('cached') else ''})",
    )
    return result


@router.get("/case/{case_id}/device-lookup")
def device_lookup_for_case(
    case_id: int,
    request: Request,
    refresh: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Same lookup, but keyed off a stored case so the frontend doesn't have to
    re-send the model string (and the report export can re-resolve from cache)."""
    record = db.query(ImageRecord).filter(ImageRecord.id == case_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Case not found.")
    if not is_record_live(record):
        raise HTTPException(status_code=410, detail="This case report has expired.")
    if not record.device_model:
        return {
            "matched": False,
            "raw_model": None,
            "match_confidence": "none",
            "message": "No device/camera model was recorded in this image's metadata.",
        }

    # The brand is what makes a marketing-name search ("Redmi 6A") land on the
    # right device; it lives in the stored report, not on the record row.
    manufacturer = None
    try:
        manufacturer = (json.loads(record.report_json or "{}").get("metadata", {})
                        .get("camera_device", {}).get("manufacturer"))
    except (TypeError, ValueError):
        pass

    result = device_lookup.lookup_device(db, record.device_model, manufacturer, force_refresh=refresh)
    write_audit(
        db, action="device.lookup", actor=current_user, case_id=case_id, request=request,
        detail=f"model={record.device_model!r} -> {result.get('model_name') or 'no match'}",
    )
    return result
