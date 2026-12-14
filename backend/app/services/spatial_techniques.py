"""
Module 13 - Forensic Image Enhancement.

Each technique is an on-demand, non-destructive preview rendered from the
case's original bytes. Nothing here is analysed and nothing is written into
the case report: enhancement makes detail *visible to an examiner*, it never
produces a finding.

Only operations with a defensible use in image examination are offered, in
line with what SWGDE lists as acceptable processing (levels/curves, contrast
and histogram operations, sharpening, noise reduction):

  gamma          Recover detail crushed into shadows or blown highlights
  hist_equalize  Spread a flat histogram; CLAHE does it per tile
  denoise        Suppress sensor/compression noise so real detail stands out
  sharpen        Unsharp mask - counteract lens/motion softness
  highpass       High-frequency residual - retouching, clone and splice traces

  combined       The chain an examiner actually runs, in a sensible order

Deliberately absent are the textbook demonstrations that degrade or invent
image content (subsampling, negation/inversion, histogram specification
against a synthetic target, box/emboss kernels, injecting noise before
filtering it). None of them can support a forensic conclusion, and a
processed image that looks like evidence but is not is worse than no
processing at all.

Previews are written to one file per case per technique and overwritten on
re-render, so repeated experiments never accumulate on disk. `TECHNIQUES`
doubles as the schema the API publishes so the UI builds its controls from it.
"""
import datetime as dt
import json
import logging
import os
import time

import cv2
import numpy as np
from PIL import Image

from app.config import ANALYSIS_MAX_EDGE, ENHANCED_DIR
from app.services.imaging import load_rgb

logger = logging.getLogger(__name__)

HIST_BINS = 64


def _range(label, lo, hi, default, step=0.05, help=""):
    return {"type": "range", "label": label, "min": lo, "max": hi, "default": default,
            "step": step, "help": help}


def _select(label, options, default, help=""):
    return {"type": "select", "label": label, "options": options, "default": default, "help": help}


def _bool(label, default, help=""):
    return {"type": "bool", "label": label, "default": default, "help": help}


TECHNIQUES: dict[str, dict] = {
    "gamma": {
        "label": "Gamma / Power-Law Correction",
        "summary": "s = c · r^gamma on normalised intensity. gamma < 1 lifts detail out of "
                   "shadows, gamma > 1 pulls back blown highlights. A monotonic point "
                   "operation: it changes no pixel's rank, so nothing is invented.",
        "params": {
            "gamma": _range("Gamma", 0.1, 5.0, 0.6, 0.05,
                            "Below 1 brightens dark areas; above 1 darkens bright ones."),
            "c": _range("Scale constant c", 0.5, 2.0, 1.0, 0.05),
        },
        "shows_histogram": True,
    },
    "hist_equalize": {
        "label": "Histogram Equalization (global / CLAHE)",
        "summary": "Spreads a compressed luminance histogram across the full range, so a flat, "
                   "hazy or underexposed frame reveals its structure. CLAHE works per tile with "
                   "a clip limit, which keeps it from amplifying noise in already-flat areas.",
        "params": {
            "method": _select("Method", ["clahe", "global"], "clahe",
                              "CLAHE is local and safer on uneven lighting; global is one "
                              "mapping for the whole frame."),
            "clip_limit": _range("CLAHE clip limit", 1.0, 8.0, 2.0, 0.5,
                                 "Lower clips harder and amplifies less noise."),
            "tiles": _range("CLAHE tile grid", 2, 16, 8, 1),
        },
        "shows_histogram": True,
    },
    "denoise": {
        "label": "Noise Reduction",
        "summary": "Suppresses sensor and compression noise so genuine detail stands out. "
                   "Median clears impulse noise, bilateral and non-local means preserve edges "
                   "while smoothing flat areas; mean and Gaussian blur everything equally.",
        "params": {
            "filter": _select("Filter", ["nlmeans", "bilateral", "median", "gaussian", "mean"],
                              "bilateral",
                              "Edge-preserving filters (NL-means, bilateral) are the safe choice: "
                              "blurring filters remove fine evidence along with the noise."),
            "size": _range("Filter size / strength", 1, 15, 5, 2,
                           "Kernel size for mean/Gaussian/median (odd); strength for "
                           "bilateral/NL-means. Higher removes more noise and more detail."),
        },
        "shows_histogram": False,
    },
    "sharpen": {
        "label": "Unsharp Mask Sharpening",
        "summary": "Adds back a scaled copy of the image's own high-frequency content to "
                   "counteract lens softness or slight motion blur. The threshold keeps flat, "
                   "noisy areas from being sharpened into texture that was never there.",
        "params": {
            "amount": _range("Amount", 0.0, 3.0, 0.8, 0.1,
                             "How much of the high-frequency detail is added back."),
            "radius": _range("Radius (sigma)", 0.5, 8.0, 2.0, 0.5,
                             "Scale of the detail being enhanced; small values sharpen fine "
                             "texture, large values add local contrast."),
            "threshold": _range("Threshold", 0, 40, 4, 1,
                                "Pixels whose local contrast is below this are left alone, so "
                                "noise in flat areas is not amplified."),
        },
        "shows_histogram": False,
    },
    "highpass": {
        "label": "High-Pass Residual",
        "summary": "|image − Gaussian(image)| amplified by a fixed gain: what is left is the "
                   "frame's high-frequency content. Retouched, cloned, resampled or pasted "
                   "regions carry a different amount of it than their surroundings, and JPEG "
                   "block edges show up as a grid.",
        "params": {
            "sigma": _range("Blur sigma", 0.5, 12.0, 2.0, 0.5,
                            "Width of the low-pass copy that is subtracted; larger sigma keeps "
                            "coarser structure in the residual."),
            "gain": _range("Residual gain", 1, 24, 8, 1,
                           "Fixed amplification, not auto-stretched - so brightness is "
                           "comparable between regions and between images."),
            "grayscale": _bool("Luminance only", False,
                               "Colour shows resampling fringes; luminance makes texture "
                               "differences easier to judge."),
        },
        "shows_histogram": True,
    },
    "combined": {
        "label": "Combined Enhancement Chain",
        "summary": "The order an examiner works in: reduce noise first, correct exposure, "
                   "equalize local contrast, then sharpen last - so sharpening is applied to "
                   "clean detail rather than amplified noise. Each step is optional.",
        "params": {
            "denoise": _range("Noise reduction", 0.0, 1.0, 0.3),
            "gamma": _range("Gamma", 0.2, 3.0, 1.2),
            "clahe": _bool("CLAHE histogram equalization", True),
            "contrast": _range("Contrast", 0.5, 2.5, 1.15),
            "brightness": _range("Brightness", 0.5, 2.0, 1.05),
            "sharpen": _range("Sharpen (unsharp mask)", 0.0, 2.0, 0.6),
        },
        "shows_histogram": True,
    },
}


def technique_catalog() -> list[dict]:
    """What GET /api/techniques publishes for the UI."""
    return [{"id": key, **spec} for key, spec in TECHNIQUES.items()]


def normalize_params(params: dict | None, technique: str) -> dict:
    """Merges caller params over the technique's defaults and clamps each one.
    Unknown keys are ignored, unknown options fall back to the default."""
    schema = TECHNIQUES[technique]["params"]
    merged = {name: spec["default"] for name, spec in schema.items()}
    for name, value in (params or {}).items():
        spec = schema.get(name)
        if spec is None:
            continue
        if spec["type"] == "bool":
            merged[name] = bool(value)
        elif spec["type"] == "select":
            if value in spec["options"]:
                merged[name] = value
        else:
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            numeric = max(spec["min"], min(spec["max"], numeric))
            merged[name] = int(round(numeric)) if float(spec["step"]).is_integer() else numeric
    return merged


# ---------------------------------------------------------------------------
# Techniques. Each takes a BGR uint8 image and the normalised params, and
# returns (image, list of human-readable steps).
# ---------------------------------------------------------------------------
def _t_gamma(img, p):
    gamma, c = float(p["gamma"]), float(p["c"])
    lut = np.clip(c * ((np.arange(256) / 255.0) ** gamma) * 255.0, 0, 255).astype(np.uint8)
    return cv2.LUT(img, lut), [f"Power law: s = {c:.2f} * r^{gamma:.2f} via 256-entry LUT"]


def _t_hist_equalize(img, p):
    ycc = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb)
    y = ycc[..., 0]
    if p["method"] == "global":
        ycc[..., 0] = cv2.equalizeHist(y)
        steps = ["Global histogram equalization on luminance (Y of YCrCb)"]
    else:
        tiles = max(2, int(p["tiles"]))
        clahe = cv2.createCLAHE(clipLimit=float(p["clip_limit"]), tileGridSize=(tiles, tiles))
        ycc[..., 0] = clahe.apply(y)
        steps = [f"CLAHE on luminance: clip={p['clip_limit']:.1f}, {tiles}x{tiles} tiles"]
    return cv2.cvtColor(ycc, cv2.COLOR_YCrCb2BGR), steps


def _t_denoise(img, p):
    size = int(p["size"])
    k = size if size % 2 == 1 else size + 1
    f = p["filter"]
    if f == "mean":
        out = cv2.blur(img, (k, k)); step = f"Mean (box) filter {k}x{k}"
    elif f == "gaussian":
        out = cv2.GaussianBlur(img, (k, k), 0); step = f"Gaussian filter {k}x{k}"
    elif f == "median":
        out = cv2.medianBlur(img, k); step = f"Median filter {k}x{k}"
    elif f == "bilateral":
        out = cv2.bilateralFilter(img, 9, 15 * size, 15 * size)
        step = f"Bilateral filter d=9, sigma={15 * size} (edges preserved)"
    else:
        out = cv2.fastNlMeansDenoisingColored(img, None, size, size, 7, 11)
        step = f"Non-local means h={size} (edges preserved)"
    return out, [step]


def _t_sharpen(img, p):
    amount, radius = float(p["amount"]), float(p["radius"])
    threshold = int(p["threshold"])
    blurred = cv2.GaussianBlur(img, (0, 0), radius)
    sharpened = cv2.addWeighted(img, 1.0 + amount, blurred, -amount, 0)
    steps = [f"Unsharp mask: amount={amount:.2f}, radius(sigma)={radius:.1f}"]
    if threshold > 0:
        # Only pixels that already carry local contrast are sharpened, so a
        # flat noisy sky is not turned into texture.
        local_contrast = cv2.absdiff(img, blurred).max(axis=2)
        mask = (local_contrast >= threshold)[..., None]
        out = np.where(mask, sharpened, img)
        steps.append(f"Applied only where local contrast >= {threshold} "
                     f"({100 * mask.mean():.1f}% of pixels)")
    else:
        out = sharpened
    return out.astype(np.uint8), steps


def _t_highpass(img, p):
    sigma, gain = float(p["sigma"]), float(p["gain"])
    blurred = cv2.GaussianBlur(img, (0, 0), sigma)
    residual = cv2.absdiff(img, blurred).astype(np.float32) * gain
    out = np.clip(residual, 0, 255).astype(np.uint8)
    steps = [f"High-pass residual: |image - Gaussian(sigma={sigma:.1f})|, amplified {gain:.0f}x"]
    if p["grayscale"]:
        out = cv2.cvtColor(cv2.cvtColor(out, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
        steps.append("Shown as luminance only")
    return out, steps


def _t_combined(img, p):
    steps = []
    if p["denoise"] > 0.01:
        strength = int(round(3 + p["denoise"] * 7))
        img = cv2.fastNlMeansDenoisingColored(img, None, strength, strength, 7, 11)
        steps.append(f"Noise reduction (h={strength})")
    if abs(p["gamma"] - 1.0) > 0.01:
        inv = 1.0 / max(p["gamma"], 1e-6)
        lut = np.array([((i / 255.0) ** inv) * 255 for i in range(256)]).astype("uint8")
        img = cv2.LUT(img, lut)
        steps.append(f"Gamma correction (gamma={p['gamma']:.2f})")
    if p["clahe"]:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        lab[..., 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[..., 0])
        img = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
        steps.append("CLAHE histogram equalization (clip=2.0, 8x8 tiles)")
    contrast, brightness = p["contrast"], p["brightness"]
    if abs(contrast - 1.0) > 0.01 or abs(brightness - 1.0) > 0.01:
        img = cv2.convertScaleAbs(img, alpha=contrast * brightness,
                                  beta=128 * (1 - contrast) * brightness)
        steps.append(f"Contrast x{contrast:.2f}, brightness x{brightness:.2f}")
    if p["sharpen"] > 0.01:
        blurred = cv2.GaussianBlur(img, (0, 0), 2.0)
        img = cv2.addWeighted(img, 1 + p["sharpen"], blurred, -p["sharpen"], 0)
        steps.append(f"Unsharp mask (amount={p['sharpen']:.2f})")
    return img, steps


_IMPL = {
    "gamma": _t_gamma,
    "hist_equalize": _t_hist_equalize,
    "denoise": _t_denoise,
    "sharpen": _t_sharpen,
    "highpass": _t_highpass,
    "combined": _t_combined,
}


def _luminance_histogram(bgr: np.ndarray) -> list[int]:
    """64-bin luminance histogram, normalised to 0-100 for the UI's bars."""
    y = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    counts = np.bincount((y // (256 // HIST_BINS)).ravel(), minlength=HIST_BINS).astype(np.float64)
    peak = counts.max() or 1.0
    return [int(round(100 * c / peak)) for c in counts]


def preview_filename(case_id: int, technique: str) -> str:
    return f"tech_{case_id}_{technique}.jpg"


def _write_sidecar(case_id: int, technique: str, label: str,
                   settings: dict, steps: list, filename: str) -> None:
    record = {
        "technique": technique,
        "technique_label": label,
        "settings": settings,
        "steps_applied": steps,
        "preview_url": f"/static/enhanced/{filename}",
        "rendered_at": dt.datetime.utcnow().isoformat(timespec="seconds"),
    }
    try:
        (ENHANCED_DIR / f"tech_{case_id}_{technique}.json").write_text(
            json.dumps(record), encoding="utf-8")
    except OSError as exc:
        # Losing the record must not lose the preview.
        logger.warning("Could not record enhancement settings: %s", exc)


def rendered_previews(case_id: int) -> list[dict]:
    """Every enhancement an examiner actually rendered for this case, oldest
    first. Used by the PDF; empty when they rendered none."""
    out = []
    for path in ENHANCED_DIR.glob(f"tech_{case_id}_*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (ENHANCED_DIR / os.path.basename(record.get("preview_url", ""))).is_file():
            out.append(record)
    out.sort(key=lambda r: r.get("rendered_at") or "")
    return out


def apply_technique(raw_bytes: bytes, case_id: int, technique: str,
                    params: dict | None = None) -> dict:
    spec = TECHNIQUES[technique]
    settings = normalize_params(params, technique)

    try:
        pil, _ = load_rgb(raw_bytes, ANALYSIS_MAX_EDGE["enhance"])
        img = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
        before_hist = _luminance_histogram(img) if spec["shows_histogram"] else None

        out, steps = _IMPL[technique](img, settings)

        # One file per case per technique, overwritten on every re-render; the
        # version query keeps the browser from showing a cached earlier render.
        filename = preview_filename(case_id, technique)
        Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB)).save(ENHANCED_DIR / filename, quality=92)

        # A sidecar recording what was rendered and with which settings. The
        # PDF reads these so an enhanced view that an examiner relied on is
        # documented with its parameters, not just shown.
        _write_sidecar(case_id, technique, spec["label"], settings, steps, filename)

        return {
            "available": True,
            "technique": technique,
            "technique_label": spec["label"],
            "preview_url": f"/static/enhanced/{filename}?v={int(time.time() * 1000)}",
            "settings": settings,
            "steps_applied": steps,
            "histogram": (
                {"bins": HIST_BINS, "before": before_hist, "after": _luminance_histogram(out)}
                if spec["shows_histogram"] else None
            ),
            "message": "Preview generated.",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("Enhancement technique %s failed: %s", technique, exc)
        return {
            "available": False,
            "technique": technique,
            "technique_label": spec["label"],
            "preview_url": None,
            "settings": settings,
            "steps_applied": [],
            "histogram": None,
            "message": f"Technique failed: {exc}",
        }
