"""Bounded Aletheia structural steganalysis for Module 08.

This module embeds the Sample Pair Analysis (SPA) attack from Daniel Lerch's
MIT-licensed Aletheia toolbox.  The small, deterministic structural attack is
appropriate for an upload request; Aletheia's full ``auto`` pipeline is not:
that pipeline needs TensorFlow models, Octave and external stego binaries and
may download resources at run time.

The original implementation is:
https://github.com/daniellerch/aletheia/blob/master/aletheialib/attacks.py

Changes made here are deliberately narrow: errors are returned as data rather
than terminating the process, alpha is excluded, rectangular images use the
actual number of neighbouring pairs, and results are JSON-safe.  The bundled
license is in ``ALETHEIA_LICENSE.txt`` beside this file.
"""
from __future__ import annotations

from cmath import sqrt
from typing import Sequence

import numpy as np

from app.config import ALETHEIA_ENABLED, ALETHEIA_SPA_THRESHOLD


ENGINE_NAME = "Aletheia"
MODE_NAME = "Embedded structural SPA"
_REVIEW_THRESHOLD = 0.05


def not_applicable(reason: str, *, status: str = "not_applicable") -> dict:
    """Return a stable result when the embedded Aletheia attack cannot run."""
    return {
        "engine": ENGINE_NAME,
        "implementation": "embedded",
        "mode": MODE_NAME,
        "available": bool(ALETHEIA_ENABLED),
        "applicable": False,
        "status": status,
        "suspicious": False,
        "threshold": ALETHEIA_SPA_THRESHOLD,
        "review_threshold": _REVIEW_THRESHOLD,
        "max_estimated_payload": None,
        "channel_scores": {},
        "message": reason,
        "coverage": (
            "Aletheia SPA estimates pixel-domain LSB replacement in 8-bit lossless rasters."
        ),
        "limitation": (
            "The embedded mode does not run Aletheia's TensorFlow DCI-SI models, Octave "
            "attacks, Steghide/OutGuess/F5 extraction, or JPEG DCT-coefficient classifiers."
        ),
    }


def scan_array(image: np.ndarray, labels: Sequence[str]) -> dict:
    """Run Aletheia's SPA attack independently over every non-alpha channel."""
    if not ALETHEIA_ENABLED:
        result = not_applicable(
            "Aletheia scanning is disabled by ALETHEIA_ENABLED=false.", status="disabled"
        )
        result["available"] = False
        return result

    if image.ndim != 3 or image.shape[0] < 2 or image.shape[1] < 2:
        return not_applicable("Aletheia SPA needs a two-dimensional pixel plane.")
    if image.dtype != np.uint8:
        return not_applicable(
            f"Embedded Aletheia SPA currently supports 8-bit samples; this raster uses {image.dtype}."
        )

    names = list(labels)
    if len(names) != image.shape[2]:
        names = [f"channel {index + 1}" for index in range(image.shape[2])]
    indices = [index for index, name in enumerate(names) if name.upper() != "A"]
    if not indices:
        return not_applicable("The raster contains only an alpha channel.")

    scores: dict[str, float] = {}
    for index in indices:
        estimate = _spa_image(image[:, :, index])
        if estimate is None or not np.isfinite(estimate):
            continue
        # Aletheia returns a payload estimate. Sampling noise can put the
        # algebraic estimate just outside [0, 1], which is not a meaningful
        # payload fraction, so expose the bounded forensic value.
        scores[names[index]] = round(float(np.clip(estimate, 0.0, 1.0)), 4)

    if not scores:
        result = not_applicable(
            "Aletheia SPA could not form a stable estimate from the neighbouring pixels.",
            status="inconclusive",
        )
        result["applicable"] = True
        return result

    maximum = max(scores.values())
    if maximum >= ALETHEIA_SPA_THRESHOLD:
        status = "suspicious"
        message = (
            f"Aletheia SPA estimates up to {maximum:.1%} LSB-replacement payload in a channel."
        )
    elif maximum >= _REVIEW_THRESHOLD:
        status = "review"
        message = (
            f"Aletheia SPA estimates up to {maximum:.1%}; this is a review signal, not a "
            "payload confirmation."
        )
    else:
        status = "no_indicator"
        message = (
            f"Aletheia SPA's largest channel estimate is {maximum:.1%}; no structural "
            "LSB-replacement indicator crossed the configured threshold."
        )

    return {
        "engine": ENGINE_NAME,
        "implementation": "embedded",
        "mode": MODE_NAME,
        "available": True,
        "applicable": True,
        "status": status,
        "suspicious": status == "suspicious",
        "threshold": ALETHEIA_SPA_THRESHOLD,
        "review_threshold": _REVIEW_THRESHOLD,
        "max_estimated_payload": maximum,
        "channel_scores": scores,
        "message": message,
        "coverage": (
            "Aletheia SPA ran on every non-alpha 8-bit channel of the original lossless raster."
        ),
        "limitation": (
            "Structural SPA detects sufficiently large LSB-replacement payloads. A short, "
            "encrypted, keyed/scattered or non-LSB payload can evade it; framing read-back "
            "and the other independent checks remain necessary."
        ),
    }


def _spa_image(channel: np.ndarray) -> float | None:
    """Aletheia SPA payload estimate, made safe for rectangular images."""
    pixels = channel.astype(np.uint8, copy=False)
    first = pixels[:-1, :]
    second = pixels[1:, :]
    if first.size == 0:
        return None

    lsb_zero = (second & 1) == 0
    lsb_one = (second & 1) != 0
    first_less = first < second
    first_greater = first > second

    x_count = int(np.count_nonzero((lsb_zero & first_less) | (lsb_one & first_greater)))
    y_count = int(np.count_nonzero((lsb_zero & first_greater) | (lsb_one & first_less)))
    high_bits = pixels & 0xFE
    equal_high = int(np.count_nonzero(high_bits[:-1, :] == high_bits[1:, :]))
    if equal_high == 0:
        return None

    # Aletheia's reference uses width*(height-1), which assumes a square
    # research crop. The comparison above contains exactly first.size pairs;
    # using that count preserves the equation for rectangular uploads.
    a = 2 * equal_high
    b = 2 * (2 * x_count - first.size)
    c = y_count - x_count
    discriminant = b * b - 4 * a * c
    plus = (-b + sqrt(discriminant)) / (2 * a)
    minus = (-b - sqrt(discriminant)) / (2 * a)
    beta = min(plus.real, minus.real)
    return float(2 * beta)
