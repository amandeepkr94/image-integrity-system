"""
Module 10 - Face / Object / Position Detection

Detector: YuNet, a lightweight face-detection DNN that ships with OpenCV
(cv2.FaceDetectorYN) and runs on the CPU from a 232 KB ONNX file bundled in
app/assets. Compared with the Haar cascades this module used before it finds
profile and tilted faces, small faces, and partially covered faces, with far
fewer false positives on texture, and it returns a confidence plus five
landmarks (eyes, nose tip, mouth corners) per face.

If the model file is missing the module falls back to the Haar cascade and
says so in the result, so the pipeline never loses the module entirely.

Object detection (vehicles, etc.) is not covered: that needs a general
detector (YOLO-class) and a much larger dependency, which the result note
states plainly rather than implying.
"""
import logging
import threading
import uuid

import cv2
import numpy as np
from PIL import Image

from app.config import ANALYSIS_MAX_EDGE, FACES_DIR, FACE_DETECTOR_MODEL, FACE_SCORE_THRESHOLD
from app.services.imaging import load_rgb

logger = logging.getLogger(__name__)

_YUNET_AVAILABLE = hasattr(cv2, "FaceDetectorYN") and FACE_DETECTOR_MODEL.is_file()
if not _YUNET_AVAILABLE:
    logger.warning(
        "YuNet face model not usable (%s) - Module 10 falls back to Haar cascades.",
        "cv2.FaceDetectorYN missing" if not hasattr(cv2, "FaceDetectorYN")
        else f"model file not found at {FACE_DETECTOR_MODEL}",
    )

# A FaceDetectorYN instance is not safe to share across threads and the
# analysis fan-out runs several cases concurrently, so each call builds its
# own from the (already OS-cached) 232 KB file - a few milliseconds.
_HAAR_FACE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
_haar_lock = threading.Lock()

_BOX = (0, 220, 0)          # BGR
_LANDMARK = (0, 165, 255)
_LABEL_BG = (10, 15, 25)
_LANDMARK_NAMES = ("right_eye", "left_eye", "nose", "mouth_right", "mouth_left")


def find_faces(bgr: np.ndarray) -> list[dict]:
    """Face boxes for an already-decoded BGR frame, largest first.

    Module 10 uses this to build its annotated preview; the subject/background
    split (services/segmentation) uses the same boxes to seed GrabCut, so both
    agree on where the people in a photo are.
    """
    return _detect_yunet(bgr) if _YUNET_AVAILABLE else _detect_haar(bgr)


def detect_faces_and_objects(raw_bytes: bytes) -> dict:
    # YuNet is fully convolutional, so it handles any input size; ~1.5 MP is
    # enough for a face a few dozen pixels wide in the original and keeps
    # the CPU pass well under a second.
    img, scale = load_rgb(raw_bytes, ANALYSIS_MAX_EDGE["faces"])
    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    to_orig = 1.0 / scale

    detector = "YuNet (OpenCV DNN)" if _YUNET_AVAILABLE else "Haar cascade (fallback)"
    faces = find_faces(bgr)

    detections = []
    for face in faces:
        x, y, w, h = face["box"]
        cv2.rectangle(bgr, (x, y), (x + w, y + h), _BOX, 2)
        for px, py in face["landmarks"]:
            cv2.circle(bgr, (px, py), 3, _LANDMARK, -1, cv2.LINE_AA)
        _draw_label(bgr, f"Face {face['confidence']:.0%}", x, y)

        detections.append({
            "label": "Face",
            "confidence": round(face["confidence"], 3),
            # Original-image pixel coordinates.
            "x": int(round(x * to_orig)), "y": int(round(y * to_orig)),
            "width": int(round(w * to_orig)), "height": int(round(h * to_orig)),
            "landmarks": {
                name: {"x": int(round(px * to_orig)), "y": int(round(py * to_orig))}
                for name, (px, py) in zip(_LANDMARK_NAMES, face["landmarks"])
            },
        })

    annotated_url = None
    if detections:
        out = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        filename = f"{uuid.uuid4().hex}.jpg"
        out.save(FACES_DIR / filename, quality=90)
        annotated_url = f"/static/faces/{filename}"

    counts: dict = {}
    for d in detections:
        counts[d["label"]] = counts.get(d["label"], 0) + 1

    return {
        "detections": detections,
        "counts": counts,
        "total_detected": len(detections),
        "annotated_image_url": annotated_url,
        "analysis_scale": round(scale, 4),
        "detector": detector,
        "note": (
            "Faces are detected with YuNet, OpenCV's bundled face-detection network, which "
            "handles profile, tilted, small and partly covered faces and reports a confidence and "
            "five landmarks per face. General object detection (vehicles, weapons, logos) is not "
            "performed by this module."
            if _YUNET_AVAILABLE else
            "Faces are detected with an OpenCV Haar cascade because the YuNet model file is not "
            "present - frontal faces only, with a higher false-positive rate. Restore "
            f"{FACE_DETECTOR_MODEL.name} under app/assets to re-enable the DNN detector."
        ),
    }


def _detect_yunet(bgr: np.ndarray) -> list[dict]:
    h, w = bgr.shape[:2]
    # YuNet can return non-finite coordinates for extremely thin frames (for
    # example a 1024x8 panorama), and some OpenCV builds reject tiny input
    # dimensions outright. Neither case means the image is invalid; it simply
    # contains no face that this detector can resolve.
    try:
        detector = cv2.FaceDetectorYN.create(
            str(FACE_DETECTOR_MODEL), "", (w, h),
            score_threshold=FACE_SCORE_THRESHOLD, nms_threshold=0.3, top_k=5000,
        )
        _, result = detector.detect(bgr)
    except cv2.error as exc:
        logger.info("YuNet declined a %dx%d frame: %s", w, h, exc)
        return []
    if result is None:
        return []

    faces = []
    # Each row: x, y, w, h, then 5 (x, y) landmark pairs, then the score.
    for row in result:
        if len(row) < 15 or not np.isfinite(row[:15]).all():
            logger.info("YuNet returned a non-finite detection for a %dx%d frame; ignored.", w, h)
            continue
        x, y, bw, bh = (int(round(v)) for v in row[:4])
        x, y = max(0, x), max(0, y)
        bw, bh = min(bw, w - x), min(bh, h - y)
        if bw <= 0 or bh <= 0:
            continue
        landmarks = [(int(round(row[i])), int(round(row[i + 1]))) for i in range(4, 14, 2)]
        faces.append({"box": (x, y, bw, bh), "landmarks": landmarks, "confidence": float(row[14])})
    # Largest face first, which is also how a reviewer reads the list.
    faces.sort(key=lambda f: f["box"][2] * f["box"][3], reverse=True)
    return faces


def _detect_haar(bgr: np.ndarray) -> list[dict]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    with _haar_lock:
        boxes = _HAAR_FACE.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(30, 30))
    # Haar has no score; a fixed nominal confidence keeps the schema stable.
    return [{"box": (int(x), int(y), int(w), int(h)), "landmarks": [], "confidence": 0.5}
            for (x, y, w, h) in boxes]


def _draw_label(bgr: np.ndarray, text: str, x: int, y: int) -> None:
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
    top = max(th + 6, y)
    cv2.rectangle(bgr, (x, top - th - 6), (x + tw + 8, top), _BOX, -1)
    cv2.putText(bgr, text, (x + 4, top - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, _LABEL_BG, 1, cv2.LINE_AA)
