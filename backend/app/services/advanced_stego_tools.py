"""Examiner-triggered steganography scans and Steghide password recovery.

The upload path already performs quick, bounded checks.  This module contains
the slower second pass: Aletheia/StegExpose and format-specific extractors,
plus an explicit StegSeek action.  Untrusted filenames, passwords and paths
never enter a shell command.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from app.config import (
    ALETHEIA_COMMAND,
    DEEP_STEGO_MAX_FILE_MB,
    DEEP_STEGO_SCAN_ENABLED,
    DEEP_STEGO_TIMEOUT_SECONDS,
    EXIFTOOL_COMMAND,
    OUTGUESS_COMMAND,
    STEGEXPOSE_JAR,
    STEGO_DIR,
    STEGO_PASSWORD_TIMEOUT_SECONDS,
    STEGO_WORDLIST_PATH,
    STEGO_CUSTOM_WORDLIST_MAX_MB,
    STEGSEEK_COMMAND,
    STRINGS_COMMAND,
)


_DEEP_FORMATS = {"JPEG", "PNG", "BMP"}
_STEGEXPOSE_FORMATS = {"PNG", "BMP"}
_STEGHIDE_FORMATS = {"JPEG", "BMP"}
_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "BMP": ".bmp"}
_MAX_OUTPUT = 64_000
_MAX_STRING_FINDINGS = 16
_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024
_DEEP_SCAN_LOCK = threading.BoundedSemaphore(1)
_PASSWORD_LOCK = threading.BoundedSemaphore(1)
_ALETHEIA_MODELS_JPEG = ("OutGuess", "Steghide", "nsF5", "J-UNIWARD")
_ALETHEIA_MODELS_BITMAP = ("LSBR", "LSBM", "HILL", "UNIWARD")
_ALETHEIA_VALUE = re.compile(
    r"(?<![\w.])(?:\[(?P<bracket>\d+(?:\.\d+)?)\]|(?P<plain>\d+(?:\.\d+)?))"
    r"(?:\s*\((?P<confidence>\d+(?:\.\d+)?)\))?"
)
_ORIGINAL_NAME = re.compile(r"Original filename:\s*[\"']?(.*?)[\"']?\.?\s*$", re.I | re.M)


class StegoToolBusy(RuntimeError):
    """A single-instance forensic worker is already occupied."""


def password_recovery_options(detected_format: str) -> dict:
    """Expose capabilities without running any scanner or returning server paths."""
    return {
        "supported": (detected_format or "").upper() in _STEGHIDE_FORMATS,
        "available": _resolve_command(STEGSEEK_COMMAND) is not None,
        "builtin_available": STEGO_WORDLIST_PATH.is_file() and STEGO_WORDLIST_PATH.stat().st_size > 0,
        "builtin_label": "RockYou default bulk dictionary" if STEGO_WORDLIST_PATH.name == "rockyou.txt" else "Server dictionary",
        "custom_max_mb": STEGO_CUSTOM_WORDLIST_MAX_MB,
    }


def run_deep_scan(
    image_path: Path,
    detected_format: str,
    existing: dict | None = None,
    *,
    case_id: int,
) -> dict:
    """Run the slow, format-aware scanners and return a JSON-safe summary."""
    detected_format = (detected_format or "").upper()
    if not DEEP_STEGO_SCAN_ENABLED:
        return {
            "status": "disabled",
            "summary": "Deep steganography scan is disabled on this deployment.",
            "tools": {},
            "cross_verification": _cross_verify(existing or {}, {}),
            "password_recovery_recommended": False,
        }
    if detected_format not in _DEEP_FORMATS:
        return {
            "status": "not_applicable",
            "summary": f"Deep scan currently supports JPEG, PNG and BMP, not {detected_format or 'this format'}.",
            "tools": {},
            "cross_verification": _cross_verify(existing or {}, {}),
            "password_recovery_recommended": False,
        }
    _check_input(image_path, DEEP_STEGO_MAX_FILE_MB)
    if not _DEEP_SCAN_LOCK.acquire(blocking=False):
        raise StegoToolBusy("Another deep steganography scan is already running. Try again shortly.")

    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="iiads-deep-stego-") as temp_name:
            root = Path(temp_name)
            scan_dir = root / "scan"
            scan_dir.mkdir()
            sample = scan_dir / f"evidence{_EXTENSIONS[detected_format]}"
            shutil.copyfile(image_path, sample)

            tools = {
                "aletheia": _scan_aletheia(sample, detected_format, root),
                "stegexpose": _scan_stegexpose(sample, detected_format, root),
                "steghide": _probe_steghide(sample, detected_format, root, case_id),
                "outguess": _probe_outguess(sample, detected_format, root, case_id),
                "f5": _probe_f5(sample, detected_format, root, case_id),
                "exiftool": _scan_exiftool(sample, root),
                "strings": _scan_strings(sample, root),
            }
    finally:
        _DEEP_SCAN_LOCK.release()

    applicable = [tool for tool in tools.values() if tool.get("applicable", True)]
    complete_states = {"completed", "not_applicable"}
    complete = bool(applicable) and all(tool.get("status") in complete_states for tool in applicable)
    cross = _cross_verify(existing or {}, tools)
    indicators = _friendly_indicators(tools)
    recommend = _password_recovery_recommended(detected_format, tools, existing or {})
    if indicators:
        summary = f"Deep scan found {len(indicators)} indication(s). Review the results below."
    elif complete:
        summary = "Deep scan found no supported hidden payload or matching statistical pattern."
    else:
        summary = "Deep scan completed with limited tool coverage; available results are shown."
    return {
        "status": "completed" if complete else "partial",
        "format": detected_format,
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "summary": summary,
        "indicators": indicators,
        "tools": tools,
        "cross_verification": cross,
        "password_recovery_recommended": recommend,
        "password_recovery_options": password_recovery_options(detected_format),
    }


def recover_steghide_password(
    image_path: Path,
    detected_format: str,
    wordlist_path: Path,
    *,
    wordlist_label: str,
    case_id: int,
) -> dict:
    """Try a supplied wordlist with StegSeek and retain only a recovered payload."""
    detected_format = (detected_format or "").upper()
    if detected_format not in _STEGHIDE_FORMATS:
        return _result(
            "StegSeek", "not_applicable",
            f"Password recovery applies to Steghide-compatible JPEG/BMP files, not {detected_format}.",
            applicable=False,
        ) | {"recovered": False, "wordlist": wordlist_label}
    _check_input(image_path, DEEP_STEGO_MAX_FILE_MB)
    if not wordlist_path.is_file() or wordlist_path.stat().st_size == 0:
        raise ValueError("The selected wordlist is missing or empty.")
    command = _resolve_command(STEGSEEK_COMMAND)
    if command is None:
        return _result(
            "StegSeek", "unavailable",
            "StegSeek is not installed in the backend container.",
        ) | {"recovered": False, "wordlist": wordlist_label}
    if not _PASSWORD_LOCK.acquire(blocking=False):
        raise StegoToolBusy("Another password recovery job is already running. Try again shortly.")

    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="iiads-stegseek-") as temp_name:
            root = Path(temp_name)
            sample = root / f"evidence{_EXTENSIONS[detected_format]}"
            output = root / "recovered.bin"
            shutil.copyfile(image_path, sample)
            run = _run(
                [
                    command, "--crack", "-sf", str(sample), "-wl", str(wordlist_path),
                    "-xf", str(output), "-f", "--accessible", "-t", "2",
                ],
                root,
                timeout=STEGO_PASSWORD_TIMEOUT_SECONDS,
            )
            found = (
                not run["timed_out"] and not run["error"] and run["returncode"] == 0
                and output.is_file() and 0 < output.stat().st_size <= _MAX_ARTIFACT_BYTES
            )
            if found:
                data = output.read_bytes()
                artifact_name = f"stego_payload_{case_id}_{uuid4().hex}.bin"
                artifact_path = STEGO_DIR / artifact_name
                artifact_path.write_bytes(data)
                original_name = _match_group(_ORIGINAL_NAME, run["output"])
                return {
                    "engine": "StegSeek",
                    "available": True,
                    "applicable": True,
                    "status": "recovered",
                    "outcome": "payload_recovered",
                    "recovered": True,
                    "wordlist": wordlist_label,
                    "original_filename": original_name,
                    "artifact_url": f"/static/stego/{artifact_name}",
                    "artifact_name": original_name or "recovered-payload.bin",
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "text_preview": _text_preview(data),
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                    "message": "Password matched and the hidden payload was recovered.",
                }
    finally:
        _PASSWORD_LOCK.release()

    if run["timed_out"]:
        status = "timed_out"
        message = "Password recovery reached its time limit before finding a match."
    elif run["error"]:
        status = "error"
        message = f"StegSeek could not start: {run['error']}"
    elif run["returncode"] != 0 and "could not find a valid passphrase" not in run["output"].lower():
        status = "error"
        message = "StegSeek failed before completing password recovery. No payload was confirmed."
    else:
        status = "not_found"
        message = "No matching Steghide password was found in the selected wordlist."
    return {
        "engine": "StegSeek",
        "available": True,
        "applicable": True,
        "status": status,
        "outcome": "no_payload",
        "recovered": False,
        "wordlist": wordlist_label,
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "message": message,
    }


def parse_aletheia_output(output: str, detected_format: str) -> dict:
    """Parse the single-image row printed by Aletheia ``auto``."""
    detected_format = detected_format.upper()
    names = _ALETHEIA_MODELS_JPEG if detected_format == "JPEG" else _ALETHEIA_MODELS_BITMAP
    for line in output.splitlines():
        pairs = [
            (match.group("bracket") or match.group("plain"), match.group("confidence") or "0")
            for match in _ALETHEIA_VALUE.finditer(line)
        ]
        if len(pairs) < len(names):
            continue
        values = pairs[-len(names):]
        return {
            name: {"probability": float(prob), "confidence": float(conf)}
            for name, (prob, conf) in zip(names, values, strict=True)
        }
    return {}


def parse_stegexpose_csv(csv_text: str) -> dict:
    """Read StegExpose's report while tolerating its leading blank row."""
    rows = [row for row in csv.reader(csv_text.splitlines()) if row]
    for row in rows:
        if len(row) < 8 or row[0].strip().lower() == "file name":
            continue
        try:
            score = float(row[-1])
        except (TypeError, ValueError):
            continue
        return {
            "filename": row[0].strip(),
            "suspicious": row[1].strip().lower() == "true",
            "estimated_payload_bytes": _safe_int(row[2]),
            "primary_sets": _safe_float(row[3]),
            "chi_square": _safe_float(row[4]),
            "sample_pairs": _safe_float(row[5]),
            "rs_analysis": _safe_float(row[6]),
            "score": score,
        }
    return {}


def _scan_aletheia(sample: Path, detected_format: str, root: Path) -> dict:
    command = _resolve_command(ALETHEIA_COMMAND)
    worker = Path("/opt/aletheia/bin/python")
    if command is None and detected_format == "JPEG" and worker.is_file():
        run = _run([str(worker), str(Path(__file__).resolve().with_name("aletheia_jpeg_worker.py")), str(sample)],
                   root, timeout=DEEP_STEGO_TIMEOUT_SECONDS,
                   extra_env={"TF_CPP_MIN_LOG_LEVEL": "3", "TF_NUM_INTRAOP_THREADS": "2",
                              "TF_NUM_INTEROP_THREADS": "1"})
        match = re.search(r"^MODEL_SCORE=(0\.\d+|1\.0+)$", run["output"], re.MULTILINE)
        if run["timed_out"]:
            return _result("Aletheia", "timed_out", "JPEG model exceeded the deep-scan time limit.")
        if run["returncode"] == 0 and "UNSUPPORTED" in run["output"]:
            return _result("Aletheia", "not_applicable", "The model requires a color JPEG of at least 512 by 512 pixels.")
        if run["returncode"] != 0 or not match:
            return _result("Aletheia", "error", "The JPEG model could not complete inference.")
        score = float(match[1])
        review = score > 0.5
        return {"engine": "Aletheia", "available": True, "applicable": True,
                "status": "completed", "outcome": "review" if review else "no_indicator",
                "models": {"Steghide": {"probability": score}}, "duration_ms": run["duration_ms"],
                "message": "The central 512-pixel patch " + (
                    "shows a statistical Steghide indicator. No payload is established by this model."
                    if review else "shows no Steghide model indicator.")}
    if command is None:
        return _result("Aletheia", "unavailable", "Aletheia full models are not installed.")
    run = _run(
        # Aletheia's documented `auto` command consumes a directory.  Keep the
        # one uploaded image isolated in that directory so the output contains
        # one deterministic row and cannot scan unrelated files.
        [command, "auto", str(sample.parent), "CPU"],
        root,
        timeout=DEEP_STEGO_TIMEOUT_SECONDS,
        extra_env={"CUDA_VISIBLE_DEVICES": "", "TF_CPP_MIN_LOG_LEVEL": "3"},
    )
    models = parse_aletheia_output(run["output"], detected_format)
    suspicious = [name for name, values in models.items() if values["probability"] > 0.5]
    if run["timed_out"]:
        return _result("Aletheia", "timed_out", "Aletheia reached the deep-scan time limit.") | {
            "models": models, "duration_ms": run["duration_ms"], "outcome": "limited",
        }
    if run["error"] or run["returncode"] != 0 or not models:
        detail = run["error"] or "Aletheia returned no parseable model result."
        return _result("Aletheia", "error", detail) | {
            "models": models, "duration_ms": run["duration_ms"], "outcome": "limited",
        }
    return {
        "engine": "Aletheia",
        "available": True,
        "applicable": True,
        "status": "completed",
        "outcome": "suspicious" if suspicious else "no_indicator",
        "suspicious": bool(suspicious),
        "models": models,
        "finding_count": len(suspicious),
        "findings": [f"{name} pattern" for name in suspicious],
        "duration_ms": run["duration_ms"],
        "message": (
            "Aletheia found a statistical pattern matching: " + ", ".join(suspicious) + "."
            if suspicious else "Aletheia models found no score above the decision threshold."
        ),
    }


def _scan_stegexpose(sample: Path, detected_format: str, root: Path) -> dict:
    if detected_format not in _STEGEXPOSE_FORMATS:
        return _result(
            "StegExpose", "not_applicable",
            "StegExpose is for lossless PNG/BMP LSB analysis, not JPEG.",
            applicable=False,
        )
    java = _resolve_command("java")
    if java is None or not STEGEXPOSE_JAR.is_file():
        return _result("StegExpose", "unavailable", "StegExpose or Java is not installed.")
    csv_path = root / "stegexpose.csv"
    run = _run(
        [java, "-jar", str(STEGEXPOSE_JAR), str(sample.parent), "default", "0.2", str(csv_path)],
        root,
        timeout=min(DEEP_STEGO_TIMEOUT_SECONDS, 120.0),
    )
    parsed = parse_stegexpose_csv(csv_path.read_text("utf-8", errors="replace")) if csv_path.is_file() else {}
    if run["timed_out"]:
        return _result("StegExpose", "timed_out", "StegExpose reached its time limit.") | {
            "duration_ms": run["duration_ms"], "outcome": "limited",
        }
    if run["error"] or run["returncode"] != 0 or not parsed:
        return _result(
            "StegExpose", "error", run["error"] or "StegExpose returned no result."
        ) | {"duration_ms": run["duration_ms"], "outcome": "limited"}
    suspicious = bool(parsed["suspicious"])
    return {
        "engine": "StegExpose",
        "available": True,
        "applicable": True,
        "status": "completed",
        "outcome": "suspicious" if suspicious else "no_indicator",
        "suspicious": suspicious,
        "score": parsed["score"],
        "estimated_payload_bytes": parsed["estimated_payload_bytes"],
        "detectors": {key: parsed[key] for key in ("primary_sets", "chi_square", "sample_pairs", "rs_analysis")},
        "finding_count": 1 if suspicious else 0,
        "duration_ms": run["duration_ms"],
        "message": (
            f"StegExpose LSB score {parsed['score']:.3f} is above its 0.20 threshold."
            if suspicious else f"StegExpose LSB score {parsed['score']:.3f} is below its 0.20 threshold."
        ),
    }


def _probe_steghide(sample: Path, detected_format: str, root: Path, case_id: int) -> dict:
    if detected_format not in _STEGHIDE_FORMATS:
        return _result("Steghide", "not_applicable", "Steghide extraction applies to JPEG/BMP.", applicable=False)
    command = _resolve_command("steghide")
    if command is None:
        return _result("Steghide", "unavailable", "Steghide is not installed.")
    output = root / "steghide-empty-pass.bin"
    run = _run(
        [command, "extract", "-sf", str(sample), "-xf", str(output), "-p", "", "-f"],
        root,
        timeout=30.0,
    )
    failure = _execution_failure("Steghide", run)
    if failure:
        return failure
    recovered = run["returncode"] == 0 and output.is_file() and 0 < output.stat().st_size <= _MAX_ARTIFACT_BYTES
    if recovered:
        artifact = _persist_artifact(output, case_id, "steghide")
        return {
            "engine": "Steghide", "available": True, "applicable": True,
            "status": "completed", "outcome": "payload_recovered", "suspicious": True,
            "finding_count": 1, "duration_ms": run["duration_ms"],
            "message": "Steghide recovered a payload using an empty passphrase.",
            **artifact,
        }
    return {
        "engine": "Steghide", "available": True, "applicable": True,
        "status": "completed", "outcome": "no_payload", "suspicious": False,
        "finding_count": 0, "duration_ms": run["duration_ms"],
        "password_possible": "passphrase" in run["output"].lower(),
        "message": "No payload was recovered with an empty Steghide passphrase.",
    }


def _probe_outguess(sample: Path, detected_format: str, root: Path, case_id: int) -> dict:
    if detected_format != "JPEG":
        return _result("OutGuess", "not_applicable", "OutGuess extraction is routed to JPEG.", applicable=False)
    command = _resolve_command(OUTGUESS_COMMAND)
    if command is None:
        return _result("OutGuess", "unavailable", "OutGuess is not installed.")
    output = root / "outguess-empty-key.bin"
    run = _run([command, "-r", str(sample), str(output)], root, timeout=30.0)
    failure = _execution_failure("OutGuess", run)
    if failure:
        return failure
    candidate = run["returncode"] == 0 and output.is_file() and 0 < output.stat().st_size <= _MAX_ARTIFACT_BYTES
    artifact = _persist_artifact(output, case_id, "outguess") if candidate else {}
    return {
        "engine": "OutGuess", "available": True, "applicable": True,
        "status": "completed" if not run["timed_out"] else "timed_out",
        "outcome": "review" if candidate else "no_payload",
        "suspicious": False, "review": candidate,
        "finding_count": 1 if candidate else 0, "duration_ms": run["duration_ms"],
        "message": (
            "OutGuess produced an empty-key extraction candidate; validate it before treating it as payload."
            if candidate else "OutGuess recovered no payload with an empty key."
        ),
        **artifact,
    }


def _probe_f5(sample: Path, detected_format: str, root: Path, case_id: int) -> dict:
    if detected_format != "JPEG":
        return _result("F5 extractor", "not_applicable", "F5 extraction is routed to JPEG.", applicable=False)
    java = _resolve_command("java")
    candidates = [
        Path("/opt/aletheia/aletheia-cache/F5"),
        Path("/usr/local/share/aletheia/aletheia-cache/F5"),
    ]
    f5_dir = next((path for path in candidates if (path / "Extract.class").is_file()), None)
    if java is None or f5_dir is None:
        return _result(
            "F5 extractor", "unavailable",
            "F5 extraction helper is not installed. The nsF5 statistical check also requires the separate Aletheia model bundle.",
        )
    output = root / "f5-empty-key.bin"
    run = _run(
        [java, "-cp", str(f5_dir), "Extract", "-p", "", "-e", str(output), str(sample)],
        root,
        timeout=45.0,
    )
    failure = _execution_failure("F5 extractor", run, require_zero=True)
    if failure:
        return failure
    candidate = output.is_file() and 0 < output.stat().st_size <= _MAX_ARTIFACT_BYTES
    artifact = _persist_artifact(output, case_id, "f5") if candidate else {}
    return {
        "engine": "F5 extractor", "available": True, "applicable": True,
        "status": "completed" if not run["timed_out"] else "timed_out",
        "outcome": "review" if candidate else "no_payload", "review": candidate,
        "suspicious": False, "finding_count": 1 if candidate else 0,
        "duration_ms": run["duration_ms"],
        "message": (
            "F5 produced an empty-password extraction candidate; validate it before treating it as payload."
            if candidate else "F5 recovered no payload with an empty password."
        ),
        **artifact,
    }


def _scan_exiftool(sample: Path, root: Path) -> dict:
    command = _resolve_command(EXIFTOOL_COMMAND)
    if command is None:
        return _result("ExifTool", "unavailable", "ExifTool is not installed.")
    run = _run([command, "-j", "-G1", "-s", str(sample)], root, timeout=30.0)
    failure = _execution_failure("ExifTool", run, require_zero=True)
    if failure:
        return failure
    findings = []
    try:
        metadata = json.loads(run["output"])[0]
    except (ValueError, IndexError, TypeError):
        metadata = {}
    for key, value in metadata.items():
        key_lower = key.lower()
        if not any(marker in key_lower for marker in ("comment", "description", "keyword")):
            continue
        text = str(value).strip()
        if text:
            findings.append({"field": key[:120], "value": text[:500]})
        if len(findings) >= 12:
            break
    return {
        "engine": "ExifTool", "available": True, "applicable": True,
        "status": "completed" if not run["error"] else "error",
        "outcome": "review" if findings else "no_indicator", "review": bool(findings),
        "suspicious": False, "finding_count": len(findings), "findings": findings,
        "duration_ms": run["duration_ms"],
        "message": (
            "ExifTool found text-bearing metadata fields for review."
            if findings else "ExifTool found no text-bearing metadata field requiring review."
        ),
    }


def _scan_strings(sample: Path, root: Path) -> dict:
    command = _resolve_command(STRINGS_COMMAND)
    if command is None:
        return _result("Strings", "unavailable", "The strings utility is not installed.")
    run = _run([command, "-a", "-n", "10", str(sample)], root, timeout=30.0)
    failure = _execution_failure("Strings", run, require_zero=True)
    if failure:
        return failure
    common = ("jfif", "exif", "photoshop", "icc_profile", "http://ns.adobe.com")
    values = []
    for raw in run["output"].splitlines():
        value = raw.strip()
        if len(value) < 10 or any(marker in value.lower() for marker in common):
            continue
        if value not in values:
            values.append(value[:300])
        if len(values) >= _MAX_STRING_FINDINGS:
            break
    return {
        "engine": "Strings", "available": True, "applicable": True,
        "status": "completed" if not run["error"] else "error",
        "outcome": "review" if values else "no_indicator", "review": bool(values),
        "suspicious": False, "finding_count": len(values), "findings": values,
        "duration_ms": run["duration_ms"],
        "message": (
            "Readable byte strings were found; they are shown as review leads, not proof of steganography."
            if values else "No unusual readable byte string was retained."
        ),
    }


def _cross_verify(existing: dict, tools: dict) -> dict:
    signals: list[tuple[str, str]] = []
    external = existing.get("external_tools") or {}
    # StegoVeritas delegates its JPEG extraction to Steghide, so counting both
    # would turn the same underlying extractor into two independent checks.
    for key, family in (("zsteg", "LSB"), ("binwalk", "embedded file")):
        tool = external.get(key) or {}
        if tool.get("outcome") == "suspicious":
            signals.append((tool.get("engine") or key, family))
    if existing.get("suspicious") and existing.get("indicators"):
        signals.append(("Built-in pixel analysis", "pixel statistics"))

    aletheia = tools.get("aletheia") or {}
    for name, values in ((aletheia.get("models") or {}) if aletheia.get("status") == "completed" else {}).items():
        if values.get("probability", 0) > 0.5:
            family = "F5" if name.lower() == "nsf5" else name
            signals.append(("Aletheia", family))
    if (tools.get("stegexpose") or {}).get("suspicious"):
        signals.append(("StegExpose", "LSB"))
    if (tools.get("steghide") or {}).get("outcome") == "payload_recovered":
        signals.append(("Steghide", "Steghide"))

    engines = list(dict.fromkeys(engine for engine, _ in signals))
    families: dict[str, list[str]] = {}
    for engine, family in signals:
        families.setdefault(family, [])
        if engine not in families[family]:
            families[family].append(engine)
    corroborated = {family: names for family, names in families.items() if len(names) >= 2}
    if corroborated:
        status = "corroborated"
        message = "At least two independent checks agree on a hidden-data family."
    elif signals:
        status = "single_signal"
        message = "One independent signal was found; a second tool has not confirmed the same method."
    else:
        status = "none"
        message = "No supported hidden-data signal was independently confirmed."
    return {
        "status": status,
        "tool_count": len(engines),
        "tools": engines,
        "families": families,
        "corroborated_families": corroborated,
        "message": message,
    }


def _friendly_indicators(tools: dict) -> list[str]:
    indicators = []
    aletheia = tools.get("aletheia") or {}
    matches = [name for name, value in (aletheia.get("models") or {}).items() if aletheia.get("status") == "completed" and value.get("probability", 0) > 0.5]
    if matches:
        indicators.append("Aletheia model match: " + ", ".join(matches))
    stegexpose = tools.get("stegexpose") or {}
    if stegexpose.get("suspicious"):
        indicators.append(f"Lossless-image LSB pattern (score {stegexpose.get('score', 0):.3f})")
    if (tools.get("steghide") or {}).get("outcome") == "payload_recovered":
        indicators.append("Steghide payload recovered with an empty passphrase")
    if (tools.get("outguess") or {}).get("review"):
        indicators.append("OutGuess extraction candidate requires review")
    if (tools.get("f5") or {}).get("review"):
        indicators.append("F5 extraction candidate requires review")
    return indicators


def _password_recovery_recommended(detected_format: str, tools: dict, existing: dict) -> bool:
    if detected_format not in _STEGHIDE_FORMATS:
        return False
    score = (((tools.get("aletheia") or {}).get("models") or {}).get("Steghide") or {}).get("probability", 0)
    existing_steghide = ((existing.get("external_tools") or {}).get("stegoveritas") or {})
    return score > 0.5 or existing_steghide.get("outcome") == "suspicious"


def _run(
    args: list[str],
    working_dir: Path,
    *,
    timeout: float,
    extra_env: dict[str, str] | None = None,
) -> dict:
    started = time.perf_counter()
    process = None
    raw = b""
    timed_out = False
    error = None
    returncode = None
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(working_dir),
        "TMPDIR": str(working_dir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }
    if extra_env:
        env.update(extra_env)
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "PATHEXT"):
            if os.environ.get(key):
                env[key] = os.environ[key]
    try:
        process = subprocess.Popen(
            args,
            cwd=working_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=True,
        )
        try:
            raw, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(process)
            raw, _ = process.communicate()
        returncode = process.returncode
    except OSError as exc:
        error = str(exc)
        if process is not None:
            _kill(process)
    text = raw.decode("utf-8", errors="replace").replace("\x00", "")
    return {
        "output": text[:_MAX_OUTPUT],
        "truncated": len(text) > _MAX_OUTPUT,
        "timed_out": timed_out,
        "error": error,
        "returncode": returncode,
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }


def _kill(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (OSError, ProcessLookupError):
        pass


def _resolve_command(value: str) -> str | None:
    candidate = Path(value)
    if candidate.is_absolute():
        return str(candidate) if candidate.is_file() else None
    return shutil.which(value)


def _check_input(path: Path, max_mb: float) -> None:
    if not path.is_file():
        raise ValueError("The original uploaded image is no longer available.")
    if path.stat().st_size > int(max_mb * 1024 * 1024):
        raise ValueError(f"This action is limited to {max_mb:g} MB images.")


def _result(engine: str, status: str, message: str, *, applicable: bool = True) -> dict:
    return {
        "engine": engine,
        "available": status not in {"unavailable", "disabled"},
        "applicable": applicable,
        "status": status,
        "outcome": "not_applicable" if not applicable else "limited",
        "suspicious": False,
        "finding_count": 0,
        "message": message,
    }


def _execution_failure(engine: str, run: dict, *, require_zero: bool = False) -> dict | None:
    """A killed or failed extractor must never turn a partial file into evidence."""
    if run["timed_out"]:
        status, message = "timed_out", f"{engine} reached its time limit; extraction was not completed."
    elif run["error"] or (require_zero and run["returncode"] != 0):
        status, message = "error", f"{engine} could not complete its check."
    else:
        return None
    return _result(engine, status, message) | {"duration_ms": run["duration_ms"]}


def _match_group(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    value = match.group(1).strip().strip("\"'").rstrip(".")
    return value[:500] or None


def _text_preview(data: bytes) -> str | None:
    try:
        text = data[:65_536].decode("utf-8")
    except UnicodeDecodeError:
        return None
    printable = sum(char.isprintable() or char in "\r\n\t" for char in text)
    if not text or printable / len(text) < 0.85:
        return None
    return text[:8_000]


def _persist_artifact(source: Path, case_id: int, label: str) -> dict:
    if not source.is_file() or not 0 < source.stat().st_size <= _MAX_ARTIFACT_BYTES:
        return {}
    data = source.read_bytes()
    name = f"stego_{label}_{case_id}_{uuid4().hex}.bin"
    destination = STEGO_DIR / name
    destination.write_bytes(data)
    return {
        "artifact_url": f"/static/stego/{name}",
        "artifact_name": f"{label}-candidate.bin",
        "artifact_size_bytes": len(data),
        "artifact_sha256": hashlib.sha256(data).hexdigest(),
        "text_preview": _text_preview(data),
    }


def _safe_float(value: str) -> float | None:
    try:
        number = float(value)
        return number if number == number else None
    except (TypeError, ValueError):
        return None


def _safe_int(value: str) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None
