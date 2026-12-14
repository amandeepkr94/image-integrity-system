"""
Module 01 - Image Upload & Preprocessing

Pipeline: File Validation -> MIME Detection -> Size/Resolution -> SHA-256
Hashing -> Normalization.

This runs before any other analysis module and raises a clear, user-facing
error if the upload does not look like a genuine, supported image.
"""
import hashlib
import io
import os
from dataclasses import dataclass, field

from PIL import Image, UnidentifiedImageError

from app.config import (
    ALLOWED_CONTENT_TYPES,
    ALLOWED_EXTENSIONS,
    FULL_PIXEL_ANALYSIS_MAX_MEGAPIXELS,
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_SIZE_BYTES,
    MAX_UPLOAD_SIZE_MB,
    SUPPORTED_IMAGE_FORMATS,
)
from app.services.imaging import register_image_plugins
from app.services.serialization import clean_text

register_image_plugins()

# python-magic gives us real libmagic MIME sniffing (spec module 01: validate
# "via MIME sniffing, not just extension"). It needs the libmagic system
# library; if that's missing we fall back to Pillow's own format detection,
# which is still content-based rather than trusting the filename.
try:
    import magic as _libmagic

    _MAGIC_AVAILABLE = True
except Exception:  # noqa: BLE001
    _MAGIC_AVAILABLE = False


class UploadValidationError(Exception):
    """Raised when a file fails Module 01 validation."""


@dataclass
class PreprocessResult:
    original_filename: str
    file_size_bytes: int
    declared_content_type: str
    sniffed_mime: str  # libmagic's verdict on the actual bytes
    detected_format: str  # from Pillow, ground-truth over declared MIME
    width: int
    height: int
    resolution: str
    aspect_ratio: str
    sha256: str
    canonical_extension: str
    mode: str
    frame_count: int
    is_animated: bool
    pixel_analysis_supported: bool
    pixel_analysis_note: str | None
    pipeline_steps: list = field(default_factory=list)


def _step(steps, name, status="ok", detail=""):
    steps.append({"step": name, "status": status, "detail": detail})


def preprocess_upload(raw_bytes: bytes, filename: str | None, declared_content_type: str | None) -> PreprocessResult:
    steps: list[dict] = []
    filename = _safe_filename(filename)
    declared_content_type = clean_text(declared_content_type, max_length=200) or "unknown"
    ext = os.path.splitext(filename)[1].lower()

    # 1. File validation.  The byte ceiling is a deliberate resource limit,
    # while the suffix is only a hint: phones regularly produce HEIC files
    # named .jpg and chat apps sometimes remove the suffix entirely.
    if len(raw_bytes) == 0:
        raise UploadValidationError("Uploaded file is empty.")
    if len(raw_bytes) > MAX_UPLOAD_SIZE_BYTES:
        raise UploadValidationError(
            f"File exceeds the maximum allowed size of {MAX_UPLOAD_SIZE_MB} MB."
        )
    extension_note = "recognized" if ext in ALLOWED_EXTENSIONS else "unrecognized; content detection used"
    _step(steps, "File Validation", "ok", f"size={len(raw_bytes)} bytes, extension={ext or 'none'} ({extension_note})")

    # 2. MIME sniffing - read the real MIME type out of the file's own bytes
    # with libmagic, then cross-check it against Pillow's decoder.  Pillow is
    # authoritative: libmagic occasionally reports HEIC/AVIF as
    # application/octet-stream even though the image is valid.
    sniffed_mime = "unknown"
    if _MAGIC_AVAILABLE:
        try:
            sniffed_mime = _libmagic.from_buffer(raw_bytes[:4096], mime=True) or "unknown"
        except Exception:  # noqa: BLE001
            sniffed_mime = "unknown"

    try:
        with Image.open(io.BytesIO(raw_bytes)) as probe:
            detected_format = (probe.format or "").upper()
            width, height = probe.size
            mode = probe.mode
            frame_count = max(1, int(getattr(probe, "n_frames", 1)))
            is_animated = bool(getattr(probe, "is_animated", False) or frame_count > 1)
            probe.verify()  # checks the complete container without a full RGB allocation
    except UnidentifiedImageError as exc:
        raise UploadValidationError(
            "File content is not a supported decodable image. Supported formats: "
            "JPG, PNG, TIFF, WebP, BMP, GIF, HEIC/HEIF and AVIF."
        ) from exc
    except Image.DecompressionBombError as exc:
        raise UploadValidationError(
            f"Image exceeds the safe resolution limit of {MAX_IMAGE_PIXELS:,} pixels."
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise UploadValidationError(f"Image failed integrity verification: {exc}") from exc

    # Pillow's JPEG ``verify()`` validates marker structure but does not walk
    # the compressed scan, so a file cut off halfway through its pixels can
    # pass verification and fail later in every pixel-domain module. Decode a
    # reduced libjpeg working copy here. ``draft`` performs DCT-domain scaling,
    # keeping validation memory bounded even for the largest allowed camera
    # JPEG while still making libjpeg consume the complete compressed stream.
    if detected_format == "JPEG":
        try:
            with Image.open(io.BytesIO(raw_bytes)) as jpeg_probe:
                jpeg_probe.draft("RGB", (1024, 1024))
                jpeg_probe.load()
        except Exception as exc:  # noqa: BLE001
            raise UploadValidationError(
                f"Image failed integrity verification: truncated or damaged JPEG data ({exc})."
            ) from exc

    if detected_format not in SUPPORTED_IMAGE_FORMATS:
        raise UploadValidationError(
            f"Detected image format '{detected_format or 'unknown'}' is not supported. "
            "Supported formats: JPG, PNG, TIFF, WebP, BMP, GIF, HEIC/HEIF and AVIF."
        )
    if width <= 0 or height <= 0:
        raise UploadValidationError("Image dimensions are invalid.")
    pixel_count = width * height
    if pixel_count > MAX_IMAGE_PIXELS:
        raise UploadValidationError(
            f"Image contains {pixel_count:,} pixels; the safe limit is {MAX_IMAGE_PIXELS:,} pixels."
        )

    # Extension/MIME mismatch is not fatal (phones and chat apps rename files
    # all the time) but it is recorded as a validation note for the report.
    expected_ext = _FORMAT_EXTENSIONS[detected_format]
    notes = []
    if ext not in expected_ext:
        notes.append(f"extension '{ext or 'none'}' does not match decoded {detected_format}")
    if sniffed_mime not in ("unknown", *ALLOWED_CONTENT_TYPES):
        notes.append(f"libmagic reported '{sniffed_mime}', but Pillow decoded a valid {detected_format}")
    mismatch = ", note: " + "; ".join(notes) if notes else ""

    _step(
        steps,
        "MIME Detection",
        "warning" if notes else "ok",
        f"declared={declared_content_type}, "
        f"sniffed={sniffed_mime}{' (libmagic)' if _MAGIC_AVAILABLE else ' (libmagic unavailable)'}, "
        f"decoded={detected_format}{mismatch}",
    )

    # 3. Size / resolution
    aspect = _aspect_ratio(width, height)
    frame_note = f", {frame_count} frames (first frame analyzed)" if is_animated else ""
    _step(steps, "Size / Resolution", "ok", f"{width}x{height}px, ratio={aspect}{frame_note}")

    # 4. SHA-256 hashing (identity / chain-of-custody, computed immediately)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    _step(steps, "SHA-256 Hashing", "ok", sha256)

    # 5. Normalization - every downstream module decodes its own RGB working
    # copy through services/imaging.load_rgb (bounded size, JPEG draft mode),
    # so colour-mode differences (P, CMYK, RGBA, 16-bit) are handled there.
    # Doing a throwaway full-resolution convert here used to cost a complete
    # decode of the largest allowed upload before analysis even began.
    full_decode_limit = int(FULL_PIXEL_ANALYSIS_MAX_MEGAPIXELS * 1_000_000)
    # libjpeg can downsample during decode. Other codecs normally allocate the
    # complete raster first, so enormous lossless/HEIF files keep metadata and
    # byte-level checks but skip memory-heavy pixel modules.
    pixel_analysis_supported = detected_format == "JPEG" or pixel_count <= full_decode_limit
    pixel_analysis_note = None
    if not pixel_analysis_supported:
        pixel_analysis_note = (
            f"Pixel-heavy checks were skipped because this {detected_format} image contains "
            f"{pixel_count / 1_000_000:.1f} MP; metadata, hashes and container checks still ran."
        )
    _step(
        steps,
        "Normalization",
        "ok" if pixel_analysis_supported else "limited",
        pixel_analysis_note or f"source mode {mode}; modules decode a bounded RGB working copy",
    )

    return PreprocessResult(
        original_filename=filename,
        file_size_bytes=len(raw_bytes),
        declared_content_type=declared_content_type,
        sniffed_mime=sniffed_mime,
        detected_format=detected_format,
        width=width,
        height=height,
        resolution=f"{width} x {height}",
        aspect_ratio=aspect,
        sha256=sha256,
        canonical_extension=_FORMAT_CANONICAL_EXTENSION[detected_format],
        mode=mode,
        frame_count=frame_count,
        is_animated=is_animated,
        pixel_analysis_supported=pixel_analysis_supported,
        pixel_analysis_note=pixel_analysis_note,
        pipeline_steps=steps,
    )


_FORMAT_EXTENSIONS = {
    "JPEG": {".jpg", ".jpeg"},
    "PNG": {".png"},
    "TIFF": {".tif", ".tiff"},
    "WEBP": {".webp"},
    "BMP": {".bmp", ".dib"},
    "GIF": {".gif"},
    "HEIF": {".heic", ".heif", ".hif"},
    "AVIF": {".avif"},
}

_FORMAT_CANONICAL_EXTENSION = {
    "JPEG": ".jpg", "PNG": ".png", "TIFF": ".tif", "WEBP": ".webp",
    "BMP": ".bmp", "GIF": ".gif", "HEIF": ".heic", "AVIF": ".avif",
}


def _safe_filename(filename: str | None) -> str:
    # UploadFile.filename is supplied by the client and can contain a path,
    # control characters or EXIF-style NUL padding. It is display metadata,
    # never a storage path.
    candidate = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    candidate = clean_text(candidate, max_length=255)
    return candidate or "uploaded-image"


def _aspect_ratio(width: int, height: int) -> str:
    from math import gcd

    if width == 0 or height == 0:
        return "unknown"
    g = gcd(width, height)
    return f"{width // g}:{height // g}"
