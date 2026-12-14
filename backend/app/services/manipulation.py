"""Bounded local screening for copy-move and noise inconsistencies.

These are measurements on image pixels, not a trained 'edited/not edited'
classifier. Natural repetition, texture, camera processing and recompression
can resemble edits. Missing coverage is never returned as a clean result.
"""
from __future__ import annotations

from collections import defaultdict
import time
from uuid import uuid4

import cv2
import numpy as np
from PIL import ImageDraw

from app.config import ELA_DIR
from app.services.imaging import load_rgb

_MAX_EDGE = 1024
_MAX_FEATURES = 1400
_DISCLAIMER = (
    "Local screening heuristics, not proof of editing or a calibrated accuracy score. "
    "Natural repetition, texture, depth of field and camera processing can cause similar signals. "
    "A negative result does not prove the image was never edited. Strong geometric transforms, "
    "recompression, uniform colour changes, low-detail content and small edits can evade these checks."
)


def _check(status: str, message: str, **details) -> dict:
    return {"status": status, "message": message, "regions": [], **details}


def _region(x0, y0, x1, y1, width, height, **details) -> dict:
    x0, y0 = max(0, float(x0)), max(0, float(y0))
    x1, y1 = min(float(width), float(x1)), min(float(height), float(y1))
    return {"x": round(x0 / width, 6), "y": round(y0 / height, 6),
            "width": round((x1 - x0) / width, 6), "height": round((y1 - y0) / height, 6), **details}


def _copy_move(gray: np.ndarray) -> dict:
    if min(gray.shape) < 48 or gray.min() == gray.max():
        return _check("limited", "The image is too narrow or uniform for spatial feature matching.", keypoints=0)
    # ORB is fast on high-contrast corners. SIFT supplies a second set of
    # scale- and rotation-aware features on images where ORB finds no clone.
    detectors = (
        ("ORB", cv2.ORB_create(nfeatures=_MAX_FEATURES, fastThreshold=15, edgeThreshold=20), cv2.NORM_HAMMING, 38),
        ("SIFT", cv2.SIFT_create(nfeatures=900, contrastThreshold=0.012), cv2.NORM_L2, 200),
    )
    best = None
    for name, detector, norm, distance_limit in detectors:
        keypoints, descriptors = detector.detectAndCompute(gray, None)
        # OpenCV may retain every feature tied at the requested cutoff.
        limit = 900 if name == "SIFT" else _MAX_FEATURES
        if len(keypoints) > limit:
            keep = sorted(range(len(keypoints)), key=lambda i: keypoints[i].response, reverse=True)[:limit]
            keypoints = [keypoints[i] for i in keep]
            descriptors = descriptors[keep]
        result = _match_features(gray.shape, keypoints, descriptors, norm, distance_limit)
        result["method"] = name
        if result["status"] == "review":
            return result
        if best is None or (result["status"] == "no_indicator", result["keypoints"]) > (
            best["status"] == "no_indicator", best["keypoints"]
        ):
            best = result
    return best


def _match_features(shape, keypoints, descriptors, norm, distance_limit) -> dict:
    height, width = shape
    count = len(keypoints)
    if descriptors is None or count < 16:
        return _check("limited", "Too few distinctive keypoints for reliable copy-move screening.", keypoints=count)
    min_separation = max(24, min(width, height) * 0.06)
    points = np.asarray([point.pt for point in keypoints], dtype=np.float32)
    mask = np.empty((count, count), np.uint8)
    for start in range(0, count, 64):
        block = points[start:start + 64]
        dx = block[:, None, 0] - points[:, 0]
        dy = block[:, None, 1] - points[:, 1]
        mask[start:start + len(block)] = dx * dx + dy * dy >= min_separation ** 2
    neighbors = cv2.BFMatcher(norm).knnMatch(descriptors, descriptors, k=2, mask=mask)
    buckets = defaultdict(list)
    used = set()
    geometric_matches = []
    for query_index, matches in enumerate(neighbors):
        if len(matches) < 2:
            continue
        best, runner_up = matches
        if best.distance > distance_limit or best.distance >= 0.72 * runner_up.distance:
            continue
        source, target = points[query_index], points[best.trainIdx]
        if tuple(source) > tuple(target):
            source, target = target, source
        pair = tuple(np.rint(np.concatenate((source, target)) / 4).astype(int))
        if pair in used:
            continue
        used.add(pair)
        geometric_matches.append((source, target))
        shift = target - source
        bucket = (round(float(shift[0]) / 12), round(float(shift[1]) / 12))
        buckets[bucket].append((source, target))
    # A candidate needs several distinctive correspondences with the same
    # displacement spread over a region, rather than isolated descriptor hits.
    for bucket in sorted(buckets, key=lambda key: len(buckets[key]), reverse=True)[:8]:
        candidates = [pair for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                      for pair in buckets.get((bucket[0] + dx, bucket[1] + dy), [])]
        if len(candidates) < 8:
            continue
        source = np.asarray([pair[0] for pair in candidates], dtype=np.float32)
        target = np.asarray([pair[1] for pair in candidates], dtype=np.float32)
        shifts = target - source
        displacement = np.median(shifts, axis=0)
        inliers = np.linalg.norm(shifts - displacement, axis=1) <= 4.5
        source, target = source[inliers], target[inliers]
        if len(source) < 8 or inliers.mean() < 0.65:
            continue
        if min(np.ptp(source, axis=0)) < 18 or min(np.ptp(target, axis=0)) < 18:
            continue
        if cv2.contourArea(cv2.convexHull(source)) < 600:
            continue
        regions = []
        for points, role in ((source, "candidate source"), (target, "candidate copy")):
            low, high = points.min(axis=0) - 14, points.max(axis=0) + 14
            regions.append(_region(low[0], low[1], high[0], high[1], width, height, role=role))
        return _check(
            "review", f"{len(source)} matching keypoint pairs share a consistent displacement. "
            "The marked regions may contain copied content; natural repeated patterns can also match.",
            keypoints=count, matched_pairs=len(source), regions=regions,
            displacement_pixels=[round(float(value), 1) for value in displacement],
        )
    affine_result = _affine_copy_move(geometric_matches, width, height, count)
    if affine_result:
        return affine_result
    if count < 60:
        return _check("limited", "Too few distinctive keypoints for a broad copy-move comparison.", keypoints=count)
    return _check("no_indicator", "No sufficiently supported translated, rotated, or rescaled copy-move pattern found in the working image.", keypoints=count)


def _affine_copy_move(matches: list[tuple[tuple[float, float], tuple[float, float]]],
                      width: int, height: int, keypoint_count: int) -> dict | None:
    """Find a supported copy-move transform when translation buckets miss it."""
    if len(matches) < 12:
        return None
    source = np.asarray([pair[0] for pair in matches], dtype=np.float32)
    target = np.asarray([pair[1] for pair in matches], dtype=np.float32)
    try:
        transform, mask = cv2.estimateAffinePartial2D(
            source, target, method=cv2.RANSAC, ransacReprojThreshold=4.0,
            maxIters=2000, confidence=0.99, refineIters=10,
        )
    except cv2.error:
        return None
    if transform is None or mask is None:
        return None
    inliers = mask.reshape(-1).astype(bool)
    if int(inliers.sum()) < 10 or float(inliers.mean()) < 0.60:
        return None
    source, target = source[inliers], target[inliers]
    # Exclude near-identity matches and tiny repetitive details that are common
    # in foliage, fabric, windows and other naturally repeated textures.
    if np.linalg.norm(source.mean(axis=0) - target.mean(axis=0)) < max(24, min(width, height) * 0.06):
        return None
    if min(np.ptp(source, axis=0)) < 18 or min(np.ptp(target, axis=0)) < 18:
        return None
    if (cv2.contourArea(cv2.convexHull(source)) < 600
            or cv2.contourArea(cv2.convexHull(target)) < 600):
        return None

    a, b = float(transform[0, 0]), float(transform[1, 0])
    scale = float(np.hypot(a, b))
    if not 0.5 <= scale <= 2.0:
        return None
    rotation = float(np.degrees(np.arctan2(b, a)))
    regions = []
    for points, role in ((source, "candidate source"), (target, "candidate copy")):
        low, high = points.min(axis=0) - 14, points.max(axis=0) + 14
        regions.append(_region(low[0], low[1], high[0], high[1], width, height, role=role))
    return _check(
        "review",
        f"{len(source)} matching keypoint pairs support a rotated or rescaled affine copy-move "
        "transform. The marked areas may contain copied content; repeated natural patterns can also match.",
        keypoints=keypoint_count, candidate_matches=len(matches),
        matched_pairs=len(source), regions=regions,
        transform_scale=round(scale, 3), transform_rotation_degrees=round(rotation, 1),
    )


def _noise(gray: np.ndarray, detected_format: str) -> dict:
    height, width = gray.shape
    if min(width, height) < 32 or gray.min() == gray.max():
        return _check("limited", "The image is too narrow or uniform to compare residual noise.", comparable_tiles=0)
    values = gray.astype(np.float32)
    # Strong edges are excluded: text and texture are not treated as noise.
    blur = cv2.GaussianBlur(values, (5, 5), 1.2)
    residual = values - blur
    lowpass = cv2.GaussianBlur(values, (0, 0), 2.0)
    dx = cv2.Sobel(lowpass, cv2.CV_32F, 1, 0, ksize=3) / 8
    dy = cv2.Sobel(lowpass, cv2.CV_32F, 0, 1, ksize=3) / 8
    edge_strength = cv2.magnitude(dx, dy)
    strong_edges = cv2.dilate((edge_strength > 3.0).astype(np.uint8), np.ones((5, 5), np.uint8))
    coarse = max(24, min(width, height) // 12)
    best = None
    for tile_side in (coarse, max(16, coarse // 2)):
        result = _noise_at_scale(values, residual, strong_edges, tile_side)
        result["tile_side"] = tile_side
        if result["status"] == "review":
            return result
        if best is None or best["status"] == "limited":
            best = result
    return best


def _noise_at_scale(values, residual, strong_edges, tile_side) -> dict:
    height, width = values.shape
    # Spread windows evenly to include the bottom and right edges without
    # adding a nearly identical extra window at either boundary.
    xs = np.linspace(0, width - tile_side, int(np.ceil(width / tile_side)), dtype=int)
    ys = np.linspace(0, height - tile_side, int(np.ceil(height / tile_side)), dtype=int)
    tiles = []
    for row, y in enumerate(ys):
        for col, x in enumerate(xs):
            area = np.s_[y:y + tile_side, x:x + tile_side]
            flat = strong_edges[area] == 0
            if flat.mean() < 0.8:
                continue
            samples = residual[area][flat]
            level = float(np.median(values[area][flat]))
            sigma = float(np.median(np.abs(samples - np.median(samples))) / 0.6745)
            # Keep near-zero residual tiles: a smooth pasted/painted canvas
            # layer can be just as inconsistent with the surrounding photo as
            # a noisy patch, and dropping it here hides that evidence.
            if not 20 < level < 235:
                continue
            tiles.append({"col": col, "row": row, "level": level, "sigma": sigma})
    if len(tiles) < 12:
        return _check("limited", "Too few comparable low-texture, non-clipped regions to assess noise consistency.", comparable_tiles=len(tiles))
    # Compare similar brightness only; noise changes naturally with exposure.
    candidates = []
    assessed_tiles = 0
    levels = np.array([tile["level"] for tile in tiles])
    sigmas = np.array([tile["sigma"] for tile in tiles])
    if np.max(sigmas) < 0.5:
        return _check("limited", "The residual noise is too weak for a meaningful comparison.", comparable_tiles=0)
    for tile in tiles:
        peers = sigmas[np.abs(levels - tile["level"]) <= 25]
        if len(peers) < 12:
            continue
        assessed_tiles += 1
        baseline = float(np.median(peers))
        spread = float(np.median(np.abs(np.asarray(peers) - baseline)))
        ratio = tile["sigma"] / max(baseline, 0.5)
        delta = abs(tile["sigma"] - baseline)
        # Require an absolute residual change, not a huge ratio to nearly zero.
        if (ratio >= 2.8 or ratio <= 0.35) and delta >= 1.5 and delta >= 6 * max(spread, 0.15):
            candidates.append({**tile, "ratio": ratio})
    # A composite can contain several patches with different noise profiles.
    # If each profile occupies a large share of the image, the global median
    # and MAD may hide the split. Also retain abrupt changes between adjacent
    # brightness-matched tiles as candidate layer boundaries.
    by_cell = {(tile["col"], tile["row"]): tile for tile in tiles}
    for (column, row), tile in by_cell.items():
        for neighbor_cell in ((column + 1, row), (column, row + 1)):
            neighbor = by_cell.get(neighbor_cell)
            if not neighbor or abs(neighbor["level"] - tile["level"]) > 25:
                continue
            low = min(tile["sigma"], neighbor["sigma"])
            high = max(tile["sigma"], neighbor["sigma"])
            if high - low >= 1.5 and high / max(low, 0.5) >= 2.8:
                candidates.extend((tile, neighbor))
    if candidates:
        mask = np.zeros((len(ys), len(xs)), np.uint8)
        for tile in candidates:
            cell = (tile["row"], tile["col"])
            mask[cell] = 1
        count, labels = cv2.connectedComponents(mask, connectivity=4)
        groups = []
        for label in range(1, count):
            rows, cols = np.nonzero(labels == label)
            # Isolated hot tiles are common even in unmodified photographs.
            if len(cols) >= 3:
                groups.append((rows, cols))
        if groups:
            regions = []
            for rows, cols in sorted(groups, key=lambda group: len(group[0]), reverse=True)[:4]:
                regions.append(_region(xs[cols.min()], ys[rows.min()],
                                       xs[cols.max()] + tile_side, ys[rows.max()] + tile_side,
                                       width, height, role="noise inconsistency"))
            return _check(
                "review",
                "Connected low-texture regions or adjacent areas have markedly different residual noise despite similar brightness. "
                "Compositing, retouching, camera processing or natural focus differences can cause this.",
                comparable_tiles=len(tiles), regions=regions,
            )
    if assessed_tiles < 12:
        return _check("limited", "Too few regions of comparable brightness for a meaningful noise comparison.",
                      comparable_tiles=assessed_tiles)
    return _check("no_indicator", "No strong connected noise outlier found among comparable low-texture regions. "
                  "Compression and camera denoising limit this screening test.", comparable_tiles=len(tiles))


def _summarize(checks: dict) -> dict:
    findings = [check["message"] for check in checks.values() if check["status"] == "review"]
    completed = sum(check["status"] in {"review", "no_indicator"} for check in checks.values())
    unavailable = sum(check["status"] == "unavailable" for check in checks.values())
    total = len(checks)
    if findings:
        status, label, message = "review", "Review recommended", "Review the image regions identified below."
    elif completed == total:
        status, label, message = "no_indicator", "No obvious editing indicator", "The completed checks found no supported editing pattern."
    elif unavailable == total:
        status, label, message = "unavailable", "Editing checks unavailable", "The editing analyzers could not run."
    else:
        status = "limited"
        label = "Partial editing coverage" if completed else "Limited editing coverage"
        message = f"{completed} of {total} editing checks completed. " + " ".join(
            check["message"] for check in checks.values() if check["status"] in {"unavailable", "limited"}
        )
    return {"available": bool(completed), "status": status, "label": label, "message": message,
            "coverage": {"completed": completed, "total": total, "unavailable": unavailable,
                         "limited": total - completed - unavailable}, "indicators": findings}


def include_jpeg_check(result: dict, ela: dict, execution_status: str) -> None:
    checks = result.get("checks")
    if not checks:
        return
    if execution_status == "unavailable":
        check = _check("unavailable", "The JPEG recompression check could not run.")
    elif not ela.get("counts_toward_risk"):
        check = _check("limited", ela.get("message") or "A native JPEG comparison was unavailable.")
    elif ela.get("suspicious_region_note"):
        check = _check("review", ela["suspicious_region_note"], regions=ela.get("suspicious_regions") or [])
    else:
        check = _check("no_indicator", "The JPEG check found no supported localized recompression outlier.")
    checks["jpeg_recompression"] = {**check, "title": "JPEG recompression", "preview_url": ela.get("heatmap_url")}
    result.update(_summarize(checks))


def analyze_manipulation(raw_bytes: bytes, detected_format: str) -> dict:
    started = time.perf_counter()
    image, scale = load_rgb(raw_bytes, _MAX_EDGE)
    width, height = image.size
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    checks = {}
    for name, analyze in (("clone_detection", lambda: _copy_move(gray)),
                          ("noise_analysis", lambda: _noise(gray, detected_format))):
        try:
            checks[name] = analyze()
        except (cv2.error, ValueError, TypeError):
            checks[name] = _check("unavailable", "The spatial analyzer could not complete this check.")
    summary = _summarize(checks)
    preview_url = None
    if summary["indicators"]:
        preview = image.copy()
        draw = ImageDraw.Draw(preview)
        for name, check in checks.items():
            colour = "#00ff88" if name == "clone_detection" else "#f4e111"
            for region in check["regions"]:
                x, y = int(region["x"] * width), int(region["y"] * height)
                right = min(width - 1, round((region["x"] + region["width"]) * width))
                bottom = min(height - 1, round((region["y"] + region["height"]) * height))
                draw.rectangle((x, y, right, bottom), outline=colour, width=3)
        name = f"editing_{uuid4().hex}.jpg"
        try:
            preview.save(ELA_DIR / name, "JPEG", quality=90)
            preview_url = f"/static/ela/{name}"
        except OSError:
            (ELA_DIR / name).unlink(missing_ok=True)
            summary["message"] += " The marked regions are listed by coordinate."
    return {**summary,
            "analysis_scale": round(float(scale), 4), "working_width": width, "working_height": height,
            "duration_ms": round((time.perf_counter() - started) * 1000), "checks": checks,
            "preview_url": preview_url, "disclaimer": _DISCLAIMER}
