import unittest
from unittest.mock import Mock, patch

import requests

from app.services import ai_detection as ai


class SightengineTests(unittest.TestCase):
    def setUp(self):
        uploads = patch.object(ai, "ENABLE_EXTERNAL_IMAGE_UPLOADS", True)
        uploads.start()
        self.addCleanup(uploads.stop)
        self.user = patch.object(ai, "SIGHTENGINE_API_USER", "test-user")
        self.secret = patch.object(ai, "SIGHTENGINE_API_SECRET", "test-secret")
        self.user.start()
        self.secret.start()
        self.addCleanup(self.user.stop)
        self.addCleanup(self.secret.stop)

    def response(self, payload, status=200):
        return Mock(status_code=status, ok=status < 400, json=Mock(return_value=payload))

    def test_both_checks_are_sent_and_kept_separate(self):
        response = self.response({"status": "success", "type": {
            "ai_generated": 0.12, "deepfake": 0.93,
        }})
        with patch.object(ai.requests, "post", return_value=response) as post:
            result = ai.analyze_ai_likelihood(b"\xff\xd8\xfftest")
        self.assertTrue(result["available"])
        self.assertEqual(result["provider"], "Sightengine")
        self.assertEqual(result["probability_percent"], 12)
        self.assertEqual(result["face_manipulation_percent"], 93)
        self.assertIn("High indication", result["label"])
        self.assertIsNone(result["confidence_band_percent"])
        sent = post.call_args.kwargs
        self.assertEqual(sent["data"]["models"], "genai,deepfake")
        self.assertEqual(sent["data"]["api_user"], "test-user")
        self.assertEqual(sent["data"]["api_secret"], "test-secret")
        self.assertNotIn("params", sent)
        self.assertNotIn("test-secret", str(result))

    def test_missing_credentials_never_uploads_an_image(self):
        for name in ("SIGHTENGINE_API_USER", "SIGHTENGINE_API_SECRET"):
            with self.subTest(name=name), patch.object(ai, name, ""), patch.object(ai.requests, "post") as post:
                result = ai.analyze_ai_likelihood(b"image")
                post.assert_not_called()
                self.assertFalse(result["available"])
                self.assertEqual(result["status"], "not_configured")

    def test_invalid_upload_copy_never_sends_original_to_provider(self):
        with patch.object(ai.requests, "post") as post:
            result = ai.analyze_ai_likelihood(b"invalid image")
        post.assert_not_called()
        self.assertFalse(result["available"])
        self.assertIsNone(result["probability_percent"])

    def test_failures_never_become_a_zero_score_or_expose_provider_text(self):
        for status in (401, 403, 429, 500):
            response = self.response({"error": {"message": "test-secret"}}, status)
            with self.subTest(status=status), patch.object(ai.requests, "post", return_value=response):
                result = ai._shape(ai._sightengine(b"image"))
                self.assertFalse(result["available"])
                self.assertIsNone(result["probability_percent"])
                self.assertNotIn("test-secret", str(result))
        for error in (requests.Timeout("test-secret"), requests.ConnectionError("test-secret")):
            with patch.object(ai.requests, "post", side_effect=error):
                result = ai._shape(ai._sightengine(b"image"))
                self.assertFalse(result["available"])
                self.assertNotIn("test-secret", str(result))

    def test_malformed_partial_and_failed_responses_are_unavailable(self):
        values = [None, [], {"status": "failure"}, {"status": "success", "type": []}]
        for value in (None, True, "0.9", -0.1, 1.1, float("nan"), float("inf")):
            values.append({"status": "success", "type": {"ai_generated": value, "deepfake": 0.1}})
        values.append({"status": "success", "type": {"ai_generated": 0.9}})
        for payload in values:
            with self.subTest(payload=payload), patch.object(ai.requests, "post", return_value=self.response(payload)):
                self.assertFalse(ai._shape(ai._sightengine(b"image"))["available"])
        response = self.response({})
        response.json.side_effect = ValueError("invalid JSON")
        with patch.object(ai.requests, "post", return_value=response):
            self.assertEqual(ai._sightengine(b"image")["status"], "error")

    def test_optional_generator_information_is_validated(self):
        for generators in (None, [], "invalid", {"flux": "invalid"}):
            payload = {"status": "success", "type": {"ai_generated": 0.9, "deepfake": 0.1, "ai_generators": generators}}
            with patch.object(ai.requests, "post", return_value=self.response(payload)):
                self.assertIsNone(ai._sightengine(b"image")["likely_generator"])
        payload["type"]["ai_generators"] = {"flux": 0.85, "none": 0.99}
        with patch.object(ai.requests, "post", return_value=self.response(payload)):
            self.assertEqual(ai._sightengine(b"image")["likely_generator"], "flux (85%)")


if __name__ == "__main__":
    unittest.main()
