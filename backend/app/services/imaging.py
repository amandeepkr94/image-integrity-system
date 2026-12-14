"""
Shared image decoding for the analysis modules.

Every pixel-domain module used to call Image.open(...).convert("RGB") on the
full upload. A large phone image decoded nine times can exhaust memory
over, and algorithms like non-local-means denoising or a Haar cascade then
run over every one of those pixels. `load_rgb` decodes once at a bounded
working size instead:

* JPEG uses Pillow's draft mode, which asks libjpeg to scale during the
  inverse DCT (1/2, 1/4, 1/8). A 48 MP JPEG decoded at 1/4 scale costs about
  a tenth of a full decode and never allocates the full-size buffer.
* Everything else decodes normally and is then reduced with a high-quality
  filter.

The returned scale lets callers map coordinates back to the original frame.

Orientation
-----------
Phones store most photos sideways and record the intended rotation in the EXIF
Orientation tag. Browsers honour that tag, so the examiner sees the photo
upright - but Pillow does not apply it on decode. Without the step below every
module analysed a portrait photo lying on its side: the face detector found no
face in a sideways head, the subject cut-out fell back to a saliency guess
that took half the wall with it, OCR could not read rotated text, and every
annotated image came back rotated relative to the preview. So the working
image is turned upright here, once, for every module that uses it. (The
steganography LSB tests decode the raw pixels themselves and are unaffected.)
"""
import io
from pathlib import Path

from PIL import Image

from app.config import MAX_IMAGE_PIXELS

def register_image_plugins() -> None:
    """Register optional phone-image codecs; safe to call more than once."""
    # Register phone-native HEIC/HEIF files as ordinary Pillow images.
    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:
        # A source checkout can still run without the optional wheel; Module
        # 01 then returns a clear unsupported-format response for HEIC/HEIF.
        pass

    # Some pillow-heif releases expose a separate AVIF opener; Pillow 13 has
    # native AVIF support. Keep this independent so a missing optional symbol
    # never disables HEIC registration.
    try:
        from pillow_heif import register_avif_opener

        register_avif_opener()
    except (ImportError, AttributeError):
        pass


register_image_plugins()

_EXIF_ORIENTATION = 0x0112

# EXIF Orientation value -> the Pillow transpose that makes the image upright
# (the same table Pillow's ImageOps.exif_transpose uses).
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}

# Pillow refuses images above ~89 MP by default as a decompression-bomb guard.
# A high-resolution upload can legitimately exceed that (a 100 MP TIFF is ~60 MB at
# 16-bit), so the ceiling is raised - the byte size limit already bounds what
# reaches this code, and the working-size decode keeps memory flat.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


def _rgb_on_white(img: Image.Image) -> Image.Image:
    """Convert any Pillow mode to RGB without turning transparency black."""
    if "A" in img.getbands() or "transparency" in img.info:
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(background, rgba).convert("RGB")
    return img.convert("RGB")


def exif_orientation_transform(img: Image.Image) -> Image.Transpose | None:
    """Return the transform from stored to displayed pixel coordinates."""
    try:
        orientation = int(img.getexif().get(_EXIF_ORIENTATION, 1))
    except Exception:  # noqa: BLE001 - a malformed EXIF block just means "as stored"
        orientation = 1
    return _UPRIGHT.get(orientation)


def decode_rgb(img: Image.Image, max_edge: int | None = None) -> tuple[Image.Image, float]:
    """Decode an opened image in stored orientation, with a longest-side scale."""
    original_edge = max(img.size)
    if max_edge and original_edge > max_edge:
        if img.format == "JPEG":
            # draft() picks the largest 1/2^n DCT scale whose output is still
            # >= the requested size. Asking for max_edge itself would refuse
            # 1/2 on an 8000 px frame (4000 < 4096) and decode in full, so the
            # request is set to 0.6 x max_edge: the decoder then lands in the
            # (0.6, 1.2] x max_edge band and the thumbnail below only trims
            # the occasional overshoot instead of doing the whole reduction.
            target = max(1, int(max_edge * 0.6))
            img.draft("RGB", (target, target))
        img = _rgb_on_white(img)
        img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    else:
        img = _rgb_on_white(img)
    return img, max(img.size) / original_edge


def load_rgb(raw_bytes: bytes, max_edge: int | None = None) -> tuple[Image.Image, float]:
    """Decode the first frame as upright RGB within the longest-side limit."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        transpose = exif_orientation_transform(img)
        decoded, scale = decode_rgb(img, max_edge)
    if transpose is not None:
        decoded = decoded.transpose(transpose)
    return decoded, scale


def write_browser_preview(raw_bytes: bytes, destination: Path, max_edge: int) -> dict:
    """Write an upright, browser-safe JPEG viewing copy.

    HEIF and TIFF decode correctly in the backend but are not consistently
    displayable by browsers. A bounded JPEG also prevents the dashboard from
    downloading a 50-150 MB original just to show a preview. The original
    bytes remain untouched in ``uploads`` and drive every forensic check.
    """
    image, scale = load_rgb(raw_bytes, max_edge)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, "JPEG", quality=90, optimize=True)
    return {
        "width": image.width,
        "height": image.height,
        "scale": round(scale, 4),
    }
