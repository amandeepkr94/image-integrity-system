"""Module 04A - Metadata Consistency Analysis.

Compares fields within the extracted metadata. A mismatch is a review signal,
not proof that an image or its metadata was manipulated.
"""
from datetime import date, datetime
import re

_TIMESTAMP_CONFLICT_TOLERANCE_SECONDS = 300

_CAMERA_BRANDS = {
    "canon": ("canon",),
    "nikon": ("nikon",),
    "sony": ("sony",),
    "fujifilm": ("fujifilm", "fuji photo film"),
    "olympus / om system": ("olympus", "om digital solutions", "om system"),
    "panasonic": ("panasonic", "lumix"),
    "leica": ("leica",),
    "ricoh / pentax": ("ricoh", "pentax"),
    "hasselblad": ("hasselblad",),
    "apple": ("apple", "iphone", "ipad"),
    "samsung": ("samsung", "galaxy"),
    "google": ("google", "pixel"),
    "huawei": ("huawei",),
    "xiaomi": ("xiaomi", "redmi", "poco"),
    "oneplus": ("oneplus",),
    "oppo": ("oppo",),
    "vivo": ("vivo",),
}


def analyze_metadata_consistency(metadata: dict, ocr: dict | None = None) -> dict:
    if metadata.get("available") is False:
        return {
            "available": False,
            "warnings": [],
            "observations": [],
            "checks": [],
            "has_warnings": False,
            "message": metadata.get("message") or "Metadata extraction did not complete.",
        }

    warnings = []
    observations = []
    checks = []
    date_time = metadata.get("date_time") or {}
    camera = metadata.get("camera_device") or {}

    # 1. Compare the three distinct EXIF date fields when present. These are
    # review signals: camera clocks, time zones, scanning and later exports can
    # legitimately make them differ.
    created = _try_parse(date_time.get("original_capture_date"))
    xmp_capture_values = [
        (name, _try_parse(date_time.get(key)))
        for name, key in (
            ("XMP DateCreated", "xmp_date_created"),
            ("XMP CreateDate", "xmp_create_date"),
            ("XMP DateTimeOriginal", "xmp_datetime_original"),
        )
        if date_time.get(key)
    ]
    container_capture = _try_parse(date_time.get("container_date_created"))
    container_modified = _try_parse(date_time.get("container_date_modified"))
    capture_reference = created
    capture_reference_source = "EXIF DateTimeOriginal" if created else None
    if capture_reference is None:
        capture_reference = next((value for _, value in xmp_capture_values if value), None)
        capture_reference_source = next(
            (name for name, value in xmp_capture_values if value), None
        )
    if capture_reference is None and container_capture:
        capture_reference = container_capture
        capture_reference_source = "image-container creation date"
    digitized = _try_parse(date_time.get("digitized_date"))
    modified = _try_parse(date_time.get("modification_date"))

    if created and digitized and (created.tzinfo is None) == (digitized.tzinfo is None):
        delta = abs((digitized - created).total_seconds())
        if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
            observations.append(
                f"The EXIF digitized timestamp differs from the original capture timestamp by "
                f"{_human_delta(delta)}. Camera clock, time-zone, scanning or export behavior "
                "can explain this; it is not proof that a timestamp was altered."
            )
            checks.append({"check": "Capture vs digitized date", "status": "note"})
        else:
            checks.append({"check": "Capture vs digitized date", "status": "ok"})
    else:
        checks.append({"check": "Capture vs digitized date", "status": "not_available"})

    if created and modified and (created.tzinfo is None) == (modified.tzinfo is None):
        difference = (modified - created).total_seconds()
        delta = abs(difference)
        if difference < -_TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
            detail = f"The modification timestamp precedes the original capture timestamp by {_human_delta(delta)}."
            warnings.append(detail)
            checks.append({"check": "Creation vs modification date", "status": "warning"})
        elif delta > 60:
            direction = "after" if difference > 0 else "before"
            observations.append(
                f"The modification timestamp is {_human_delta(delta)} {direction} the original capture timestamp. "
                "Small clock differences and later exports are common; this alone does not establish manipulation."
            )
            checks.append({"check": "Creation vs modification date", "status": "note"})
        else:
            checks.append({"check": "Creation vs modification date", "status": "ok"})
    else:
        checks.append({"check": "Creation vs modification date", "status": "not_available"})

    # OCR is optional. Compare only date-like text in compact stamp/watermark
    # regions with a strong text-recognition score, and never treat an OCR
    # mismatch as a calibrated manipulation probability.
    stamp_dates = _visible_stamp_dates(ocr)
    if stamp_dates and capture_reference:
        comparable = [(region, visible_date) for region, visible_date in stamp_dates
                      if visible_date is not None]
        if comparable:
            mismatches = []
            for region, visible_date in comparable:
                if visible_date != capture_reference.date():
                    text = clean_region_text(region.get("text"))
                    confidence = region.get("confidence")
                    confidence_note = (
                        f" (OCR text-recognition confidence {confidence:g}%)"
                        if isinstance(confidence, (int, float)) else ""
                    )
                    coordinates = [region.get(key) for key in ("x", "y", "width", "height")]
                    location_note = (
                        f" at OCR working-image x={coordinates[0]}, y={coordinates[1]}, "
                        f"width={coordinates[2]}, height={coordinates[3]}"
                        if all(isinstance(value, (int, float)) for value in coordinates) else ""
                    )
                    mismatches.append(
                        f"A stamp-like region{location_note} reads '{text}'{confidence_note}, "
                        f"which contains {visible_date.isoformat()}, while "
                        f"{capture_reference_source} is "
                        f"{capture_reference.date().isoformat()}. Device clock/time-zone differences, "
                        "OCR error, or a legitimate printed date can explain the mismatch; "
                        "review the marked text and source image."
                    )
            if mismatches:
                observations.extend(mismatches[:3])
                checks.append({"check": "Visible date stamp vs capture date", "status": "note"})
            else:
                checks.append({"check": "Visible date stamp vs capture date", "status": "ok"})
        else:
            checks.append({"check": "Visible date stamp vs capture date", "status": "not_available"})
    elif stamp_dates:
        observations.append(
            "A date-like value was recognized in a stamp-like text region, but no usable embedded "
            "capture date is available for comparison. The OCR text itself is not evidence of editing."
        )
        checks.append({"check": "Visible date stamp vs capture date", "status": "not_available"})
    else:
        checks.append({"check": "Visible date stamp vs capture date", "status": "not_available"})

    xmp_differences = []
    xmp_comparisons = 0
    xmp_container_differences = []
    xmp_container_comparisons = 0
    for name, value in xmp_capture_values:
        if created and value and (created.tzinfo is None) == (value.tzinfo is None):
            xmp_comparisons += 1
            delta = abs((value - created).total_seconds())
            if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
                xmp_differences.append(
                    f"{name} ('{value.isoformat()}') differs from EXIF capture time "
                    f"('{created.isoformat()}') by {_human_delta(delta)}"
                )
        elif container_capture and value and (container_capture.tzinfo is None) == (value.tzinfo is None):
            xmp_container_comparisons += 1
            delta = abs((value - container_capture).total_seconds())
            if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
                xmp_container_differences.append(
                    f"{name} ('{value.isoformat()}') differs from the container creation date "
                    f"('{container_capture.isoformat()}') by {_human_delta(delta)}"
                )
    xmp_modified = _try_parse(date_time.get("xmp_modify_date"))
    if modified and xmp_modified and (modified.tzinfo is None) == (xmp_modified.tzinfo is None):
        xmp_comparisons += 1
        delta = abs((xmp_modified - modified).total_seconds())
        if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
            xmp_differences.append(
                f"XMP ModifyDate ('{xmp_modified.isoformat()}') differs from EXIF modification "
                f"time ('{modified.isoformat()}') by {_human_delta(delta)}"
            )
    elif container_modified and xmp_modified and (container_modified.tzinfo is None) == (xmp_modified.tzinfo is None):
        xmp_container_comparisons += 1
        delta = abs((xmp_modified - container_modified).total_seconds())
        if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
            xmp_container_differences.append(
                f"XMP ModifyDate ('{xmp_modified.isoformat()}') differs from the container "
                f"modification date ('{container_modified.isoformat()}') by {_human_delta(delta)}"
            )
    container_metadata = metadata.get("container_metadata") or {}
    container_differences = []
    container_comparisons = 0
    for name, value, reference in (
        ("Container creation date", container_capture, created),
        ("Container modification date", container_modified, modified),
    ):
        if value and reference and (value.tzinfo is None) == (reference.tzinfo is None):
            container_comparisons += 1
            delta = abs((value - reference).total_seconds())
            if delta > _TIMESTAMP_CONFLICT_TOLERANCE_SECONDS:
                container_differences.append(
                    f"{name} ('{value.isoformat()}') differs from its EXIF reference "
                    f"('{reference.isoformat()}') by {_human_delta(delta)}"
                )
    if xmp_differences or xmp_container_differences or container_differences:
        observations.append(
            "Embedded metadata date fields disagree: " +
            "; ".join((xmp_differences + xmp_container_differences + container_differences)[:3]) +
            ". Editing software, time-zone/clock differences, or export behavior can explain this; "
            "the mismatch is a review lead, not proof of alteration."
        )
    if xmp_differences:
        checks.append({"check": "EXIF vs XMP dates", "status": "note"})
    elif xmp_comparisons:
        checks.append({"check": "EXIF vs XMP dates", "status": "ok"})
    else:
        checks.append({"check": "EXIF vs XMP dates", "status": "not_available"})
    if xmp_container_differences:
        checks.append({"check": "XMP vs container dates", "status": "note"})
    elif xmp_container_comparisons:
        checks.append({"check": "XMP vs container dates", "status": "ok"})
    else:
        checks.append({"check": "XMP vs container dates", "status": "not_available"})
    if container_differences:
        checks.append({"check": "Container vs EXIF dates", "status": "note"})
    elif container_comparisons:
        checks.append({"check": "Container vs EXIF dates", "status": "ok"})
    else:
        checks.append({"check": "Container vs EXIF dates", "status": "not_available"})

    # Third-party lenses and adapters are common, so a different manufacturer
    # is context rather than a mismatch by itself.
    make = str(camera.get("manufacturer") or "").strip().lower()
    lens_make = str(camera.get("lens_make") or "").strip().lower()
    if make and lens_make and make not in lens_make and lens_make not in make:
        observations.append(
            f"Camera manufacturer ('{camera.get('manufacturer')}') and lens manufacturer "
            f"('{camera.get('lens_make')}') differ. Third-party lenses and adapters commonly "
            "account for this, so the pairing alone is not treated as a metadata inconsistency."
        )
        checks.append({"check": "Camera / lens pairing", "status": "note"})
    else:
        checks.append({"check": "Camera / lens pairing", "status": "ok" if make and lens_make else "not_available"})

    # Compare only explicit, recognized brand names. Many valid camera models
    # are product codes and should remain unassessed instead of becoming alerts.
    manufacturer_value = camera.get("manufacturer")
    model_value = camera.get("model")
    manufacturer_brand = _camera_brand(manufacturer_value)
    model_brand = _camera_brand(model_value)
    if manufacturer_brand and model_brand and manufacturer_brand != model_brand:
        warnings.append(
            f"EXIF camera make ('{manufacturer_value}') conflicts with the brand stated in "
            f"the camera model ('{model_value}')."
        )
        checks.append({"check": "Camera make / model consistency", "status": "warning"})
    elif manufacturer_brand and model_brand:
        checks.append({"check": "Camera make / model consistency", "status": "ok"})
    else:
        checks.append({"check": "Camera make / model consistency", "status": "not_available"})

    xmp_camera = metadata.get("xmp_metadata") or {}
    for source, other_make, other_model in (
        ("XMP", xmp_camera.get("make"), xmp_camera.get("model")),
        ("container", container_metadata.get("make"), container_metadata.get("model")),
    ):
        camera_pairs = [
            ("make", manufacturer_value, other_make),
            ("model", model_value, other_model),
        ]
        comparable_pairs = [
            (field, left, right)
            for field, left, right in camera_pairs
            if _camera_brand(left) and _camera_brand(right)
        ]
        conflicts = [
            (field, left, right)
            for field, left, right in comparable_pairs
            if _camera_brand(left) != _camera_brand(right)
        ]
        check_name = f"EXIF vs {source} camera fields"
        if conflicts:
            conflict_text = "; ".join(
                f"{field} '{left}' vs '{right}'" for field, left, right in conflicts
            )
            observations.append(
                f"EXIF and {source} camera fields conflict ({conflict_text}). Metadata can be "
                "copied or rewritten, and device aliases can differ; review the original fields "
                "before drawing a conclusion."
            )
            checks.append({"check": check_name, "status": "note"})
        elif comparable_pairs:
            checks.append({"check": check_name, "status": "ok"})
        else:
            checks.append({"check": check_name, "status": "not_available"})

    return {
        "available": metadata.get("available", True),
        "warnings": warnings,
        "observations": observations,
        "checks": checks,
        "has_warnings": bool(warnings),
    }


def _try_parse(value):
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value), fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _camera_brand(value):
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    for brand, aliases in _CAMERA_BRANDS.items():
        if any(normalized == alias or normalized.startswith(alias + " ") for alias in aliases):
            return brand
    return None


def _visible_stamp_dates(ocr: dict | None) -> list[tuple[dict, object | None]]:
    if not isinstance(ocr, dict) or ocr.get("available") is False:
        return []
    found = []
    for region in ocr.get("regions") or []:
        if not isinstance(region, dict):
            continue
        region_type = region.get("type")
        if region_type not in {"Stamp", "Watermark", "Text Block"}:
            continue
        if region_type == "Text Block":
            try:
                if int(region.get("word_count") or 0) > 6:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            confidence = float(region.get("confidence", 0))
        except (TypeError, ValueError):
            continue
        if not 65 <= confidence <= 100:
            continue
        visible_date = _parse_visible_date(region.get("text", ""))
        if visible_date:
            found.append((region, visible_date))
    return found


def _parse_visible_date(value) -> date | None:
    """Parse unambiguous numeric dates commonly printed as camera overlays."""
    if not isinstance(value, str):
        return None
    # ISO-like year-first forms are unambiguous.
    year_first = re.search(r"(?<!\d)(\d{4})[./:-](\d{1,2})[./:-](\d{1,2})(?!\d)", value)
    if year_first:
        year, month, day = map(int, year_first.groups())
        return _valid_date(year, month, day)

    # Day/month and month/day are both common. Only use this form when one
    # ordering is forced by a value above 12, or both interpretations agree.
    other = re.search(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)", value)
    if not other:
        return None
    first, second, year = map(int, other.groups())
    if first > 12 and second <= 12:
        month, day = second, first
    elif second > 12 and first <= 12:
        month, day = first, second
    elif first == second and first <= 12:
        month = day = first
    else:
        return None
    return _valid_date(year, month, day)


def _valid_date(year: int, month: int, day: int):
    try:
        return datetime(year, month, day).date()
    except ValueError:
        return None


def clean_region_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:160]


def _human_delta(seconds: float) -> str:
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes and not days:
        parts.append(f"{minutes}m")
    return " ".join(parts) if parts else "under a minute"
