"""
Module 07a - Subject / background separation.

Reverse image search answers a different question depending on what you hand
it. Given a whole photo it mostly finds that exact photo. Given only the
person, it finds other pictures of that person. Given only the scene behind
them, it finds the place - a hotel lobby, a monument, a stock backdrop that
was composited in.

So every case is split into two search surfaces before any provider is
called:

  * SUBJECT  - the person / foreground object, background removed.
  * BACKGROUND - the scene, with the subject painted out so it cannot
    dominate the match.

How the cut is made
-------------------
GrabCut (OpenCV's graph-cut segmenter) does the work, but what it is seeded
with decides everything. A face box tells us where a person certainly is, so
the seeds are built as an actual person silhouette - a head ellipse, a
shoulder line and a tapering torso - rather than a bounding rectangle. The
difference matters: a rectangle drawn seven face-heights below a large face
covers the whole frame, which leaves the solver with no background to model
and makes it label almost everything foreground. That is the failure mode
where "subject" comes back as the entire photo and "background" as an
inpainted smear of it.

The silhouette is therefore shrunk until it leaves a real background margin,
GrabCut runs once from those seeds, and then runs a second time re-seeded
from its own result (a trimap: eroded core certain, dilated band unknown,
everything beyond it background). The second pass is what pulls the boundary
onto the actual edge.

The solver works on a small copy; the soft edge is then computed at full
working resolution with a guided filter, so the alpha follows the image's own
edges - hair and shoulders - instead of the mask's staircase.

With no face, a spectral-residual saliency map places the initial rectangle on
whatever actually stands out, which is a far better guess than "the middle of
the frame", and is reported as the weaker mode.

Nothing here is evidence. Both cut-outs are search inputs and viewing aids -
the analysed image is always the original, untouched bytes.
"""
import io
import logging
import uuid

import cv2
import numpy as np
from PIL import Image

from app.config import SEGMENT_DIR, SEGMENT_MAX_EDGE
from app.services.face_detection import find_faces
from app.services.imaging import load_rgb

logger = logging.getLogger(__name__)

# GrabCut is iterative graph-cut over every pixel; past roughly 0.4 MP the
# extra resolution changes the mask's *shape* by nothing a search provider can
# see. The edge quality that is actually visible comes from the matte, which
# runs at full working resolution against the real image.
_GRABCUT_EDGE = 640
_GRABCUT_ITERS = 5
_REFINE_ITERS = 4

# Sanity band for the resulting mask. A cut-out that is almost everything, or
# almost nothing, means the segmenter failed - saying so is better than
# shipping a broken crop to three paid APIs. The upper bound is deliberately
# well below 1.0: a "subject" covering more than four fifths of the frame is
# not a subject, it is a failed separation.
_MIN_FOREGROUND = 0.03
_MAX_FOREGROUND = 0.80

# A subject mask that does not contain the face the detector found is wrong by
# construction, whatever its area. This is the check that catches a plausible
# looking mask locked onto the wall behind the person.
_MIN_FACE_COVERAGE = 0.60

# Person-prior geometry, in face-box units. These come from head-to-body
# proportions and only have to be generous enough to be a *probable*-foreground
# hint - GrabCut decides the actual boundary.
_HEAD_W = 0.85          # head ellipse semi-axis, in face widths (covers hair)
_HEAD_H = 0.95          # ... in face heights
_NECK_W = 0.34          # neck half-width at the chin
_SHOULDER_W = 1.45      # shoulder half-width
_SHOULDER_DROP = 0.45   # shoulder line, in face heights below the chin
# The torso *widens* downwards rather than tapering: below the shoulders come
# the upper arms, and a body narrowing to a point is what leaves a person's
# shoulders behind in the background plate.
_TORSO_W = 1.95         # torso half-width at the bottom of the silhouette
_TORSO_BELOW = 6.0      # how far the torso runs below the chin

# A body whose silhouette already reaches near the bottom of the frame is
# almost certainly cut off by the frame, not tapering to an end inside it, so
# the last stretch is snapped to the edge.
_SNAP_TO_BOTTOM = 0.85

# The silhouette is shrunk until it leaves at least this much of the frame as
# background, because GrabCut cannot fit a background colour model without it.
_MAX_PRIOR_COVER = 0.68
_PRIOR_SHRINK_STEPS = (1.0, 0.78, 0.60, 0.45, 0.33, 0.24, 0.16)

_JPEG_QUALITY = 92


def split_subject_and_background(raw_bytes: bytes, case_id: int | None = None) -> dict:
    """Returns both cut-outs, each with a served URL and the JPEG bytes that
    the source-search providers should be given."""
    try:
        return _split(raw_bytes, case_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Subject/background split failed: %s", exc)
        return {
            "available": False,
            "method": None,
            "regions": {},
            "message": f"The subject/background split could not be computed for this image ({exc}).",
        }


def _split(raw_bytes: bytes, case_id: int | None) -> dict:
    img, _ = load_rgb(raw_bytes, SEGMENT_MAX_EDGE)
    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]

    # Segment small, matte large: the mask is solved on a ~640 px copy, so a
    # 12 MP upload costs the same as a thumbnail, and the soft edge is then
    # recovered at working resolution where it is actually visible.
    scale = min(1.0, _GRABCUT_EDGE / max(height, width))
    small = (cv2.resize(bgr, (max(1, int(width * scale)), max(1, int(height * scale))),
                        interpolation=cv2.INTER_AREA)
             if scale < 1.0 else bgr)

    faces_small = find_faces(small)
    faces_full = _rescale_faces(faces_small, scale, width, height)

    mask_small, method, prior_small = None, None, None

    if faces_small:
        prior_small = _person_prior(small.shape[:2], faces_small)
        seeds = _seed_from_prior(small.shape[:2], prior_small,
                                 _certain_core(small.shape[:2], faces_small))
        mask_small = _grabcut(small, seeds, _GRABCUT_ITERS)
        if mask_small is not None:
            mask_small = _refine(small, mask_small)
            method = f"GrabCut from a person silhouette seeded by {len(faces_small)} face(s) (YuNet)"
    else:
        mask_small, rect_source = _grabcut_from_saliency(small)
        if mask_small is not None:
            mask_small = _refine(small, mask_small)
            method = f"GrabCut from a {rect_source} rectangle (no face detected)"

    # ---- lift to working resolution, then tidy and score -------------------
    mask = _upscale(mask_small, width, height) if mask_small is not None else None
    if mask is not None:
        mask = _tidy(mask, faces_full)

    frac = float(mask.mean() / 255.0) if mask is not None else 0.0
    face_cov = _face_coverage(mask, faces_full) if mask is not None else None

    ok = (mask is not None
          and _MIN_FOREGROUND <= frac <= _MAX_FOREGROUND
          and (face_cov is None or face_cov >= _MIN_FACE_COVERAGE))

    notes: list[str] = []
    quality = "good" if faces_small else "assumed"
    reliable = bool(ok and faces_small)

    # ---- degraded mode: the silhouette itself -----------------------------
    # This is the important fallback. A face box alone leaves the whole body in
    # the background plate, which is exactly the thing the background surface
    # exists to remove, so the fallback is the full person silhouette - head,
    # shoulders and torso - not the face.
    if not ok and faces_small:
        prior_small = prior_small if prior_small is not None else _person_prior(
            small.shape[:2], faces_small)
        mask = _tidy(_upscale(prior_small, width, height), faces_full)
        frac = float(mask.mean() / 255.0)
        face_cov = _face_coverage(mask, faces_full)
        method = f"Person silhouette from {len(faces_small)} detected face(s) - GrabCut did not converge"
        quality, reliable = "approximate", False
        notes.append(
            "GrabCut did not produce a usable person mask for this image, so both cut-outs fall "
            "back to a head-and-torso silhouette derived from the detected face. The subject "
            "keeps some background and the background plate removes a little more than the "
            "person - judge the cut-outs below before reading anything into the matches."
        )
    elif not ok:
        return {
            "available": False,
            "method": method,
            "faces_detected": 0,
            "foreground_percent": round(frac * 100, 1) if mask is not None else None,
            "reliable": False,
            "quality": "failed",
            "regions": {},
            "message": (
                "No subject could be separated from this image: no face was detected and the "
                "segmenter could not find a foreground distinct from its surroundings. Only the "
                "full frame is searched for this case."
            ),
        }

    if ok and not faces_small:
        notes.append(
            "No face was detected, so the foreground was taken to be the most visually salient "
            "region of the frame. Check the cut-outs below before reading anything into the "
            "search results."
        )

    # ---- render both surfaces ---------------------------------------------
    alpha = _matte(bgr, mask)

    subject_bgr, subject_rgba = _cut_subject(bgr, alpha)
    regions = {
        "subject": _store(subject_bgr, "subject", case_id,
                          label="Subject (background removed)", rgba=subject_rgba),
        "background": _store(_cut_background(bgr, mask), "background", case_id,
                             label="Background (subject removed)"),
    }

    if frac > 0.55:
        notes.append(
            f"The subject occupies {round(frac * 100)}% of the frame, so the background plate is "
            "mostly reconstructed pixels. Treat matches on that surface as weak."
        )

    return {
        "available": True,
        "method": method,
        "faces_detected": len(faces_small),
        "foreground_percent": round(frac * 100, 1),
        "face_coverage_percent": round(face_cov * 100, 1) if face_cov is not None else None,
        "reliable": reliable,
        "quality": quality,
        "regions": regions,
        "message": " ".join(notes) or None,
        "note": (
            "Both cut-outs are search inputs and viewing aids only. Every forensic module in this "
            "report analyses the original uploaded bytes, never these derived images."
        ),
    }


# ---------------------------------------------------------------------------
# The person prior
# ---------------------------------------------------------------------------
def _person_prior(shape: tuple[int, int], faces: list[dict]) -> np.ndarray:
    """A filled silhouette of where the people in this frame probably are.

    Shrunk until it leaves a real background margin. Without that margin
    GrabCut has nothing to fit a background colour model to, and it responds by
    calling nearly the whole frame foreground - which is the single biggest
    cause of a useless split.
    """
    h, w = shape
    prior = np.zeros((h, w), np.uint8)
    for shrink in _PRIOR_SHRINK_STEPS:
        prior = np.zeros((h, w), np.uint8)
        for face in faces:
            _draw_person(prior, face, w, h, shrink)
        if prior.mean() / 255.0 <= _MAX_PRIOR_COVER:
            return prior
    return prior


def _draw_person(canvas: np.ndarray, face: dict, w: int, h: int, shrink: float) -> None:
    """Head ellipse + shoulder/torso polygon for one face box.

    `shrink` pulls the body in vertically and, less aggressively, horizontally:
    a close-up portrait needs the torso trimmed hard before it stops covering
    the frame, but narrowing the shoulders to nothing would cut the person in
    half, so width shrinks at less than half the rate.
    """
    fx, fy, fw, fh = face["box"]
    cx, cy = fx + fw / 2.0, fy + fh / 2.0
    chin = fy + fh
    wide = 0.55 + 0.45 * shrink   # width shrinks slower than height

    ax, ay = max(2, int(_HEAD_W * fw)), max(2, int(_HEAD_H * fh))
    cv2.ellipse(canvas, (int(cx), int(cy)), (ax, ay), 0, 0, 360, 255, -1)

    neck = _NECK_W * fw * wide
    shoulder = _SHOULDER_W * fw * wide
    torso = _TORSO_W * fw * wide
    shoulder_y = chin + _SHOULDER_DROP * fh * shrink
    bottom_y = chin + _TORSO_BELOW * fh * shrink
    if bottom_y >= _SNAP_TO_BOTTOM * h:
        bottom_y = h

    body = np.array([
        [cx - neck, chin],
        [cx - shoulder, shoulder_y],
        [cx - torso, bottom_y],
        [cx + torso, bottom_y],
        [cx + shoulder, shoulder_y],
        [cx + neck, chin],
    ], dtype=np.float32)
    body[:, 0] = np.clip(body[:, 0], 0, w - 1)
    body[:, 1] = np.clip(body[:, 1], 0, h - 1)
    cv2.fillPoly(canvas, [body.astype(np.int32)], 255)


def _certain_core(shape: tuple[int, int], faces: list[dict]) -> np.ndarray:
    """Pixels that are the person beyond argument, used as GC_FGD.

    The inner face ellipse, well inside the detector's box so its edge - which
    is usually hair against background - stays out of the foreground colour
    model. A chest patch is added when the body is comfortably in frame,
    because clothing is the colour GrabCut most often gets wrong: with no
    clothing sample it classifies the torso as background and the subject
    cut-out comes back as a floating head.
    """
    h, w = shape
    core = np.zeros((h, w), np.uint8)
    for face in faces:
        fx, fy, fw, fh = face["box"]
        cx, cy = fx + fw / 2.0, fy + fh / 2.0
        cv2.ellipse(core, (int(cx), int(cy + 0.05 * fh)),
                    (max(2, int(0.34 * fw)), max(2, int(0.40 * fh))), 0, 0, 360, 255, -1)

        chin = fy + fh
        if chin + 1.5 * fh < h:
            y0, y1 = int(chin + 0.9 * fh), int(chin + 1.4 * fh)
            x0, x1 = int(cx - 0.26 * fw), int(cx + 0.26 * fw)
            x0, x1 = max(0, x0), min(w, x1)
            if x1 > x0 and y1 > y0:
                core[y0:y1, x0:x1] = 255
    return core


def _seed_from_prior(shape: tuple[int, int], prior: np.ndarray,
                     core: np.ndarray) -> np.ndarray:
    """Four labels for GrabCut: certain foreground, probable foreground,
    probable background, certain background."""
    h, w = shape
    gc = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    gc[prior > 0] = cv2.GC_PR_FGD

    # Anything well clear of the silhouette is certainly background. The band
    # between the two is left probable, so the solver owns the boundary.
    k = max(3, (int(0.08 * min(h, w))) | 1)
    reach = cv2.dilate(prior, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    gc[reach == 0] = cv2.GC_BGD

    # The outer band of a photo is usually background, so claiming it sharpens
    # the background colour model. Where the silhouette itself reaches the edge
    # it is not: a standing subject is cut off by the frame, and stamping that
    # band would slice their shoulders off and leave them in the background
    # plate. So the stamp applies only outside the silhouette.
    edge = max(2, int(0.02 * min(h, w)))
    border = np.zeros((h, w), bool)
    border[:edge, :] = border[-edge:, :] = True
    border[:, :edge] = border[:, -edge:] = True
    gc[border & (core == 0) & (prior == 0)] = cv2.GC_BGD

    gc[core > 0] = cv2.GC_FGD
    return gc


# ---------------------------------------------------------------------------
# Solving
# ---------------------------------------------------------------------------
def _grabcut(bgr: np.ndarray, gc: np.ndarray, iters: int) -> np.ndarray | None:
    """Runs GrabCut in mask mode, returning None when the seeds are unusable.

    GrabCut needs at least one background and one foreground pixel to fit its
    two colour models, and it reports their absence as a hard assertion rather
    than a return code - so the seeds are checked before they go in.
    """
    if not (np.isin(gc, (cv2.GC_BGD, cv2.GC_PR_BGD)).any()
            and np.isin(gc, (cv2.GC_FGD, cv2.GC_PR_FGD)).any()):
        logger.info("GrabCut seeds covered only one class - falling back.")
        return None

    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(bgr, gc, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    except cv2.error as exc:
        logger.info("GrabCut (mask mode) declined these seeds: %s", exc)
        return None
    return _binary(gc)


def _refine(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """A second GrabCut re-seeded from the first pass's own result.

    The first pass answers "roughly where is the person"; seeding a trimap from
    it - eroded core certain, the band around the edge unknown, everything
    beyond it background - lets the second pass answer "exactly where is the
    edge", which is the part a viewer judges the cut on.
    """
    h, w = mask.shape
    k = max(3, (min(h, w) // 40) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))

    gc = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    gc[mask > 0] = cv2.GC_PR_FGD
    gc[cv2.dilate(mask, kernel) == 0] = cv2.GC_BGD
    gc[cv2.erode(mask, kernel) > 0] = cv2.GC_FGD

    refined = _grabcut(bgr, gc, _REFINE_ITERS)
    return refined if refined is not None and refined.any() else mask


def _grabcut_from_saliency(bgr: np.ndarray) -> tuple[np.ndarray | None, str]:
    """No face: put the initial rectangle where the image is actually salient.

    A centre rectangle is the usual assumption and it is wrong whenever the
    subject is off-centre, which for a photograph someone bothered to compose
    is most of the time.
    """
    rect, source = _salient_rect(bgr)
    gc = np.zeros(bgr.shape[:2], np.uint8)
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(bgr, gc, rect, bgd, fgd, _GRABCUT_ITERS, cv2.GC_INIT_WITH_RECT)
    except cv2.error as exc:
        logger.info("GrabCut (rect mode) declined these seeds: %s", exc)
        return None, source
    return _binary(gc), source


def _salient_rect(bgr: np.ndarray) -> tuple[tuple[int, int, int, int], str]:
    """Spectral-residual saliency, in NumPy - no extra dependency.

    The log-amplitude spectrum of a natural image is close to a smooth curve;
    what departs from it is what stands out. Suppressing the smooth part and
    inverting gives a coarse saliency map, which is enough to place a
    rectangle. Falls back to a centre inset whenever the map is degenerate.

    The rectangle is taken as the central mass of that map - the span holding
    the middle 80% of the saliency on each axis - rather than the bounding box
    of a thresholded blob. A spectral residual responds to edges, so a large
    evenly-coloured object shows up as an outline, and thresholding it tends to
    return whichever fragment of that outline was strongest. GrabCut treats
    everything outside its rectangle as hard background, so a rectangle on one
    edge of the object loses the rest of it permanently; the mass span cannot
    fail that way.
    """
    h, w = bgr.shape[:2]
    inset_x, inset_y = max(1, int(0.10 * w)), max(1, int(0.10 * h))
    centre = (inset_x, inset_y, max(8, w - 2 * inset_x), max(8, h - 2 * inset_y))
    if w < 32 or h < 32:
        return centre, "centre"

    try:
        gray = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (96, 96),
                          interpolation=cv2.INTER_AREA).astype(np.float32)
        spectrum = np.fft.fft2(gray)
        log_amp = np.log(np.abs(spectrum) + 1e-8)
        residual = log_amp - cv2.blur(log_amp, (3, 3))
        sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * np.angle(spectrum)))) ** 2
        sal = cv2.GaussianBlur(sal.astype(np.float32), (9, 9), 2.5)
        sal = cv2.resize(sal, (w, h), interpolation=cv2.INTER_CUBIC)

        # Subtracting the median leaves only what rises above the frame's own
        # noise floor, so an image with nothing salient integrates to nothing
        # and falls through to the centre inset.
        sal = np.clip(sal - float(np.median(sal)), 0.0, None)
        cols, rows = sal.sum(axis=0), sal.sum(axis=1)
        if cols.sum() <= 0 or rows.sum() <= 0:
            return centre, "centre"

        x0, x1 = _mass_span(cols)
        y0, y1 = _mass_span(rows)

        pad_x, pad_y = int(0.10 * (x1 - x0)), int(0.10 * (y1 - y0))
        # The rectangle must leave some frame behind or GrabCut has no
        # background to model.
        margin_x, margin_y = max(1, int(0.03 * w)), max(1, int(0.03 * h))
        x0, y0 = max(margin_x, x0 - pad_x), max(margin_y, y0 - pad_y)
        x1, y1 = min(w - margin_x, x1 + pad_x), min(h - margin_y, y1 + pad_y)

        if x1 - x0 < 8 or y1 - y0 < 8:
            return centre, "centre"
        if not 0.02 <= ((x1 - x0) * (y1 - y0)) / float(h * w) <= 0.88:
            return centre, "centre"
        return (x0, y0, x1 - x0, y1 - y0), "saliency-placed"
    except Exception as exc:  # noqa: BLE001
        logger.info("Saliency rectangle failed (%s) - using a centre inset.", exc)
        return centre, "centre"


def _mass_span(profile: np.ndarray, lo: float = 0.10, hi: float = 0.90) -> tuple[int, int]:
    """The index range holding the middle band of a 1-D saliency profile."""
    cumulative = np.cumsum(profile) / profile.sum()
    a = int(np.searchsorted(cumulative, lo))
    b = int(np.searchsorted(cumulative, hi))
    return a, max(a + 1, b)


def _binary(gc: np.ndarray) -> np.ndarray:
    return np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)


def _upscale(mask_small: np.ndarray, width: int, height: int) -> np.ndarray:
    """Linear rather than nearest, then re-thresholded: nearest-neighbour
    upscaling bakes the small mask's staircase into the full-size one, and the
    matte then has a jagged edge to follow."""
    up = cv2.resize(mask_small, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.where(up >= 128, 255, 0).astype(np.uint8)


# ---------------------------------------------------------------------------
# Mask clean-up
# ---------------------------------------------------------------------------
def _tidy(mask: np.ndarray, faces: list[dict]) -> np.ndarray:
    """Closes pin-holes, drops speckle, fills interior gaps and keeps only the
    components that are actually the subject."""
    h, w = mask.shape
    k = max(3, (min(h, w) // 160) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = _fill_holes(mask)
    return _keep_subject_components(mask, faces)


def _fill_holes(mask: np.ndarray) -> np.ndarray:
    """Flood-fills the background from outside the frame; whatever the flood
    cannot reach is an interior hole - a gap between an arm and the body, a
    patch of shirt the solver lost - and belongs to the subject."""
    h, w = mask.shape
    padded = cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    flood = np.zeros((h + 4, w + 4), np.uint8)
    cv2.floodFill(padded, flood, (0, 0), 255)
    holes = (padded[1:-1, 1:-1] == 0).astype(np.uint8) * 255
    return cv2.bitwise_or(mask, holes)


def _keep_subject_components(mask: np.ndarray, faces: list[dict]) -> np.ndarray:
    """Keeps the blobs that contain a detected face, plus anything comparable
    in size, and discards the rest.

    GrabCut readily returns a few hundred stray pixels of similarly-coloured
    background. Dropping them by area alone also drops a genuinely small
    subject, so the anchor is the face: the component under a face box is the
    person, whatever its size.
    """
    h, w = mask.shape
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1:
        return mask

    areas = stats[1:, cv2.CC_STAT_AREA]
    keep: set[int] = set()

    for face in faces:
        fx, fy, fw, fh = face["box"]
        patch = labels[max(0, fy):fy + fh, max(0, fx):fx + fw]
        hit = patch[patch > 0]
        if hit.size:
            ids, counts = np.unique(hit, return_counts=True)
            keep.add(int(ids[int(np.argmax(counts))]))

    if not keep:
        keep.add(1 + int(np.argmax(areas)))

    # An arm or a shoulder the solver separated from the body is worth keeping;
    # a caption bar at the other end of a screenshot is not. Every genuinely
    # separate person already has their own face anchoring their own component,
    # so the only thing this rule has to recover is a detached piece of someone
    # already kept - which means near them. Size alone is not the test: on a
    # screenshot the UI chrome is both large and plainly not the subject.
    anchored = np.zeros_like(mask)
    for i in keep:
        anchored[labels == i] = 255
    reach = max(3, (int(0.06 * min(h, w))) | 1)
    near = cv2.dilate(anchored, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (reach, reach)))

    floor = 0.004 * h * w
    for i in range(1, count):
        if i in keep or stats[i, cv2.CC_STAT_AREA] < floor:
            continue
        if np.any(near[labels == i]):
            keep.add(i)

    out = np.zeros_like(mask)
    for i in keep:
        out[labels == i] = 255
    return out if out.any() else mask


def _face_coverage(mask: np.ndarray, faces: list[dict]) -> float | None:
    """How much of the detected face area the mask actually claims. A subject
    mask that does not contain the face is wrong however plausible its size."""
    if not faces:
        return None
    inside = total = 0
    h, w = mask.shape
    for face in faces:
        fx, fy, fw, fh = face["box"]
        x0, y0 = max(0, fx), max(0, fy)
        x1, y1 = min(w, fx + fw), min(h, fy + fh)
        if x1 <= x0 or y1 <= y0:
            continue
        patch = mask[y0:y1, x0:x1]
        inside += int((patch > 0).sum())
        total += patch.size
    return (inside / total) if total else None


def _rescale_faces(faces: list[dict], scale: float, width: int, height: int) -> list[dict]:
    """Face boxes from the solver's small copy, mapped onto the working frame."""
    if not faces or not scale:
        return []
    inv = 1.0 / scale
    out = []
    for face in faces:
        fx, fy, fw, fh = face["box"]
        x, y = int(fx * inv), int(fy * inv)
        bw, bh = int(fw * inv), int(fh * inv)
        x, y = max(0, min(x, width - 1)), max(0, min(y, height - 1))
        bw, bh = max(1, min(bw, width - x)), max(1, min(bh, height - y))
        out.append({**face, "box": (x, y, bw, bh)})
    return out


# ---------------------------------------------------------------------------
# Matting
# ---------------------------------------------------------------------------
def _guided_filter(guide: np.ndarray, src: np.ndarray, radius: int, eps: float) -> np.ndarray:
    """He et al.'s guided filter, in six box filters.

    Used here as an edge-aware smoother for the alpha: within a window the
    output is a linear function of the guide image, so the alpha ramp lands on
    the image's own edge - a hair boundary, a shoulder against a wall - rather
    than on the mask's polygon. opencv-contrib's ximgproc has this, but the
    project runs on opencv-python-headless, and it is short enough to carry.
    """
    k = (radius, radius)
    mean_i = cv2.boxFilter(guide, cv2.CV_32F, k)
    mean_p = cv2.boxFilter(src, cv2.CV_32F, k)
    corr_i = cv2.boxFilter(guide * guide, cv2.CV_32F, k)
    corr_ip = cv2.boxFilter(guide * src, cv2.CV_32F, k)

    var_i = corr_i - mean_i * mean_i
    cov_ip = corr_ip - mean_i * mean_p

    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    return cv2.boxFilter(a, cv2.CV_32F, k) * guide + cv2.boxFilter(b, cv2.CV_32F, k)


def _matte(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """A soft alpha from the hard mask, float 0..1 at working resolution.

    The interior stays fully opaque and everything beyond the edge band stays
    fully transparent; only the band between them is allowed to be partial, so
    the filter cannot quietly reintroduce background inside the subject.
    """
    h, w = mask.shape
    k = max(3, (min(h, w) // 150) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    inner, outer = cv2.erode(mask, kernel), cv2.dilate(mask, kernel)

    guide = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    radius = max(4, int(0.012 * min(h, w)))
    alpha = _guided_filter(guide, mask.astype(np.float32) / 255.0, radius, 1e-4)

    alpha = np.clip(alpha, 0.0, 1.0)
    alpha[inner > 0] = 1.0
    alpha[outer == 0] = 0.0
    return alpha


# ---------------------------------------------------------------------------
# Rendering the two cut-outs
# ---------------------------------------------------------------------------
def _cut_subject(bgr: np.ndarray, alpha: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Subject on white for the providers (several reject transparency and
    others composite alpha onto black, which changes what gets matched), plus
    an RGBA copy with real transparency for the reviewer to look at."""
    a = alpha[..., None]
    on_white = (bgr.astype(np.float32) * a + 255.0 * (1.0 - a)).astype(np.uint8)
    rgba = np.dstack([bgr, (alpha * 255.0).astype(np.uint8)])

    # Crop to the subject's bounding box (with a little air) so the cut-out is
    # mostly subject rather than a person adrift in a white field - it is what
    # the matcher sees that matters.
    ys, xs = np.where(alpha > 0.5)
    if ys.size:
        box = _pad_box((int(xs.min()), int(ys.min()),
                        int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)),
                       bgr.shape[1], bgr.shape[0], 0.06)
        if box:
            x, y, w, h = box
            on_white = on_white[y:y + h, x:x + w]
            rgba = rgba[y:y + h, x:x + w]
    return on_white, rgba


def _cut_background(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Paints the subject out rather than blanking it: a hard silhouette is
    itself a strong, meaningless visual feature that reverse search latches
    onto. Inpainting leaves a scene that still reads as the original place."""
    h, w = bgr.shape[:2]
    # Inpainting is the one genuinely expensive step here, and its output is a
    # search input - half resolution is invisible to a matcher.
    scale = min(1.0, 900 / max(h, w))
    if scale < 1.0:
        small = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        small_mask = cv2.resize(mask, (small.shape[1], small.shape[0]),
                                interpolation=cv2.INTER_NEAREST)
    else:
        small, small_mask = bgr, mask

    # Dilate so the subject's fringe pixels are repainted too, otherwise a thin
    # outline of the person survives and betrays the removal. The band is wider
    # than the matte's, because a halo of the subject's colour is exactly what
    # a reverse-image provider would match on.
    k = max(5, (min(small.shape[:2]) // 55) | 1)
    dilated = cv2.dilate(small_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    # Telea/Navier-Stokes inpainting is built for scratches: on a person-sized
    # hole it drags each border colour straight inwards and leaves a starburst
    # of streaks - itself a strong, meaningless feature for a matcher. A
    # push-pull fill blends the whole surround smoothly into the gap instead,
    # and a narrow Telea pass then only has to knit the seam.
    filled = _push_pull_fill(small, dilated)
    seam = cv2.subtract(dilated, cv2.erode(dilated, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (k, k))))
    return cv2.inpaint(filled, seam, 3, cv2.INPAINT_TELEA)


def _push_pull_fill(bgr: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """Fills `hole` (255 = unknown) from the known pixels around it.

    Push: build an image pyramid where each level is the known-weighted average
    of the level below, so colour flows into the hole from every side at once.
    Pull: rebuild from the coarsest level upwards, keeping known pixels exact
    and taking the smooth upsampled estimate wherever they are missing.
    """
    known = (hole == 0).astype(np.float32)
    img = bgr.astype(np.float32) * known[..., None]
    levels = [(img, known)]
    while min(levels[-1][1].shape[:2]) > 4:
        i, w = levels[-1]
        levels.append((cv2.pyrDown(i), cv2.pyrDown(w)))

    i, w = levels[-1]
    filled = i / np.maximum(w, 1e-6)[..., None]
    for i, w in reversed(levels[:-1]):
        up = cv2.pyrUp(filled, dstsize=(w.shape[1], w.shape[0]))
        colour = i / np.maximum(w, 1e-6)[..., None]
        a = np.clip(w, 0.0, 1.0)[..., None]
        filled = colour * a + up * (1.0 - a)

    out = np.where(known[..., None] > 0, bgr.astype(np.float32), filled)
    return np.clip(out, 0, 255).astype(np.uint8)


def _pad_box(box, width: int, height: int, pad: float):
    x, y, w, h = box
    px, py = int(pad * w), int(pad * h)
    x0, y0 = max(0, x - px), max(0, y - py)
    x1, y1 = min(width, x + w + px), min(height, y + h + py)
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def _store(bgr: np.ndarray, kind: str, case_id: int | None, label: str,
           rgba: np.ndarray | None = None) -> dict:
    """Writes the cut-out to the static directory and keeps its JPEG bytes in
    the return value, so the search providers are fed from memory instead of
    re-reading and re-encoding the file three times."""
    prefix = f"{case_id}_" if case_id else ""
    name = f"{prefix}{kind}_{uuid.uuid4().hex[:12]}"

    rgb = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    jpeg_bytes = buf.getvalue()
    (SEGMENT_DIR / f"{name}.jpg").write_bytes(jpeg_bytes)

    display_url = f"/static/segments/{name}.jpg"
    if rgba is not None:
        # The transparent version is what the panel shows; it makes the quality
        # of the cut obvious at a glance in a way a white matte does not.
        png = Image.fromarray(cv2.cvtColor(rgba, cv2.COLOR_BGRA2RGBA))
        png.save(SEGMENT_DIR / f"{name}.png", format="PNG", optimize=True)
        display_url = f"/static/segments/{name}.png"

    return {
        "label": label,
        "url": display_url,
        "search_image_url": f"/static/segments/{name}.jpg",
        "width": int(bgr.shape[1]),
        "height": int(bgr.shape[0]),
        "bytes": jpeg_bytes,   # stripped before the report is serialised
    }
