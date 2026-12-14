"""Case intake endpoint and fault-tolerant image-analysis pipeline."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import uuid
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.cache import cache_get, cache_set
from app.config import (
    ANALYSIS_CONCURRENCY,
    BROWSER_PREVIEW_MAX_EDGE,
    MAX_UPLOAD_SIZE_BYTES,
    MAX_UPLOAD_SIZE_MB,
    REPORT_TTL_HOURS,
    SOURCE_SEARCH_REGIONS,
    STATIC_DIR,
    UPLOAD_DIR,
)
from app.database import get_db
from app.models import ImageRecord, User
from app.security import get_current_user, write_audit
from app.services import (
    ai_detection,
    device_access,
    device_lookup,
    ela,
    face_detection,
    gps,
    hashing,
    imaging,
    integrity,
    consistency,
    manipulation,
    metadata as metadata_service,
    ocr as ocr_service,
    preprocessing,
    risk_engine,
    segmentation,
    source_search,
    steganography,
)
from app.services.serialization import clean_text, sanitize_for_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["analysis"])

_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_ANALYSIS_STATUS_TTL_SECONDS = 60 * 60
_ANALYSIS_STATUS_KEY_PREFIX = "analysis-status:"
_ANALYSIS_PROGRESS_MODULES = (
    "metadata", "metadata_consistency", "gps", "integrity", "ela", "editing", "hashing",
    "steganography", "ai_detection", "face_detection", "ocr", "source_search",
)
# Pillow/OpenCV work is memory-heavy. This global gate protects concurrent
# requests as well as the modules inside one request.
_PIXEL_ANALYSIS_SLOTS = asyncio.Semaphore(ANALYSIS_CONCURRENCY)


def _request_analysis_id(request: Request) -> str | None:
    """Normalize the optional frontend correlation ID to a canonical UUID."""
    value = request.headers.get("x-analysis-request-id")
    if not value:
        return None
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _set_analysis_status(
    request_id: str | None,
    user_id: int,
    status: str,
    *,
    record_id: int | None = None,
    phase: str | None = None,
    modules: dict | None = None,
) -> None:
    """Keep short-lived recovery state without changing the report schema."""
    if not request_id:
        return
    value = {"user_id": user_id, "status": status}
    if record_id is not None:
        value["record_id"] = record_id
    if phase is not None:
        value["phase"] = phase
    if modules is not None:
        value["modules"] = modules
    try:
        cache_set(
            f"{_ANALYSIS_STATUS_KEY_PREFIX}{request_id}",
            json.dumps(value),
            ttl_seconds=_ANALYSIS_STATUS_TTL_SECONDS,
        )
    except Exception:  # noqa: BLE001 - recovery state must not fail a saved case
        logger.exception("Could not update recovery state for analysis %s", request_id)


def _search_regions(
    raw_bytes: bytes, preview_url: str, split: dict, *, include_bytes: bool = True
) -> list[dict]:
    regions: list[dict] = []
    if "full" in SOURCE_SEARCH_REGIONS:
        full_region = {
            "region": "full",
            "label": "Full image (as uploaded)",
            "image_url": preview_url,
            "display_url": preview_url,
        }
        if include_bytes:
            full_region["bytes"] = source_search.prepare_full_image(raw_bytes)
        regions.append(full_region)

    for name in ("subject", "background"):
        cut = (split.get("regions") or {}).get(name)
        if name in SOURCE_SEARCH_REGIONS and cut and cut.get("bytes"):
            region = {
                "region": name,
                "label": cut["label"],
                "image_url": cut["search_image_url"],
                "display_url": cut.get("url") or cut["search_image_url"],
            }
            if include_bytes:
                region["bytes"] = cut["bytes"]
            regions.append(region)
    return regions


async def _run_module(
    name: str,
    function: Callable,
    args: tuple,
    fallback: Callable[[str], dict],
    *,
    heavy: bool = False,
    skip_reason: str | None = None,
    skip_status: str = "limited",
    progress_key: str | None = None,
    on_progress: Callable[[str, str, str | None], Awaitable[None]] | None = None,
    completion_deferred: bool = False,
    progress_message: str | None = None,
) -> tuple[dict, dict]:
    """Run one optional analyzer without letting it abort the whole case."""
    async def publish(status: str, message: str | None = None) -> None:
        if progress_key and on_progress:
            await on_progress(progress_key, status, message)

    if skip_reason:
        await publish(skip_status, skip_reason)
        return fallback(skip_reason), {
            "module": name,
            "status": skip_status,
            "message": skip_reason,
        }
    try:
        if heavy:
            async with _PIXEL_ANALYSIS_SLOTS:
                await publish("running", progress_message)
                value = await run_in_threadpool(function, *args)
        else:
            await publish("running", progress_message)
            value = await run_in_threadpool(function, *args)
        status, message = _module_progress_result(name, value)
        if completion_deferred:
            await publish("running", message or progress_message)
        else:
            await publish(status, message)
        return value, {"module": name, "status": status, "message": message}
    except Exception:  # noqa: BLE001 - module isolation is the contract
        logger.exception("%s failed while analyzing an otherwise valid upload", name)
        note = f"{name} could not process this image."
        await publish("unavailable", note)
        return fallback(note), {
            "module": name,
            "status": "unavailable",
            "message": note,
        }


def _module_progress_result(name: str, result: dict) -> tuple[str, str | None]:
    """Translate a completed analyzer response into an honest live state."""
    message = result.get("message")
    if name == "AI/deepfake detection" and result.get("available") is False:
        status = "limited" if result.get("status") == "not_configured" else "unavailable"
        return status, message or result.get("disclaimer")
    if name in {"Metadata", "Face detection", "Embedded text"} and result.get("available") is False:
        return "unavailable", message
    if name == "GPS" and result.get("status") in {"limited", "unavailable"}:
        return result["status"], message
    if name == "Error level analysis":
        if result.get("available") is False:
            return "unavailable", message
        if result.get("coverage") == "png_pixel_residual":
            return "complete", message
        if result.get("coverage") == "non_jpeg" or result.get("applicable") is False:
            return "not_applicable", message
        if result.get("counts_toward_risk") is False:
            return "limited", message
    if name == "Subject/background split":
        if result.get("quality") == "failed":
            return "limited", message
        if result.get("available") is False:
            return "unavailable", message
        if result.get("reliable") is False:
            return "limited", message
    if name == "Reverse image search":
        return result["status"], message
    if name == "Editing / manipulation indicators":
        if result.get("status") in {"limited", "unavailable"}:
            return result["status"], result.get("message")
        checks = result.get("checks") or {}
        incomplete = [check["message"] for check in checks.values() if check.get("status") in {"limited", "unavailable"} and check.get("message")]
        if incomplete:
            return "limited", " ".join(incomplete)
    if name == "Hashing" and not result.get("phash_available", True):
        return "limited", result.get("phash_note")
    if name == "Steganography":
        status = result.get("analysis_status")
        if status == "unavailable":
            return "unavailable", result.get("message")
        if status not in {None, "complete"}:
            incomplete = list(dict.fromkeys(
                check["name"] for check in result.get("checks", [])
                if check.get("status") in {"limited", "unavailable"} and check.get("name")
            ))
            explanation = "Incomplete checks: " + ", ".join(incomplete) + "." if incomplete else ""
            if not explanation:
                spa = result.get("aletheia") or {}
                explanation = spa.get("message", "") if spa.get("status") == "not_applicable" and not result.get("jpeg_dct") else ""
            return "limited", " ".join(filter(None, [explanation, message]))
    return "complete", None


def _metadata_fallback(pre: preprocessing.PreprocessResult, note: str) -> dict:
    return {
        "available": False,
        "has_exif": None,
        "basic_information": {
            "file_name": pre.original_filename,
            "file_type": pre.detected_format,
            "file_size_bytes": pre.file_size_bytes,
            "width": pre.width,
            "height": pre.height,
            "resolution": pre.resolution,
            "aspect_ratio": pre.aspect_ratio,
        },
        "date_time": {},
        "camera_device": {},
        "camera_settings": {},
        "software_tag": None,
        "raw_exif_tag_count": None,
        "message": note,
    }


def _gps_fallback(note: str) -> dict:
    return {
        "available": False, "message": note, "coordinate_source": None,
        "coordinates_inferred": False, "latitude": None, "longitude": None,
        "altitude_m": None, "direction_deg": None, "timestamp_utc": None,
        "place_name": None, "geocoder": None, "map_embed_available": False,
    }


def _ela_fallback(note: str) -> dict:
    return {
        "available": False, "applicable": False, "counts_toward_risk": False,
        "suspicious_score": None, "heatmap_url": None, "ela_image_url": None, "message": note,
    }


def _manipulation_fallback(note: str) -> dict:
    return {
        "available": False, "status": "unavailable", "label": "Analysis unavailable",
        "message": note, "analysis_scale": None, "checks": {}, "indicators": [],
        "preview_url": None,
        "disclaimer": "Editing checks did not complete. No conclusion about editing was drawn.",
    }


def _stego_fallback(note: str) -> dict:
    return {
        "available": False,
        "analysis_status": "unavailable",
        "verdict": "unavailable",
        "suspicious": False,
        "indicators": [],
        "checks": [],
        "lsb_applicable": False,
        "payload_recovery": None,
        "aletheia": None,
        "external_tools": None,
        "message": note,
        "disclaimer": "No steganography conclusion was drawn because this analyzer did not complete.",
    }


def _ai_fallback(note: str) -> dict:
    return {
        "available": False, "probability_percent": None,
        "face_manipulation_percent": None, "message": note,
    }


def _faces_fallback(note: str) -> dict:
    return {
        "available": False,
        "detections": [],
        "counts": {},
        "total_detected": 0,
        "annotated_image_url": None,
        "analysis_scale": None,
        "detector": None,
        "note": note,
        "message": note,
    }


def _ocr_fallback(note: str) -> dict:
    return {
        "available": False, "regions": [], "counts": {},
        "annotated_image_url": None, "message": note,
    }


def _split_fallback(note: str) -> dict:
    return {"available": False, "regions": {}, "method": None, "message": note}


def _search_fallback(note: str) -> dict:
    return {
        "available": False, "regions": [], "providers": [], "matches": [],
        "configured": False, "total_matches": 0, "message": note,
    }


def _duplicate_fallback(total: int, note: str) -> dict:
    return {
        "compared_against": total, "match_found": False, "match_type": None,
        "available": False, "matched_record_id": None, "match_basis": [],
        "compared_hashes": [],
        "hamming_distance": None, "message": note,
    }


def _safe_audit(db: Session, **kwargs) -> None:
    try:
        write_audit(db, **kwargs)
    except Exception:  # noqa: BLE001 - audit failure must not disguise API result
        db.rollback()
        logger.exception("Could not write audit entry")


def _cleanup_generated_files(report: dict | None, upload_path, *extra_paths) -> None:
    """Remove request-owned artifacts when the database transaction fails."""
    try:
        upload_path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove failed upload artifact %s", upload_path)
    for path in extra_paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove failed generated artifact %s", path)
    if not report:
        return
    generated_roots = {"uploads", "ela", "faces", "ocr", "stego", "segments", "enhanced"}

    def visit(value):
        if isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str) and value.startswith("/static/"):
            relative = value.removeprefix("/static/").replace("\\", "/")
            if relative.split("/", 1)[0] not in generated_roots:
                return
            target = (STATIC_DIR / relative).resolve()
            try:
                if STATIC_DIR.resolve() in target.parents:
                    target.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove failed report artifact %s", target)

    visit(report)


@router.post("/analyze")
async def analyze_image(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    analysis_request_id = _request_analysis_id(request)
    user_id = current_user.id
    progress_modules = {
        key: {"status": "pending", "message": None}
        for key in _ANALYSIS_PROGRESS_MODULES
    }
    progress_phase = "receiving"
    progress_lock = asyncio.Lock()

    async def publish_module_progress(key: str, status: str, message: str | None = None) -> None:
        if not analysis_request_id:
            return
        async with progress_lock:
            progress_modules[key] = {"status": status, "message": message}
            snapshot = {name: dict(value) for name, value in progress_modules.items()}
            try:
                await run_in_threadpool(
                    _set_analysis_status,
                    analysis_request_id,
                    user_id,
                    "processing",
                    phase=progress_phase,
                    modules=snapshot,
                )
            except Exception:  # noqa: BLE001 - progress reporting must not stop analysis
                logger.exception("Could not publish live status for analysis %s", analysis_request_id)

    async def set_progress_phase(phase: str) -> None:
        nonlocal progress_phase
        if not analysis_request_id:
            return
        async with progress_lock:
            progress_phase = phase
            snapshot = {name: dict(value) for name, value in progress_modules.items()}
            try:
                await run_in_threadpool(
                    _set_analysis_status,
                    analysis_request_id,
                    user_id,
                    "processing",
                    phase=phase,
                    modules=snapshot,
                )
            except Exception:  # noqa: BLE001 - progress reporting must not stop analysis
                logger.exception("Could not publish analysis phase for %s", analysis_request_id)

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_UPLOAD_SIZE_BYTES + _MULTIPART_OVERHEAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the maximum allowed size of {MAX_UPLOAD_SIZE_MB} MB.",
        )

    await set_progress_phase("receiving")

    # Bound memory even when a client omits or lies about Content-Length.
    try:
        raw_bytes = await file.read(MAX_UPLOAD_SIZE_BYTES + 1)
    finally:
        await file.close()
    if len(raw_bytes) > MAX_UPLOAD_SIZE_BYTES:
        _set_analysis_status(analysis_request_id, user_id, "failed")
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the maximum allowed size of {MAX_UPLOAD_SIZE_MB} MB.",
        )

    try:
        async with _PIXEL_ANALYSIS_SLOTS:
            pre = await run_in_threadpool(
                preprocessing.preprocess_upload, raw_bytes, file.filename, file.content_type
            )
    except preprocessing.UploadValidationError as exc:
        _set_analysis_status(analysis_request_id, user_id, "failed")
        _safe_audit(
            db, action="case.upload_rejected", actor=current_user, request=request,
            detail=f"{clean_text(file.filename, max_length=255) or 'unnamed upload'}: {exc}",
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    storage_id = uuid.uuid4().hex
    stored_filename = f"{storage_id}{pre.canonical_extension}"
    upload_path = UPLOAD_DIR / stored_filename
    try:
        await run_in_threadpool(upload_path.write_bytes, raw_bytes)
    except OSError as exc:
        _set_analysis_status(analysis_request_id, user_id, "failed")
        _cleanup_generated_files(None, upload_path)
        logger.exception("Could not persist validated upload")
        raise HTTPException(
            status_code=503,
            detail="The image was valid, but storage is temporarily unavailable.",
        ) from exc
    await set_progress_phase("preparing")
    original_url = f"/static/uploads/{stored_filename}"
    preview_path = UPLOAD_DIR / f"{storage_id}_preview.jpg"
    preview_url = original_url
    preview_info = None
    if pre.pixel_analysis_supported:
        try:
            async with _PIXEL_ANALYSIS_SLOTS:
                preview_info = await run_in_threadpool(
                    imaging.write_browser_preview,
                    raw_bytes,
                    preview_path,
                    BROWSER_PREVIEW_MAX_EDGE,
                )
            preview_url = f"/static/uploads/{preview_path.name}"
            pre.pipeline_steps.append({
                "step": "Browser Preview",
                "status": "ok",
                "detail": (
                    f"upright JPEG {preview_info['width']}x{preview_info['height']} "
                    f"at {preview_info['scale']:.1%} scale"
                ),
            })
        except Exception as exc:  # noqa: BLE001 - analysis can use original bytes
            logger.warning("Could not create browser preview; serving original file: %s", exc)
            # Pillow can create the destination before failing during encode.
            # Do not leave an unreferenced partial JPEG in persistent storage.
            try:
                preview_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove partial browser preview %s", preview_path)
            pre.pipeline_steps.append({
                "step": "Browser Preview",
                "status": "limited",
                "detail": "A normalized preview could not be generated; the original file is served.",
            })
    else:
        pre.pipeline_steps.append({
            "step": "Browser Preview",
            "status": "limited",
            "detail": pre.pixel_analysis_note,
        })
    report: dict | None = None

    try:
        limited = pre.pixel_analysis_note if not pre.pixel_analysis_supported else None
        search_ready = source_search.is_search_ready()
        split_required = source_search.needs_subject_background_regions(
            SOURCE_SEARCH_REGIONS
        )
        split_skip = (
            limited if split_required else
            "No enabled, configured source-search provider requires subject or background regions."
        )
        await set_progress_phase("analysis")
        outcomes = await asyncio.gather(
            _run_module(
                "Metadata", metadata_service.extract_metadata,
                (raw_bytes, pre.original_filename, pre.detected_format),
                lambda note: _metadata_fallback(pre, note),
                progress_key="metadata", on_progress=publish_module_progress,
            ),
            _run_module(
                "GPS", gps.extract_gps, (raw_bytes,), _gps_fallback,
                progress_key="gps", on_progress=publish_module_progress,
            ),
            _run_module(
                "Error level analysis", ela.run_ela, (raw_bytes, pre.detected_format),
                _ela_fallback, heavy=True, skip_reason=limited,
                progress_key="ela", on_progress=publish_module_progress,
            ),
            _run_module(
                "Editing / manipulation indicators", manipulation.analyze_manipulation,
                (raw_bytes, pre.detected_format), _manipulation_fallback,
                heavy=True, skip_reason=limited,
                progress_key="editing", on_progress=publish_module_progress,
                completion_deferred=pre.detected_format == "JPEG",
            ),
            _run_module(
                "Hashing", hashing.compute_hashes,
                (raw_bytes, pre.sha256, pre.pixel_analysis_supported),
                lambda note: {
                    **hashing.compute_hashes(raw_bytes, pre.sha256, False),
                    "phash_note": note,
                },
                heavy=pre.pixel_analysis_supported,
                progress_key="hashing", on_progress=publish_module_progress,
                completion_deferred=True,
                progress_message="Computing hashes; duplicate lookup follows.",
            ),
            # This still runs for a huge raster: its own guard performs only
            # byte/container checks and does not decode pixels above its limit.
            _run_module(
                "Steganography", steganography.detect_steganography,
                (raw_bytes, pre.detected_format, pre.width, pre.height),
                _stego_fallback, heavy=True,
                progress_key="steganography", on_progress=publish_module_progress,
            ),
            _run_module(
                "AI/deepfake detection", ai_detection.analyze_ai_likelihood,
                (raw_bytes,), _ai_fallback, heavy=True, skip_reason=limited,
                progress_key="ai_detection", on_progress=publish_module_progress,
            ),
            _run_module(
                "Face detection", face_detection.detect_faces_and_objects,
                (raw_bytes,), _faces_fallback, heavy=True, skip_reason=limited,
                progress_key="face_detection", on_progress=publish_module_progress,
            ),
            _run_module(
                "Embedded text", ocr_service.detect_embedded_text,
                (raw_bytes,), _ocr_fallback, heavy=True, skip_reason=limited,
                progress_key="ocr", on_progress=publish_module_progress,
            ),
            _run_module(
                "Subject/background split", segmentation.split_subject_and_background,
                (raw_bytes,), _split_fallback, heavy=True, skip_reason=split_skip,
                skip_status="limited" if split_required else "not_applicable",
                progress_key="source_search" if split_required else None, on_progress=publish_module_progress,
                completion_deferred=True,
                progress_message="Preparing image regions for source search.",
            ),
        )
        (
            (meta, meta_status),
            (gps_result, gps_status),
            (ela_result, ela_status),
            (manipulation_result, manipulation_status),
            (hashes, hash_status),
            (stego_result, stego_status),
            (ai_result, ai_status),
            (faces_result, faces_status),
            (ocr_result, ocr_status),
            (split_result, split_status),
        ) = outcomes
        if pre.detected_format == "JPEG" and manipulation_result.get("checks"):
            manipulation.include_jpeg_check(manipulation_result, ela_result, ela_status["status"])
            state, detail = _module_progress_result("Editing / manipulation indicators", manipulation_result)
            manipulation_status.update(status=state, message=detail)
            await publish_module_progress("editing", state, detail)
        reported_software = meta.get("software_tag")
        software_source = "EXIF Software" if reported_software else None
        if not reported_software:
            reported_software = (meta.get("xmp_metadata") or {}).get("software")
            software_source = "XMP Software" if reported_software else None
        if not reported_software:
            reported_software = (meta.get("container_metadata") or {}).get("software")
            software_source = "container Software" if reported_software else None
        manipulation_result["software_attribution"] = (
            {
                "status": "metadata_reported",
                "name": reported_software,
                "source": software_source,
                "attribution_authenticated": False,
            }
            if reported_software else
            {
                "status": "unknown",
                "name": None,
                "source": None,
                "attribution_authenticated": False,
            }
        )
        manipulation_result["suspected_manipulation"] = bool(
            manipulation_result.get("status") == "review"
            or ela_result.get("suspicious_region_note")
        )
        module_status = [
            meta_status, gps_status, ela_status, manipulation_status, hash_status, stego_status,
            ai_status, faces_status, ocr_status, split_status,
        ]

        # These low-cost metadata checks follow extraction and finish before
        # reverse-image search, matching their position in the report flow.
        await publish_module_progress(
            "metadata_consistency", "running", "Comparing metadata dates and camera fields."
        )
        try:
            consistency_result = consistency.analyze_metadata_consistency(meta, ocr_result)
            consistency_status = {
                "module": "Metadata consistency",
                "status": "complete" if consistency_result.get("available") is not False else "unavailable",
                "message": consistency_result.get("message"),
            }
            module_status.append(consistency_status)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Metadata consistency aggregation failed")
            consistency_result = {
                "available": False, "warnings": [], "observations": [], "checks": [], "has_warnings": False,
                "message": f"Metadata consistency could not be evaluated: {clean_text(exc)}",
            }
            consistency_status = {
                "module": "Metadata consistency", "status": "unavailable",
                "message": consistency_result["message"],
            }
            module_status.append(consistency_status)
        attribution_review_checks = {
            "Visible date stamp vs capture date",
            "EXIF vs XMP dates",
            "XMP vs container dates",
            "Container vs EXIF dates",
            "EXIF vs XMP camera fields",
            "EXIF vs container camera fields",
        }
        if any(
            check.get("check") in attribution_review_checks and check.get("status") == "note"
            for check in (consistency_result.get("checks") or [])
        ):
            manipulation_result["suspected_manipulation"] = True
        if manipulation_result["suspected_manipulation"]:
            attribution = manipulation_result["software_attribution"]
            software_note = (
                f"Embedded metadata reports software '{attribution['name']}' in {attribution['source']}. "
                "That value is unauthenticated."
                if attribution.get("status") == "metadata_reported" and attribution.get("name") else
                "Software attribution is unknown because the file lacks an embedded software value."
            )
            manipulation_result["software_attribution_note"] = software_note
            manipulation_result["message"] = " ".join(
                text for text in (manipulation_result.get("message"), software_note) if text
            )
        await publish_module_progress(
            "metadata_consistency", consistency_status["status"], consistency_status.get("message")
        )

        await publish_module_progress(
            "integrity", "running", "Reviewing metadata coverage and software provenance."
        )
        try:
            integrity_result = integrity.analyze_metadata_integrity(meta, manipulation_result)
            integrity_status = {
                "module": "Metadata integrity",
                "status": "complete" if integrity_result.get("available") is not False else "unavailable",
                "message": integrity_result.get("message"),
            }
            module_status.append(integrity_status)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Metadata integrity aggregation failed")
            integrity_result = {
                "available": False, "warnings": [], "observations": [], "checks": [], "has_warnings": False,
                "message": f"Metadata integrity could not be evaluated: {clean_text(exc)}",
            }
            integrity_status = {
                "module": "Metadata integrity", "status": "unavailable",
                "message": integrity_result["message"],
            }
            module_status.append(integrity_status)
        await publish_module_progress(
            "integrity", integrity_status["status"], integrity_status.get("message")
        )

        search_skip = limited
        await publish_module_progress(
            "source_search", "running",
            "Searching the full image and prepared regions."
            if search_ready else "Online source search is unavailable; image preparation was skipped."
        )
        search_result, search_status = await _run_module(
            "Reverse image search",
            lambda: source_search.search_all_regions(
                _search_regions(
                    raw_bytes, preview_url, split_result, include_bytes=search_ready
                )
            ),
            (),
            _search_fallback,
            heavy=search_ready,
            skip_reason=search_skip,
            progress_key="source_search",
            on_progress=publish_module_progress,
            progress_message="Searching configured image-source providers.",
        )
        module_status.append(search_status)
        search_result.setdefault("status", search_status["status"])
        for region in (split_result.get("regions") or {}).values():
            region.pop("bytes", None)

        try:
            duplicate_result = hashing.check_duplicates(
                db, hashes["sha256"], hashes.get("phash"), md5=hashes.get("md5")
            )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.exception("Duplicate lookup failed")
            duplicate_result = _duplicate_fallback(
                0, f"Duplicate lookup was unavailable ({clean_text(exc, max_length=200)})."
            )
        if duplicate_result.get("available") is False and hash_status["status"] != "unavailable":
            hash_status.update(status="limited", message=duplicate_result.get("message"))
        await publish_module_progress(
            "hashing", hash_status["status"], hash_status.get("message")
        )

        camera = meta.get("camera_device") or {}
        try:
            device_result = device_lookup.lookup_device(
                db, camera.get("model"), camera.get("manufacturer")
            )
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.exception("Device lookup failed")
            device_result = {
                "available": False,
                "message": f"Device lookup was unavailable ({clean_text(exc, max_length=200)}).",
            }

        await set_progress_phase("risk_scoring")
        risk = risk_engine.compute_risk(
            metadata=meta,
            gps=gps_result,
            metadata_integrity=integrity_result,
            metadata_consistency=consistency_result,
            ela=ela_result,
            hashing_duplicates=duplicate_result,
            steganography=stego_result,
            ai_detection=ai_result,
            ocr=ocr_result,
            manipulation=manipulation_result,
        )
        await set_progress_phase("saving")

        created_at = dt.datetime.utcnow()
        expires_at = created_at + dt.timedelta(hours=REPORT_TTL_HOURS)
        status_order = {
            name: index for index, name in enumerate((
                "Metadata", "Metadata consistency", "GPS", "Metadata integrity",
                "Error level analysis", "Editing / manipulation indicators", "Hashing",
                "Steganography", "AI/deepfake detection", "Face detection", "Embedded text",
                "Subject/background split", "Reverse image search",
            ))
        }
        module_status.sort(key=lambda row: status_order.get(row.get("module"), len(status_order)))
        if ela_result.get("coverage") == "png_pixel_residual":
            for row in module_status:
                if row.get("module") == "Error level analysis":
                    row["module"] = "PNG pixel variation"
        complete_modules = sum(row["status"] == "complete" for row in module_status)
        inapplicable_modules = sum(row["status"] == "not_applicable" for row in module_status)
        report = {
            "file": {
                "original_filename": pre.original_filename,
                "file_size_bytes": pre.file_size_bytes,
                "detected_format": pre.detected_format,
                "declared_content_type": pre.declared_content_type,
                "sniffed_mime": pre.sniffed_mime,
                "width": pre.width,
                "height": pre.height,
                "resolution": pre.resolution,
                "aspect_ratio": pre.aspect_ratio,
                "mode": pre.mode,
                "frame_count": pre.frame_count,
                "is_animated": pre.is_animated,
                "preview_url": preview_url,
                "preview_is_normalized": preview_url != original_url,
                "preview_width": preview_info.get("width") if preview_info else pre.width,
                "preview_height": preview_info.get("height") if preview_info else pre.height,
            },
            "preprocessing": {"pipeline_steps": pre.pipeline_steps},
            "analysis_health": {
                "status": "complete" if complete_modules + inapplicable_modules == len(module_status) else "partial",
                "completed": complete_modules,
                "not_applicable": inapplicable_modules,
                "total": len(module_status),
                "modules": module_status,
            },
            "metadata": meta,
            "gps": gps_result,
            "metadata_integrity": integrity_result,
            "metadata_consistency": consistency_result,
            "ela": ela_result,
            "manipulation": manipulation_result,
            "hashing": hashes,
            "duplicate_detection": duplicate_result,
            "steganography": stego_result,
            "ai_deepfake": ai_result,
            "face_object_detection": faces_result,
            "subject_background_split": split_result,
            "source_search": search_result,
            "embedded_text": ocr_result,
            "device_lookup": device_result,
            "evidence_sources": [],
            "risk_assessment": risk,
            "lifecycle": {
                "created_at": created_at.isoformat(),
                "expires_at": expires_at.isoformat(),
                "seconds_remaining": int(REPORT_TTL_HOURS * 3600),
                "retained": False,
                "ttl_hours": REPORT_TTL_HOURS,
                "note": (
                    f"This case report auto-destructs {REPORT_TTL_HOURS:g} hours after creation "
                    "unless an administrator retains it within the review window."
                ),
            },
        }
        report = sanitize_for_storage(
            report,
            preserve_text_paths={
                ("steganography", "payload_recovery", "text"),
            },
        )

        record = ImageRecord(
            original_filename=pre.original_filename,
            stored_filename=stored_filename,
            sha256=hashes["sha256"],
            md5=hashes["md5"],
            phash=hashes.get("phash") or "",
            file_size_bytes=pre.file_size_bytes,
            width=pre.width,
            height=pre.height,
            latitude=gps_result.get("latitude"),
            longitude=gps_result.get("longitude"),
            device_model=clean_text(camera.get("model"), max_length=500),
            risk_level=risk["risk_level"],
            risk_score=risk["risk_score"],
            report_json=None,
            created_at=created_at,
            expires_at=expires_at,
            retained=False,
            owner_id=user_id,
        )
        db.add(record)
        db.flush()
        record.case_number = f"IIADS-{created_at.strftime('%Y%m%d')}-{record.id:05d}"
        report["record_id"] = record.id
        report["case_number"] = record.case_number
        record.report_json = json.dumps(report, ensure_ascii=False, default=str)
        db.commit()
    except HTTPException:
        db.rollback()
        _set_analysis_status(analysis_request_id, user_id, "failed")
        _cleanup_generated_files(report, upload_path, preview_path)
        raise
    except Exception as exc:  # noqa: BLE001 - last-resort transaction boundary
        db.rollback()
        _set_analysis_status(analysis_request_id, user_id, "failed")
        _cleanup_generated_files(report, upload_path, preview_path)
        logger.exception("Validated image could not be finalized as a case")
        raise HTTPException(
            status_code=503,
            detail=(
                "The image was decoded successfully, but the case could not be saved. "
                "Please retry; no incomplete case was kept."
            ),
        ) from exc

    _set_analysis_status(
        analysis_request_id,
        user_id,
        "complete",
        record_id=report["record_id"],
        phase="complete",
        modules=progress_modules,
    )
    _safe_audit(
        db, action="case.created", actor=current_user, case_id=report["record_id"], request=request,
        detail=f"{pre.original_filename} -> {risk['risk_level']} ({risk['risk_score']} review points)",
    )
    try:
        device_access.record(db, request, current_user.username, event="case")
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Could not update device-access counter")
    return report


@router.get("/analyze/status/{request_id}")
def get_analysis_status(
    request_id: str,
    current_user: User = Depends(get_current_user),
):
    """Resolve a report after a gateway timed out waiting for the upload."""
    try:
        normalized_id = str(uuid.UUID(request_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail="Analysis request not found.") from exc

    raw_status = cache_get(f"{_ANALYSIS_STATUS_KEY_PREFIX}{normalized_id}")
    if raw_status is None:
        raise HTTPException(status_code=404, detail="Analysis request is no longer available.")
    try:
        status = json.loads(raw_status)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Analysis request is no longer available.") from exc
    if not isinstance(status, dict):
        raise HTTPException(status_code=404, detail="Analysis request is no longer available.")
    if status.get("user_id") != current_user.id:
        raise HTTPException(status_code=404, detail="Analysis request not found.")

    state = status.get("status")
    if state == "complete" and status.get("record_id") is not None:
        return {
            "status": "complete",
            "record_id": status["record_id"],
            "phase": status.get("phase"),
            "modules": status.get("modules") or {},
        }
    if state == "failed":
        return {"status": "failed", "phase": status.get("phase")}
    return {
        "status": "processing",
        "phase": status.get("phase"),
        "modules": status.get("modules") or {},
    }
