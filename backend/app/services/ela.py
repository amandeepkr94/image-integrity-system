"""Module 05: ELA residual preview and conservative local JPEG screening."""
import io
import math
import uuid

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageStat, JpegImagePlugin

from app.config import ANALYSIS_MAX_EDGE, ELA_DIR, ELA_JPEG_QUALITY, ELA_PREVIEW_MAX_EDGE, ELA_SCALE
from app.services.imaging import decode_rgb, exif_orientation_transform

# Residual amplification is normalised so this percentile of the per-pixel
# residual maps to full white. A fixed gain (or 255 / max) does not work: a
# handful of hot pixels on a specular highlight can reach the full 0-255
# range, which pins the gain at 1x and renders a clean 12 MP photo as a
# near-black frame - indistinguishable from "nothing happened" on a dark UI.
_NORMALISE_PERCENTILE = 99.5
_MAX_GAIN = 64.0

_GRID = 12
_BLOCK_Z_THRESHOLD = 3.0
_BLOCK_RATIO_THRESHOLD = 3.5
_MIN_COMPARABLE_BLOCKS = 8


def run_ela(raw_bytes: bytes, detected_format: str) -> dict:
    is_jpeg = detected_format == "JPEG"
    with Image.open(io.BytesIO(raw_bytes)) as source:
        transpose = exif_orientation_transform(source)
        source_mode = source.mode
        sampling = JpegImagePlugin.get_sampling(source) if is_jpeg else -1
        original, working_scale = decode_rgb(source, ANALYSIS_MAX_EDGE["ela"])

    # Compare in stored coordinates so EXIF flips/rotations cannot change the
    # alignment of the JPEG compression grid. Rotate the residual for display.
    png = detected_format == "PNG"
    if png:
        pixels = np.asarray(original)
        diff = Image.fromarray(cv2.absdiff(pixels, cv2.medianBlur(pixels, 3)))
    else:
        diff = _recompression_difference(original, sampling, is_jpeg and source_mode == "L")
    coverage, message = _coverage(detected_format, working_scale, original.size, source_mode, sampling)
    counts_toward_risk = coverage == "native_jpeg"

    # Residual moments and percentiles can use exact 8-bit histograms without
    # large temporary floating-point arrays or partitioning millions of pixels.
    stats = ImageStat.Stat(diff)
    count = sum(stats.count)
    mean_error = sum(stats.sum) / count
    std_error = math.sqrt(max(0, sum(stats.sum2) / count - mean_error ** 2))
    diff_array = np.asarray(diff)
    magnitude = np.maximum(diff_array[..., 0], diff_array[..., 1])
    np.maximum(magnitude, diff_array[..., 2], out=magnitude)
    del diff_array
    reference = _magnitude_percentile(magnitude)
    gain = float(min(_MAX_GAIN, max(float(ELA_SCALE), 255.0 / max(reference, 1.0))))
    if counts_toward_risk:
        region_note, peak_ratio, suspicious_regions = _locate_region(magnitude, original, transpose)
    else:
        region_note, peak_ratio, suspicious_regions = None, 0.0, []
    del magnitude
    suspicious_score = min(100, int(10 * peak_ratio))

    heatmap = diff.point(lambda p: min(255, int(p * gain)))
    if transpose is not None:
        heatmap = heatmap.transpose(transpose)
    working_width, working_height = heatmap.size
    heatmap.thumbnail((ELA_PREVIEW_MAX_EDGE, ELA_PREVIEW_MAX_EDGE), Image.Resampling.BOX)
    filename = f"{uuid.uuid4().hex}.png"
    heatmap.save(ELA_DIR / filename, "PNG", compress_level=1)

    disclaimer = (
        f"The heatmap amplifies JPEG recompression residuals {gain:.0f}×. Texture, edges and "
        "ordinary encoding can affect those measurements. A localized difference is a lead for "
        "review. This check cannot establish whether an image has been edited."
    )
    if png:
        disclaimer = "Brightness shows local pixel differences from a 3-by-3 median filter. Edges, fine texture and noise can all appear bright."
    if working_scale < 1.0:
        disclaimer += f" Analysis ran at {working_scale:.0%} of the original longest side."

    return {
        "applicable": True,
        "counts_toward_risk": counts_toward_risk,
        "coverage": coverage,
        "source_format": detected_format,
        "message": message,
        "heatmap_url": f"/static/ela/{filename}",
        "suspicious_score": suspicious_score,
        "mean_error": round(mean_error, 3),
        "std_error": round(std_error, 3),
        "suspicious_region_note": region_note,
        "suspicious_regions": suspicious_regions,
        "working_width": working_width,
        "working_height": working_height,
        "analysis_scale": round(working_scale, 4),
        "display_gain": round(gain, 1),
        "disclaimer": disclaimer,
    }


def _recompression_difference(original: Image.Image, sampling: int, grayscale: bool) -> Image.Image:
    options = {"quality": ELA_JPEG_QUALITY}
    if sampling in (0, 1, 2):
        options["subsampling"] = sampling
    encoded = original.convert("L") if grayscale else original
    with io.BytesIO() as buffer:
        encoded.save(buffer, "JPEG", **options)
        buffer.seek(0)
        with Image.open(buffer) as resaved:
            recompressed = resaved if resaved.mode == "RGB" else resaved.convert("RGB")
            return ImageChops.difference(original, recompressed)


def _coverage(detected_format, scale, size, source_mode, sampling) -> tuple[str, str | None]:
    if detected_format == "PNG":
        return "png_pixel_residual", "The heatmap shows local variation in the decoded PNG pixels."
    if detected_format != "JPEG":
        return "non_jpeg", (
            f"{detected_format} does not provide the original JPEG compression grid required for ELA. "
            "The heatmap is a recompression preview. See Editing / manipulation indicators "
            "for the copy-move and noise checks on the image pixels."
        )
    if scale < 1:
        return "reduced_jpeg", "The preview uses a reduced image. Resizing changes the original JPEG block grid."
    if source_mode != "L" and (source_mode != "RGB" or sampling not in (0, 1, 2)):
        return "limited_jpeg", "The JPEG color layout could not be preserved for the recompression comparison."
    if min(size) < _GRID * 8:
        return "limited_jpeg", "The image is too small for reliable comparisons between JPEG regions."
    return "native_jpeg", None


def _magnitude_percentile(magnitude: np.ndarray) -> float:
    """Find the exact linear percentile of an array of 8-bit magnitudes."""
    cumulative = np.cumsum(Image.fromarray(magnitude).histogram())
    rank = (magnitude.size - 1) * (_NORMALISE_PERCENTILE / 100)
    lower, upper = np.searchsorted(cumulative, (math.floor(rank), math.ceil(rank)), side="right")
    return float(lower + (upper - lower) * (rank % 1))


def _block_detail(original: Image.Image, y_edges: np.ndarray, x_edges: np.ndarray) -> np.ndarray:
    """Measure local RGB detail with sampled adjacent-pixel differences."""
    detail = np.empty((_GRID, _GRID), dtype=np.float64)
    pixels = np.asarray(original)
    for y, (y0, y1) in enumerate(zip(y_edges[:-1], y_edges[1:])):
        for x, (x0, x1) in enumerate(zip(x_edges[:-1], x_edges[1:])):
            tile = pixels[y0:y1, x0:x1]
            even_height = (y1 - y0) // 2 * 2
            even_width = (x1 - x0) // 2 * 2
            reference = tile[:even_height:2, :even_width:2].astype(np.int16)
            horizontal = np.abs(reference - tile[:even_height:2, 1:even_width:2]).mean()
            vertical = np.abs(reference - tile[1:even_height:2, :even_width:2]).mean()
            detail[y, x] = (horizontal + vertical) / 2
    return detail


def _locate_region(
    magnitude: np.ndarray, original: Image.Image, transpose: Image.Transpose | None = None,
) -> tuple[str | None, float, list[dict]]:
    """Report high residuals only when comparable-detail areas support the contrast."""
    height, width = magnitude.shape
    if min(width, height) < _GRID * 8:
        return None, 0.0, []
    y_edges = np.linspace(0, height, _GRID + 1, dtype=np.intp)
    x_edges = np.linspace(0, width, _GRID + 1, dtype=np.intp)
    row_sums = np.add.reduceat(magnitude, y_edges[:-1], axis=0, dtype=np.int64)
    block_sums = np.add.reduceat(row_sums, x_edges[:-1], axis=1)
    blocks = block_sums / np.outer(np.diff(y_edges), np.diff(x_edges))
    spread = float(blocks.std())
    if spread <= 0:
        return None, 0.0, []
    baseline = max(float(np.median(blocks)), 0.25)
    z = (blocks - float(blocks.mean())) / spread
    candidates = np.argwhere((z > _BLOCK_Z_THRESHOLD) & (blocks > _BLOCK_RATIO_THRESHOLD * baseline))
    if candidates.size == 0:
        return None, 0.0, []
    # Comparing a textured object only with flat background tends to flag
    # normal image content. Require enough peers with a similar detail level.
    detail = _block_detail(original, y_edges, x_edges)
    ratios = np.zeros_like(blocks)
    for y, x in candidates:
        reference = max(detail[y, x], 1.0)
        comparable = (detail >= reference * 0.5) & (detail <= reference * 2.0)
        comparable[y, x] = False
        if np.count_nonzero(comparable) >= _MIN_COMPARABLE_BLOCKS:
            ratios[y, x] = blocks[y, x] / max(float(np.median(blocks[comparable])), 0.25)
    hot = ratios > _BLOCK_RATIO_THRESHOLD
    n = np.count_nonzero(hot)
    if not n:
        return None, 0.0, []

    _, _, components, _ = cv2.connectedComponentsWithStats(hot.astype(np.uint8), connectivity=8)
    regions = []
    for x0, y0, block_width, block_height, _ in components[1:]:
        x1, y1 = x0 + block_width, y0 + block_height
        regions.append(_display_region(x_edges[x0], y_edges[y0], x_edges[x1], y_edges[y1], width, height, transpose))
    peak_ratio = float(ratios[hot].max())
    if len(regions) == 1:
        region = regions[0]
        loc = "the " + _describe_location(region["x"] + region["width"] / 2, region["y"] + region["height"] / 2)
    else:
        loc = f"{len(regions)} separate areas"
    note = (
        f"Higher residual in {n} block{'s' if n != 1 else ''} around {loc} "
        f"(up to {peak_ratio:.1f}× the typical block with similar detail)."
    )
    return note, peak_ratio, regions


def _display_region(x0, y0, x1, y1, width, height, transpose: Image.Transpose | None) -> dict:
    if transpose in (Image.Transpose.TRANSPOSE, Image.Transpose.TRANSVERSE,
                     Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270):
        x0, y0, x1, y1 = y0, x0, y1, x1
        width, height = height, width
    if transpose in (Image.Transpose.FLIP_LEFT_RIGHT, Image.Transpose.ROTATE_180,
                     Image.Transpose.TRANSVERSE, Image.Transpose.ROTATE_270):
        x0, x1 = width - x1, width - x0
    if transpose in (Image.Transpose.FLIP_TOP_BOTTOM, Image.Transpose.ROTATE_180,
                     Image.Transpose.TRANSVERSE, Image.Transpose.ROTATE_90):
        y0, y1 = height - y1, height - y0
    return {
        "x": round(float(x0 / width), 6),
        "y": round(float(y0 / height), 6),
        "width": round(float((x1 - x0) / width), 6),
        "height": round(float((y1 - y0) / height), 6),
        "role": "ELA residual outlier",
    }


def _describe_location(cx: float, cy: float) -> str:
    vertical = "top" if cy < 0.33 else ("bottom" if cy > 0.66 else "middle")
    horizontal = "left" if cx < 0.33 else ("right" if cx > 0.66 else "center")
    if vertical == "middle" and horizontal == "center":
        return "centre of the frame"
    return f"{vertical}-{horizontal} area"
