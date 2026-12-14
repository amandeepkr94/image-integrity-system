"""
Module 06 - Image Hashing & Duplicate Detection

SHA-256 (already computed in Module 01) identifies the exact bytes. SHA-384,
SHA-512 and SHA3-256 add modern cryptographic digests; MD5 remains only
for legacy compatibility. Perceptual hashes (pHash, dHash and aHash) summarize
visual structure for similarity comparisons across resized or recompressed images.
"""
import hashlib
import re

import imagehash
from sqlalchemy.orm import Session

from app.config import ANALYSIS_MAX_EDGE, PHASH_DUPLICATE_THRESHOLD
from app.models import ImageRecord
from app.services.imaging import load_rgb

_PHASH_HEX = re.compile(r"[0-9a-fA-F]{16}\Z")


def compute_hashes(raw_bytes: bytes, sha256: str | None = None,
                   allow_perceptual: bool = True) -> dict:
    # Cryptographic digests are over the original bytes. Perceptual hashes are
    # derived from one bounded image decode; pHash remains the duplicate matcher.
    sha256 = sha256 or hashlib.sha256(raw_bytes).hexdigest()
    md5 = hashlib.md5(raw_bytes).hexdigest()
    exact_hashes = {
        "sha256": sha256,
        "sha384": hashlib.sha384(raw_bytes).hexdigest(),
        "sha512": hashlib.sha512(raw_bytes).hexdigest(),
        "sha3_256": hashlib.sha3_256(raw_bytes).hexdigest(),
        "md5": md5,
    }
    if not allow_perceptual:
        return {
            **exact_hashes,
            "phash": None,
            "dhash": None,
            "ahash": None,
            "phash_available": False,
            "phash_note": "Perceptual hashes were skipped for this very large raster; exact hashes are complete.",
        }
    try:
        img, _ = load_rgb(raw_bytes, ANALYSIS_MAX_EDGE["phash"])
        phash = str(imagehash.phash(img))
    except Exception as exc:  # noqa: BLE001 - exact identity hashes remain useful
        return {
            **exact_hashes,
            "phash": None,
            "dhash": None,
            "ahash": None,
            "phash_available": False,
            "phash_note": f"Perceptual hashes could not be generated: {exc}",
        }

    # Keep the existing pHash result independent of the newly surfaced hashes:
    # an optional dHash/aHash failure must not disable duplicate matching.
    try:
        dhash = str(imagehash.dhash(img))
    except Exception:  # noqa: BLE001 - the other hashes remain useful
        dhash = None
    try:
        ahash = str(imagehash.average_hash(img))
    except Exception:  # noqa: BLE001 - the other hashes remain useful
        ahash = None
    return {
        **exact_hashes,
        "phash": phash,
        "dhash": dhash,
        "ahash": ahash,
        "phash_available": True,
    }


def _duplicate_message(result: dict) -> str:
    if result.get("available") is False:
        return result.get("message") or "Hash-based duplicate comparison is unavailable."
    if result.get("match_found"):
        if result.get("match_type") == "exact":
            basis = " and ".join(result.get("match_basis") or ["SHA-256"])
            return f"Duplicate detected: identical {basis} hashes."
        distance = result.get("hamming_distance")
        detail = f" (Hamming distance {distance})" if distance is not None else ""
        return (
            f"Possible duplicate detected by pHash similarity{detail}. "
            "Visual similarity does not confirm identical file bytes."
        )
    compared = ", ".join(result.get("compared_hashes") or ["SHA-256"])
    total = result.get("compared_against", 0)
    message = f"No duplicate match. Compared {compared} against {total} images."
    if result.get("md5_only_match"):
        message = (
            "MD5 matches, but SHA-256 differs; an exact duplicate is not confirmed. "
            "MD5 alone is not sufficient to establish file identity."
        )
    if "pHash" not in (result.get("compared_hashes") or []):
        message += " pHash similarity comparison was unavailable."
    return message


def normalize_duplicate_report(report: dict) -> dict:
    """Present legacy snapshots by hash evidence without changing stored scores."""
    duplicate = report.get("duplicate_detection")
    if not isinstance(duplicate, dict):
        return report
    result = dict(duplicate)
    result.pop("matched_filename", None)
    if "match_basis" not in result:
        result["match_basis"] = (
            ["SHA-256"] if result.get("match_type") == "exact"
            else ["pHash"] if result.get("match_found") else []
        )
    if "compared_hashes" not in result:
        result["compared_hashes"] = ["SHA-256"]
        if "near-duplicate comparison was unavailable" not in (result.get("message") or ""):
            result["compared_hashes"].append("pHash")
    if "Duplicate lookup was unavailable" in (result.get("message") or ""):
        result["available"] = False
    result["message"] = _duplicate_message(result)
    normalized = {**report, "duplicate_detection": result}
    risk = report.get("risk_assessment")
    if isinstance(risk, dict):
        replacements = {
            "Exact duplicate of a previously analyzed file.": "Duplicate detected by identical SHA-256 hash.",
            "Near-duplicate of a previously analyzed file.": "Possible duplicate detected by pHash similarity.",
        }
        normalized["risk_assessment"] = {
            **risk,
            "contributing_factors": [
                replacements.get(reason, reason)
                for reason in (risk.get("contributing_factors") or [])
            ],
        }
    return normalized


def check_duplicates(db: Session, sha256: str, phash: str | None,
                     md5: str | None = None) -> dict:
    """Compare content hashes only; filenames are neither queried nor returned.

    SHA-256 establishes exact identity. MD5 corroborates that record but never
    overrides a different SHA-256, because MD5 alone can collide. pHash is a
    visual-similarity signal, not proof of byte identity.
    """
    phash = phash if isinstance(phash, str) and _PHASH_HEX.fullmatch(phash) else None
    total_compared = db.query(ImageRecord.id).count()
    compared_hashes = ["SHA-256"] + (["MD5"] if md5 else [])
    if phash:
        compared_hashes.append("pHash")
    result = {
        "available": True,
        "compared_against": total_compared,
        "compared_hashes": compared_hashes,
        "match_found": False,
        "match_type": None,
        "match_basis": [],
        "matched_record_id": None,
        "hamming_distance": None,
    }
    exact = (
        db.query(ImageRecord.id, ImageRecord.md5)
        .filter(ImageRecord.sha256 == sha256)
        .order_by(ImageRecord.id)
        .first()
    )
    result["md5_only_match"] = False
    if exact is not None:
        result.update(
            match_found=True, match_type="exact", matched_record_id=exact.id,
            match_basis=["SHA-256"] + (["MD5"] if md5 and exact.md5 == md5 else []),
        )
    elif md5:
        result["md5_only_match"] = (
            db.query(ImageRecord.id).filter(ImageRecord.md5 == md5).first() is not None
        )
    if exact is None and phash:
        candidate_phash = int(phash, 16)
        best_id = None
        best_distance = PHASH_DUPLICATE_THRESHOLD + 1
        records = db.query(ImageRecord.id, ImageRecord.phash).order_by(ImageRecord.id).yield_per(512)
        for record_id, stored_phash in records:
            if not isinstance(stored_phash, str) or not _PHASH_HEX.fullmatch(stored_phash):
                continue
            distance = (candidate_phash ^ int(stored_phash, 16)).bit_count()
            if distance < best_distance:
                best_distance = distance
                best_id = record_id
                if distance == 0:
                    break
        if best_id is not None:
            result.update(
                match_found=True, match_type="near-duplicate", matched_record_id=best_id,
                match_basis=["pHash"], hamming_distance=best_distance,
                distance_threshold=PHASH_DUPLICATE_THRESHOLD,
            )
    result["message"] = _duplicate_message(result)
    return result
