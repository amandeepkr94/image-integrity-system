"""Real-pixel checks for bounded editing indicators, not accuracy claims.

The positives have known synthetic copy-move/noise alterations. Their paired
controls prevent a detector that simply flags every upload from passing.
"""
from __future__ import annotations

import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from app.services import manipulation, risk_engine


def _encode(image: Image.Image, fmt="PNG") -> bytes:
    out = io.BytesIO()
    image.save(out, fmt, **({"quality": 94} if fmt == "JPEG" else {}))
    return out.getvalue()


def _textured_control() -> Image.Image:
    rng = np.random.default_rng(947003)
    array = rng.integers(0, 256, (512, 512, 3), dtype=np.uint8)
    image = Image.fromarray(array).filter(ImageFilter.GaussianBlur(1.0))
    draw = ImageDraw.Draw(image)
    for _ in range(130):
        x, y = rng.integers(10, 485, 2)
        radius = int(rng.integers(3, 13))
        colour = tuple(int(c) for c in rng.integers(30, 230, 3))
        draw.ellipse((int(x), int(y), int(x) + radius, int(y) + radius), fill=colour)
    return image


def _noise_control(*, heterogeneous=False) -> Image.Image:
    rng = np.random.default_rng(947004)
    y, x = np.mgrid[:512, :512]
    plane = 100.0 + x * 0.035 + y * 0.02
    noise = rng.normal(0, 2.0, plane.shape)
    if heterogeneous:
        noise[256:384, 256:384] = rng.normal(0, 10.0, (128, 128))
    gray = np.clip(plane + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(np.repeat(gray[:, :, None], 3, axis=2))


class ManipulationPixelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.output = Path(self.temp.name)
        patcher = mock.patch.object(manipulation, "ELA_DIR", self.output)
        patcher.start()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patcher.stop)

    def analyze(self, image, fmt="PNG"):
        result = manipulation.analyze_manipulation(_encode(image, fmt), fmt)
        self.assertIsInstance(result, dict)
        self.assertIn(result["status"], {"review", "no_indicator", "limited", "unavailable"})
        self.assertIsInstance(result["indicators"], list)
        self.assertTrue(result.get("disclaimer"))
        # Neither score nor label may invent a calibrated accuracy percentage.
        self.assertNotIn("accuracy_percent", result)
        for check in result["checks"].values():
            self.assertIn(check["status"], {"review", "no_indicator", "limited", "unavailable"})
            self.assertTrue(check.get("message"))
            for region in check.get("regions") or []:
                self.assert_normalized_region(region)
        return result

    def assert_normalized_region(self, region):
        self.assertGreaterEqual(region["x"], 0)
        self.assertGreaterEqual(region["y"], 0)
        self.assertGreater(region["width"], 0)
        self.assertGreater(region["height"], 0)
        self.assertLessEqual(region["x"] + region["width"], 1.0001)
        self.assertLessEqual(region["y"] + region["height"], 1.0001)

    def test_copy_move_is_detected_but_unmodified_texture_is_not(self):
        original = _textured_control()
        control = self.analyze(original)
        self.assertNotEqual(control["checks"]["clone_detection"]["status"], "review")
        altered = original.copy()
        altered.paste(original.crop((60, 70, 210, 220)), (300, 280))
        result = self.analyze(altered)
        self.assertEqual(result["status"], "review")
        clone = result["checks"]["clone_detection"]
        self.assertEqual(clone["status"], "review")
        self.assertGreaterEqual(len(clone.get("regions") or []), 2)
        self.assertTrue(result["indicators"])
        preview = self.output / Path(result["preview_url"]).name
        self.assertTrue(preview.is_file())
        with Image.open(preview) as image:
            image.verify()

    def test_noise_mismatch_is_detected_but_uniform_noise_is_not(self):
        control = self.analyze(_noise_control())
        self.assertNotEqual(control["checks"]["noise_analysis"]["status"], "review")
        altered = self.analyze(_noise_control(heterogeneous=True))
        self.assertEqual(altered["checks"]["noise_analysis"]["status"], "review")
        self.assertEqual(altered["status"], "review")
        self.assertTrue(altered["checks"]["noise_analysis"].get("regions"))

    def test_low_contrast_rotated_copy_and_small_corner_noise_patch(self):
        gray = np.asarray(_textured_control().convert("L")).astype(float)
        original = Image.fromarray((120 + 0.2 * (gray - 128)).astype("uint8"))
        self.assertNotEqual(self.analyze(original)["checks"]["clone_detection"]["status"], "review")
        edited = original.copy()
        edited.paste(original.crop((70, 60, 220, 210)).transpose(Image.Transpose.ROTATE_270), (300, 260))
        clone = self.analyze(edited)["checks"]["clone_detection"]
        self.assertEqual(clone["status"], "review")
        self.assertGreaterEqual(len(clone["regions"]), 2)

        image = np.asarray(_noise_control().convert("L")).copy()
        corner = image[-38:, -38:].astype(float)
        image[-38:, -38:] = np.clip(corner + np.random.default_rng(44).normal(0, 7, corner.shape), 0, 255)
        check = self.analyze(Image.fromarray(image))["checks"]["noise_analysis"]
        self.assertEqual(check["status"], "review")
        self.assertTrue(any(r["x"] + r["width"] == 1 and r["y"] + r["height"] == 1 for r in check["regions"]))

    def test_limited_spatial_evidence_can_be_augmented_by_jpeg_finding(self):
        report = self.analyze(Image.new("RGB", (512, 512)))
        manipulation.include_jpeg_check(report, {"counts_toward_risk": True,
            "suspicious_region_note": "Localized JPEG residual.", "suspicious_regions": []}, "complete")
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["coverage"], {"completed": 1, "total": 3, "limited": 2, "unavailable": 0})
        self.assertEqual(report["indicators"], ["Localized JPEG residual."])

    def test_tiny_and_flat_images_do_not_claim_clean_or_edited(self):
        for size in ((24, 24), (512, 512)):
            with self.subTest(size=size):
                result = self.analyze(Image.new("RGB", size, (128, 128, 128)))
                self.assertIn(result["status"], {"limited", "unavailable"})
                self.assertFalse(result["indicators"])
                self.assertFalse(result.get("preview_url"))

    def test_noise_requires_enough_brightness_matched_comparisons(self):
        rng = np.random.default_rng(947005)
        y, x = np.mgrid[:96, :96]
        gray = np.clip(25 + 1.8 * x + 0.3 * y + rng.normal(0, 2, (96, 96)), 0, 255).astype(np.uint8)
        result = self.analyze(Image.fromarray(np.repeat(gray[:, :, None], 3, axis=2)))
        self.assertEqual(result["checks"]["noise_analysis"]["status"], "limited")

    def test_high_contrast_graphic_does_not_become_a_noise_forgery(self):
        image = Image.new("RGB", (512, 512), "white")
        draw = ImageDraw.Draw(image)
        for row, length in enumerate((130, 215, 173, 340, 287, 199, 359)):
            draw.rectangle((30, 30 + row * 55, length, 45 + row * 55), fill="black")
        result = self.analyze(image)
        self.assertNotEqual(result["checks"]["noise_analysis"]["status"], "review")

    def test_large_input_reports_reduction_and_bounded_regions(self):
        # The decoder may use JPEG's draft reduction; either path must disclose
        # that the detectors did not inspect the native-resolution raster.
        image = _textured_control().resize((2560, 2560))
        result = self.analyze(image, "JPEG")
        self.assertGreater(result["analysis_scale"], 0)
        self.assertLess(result["analysis_scale"], 1)
        if result.get("preview_url"):
            with Image.open(self.output / Path(result["preview_url"]).name) as preview:
                self.assertLessEqual(max(preview.size), 1280)

    def test_bad_image_is_isolated_by_upload_module_boundary(self):
        from app.routers.analyze import _run_module

        fallback = lambda note: {
            "available": False, "status": "unavailable", "message": note,
            "checks": {}, "indicators": [], "preview_url": None,
        }
        result, _ = asyncio.run(_run_module(
            "Editing indicators", manipulation.analyze_manipulation,
            (b"not an image", "PNG"), fallback,
        ))
        self.assertFalse(result["available"])
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["indicators"])
        self.assertFalse(result.get("preview_url"))


class ManipulationRiskContractTests(unittest.TestCase):
    def assess(self, manipulation_result=None):
        return risk_engine.compute_risk(
            metadata={"has_exif": True}, gps={"available": False},
            integrity={"available": True, "has_warnings": False},
            ela={"applicable": True, "counts_toward_risk": True, "suspicious_score": 0},
            hashing_duplicates={"match_found": False},
            steganography={"available": True, "suspicious": False},
            ai_detection={"probability_percent": None, "face_manipulation_percent": None},
            manipulation=manipulation_result,
        )

    def test_editing_review_is_visible_without_invented_risk_points(self):
        baseline = self.assess()
        result = self.assess({"available": True, "status": "review", "indicators": ["Copy-move signal"]})
        self.assertEqual(result["dashboard"]["manipulation"], "Review recommended")
        self.assertEqual(result["risk_score"], baseline["risk_score"])

    def test_missing_limited_and_failed_coverage_are_neutral(self):
        for value in (None, {"available": False, "status": "unavailable"}, {"available": True, "status": "limited"}, {"available": False, "status": "review"}):
            with self.subTest(value=value):
                label = self.assess(value)["dashboard"]["manipulation"].lower()
                self.assertTrue(any(term in label for term in ("unavailable", "not available", "not analyzed", "limited", "insufficient")), label)
                self.assertNotIn("no obvious", label)

    def test_steganography_update_keeps_existing_editing_review(self):
        # A later recovery run recomputes the saved risk dashboard. It must
        # carry the independent editing result through that update.
        from app.routers.history import _save_stego_update

        report = {
            "metadata": {"has_exif": True},
            "metadata_integrity": {"available": True, "has_warnings": False},
            "manipulation": {"available": True, "status": "review", "indicators": ["Copy-move signal"]},
            "steganography": {"available": True, "suspicious": False},
        }
        record = SimpleNamespace(report_json=None, risk_level=None, risk_score=None)
        database = mock.Mock()
        _save_stego_update(database, record, report)
        stored = json.loads(record.report_json)
        self.assertEqual(stored["manipulation"], report["manipulation"])
        self.assertEqual(stored["risk_assessment"]["dashboard"]["manipulation"], "Review recommended")
        self.assertEqual(stored["risk_assessment"]["risk_score"], 0)
        database.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
