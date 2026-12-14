import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reportlab import rl_config

from app.services import pdf_report


class PdfReportTests(unittest.TestCase):
    def render(self, report):
        with (
            patch.object(rl_config, "pageCompression", 0),
            patch("app.services.spatial_techniques.rendered_previews", return_value=[]),
        ):
            return pdf_report.generate_report_pdf(report, 1, case_number="CASE-1")

    def test_partial_checks_and_intake_steps_have_honest_labels(self):
        result = self.render({
            "preprocessing": {"pipeline_steps": [{"step": "MIME Detection", "status": "ok"}]},
            "analysis_health": {"modules": [
                {"module": "Metadata", "status": "complete"},
                {"module": "Face detection", "status": "unavailable", "message": "Detector timed out."},
                {"module": "Subject/background split", "status": "not_applicable"},
            ]},
            "face_object_detection": {"available": False, "counts": {}, "message": "Face detector timed out."},
            "ela": {"applicable": True, "suspicious_score": None},
            "ai_deepfake": {"available": False, "message": "Provider timed out."},
            "source_search": {"configured": True, "regions": [{
                "label": "Full image", "providers": [{"name": "Example", "status": "error"}],
            }]},
        })

        self.assertTrue(result.startswith(b"%PDF-"))
        for phrase in (
            b"Analysis Coverage", b"1 of 3 tracked checks completed.", b"1 did not apply.",
            b"Face detector timed out.", b"Provider timed out.", b"MIME Detection", b"Page 1",
            b"No completed search was recorded for this surface.",
        ):
            self.assertIn(phrase, result)
        for misleading in (b"MEDIUM RISK", b"No faces detected", b"None / 100", b"No public match returned"):
            self.assertNotIn(misleading, result)

    def test_score_provenance_and_long_recovered_payload_can_be_exported(self):
        url = "https://example.com/source?record=" + "abcdef" * 40 + "&from=report"
        result = self.render({
            "risk_assessment": {
                "risk_score": 20,
                "risk_level": "LOW RISK",
                "score_method": "Weighted review indicators",
                "score_limit": 100,
                "score_thresholds": {"medium": 25, "high": 55},
                "scoring_breakdown": [{"label": "Confirmed data recovery", "points": 20}],
                "dashboard": {"steganography": "Review recommended"},
            },
            "ai_deepfake": {"probability_percent": 0, "face_manipulation_percent": 95},
            "steganography": {
                "payload_recovery": {"recovered": True, "text": "<tag> & text preview\n" * 365 + "PAYLOAD END"},
                "deep_scan": {"status": "partial", "summary": "Limited follow-up coverage."},
            },
            "evidence_sources": [{"url": url, "title": "Examiner's source & evidence"}],
        })

        for phrase in (
            b"20 / 100", b"+20 points", b"Medium at 25 points", b"Confirmed data recovery",
            b"AI-generation model score", b"Face-manipulation model score", b"95%",
            b"Unspecified in saved report", b"Limited follow-up coverage.", b"PAYLOAD END", url.encode(),
        ):
            self.assertIn(phrase, result)

    def test_static_path_accepts_cache_busted_artifact_references(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            storage = root / "static"
            artifact = storage / "enhanced" / "preview.png"
            artifact.parent.mkdir(parents=True)
            artifact.touch()
            other = root / "other.png"
            other.touch()

            with patch.object(pdf_report, "STATIC_DIR", storage):
                self.assertEqual(pdf_report._static_path("/static/enhanced/preview.png?v=1"), artifact)
                self.assertIsNone(pdf_report._static_path(str(other)))
                self.assertIsNone(pdf_report._static_path("/static/enhanced/"))


if __name__ == "__main__":
    unittest.main()
