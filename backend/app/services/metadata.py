"""Module 02 - Extract EXIF, selected XMP and image-container text fields."""
import io
import html
import re
from fractions import Fraction

import exifread
from PIL import ExifTags, Image

from app.services.serialization import clean_text, sanitize_for_storage


def _rational_to_str(value):
    try:
        if hasattr(value, "numerator") and hasattr(value, "denominator"):
            if value.denominator == 0:
                return None
            val = value.numerator / value.denominator
            return round(val, 4) if val % 1 != 0 else int(val)
        if isinstance(value, tuple) and len(value) == 2:
            num, den = value
            if den == 0:
                return None
            val = num / den
            return round(val, 4) if val % 1 != 0 else int(val)
        return value
    except Exception:  # noqa: BLE001
        return clean_text(value)


def _format_shutter_speed(exposure_time):
    if exposure_time is None:
        return None
    try:
        if hasattr(exposure_time, "numerator") and hasattr(exposure_time, "denominator"):
            if exposure_time.denominator == 0:
                return None
            exposure_time = exposure_time.numerator / exposure_time.denominator
        frac = Fraction(exposure_time).limit_denominator(8000)
        if frac >= 1:
            return f"{float(frac):.2f}s"
        return f"1/{frac.denominator}s"
    except Exception:  # noqa: BLE001
        return clean_text(exposure_time)


def extract_metadata(raw_bytes: bytes, filename: str, detected_format: str) -> dict:
    img = Image.open(io.BytesIO(raw_bytes))
    width, height = img.size
    xmp_block_present = bool(_xmp_packet(img))
    xmp = _extract_xmp_metadata(img)
    container = _extract_container_metadata(img)

    basic_info = {
        "file_name": filename,
        "file_type": detected_format,
        "file_size_bytes": len(raw_bytes),
        "width": width,
        "height": height,
        "resolution": f"{width} x {height}",
        "aspect_ratio": _safe_ratio(width, height),
    }

    exif_raw = img.getexif()
    exif = {}
    for tag_id, value in exif_raw.items():
        tag = ExifTags.TAGS.get(tag_id, tag_id)
        exif[tag] = value

    # Pull the "Exif IFD" (camera settings live here, not the top-level IFD0)
    try:
        exif_ifd = exif_raw.get_ifd(0x8769)
        for tag_id, value in exif_ifd.items():
            tag = ExifTags.TAGS.get(tag_id, tag_id)
            exif[tag] = value
    except Exception:  # noqa: BLE001
        pass

    # exifread gives friendlier access to some fields (and works for TIFF too)
    tags = {}
    try:
        tags = exifread.process_file(io.BytesIO(raw_bytes), details=False)
    except Exception:  # noqa: BLE001
        tags = {}

    def g(*keys):
        for k in keys:
            if k in exif and exif[k] not in (None, ""):
                value = exif[k]
                return clean_text(value) if isinstance(value, (str, bytes)) else value
        for k in keys:
            tk = next((t for t in tags if t.endswith(k)), None)
            if tk:
                return clean_text(tags[tk])
        return None

    capture_timestamp = g("DateTimeOriginal")
    digitized_timestamp = g("DateTimeDigitized")
    modification_timestamp = g("DateTime")
    date_time = {
        # EXIF DateTime is the image's modification timestamp. Reusing it as a
        # capture time makes the integrity comparison appear consistent when
        # DateTimeOriginal is actually absent.
        "original_capture_date": _clean_date(capture_timestamp),
        "capture_time": _extract_time(capture_timestamp),
        # EXIF DateTimeDigitized is a separate capture/digitization timestamp.
        # Preserve it so consistency checks can compare the available record
        # instead of silently collapsing the three EXIF date fields.
        "digitized_date": _clean_date(digitized_timestamp),
        "modification_date": _clean_date(modification_timestamp),
        "xmp_date_created": xmp.get("date_created"),
        "xmp_create_date": xmp.get("create_date"),
        "xmp_datetime_original": xmp.get("datetime_original"),
        "xmp_modify_date": xmp.get("modify_date"),
        "container_date_created": container.get("date_created"),
        "container_date_modified": container.get("date_modified"),
        "timezone": g("OffsetTimeOriginal", "OffsetTime") or "not available",
    }

    camera_device = {
        "manufacturer": g("Make"),
        "model": g("Model"),
        # Keep XMP provenance separate from EXIF values. These fields are
        # user-editable metadata and should not silently replace EXIF values.
        "xmp_manufacturer": xmp.get("make"),
        "xmp_model": xmp.get("model"),
        "lens_make": g("LensMake"),
        "lens_model": g("LensModel"),
        "focal_length": _format_focal_length(g("FocalLength")),
        "focal_length_35mm_equivalent": _rational_to_str(g("FocalLengthIn35mmFilm")),
        "digital_zoom_ratio": _rational_to_str(g("DigitalZoomRatio")),
    }

    camera_settings = {
        "iso": _rational_to_str(g("ISOSpeedRatings", "PhotographicSensitivity")),
        "aperture": _format_aperture(g("FNumber")),
        "shutter_speed": _format_shutter_speed(g("ExposureTime")),
        "exposure_program": _EXPOSURE_PROGRAMS.get(g("ExposureProgram"), g("ExposureProgram")),
        "flash": _FLASH_MODES.get(g("Flash"), g("Flash")),
        "white_balance": _WHITE_BALANCE.get(g("WhiteBalance"), g("WhiteBalance")),
        "metering_mode": _METERING_MODES.get(g("MeteringMode"), g("MeteringMode")),
    }

    software_tag = g("Software")
    # Some TIFF/EXIF variants are visible to exifread even when Pillow's EXIF
    # mapping is empty. Use both readers before reporting that metadata is absent.
    has_exif = bool(exif or tags)

    return sanitize_for_storage({
        "has_exif": has_exif,
        "basic_information": basic_info,
        "date_time": date_time,
        "camera_device": camera_device,
        "camera_settings": camera_settings,
        "software_tag": software_tag,
        "has_xmp": xmp_block_present,
        "xmp_history_changes": _history_changes(_xmp_packet(img)),
        "xmp_metadata": xmp,
        "container_metadata": container,
        "raw_exif_tag_count": max(len(exif), len(tags)),
    })


def _history_changes(packet):
    """Read standard XMP event records without modifying the source image."""
    if not isinstance(packet, (bytes, str)) or not packet or len(packet) > 1_048_576:
        return []
    try:
        from defusedxml import ElementTree as ET
        from defusedxml.common import DefusedXmlException
    except ImportError:
        return []

    history = "{http://ns.adobe.com/xap/1.0/mm/}History"
    event = "{http://ns.adobe.com/xap/1.0/sType/ResourceEvent#}"
    try:
        root = ET.fromstring(packet)
    except (ET.ParseError, DefusedXmlException, ValueError):
        return []
    changes = []
    for record in root.iter(history):
        for item in record.iter("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}li"):
            changed = item.get(event + "changed") or item.findtext(event + "changed") or ""
            for part in changed.split(";"):
                part = part.strip().lower()
                category = part.strip("/").split("/")[0]
                if category in {"metadata", "content"} and category not in changes:
                    changes.append(category)
    return changes


def _extract_xmp_metadata(image) -> dict:
    """Read selected XMP fields from the uploaded container with Pillow.

    XMP is retained separately from EXIF because both can be edited and can
    legitimately diverge. Unsupported/malformed XMP simply remains unavailable.
    """
    aliases = {
        "datecreated": "date_created",
        "createdate": "create_date",
        "datetimeoriginal": "datetime_original",
        "modifydate": "modify_date",
        "make": "make",
        "model": "model",
        "software": "software",
        "creator": "software",
        "creatortool": "software",
    }
    fields = {}

    # Pillow's XMP reader deliberately requires defusedxml. Use it when the
    # optional dependency is present; otherwise use a bounded, allow-listed
    # text extraction that never expands or resolves XML entities.
    try:
        from defusedxml import ElementTree  # noqa: F401
    except ImportError:
        return _extract_xmp_fields_from_packet(_xmp_packet(image), aliases)

    try:
        tree = image.getxmp()
    except Exception:  # noqa: BLE001 - malformed XMP stays unavailable
        return _extract_xmp_fields_from_packet(_xmp_packet(image), aliases)
    if not tree:
        return _extract_xmp_fields_from_packet(_xmp_packet(image), aliases)

    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                name = re.sub(r"[^a-z0-9]", "", str(key).split(":")[-1].lower())
                target = aliases.get(name)
                if target and target not in fields:
                    scalar = child.get("text") if isinstance(child, dict) else child
                    if isinstance(scalar, (str, int, float)) and str(scalar).strip():
                        fields[target] = clean_text(scalar, max_length=160)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(tree)
    return fields


def _xmp_packet(image):
    info = getattr(image, "info", {}) or {}
    return info.get("xmp") or info.get("XML:com.adobe.xmp")


def _extract_xmp_fields_from_packet(packet, aliases: dict[str, str]) -> dict:
    if isinstance(packet, bytes):
        raw = packet[:1_048_576].decode("utf-8", errors="replace")
    elif isinstance(packet, str):
        raw = packet[:1_048_576]
    else:
        return {}
    fields = {}
    for tag, target in aliases.items():
        # Handle the common attribute and simple element forms. This is only a
        # fallback: values stay explicitly marked as XMP and are not trusted.
        attr = re.search(
            rf"(?:[\w.-]+:)?{re.escape(tag)}\s*=\s*['\"]([^'\"<>]{{1,160}})['\"]",
            raw, flags=re.IGNORECASE,
        )
        element = re.search(
            rf"<(?:[\w.-]+:)?{re.escape(tag)}\b[^>]*>\s*([^<]{{1,160}})\s*</(?:[\w.-]+:)?{re.escape(tag)}\s*>",
            raw, flags=re.IGNORECASE,
        )
        match = attr or element
        if match:
            value = clean_text(html.unescape(match.group(1)), max_length=160)
            if value:
                fields[target] = value
    return fields


def _extract_container_metadata(image) -> dict:
    """Collect a small allow-list of textual timestamps/software from Pillow info."""
    aliases = {
        "creationtime": "date_created",
        "creationdate": "date_created",
        "datecreated": "date_created",
        "datecreate": "date_created",
        "datetimecreated": "date_created",
        "timestamp": "date_created",
        "datemodified": "date_modified",
        "modifieddate": "date_modified",
        "modifydate": "date_modified",
        "datetime": "date_modified",
        "software": "software",
        "creator": "software",
        "creatortool": "software",
        "application": "software",
        "make": "make",
        "model": "model",
    }
    fields = {}
    for key, value in (getattr(image, "info", {}) or {}).items():
        normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
        target = aliases.get(normalized)
        if target and target not in fields and isinstance(value, (str, bytes, int, float)):
            cleaned = clean_text(value, max_length=160)
            if cleaned:
                fields[target] = cleaned
    return fields


def _safe_ratio(w, h):
    from math import gcd

    if w == 0 or h == 0:
        return "unknown"
    g = gcd(w, h)
    return f"{w // g}:{h // g}"


def _clean_date(value):
    if not value:
        return None
    value = clean_text(value)
    if not value:
        return None
    # EXIF uses colons in its date prefix (YYYY:MM:DD), while other readers
    # may return an ISO date with colons only in the time. Normalize the EXIF
    # prefix alone so ISO timestamps stay parseable by metadata integrity.
    if len(value) >= 10 and value[:4].isdigit() and value[4] == ":" and value[5:7].isdigit() and value[7] == ":":
        return f"{value[:4]}-{value[5:7]}-{value[8:]}"
    return value


def _extract_time(value):
    if not value:
        return None
    s = clean_text(value)
    if not s:
        return None
    if " " in s:
        return s.split(" ", 1)[1]
    return None


def _format_focal_length(value):
    v = _rational_to_str(value)
    if v is None:
        return None
    return f"{v} mm"


def _format_aperture(value):
    v = _rational_to_str(value)
    if v is None:
        return None
    return f"f/{v}"


_EXPOSURE_PROGRAMS = {0: "Not defined", 1: "Manual", 2: "Program AE", 3: "Aperture priority",
                       4: "Shutter priority", 5: "Creative", 6: "Action", 7: "Portrait", 8: "Landscape"}
_FLASH_MODES = {0: "No Flash", 1: "Fired", 5: "Fired, return not detected", 7: "Fired, return detected",
                9: "Fired, compulsory", 16: "Did not fire, compulsory", 24: "Did not fire, auto",
                25: "Fired, auto"}
_WHITE_BALANCE = {0: "Auto", 1: "Manual"}
_METERING_MODES = {0: "Unknown", 1: "Average", 2: "Center-weighted average", 3: "Spot",
                    4: "Multi-spot", 5: "Pattern", 6: "Partial"}
