"""Rule-based review prioritization from observed forensic indicators."""

_SCORE_LIMIT = 100
_MEDIUM_THRESHOLD = 25
_HIGH_THRESHOLD = 55


def compute_risk(*, metadata: dict, gps: dict, ela: dict,
                 hashing_duplicates: dict, steganography: dict, ai_detection: dict,
                 ocr: dict | None = None, manipulation: dict | None = None,
                 metadata_integrity: dict | None = None,
                 metadata_consistency: dict | None = None,
                 integrity: dict | None = None) -> dict:
    ocr = ocr or {}
    # ``integrity`` is retained as a compatibility alias for previously saved
    # callers. New reports pass the two independent analyses explicitly.
    metadata_integrity = metadata_integrity if metadata_integrity is not None else (integrity or {})
    metadata_consistency = metadata_consistency or {}
    breakdown: list[dict] = []

    # Only contradictions from the consistency analyzer add points. Missing
    # EXIF and software tags remain integrity notes, not consistency findings.
    metadata_warning_count = len(_scored_metadata_warnings(metadata_consistency))
    if metadata_warning_count:
        label = "warning" if metadata_warning_count == 1 else "warnings"
        breakdown.append({
            "label": f"{metadata_warning_count} metadata consistency {label}.",
            "points": 15 * metadata_warning_count,
        })

    ela_scored = (
        ela.get("available") is not False and ela.get("applicable")
        and ela.get("counts_toward_risk", True)
    )
    ela_score = _valid_score(ela.get("suspicious_score")) if ela_scored else None
    if ela_score is not None and ela_score >= 35:
        breakdown.append({
            "label": f"Localized JPEG recompression residuals (ELA index {ela_score:g}/100).",
            "points": 25 if ela_score >= 60 else 10,
        })

    stego_available = (
        bool(steganography) and steganography.get("available") is not False
        and steganography.get("analysis_status") != "unavailable"
    )
    stego_suspicious = stego_available and steganography.get("suspicious")
    if stego_suspicious:
        breakdown.append({"label": "Steganography indicators present.", "points": 20})

    ai_available = ai_detection.get("available") is not False
    ai_score = _valid_score(ai_detection.get("probability_percent")) if ai_available else None
    face_score = _valid_score(ai_detection.get("face_manipulation_percent")) if ai_available else None
    # Both models share a provider. Count the stronger contribution once.
    ai_points = 0
    ai_findings = []
    if ai_score is not None and ai_score >= 30:
        ai_points = 25 if ai_score >= 60 else 10
        ai_findings.append(f"AI generation {ai_score:g}%")
    if face_score is not None and face_score >= 50:
        ai_points = max(ai_points, 15)
        ai_findings.append(f"face manipulation {face_score:g}%")
    if ai_points:
        breakdown.append({
            "label": f"Provider model signals ({', '.join(ai_findings)}).",
            "points": ai_points,
        })

    ocr_counts = ocr.get("counts") or {}
    overlay_regions = sum(
        count for label in ("Stamp", "Watermark")
        if type(count := ocr_counts.get(label)) is int and count > 0
    )

    points = min(sum(item["points"] for item in breakdown), _SCORE_LIMIT)
    level = (
        "HIGH RISK" if points >= _HIGH_THRESHOLD
        else "MEDIUM RISK" if points >= _MEDIUM_THRESHOLD
        else "LOW RISK"
    )
    model_scores = [score for score in (ai_score, face_score) if score is not None]
    model_score = max(model_scores) if model_scores else None

    return {
        "risk_score": points,
        "risk_level": level,
        "score_method": "IIADS review points v2",
        "score_limit": _SCORE_LIMIT,
        "score_thresholds": {"medium": _MEDIUM_THRESHOLD, "high": _HIGH_THRESHOLD},
        "scoring_breakdown": breakdown,
        "contributing_factors": [item["label"] for item in breakdown],
        "disclaimer": (
            "Review points summarize the configured screening rules. They have no probability "
            "calibration. Use the observed findings and analysis coverage to guide manual review."
        ),
        "dashboard": {
            "metadata": (
                "Available" if metadata.get("has_exif") is True
                else "Not present" if metadata.get("has_exif") is False
                else "Analysis unavailable"
            ),
            "gps": "Available" if gps.get("available") else "Not available",
            "camera_information": (
                "Available" if (metadata.get("camera_device") or {}).get("model")
                else "Not available"
            ),
            "date_time": (
                "Available" if (metadata.get("date_time") or {}).get("original_capture_date")
                else "Not available"
            ),
            "metadata_consistency": _metadata_consistency_label(metadata_consistency),
            "metadata_integrity": _metadata_integrity_label(metadata_integrity),
            "ela": _ela_label(ela, ela_scored, ela_score),
            # These bounded heuristics are screening signals. Keep their
            # coverage/findings visible without inventing calibrated risk
            # weights or counting the existing ELA evidence twice.
            "manipulation": _manipulation_label(manipulation),
            "sha256": "Generated",
            "duplicate_detection": (
                "Not available" if not hashing_duplicates or hashing_duplicates.get("available") is False
                else "Exact match found" if hashing_duplicates.get("match_type") == "exact"
                else "Possible match found" if hashing_duplicates.get("match_found")
                else "Exact comparison only" if hashing_duplicates.get("compared_hashes")
                and "pHash" not in hashing_duplicates["compared_hashes"]
                else "No match"
            ),
            "steganography": (
                "Not available" if not stego_available
                else "Suspicious indicators" if stego_suspicious
                else "Review recommended" if steganography.get("verdict") == "review"
                else "Limited analysis" if steganography.get("analysis_status") not in {None, "complete"}
                else "No obvious indicator"
            ),
            "ai_deepfake": (
                "Not available" if model_score is None
                else "High indication" if model_score >= 60
                else "Moderate indication" if model_score >= 30
                else "Low indication"
            ),
            "embedded_text": (
                "Not available" if not ocr.get("available")
                else f"{overlay_regions} overlay region(s)" if overlay_regions
                else f"{len(ocr.get('regions') or [])} text region(s)" if ocr.get("regions")
                else "No embedded text"
            ),
        },
    }


def _valid_score(value) -> int | float | None:
    if type(value) in (int, float) and 0 <= value <= 100:
        return value
    return None


def _ela_label(ela: dict, ela_scored: bool, score: int | float | None) -> str:
    if not ela or ela.get("available") is False:
        return "Not available"
    if not ela.get("applicable"):
        return "Not applicable"
    if not ela_scored:
        return "Informational preview"
    if score is None:
        return "Limited analysis"
    return "Review recommended" if score >= 35 else "No major indicator"


def _manipulation_label(result: dict | None) -> str:
    if not result:
        return "Not analyzed"
    status = result.get("status")
    if status == "review" and result.get("available"):
        return "Review recommended"
    if status == "limited":
        return "Limited analysis"
    if not result.get("available") or status == "unavailable":
        return "Not available"
    if status == "no_indicator":
        return "No obvious indicator"
    return "Limited analysis"


def _scored_metadata_warnings(consistency: dict) -> set[str]:
    if consistency.get("available") is False:
        return set()
    reversed_dates = any(
        str(detail).startswith("The modification timestamp precedes")
        for detail in (consistency.get("warnings") or [])
    )
    return {
        check["check"]
        for check in (consistency.get("checks") or [])
        if check.get("status") == "warning" and (
            check.get("check") == "Camera make / model consistency"
            or (reversed_dates and check.get("check") == "Creation vs modification date")
        )
    }


def _metadata_consistency_label(consistency: dict) -> str:
    if consistency.get("available") is False:
        return "Analysis unavailable"

    checks = consistency.get("checks") or []
    # Only contradictions in comparable fields merit a review label. A
    # third-party lens is retained as an informational note.
    if _scored_metadata_warnings(consistency):
        return "Review recommended"

    consistency_checks = {
        "Creation vs modification date",
        "Capture vs digitized date",
        "Visible date stamp vs capture date",
        "EXIF vs XMP dates",
        "XMP vs container dates",
        "Container vs EXIF dates",
        "EXIF vs XMP camera fields",
        "EXIF vs container camera fields",
        "Camera / lens pairing",
        "Camera make / model consistency",
    }
    comparable = [
        check for check in checks
        if check.get("check") in consistency_checks and check.get("status") in {"ok", "note"}
    ]
    if not comparable:
        return "Insufficient data"
    if consistency.get("observations") or consistency.get("warnings"):
        return "Informational note"
    return "No major inconsistency"


def _metadata_integrity_label(integrity: dict) -> str:
    if integrity.get("available") is False:
        return "Analysis unavailable"
    if integrity.get("warnings"):
        return "Review recommended"
    if integrity.get("observations"):
        return "Informational note"
    if integrity.get("checks"):
        return "No integrity warning"
    return "Insufficient data"
