"""Hash-based duplicate decisions must be independent of upload filenames."""
import copy
import hashlib
import io
import unittest
from unittest.mock import patch

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import ImageRecord
from app.services import hashing


class DuplicateHashTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        threshold = patch.object(hashing, "PHASH_DUPLICATE_THRESHOLD", 8)
        threshold.start()
        self.addCleanup(threshold.stop)

    def add_record(self, filename, sha256, md5, phash):
        record = ImageRecord(
            original_filename=filename,
            stored_filename=f"stored-{self.db.query(ImageRecord).count()}.png",
            sha256=sha256, md5=md5, phash=phash,
            file_size_bytes=100, width=32, height=32,
        )
        self.db.add(record)
        self.db.commit()
        return record

    def test_identical_bytes_match_even_when_filename_changes(self):
        pixels = Image.new("RGB", (32, 32), (40, 80, 120))
        encoded = io.BytesIO()
        pixels.save(encoded, "PNG")
        data = encoded.getvalue()
        hashes = hashing.compute_hashes(data)
        self.assertEqual(hashes["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(hashes["md5"], hashlib.md5(data).hexdigest())
        stored = self.add_record("old-name.png", **hashes_for_record(hashes))

        result = hashing.check_duplicates(
            self.db, hashes["sha256"], hashes["phash"], md5=hashes["md5"]
        )
        self.assertTrue(result["match_found"])
        self.assertEqual(result["match_type"], "exact")
        self.assertEqual(result["matched_record_id"], stored.id)
        self.assertEqual(result["match_basis"], ["SHA-256", "MD5"])
        self.assertNotIn("matched_filename", result)
        self.assertNotIn("old-name.png", result["message"])
        stored.original_filename = "completely-renamed.jpg"
        self.db.commit()
        self.assertEqual(result, hashing.check_duplicates(
            self.db, hashes["sha256"], hashes["phash"], md5=hashes["md5"]
        ))

    def test_same_filename_with_different_hashes_is_not_a_match(self):
        self.add_record("same-name.jpg", "a" * 64, "a" * 32, "0000000000000000")
        result = hashing.check_duplicates(
            self.db, "b" * 64, "ffffffffffffffff", md5="b" * 32
        )
        self.assertFalse(result["match_found"])
        self.assertIsNone(result["match_type"])
        self.assertIsNone(result["matched_record_id"])
        self.assertEqual(result["match_basis"], [])
        self.assertNotIn("matched_filename", result)

    def test_sha256_identity_precedes_a_closer_perceptual_candidate(self):
        self.add_record("lookalike.jpg", "a" * 64, "a" * 32, "0000000000000000")
        identical = self.add_record("exact.jpg", "b" * 64, "b" * 32, "ffffffffffffffff")
        result = hashing.check_duplicates(self.db, "b" * 64, "0000000000000000")
        self.assertEqual(result["matched_record_id"], identical.id)
        self.assertEqual(result["match_type"], "exact")
        self.assertEqual(result["match_basis"], ["SHA-256"])

    def test_md5_is_only_corroboration_of_the_exact_sha256_record(self):
        self.add_record("other.jpg", "a" * 64, "c" * 32, "0000000000000000")
        result = hashing.check_duplicates(
            self.db, "b" * 64, "ffffffffffffffff", md5="c" * 32
        )
        self.assertFalse(result["match_found"])
        self.assertEqual(result["match_basis"], [])
        exact = hashing.check_duplicates(
            self.db, "a" * 64, "0000000000000000", md5="d" * 32
        )
        self.assertEqual(exact["match_type"], "exact")
        self.assertEqual(exact["match_basis"], ["SHA-256"])

    def test_perceptual_match_reports_hash_distance_without_filename(self):
        self.add_record("far.jpg", "a" * 64, "a" * 32, "ffffffffffffffff")
        nearest = self.add_record("near.png", "b" * 64, "b" * 32, "0000000000000001")
        result = hashing.check_duplicates(
            self.db, "c" * 64, "0000000000000000", md5="c" * 32
        )
        self.assertTrue(result["match_found"])
        self.assertEqual(result["match_type"], "near-duplicate")
        self.assertEqual(result["matched_record_id"], nearest.id)
        self.assertEqual(result["hamming_distance"], 1)
        self.assertEqual(result["match_basis"], ["pHash"])
        self.assertNotIn("matched_filename", result)
        self.assertNotIn("near.png", result["message"])

    def test_invalid_historical_perceptual_hash_does_not_abort_lookup(self):
        self.add_record("broken.jpg", "a" * 64, "a" * 32, "not-a-hash")
        self.add_record("legacy-binary.jpg", "d" * 64, "d" * 32, b"0000000000000000")
        nearest = self.add_record("valid.jpg", "b" * 64, "b" * 32, "0000000000000001")
        result = hashing.check_duplicates(self.db, "c" * 64, "0000000000000000")
        self.assertEqual(result["matched_record_id"], nearest.id)
        self.assertEqual(result["match_basis"], ["pHash"])

    def test_missing_perceptual_hash_reports_limited_comparison(self):
        self.add_record("earlier.jpg", "a" * 64, "a" * 32, "0000000000000000")
        result = hashing.check_duplicates(self.db, "b" * 64, None, md5="b" * 32)
        self.assertFalse(result["match_found"])
        self.assertEqual(result["compared_against"], 1)
        self.assertEqual(result["match_basis"], [])
        self.assertIsNone(result["hamming_distance"])
        self.assertIn("SHA-256", result["message"])
        self.assertIn("unavailable", result["message"].lower())


def hashes_for_record(hashes):
    return {key: hashes[key] for key in ("sha256", "md5", "phash")}


class StoredDuplicatePresentationTests(unittest.TestCase):
    def test_legacy_normalization_preserves_evidence_and_does_not_mutate_source(self):
        for match_type, basis, message, reason in (
            ("exact", "SHA-256", "Exact duplicate of a previously analyzed file ('old-secret-name.jpg').",
             "Exact duplicate of a previously analyzed file."),
            ("near-duplicate", "pHash", "Visually similar to a previously analyzed file ('old-secret-name.jpg'), perceptual-hash distance 2.",
             "Near-duplicate of a previously analyzed file."),
        ):
            report = {
                "record_id": 17,
                "duplicate_detection": {
                    "match_found": True, "match_type": match_type,
                    "matched_record_id": 3, "matched_filename": "old-secret-name.jpg",
                    "compared_against": 8, "hamming_distance": 0 if match_type == "exact" else 2,
                    "message": message,
                },
                "risk_assessment": {
                    "risk_score": 35, "risk_level": "MEDIUM RISK",
                    "contributing_factors": [reason, "Other existing finding."],
                    "dashboard": {"duplicate_detection": "Match found"},
                },
                "hashing": {"sha256": "a" * 64, "md5": "b" * 32, "phash": "0000000000000000"},
            }
            original = copy.deepcopy(report)
            with self.subTest(match_type=match_type):
                normalized = hashing.normalize_duplicate_report(report)
                self.assertEqual(report, original)
                duplicate = normalized["duplicate_detection"]
                self.assertEqual(duplicate["match_type"], match_type)
                self.assertEqual(duplicate["matched_record_id"], 3)
                self.assertEqual(duplicate["compared_against"], 8)
                self.assertEqual(duplicate["hamming_distance"], original["duplicate_detection"]["hamming_distance"])
                self.assertNotIn("matched_filename", duplicate)
                self.assertIn(basis, duplicate["match_basis"])
                self.assertIn(basis, duplicate["message"])
                self.assertNotIn("old-secret-name.jpg", duplicate["message"])
                self.assertNotIn("previously analyzed", duplicate["message"])
                risk = normalized["risk_assessment"]
                self.assertEqual(risk["risk_score"], 35)
                self.assertEqual(risk["risk_level"], "MEDIUM RISK")
                self.assertEqual(risk["dashboard"], original["risk_assessment"]["dashboard"])
                self.assertEqual(risk["contributing_factors"][1], "Other existing finding.")
                self.assertNotIn("previously analyzed", risk["contributing_factors"][0])
                self.assertIn(basis, risk["contributing_factors"][0])


if __name__ == "__main__":
    unittest.main()
