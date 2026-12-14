import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.services import advanced_stego_tools as advanced
from app.routers.history import _promote_deep_result
from app.services.advanced_stego_tools import (
    _cross_verify,
    parse_aletheia_output,
    parse_stegexpose_csv,
)


class AdvancedStegoParserTests(unittest.TestCase):
    def test_aletheia_jpeg_models_are_parsed(self):
        output = (
            "evidence.jpg  [0.9] (0.8)  0.1 (1.0)  [0.7] (0.9)  0.2 (0.6)"
        )
        parsed = parse_aletheia_output(output, "JPEG")
        self.assertEqual(set(parsed), {"OutGuess", "Steghide", "nsF5", "J-UNIWARD"})
        self.assertEqual(parsed["OutGuess"]["probability"], 0.9)
        self.assertEqual(parsed["nsF5"]["confidence"], 0.9)

    def test_aletheia_bitmap_models_are_parsed(self):
        output = "evidence.png  0  [0.8] (0.7)  0.1 (1.0)  [0.6] (0.8)"
        parsed = parse_aletheia_output(output, "PNG")
        self.assertEqual(set(parsed), {"LSBR", "LSBM", "HILL", "UNIWARD"})
        self.assertEqual(parsed["LSBR"]["probability"], 0.0)

    def test_stegexpose_csv_parser_skips_header(self):
        csv = (
            "\nFile name,Above stego threshold?,Secret message size in bytes,Primary Sets,"
            "Chi Square,Sample Pairs,RS analysis,Fusion (mean)\n"
            "evidence.png,true,128,0.7,0.8,0.6,0.5,0.812\n"
        )
        parsed = parse_stegexpose_csv(csv)
        self.assertEqual(parsed["filename"], "evidence.png")
        self.assertTrue(parsed["suspicious"])
        self.assertEqual(parsed["estimated_payload_bytes"], 128)
        self.assertAlmostEqual(parsed["score"], 0.812)

    def test_cross_verification_requires_two_engines_for_corroboration(self):
        existing = {
            "suspicious": True,
            "indicators": ["LSB signal"],
            "external_tools": {"zsteg": {"engine": "zsteg", "outcome": "suspicious"}},
        }
        tools = {"stegexpose": {"suspicious": True}}
        result = _cross_verify(existing, tools)
        self.assertEqual(result["status"], "corroborated")
        self.assertIn("LSB", result["corroborated_families"])

    def test_steghide_wrapper_is_not_an_independent_second_engine(self):
        result = _cross_verify(
            {"external_tools": {"stegoveritas": {"engine": "StegoVeritas", "outcome": "suspicious"}}},
            {"steghide": {"outcome": "payload_recovered"}},
        )
        self.assertEqual(result["status"], "single_signal")

    def test_timed_out_model_is_not_corroborating_evidence(self):
        result = _cross_verify({}, {
            "aletheia": {"status": "timed_out", "models": {"Steghide": {"probability": 0.9}}},
            "steghide": {"outcome": "payload_recovered"},
        })
        self.assertEqual(result["status"], "single_signal")

    def test_repeat_scan_preserves_previously_recovered_payload(self):
        stego = {"verdict": "payload_recovered", "payload_recovery": {"recovered": True, "text": "known message"}}
        _promote_deep_result(stego, {"indicators": ["review candidate"], "tools": {}})
        self.assertEqual(stego["verdict"], "payload_recovered")
        self.assertEqual(stego["payload_recovery"]["text"], "known message")


class ExtractionFailureTests(unittest.TestCase):
    def test_killed_extractor_does_not_confirm_partial_file(self):
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            sample = root / "evidence.jpg"
            sample.write_bytes(b"test")

            def killed_run(args, working_dir, **kwargs):
                Path(args[args.index("-xf") + 1]).write_bytes(b"incomplete")
                return {"output": "", "timed_out": True, "error": None, "returncode": -9, "duration_ms": 1}

            with patch.object(advanced, "_resolve_command", return_value="steghide"), patch.object(advanced, "_run", side_effect=killed_run):
                result = advanced._probe_steghide(sample, "JPEG", root, 0)
            self.assertEqual(result["status"], "timed_out")
            self.assertNotIn("artifact_url", result)

    def test_killed_password_recovery_does_not_confirm_partial_file(self):
        with tempfile.TemporaryDirectory() as temp_name:
            root = Path(temp_name)
            sample, wordlist = root / "evidence.jpg", root / "words.txt"
            sample.write_bytes(b"test")
            wordlist.write_bytes(b"example\n")

            def killed_run(args, working_dir, **kwargs):
                Path(args[args.index("-xf") + 1]).write_bytes(b"incomplete")
                return {"output": "", "timed_out": True, "error": None, "returncode": -9, "duration_ms": 1}

            with patch.object(advanced, "_resolve_command", return_value="stegseek"), patch.object(advanced, "_run", side_effect=killed_run):
                result = advanced.recover_steghide_password(sample, "JPEG", wordlist, wordlist_label="test", case_id=0)
            self.assertFalse(result["recovered"])
            self.assertEqual(result["status"], "timed_out")
            self.assertNotIn("artifact_url", result)

    def test_failed_metadata_scan_does_not_report_no_indicator(self):
        run = {"output": "", "timed_out": True, "error": None, "returncode": -9, "duration_ms": 1}
        with patch.object(advanced, "_resolve_command", return_value="tool"), patch.object(advanced, "_run", return_value=run):
            for scanner in (advanced._scan_exiftool, advanced._scan_strings):
                result = scanner(Path("evidence.jpg"), Path("."))
                self.assertEqual(result["status"], "timed_out")
                self.assertEqual(result["outcome"], "limited")

    def test_bundled_dictionary_is_available_independent_of_model_signal(self):
        with tempfile.TemporaryDirectory() as temp_name:
            dictionary = Path(temp_name) / "rockyou.txt"
            dictionary.write_text("test-password\n", encoding="utf-8")
            with patch.object(advanced, "_resolve_command", return_value="stegseek"), patch.object(advanced, "STEGO_WORDLIST_PATH", dictionary):
                options = advanced.password_recovery_options("JPEG")
        self.assertTrue(options["supported"])
        self.assertTrue(options["builtin_available"])
        self.assertTrue(options["available"])
        self.assertFalse(advanced.password_recovery_options("PNG")["supported"])


if __name__ == "__main__":
    unittest.main()
