"""Screen original quantized JPEG AC coefficients for histogram pair equalization."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np


def _histograms(path: str) -> list[dict]:
    import jpeglib

    jpeg = jpeglib.read_dct(path)
    results = []
    for name in ("Y", "Cb", "Cr", "K"):
        plane = getattr(jpeg, name, None)
        if plane is None:
            continue
        bins = np.zeros(128, dtype=np.int64)
        nonzero = 0
        for start in range(0, len(plane), 32):
            ac = plane[start:start + 32].reshape(-1, 64)[:, 1:]
            nonzero += np.count_nonzero(ac)
            values = ac[(ac >= -64) & (ac <= 63)].astype(np.int32)
            bins += np.bincount(values + 64, minlength=128)
        results.append({"component": name, "nonzero_ac": int(nonzero), "bins": bins.tolist()})
    return results


def _assess_component(row: dict) -> dict:
    from scipy.stats import chi2

    result = {"component": row["component"], "nonzero_ac": row["nonzero_ac"]}
    if not row["nonzero_ac"]:
        return {**result, "status": "clear", "eligible_pairs": 0}
    counts = np.asarray(row["bins"], dtype=np.float64)
    # Ignore the central bins (zero and unit coefficients). Require populated
    # bins and compare within-pair equality to the adjacent pair boundaries.
    starts = np.r_[0:60:2, 66:126:2]
    left, right, following = counts[starts], counts[starts + 1], counts[starts + 2]
    keep = (left + right >= 20) & (right + following >= 20)
    pairs = int(keep.sum())
    result["eligible_pairs"] = pairs
    if pairs < 6:
        return {**result, "status": "limited"}
    left, right, following = left[keep], right[keep], following[keep]
    within = float(np.sum((left - right) ** 2 / (left + right)))
    boundary = float(np.sum((right - following) ** 2 / (right + following)))
    p_value = float(chi2.sf(within, pairs))
    review = p_value >= 0.95 and boundary > max(4 * within, 2 * pairs)
    return {**result, "status": "review" if review else "clear",
            "pair_test_p_value": round(p_value, 6)}


def scan(raw: bytes, width: int, height: int, max_megapixels: float) -> dict:
    if width * height > max_megapixels * 1_000_000:
        return {"status": "limited", "message": "The JPEG exceeds the configured coefficient-decoding pixel limit."}
    # The native decoder may exit the calling process on damaged input.
    # Run it in a bounded child and exchange only small coefficient histograms.
    try:
        with tempfile.TemporaryDirectory(prefix="iiads-jpeg-") as directory:
            path = Path(directory) / "input.jpg"
            path.write_bytes(raw)
            run = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve()), str(path)],
                cwd=directory, capture_output=True, timeout=25, check=True,
            )
        components = [_assess_component(row) for row in json.loads(run.stdout)]
        if not components:
            raise ValueError("empty coefficient data")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "unavailable", "message": "The JPEG coefficient reader could not finish."}
    statuses = {item["status"] for item in components}
    limited = [item["component"] for item in components if item["status"] == "limited"]
    tested = any(item["eligible_pairs"] >= 6 for item in components)
    status = "review" if "review" in statuses else "limited" if limited and not tested else "clear"
    if status == "review":
        message = "The JPEG coefficient histogram shows unusually even adjacent pairs. This statistical pattern merits review."
    elif status == "limited":
        message = "The JPEG coefficients were decoded. Some components have too few populated pairs for the statistical test."
    else:
        message = "The decoded JPEG coefficients showed no supported pair-equalization indicator."
    if limited:
        message += " Insufficient samples in " + ", ".join(limited) + "."
    return {"status": status, "message": message, "coverage_complete": status != "limited",
            "limited_components": limited, "components": components}


if __name__ == "__main__":
    print(json.dumps(_histograms(sys.argv[1])))
