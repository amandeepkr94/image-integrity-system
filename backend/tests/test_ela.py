import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

from app.services import ela


def _encode(image, format="JPEG", **options):
    with io.BytesIO() as output:
        image.save(output, format, **options)
        return output.getvalue()


class ElaTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(directory)
        self.enterContext(mock.patch.object(ela, "ELA_DIR", self.output))
        self.enterContext(mock.patch.object(ela, "ELA_JPEG_QUALITY", 90))
        rng = np.random.default_rng(86102)
        self.image = Image.fromarray(rng.integers(0, 256, (487, 511, 3), dtype=np.uint8))

    def _heatmap(self, result):
        with Image.open(self.output / Path(result["heatmap_url"]).name) as preview:
            return preview.copy()

    def test_flat_and_textured_areas_do_not_supply_editing_evidence(self):
        graphic = Image.new("RGB", (487, 487), (130, 130, 130))
        graphic.paste(self.image.crop((0, 0, 110, 110)), (377, 377))
        for source in (self.image, graphic):
            with self.subTest(size=source.size):
                result = ela.run_ela(_encode(source, quality=98, subsampling=0), "JPEG")
                self.assertEqual(result["coverage"], "native_jpeg")
                self.assertTrue(result["counts_toward_risk"])
                self.assertGreater(result["std_error"], 0)
                self.assertEqual(result["suspicious_score"], 0)
                self.assertEqual(result["suspicious_regions"], [])

    def test_exif_rotation_changes_display_coordinates_without_changing_residual(self):
        exif = Image.Exif()
        exif[274] = 6
        settings = {"quality": 90, "subsampling": 1}
        stored = ela.run_ela(_encode(self.image, **settings), "JPEG")
        rotated = ela.run_ela(_encode(self.image, **settings, exif=exif), "JPEG")
        for key in ("mean_error", "std_error", "suspicious_score", "display_gain"):
            self.assertEqual(stored[key], rotated[key], key)
        self.assertEqual((rotated["working_width"], rotated["working_height"]), self.image.size[::-1])
        np.testing.assert_array_equal(
            self._heatmap(rotated),
            self._heatmap(stored).transpose(Image.Transpose.ROTATE_270),
        )

    def test_local_compression_history_can_still_produce_a_review_region(self):
        rng = np.random.default_rng(931)
        source = Image.fromarray(rng.integers(0, 256, (512, 512, 3), dtype=np.uint8))
        with Image.open(io.BytesIO(_encode(source, quality=90, subsampling=0))) as decoded:
            control = decoded.copy()
        patch = (128, 128, 256, 256)
        composite = control.copy()
        composite.paste(source.crop(patch), patch[:2])
        settings = {"quality": 98, "subsampling": 0}

        baseline = ela.run_ela(_encode(control, **settings), "JPEG")
        altered = ela.run_ela(_encode(composite, **settings), "JPEG")

        self.assertEqual(baseline["suspicious_score"], 0)
        self.assertGreaterEqual(altered["suspicious_score"], 35)
        self.assertEqual(len(altered["suspicious_regions"]), 1)
        region = altered["suspicious_regions"][0]
        self.assertLessEqual(region["x"], 0.375)
        self.assertGreaterEqual(region["x"] + region["width"], 0.375)
        self.assertLessEqual(region["y"], 0.375)
        self.assertGreaterEqual(region["y"] + region["height"], 0.375)

    def test_informational_inputs_keep_previews_without_risk_points(self):
        cases = (
            (self.image, "PNG", 1024, "png_pixel_residual"),
            (self.image, "JPEG", 256, "reduced_jpeg"),
            (Image.new("RGB", (1, 320)), "JPEG", 256, "reduced_jpeg"),
            (Image.new("RGB", (32, 32)), "JPEG", 256, "limited_jpeg"),
            (Image.new("CMYK", (128, 128)), "JPEG", 256, "limited_jpeg"),
        )
        for source, format, max_edge, coverage in cases:
            with self.subTest(size=source.size, format=format, mode=source.mode):
                with mock.patch.dict(ela.ANALYSIS_MAX_EDGE, {"ela": max_edge}):
                    result = ela.run_ela(_encode(source, format), format)
                self.assertEqual(result["coverage"], coverage)
                self.assertFalse(result["counts_toward_risk"])
                self.assertEqual(result["suspicious_score"], 0)
                self.assertTrue(result["message"])
                self.assertGreater(self._heatmap(result).width, 0)
                if coverage == "reduced_jpeg":
                    self.assertLess(result["analysis_scale"], 1)

    def test_outlier_grid_covers_border_and_keeps_disjoint_regions_separate(self):
        height, width = 101, 107
        y, x = np.indices((height, width))
        checker = (((x + y) % 2) * 96).astype(np.uint8)
        source = Image.fromarray(checker).convert("RGB")
        residual = np.full((height, width), 2, dtype=np.uint8)
        residual[:7, :7] = 60
        residual[-5:, -7:] = 100

        note, ratio, regions = ela._locate_region(residual, source)

        self.assertIn("2 separate areas", note)
        self.assertGreater(ratio, 3.5)
        self.assertEqual(len(regions), 2)
        self.assertEqual((regions[0]["x"], regions[0]["y"]), (0.0, 0.0))
        self.assertAlmostEqual(regions[1]["x"] + regions[1]["width"], 1.0, places=5)
        self.assertAlmostEqual(regions[1]["y"] + regions[1]["height"], 1.0, places=5)

    def test_histogram_percentile_matches_linear_interpolation(self):
        residual = np.zeros((1, 200), dtype=np.uint8)
        residual[0, -2:] = [100, 200]
        self.assertAlmostEqual(ela._magnitude_percentile(residual), np.percentile(residual, 99.5))

    def test_region_transforms_match_pillow_for_all_exif_operations(self):
        original = Image.new("L", (107, 101))
        box = (2, 15, 30, 55)
        original.paste(255, box)
        for operation in Image.Transpose:
            with self.subTest(operation=operation):
                displayed = original.transpose(operation)
                x0, y0, x1, y1 = displayed.getbbox()
                region = ela._display_region(*box, *original.size, operation)
                self.assertAlmostEqual(region["x"], x0 / displayed.width, places=6)
                self.assertAlmostEqual(region["y"], y0 / displayed.height, places=6)
                self.assertAlmostEqual(region["width"], (x1 - x0) / displayed.width, places=6)
                self.assertAlmostEqual(region["height"], (y1 - y0) / displayed.height, places=6)


if __name__ == "__main__":
    unittest.main()
