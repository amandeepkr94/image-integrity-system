"""Regression matrix for difficult image inputs and independent analyzers.

These tests intentionally use small images so they exercise colour modes,
orientation and codec paths without turning the regular test suite into a
performance benchmark. Large-file limits and full HTTP uploads are covered by
``test_image_robustness`` and ``e2e_upload_check`` respectively.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image, ImageFilter

from app.services import (
    ai_detection,
    ela,
    face_detection,
    gps,
    hashing,
    integrity,
    lifecycle,
    metadata,
    ocr,
    preprocessing,
    risk_engine,
    segmentation,
    source_search,
    spatial_techniques,
    steganography,
)
from app.services.imaging import load_rgb


def _encode(image: Image.Image, fmt: str, **save_args) -> bytes:
    output = io.BytesIO()
    image.save(output, fmt, **save_args)
    return output.getvalue()


def _photo_array(width: int = 240, height: int = 160) -> np.ndarray:
    """A deterministic image with gradients and edges for every pixel module."""
    y, x = np.mgrid[:height, :width]
    return np.stack(
        (
            (x * 255 // max(1, width - 1)),
            (y * 255 // max(1, height - 1)),
            ((x * 3 + y * 5) % 256),
        ),
        axis=2,
    ).astype(np.uint8)


def _completed_external_tools() -> dict:
    def engine(name: str) -> dict:
        return {
            "engine": name,
            "available": True,
            "applicable": True,
            "status": "completed",
            "outcome": "no_indicator",
            "suspicious": False,
            "review": False,
            "finding_count": 0,
            "findings": [],
            "message": f"{name} test scan completed.",
        }

    return {
        "enabled": True,
        "status": "completed",
        "coverage_complete": True,
        "suspicious": False,
        "review": False,
        "stegoveritas": engine("StegoVeritas"),
        "zsteg": engine("zsteg"),
        "binwalk": engine("Binwalk"),
        "message": "External test scans completed.",
    }


def _corpus() -> dict[str, tuple[bytes, str]]:
    base = Image.fromarray(_photo_array(), "RGB")
    rng = np.random.default_rng(20261022)

    rgba = base.convert("RGBA")
    rgba.putalpha(Image.fromarray(np.tile(np.arange(240, dtype=np.uint8), (160, 1))))

    palette = base.quantize(colors=32)
    palette.info["transparency"] = 0

    values16 = np.linspace(0, 65535, 240 * 160, dtype=np.uint16).reshape(160, 240)
    sixteen_bit = Image.fromarray(values16)

    animated = io.BytesIO()
    base.save(
        animated,
        "GIF",
        save_all=True,
        append_images=[Image.new("RGB", base.size, (220, 30, 40))],
        duration=80,
        loop=0,
    )

    oriented = Image.fromarray(_photo_array(96, 64), "RGB")
    exif = Image.Exif()
    exif[274] = 6  # stored landscape; intended display is portrait

    low_light = Image.fromarray((_photo_array() * 0.06).astype(np.uint8), "RGB")
    noisy = Image.fromarray(rng.integers(0, 256, (160, 240, 3), dtype=np.uint8), "RGB")
    blurred = base.filter(ImageFilter.GaussianBlur(radius=5))

    return {
        "rgb_jpeg": (_encode(base, "JPEG", quality=88), "JPEG"),
        "rgba_png": (_encode(rgba, "PNG"), "PNG"),
        "grayscale_png": (_encode(base.convert("L"), "PNG"), "PNG"),
        "grayscale_alpha_png": (_encode(rgba.convert("LA"), "PNG"), "PNG"),
        "palette_transparency_png": (_encode(palette, "PNG"), "PNG"),
        "cmyk_jpeg": (_encode(base.convert("CMYK"), "JPEG", quality=88), "JPEG"),
        "sixteen_bit_png": (_encode(sixteen_bit, "PNG"), "PNG"),
        "animated_gif": (animated.getvalue(), "GIF"),
        "exif_rotated_jpeg": (_encode(oriented, "JPEG", quality=88, exif=exif), "JPEG"),
        "low_light_jpeg": (_encode(low_light, "JPEG", quality=88), "JPEG"),
        "blurred_jpeg": (_encode(blurred, "JPEG", quality=88), "JPEG"),
        "noisy_jpeg": (_encode(noisy, "JPEG", quality=88), "JPEG"),
        "tiny_png": (_encode(Image.new("RGBA", (1, 1), (1, 2, 3, 4)), "PNG"), "PNG"),
        "very_wide_png": (_encode(Image.new("RGB", (1024, 8), (12, 30, 90)), "PNG"), "PNG"),
    }


class DifficultImageMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.output_patches = [
            mock.patch.object(ela, "ELA_DIR", cls.root / "ela"),
            mock.patch.object(face_detection, "FACES_DIR", cls.root / "faces"),
            mock.patch.object(ocr, "OCR_DIR", cls.root / "ocr"),
            mock.patch.object(segmentation, "SEGMENT_DIR", cls.root / "segments"),
            mock.patch.object(steganography, "STEGO_DIR", cls.root / "stego"),
            mock.patch.object(spatial_techniques, "ENHANCED_DIR", cls.root / "enhanced"),
        ]
        for patcher in cls.output_patches:
            path = patcher.start()
            Path(path).mkdir(parents=True, exist_ok=True)
        cls.external_tools_patch = mock.patch.object(
            steganography,
            "scan_external_tools",
            return_value=_completed_external_tools(),
        )
        cls.external_tools_patch.start()
        cls.corpus = _corpus()

    @classmethod
    def tearDownClass(cls):
        cls.external_tools_patch.stop()
        for patcher in reversed(cls.output_patches):
            patcher.stop()
        cls.temp.cleanup()

    def test_all_supported_colour_modes_and_difficult_conditions_decode(self):
        for name, (raw, expected_format) in self.corpus.items():
            with self.subTest(name=name):
                result = preprocessing.preprocess_upload(
                    raw, f"{name}.unknown", "application/octet-stream"
                )
                self.assertEqual(result.detected_format, expected_format)
                rgb, scale = load_rgb(raw, 320)
                self.assertEqual(rgb.mode, "RGB")
                self.assertGreaterEqual(rgb.width, 1)
                self.assertGreaterEqual(rgb.height, 1)
                self.assertGreater(scale, 0)

        rotated, _ = load_rgb(self.corpus["exif_rotated_jpeg"][0], 320)
        self.assertEqual(rotated.size, (64, 96))

    def test_corrupt_empty_truncated_and_non_raster_inputs_are_clear_4xx_errors(self):
        valid_jpeg = self.corpus["rgb_jpeg"][0]
        bad_inputs = {
            "empty": b"",
            "random": b"not an image\x00\x01",
            "svg": b"<svg xmlns='http://www.w3.org/2000/svg'><rect width='1' height='1'/></svg>",
            "truncated_jpeg": valid_jpeg[:-32],
        }
        for name, raw in bad_inputs.items():
            with self.subTest(name=name):
                with self.assertRaises(preprocessing.UploadValidationError) as raised:
                    preprocessing.preprocess_upload(raw, f"{name}.jpg", "image/jpeg")
                self.assertTrue(str(raised.exception).strip())

    def test_core_forensic_modules_return_structured_results_for_matrix(self):
        # Every entry reaches the modules that historically failed on unusual
        # modes, alpha, tiny dimensions, or noisy/low-light content.
        for name, (raw, fmt) in self.corpus.items():
            with self.subTest(name=name):
                pre = preprocessing.preprocess_upload(raw, f"{name}.img", "image/unknown")
                meta = metadata.extract_metadata(raw, f"{name}.img", fmt)
                self.assertIn("basic_information", meta)
                gps_result = gps.extract_gps(raw)
                self.assertIn("available", gps_result)
                self.assertIn("checks", integrity.analyze_metadata_integrity(meta))

                hashes = hashing.compute_hashes(raw, pre.sha256)
                self.assertEqual(hashes["sha256"], pre.sha256)
                self.assertEqual(len(hashes["md5"]), 32)
                self.assertTrue(hashes["phash_available"])

                ela_result = ela.run_ela(raw, fmt)
                self.assertIsInstance(ela_result.get("suspicious_score"), int)
                self.assertTrue(ela_result.get("heatmap_url"))

                stego_result = steganography.detect_steganography(
                    raw, fmt, pre.width, pre.height
                )
                self.assertIn(stego_result.get("analysis_status"), {"complete", "coverage_limited"})
                self.assertIsInstance(stego_result.get("checks"), list)

                face_result = face_detection.detect_faces_and_objects(raw)
                self.assertIsInstance(face_result.get("detections"), list)
                self.assertIsInstance(face_result.get("counts"), dict)

    def test_ocr_segmentation_and_all_enhancements_handle_hard_photos(self):
        names = ("rgba_png", "grayscale_png", "cmyk_jpeg", "sixteen_bit_png",
                 "exif_rotated_jpeg", "low_light_jpeg", "blurred_jpeg", "noisy_jpeg")
        available, detail = ocr._tesseract_available()
        self.assertTrue(available, detail)

        for case_id, name in enumerate(names, start=1000):
            raw, _ = self.corpus[name]
            with self.subTest(name=name, module="ocr"):
                result = ocr.detect_embedded_text(raw)
                self.assertTrue(result["available"], result.get("message"))
                self.assertIsInstance(result["regions"], list)

            with self.subTest(name=name, module="segmentation"):
                result = segmentation.split_subject_and_background(raw, case_id)
                self.assertIn("available", result)
                self.assertIn("regions", result)

            for technique in spatial_techniques.TECHNIQUES:
                with self.subTest(name=name, technique=technique):
                    result = spatial_techniques.apply_technique(
                        raw, case_id, technique, {}
                    )
                    self.assertTrue(result["available"], result.get("message"))
                    self.assertTrue(result["preview_url"])

    def test_external_modules_have_honest_success_and_failure_shapes(self):
        raw = self.corpus["rgba_png"][0]
        fitted = source_search.prepare_full_image(raw)
        self.assertTrue(fitted.startswith(b"\xff\xd8\xff"))
        self.assertLessEqual(len(fitted), 900 * 1024)

        with mock.patch.object(
            ai_detection,
            "_sightengine",
            return_value={
                "status": "ok", "probability_percent": 62.5,
                "face_manipulation_percent": 4.0,
                "likely_generator": "synthetic test", "message": None,
            },
        ) as provider, mock.patch.object(ai_detection, "ENABLE_EXTERNAL_IMAGE_UPLOADS", True), mock.patch.object(ai_detection, "SIGHTENGINE_API_USER", "test"), mock.patch.object(ai_detection, "SIGHTENGINE_API_SECRET", "test"):
            ai_result = ai_detection.analyze_ai_likelihood(raw)
        self.assertTrue(ai_result["available"])
        self.assertEqual(ai_result["probability_percent"], 62.5)
        provider_bytes = provider.call_args.args[0]
        self.assertTrue(provider_bytes.startswith(b"\xff\xd8\xff"))

        regions = [{
            "region": "full", "label": "Full image", "bytes": fitted,
            "image_url": "/static/uploads/test.jpg",
        }]
        with (
            mock.patch.object(source_search, "SOURCE_SEARCH_ENABLED", True),
            mock.patch.object(source_search, "ENABLE_EXTERNAL_IMAGE_UPLOADS", True),
            mock.patch.object(source_search, "configured_providers", return_value=["serpapi"]),
            mock.patch.object(
                source_search,
                "_run_provider",
                return_value=source_search._ok("serpapi", "SerpAPI", []),
            ) as runner,
        ):
            search = source_search.search_all_regions(regions)
        runner.assert_called_once_with("serpapi", regions[0])
        self.assertTrue(search["configured"])
        self.assertEqual(search["status"], "complete")
        self.assertEqual(search["total_matches"], 0)
        self.assertEqual(search["regions"][0]["providers"][0]["status"], "ok")

    def test_provider_transport_retries_transient_dns_failure(self):
        response = mock.Mock(status_code=200)
        with (
            mock.patch.object(
                source_search.requests,
                "request",
                side_effect=[source_search.requests.ConnectionError("temporary DNS failure"), response],
            ) as request,
            mock.patch.object(source_search.time, "sleep") as sleep,
        ):
            actual = source_search._request_with_retry(
                "GET", "https://serpapi.com/search", timeout=2
            )

        self.assertIs(actual, response)
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()

    def test_provider_transport_stops_after_bounded_retries(self):
        with (
            mock.patch.object(
                source_search.requests,
                "request",
                side_effect=source_search.requests.ConnectionError("DNS unavailable"),
            ) as request,
            mock.patch.object(source_search.time, "sleep") as sleep,
        ):
            with self.assertRaises(source_search.requests.ConnectionError):
                source_search._request_with_retry(
                    "POST", "https://serpapi.com/image", timeout=2
                )

        self.assertEqual(request.call_count, source_search._NETWORK_ATTEMPTS)
        self.assertEqual(sleep.call_count, source_search._NETWORK_ATTEMPTS - 1)

    def test_serpapi_search_does_not_report_http_failure_as_zero_matches(self):
        response = mock.Mock(status_code=500, ok=False, text="upstream failure")
        response.json.return_value = {}
        with (
            mock.patch.object(source_search, "SERPAPI_KEY", "test-key"),
            mock.patch.object(source_search, "public_image_url", return_value="https://example.com/a.jpg"),
            mock.patch.object(source_search, "_request_with_retry", return_value=response),
        ):
            result = source_search._serpapi(
                b"jpeg", {"region": "full", "image_url": "/static/a.jpg"}
            )

        self.assertEqual(result["status"], "error")
        self.assertIn("HTTP 500", result["message"])

    def test_metadata_absence_similarity_and_generic_overlays_are_context_only(self):
        result = risk_engine.compute_risk(
            metadata={"has_exif": False, "camera_device": {}, "date_time": {}},
            gps={"available": False},
            integrity={
                "available": True,
                "has_warnings": True,
                "warnings": ["No EXIF metadata found."],
                "checks": [{"check": "Metadata presence", "status": "warning"}],
            },
            ela={"applicable": True, "counts_toward_risk": True, "suspicious_score": 0},
            hashing_duplicates={"match_found": True, "match_type": "near-duplicate"},
            steganography={"available": True, "suspicious": False},
            ai_detection={"probability_percent": None, "face_manipulation_percent": None},
            ocr={"available": True, "counts": {"Stamp": 2, "Watermark": 1}},
        )
        self.assertEqual(result["risk_score"], 0)
        self.assertEqual(result["risk_level"], "LOW RISK")
        self.assertEqual(result["scoring_breakdown"], [])
        self.assertEqual(result["dashboard"]["metadata"], "Not present")
        self.assertEqual(result["dashboard"]["duplicate_detection"], "Possible match found")
        self.assertEqual(result["dashboard"]["embedded_text"], "3 overlay region(s)")

    def test_exif_gps_requires_valid_hemisphere_references(self):
        from PIL.TiffImagePlugin import IFDRational

        exif = Image.Exif()
        coordinates = {
            1: "S", 2: tuple(IFDRational(value) for value in (33, 30, 0)),
            3: "W", 4: tuple(IFDRational(value) for value in (70, 15, 0)),
        }
        pixels = Image.new("RGB", (24, 24))
        exif[0x8825] = coordinates
        with mock.patch.object(gps, "ENABLE_REVERSE_GEOCODING", False):
            valid = gps.extract_gps(_encode(pixels, "JPEG", exif=exif))
            coordinates.pop(1)
            exif[0x8825] = coordinates
            missing_ref = gps.extract_gps(_encode(pixels, "JPEG", exif=exif))
        self.assertEqual((valid["latitude"], valid["longitude"]), (-33.5, -70.25))
        self.assertEqual(missing_ref["status"], "limited")
        self.assertIsNone(missing_ref["latitude"])

    def test_failed_search_is_unavailable_and_partial_success_is_limited(self):
        region = {"region": "full", "label": "Full image", "bytes": b"fixture"}
        failure = source_search._error("serpapi", "synthetic request failure")
        tineye_hit = source_search._ok("tineye", "TinEye", [])
        with (
            mock.patch.object(source_search, "SOURCE_SEARCH_ENABLED", True),
            mock.patch.object(source_search, "ENABLE_EXTERNAL_IMAGE_UPLOADS", True),
            mock.patch.object(source_search, "configured_providers", return_value=["serpapi", "tineye"]),
            mock.patch.object(
                source_search, "_run_provider", side_effect=lambda provider, _: {
                    "serpapi": failure, "tineye": tineye_hit,
                }[provider],
            ),
        ):
            partial = source_search.search_all_regions([region])
            empty = source_search.search_all_regions([])
        self.assertTrue(partial["available"])
        self.assertEqual(partial["status"], "limited")
        self.assertEqual(partial["regions"][0]["status"], "limited")
        self.assertFalse(empty["available"])
        self.assertEqual(empty["status"], "unavailable")

        with (
            mock.patch.object(source_search, "SOURCE_SEARCH_ENABLED", True),
            mock.patch.object(source_search, "ENABLE_EXTERNAL_IMAGE_UPLOADS", True),
            mock.patch.object(source_search, "configured_providers", return_value=["serpapi"]),
            mock.patch.object(source_search, "_run_provider", return_value=failure),
        ):
            unavailable = source_search.search_all_regions([region])
        self.assertFalse(unavailable["available"])
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertEqual(unavailable["regions"][0]["status"], "unavailable")

    def test_provider_heads_contribute_once_and_failed_results_are_neutral(self):
        result = risk_engine.compute_risk(
            metadata={}, gps={},
            ela={"available": False, "applicable": True, "suspicious_score": 100},
            hashing_duplicates={"available": False},
            steganography={"available": False, "suspicious": True},
            ai_detection={"available": True, "probability_percent": 90, "face_manipulation_percent": 95},
        )
        self.assertEqual(result["risk_score"], 25)
        self.assertEqual(len(result["scoring_breakdown"]), 1)
        self.assertEqual(result["scoring_breakdown"][0]["points"], 25)
        self.assertEqual(result["dashboard"]["ela"], "Not available")
        self.assertEqual(result["dashboard"]["duplicate_detection"], "Not available")
        self.assertEqual(result["dashboard"]["steganography"], "Not available")

    def test_case_cleanup_rejects_paths_outside_generated_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "static"
            (storage / "uploads").mkdir(parents=True)
            (storage / "ela").mkdir()
            (storage / "enhanced").mkdir()
            outside = root / "keep.txt"
            outside.write_bytes(b"keep")
            artifact = storage / "ela" / "heatmap.png"
            artifact.write_bytes(b"artifact")
            record = SimpleNamespace(
                id=7, stored_filename="../../keep.txt",
                report_json=json.dumps({
                    "file": {"preview_url": "/static/uploads/../../keep.txt"},
                    "ela": {"heatmap_url": "/static/ela/heatmap.png"},
                    "enhancement": {"preview_url": "/static/uploads/%2e%2e/%2e%2e/keep.txt"},
                }),
            )
            with mock.patch.object(lifecycle, "STATIC_DIR", storage):
                removed = lifecycle.delete_case_artifacts(record)
            self.assertTrue(outside.exists())
            self.assertFalse(artifact.exists())
            self.assertEqual(removed, ["/static/ela/heatmap.png"])

    def test_orphan_reaper_preserves_database_references_and_inflight_files(self):
        class Query:
            def __init__(self, rows):
                self.rows = rows

            def all(self):
                return self.rows

        class Database:
            def __init__(self, records, caches):
                self.records = records
                self.caches = caches

            def query(self, model):
                if model is lifecycle.ImageRecord:
                    return Query(self.records)
                if model is lifecycle.DeviceSpecCache:
                    return Query(self.caches)
                raise AssertionError(f"Unexpected model: {model}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in lifecycle._GENERATED_DIRS:
                (root / directory).mkdir(parents=True)
                (root / directory / ".gitkeep").touch()

            old = time.time() - 120

            def artifact(relative: str, *, fresh: bool = False):
                path = root / relative
                path.write_bytes(b"artifact")
                if not fresh:
                    os.utime(path, (old, old))
                return path

            artifact("uploads/keep.jpg")
            artifact("uploads/orphan.jpg")
            artifact("ela/keep.png")
            artifact("ela/orphan.png")
            artifact("ela/fresh.png", fresh=True)
            artifact("segments/keep.png")
            artifact("enhanced/tech_7_gamma.jpg")
            artifact("enhanced/tech_9_gamma.jpg")
            artifact("devices/keep.jpg")
            artifact("devices/orphan.jpg")

            record = SimpleNamespace(
                id=7,
                stored_filename="keep.jpg",
                report_json=json.dumps({
                    "ela": {"heatmap_url": "/static/ela/keep.png"},
                    "split": {"url": "/static/segments/keep.png"},
                }),
            )
            cached = SimpleNamespace(
                local_image_path="/static/devices/keep.jpg",
                specs_json=None,
                gallery_json=None,
                spec_groups_json=None,
            )

            with (
                mock.patch.object(lifecycle, "STATIC_DIR", root),
                mock.patch.object(lifecycle, "_ORPHAN_GRACE_SECONDS", 60),
            ):
                found = {
                    path.relative_to(root).as_posix()
                    for path in lifecycle.orphaned_artifact_files(Database([record], [cached]))
                }

        self.assertEqual(found, {
            "devices/orphan.jpg",
            "ela/orphan.png",
            "enhanced/tech_9_gamma.jpg",
            "uploads/orphan.jpg",
        })


if __name__ == "__main__":
    unittest.main()
