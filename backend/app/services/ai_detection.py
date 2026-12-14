"""Sightengine AI-image and face-manipulation detection; no guessed fallback."""
import logging
import math
import requests

from app.config import (
    ENABLE_EXTERNAL_IMAGE_UPLOADS,
    SIGHTENGINE_API_USER,
    SIGHTENGINE_API_SECRET,
    SIGHTENGINE_TIMEOUT_SECONDS,
)
from app.services.imaging import load_rgb

_PROVIDER_MAX_EDGE = 1600
_PROVIDER_MAX_BYTES = 4 * 1024 * 1024
_API_URL = "https://api.sightengine.com/1.0/check.json"
logger = logging.getLogger(__name__)


def analyze_ai_likelihood(raw_bytes: bytes) -> dict:
    if not ENABLE_EXTERNAL_IMAGE_UPLOADS:
        return _shape(_unavailable(
            "not_configured",
            "External image analysis is disabled. Set ENABLE_EXTERNAL_IMAGE_UPLOADS=true "
            "to send a bounded image copy to Sightengine.",
        ))
    if not SIGHTENGINE_API_USER or not SIGHTENGINE_API_SECRET:
        return _shape(_unavailable("not_configured",
            "Add SIGHTENGINE_API_USER and SIGHTENGINE_API_SECRET to backend/.env, then restart the backend."))
    image = _upload_copy(raw_bytes)
    if image is None:
        return _shape(_unavailable("error", "A bounded JPEG copy could not be prepared for Sightengine."))
    return _shape(_sightengine(image))


def _unavailable(status: str, message: str) -> dict:
    return {"status": status, "message": message, "probability_percent": None,
            "face_manipulation_percent": None, "likely_generator": None}


def _score(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value <= 1:
        return None
    return round(value * 100, 1)


def _sightengine(image: bytes) -> dict:
    try:
        response = requests.post(
            _API_URL,
            data={"models": "genai,deepfake", "api_user": SIGHTENGINE_API_USER,
                  "api_secret": SIGHTENGINE_API_SECRET},
            files={"media": ("upload.jpg", image, "image/jpeg")},
            timeout=SIGHTENGINE_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        return _unavailable("error", "Sightengine timed out. Try again later.")
    except requests.RequestException:
        # Do not expose provider exceptions: they can include request credentials.
        return _unavailable("error", "Cannot reach Sightengine. Try again later.")
    if response.status_code in (401, 403):
        return _unavailable("error", "Sightengine rejected the credentials or model access. Check both credentials and your plan.")
    if response.status_code == 429:
        return _unavailable("error", "Sightengine rate limit or quota reached. Check the account dashboard.")
    if not response.ok:
        return _unavailable("error", f"Sightengine request failed (HTTP {response.status_code}).")
    try:
        payload = response.json()
    except ValueError:
        return _unavailable("error", "Sightengine returned an unreadable response.")
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return _unavailable("error", "Sightengine could not complete the analysis. Check credentials, quota and model access in the dashboard.")
    scores = payload.get("type")
    if not isinstance(scores, dict):
        return _unavailable("error", "Sightengine returned no classification scores.")
    ai = _score(scores.get("ai_generated"))
    face = _score(scores.get("deepfake"))
    if ai is None or face is None:
        return _unavailable("error", "Sightengine did not return valid scores for both AI and deepfake detection.")
    generators = scores.get("ai_generators")
    generators = generators if isinstance(generators, dict) else {}
    candidates = {name: _score(value) for name, value in generators.items()
                  if isinstance(name, str) and name not in {"none", "inconclusive"}}
    candidates = {name: value for name, value in candidates.items() if value is not None and value >= 15}
    likely = None
    if candidates and ai >= 30:
        name = max(candidates, key=candidates.get)
        likely = f"{name.replace('_', ' ')} ({candidates[name]:.0f}%)"
    return {"status": "ok", "probability_percent": ai, "face_manipulation_percent": face,
            "likely_generator": likely, "message": None}


def _shape(result: dict) -> dict:
    ai = result.get("probability_percent")
    face = result.get("face_manipulation_percent")
    available = result.get("status") == "ok" and ai is not None and face is not None
    return {
        "available": available,
        "provider": "Sightengine",
        "probability_percent": ai if available else None,
        "face_manipulation_percent": face if available else None,
        "confidence_band_percent": None,
        "likely_generator": result.get("likely_generator") if available else None,
        "label": _label_for(max(ai, face)) if available else "Not available",
        "status": result["status"],
        "message": result.get("message"),
        "disclaimer": (
            "Scores are model confidence, not measured accuracy or proof of authenticity. "
            "AI generation and face manipulation are separate checks from one provider. "
            "The deepfake model checks the two most prominent faces; other faces may not be assessed."
            if available else "No AI/deepfake score: " + (result.get("message") or "Analysis unavailable.")
        ),
    }


def _label_for(probability: float) -> str:
    if probability < 30:
        return "Low indication of AI generation / manipulation"
    if probability < 60:
        return "Moderate indication - manual review recommended"
    return "High indication of AI generation / manipulation"


def _upload_copy(raw_bytes: bytes) -> bytes | None:
    """A bounded JPEG for the provider. The forensic modules always work from
    the original bytes; this copy exists only to keep upload time and per-call
    cost sane on a 12-50 MP original."""
    # The multipart part is labelled image/jpeg. Returning a small
    # PNG/HEIF/AVIF unchanged under that label makes some provider gateways
    # reject it before classification. Preserve a small JPEG as-is and
    # normalize every other supported codec to a bounded JPEG.
    if len(raw_bytes) <= _PROVIDER_MAX_BYTES and raw_bytes.startswith(b"\xff\xd8\xff"):
        return raw_bytes
    try:
        import io

        img, _ = load_rgb(raw_bytes, _PROVIDER_MAX_EDGE)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue() if buf.tell() <= _PROVIDER_MAX_BYTES else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not build the provider upload copy: %s", exc)
        return None


