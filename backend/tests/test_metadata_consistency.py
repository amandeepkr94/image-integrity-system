import unittest

from app.services.consistency import analyze_metadata_consistency
from app.services.integrity import analyze_metadata_integrity
from app.services.risk_engine import _metadata_consistency_label


class MetadataConsistencyCoverageTests(unittest.TestCase):
    def test_exif_presence_without_comparable_fields_is_not_a_green_result(self):
        result = analyze_metadata_consistency({
            "available": True, "has_exif": True,
            "camera_device": {"manufacturer": "Example"},
        })
        lens = next(check for check in result["checks"] if check["check"] == "Camera / lens pairing")
        self.assertEqual(lens["status"], "not_available")
        self.assertEqual(_metadata_consistency_label(result), "Insufficient data")

    def test_consistent_available_dates_can_be_assessed(self):
        result = analyze_metadata_consistency({
            "available": True, "has_exif": True,
            "date_time": {"original_capture_date": "2026:01:01 12:00:00", "modification_date": "2026:01:01 12:00:00"},
        })
        self.assertEqual(_metadata_consistency_label(result), "No major inconsistency")

    def test_integrity_notes_are_not_merged_into_consistency(self):
        for metadata in ({"has_exif": True, "software_tag": "Adobe Photoshop"}, {"has_exif": False}):
            with self.subTest(metadata=metadata):
                consistency = analyze_metadata_consistency(metadata)
                integrity = analyze_metadata_integrity(metadata)
                self.assertEqual(_metadata_consistency_label(consistency), "Insufficient data")
                self.assertFalse(consistency["warnings"])
                self.assertTrue(integrity["observations"])

    def test_failed_analyzer_is_not_reported_as_clean(self):
        self.assertEqual(_metadata_consistency_label({"available": False, "checks": []}), "Analysis unavailable")


if __name__ == "__main__":
    unittest.main()
