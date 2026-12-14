"""
Module 12 - OCR & Embedded Text Detection

Runs Tesseract, groups words into regions, and classifies each as Text Block,
Stamp or Watermark so overlay forgery (a pasted-on date, a fake seal) is
visible rather than just transcribed. Classification is a heuristic over
geometry, colour and stroke contrast - not a trained classifier.

If Tesseract isn't installed the module says so and the other twelve still run.
"""
import logging
import uuid

import cv2
import numpy as np
from PIL import Image

from app.config import ANALYSIS_MAX_EDGE, OCR_DIR, OCR_LANGUAGES, OCR_MIN_CONFIDENCE, TESSERACT_CMD
from app.services.imaging import load_rgb

logger = logging.getLogger(__name__)

try:
    import pytesseract

    if TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
    _PYTESSERACT_IMPORTED = True
except Exception:  # noqa: BLE001
    _PYTESSERACT_IMPORTED = False


def _tesseract_available() -> tuple[bool, str | None]:
    if not _PYTESSERACT_IMPORTED:
        return False, "pytesseract is not installed in this environment."
    try:
        version = str(pytesseract.get_tesseract_version())
        return True, version
    except Exception as exc:  # noqa: BLE001
        return False, f"Tesseract binary not found or not runnable: {exc}"


def detect_embedded_text(raw_bytes: bytes) -> dict:
    available, version_or_error = _tesseract_available()
    if not available:
        return {
            "available": False,
            "message": (
                f"OCR unavailable - {version_or_error} Install the 'tesseract-ocr' system "
                "package (already included in the backend Dockerfile) to enable text detection."
            ),
            "regions": [], "counts": {}, "full_text": "",
            "annotated_image_url": None, "overlay_forgery_suspected": False,
        }

    # Tesseract's cost scales with pixel count and its accuracy does not
    # improve past ~300 dpi-equivalent, so a bounded working copy is both
    # faster and no worse. Region boxes and the annotated image share this
    # frame, so they stay consistent with each other.
    pil_image, scale = load_rgb(raw_bytes, ANALYSIS_MAX_EDGE["ocr"])
    rgb = np.asarray(pil_image)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)

    try:
        data = pytesseract.image_to_data(
            pil_image, lang=OCR_LANGUAGES, output_type=pytesseract.Output.DICT
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Tesseract run failed: %s", exc)
        return {
            "available": False,
            "message": f"OCR run failed: {exc}",
            "regions": [], "counts": {}, "full_text": "",
            "annotated_image_url": None, "overlay_forgery_suspected": False,
        }

    words = _collect_words(data)
    regions = _group_into_regions(words)
    for region in regions:
        region["type"] = _classify_region(region, gray, hsv)

    annotated_url = _render_annotated(rgb, regions) if regions else None

    counts: dict[str, int] = {}
    for region in regions:
        counts[region["type"]] = counts.get(region["type"], 0) + 1

    full_text = "\n".join(r["text"] for r in regions).strip()
    overlay_suspected = any(r["type"] in ("Stamp", "Watermark") for r in regions)

    return {
        "available": True,
        "tesseract_version": version_or_error,
        "message": (
            f"{len(regions)} text region(s) detected."
            if regions else "No readable embedded text detected."
        ),
        "regions": regions,
        "counts": counts,
        "full_text": full_text,
        "word_count": len(words),
        "annotated_image_url": annotated_url,
        "analysis_scale": round(scale, 4),
        "overlay_forgery_suspected": overlay_suspected,
        "disclaimer": (
            "Region types are estimates based on geometry and local contrast. "
            "Stamps and watermarks can come from ordinary camera or publishing workflows. "
            "Their timing and source may require manual verification."
        ),
    }


def _collect_words(data: dict) -> list[dict]:
    words = []
    total = len(data.get("text", []))
    for i in range(total):
        text = (data["text"][i] or "").strip()
        if not text:
            continue
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if conf < OCR_MIN_CONFIDENCE:
            continue
        words.append({
            "text": text,
            "confidence": round(conf, 1),
            "x": int(data["left"][i]),
            "y": int(data["top"][i]),
            "width": int(data["width"][i]),
            "height": int(data["height"][i]),
            "block": int(data.get("block_num", [0] * total)[i]),
            "par": int(data.get("par_num", [0] * total)[i]),
            "line": int(data.get("line_num", [0] * total)[i]),
        })
    return words


def _group_into_regions(words: list[dict]) -> list[dict]:
    """Groups words by Tesseract's own block/paragraph segmentation, which is
    more reliable than re-clustering boxes ourselves."""
    grouped: dict[tuple[int, int], list[dict]] = {}
    for w in words:
        grouped.setdefault((w["block"], w["par"]), []).append(w)

    regions = []
    for (block, par), items in sorted(grouped.items()):
        x0 = min(i["x"] for i in items)
        y0 = min(i["y"] for i in items)
        x1 = max(i["x"] + i["width"] for i in items)
        y1 = max(i["y"] + i["height"] for i in items)
        # Preserve reading order: sort by line, then by horizontal position.
        ordered = sorted(items, key=lambda i: (i["line"], i["x"]))
        regions.append({
            "text": " ".join(i["text"] for i in ordered),
            "word_count": len(items),
            "confidence": round(sum(i["confidence"] for i in items) / len(items), 1),
            "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
            "block": block, "paragraph": par,
        })
    return regions


def _classify_region(region: dict, gray: np.ndarray, hsv: np.ndarray) -> str:
    h_img, w_img = gray.shape[:2]
    x, y, w, h = region["x"], region["y"], region["width"], region["height"]
    if w <= 0 or h <= 0:
        return "Text Block"

    aspect = w / h
    area_fraction = (w * h) / float(w_img * h_img)
    words = region["word_count"]

    patch = gray[max(0, y):min(h_img, y + h), max(0, x):min(w_img, x + w)]
    pad = max(8, int(0.15 * max(w, h)))
    if patch.size == 0:
        return "Text Block"

    # Stroke contrast: how far the glyph strokes sit from the region's own
    # background level. This is what separates a semi-transparent overlay from
    # ordinary ink - measured on real samples, captions land around 75-95 while
    # a blended watermark sits near 50-60. Comparing the patch mean to a
    # surrounding ring (the obvious approach) does *not* separate them, because
    # a large caption shifts its own neighbourhood just as much.
    median = float(np.median(patch))
    p10 = float(np.percentile(patch, 10))
    p90 = float(np.percentile(patch, 90))
    dark_stroke_contrast = median - p10   # dark text on a lighter background
    light_stroke_contrast = p90 - median  # light text on a darker background
    stroke_contrast = max(dark_stroke_contrast, light_stroke_contrast)
    patch_spread = float(patch.std())

    centre_y = (y + h / 2) / h_img
    is_centre_band = 0.3 < centre_y < 0.7
    is_light_on_dark = light_stroke_contrast > dark_stroke_contrast

    # --- Watermark ---------------------------------------------------------
    # Faint strokes, low internal spread, and either very wide or draped across
    # the middle of the frame. A bright-on-dark polarity is the extra tell of an
    # overlaid mark; a dark watermark still qualifies if it is very faint.
    if (
        stroke_contrast < 70
        and patch_spread < 48
        and (aspect > 4 or is_centre_band)
        and (is_light_on_dark or stroke_contrast < 45)
    ):
        return "Watermark"

    # --- Stamp / seal ------------------------------------------------------
    # Two signals that separate a stamp from an ordinary caption, either of
    # which is enough when the region is short and small:
    #   * coloured ink - stamps are typically red/blue/purple, while captions,
    #     signage and document text are near-neutral black/white/grey;
    #   * an enclosing border - the ring around the text carries the strong
    #     edges of a box or circle that the text sits inside.
    if words <= 5 and area_fraction < 0.10:
        ink_is_coloured = _has_coloured_ink(hsv, gray, x, y, w, h)
        has_border = _has_enclosing_border(gray, x, y, w, h, pad)
        compact = 0.35 < aspect < 2.6
        if ink_is_coloured or has_border or compact:
            return "Stamp"

    return "Text Block"


def _has_coloured_ink(hsv: np.ndarray, gray: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
    """True when the *darkest* pixels in the region (the glyph strokes) are
    saturated - i.e. coloured ink rather than black/grey text."""
    h_img, w_img = gray.shape[:2]
    patch_gray = gray[max(0, y):min(h_img, y + h), max(0, x):min(w_img, x + w)]
    patch_hsv = hsv[max(0, y):min(h_img, y + h), max(0, x):min(w_img, x + w)]
    if patch_gray.size == 0:
        return False

    # Glyph pixels = the darkest quartile of the region (text is darker than
    # its own background in the overwhelming majority of real photos).
    threshold = np.percentile(patch_gray, 25)
    mask = patch_gray <= threshold
    if mask.sum() < 12:
        return False

    saturation = patch_hsv[..., 1][mask]
    value = patch_hsv[..., 2][mask]
    # Saturated but not near-black: pure black has undefined/irrelevant hue.
    return float(saturation.mean()) > 90 and float(value.mean()) > 40


def _has_enclosing_border(gray: np.ndarray, x: int, y: int, w: int, h: int, pad: int) -> bool:
    """True when the band immediately around the text is much edgier than the
    text area itself - the signature of a box/circle drawn around it."""
    h_img, w_img = gray.shape[:2]
    y0r, y1r = max(0, y - pad), min(h_img, y + h + pad)
    x0r, x1r = max(0, x - pad), min(w_img, x + w + pad)
    outer = gray[y0r:y1r, x0r:x1r]
    if outer.size == 0 or outer.shape[0] < 6 or outer.shape[1] < 6:
        return False

    edges = cv2.Canny(outer, 60, 160)
    # Blank out the text area so only the surrounding band is measured.
    band = edges.copy()
    iy0, ix0 = y - y0r, x - x0r
    band[max(0, iy0):max(0, iy0) + h, max(0, ix0):max(0, ix0) + w] = 0
    band_pixels = int((band > 0).sum())
    band_area = max(1, band.size - (w * h))
    return (band_pixels / band_area) > 0.06


_REGION_COLORS = {
    "Text Block": (56, 189, 248),   # cyan
    "Stamp": (250, 204, 21),        # amber
    "Watermark": (244, 114, 182),   # pink
}


def _render_annotated(rgb: np.ndarray, regions: list[dict]) -> str | None:
    try:
        canvas = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR).copy()
        for region in regions:
            color_rgb = _REGION_COLORS.get(region["type"], (56, 189, 248))
            color_bgr = (color_rgb[2], color_rgb[1], color_rgb[0])
            x, y, w, h = region["x"], region["y"], region["width"], region["height"]
            cv2.rectangle(canvas, (x, y), (x + w, y + h), color_bgr, 2)
            label = region["type"]
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
            label_y = max(th + 4, y)
            cv2.rectangle(canvas, (x, label_y - th - 4), (x + tw + 6, label_y), color_bgr, -1)
            cv2.putText(canvas, label, (x + 3, label_y - 3),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (10, 15, 25), 1, cv2.LINE_AA)

        out = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
        filename = f"{uuid.uuid4().hex}.jpg"
        out.save(OCR_DIR / filename, quality=90)
        return f"/static/ocr/{filename}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to render OCR annotation: %s", exc)
        return None
