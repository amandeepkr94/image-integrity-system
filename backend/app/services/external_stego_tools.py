"""Bounded adapters for StegoVeritas, zsteg and Binwalk.

Both tools process untrusted uploads in a fresh temporary directory. Commands
are invoked without a shell, inherit no API credentials, have a hard timeout,
and their output is truncated before it enters a report. Binwalk is deliberately
signature-only: automatic extraction would execute format-specific helpers on
attacker-controlled data and is not appropriate inside an upload request.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import ast
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from app.config import (
    BINWALK_COMMAND,
    FORENSIC_STEGO_TOOLS_ENABLED,
    FORENSIC_TOOL_MAX_FILE_MB,
    FORENSIC_TOOL_TIMEOUT_SECONDS,
    STEGOVERITAS_COMMAND,
    ZSTEG_COMMAND,
)


_MAX_OUTPUT_CHARS = 32_768
_MAX_FINDINGS = 30
_MAX_ARTIFACTS = 20
_MAX_ZSTEG_CANDIDATES = 8
_MAX_ZSTEG_PARSED_HITS = 256
_MAX_VISITED_ENTRIES = 1000
_MAX_ARTIFACT_READ = 16_384
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_BINWALK_ROW = re.compile(r"^\s*(\d+)\s+0x[0-9A-Fa-f]+\s+(.+?)\s*$")
_ZSTEG_ROW = re.compile(r"^\s*(.+?)\s+\.\.\s+(.+?)\s*$")
_ZSTEG_LAYOUT = re.compile(r"^b(?:[1-8]|0x[0-9a-f]+)[,\s]", re.IGNORECASE)
_LOSSLESS_FORMATS = {"PNG", "TIFF", "BMP", "GIF"}
_STEGHIDE_FORMATS = {"JPEG", "BMP"}
_ZSTEG_FORMATS = {"PNG", "BMP"}
_EXTENSIONS = {
    "JPEG": ".jpg", "PNG": ".png", "TIFF": ".tiff", "BMP": ".bmp",
    "GIF": ".gif", "WEBP": ".webp", "HEIF": ".heic", "AVIF": ".avif",
}
_STRONG_SIGNATURES = (
    "zip archive", "rar archive", "7-zip archive", "tar archive",
    "gzip compressed", "bzip2 compressed", "xz compressed", "pdf document",
    "elf ", "pe32", "sqlite", "private key", "certificate", "encrypted data",
    "png image", "jpeg image", "gif image", "pc bitmap",
)
_ZSTEG_KNOWN_FORMATS = ("<wbstego", "openstego", "camouflage")


def scan_external_tools(
    raw_bytes: bytes,
    detected_format: str,
    *,
    container_end: int | None,
) -> dict:
    """Run the external forensic engines and return JSON-safe results."""
    if not FORENSIC_STEGO_TOOLS_ENABLED:
        message = "External steganography tools are disabled by configuration."
        return _combined(
            _operational_result("StegoVeritas", "disabled", message),
            _operational_result("Binwalk", "disabled", message),
            _operational_result("zsteg", "disabled", message),
            status="disabled",
        )

    limit = int(FORENSIC_TOOL_MAX_FILE_MB * 1024 * 1024)
    if len(raw_bytes) > limit:
        message = (
            f"External deep scan skipped: {len(raw_bytes) / 1024 / 1024:.1f} MB exceeds "
            f"the configured {FORENSIC_TOOL_MAX_FILE_MB:g} MB subprocess limit."
        )
        return _combined(
            _operational_result("StegoVeritas", "skipped", message),
            _operational_result("Binwalk", "skipped", message),
            _operational_result("zsteg", "skipped", message),
            status="skipped",
        )

    suffix = _EXTENSIONS.get(detected_format.upper(), ".img")
    with tempfile.TemporaryDirectory(prefix="iiads-stego-") as temp_name:
        temp_dir = Path(temp_name)
        sample_path = temp_dir / f"evidence{suffix}"
        sample_path.write_bytes(raw_bytes)
        binwalk = _scan_binwalk(sample_path, detected_format.upper(), container_end, temp_dir)
        stegoveritas = _scan_stegoveritas(sample_path, detected_format.upper(), temp_dir)
        zsteg = _scan_zsteg(sample_path, detected_format.upper(), temp_dir)

    operational_ok = {"completed", "not_applicable"}
    coverage_complete = all(
        tool.get("status") in operational_ok
        for tool in (binwalk, stegoveritas, zsteg)
    )
    status = "completed" if coverage_complete else "partial"
    return _combined(stegoveritas, binwalk, zsteg, status=status)


def parse_zsteg_output(output: str) -> dict:
    """Keep actionable zsteg pixel-layout hits while dropping metadata noise."""
    ranked_findings = []
    ranked_text = []
    for line in _clean_output(output).splitlines():
        match = _ZSTEG_ROW.match(line)
        if not match:
            continue
        layout = match.group(1).strip()
        description = match.group(2).strip()
        if not _ZSTEG_LAYOUT.match(layout) or not description:
            continue

        lower = description.lower()
        text = _zsteg_text(description)
        known_format = any(marker in lower for marker in _ZSTEG_KNOWN_FORMATS)
        compressed = lower.startswith("zlib:")
        strong_file = "file:" in lower and any(
            signature in lower for signature in _STRONG_SIGNATURES
        )
        if known_format or compressed or strong_file:
            severity = "suspicious"
            rank = 10_000
        elif text is not None:
            severity = "review"
            rank = 1_000 + _zsteg_text_score(text)
        else:
            continue

        finding = {
            "layout": layout[:120],
            "description": description[:500],
            "severity": severity,
        }
        ranked_findings.append((rank, finding))
        if text is not None:
            ranked_text.append((
                _zsteg_text_score(text),
                {"name": layout[:120], "text": text},
            ))
        if len(ranked_findings) >= _MAX_ZSTEG_PARSED_HITS:
            break

    ranked_findings.sort(key=lambda item: item[0], reverse=True)
    ranked_text.sort(key=lambda item: item[0], reverse=True)
    findings = [item[1] for item in ranked_findings]
    text_candidates = [item[1] for item in ranked_text]
    suspicious = any(item["severity"] == "suspicious" for item in findings)
    review = any(item["severity"] == "review" for item in findings)
    return {
        "findings": findings[:_MAX_FINDINGS],
        "text_candidates": text_candidates[:_MAX_ZSTEG_CANDIDATES],
        "suspicious": suspicious,
        "review": review,
        "truncated": len(findings) > _MAX_FINDINGS,
    }


def _scan_zsteg(sample_path: Path, detected_format: str, temp_dir: Path) -> dict:
    if detected_format not in _ZSTEG_FORMATS:
        return _operational_result(
            "zsteg",
            "not_applicable",
            f"zsteg supports PNG and BMP pixel layouts, not {detected_format}.",
            applicable=False,
        )

    command = _resolve_command(ZSTEG_COMMAND)
    if command is None:
        return _operational_result(
            "zsteg", "unavailable",
            f"zsteg executable was not found at {ZSTEG_COMMAND!r}.",
        )

    run = _run_command(
        [command, "--all", "--no-color", "--limit", "512", str(sample_path)],
        temp_dir,
    )
    parsed = parse_zsteg_output(run["output"])
    outcome = (
        "suspicious" if parsed["suspicious"]
        else "review" if parsed["review"]
        else "no_indicator"
    )
    if run["timed_out"]:
        status = "timed_out"
        message = f"zsteg exceeded {FORENSIC_TOOL_TIMEOUT_SECONDS:g}s; partial findings are shown."
    elif run["error"]:
        status = "error"
        message = f"zsteg could not start: {run['error']}"
    elif run["returncode"] != 0:
        status = "error"
        message = f"zsteg exited with code {run['returncode']}; partial findings are shown."
    elif parsed["suspicious"]:
        status = "completed"
        message = "zsteg found a recognised compressed, file-signature or tool-specific LSB layout."
    elif parsed["review"]:
        status = "completed"
        message = "zsteg found readable text or generic file candidates that require examiner review."
    else:
        status = "completed"
        message = "zsteg found no actionable payload candidate across its PNG/BMP layouts."

    return {
        "engine": "zsteg",
        "available": True,
        "applicable": True,
        "status": status,
        "outcome": outcome,
        "suspicious": parsed["suspicious"],
        "review": parsed["review"],
        "version": "0.2.14" if command.replace("\\", "/").endswith("/zsteg") else None,
        "mode": "all known PNG/BMP LSB layouts; 512-byte candidate previews",
        "duration_ms": run["duration_ms"],
        "finding_count": len(parsed["findings"]),
        "findings": parsed["findings"],
        "candidate_count": len(parsed["text_candidates"]),
        "text_candidates": parsed["text_candidates"],
        "truncated": parsed["truncated"] or run["truncated"],
        "message": message,
        "limitation": (
            "zsteg analyzes PNG and BMP pixel layouts only. Its unframed text and generic file "
            "matches are candidates, not proof; JPEG steganography requires DCT/Steghide-specific checks."
        ),
    }


def parse_binwalk_output(
    output: str,
    detected_format: str,
    container_end: int | None,
) -> dict:
    """Parse the stable decimal/hex/description table emitted by Binwalk 2.x."""
    rows = []
    for line in _clean_output(output).splitlines():
        match = _BINWALK_ROW.match(line)
        if not match:
            continue
        offset = int(match.group(1))
        description = match.group(2).strip()
        if not description or description.startswith("-"):
            continue
        severity = _binwalk_severity(offset, description, detected_format, container_end)
        rows.append({
            "offset": offset,
            "offset_hex": f"0x{offset:X}",
            "description": description[:500],
            "severity": severity,
        })

    interesting = [row for row in rows if row["severity"] != "informational"]
    return {
        "signature_count": len(rows),
        "findings": interesting[:_MAX_FINDINGS],
        "truncated": len(interesting) > _MAX_FINDINGS,
        "suspicious": any(row["severity"] == "suspicious" for row in interesting),
        "review": any(row["severity"] == "review" for row in interesting),
    }


def _scan_binwalk(
    sample_path: Path,
    detected_format: str,
    container_end: int | None,
    temp_dir: Path,
) -> dict:
    command = _resolve_command(BINWALK_COMMAND)
    if command is None:
        return _operational_result(
            "Binwalk", "unavailable",
            f"Binwalk executable was not found at {BINWALK_COMMAND!r}.",
        )

    run = _run_command([command, str(sample_path)], temp_dir)
    parsed = parse_binwalk_output(run["output"], detected_format, container_end)
    outcome = (
        "suspicious" if parsed["suspicious"]
        else "review" if parsed["review"]
        else "no_indicator"
    )
    if run["timed_out"]:
        status = "timed_out"
        message = (
            f"Binwalk exceeded {FORENSIC_TOOL_TIMEOUT_SECONDS:g}s; partial output is shown."
        )
    elif run["error"]:
        status = "error"
        message = f"Binwalk could not start: {run['error']}"
    elif run["returncode"] != 0:
        status = "error"
        message = f"Binwalk exited with code {run['returncode']}; partial output is shown."
    elif parsed["suspicious"]:
        status = "completed"
        message = "Binwalk found a strong embedded-file signature at or beyond the image container end."
    elif parsed["review"]:
        status = "completed"
        message = "Binwalk found additional embedded signatures inside the image bytes; examiner review is required."
    else:
        status = "completed"
        message = "Binwalk found no additional strong embedded-file signature."

    return {
        "engine": "Binwalk",
        "available": True,
        "applicable": True,
        "status": status,
        "outcome": outcome,
        "suspicious": parsed["suspicious"],
        "review": parsed["review"],
        "version": _first_matching_line(run["output"], r"Binwalk v[\w.+-]+"),
        "mode": "signature scan only (no extraction)",
        "duration_ms": run["duration_ms"],
        "signature_count": parsed["signature_count"],
        "finding_count": len(parsed["findings"]),
        "findings": parsed["findings"],
        "truncated": parsed["truncated"] or run["truncated"],
        "message": message,
        "limitation": (
            "Signature matches identify known byte structures, not semantic proof of a hidden message. "
            "Automatic extraction is intentionally disabled in the upload service."
        ),
    }


def _scan_stegoveritas(sample_path: Path, detected_format: str, temp_dir: Path) -> dict:
    command = _resolve_command(STEGOVERITAS_COMMAND)
    if command is None:
        return _operational_result(
            "StegoVeritas", "unavailable",
            f"StegoVeritas executable was not found at {STEGOVERITAS_COMMAND!r}.",
        )

    flags = []
    modes = []
    if detected_format in _LOSSLESS_FORMATS:
        flags.append("-bruteLSB")
        modes.append("brute LSB layouts")
    if detected_format in _STEGHIDE_FORMATS:
        flags.append("-steghide")
        modes.append("Steghide empty-passphrase probe")
    if not flags:
        return _operational_result(
            "StegoVeritas", "not_applicable",
            f"The bounded StegoVeritas profile has no safe pixel probe for {detected_format}.",
            applicable=False,
        )

    output_dir = temp_dir / "stegoveritas-results"
    output_dir.mkdir()
    args = [command, "-out", str(output_dir), *flags, str(sample_path)]
    run = _run_command(args, temp_dir)
    artifacts = _inspect_artifacts(output_dir)
    descriptions = _stegoveritas_descriptions(run["output"])
    text_candidates = [item for item in artifacts if item.get("text")][:_MAX_ARTIFACTS]
    steghide_payload = any("steghide_" in item["name"].lower() for item in artifacts)
    review = bool(descriptions or artifacts)
    suspicious = bool(steghide_payload)
    outcome = "suspicious" if suspicious else "review" if review else "no_indicator"

    if run["timed_out"]:
        status = "timed_out"
        message = (
            f"StegoVeritas exceeded {FORENSIC_TOOL_TIMEOUT_SECONDS:g}s; partial findings are shown."
        )
    elif run["error"]:
        status = "error"
        message = f"StegoVeritas could not start: {run['error']}"
    elif run["returncode"] != 0:
        status = "error"
        message = f"StegoVeritas exited with code {run['returncode']}; partial findings are shown."
    elif suspicious:
        status = "completed"
        message = "StegoVeritas extracted a Steghide payload with the empty-passphrase probe."
    elif review:
        status = "completed"
        message = "StegoVeritas produced candidate LSB artifacts for examiner review."
    else:
        status = "completed"
        message = "StegoVeritas produced no retained payload candidate in the bounded scan."

    try:
        installed_version = version("stegoveritas")
    except PackageNotFoundError:
        installed_version = None
    return {
        "engine": "StegoVeritas",
        "available": True,
        "applicable": True,
        "status": status,
        "outcome": outcome,
        "suspicious": suspicious,
        "review": review,
        "version": installed_version,
        "mode": " + ".join(modes),
        "duration_ms": run["duration_ms"],
        "finding_count": len(descriptions) + len(artifacts),
        "findings": descriptions[:_MAX_FINDINGS],
        "artifact_count": len(artifacts),
        "artifacts": [{key: value for key, value in item.items() if key != "text"}
                      for item in artifacts[:_MAX_ARTIFACTS]],
        "text_candidates": text_candidates,
        "truncated": len(descriptions) > _MAX_FINDINGS or run["truncated"],
        "message": message,
        "limitation": (
            "This request-time profile runs bounded LSB and empty-passphrase Steghide probes. "
            "Password dictionaries, image-transform floods and recursive carving are not run automatically."
        ),
    }


def _run_command(args: list[str], working_dir: Path) -> dict:
    started = time.perf_counter()
    process = None
    output = b""
    timed_out = False
    error = None
    returncode = None
    try:
        process = subprocess.Popen(
            args,
            cwd=working_dir,
            env=_tool_environment(working_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=True,
        )
        try:
            output, _ = process.communicate(timeout=FORENSIC_TOOL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(process)
            output, _ = process.communicate()
        returncode = process.returncode
    except OSError as exc:
        error = str(exc)
        if process is not None:
            _kill_process_tree(process)
    duration_ms = round((time.perf_counter() - started) * 1000)
    text = _clean_output(output.decode("utf-8", errors="replace"))
    truncated = len(text) > _MAX_OUTPUT_CHARS
    return {
        "output": text[:_MAX_OUTPUT_CHARS],
        "truncated": truncated,
        "timed_out": timed_out,
        "error": error,
        "returncode": returncode,
        "duration_ms": duration_ms,
    }


def _kill_process_tree(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, OSError):
        pass


def _tool_environment(working_dir: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(working_dir),
        "TMPDIR": str(working_dir),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "PATHEXT"):
            if os.environ.get(key):
                env[key] = os.environ[key]
    return env


def _inspect_artifacts(output_dir: Path) -> list[dict]:
    root = output_dir.resolve()
    artifacts = []
    visited = 0
    for path in output_dir.rglob("*"):
        visited += 1
        if visited > _MAX_VISITED_ENTRIES:
            break
        if len(artifacts) >= _MAX_ARTIFACTS:
            break
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
            size = resolved.stat().st_size
            with resolved.open("rb") as handle:
                head = handle.read(_MAX_ARTIFACT_READ)
        except (OSError, ValueError):
            continue
        item = {
            "name": str(resolved.relative_to(root)).replace("\\", "/")[:300],
            "size_bytes": size,
        }
        text = _strict_text_candidate(head, size)
        if text:
            item["text"] = text
        artifacts.append(item)
    return artifacts


def _strict_text_candidate(data: bytes, total_size: int) -> str | None:
    if not data or total_size > _MAX_ARTIFACT_READ:
        return None
    raw = data.rstrip(b"\x00")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(text) < 4 or not all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        return None
    meaningful = sum(ch.isalpha() or ch.isdigit() for ch in text)
    if meaningful < max(2, len(text) // 3):
        return None
    return text[:1000]


def _zsteg_text(description: str) -> str | None:
    match = re.search(r"(?:^|\s)text:\s*(.+?)\s*$", description, flags=re.IGNORECASE)
    if not match:
        return None
    rendered = match.group(1).strip()
    value: object = rendered
    if rendered[:1] in {"\"", "'"}:
        try:
            value = ast.literal_eval(rendered)
        except (SyntaxError, ValueError):
            value = rendered.strip("\"'")
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    text = str(value).strip("\x00").strip()
    if len(text) < 8 or not all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        return None
    meaningful = sum(ch.isalpha() or ch.isdigit() for ch in text)
    if meaningful / len(text) < 0.65:
        return None
    punctuation = sum(not (ch.isalnum() or ch.isspace()) for ch in text)
    has_word_spacing = " " in text and len(re.findall(r"[A-Za-z]{2,}", text)) >= 2
    if punctuation and not has_word_spacing and len(text) < 16:
        return None
    return text[:1000]


def _zsteg_text_score(text: str) -> int:
    words = re.findall(r"[A-Za-z]{2,}", text)
    score = min(len(text), 200) + min(len(words), 4) * 30
    if " " in text:
        score += 25
    if len(text) >= 16:
        score += 20
    return score


def _stegoveritas_descriptions(output: str) -> list[str]:
    lines = [line.strip() for line in _clean_output(output).splitlines() if line.strip()]
    findings = []
    for index, line in enumerate(lines):
        if "Found something worth keeping!" not in line:
            continue
        description = lines[index + 1] if index + 1 < len(lines) else "Retained payload candidate"
        if description not in findings:
            findings.append(description[:500])
    return findings


def _binwalk_severity(
    offset: int,
    description: str,
    detected_format: str,
    container_end: int | None,
) -> str:
    lower = description.lower()
    if offset == 0:
        return "informational"
    if detected_format == "PNG" and "zlib compressed data" in lower:
        return "informational"
    if detected_format == "JPEG" and offset < 131_072 and (
        "tiff image data" in lower or "exif" in lower
    ):
        return "informational"
    if container_end is not None and offset >= container_end:
        return "suspicious"
    if any(signature in lower for signature in _STRONG_SIGNATURES):
        return "review"
    return "informational"


def _resolve_command(command: str) -> str | None:
    candidate = Path(command)
    if candidate.is_absolute():
        return str(candidate) if candidate.is_file() else None
    return shutil.which(command)


def _clean_output(output: str) -> str:
    return _ANSI.sub("", output).replace("\x00", "")


def _first_matching_line(output: str, pattern: str) -> str | None:
    match = re.search(pattern, output, flags=re.IGNORECASE)
    return match.group(0) if match else None


def _operational_result(
    engine: str,
    status: str,
    message: str,
    *,
    applicable: bool = True,
) -> dict:
    return {
        "engine": engine,
        "available": status not in {"unavailable", "disabled"},
        "applicable": applicable,
        "status": status,
        "outcome": "unknown",
        "suspicious": False,
        "review": False,
        "version": None,
        "mode": None,
        "duration_ms": None,
        "finding_count": 0,
        "findings": [],
        "message": message,
        "limitation": None,
    }


def _combined(stegoveritas: dict, binwalk: dict, zsteg: dict, *, status: str) -> dict:
    tools = (stegoveritas, binwalk, zsteg)
    suspicious = any(bool(tool.get("suspicious")) for tool in tools)
    review = any(bool(tool.get("review")) for tool in tools)
    coverage_complete = status == "completed"
    return {
        "enabled": FORENSIC_STEGO_TOOLS_ENABLED,
        "status": status,
        "coverage_complete": coverage_complete,
        "suspicious": suspicious,
        "review": review,
        "stegoveritas": stegoveritas,
        "binwalk": binwalk,
        "zsteg": zsteg,
        "message": (
            "Every applicable StegoVeritas, zsteg and Binwalk scan completed."
            if coverage_complete
            else "One or more external forensic scans were unavailable, skipped, or incomplete."
        ),
    }
