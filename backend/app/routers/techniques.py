"""
Module 13 - Forensic Image Enhancement endpoints.

Previews are on demand only - rendered from the case's original stored bytes,
never written into the case report, never analysed.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import UPLOAD_DIR
from app.database import get_db
from app.models import ImageRecord, User
from app.security import get_current_user, write_audit
from app.services import spatial_techniques
from app.services.lifecycle import is_record_live

router = APIRouter(prefix="/api", tags=["spatial-techniques"])


class TechniqueRequest(BaseModel):
    technique: str = Field(max_length=40)
    # Free-form because each technique has its own parameter set; the service
    # validates every value against the technique's published schema and
    # clamps it, so nothing unchecked reaches the image code.
    params: dict = Field(default_factory=dict)


@router.get("/techniques")
def list_techniques(current_user: User = Depends(get_current_user)):
    """The technique catalog with each parameter's type, bounds and default -
    the UI builds its controls from this rather than hard-coding them."""
    return {"techniques": spatial_techniques.technique_catalog()}


@router.post("/techniques/{case_id}")
async def apply_technique(
    case_id: int,
    payload: TechniqueRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if payload.technique not in spatial_techniques.TECHNIQUES:
        raise HTTPException(status_code=422, detail=f"Unknown technique '{payload.technique}'.")

    record = db.query(ImageRecord).filter(ImageRecord.id == case_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Case not found.")
    if not is_record_live(record):
        raise HTTPException(status_code=410, detail="This case report has expired.")

    source = UPLOAD_DIR / record.stored_filename
    if not source.exists():
        raise HTTPException(
            status_code=410,
            detail="The stored image for this case is no longer available (it may have expired).",
        )

    raw_bytes = await run_in_threadpool(source.read_bytes)
    result = await run_in_threadpool(
        spatial_techniques.apply_technique, raw_bytes, case_id, payload.technique, payload.params
    )

    write_audit(
        db, action="case.technique", actor=current_user, case_id=case_id, request=request,
        detail=f"{payload.technique}: " + ", ".join(
            f"{k}={v}" for k, v in (result.get("settings") or {}).items()),
    )
    return result
