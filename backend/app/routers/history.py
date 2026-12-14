"""
Case history, single-case retrieval, deletion, PDF export, and the examiner's
confirmed-source list.

Every route here is authenticated and audit-logged (spec sections 5 & 6), and
every read filters out cases whose TTL has already passed even if the reaper
hasn't swept yet - so an expired report is never served.
"""
import datetime as dt
import json
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import (
    REPORT_TTL_HOURS,
    STEGO_CUSTOM_WORDLIST_MAX_MB,
    STEGO_WORDLIST_PATH,
    UPLOAD_DIR,
)
from app.database import get_db
from app.models import CaseSource, ImageRecord, User
from app.security import get_current_user, require_admin, write_audit
from app.services.lifecycle import delete_case_artifacts, is_record_live
from app.services.pdf_report import generate_report_pdf
from app.services.serialization import clean_text, sanitize_for_storage
from app.services import advanced_stego_tools, consistency, integrity, risk_engine
from app.services.hashing import normalize_duplicate_report

router = APIRouter(prefix="/api", tags=["history"])

# The three search surfaces, plus a URL the examiner found outside this tool.
_SOURCE_REGIONS = {"full", "subject", "background", "manual"}

# What the examiner concluded after opening the page. Deliberately short, and
# deliberately without an "authentic"/"forged" option: this records where an
# image was seen, which is not the same claim as whether it was manipulated.
_ASSESSMENTS = {
    "possible_origin": "Possible earlier publication / origin",
    "republication": "Same image, republished",
    "related": "Related context",
}


def _is_live(record: ImageRecord) -> bool:
    return is_record_live(record)


def _lifecycle_payload(record: ImageRecord) -> dict:
    remaining = None
    if not record.retained and record.expires_at:
        remaining = max(0, int((record.expires_at - dt.datetime.utcnow()).total_seconds()))
    return {
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "expires_at": record.expires_at.isoformat() if record.expires_at else None,
        "seconds_remaining": remaining,
        "retained": bool(record.retained),
        "retained_at": record.retained_at.isoformat() if record.retained_at else None,
        "ttl_hours": REPORT_TTL_HOURS,
        "note": (
            "Retained by an administrator - exempt from auto-destruction."
            if record.retained else
            f"Auto-destructs {REPORT_TTL_HOURS:g} hours after creation unless retained by an administrator."
        ),
    }


def _ensure_metadata_analysis_separation(report: dict) -> dict:
    """Split legacy combined metadata results when an older case is opened."""
    if (report.get("metadata_consistency") is not None
            and report.get("metadata_integrity") is not None):
        return report

    metadata = report.get("metadata") or {}
    if report.get("metadata_integrity") is None:
        report["metadata_integrity"] = integrity.analyze_metadata_integrity(
            metadata, report.get("manipulation")
        )
    if report.get("metadata_consistency") is None:
        report["metadata_consistency"] = consistency.analyze_metadata_consistency(
            metadata, report.get("embedded_text") or {}
        )
    if report.get("risk_assessment") is not None:
        return report
    report["risk_assessment"] = risk_engine.compute_risk(
        metadata=metadata,
        gps=report.get("gps") or {},
        metadata_integrity=report["metadata_integrity"],
        metadata_consistency=report["metadata_consistency"],
        ela=report.get("ela") or {},
        hashing_duplicates=report.get("duplicate_detection") or {},
        steganography=report.get("steganography") or {},
        ai_detection=report.get("ai_deepfake") or {},
        ocr=report.get("embedded_text") or {},
        manipulation=report.get("manipulation"),
    )
    return report


def _load_case(db: Session, case_id: int) -> ImageRecord:
    record = db.query(ImageRecord).filter(ImageRecord.id == case_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Report not found.")
    if not _is_live(record):
        raise HTTPException(
            status_code=410,
            detail="This case report has expired and is scheduled for destruction.",
        )
    return record


@router.get("/history")
def list_history(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    limit: int = Query(default=50, ge=1, le=200),
):
    now = dt.datetime.utcnow()
    records = (
        db.query(ImageRecord)
        .filter(
            (ImageRecord.retained.is_(True))
            | (ImageRecord.expires_at.is_(None))
            | (ImageRecord.expires_at > now)
        )
        .order_by(ImageRecord.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": r.id,
            "case_number": r.case_number,
            "original_filename": r.original_filename,
            "sha256": r.sha256,
            "device_model": r.device_model,
            "risk_level": r.risk_level,
            "risk_score": r.risk_score,
            "latitude": r.latitude,
            "longitude": r.longitude,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "lifecycle": _lifecycle_payload(r),
        }
        for r in records
    ]


def _read_report(record: ImageRecord) -> dict:
    report = _ensure_metadata_analysis_separation(normalize_duplicate_report(json.loads(record.report_json)))
    stego = report.get("steganography") or {}
    editing = report.get("manipulation") or {}
    # Display corrections for historical reports. Keep the original findings
    # and never imply that the newer detectors ran on an old case.
    pixel_note = (
        "Pixel-domain LSB analysis is not meaningful for JPEG: recompression destroys any LSB payload, "
        "and JPEG steganography tools hide data in DCT coefficients instead."
    )
    old_editing = "Some editing checks lacked enough usable detail. Editing could not be ruled out."
    reasons = [
        check["message"] for check in (editing.get("checks") or {}).values()
        if check.get("status") in {"limited", "unavailable"} and check.get("message")
    ]
    for row in (stego, editing, *((report.get("analysis_health") or {}).get("modules") or [])):
        message = row.get("message")
        if not isinstance(message, str):
            continue
        if pixel_note + " " + pixel_note in message:
            row["message"] = message.replace(pixel_note + " " + pixel_note, pixel_note)
        elif reasons and message.startswith(old_editing):
            row["message"] = message.replace(old_editing, " ".join(reasons), 1)
    return report


@router.get("/report/{record_id}")
def get_report(
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = _load_case(db, record_id)
    report = _read_report(record)
    report["record_id"] = record.id
    report["case_number"] = record.case_number
    report["lifecycle"] = _lifecycle_payload(record)
    # Not stored inside report_json - see the CaseSource docstring for why the
    # examiner's confirmed links are kept apart from what the providers found.
    report["evidence_sources"] = [_source_payload(s) for s in record.sources]

    # Section 5: case *access* is an auditable event, not just modification.
    write_audit(
        db, action="case.viewed", actor=current_user, case_id=record.id, request=request,
        detail=record.original_filename,
    )
    return report


def _case_image_path(record: ImageRecord) -> Path:
    """Resolve only the upload name stored by the application itself."""
    filename = Path(record.stored_filename or "").name
    if not filename or filename != record.stored_filename:
        raise HTTPException(status_code=409, detail="The case has an invalid stored-image path.")
    path = UPLOAD_DIR / filename
    if not path.is_file():
        raise HTTPException(status_code=410, detail="The original case image is no longer available.")
    return path


def _save_stego_update(db: Session, record: ImageRecord, report: dict) -> dict:
    """Persist the updated result and keep the case risk summary in sync."""
    report = _ensure_metadata_analysis_separation(report)
    try:
        risk = risk_engine.compute_risk(
            metadata=report.get("metadata") or {},
            gps=report.get("gps") or {},
            metadata_integrity=report.get("metadata_integrity") or {},
            metadata_consistency=report.get("metadata_consistency") or {},
            ela=report.get("ela") or {},
            hashing_duplicates=report.get("duplicate_detection") or {},
            steganography=report.get("steganography") or {},
            ai_detection=report.get("ai_deepfake") or {},
            ocr=report.get("embedded_text") or {},
            manipulation=report.get("manipulation"),
        )
        report["risk_assessment"] = risk
        record.risk_level = risk.get("risk_level")
        record.risk_score = risk.get("risk_score")
    except Exception:  # Risk aggregation must not discard recovered evidence.
        pass

    cleaned = sanitize_for_storage(
        report,
        preserve_text_paths={
            ("steganography", "payload_recovery", "text"),
            ("steganography", "password_recovery", "text_preview"),
        },
    )
    record.report_json = json.dumps(cleaned, ensure_ascii=False, default=str)
    db.commit()
    return cleaned.get("steganography") or {}


def _promote_deep_result(stego: dict, deep: dict) -> None:
    stego["deep_scan"] = deep
    new_indicators = deep.get("indicators") or []
    if new_indicators:
        existing = list(stego.get("indicators") or [])
        for item in new_indicators:
            if item not in existing:
                existing.append(item)
        stego["indicators"] = existing

    recovered_tool = next(
        (
            tool for tool in (deep.get("tools") or {}).values()
            if tool.get("outcome") == "payload_recovered" and tool.get("artifact_url")
        ),
        None,
    )
    if recovered_tool:
        stego["payload_recovery"] = {
            "recovered": True,
            "text": recovered_tool.get("text_preview"),
            "method": recovered_tool.get("engine"),
            "length_bytes": recovered_tool.get("artifact_size_bytes"),
            "download_url": recovered_tool.get("artifact_url"),
            "download_name": recovered_tool.get("artifact_name"),
            "note": "A forensic extractor recovered a payload. Download it for full review.",
        }
        stego["verdict"] = "payload_recovered"
        stego["suspicious"] = True
        stego["message"] = "A hidden payload was recovered. Review or download the result."
    elif new_indicators and not (stego.get("payload_recovery") or {}).get("recovered"):
        corroborated = (deep.get("cross_verification") or {}).get("status") == "corroborated"
        stego["verdict"] = "suspicious" if corroborated else "review"
        stego["suspicious"] = bool(stego.get("suspicious") or corroborated)
        stego["message"] = (
            "Multiple checks found matching hidden-data indications."
            if corroborated else "A deep scanner found an indication that needs a second confirmation."
        )


@router.post("/report/{record_id}/steganography/deep-scan")
def run_steganography_deep_scan(
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Run the slower forensic engines only when the examiner asks for them."""
    record = _load_case(db, record_id)
    report = json.loads(record.report_json or "{}")
    stego = report.setdefault("steganography", {})
    detected_format = str((report.get("file") or {}).get("detected_format") or "")
    try:
        deep = advanced_stego_tools.run_deep_scan(
            _case_image_path(record),
            detected_format,
            stego,
            case_id=record.id,
        )
    except advanced_stego_tools.StegoToolBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _promote_deep_result(stego, deep)
    saved = _save_stego_update(db, record, report)
    write_audit(
        db,
        action="case.steganography_deep_scan",
        actor=current_user,
        case_id=record.id,
        request=request,
        detail=f"{detected_format}: {deep.get('status')}",
    )
    return {"record_id": record.id, "steganography": saved, "risk_assessment": report.get("risk_assessment")}


@router.post("/report/{record_id}/steganography/password-recovery")
def run_steganography_password_recovery(
    record_id: int,
    request: Request,
    wordlist_source: str = Form(default="builtin"),
    wordlist: UploadFile | None = File(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Run StegSeek with an optional server wordlist or one temporary upload."""
    record = _load_case(db, record_id)
    report = json.loads(record.report_json or "{}")
    stego = report.setdefault("steganography", {})
    detected_format = str((report.get("file") or {}).get("detected_format") or "")

    with tempfile.TemporaryDirectory(prefix="iiads-wordlist-") as temp_name:
        if wordlist_source == "builtin":
            if not STEGO_WORDLIST_PATH.is_file():
                raise HTTPException(
                    status_code=503,
                    detail="The default dictionary is unavailable. Select and upload a custom TXT wordlist.",
                )
            selected = STEGO_WORDLIST_PATH
            label = advanced_stego_tools.password_recovery_options(detected_format)["builtin_label"]
        elif wordlist_source == "custom":
            if wordlist is None or not wordlist.filename:
                raise HTTPException(status_code=422, detail="Choose a custom wordlist file first.")
            suffix = Path(wordlist.filename).suffix.lower()
            if suffix not in {".txt", ".lst", ".dic"}:
                raise HTTPException(status_code=422, detail="Custom wordlists must be .txt, .lst or .dic files.")
            limit = int(STEGO_CUSTOM_WORDLIST_MAX_MB * 1024 * 1024)
            selected = Path(temp_name) / "custom-wordlist.txt"
            size = 0
            with selected.open("wb") as destination:
                while chunk := wordlist.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Custom wordlists are limited to {STEGO_CUSTOM_WORDLIST_MAX_MB:g} MB.",
                        )
                    destination.write(chunk)
            if size == 0:
                raise HTTPException(status_code=422, detail="The custom wordlist is empty.")
            normalized = Path(temp_name) / "normalized-wordlist.txt"
            has_password = False
            try:
                # Stream large TXT uploads; universal-newline decoding removes
                # Windows CRLF and utf-8-sig removes only the leading BOM.
                with selected.open("r", encoding="utf-8-sig") as source, normalized.open("wb") as destination:
                    while text := source.read(1024 * 1024):
                        if "\x00" in text:
                            raise HTTPException(status_code=422, detail="The wordlist must be plain text, one password per line.")
                        has_password = has_password or bool(text.strip())
                        destination.write(text.encode("utf-8"))
            except UnicodeError as exc:
                raise HTTPException(status_code=422, detail="Save the wordlist as UTF-8 plain text, one password per line.") from exc
            if not has_password:
                raise HTTPException(status_code=422, detail="The wordlist contains no passwords.")
            selected = normalized
            label = clean_text(Path(wordlist.filename).name, max_length=160) or "Custom wordlist"
        else:
            raise HTTPException(status_code=422, detail="wordlist_source must be 'builtin' or 'custom'.")

        try:
            result = advanced_stego_tools.recover_steghide_password(
                _case_image_path(record),
                detected_format,
                selected,
                wordlist_label=label,
                case_id=record.id,
            )
        except advanced_stego_tools.StegoToolBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    stego["password_recovery"] = result
    if result.get("recovered"):
        stego["payload_recovery"] = {
            "recovered": True,
            "text": result.get("text_preview"),
            "method": "StegSeek / Steghide password recovery",
            "length_bytes": result.get("size_bytes"),
            "download_url": result.get("artifact_url"),
            "download_name": result.get("artifact_name"),
            "note": "The passphrase matched and the hidden file was extracted.",
        }
        stego["verdict"] = "payload_recovered"
        stego["suspicious"] = True
        stego["message"] = "A password-protected hidden payload was recovered."

    saved = _save_stego_update(db, record, report)
    write_audit(
        db,
        action="case.steganography_password_recovery",
        actor=current_user,
        case_id=record.id,
        request=request,
        detail=f"{label}: {result.get('status')}",
    )
    return {"record_id": record.id, "steganography": saved, "risk_assessment": report.get("risk_assessment")}


@router.get("/report/{record_id}/steganography/recovery-options")
def steganography_recovery_options(
    record_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = _load_case(db, record_id)
    report = json.loads(record.report_json or "{}")
    return advanced_stego_tools.password_recovery_options((report.get("file") or {}).get("detected_format", ""))


@router.delete("/report/{record_id}")
def delete_report(
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Removes a case and every artifact it generated.

    Admin only, on purpose. An examiner who could analyse an image and then
    erase the result could quietly drop any finding they did not like, so
    deletion sits with an accountable role and is written to the audit log.
    Ordinary expiry is handled by the TTL reaper, not by anyone's judgement.
    """
    record = db.query(ImageRecord).filter(ImageRecord.id == record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Report not found.")

    filename = record.original_filename
    removed = delete_case_artifacts(record)
    db.delete(record)
    db.commit()

    write_audit(
        db, action="case.deleted", actor=current_user, case_id=record_id, request=request,
        detail=f"{filename}: {len(removed)} artifact file(s) deleted",
    )
    return {"deleted": True, "record_id": record_id, "artifacts_removed": len(removed)}


# ---------------------------------------------------------------------------
# Confirmed sources (Modules 07 / 11)
#
# The providers return leads, not findings. Deciding which of thirty visually
# similar pages is actually the earlier publication needs a person to open them
# and look, and that judgement is worth nothing to the case unless it lands in
# the report. These four routes are that step: open a match, decide, add it.
# ---------------------------------------------------------------------------
class SourceIn(BaseModel):
    """One confirmed link. Everything except the URL is optional, so the same
    endpoint serves both the Add button on a match row (which forwards what the
    provider reported) and a URL typed in by hand."""

    url: str = Field(max_length=2048)
    region: str = "manual"
    title: str | None = Field(default=None, max_length=512)
    website: str | None = Field(default=None, max_length=255)
    thumbnail: str | None = Field(default=None, max_length=2048)
    found_by: list[str] | None = None
    similarity_percent: int | None = Field(default=None, ge=0, le=100)
    date_discovered: str | None = Field(default=None, max_length=64)
    date_source: str | None = Field(default=None, max_length=255)
    assessment: str | None = None
    note: str | None = Field(default=None, max_length=2000)


class SourcePatch(BaseModel):
    """The examiner's reading of a page, refined after adding it."""

    assessment: str | None = None
    note: str | None = Field(default=None, max_length=2000)


def _source_payload(source: CaseSource) -> dict:
    return {
        "id": source.id,
        "region": source.region,
        "url": source.url,
        "title": source.title,
        "website": source.website,
        "thumbnail": source.thumbnail,
        "found_by": [p for p in (source.found_by or "").split(", ") if p],
        "similarity_percent": source.similarity_percent,
        "date_discovered": source.date_discovered,
        "date_source": source.date_source,
        "assessment": source.assessment,
        "assessment_label": _ASSESSMENTS.get(source.assessment or "") or "Kept for review",
        "note": source.note,
        "added_by": source.added_by_username,
        "added_at": source.added_at.isoformat() if source.added_at else None,
        "updated_at": source.updated_at.isoformat() if source.updated_at else None,
    }


def _clean_url(raw: str) -> str:
    """Only real web links go in a report.

    A relative path, a javascript: handler or a data: blob would either not
    resolve for whoever reads the report later or would smuggle script into
    anything that renders it, so the scheme is checked rather than assumed.
    """
    url = clean_text(raw, max_length=2048) or ""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(
            status_code=422,
            detail="A source must be a full http:// or https:// link.",
        )
    return url


def _clean_assessment(value: str | None) -> str | None:
    if value in (None, "", "null"):
        return None
    if value not in _ASSESSMENTS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown assessment. Use one of: {', '.join(sorted(_ASSESSMENTS))}.",
        )
    return value


@router.get("/report/{record_id}/sources")
def list_sources(
    record_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = _load_case(db, record_id)
    return [_source_payload(s) for s in record.sources]


@router.post("/report/{record_id}/sources", status_code=201)
def add_source(
    record_id: int,
    payload: SourceIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Puts a link the examiner has checked into the case report."""
    record = _load_case(db, record_id)

    if payload.region not in _SOURCE_REGIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown surface. Use one of: {', '.join(sorted(_SOURCE_REGIONS))}.",
        )
    url = _clean_url(payload.url)

    existing = next((s for s in record.sources if s.url == url), None)
    if existing:
        # Adding the same link twice is a double click, not an error - and the
        # caller still needs the row it already has.
        return _source_payload(existing)

    source = CaseSource(
        case_id=record.id,
        region=payload.region,
        url=url,
        title=clean_text(payload.title, max_length=512),
        website=clean_text(payload.website, max_length=255),
        thumbnail=clean_text(payload.thumbnail, max_length=2048),
        found_by=clean_text(
            ", ".join(clean_text(item, max_length=80) or "" for item in payload.found_by[:20]),
            max_length=1000,
        ) if payload.found_by else None,
        similarity_percent=payload.similarity_percent,
        date_discovered=clean_text(payload.date_discovered, max_length=64),
        date_source=clean_text(payload.date_source, max_length=255),
        assessment=_clean_assessment(payload.assessment),
        note=clean_text(payload.note, max_length=2000),
        added_by_id=current_user.id,
        added_by_username=current_user.username,
    )
    db.add(source)
    try:
        db.commit()
    except IntegrityError:
        # Two clicks racing each other: the unique constraint is the referee.
        db.rollback()
        source = db.query(CaseSource).filter(
            CaseSource.case_id == record.id, CaseSource.url == url
        ).first()
        if source is None:
            raise
        return _source_payload(source)
    db.refresh(source)

    write_audit(
        db, action="case.source_added", actor=current_user, case_id=record.id, request=request,
        detail=f"{payload.region}: {url}",
    )
    return _source_payload(source)


@router.patch("/report/{record_id}/sources/{source_id}")
def update_source(
    record_id: int,
    source_id: int,
    payload: SourcePatch,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = _load_case(db, record_id)
    source = next((s for s in record.sources if s.id == source_id), None)
    if source is None:
        raise HTTPException(status_code=404, detail="That source is not on this case.")

    source.assessment = _clean_assessment(payload.assessment)
    source.note = clean_text(payload.note, max_length=2000)
    source.updated_at = dt.datetime.utcnow()
    db.commit()
    db.refresh(source)

    write_audit(
        db, action="case.source_annotated", actor=current_user, case_id=record.id, request=request,
        detail=f"{source.url} -> {source.assessment or 'kept for review'}",
    )
    return _source_payload(source)


@router.delete("/report/{record_id}/sources/{source_id}")
def remove_source(
    record_id: int,
    source_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = _load_case(db, record_id)
    source = next((s for s in record.sources if s.id == source_id), None)
    if source is None:
        raise HTTPException(status_code=404, detail="That source is not on this case.")

    url = source.url
    db.delete(source)
    db.commit()

    # Removing a link the examiner had confirmed is itself a change to the
    # report's conclusions, so it is audited exactly like adding one.
    write_audit(
        db, action="case.source_removed", actor=current_user, case_id=record.id, request=request,
        detail=url,
    )
    return {"deleted": True, "id": source_id}


@router.get("/report/{record_id}/pdf")
def get_report_pdf(
    record_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Renders the dashboard for this case into a downloadable PDF, including
    the matched device photo/specs pulled from the lookup cache rather than
    re-calling the external API at export time (spec section 4.1)."""
    record = _load_case(db, record_id)
    report = _read_report(record)
    report["evidence_sources"] = [_source_payload(s) for s in record.sources]

    # The device block stored at analysis time predates the enrichment that
    # fills in the gallery and full configuration; the cache row is current.
    if record.device_model:
        from app.services import device_lookup

        manufacturer = (report.get("metadata", {}).get("camera_device", {}) or {}).get("manufacturer")
        report["device_lookup"] = device_lookup.lookup_device(db, record.device_model, manufacturer)

    pdf_bytes = generate_report_pdf(
        report,
        record_id=record.id,
        created_at=record.created_at.strftime("%d %b %Y, %H:%M") if record.created_at else None,
        case_number=record.case_number,
        lifecycle=_lifecycle_payload(record),
        exported_by=current_user.username,
    )

    write_audit(
        db, action="case.report_exported", actor=current_user, case_id=record.id, request=request,
        detail=f"{record.original_filename} exported as PDF",
    )

    filename = f"{record.case_number or f'image-integrity-report-{record_id}'}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
