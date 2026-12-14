import io
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from app.services import external_stego_tools, metadata, preprocessing, steganography
from app.services.serialization import sanitize_for_storage


def encoded_image(fmt: str, mode: str = "RGB", size=(96, 72)) -> bytes:
    if mode == "RGBA":
        image = Image.new(mode, size, (20, 80, 160, 180))
    elif mode == "I;16":
        data = np.arange(size[0] * size[1], dtype=np.uint16).reshape(size[1], size[0])
        image = Image.fromarray(data, mode)
    else:
        image = Image.new(mode, size, (20, 80, 160))
    out = io.BytesIO()
    save_args = {"quality": 88} if fmt in {"JPEG", "WEBP", "HEIF", "AVIF"} else {}
    image.save(out, format=fmt, **save_args)
    return out.getvalue()


def completed_external_tools() -> dict:
    """Stable external-engine result for tests of the in-process detectors."""
    def engine(name: str, mode: str) -> dict:
        return {
            "engine": name,
            "available": True,
            "applicable": True,
            "status": "completed",
            "outcome": "no_indicator",
            "suspicious": False,
            "review": False,
            "version": "test",
            "mode": mode,
            "duration_ms": 1,
            "finding_count": 0,
            "findings": [],
            "message": f"{name} test scan completed.",
            "limitation": None,
        }

    return {
        "enabled": True,
        "status": "completed",
        "coverage_complete": True,
        "suspicious": False,
        "review": False,
        "stegoveritas": engine("StegoVeritas", "bounded test probe"),
        "zsteg": engine("zsteg", "all PNG/BMP layouts"),
        "binwalk": engine("Binwalk", "signature scan only"),
        "message": "External test scans completed.",
    }


class PreprocessingTests(unittest.TestCase):
    def test_oversize_input_is_rejected_before_decode(self):
        previous = preprocessing.MAX_UPLOAD_SIZE_BYTES
        preprocessing.MAX_UPLOAD_SIZE_BYTES = 10
        try:
            with self.assertRaisesRegex(preprocessing.UploadValidationError, "maximum allowed size"):
                preprocessing.preprocess_upload(b"x" * 11, "large.jpg", "image/jpeg")
        finally:
            preprocessing.MAX_UPLOAD_SIZE_BYTES = previous

    def test_common_raster_formats_and_wrong_suffix_are_accepted(self):
        cases = [
            ("JPEG", "RGB"), ("PNG", "RGBA"), ("TIFF", "RGB"),
            ("WEBP", "RGB"), ("BMP", "RGB"), ("GIF", "P"),
        ]
        for fmt, mode in cases:
            with self.subTest(fmt=fmt):
                if mode == "P":
                    image = Image.new("P", (96, 72), 3)
                    out = io.BytesIO()
                    image.save(out, format=fmt)
                    raw = out.getvalue()
                else:
                    raw = encoded_image(fmt, mode)
                result = preprocessing.preprocess_upload(
                    raw, f"phone-export-{fmt.lower()}.wrong", "application/octet-stream"
                )
                self.assertEqual(result.detected_format, fmt)
                self.assertGreater(result.width, 0)

    def test_heif_decoder_when_wheel_supports_encoding(self):
        try:
            from pillow_heif import from_pillow

            heif = from_pillow(Image.new("RGB", (96, 72), (20, 80, 160)))
            out = io.BytesIO()
            heif.save(out, quality=88)
            raw = out.getvalue()
        except (ImportError, KeyError, OSError) as exc:
            self.skipTest(f"HEIF encoder unavailable: {exc}")
        result = preprocessing.preprocess_upload(raw, "phone.heic", "image/heic")
        self.assertEqual(result.detected_format, "HEIF")

    def test_nul_padded_exif_is_cleaned_before_storage(self):
        image = Image.new("RGB", (64, 48), "navy")
        exif = Image.Exif()
        exif[271] = "Xiaomi\x00\x00"
        exif[272] = "M2006C3MII\x00"
        out = io.BytesIO()
        image.save(out, "JPEG", exif=exif)
        raw = out.getvalue()
        result = metadata.extract_metadata(raw, "camera.jpg", "JPEG")
        camera = result["camera_device"]
        self.assertEqual(camera["manufacturer"], "Xiaomi")
        self.assertEqual(camera["model"], "M2006C3MII")
        self.assertNotIn("\x00", str(result))

    def test_recursive_storage_sanitizer_removes_nul_and_surrogates(self):
        cleaned = sanitize_for_storage(
            {
                "camera\x00": ["A\x00B", "\ud800", float("nan")],
                "steganography": {
                    "payload_recovery": {"text": " hidden message "}
                },
            },
            preserve_text_paths={
                ("steganography", "payload_recovery", "text"),
            },
        )
        rendered = repr(cleaned)
        self.assertNotIn("\x00", rendered)
        self.assertNotIn("\ud800", rendered)
        self.assertIsNone(cleaned["camera"][2])
        self.assertEqual(
            cleaned["steganography"]["payload_recovery"]["text"],
            " hidden message ",
        )


class SteganographyTests(unittest.TestCase):
    def setUp(self):
        self.external_tools_patch = mock.patch.object(
            steganography,
            "scan_external_tools",
            return_value=completed_external_tools(),
        )
        self.external_tools_patch.start()

    def tearDown(self):
        self.external_tools_patch.stop()
        for path in getattr(self, "_generated", []):
            path.unlink(missing_ok=True)

    def _run(self, arr: np.ndarray):
        image = Image.fromarray(arr)
        out = io.BytesIO()
        image.save(out, "PNG")
        result = steganography.detect_steganography(
            out.getvalue(), "PNG", image.width, image.height
        )
        if result.get("lsb_preview_url"):
            self._generated = getattr(self, "_generated", [])
            self._generated.append(
                Path(steganography.STEGO_DIR)
                / Path(result["lsb_preview_url"]).name
            )
        return result

    @staticmethod
    def _embed_channel(arr: np.ndarray, channel: int, text: bytes) -> np.ndarray:
        payload = b"Steg" + (1).to_bytes(4, "big") + len(text).to_bytes(4, "big") + text
        bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
        flat = arr.reshape(-1, arr.shape[2])
        flat[: len(bits), channel] = (flat[: len(bits), channel] & 0xFE) | bits
        return arr

    def test_payload_recovery_from_red_channel(self):
        rng = np.random.default_rng(9470)
        arr = rng.integers(0, 256, (128, 128, 3), dtype=np.uint8)
        result = self._run(self._embed_channel(arr, 0, b"channel payload"))
        self.assertTrue(result["suspicious"])
        self.assertTrue(result["payload_recovery"]["recovered"])
        self.assertEqual(result["payload_recovery"]["text"], "channel payload")
        self.assertIn("R channel only", result["payload_recovery"]["method"])

    def test_payload_recovery_from_alpha_channel(self):
        rng = np.random.default_rng(9471)
        arr = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
        arr[:, :, 3] = 255
        result = self._run(self._embed_channel(arr, 3, b"alpha payload"))
        self.assertTrue(result["payload_recovery"]["recovered"])
        self.assertEqual(result["payload_recovery"]["text"], "alpha payload")
        self.assertIn("A channel only", result["payload_recovery"]["method"])

    def test_babaltools_length_prefix_preserves_trailing_space(self):
        """BabalTools writes a 32-bit character count followed by one LSB
        per RGB channel.  A trailing space is part of the payload and must
        not make the framed-text confidence check reject the message."""
        rng = np.random.default_rng(9475)
        arr = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
        arr[:, :, 3] = 255
        expected = "who i am "
        payload = len(expected).to_bytes(4, "big") + expected.encode("ascii")
        bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
        flat = arr.reshape(-1, 4)
        positions = np.arange(bits.size)
        pixels, channels = positions // 3, positions % 3
        flat[pixels, channels] = (flat[pixels, channels] & 0xFE) | bits

        result = self._run(arr)

        self.assertTrue(result["payload_recovery"]["recovered"])
        self.assertEqual(result["payload_recovery"]["text"], expected)
        self.assertIn("32-bit big-endian length prefix", result["payload_recovery"]["method"])

    def test_ios_online_tool_header_recovers_short_payload(self):
        """The supplied failing online-tool sample uses iOs\0 + uint32-LE."""
        rng = np.random.default_rng(9476)
        arr = rng.integers(0, 256, (128, 128, 3), dtype=np.uint8)
        expected = "hello"
        payload = b"iOs\x00" + len(expected).to_bytes(4, "little") + expected.encode("utf-8")
        bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
        flat = arr.reshape(-1, 3)
        positions = np.arange(bits.size)
        pixels, channels = positions // 3, positions % 3
        flat[pixels, channels] = (flat[pixels, channels] & 0xFE) | bits

        result = self._run(arr)

        self.assertEqual(result["verdict"], "payload_recovered")
        self.assertTrue(result["payload_recovery"]["recovered"])
        self.assertEqual(result["payload_recovery"]["text"], expected)
        self.assertIn('"iOs\\0" header', result["payload_recovery"]["method"])

    def test_aletheia_spa_flags_large_lsb_replacement(self):
        base = np.tile(np.arange(256, dtype=np.uint8), (256, 1))
        arr = np.stack((base, base, base), axis=2)
        rng = np.random.default_rng(9477)
        random_lsb = rng.integers(0, 2, arr.shape[:2], dtype=np.uint8)
        arr[:, :, 0] = (arr[:, :, 0] & 0xFE) | random_lsb

        result = self._run(arr)

        self.assertEqual(result["aletheia"]["engine"], "Aletheia")
        self.assertEqual(result["aletheia"]["status"], "suspicious")
        self.assertGreaterEqual(
            result["aletheia"]["max_estimated_payload"],
            result["aletheia"]["threshold"],
        )

    def test_jpeg_runs_coefficient_scan_and_excludes_pixel_only_checks_from_coverage(self):
        raw = encoded_image("JPEG", "RGB", (64, 64))
        result = steganography.detect_steganography(raw, "JPEG", 64, 64)

        self.assertEqual(result["analysis_status"], "complete")
        self.assertEqual(result["verdict"], "no_supported_payload")
        self.assertEqual(result["aletheia"]["status"], "not_applicable")
        self.assertEqual(result["jpeg_dct"]["status"], "clear")
        self.assertEqual(result["jpeg_dct"]["components"][0]["nonzero_ac"], 0)

    def test_jpeg_scan_failures_remain_visible(self):
        raw = encoded_image("JPEG")
        failed = {"status": "unavailable", "message": "Coefficient reader unavailable."}
        with mock.patch.object(steganography.jpeg_stego, "scan", return_value=failed):
            report = steganography.detect_steganography(raw, "JPEG", 96, 72)
        self.assertEqual(report["analysis_status"], "coverage_limited")
        self.assertEqual(report["message"].count(failed["message"]), 1)

    def test_progressive_jpeg_and_statistical_review(self):
        from app.services import jpeg_stego
        data = np.random.default_rng(22).integers(0, 256, (256, 256, 3), dtype=np.uint8)
        output = io.BytesIO()
        Image.fromarray(data).save(output, "JPEG", progressive=True)
        result = jpeg_stego.scan(output.getvalue(), 256, 256, 24)
        self.assertEqual(result["status"], "clear")
        self.assertGreaterEqual(result["components"][0]["eligible_pairs"], 6)
        bins = np.zeros(128, dtype=int)
        bins[66:90] = np.repeat(np.arange(12, 0, -1) ** 3, 2)
        check = jpeg_stego._assess_component({"component": "Y", "nonzero_ac": int(bins.sum()), "bins": bins.tolist()})
        self.assertEqual(check["status"], "review")

    def test_near_opaque_alpha_prefix_is_detected(self):
        rng = np.random.default_rng(9472)
        arr = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
        arr[:, :, 3] = 255
        pattern = np.array(
            [246, 249, 246, 245, 245, 247, 248, 248, 245, 245, 249,
             245, 251, 245, 245, 245, 251, 250, 246, 245, 245, 245],
            dtype=np.uint8,
        )
        arr.reshape(-1, 4)[: pattern.size, 3] = pattern

        result = self._run(arr)

        self.assertTrue(result["suspicious"])
        self.assertTrue(result["alpha_channel_prefix"]["found"])
        self.assertEqual(result["alpha_channel_prefix"]["pixels"], pattern.size)
        alpha_check = next(
            check for check in result["checks"]
            if check["name"] == "Alpha-channel prefix pattern"
        )
        self.assertEqual(alpha_check["status"], "suspicious")

    def test_near_opaque_alpha_symbols_recover_utf16_text(self):
        rng = np.random.default_rng(9474)
        arr = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
        arr[:, :, 3] = 255
        expected = "generic payload"
        payload_bits = np.unpackbits(
            np.frombuffer(expected.encode("utf-16le"), dtype=np.uint8),
            bitorder="little",
        )
        padding = (-payload_bits.size) % 3
        payload_bits = np.pad(payload_bits, (0, padding))
        symbols = (
            payload_bits.reshape(-1, 3)
            * np.array([1, 2, 4], dtype=np.uint8)
        ).sum(axis=1).astype(np.uint8)
        arr.reshape(-1, 4)[:symbols.size, 3] = 245 + symbols

        result = self._run(arr)

        self.assertTrue(result["payload_recovery"]["recovered"])
        self.assertEqual(result["payload_recovery"]["text"], expected)
        self.assertIn("3 bits/pixel", result["payload_recovery"]["method"])
        self.assertIn("UTF-16LE", result["payload_recovery"]["method"])

    def test_normal_transparency_mask_is_not_an_alpha_prefix(self):
        rng = np.random.default_rng(9473)
        arr = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
        arr[:, :, 3] = 255
        arr[20:40, 30:60, 3] = 180

        result = self._run(arr)

        self.assertFalse(result["alpha_channel_prefix"]["found"])

    def test_large_lossless_raster_returns_partial_result_instead_of_decoding(self):
        previous = steganography.STEGO_MAX_MEGAPIXELS
        steganography.STEGO_MAX_MEGAPIXELS = 0.001
        try:
            raw = encoded_image("PNG", "RGB", (64, 64))
            result = steganography.detect_steganography(raw, "PNG", 64, 64)
        finally:
            steganography.STEGO_MAX_MEGAPIXELS = previous
        self.assertTrue(result["available"])
        self.assertEqual(result["analysis_status"], "coverage_limited")
        self.assertEqual(result["verdict"], "coverage_limited")
        self.assertIn("skipped", result["message"])


class ExternalStegoToolsTests(unittest.TestCase):
    def test_binwalk_parser_flags_archive_beyond_container_end(self):
        output = """\
DECIMAL       HEXADECIMAL     DESCRIPTION
--------------------------------------------------------------------------------
0             0x0             PNG image, 128 x 128, 8-bit/color RGB, non-interlaced
41            0x29            Zlib compressed data, default compression
9000          0x2328          Zip archive data, at least v2.0 to extract
"""

        result = external_stego_tools.parse_binwalk_output(
            output,
            "PNG",
            container_end=8000,
        )

        self.assertEqual(result["signature_count"], 3)
        self.assertTrue(result["suspicious"])
        self.assertEqual(len(result["findings"]), 1)
        self.assertIn("Zip archive", result["findings"][0]["description"])

    def test_zsteg_parser_keeps_pixel_hits_and_drops_image_metadata(self):
        output = """\
imagedata           .. file: PNG image data, 128 x 128
b1,rgb,lsb,xy       .. text: "Hidden payload 9470"
b2,bgr,msb,yx       .. zlib: data="%PDF-1.4", offset=4, size=186
"""

        result = external_stego_tools.parse_zsteg_output(output)

        self.assertEqual(len(result["findings"]), 2)
        self.assertTrue(result["suspicious"])
        self.assertTrue(result["review"])
        self.assertEqual(result["text_candidates"][0]["text"], "Hidden payload 9470")
        self.assertEqual(result["text_candidates"][0]["name"], "b1,rgb,lsb,xy")

    def test_zsteg_is_explicitly_not_applicable_to_jpeg(self):
        result = external_stego_tools._scan_zsteg(
            Path("unused.jpg"),
            "JPEG",
            Path("."),
        )

        self.assertEqual(result["status"], "not_applicable")
        self.assertFalse(result["applicable"])
        self.assertIn("PNG and BMP", result["message"])

    def test_external_tools_skip_input_above_subprocess_limit(self):
        with (
            mock.patch.object(external_stego_tools, "FORENSIC_STEGO_TOOLS_ENABLED", True),
            mock.patch.object(external_stego_tools, "FORENSIC_TOOL_MAX_FILE_MB", 0.00001),
        ):
            result = external_stego_tools.scan_external_tools(
                b"x" * 100,
                "PNG",
                container_end=100,
            )

        self.assertEqual(result["status"], "skipped")
        self.assertFalse(result["coverage_complete"])
        self.assertEqual(result["stegoveritas"]["status"], "skipped")
        self.assertEqual(result["zsteg"]["status"], "skipped")
        self.assertEqual(result["binwalk"]["status"], "skipped")


class ModuleIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_module_exception_returns_fallback(self):
        from app.routers.analyze import _run_module

        def broken():
            raise ValueError("bad pixel mode")

        value, status = await _run_module(
            "Synthetic module", broken, (), lambda note: {"available": False, "message": note}
        )
        self.assertFalse(value["available"])
        self.assertEqual(status["status"], "unavailable")
        self.assertEqual(value["message"], "Synthetic module could not process this image.")


if __name__ == "__main__":
    unittest.main()
