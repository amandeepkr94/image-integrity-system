"""
Module 08 - Steganography Detection

Independent, honest checks that flag a file as worth further, specialist
review, plus a best-effort recovery of a plain sequential LSB payload once
one of the LSB tests has fired (section 4):

1. Trailing data past the end of the image container (JPEG EOI / PNG IEND /
   WebP RIFF length). The container is walked segment by segment, so a
   payload that happens to contain the marker bytes cannot hide the real
   end of the image from the check.
2. Least-significant-bit (LSB) steganalysis of the pixel plane, for lossless
   formats only (JPEG/lossy WebP recompression destroys any pixel LSB
   payload, and JPEG stego tools hide in DCT coefficients instead):
     a. Pairs-of-values chi-square attack (Westfeld & Pfitzmann). LSB
        replacement equalises the histogram counts of each value pair
        (2k, 2k+1). The test is run on growing prefixes of the sample
        stream, which is how it also measures how much of the image a
        sequential embedder wrote into.
     b. Sample-pair analysis (Dumitrescu, Wu & Wang). Estimates the fraction
        of samples whose LSB has been replaced, from the asymmetry that
        embedding introduces between neighbouring-sample value pairs. It
        catches random-scatter embedding that the prefix scan cannot.
     c. Leading-run context test. The two statistical tests need thousands
        of replaced samples; a short message (a few dozen pixels) in a
        screenshot or graphic is found instead by the way its pixels break
        the flat pattern of their neighbours, right at the start of the
        scan order where sequential embedders write.
     d. An LSB bit-plane preview image for the reviewer: a natural photo's
        LSB plane still traces the scene; an embedded region reads as
        featureless noise, with a hard edge where the payload ends. A
        detected leading run is outlined on it.
3. File-size vs declared-dimensions sanity check.
4. Payload signature scan and recovery (best effort). The head of the LSB
   stream is always read back in the common layouts (RGB row-major, MSB-
   or LSB-first) and parsed for the framings simple tools use: a "Steg"
   header with version and length, an ``iOs\0`` online-tool header, a 32-bit
   length prefix, or text ending in a NUL / known delimiter. A parsed framing is an indicator in its own
   right - it is the only thing that finds a hundred-pixel message in a
   12 MP photo, where every statistical test is blind. Only decodable text
   is shown; an encrypted or compressed body is reported as present but
   unreadable, and a payload scattered by a key is not found this way at all.
"""
import io
import uuid

import numpy as np
from PIL import Image, ImageDraw
from scipy.stats import chi2

from app.config import STEGO_DIR, STEGO_MAX_MEGAPIXELS, STEGO_PREVIEW_MAX_EDGE
from app.services.aletheia_scan import not_applicable as aletheia_not_applicable
from app.services.aletheia_scan import scan_array
from app.services.external_stego_tools import scan_external_tools
from app.services import jpeg_stego

# Pairs-of-values chi-square: p-value above which the histogram pairs are
# considered equalised (i.e. LSB-replaced). Natural photos sit near 0.
_POV_P_THRESHOLD = 0.95
# Prefix scan granularity (fraction of the sample stream per step).
_POV_STEPS = 50
# Sample-pair estimate above which the LSB plane is flagged. Untouched camera
# output estimates within ~2% of zero; sharpening, denoising and upscaling
# push a clean photo to 5-10%, so that band is surfaced for review without
# counting as an indicator. (Pure noise legitimately estimates near 100%:
# its LSB plane *is* random, and the disclaimer says so.)
_SPA_RATE_REVIEW = 0.05
_SPA_RATE_THRESHOLD = 0.10
# Leading-run context test (short sequential payloads in flat images).
_RUN_MIN_PIXELS = 32        # smallest run considered, in pixels
_RUN_MIN_ANOMALIES = 12     # at least this many out-of-context pixels in it
_RUN_MIN_DENSITY = 0.30     # share of the run that is out of context
_RUN_FOLLOW_RATIO = 0.25    # the stretch after it must be at most this share of the run's density
_RUN_MAX_BASELINE = 0.60    # above this whole-image anomaly share the image is noise-like: test off
# Payload recovery bounds.
_RECOVER_MAX_BYTES = 8192           # never read back more than this
_RECOVER_MIN_TEXT_CHARS = 4         # shorter "text" is coincidence
_RECOVER_DELIMITERS = (b"$t3g0", b"#####", b"=====", b"\x00")
# Trailing bytes tolerated (padding, a stray newline) before it is an indicator.
_TRAILING_TOLERANCE = 16
# Some PNG stego tools encode short payloads or secret-share symbols by changing
# a contiguous prefix of an otherwise fully opaque alpha plane to values just
# below 255 (commonly 245-254). Alpha is excluded from the RGB histogram tests,
# so this high-signal layout needs its own check.
_ALPHA_PREFIX_MIN_PIXELS = 8
_ALPHA_PREFIX_LEVELS = 16


def detect_steganography(raw_bytes: bytes, detected_format: str, width: int, height: int) -> dict:
    indicators = []
    checks = []

    # ---- 1. Trailing data -------------------------------------------------
    trailing = _check_trailing_data(raw_bytes, detected_format)
    extra = trailing["extra_bytes"]
    if extra is None:
        checks.append(_check("Appended data", "not_applicable",
                             trailing.get("note") or f"No end-of-image marker to check for {detected_format}."))
    elif extra > _TRAILING_TOLERANCE:
        known = _identify_trailer(raw_bytes[-extra:], detected_format)
        if known:
            # Manufacturer trailers are a documented part of the file, not a
            # hidden payload; they are shown for the record and not counted.
            checks.append(_check("Appended data", "review",
                                 f"{extra:,} bytes follow the image: {known}."))
        else:
            indicators.append(
                f"{extra:,} bytes of unrecognised data found appended after the image's end-of-file marker."
            )
            checks.append(_check("Appended data", "suspicious",
                                 f"{extra:,} bytes follow the end of the image container and match no "
                                 "known manufacturer or container extension."))
    else:
        checks.append(_check("Appended data", "clear", "Nothing follows the end of the image container."))

    # ---- 2. Pixel-domain LSB steganalysis ---------------------------------
    lsb = _lsb_analysis(raw_bytes, detected_format)
    if lsb["applicable"]:
        if lsb["error"]:
            for check_name in (
                "LSB pairs-of-values test", "LSB sample-pair estimate",
                "Leading-pixel context test", "LSB payload signature",
                "Alpha-channel prefix pattern",
            ):
                checks.append(_check(check_name, "limited", lsb["error"]))
        else:
            if lsb["pov_suspicious"]:
                covered = lsb["sequential_fraction"]
                indicators.append(
                    "Pixel LSB histogram pairs are equalised in a way natural sensor noise does "
                    f"not produce (chi-square p={lsb['pov_p_value']:.3f}); consistent with "
                    f"sequential LSB embedding over roughly the first {covered:.0%} of the image."
                )
                checks.append(_check("LSB pairs-of-values test", "suspicious",
                                     f"p={lsb['pov_p_value']:.3f}; equalised over ~{covered:.0%} of the "
                                     f"{lsb.get('pov_layout') or 'sample'} stream."))
            else:
                if lsb["pov_p_value"] is None:
                    checks.append(_check(
                        "LSB pairs-of-values test", "not_applicable",
                        "The image does not contain enough pixel samples for a valid chi-square test.",
                    ))
                else:
                    checks.append(_check("LSB pairs-of-values test", "clear",
                                         f"p={lsb['pov_p_value']:.3f}; histogram pairs are not equalised."))

            rate = lsb["spa_rate"]
            if rate is not None and rate >= _SPA_RATE_THRESHOLD:
                indicators.append(
                    f"Sample-pair analysis estimates that about {rate:.0%} of pixel samples carry "
                    f"a replaced least-significant bit (strongest channel: "
                    f"{lsb.get('spa_layout') or 'combined RGB'})."
                )
                checks.append(_check("LSB sample-pair estimate", "suspicious",
                                     f"Estimated embedding rate {rate:.1%}."))
            elif rate is not None and rate >= _SPA_RATE_REVIEW:
                checks.append(_check("LSB sample-pair estimate", "review",
                                     f"Estimated embedding rate {rate:.1%} - above the level of untouched "
                                     "camera output, but within what sharpening or denoising produces."))
            else:
                checks.append(_check("LSB sample-pair estimate", "clear",
                                     f"Estimated embedding rate {max(rate or 0.0, 0.0):.1%}."))

            rec = lsb.get("recovery")
            if lsb.get("signature_hit"):
                length_label = f"{rec['length_bytes']}-byte " if rec.get("length_bytes") else ""
                what = (f"readable {length_label}text payload" if rec["recovered"]
                        else f"{length_label}payload that does not decode as text")
                indicators.append(
                    f"The head of the pixel LSB stream carries a recognisable embedding-tool layout "
                    f"({rec['method']}) with a {what}. A payload framing is conclusive on its own, "
                    "however small the message."
                )
                checks.append(_check("LSB payload signature", "suspicious",
                                     f"{rec['method']} - {what}."))
            else:
                checks.append(_check("LSB payload signature", "clear",
                                     "No known embedding-tool layout at the head of the LSB stream."))
                if lsb.get("candidate_hit"):
                    checks.append(_check(
                        "Unframed LSB text read-back", "review",
                        (rec or {}).get("note") or
                        "Printable text was decoded without a recognized payload frame; it is unconfirmed.",
                    ))

            alpha_prefix = lsb.get("alpha_prefix")
            if alpha_prefix is None:
                checks.append(_check(
                    "Alpha-channel prefix pattern", "not_applicable",
                    "The decoded image has no alpha channel.",
                ))
            elif alpha_prefix["found"]:
                count = alpha_prefix["pixels"]
                indicators.append(
                    f"The first {count:,} pixels form a contiguous near-opaque alpha-channel "
                    f"symbol pattern ({alpha_prefix['minimum']}-{alpha_prefix['maximum']}), "
                    "followed by a completely opaque alpha plane. This unusual raster-order "
                    "prefix is consistent with alpha-channel steganography or an "
                    "application-specific image transform."
                )
                checks.append(_check(
                    "Alpha-channel prefix pattern", "suspicious",
                    f"{count:,} consecutive pixels from the top-left use "
                    f"{alpha_prefix['unique_values']} near-opaque alpha values "
                    f"({alpha_prefix['minimum']}-{alpha_prefix['maximum']}); every later pixel "
                    "is fully opaque.",
                ))
            elif alpha_prefix["non_opaque_pixels"]:
                checks.append(_check(
                    "Alpha-channel prefix pattern", "clear",
                    "Transparency is present, but it does not form a compact raster-order "
                    "near-opaque prefix.",
                ))
            else:
                checks.append(_check(
                    "Alpha-channel prefix pattern", "clear",
                    "The alpha channel is uniformly opaque.",
                ))

            run = lsb["leading_run"]
            if run is None:
                checks.append(_check("Leading-pixel context test", "not_applicable",
                                     "The image carries natural noise throughout, so a small payload cannot "
                                     "be told apart from its surroundings; the statistical tests above cover it."))
            elif run["found"]:
                indicators.append(
                    f"The first {run['pixels']:,} pixels in scan order (rows {run['row0']}-{run['row1']}) "
                    f"break the flat pattern of their surroundings in {run['density']:.0%} of positions, "
                    "while the pixels that follow do not - the fingerprint of a short sequential "
                    "LSB payload written from the top-left corner."
                )
                checks.append(_check("Leading-pixel context test", "suspicious",
                                     f"{run['anomalies']} of the first {run['pixels']:,} pixels differ from "
                                     f"every neighbour ({run['density']:.0%}); the following stretch: {run['follow']:.0%}."))
            else:
                checks.append(_check("Leading-pixel context test", "clear",
                                     "No run of out-of-context pixels at the start of the scan order."))
    else:
        checks.append(_check("Pixel-domain LSB checks", "not_applicable", lsb["reason"]))

    jpeg_check = None
    if detected_format == "JPEG":
        jpeg_check = jpeg_stego.scan(raw_bytes, width, height, STEGO_MAX_MEGAPIXELS)
        checks.append(_check("JPEG DCT coefficient pairs", jpeg_check["status"], jpeg_check["message"]))

    # ---- 2b. Aletheia structural second opinion -------------------------
    aletheia = lsb.get("aletheia") or aletheia_not_applicable(
        "Aletheia SPA did not receive a compatible pixel plane.", status="inconclusive"
    )
    if aletheia.get("status") == "suspicious":
        estimate = aletheia.get("max_estimated_payload") or 0.0
        indicators.append(
            f"Aletheia structural SPA estimates up to {estimate:.0%} LSB-replacement "
            "payload in a pixel channel. This is a statistical indicator, not decoded content."
        )
        checks.append(_check("Aletheia structural SPA", "suspicious", aletheia["message"]))
    elif aletheia.get("status") == "review":
        checks.append(_check("Aletheia structural SPA", "review", aletheia["message"]))
    elif aletheia.get("status") == "no_indicator":
        checks.append(_check("Aletheia structural SPA", "clear", aletheia["message"]))
    else:
        checks.append(_check(
            "Aletheia structural SPA", "not_applicable",
            aletheia.get("message") or "The embedded Aletheia attack did not run.",
        ))

    # ---- 2c. External forensic engines ----------------------------------
    container_end = len(raw_bytes) - extra if isinstance(extra, int) else None
    external_tools = scan_external_tools(
        raw_bytes,
        detected_format,
        container_end=container_end,
    )
    for key, label in (("stegoveritas", "StegoVeritas deep scan"),
                       ("zsteg", "zsteg PNG/BMP layout scan"),
                       ("binwalk", "Binwalk embedded-file scan")):
        tool = external_tools.get(key) or {}
        outcome = tool.get("outcome")
        if outcome == "suspicious":
            checks.append(_check(label, "suspicious", tool.get("message") or "Payload evidence found."))
            if key == "binwalk":
                strong = [
                    finding.get("description") for finding in tool.get("findings", [])
                    if finding.get("severity") == "suspicious"
                ]
                detail = "; ".join(filter(None, strong[:3])) or "embedded file signature"
                indicators.append(
                    f"Binwalk found a strong embedded-file signature at or after the image "
                    f"container boundary: {detail}."
                )
            elif key == "stegoveritas":
                indicators.append(
                    "StegoVeritas extracted a payload with its bounded Steghide probe."
                )
            else:
                layouts = [
                    finding.get("layout") for finding in tool.get("findings", [])
                    if finding.get("severity") == "suspicious"
                ]
                detail = ", ".join(filter(None, layouts[:4])) or "recognised LSB layout"
                indicators.append(
                    f"zsteg found a recognised compressed, file-signature or tool-specific "
                    f"payload candidate in pixel layout(s): {detail}."
                )
        elif outcome == "review":
            checks.append(_check(label, "review", tool.get("message") or "Candidate artifacts found."))
        elif tool.get("status") == "completed":
            checks.append(_check(label, "clear", tool.get("message") or "No candidate found."))
        else:
            checks.append(_check(
                label,
                "not_applicable" if tool.get("status") == "not_applicable" else "unavailable",
                tool.get("message") or "The external forensic engine did not complete.",
            ))

    # ---- 3. Size sanity ---------------------------------------------------
    size_check = _size_sanity(raw_bytes, width, height)
    if size_check["suspicious"]:
        checks.append(_check("File size vs dimensions", "review", size_check["detail"]))
    else:
        checks.append(_check("File size vs dimensions", "clear",
                             "File size is in the expected range for its dimensions."))

    is_suspicious = len(indicators) > 0

    recovery = lsb.get("recovery")
    if not (recovery and recovery.get("recovered")):
        stegoveritas = external_tools.get("stegoveritas") or {}
        confirmed = next(
            (
                candidate for candidate in stegoveritas.get("text_candidates", [])
                if "steghide_" in str(candidate.get("name", "")).lower()
            ),
            None,
        )
        if confirmed:
            recovered_text = confirmed.get("text") or ""
            recovery = {
                "recovered": True,
                "confirmed": True,
                "candidate": False,
                "text": recovered_text,
                "method": f"StegoVeritas Steghide extraction ({confirmed.get('name')})",
                "length_bytes": len(recovered_text.encode("utf-8")),
                "note": "Recovered by StegoVeritas using its bounded empty-passphrase probe.",
            }

    pixel_complete = bool(lsb["applicable"] and not lsb.get("error"))
    aletheia_complete = aletheia.get("status") in {"suspicious", "review", "no_indicator"}
    domain_complete = jpeg_check.get("coverage_complete") if jpeg_check else pixel_complete and aletheia_complete
    coverage_complete = bool(domain_complete and external_tools.get("coverage_complete"))
    if is_suspicious and recovery and recovery.get("recovered"):
        verdict = "payload_recovered"
        message = (
            "Hidden-data indicators were detected and a best-effort text payload was recovered. "
            "Review the recovered content and the checks below."
        )
    elif is_suspicious:
        verdict = "suspicious"
        message = "Checks with indicators: " + ", ".join(
            check["name"] for check in checks if check["status"] == "suspicious"
        ) + ". " + indicators[0] + " No message was decoded."
    elif jpeg_check and jpeg_check["status"] == "review":
        verdict = "review"
        message = jpeg_check["message"]
    elif external_tools.get("review"):
        verdict = "review"
        message = (
            "One or more external scanners found candidate text, files or LSB layouts. These are "
            "not confirmed payloads and require examiner review."
        )
    elif size_check["suspicious"]:
        verdict = "review"
        message = "The file is unusually large for its dimensions. File size alone cannot establish hidden content."
    elif coverage_complete:
        verdict = "no_supported_payload"
        message = "The JPEG coefficient and file scans completed without a supported payload finding." if jpeg_check else (
            "No payload or statistical indicator was found by the supported framing decoders, "
            "pixel tests, Aletheia SPA, StegoVeritas, zsteg and Binwalk scans."
        )
    else:
        verdict = "coverage_limited"
        limits = []
        if jpeg_check:
            if not domain_complete:
                limits.append(jpeg_check["message"])
        elif lsb.get("error"):
            limits.append(lsb["error"])
        elif not lsb["applicable"]:
            limits.append(lsb["reason"])
        if not aletheia_complete and not jpeg_check and lsb["applicable"]:
            limits.append(aletheia.get("message") or "Aletheia SPA was incomplete.")
        if not external_tools.get("coverage_complete"):
            limits.append(external_tools.get("message") or "External forensic tools were incomplete.")
        message = "No supported payload was recovered. " + " ".join(dict.fromkeys(limits))

    if recovery and recovery.get("candidate"):
        message += (
            " An unframed printable-text read-back is shown as an unconfirmed candidate only; "
            "random pixel noise can decode as printable characters."
        )

    return {
        "available": True,
        "analysis_status": "complete" if coverage_complete else "coverage_limited",
        "verdict": verdict,
        "suspicious": is_suspicious,
        "indicators": indicators,
        "checks": checks,
        "trailing_data_bytes": extra,
        "lsb_applicable": lsb["applicable"],
        "lsb_chi_square_p_value": lsb.get("pov_p_value"),
        "lsb_sequential_fraction": lsb.get("sequential_fraction"),
        "lsb_estimated_embedding_rate": lsb.get("spa_rate"),
        "lsb_channel_embedding_rates": lsb.get("channel_rates"),
        "lsb_channels_analysed": lsb.get("channels"),
        "lsb_leading_run": lsb.get("leading_run"),
        "alpha_channel_prefix": lsb.get("alpha_prefix"),
        "payload_recovery": recovery,
        "lsb_preview_url": lsb.get("preview_url"),
        "lsb_analysed_fraction": lsb.get("analysed_fraction"),
        "aletheia": aletheia,
        "jpeg_dct": jpeg_check,
        "external_tools": external_tools,
        "message": message,
        "disclaimer": (
            "Statistical steganalysis can only say that the pixel data looks unlike untouched "
            "sensor output. Heavy editing, dithering or synthetic content can trigger the same "
            "signals, and a short, encrypted, keyed or unknown-format payload can evade Aletheia, "
            "StegoVeritas, zsteg, Binwalk and the other scanners. Binwalk signatures, zsteg text "
            "matches and StegoVeritas candidate artifacts require examiner validation. zsteg does "
            "not analyze JPEG DCT coefficients. Only a recovered payload or valid "
            "framing signature confirms hidden data; a no-indicator result is not proof that none exists."
        ),
    }


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


# ---------------------------------------------------------------------------
# 1. Container end-of-image
# ---------------------------------------------------------------------------
def _check_trailing_data(raw_bytes: bytes, detected_format: str) -> dict:
    if detected_format == "JPEG":
        end = _jpeg_end_offset(raw_bytes)
    elif detected_format == "PNG":
        end = _png_end_offset(raw_bytes)
    elif detected_format == "WEBP":
        end = _webp_end_offset(raw_bytes)
    elif detected_format == "BMP":
        end = _bmp_end_offset(raw_bytes)
    elif detected_format in ("HEIF", "AVIF"):
        end = _isobmff_end_offset(raw_bytes)
    else:
        return {"extra_bytes": None,
                "note": f"{detected_format} has no unambiguous end marker for this check."}
    if end is None:
        return {"extra_bytes": None,
                "note": "The container structure could not be walked to its end marker."}
    return {"extra_bytes": max(0, len(raw_bytes) - end)}


# Block names Samsung writes into its SEF trailer (SEFH ... SEFT), shown to
# the reviewer as they are informative in their own right - a re-edit record
# or a camera watermark says something about the file's history.
_SAMSUNG_SEF_KEYS = (
    "PhotoEditor_Re_Edit_Data", "Original_Path_Hash_Key", "Watermark_Info", "Image_UTC_Data",
    "MCC_Data", "Camera_Capture_Mode_Info", "Single_Take_Data", "MotionPhoto_Data",
    "Burst_Shot_Info", "Front_Cam_Selfie_Info", "DualShot_Meta_Info", "Panorama_Shot_Info",
    "Video_Snapshot_Info", "Document_Scan_Info", "Sticker_Info", "Text_Info",
)


def _identify_trailer(extra: bytes, detected_format: str) -> str | None:
    """Names a documented container extension sitting after the image, or
    returns None when the bytes match nothing known. Phone makers append
    structured metadata (Samsung's SEF block) and even whole video clips
    (Motion Photos) after the JPEG's end marker; a plain appended-payload
    check would flag every such photo."""
    if detected_format == "JPEG" and extra.rstrip(b"\x00").endswith(b"SEFT"):
        found = [key for key in _SAMSUNG_SEF_KEYS if key.encode() in extra]
        names = ", ".join(found[:5]) + (", …" if len(found) > 5 else "")
        return "Samsung camera trailer (SEF metadata block" + (f": {names}" if found else "") + ")"
    if b"ftyp" in extra[:16]:
        return ("embedded video clip (Motion Photo / Live Photo companion MP4 - declared in "
                "the image's XMP, not concealed)")
    head = extra.lstrip(b"\x00\xff\r\n\t ")
    if head.startswith(b"<?xpacket") or head.startswith(b"<x:xmpmeta"):
        return "trailing XMP metadata packet"
    if not head:
        return "zero/filler padding"
    return None


def _jpeg_end_offset(data: bytes) -> int | None:
    """Offset just past the EOI marker of the primary image, found by walking
    the marker segments. A plain search for FF D9 is wrong in both
    directions: the EXIF thumbnail carries its own EOI, and appended data
    can contain the byte pair by chance."""
    n = len(data)
    if n < 4 or data[0] != 0xFF or data[1] != 0xD8:
        return None
    i = 2
    while i < n:
        if data[i] != 0xFF:
            return None
        while i < n and data[i] == 0xFF:  # fill bytes
            i += 1
        if i >= n:
            return None
        marker = data[i]
        i += 1
        if marker == 0xD9:  # EOI
            return i
        if marker == 0xD8 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            continue  # standalone markers carry no length
        if i + 2 > n:
            return None
        i += int.from_bytes(data[i:i + 2], "big")
        if marker == 0xDA:
            # Entropy-coded scan: FF is always followed by 00 (stuffed) or an
            # RSTn marker inside the scan; anything else ends it.
            while True:
                j = data.find(b"\xff", i)
                if j == -1 or j + 1 >= n:
                    return None
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7 or nxt == 0xFF:
                    i = j + 1
                    continue
                i = j
                break
    return None


def _png_end_offset(data: bytes) -> int | None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    i, n = 8, len(data)
    while i + 8 <= n:
        length = int.from_bytes(data[i:i + 4], "big")
        ctype = data[i + 4:i + 8]
        i += 8 + length + 4  # data + CRC
        if ctype == b"IEND":
            return i if i <= n else None
    return None


def _webp_end_offset(data: bytes) -> int | None:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    riff_size = int.from_bytes(data[4:8], "little")
    end = 8 + riff_size + (riff_size & 1)  # RIFF chunks are word-aligned
    return end if end <= len(data) else None


def _bmp_end_offset(data: bytes) -> int | None:
    if len(data) < 14 or data[:2] != b"BM":
        return None
    declared = int.from_bytes(data[2:6], "little")
    return declared if 14 <= declared <= len(data) else None


def _isobmff_end_offset(data: bytes) -> int | None:
    """Walk top-level ISO-BMFF boxes used by HEIC/HEIF and AVIF."""
    if len(data) < 12 or data[4:8] != b"ftyp":
        return None
    offset = 0
    last_end = 0
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        header = 8
        if size == 1:
            if offset + 16 > len(data):
                break
            size = int.from_bytes(data[offset + 8:offset + 16], "big")
            header = 16
        elif size == 0:
            return len(data)  # final box explicitly extends to EOF
        if size < header or offset + size > len(data):
            break
        offset += size
        last_end = offset
    return last_end or None


# ---------------------------------------------------------------------------
# 2. LSB steganalysis
# ---------------------------------------------------------------------------
def _lsb_analysis(raw_bytes: bytes, detected_format: str) -> dict:
    lossless, reason = _is_lossless(raw_bytes, detected_format)
    if not lossless:
        return {
            "applicable": False,
            "reason": reason,
            "aletheia": aletheia_not_applicable(
                "This SPA check applies to lossless pixel data."
            ),
        }

    result = {
        "applicable": True,
        "error": None,
        "reason": None,
        "aletheia": aletheia_not_applicable(
            "Aletheia SPA was skipped because a compatible original pixel plane was not available.",
            status="skipped",
        ),
    }
    try:
        img = Image.open(io.BytesIO(raw_bytes))
        try:
            img.seek(0)
        except EOFError:
            pass
        w, h = img.size
        max_px = int(STEGO_MAX_MEGAPIXELS * 1_000_000)
        if w * h > max_px:
            result["error"] = (
                f"Pixel LSB analysis needs the original unscaled raster and was skipped at "
                f"{w * h / 1_000_000:.1f} MP to keep memory bounded (configured limit: "
                f"{STEGO_MAX_MEGAPIXELS:g} MP). Container checks still completed."
            )
            result["analysed_fraction"] = 0.0
            return result

        # Keep the source samples exactly as stored. Converting a palette,
        # 16-bit or alpha image to RGB can destroy the very low bits being
        # examined. Animated files are intentionally analyzed at frame zero.
        arr = np.asarray(img)
        if np.issubdtype(arr.dtype, np.bool_):
            arr = arr.astype(np.uint8)
        elif not np.issubdtype(arr.dtype, np.integer):
            result["error"] = f"Pixel LSB analysis is not defined for source mode {img.mode}."
            return result
        if arr.ndim == 2:
            arr = arr[:, :, None]
        elif arr.ndim != 3:
            result["error"] = f"Unexpected pixel layout for source mode {img.mode}."
            return result
        if arr.dtype.itemsize > 2:
            result["error"] = (
                f"Pixel LSB analysis currently supports 8-bit and 16-bit integer samples; "
                f"this image uses {arr.dtype}."
            )
            return result
        arr = np.ascontiguousarray(arr)
        labels = list(img.getbands())
        if len(labels) != arr.shape[2]:
            labels = [f"channel {i + 1}" for i in range(arr.shape[2])]
        result["channels"] = labels
        result["analysed_fraction"] = 1.0
        result["alpha_prefix"] = _alpha_prefix_scan(arr, labels)
        result["aletheia"] = scan_array(arr, labels)

        # Alpha is often a constant 255 and would dominate statistics. It is
        # still scanned during payload recovery because some tools hide only
        # in the alpha channel.
        statistical_indices = [i for i, label in enumerate(labels) if label.upper() != "A"]
        if not statistical_indices:
            statistical_indices = list(range(arr.shape[2]))
        stats_arr = arr[:, :, statistical_indices]

        pov_candidates = [("combined " + "/".join(labels[i] for i in statistical_indices),
                           stats_arr.reshape(-1))]
        pov_candidates.extend(
            (labels[i], arr[:, :, i].reshape(-1)) for i in statistical_indices
        )
        pov_results = []
        for label, stream in pov_candidates:
            p_value, seq_fraction = _pov_chi_square(stream)
            if p_value is not None:
                pov_results.append((p_value, seq_fraction or 0.0, label))
        if pov_results:
            p_value, seq_fraction, pov_layout = max(pov_results, key=lambda item: item[0])
        else:
            p_value, seq_fraction, pov_layout = None, None, None
        result["pov_p_value"] = p_value
        result["sequential_fraction"] = seq_fraction
        result["pov_layout"] = pov_layout
        result["pov_suspicious"] = p_value is not None and p_value > _POV_P_THRESHOLD

        channel_rates = {
            labels[i]: _sample_pair_rate(arr[:, :, i:i + 1])
            for i in statistical_indices
        }
        valid_rates = [(rate, label) for label, rate in channel_rates.items() if rate is not None]
        if valid_rates:
            result["spa_rate"], result["spa_layout"] = max(valid_rates)
        else:
            result["spa_rate"], result["spa_layout"] = None, None
        result["channel_rates"] = channel_rates
        result["leading_run"] = _leading_run_scan(stats_arr)
        result["preview_url"] = _save_lsb_preview(stats_arr, result["leading_run"])

        run = result["leading_run"]
        fired = (
            (run is not None and run.get("found"))
            or result["pov_suspicious"]
            or (result["spa_rate"] is not None and result["spa_rate"] >= _SPA_RATE_THRESHOLD)
            or bool(result.get("alpha_prefix") and result["alpha_prefix"].get("found"))
        )
        # Read back the common layouts because a recognized header or length
        # frame can identify a short payload in a large image. Bare printable
        # text is retained only as a candidate; random LSBs can decode as text.
        limit_pixels = run["pixels"] + 64 if run and run.get("found") else None
        recovery = _recover_payload(
            arr, labels, limit_pixels,
            min_unframed_chars=(2 if fired else 4) * _RECOVER_MIN_TEXT_CHARS,
        )
        result["signature_hit"] = bool(recovery.get("confirmed"))
        result["candidate_hit"] = bool(recovery.get("candidate"))
        result["recovery"] = recovery if (fired or result["signature_hit"] or result["candidate_hit"]) else None
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"LSB analysis could not be completed: {exc}"
    return result


def _alpha_prefix_scan(arr: np.ndarray, labels: list[str]) -> dict | None:
    """Detect a compact near-opaque prefix in an otherwise opaque alpha plane.

    A number of PNG embedding and visual secret-sharing schemes write symbols
    as alpha values in the 245-254 range, beginning at the top-left pixel. A
    normal transparency mask follows visible object boundaries and therefore
    does not consist of one short, contiguous raster-order prefix followed by
    millions of exactly opaque samples.
    """
    upper = [label.upper() for label in labels]
    if "A" not in upper:
        return None

    alpha = arr[:, :, upper.index("A")].reshape(-1)
    if alpha.size == 0:
        return {
            "found": False,
            "pixels": 0,
            "non_opaque_pixels": 0,
            "minimum": None,
            "maximum": None,
            "unique_values": 0,
        }

    full = int(np.iinfo(alpha.dtype).max)
    changed = np.flatnonzero(alpha != full)
    if changed.size == 0:
        return {
            "found": False,
            "pixels": 0,
            "non_opaque_pixels": 0,
            "minimum": full,
            "maximum": full,
            "unique_values": 1,
        }

    values = alpha[changed]
    count = int(changed.size)
    contiguous_prefix = int(changed[0]) == 0 and int(changed[-1]) == count - 1
    near_opaque = int(values.min()) >= full - (_ALPHA_PREFIX_LEVELS - 1)
    found = count >= _ALPHA_PREFIX_MIN_PIXELS and contiguous_prefix and near_opaque
    return {
        "found": bool(found),
        "pixels": count if found else 0,
        "non_opaque_pixels": count,
        "minimum": int(values.min()),
        "maximum": int(values.max()),
        "unique_values": int(np.unique(values).size),
    }


def _is_lossless(raw_bytes: bytes, detected_format: str) -> tuple[bool, str]:
    if detected_format in ("PNG", "TIFF", "BMP", "GIF"):
        return True, ""
    if detected_format == "WEBP":
        head = raw_bytes[:64]
        if b"VP8L" in head:
            return True, ""
        return False, ("Pixel-domain LSB analysis is not meaningful for lossy WebP: "
                       "recompression would destroy any LSB payload.")
    if detected_format == "JPEG":
        return False, "JPEG uploads use the coefficient-domain check."
    return False, (
        f"Pixel-domain LSB analysis is not reliable for {detected_format}; the codec may "
        "transform pixel values during compression. Container-level checks still ran."
    )


def _pov_chi_square(stream: np.ndarray) -> tuple[float | None, float | None]:
    """Pairs-of-values chi-square on growing prefixes of the sample stream.

    Returns (p-value over the largest prefix that still tests as embedded -
    or over the first step if none does, fraction of the stream that tests
    as embedded). A natural image yields p ~ 0 at every prefix; sequential
    LSB replacement yields p ~ 1 up to the end of the payload and a sharp
    drop after it."""
    total = stream.size
    if total < 4096:
        return None, None
    step = max(1, total // _POV_STEPS)
    levels = 1 << (8 * stream.dtype.itemsize)
    cumulative = np.zeros(levels, dtype=np.int64)
    fraction_embedded = 0.0
    best_p = None
    previous_high = False
    last_p = 0.0
    for k in range(_POV_STEPS):
        lo, hi = k * step, (total if k == _POV_STEPS - 1 else (k + 1) * step)
        if lo >= total:
            break
        cumulative += np.bincount(stream[lo:hi].astype(np.int64, copy=False), minlength=levels)
        p = _pov_p(cumulative)
        last_p = p
        high = p > _POV_P_THRESHOLD
        # The very first prefix is small enough that a smooth, noisy patch
        # at the top of a clean frame can test as equalised on its own; the
        # signal has to hold across two consecutive prefixes to count.
        if high and previous_high:
            fraction_embedded = hi / total
            best_p = p
        elif best_p is not None and not high:
            break  # past the end of a sequential payload
        previous_high = high
    if best_p is None:
        return float(last_p), 0.0
    return float(best_p), round(fraction_embedded, 3)


def _pov_p(hist: np.ndarray) -> float:
    even, odd = hist[0::2].astype(np.float64), hist[1::2].astype(np.float64)
    expected = (even + odd) / 2.0
    mask = expected >= 5  # standard chi-square validity floor
    if mask.sum() < 2:
        return 0.0
    stat = float((((even[mask] - expected[mask]) ** 2) / expected[mask]).sum())
    return float(chi2.sf(stat, df=int(mask.sum()) - 1))


def _sample_pair_rate(arr: np.ndarray) -> float | None:
    """Sample-pair analysis estimate of the LSB embedding rate p in [0, 1].

    For neighbouring samples (u, v) let a = u >> 1, b = v >> 1 and s, t their
    LSBs. Counting, over both horizontal and vertical neighbours:
        Z: a == b, s == t          W: a == b, s != t
        A: (a > b, (s,t) == (1,0)) or (a < b, (s,t) == (0,1))
        B: (a > b, (s,t) == (0,1)) or (a < b, (s,t) == (1,0))
    a natural image satisfies A - B + W ~ 0 (given an odd difference between
    neighbours, the even value is equally likely to be the smaller one).
    Replacing the LSB of a fraction p of samples with random bits maps that
    identity to  (W+Z)/2 * p^2 + ((B-A) - (W+Z)) * p + (A - B + W) = 0,
    whose smaller root is the estimate."""
    Z = W = A = B = 0
    for axis in (1, 0):  # horizontal, then vertical neighbours
        for c in range(arr.shape[2]):
            plane = arr[:, :, c]
            if axis == 1:
                u, v = plane[:, :-1], plane[:, 1:]
            else:
                u, v = plane[:-1, :], plane[1:, :]
            d = (u >> 1).astype(np.int16) - (v >> 1).astype(np.int16)
            s, t = (u & 1).astype(bool), (v & 1).astype(bool)
            same = d == 0
            Z += int(np.count_nonzero(same & (s == t)))
            W += int(np.count_nonzero(same & (s != t)))
            gt, lt = d > 0, d < 0
            st10 = s & ~t
            st01 = ~s & t
            A += int(np.count_nonzero((gt & st10) | (lt & st01)))
            B += int(np.count_nonzero((gt & st01) | (lt & st10)))
    pairs = Z + W + A + B
    if pairs == 0 or (W + Z) == 0:
        return None
    qa = (W + Z) / 2.0
    qb = (B - A) - (W + Z)
    qc = (A - B) + W
    disc = qb * qb - 4 * qa * qc
    if disc < 0:
        p = -qb / (2 * qa)
    else:
        root = disc ** 0.5
        r1, r2 = (-qb - root) / (2 * qa), (-qb + root) / (2 * qa)
        p = min(r1, r2, key=abs)
    return round(float(min(1.0, max(0.0, p))), 4)


def _leading_run_scan(arr: np.ndarray) -> dict | None:
    """Looks for a short sequential payload at the start of the scan order.

    The histogram tests need thousands of replaced samples to react; a
    one-line message in a 1 MP screenshot changes a few dozen pixels and is
    invisible to them. In synthetic images (screenshots, graphics, flat
    renders) almost every pixel has at least one identical 4-neighbour, so
    a pixel whose LSBs were overwritten stands out as differing from *all*
    its neighbours. Sequential embedders write from the top-left corner in
    row-major order, so the test compares the anomaly density of the first
    K pixels against the stretch that follows, for a sweep of K, and calls
    it when the leading run is dense and what follows is not.

    Returns None when the image is not flat-structured enough for the test
    to mean anything (a photo has no identical neighbours anywhere)."""
    h, w, _ = arr.shape
    if h * w < 2 * _RUN_MIN_PIXELS:
        return None
    same = np.zeros((h, w), dtype=bool)
    eq = lambda a, b: np.all(a == b, axis=2)  # noqa: E731
    same[:, 1:] |= eq(arr[:, 1:], arr[:, :-1])
    same[:, :-1] |= eq(arr[:, :-1], arr[:, 1:])
    same[1:, :] |= eq(arr[1:], arr[:-1])
    same[:-1, :] |= eq(arr[:-1], arr[1:])
    anomaly = ~same
    if float(anomaly.mean()) > _RUN_MAX_BASELINE:
        return None

    stream = anomaly.reshape(-1)
    prefix = np.concatenate(([0], np.cumsum(stream, dtype=np.int64)))
    n = stream.size
    best = None
    k = _RUN_MIN_PIXELS
    while k <= n // 2:
        lead = (prefix[k] - prefix[0]) / k
        follow = (prefix[2 * k] - prefix[k]) / k
        if (prefix[k] >= _RUN_MIN_ANOMALIES and lead >= _RUN_MIN_DENSITY
                and follow <= lead * _RUN_FOLLOW_RATIO):
            if best is None or lead - follow > best[0]:
                best = (lead - follow, k, lead, follow)
        k = int(k * 1.5) + 1
    if best is None:
        return {"found": False}

    _, k, lead, follow = best
    # Trim the run to the last anomaly inside the window that still has a
    # dense neighbourhood, so the reported extent is the payload, not 2K.
    window = _RUN_MIN_PIXELS
    end = k
    for j in range(min(2 * k, n) - 1, 0, -1):
        if stream[j] and (prefix[j + 1] - prefix[max(0, j + 1 - window)]) >= window * _RUN_MIN_DENSITY / 2:
            end = j + 1
            break
    anomalies = int(prefix[end])
    return {
        "found": True,
        "pixels": int(end),
        "anomalies": anomalies,
        "density": round(anomalies / end, 3),
        "follow": round(float(follow), 3),
        "row0": 0,
        "row1": int((end - 1) // w),
        "col1": int(w - 1 if end > w else end - 1),
    }


# ---------------------------------------------------------------------------
# 4. Payload recovery (best effort)
# ---------------------------------------------------------------------------
def _recover_payload(arr: np.ndarray, labels: list[str], limit_pixels: int | None,
                     min_unframed_chars: int = 2 * _RECOVER_MIN_TEXT_CHARS) -> dict:
    """Reads the LSB stream back and tries the framings simple tools use.

    Recognized framed text is recovered. Bare printable text is returned as
    an unconfirmed candidate and cannot establish a payload signature. Both
    use separate minimum lengths because unframed text has no declared size.
    """
    # Some simple encoders use each near-opaque alpha value as a multi-bit
    # symbol rather than changing one independent bit plane. This must run
    # before the ordinary plane readers below because reading plane 0/1/2 in
    # isolation destroys the original symbol order.
    alpha_recovery = _recover_alpha_symbols(arr, labels)
    if alpha_recovery is not None:
        return alpha_recovery

    flat = arr.reshape(-1, arr.shape[2])
    if limit_pixels:
        flat = flat[:limit_pixels]
    if flat.size < 8 * _RECOVER_MIN_TEXT_CHARS:
        return _no_recovery("Too few samples to read back.")

    upper = [label.upper() for label in labels]
    layouts: list[tuple[str, tuple[int, ...]]] = []
    seen: set[tuple[int, ...]] = set()

    def add_layout(name: str, indices):
        indices = tuple(indices)
        if indices and indices not in seen:
            seen.add(indices)
            layouts.append((name, indices))

    add_layout("/".join(labels) + " interleaved", range(len(labels)))
    if all(channel in upper for channel in ("R", "G", "B")):
        rgb = tuple(upper.index(channel) for channel in ("R", "G", "B"))
        add_layout("RGB interleaved", rgb)
        add_layout("BGR interleaved", reversed(rgb))
        if "A" in upper:
            a = upper.index("A")
            add_layout("RGBA interleaved", (*rgb, a))
            add_layout("BGRA interleaved", (rgb[2], rgb[1], rgb[0], a))
    for index, label in enumerate(labels):
        add_layout(f"{label} channel only", (index,))

    best = None
    framed_binary = None
    bit_depth = arr.dtype.itemsize * 8
    for plane in range(min(3, bit_depth)):
        for layout_name, indices in layouts:
            samples_per_pixel = len(indices)
            max_pixels = (_RECOVER_MAX_BYTES * 8 + samples_per_pixel - 1) // samples_per_pixel
            samples = flat[:max_pixels, list(indices)].reshape(-1)
            bits = ((samples >> plane) & 1).astype(np.uint8)
            bits = bits[: bits.size // 8 * 8]
            if bits.size < 8 * _RECOVER_MIN_TEXT_CHARS:
                continue
            for order in ("msb-first", "lsb-first"):
                packed_bits = (
                    bits if order == "msb-first"
                    else bits.reshape(-1, 8)[:, ::-1].reshape(-1)
                )
                data = np.packbits(packed_bits).tobytes()
                for text, method, length, is_text, framed in _parse_framings(data):
                    layout = (
                        f"{method}; {layout_name}, bit plane {plane}, row-major, {order}"
                    )
                    if not is_text:
                        if framed_binary is None:
                            framed_binary = (layout, length)
                        continue
                    floor = _RECOVER_MIN_TEXT_CHARS if framed else min_unframed_chars
                    if len(text) < floor:
                        continue
                    candidate = (len(text), text, layout, length, framed)
                    if best is None or (int(framed), len(text)) > (int(best[4]), best[0]):
                        best = candidate

    if best and best[4]:
        _, text, method, length, _ = best
        return {
            "recovered": True,
            "confirmed": True,
            "candidate": False,
            "text": text,
            "method": method,
            "length_bytes": length,
            "note": "Recovered using a recognized payload framing; the bytes were not otherwise interpreted.",
        }
    if framed_binary:
        layout, length = framed_binary
        return {
            "recovered": False, "confirmed": True, "candidate": False,
            "text": None, "method": layout, "length_bytes": length,
            "note": f"A payload signature was found ({layout}) but its body does not "
                    "decode as text - it may be encrypted or compressed by the embedding tool. "
                    "The recognized framing is an indicator; the content cannot be read here.",
        }
    if best:
        _, text, method, length, _ = best
        return {
            "recovered": False,
            "confirmed": False,
            "candidate": True,
            "text": text,
            "method": method,
            "length_bytes": length,
            "note": (
                "Unframed printable text was read from the LSB stream, but no recognized payload "
                "structure confirms it. Random pixel noise can decode as printable characters; "
                "this candidate is not counted as a payload signature or suspicious indicator."
            ),
        }
    return _no_recovery(
        "The first three low bit planes do not decode as text in the common RGB, BGR, "
        "individual-channel or alpha-channel layouts. The payload may be encrypted, "
        "compressed, scattered by a key, or stored with a tool-specific transform."
    )


def _recover_alpha_symbols(arr: np.ndarray, labels: list[str]) -> dict | None:
    """Recover text encoded as compact near-opaque alpha symbols.

    A known lightweight layout maps each payload symbol to ``base + value``
    in a short alpha prefix. For example, values 245..252 carry three bits
    per pixel. Both symbol-bit and output-byte bit orders are tried, but a
    result is accepted only when the entire byte sequence is strict printable
    UTF-8 or has the strong alternating-zero shape of UTF-16 text. This keeps
    an arbitrary transparency edge from being presented as decoded content.
    """
    prefix = _alpha_prefix_scan(arr, labels)
    if not prefix or not prefix.get("found"):
        return None

    upper = [label.upper() for label in labels]
    alpha = arr[:, :, upper.index("A")].reshape(-1)[:prefix["pixels"]]
    base = int(alpha.min())
    symbols = alpha.astype(np.int64, copy=False) - base
    max_symbol = int(symbols.max(initial=0))
    if max_symbol < 1 or max_symbol > 15:
        return None
    depth = max(1, max_symbol.bit_length())
    if depth > 4:
        return None

    candidates = []
    for symbol_order, planes in (
        ("LSB-first symbols", range(depth)),
        ("MSB-first symbols", range(depth - 1, -1, -1)),
    ):
        bits = np.stack([((symbols >> plane) & 1) for plane in planes], axis=1)
        bits = bits.reshape(-1).astype(np.uint8, copy=False)
        bits = bits[: bits.size // 8 * 8]
        if bits.size < 8 * _RECOVER_MIN_TEXT_CHARS:
            continue
        for byte_order in ("MSB-first bytes", "LSB-first bytes"):
            packed_bits = (
                bits if byte_order == "MSB-first bytes"
                else bits.reshape(-1, 8)[:, ::-1].reshape(-1)
            )
            data = np.packbits(packed_bits).tobytes()
            decoded = _decode_alpha_symbol_text(data)
            if decoded is None:
                continue
            text, encoding, length, score = decoded
            method = (
                f"near-opaque alpha symbols (base {base}, {depth} bits/pixel, "
                f"{symbol_order}, {byte_order}, {encoding})"
            )
            candidates.append((score, len(text), text, method, length))

    if not candidates:
        return None
    _, _, text, method, length = max(candidates)
    return {
        "recovered": True,
        "confirmed": True,
        "candidate": False,
        "text": text,
        "method": method,
        "length_bytes": length,
        "note": (
            "Decoded directly from the compact alpha-channel symbol prefix; "
            "no decryption or language guessing was used."
        ),
    }


def _decode_alpha_symbol_text(data: bytes) -> tuple[str, str, int, int] | None:
    """Return the strongest strict text interpretation of an alpha stream."""
    candidates = []

    utf8_data = data.rstrip(b"\x00")
    try:
        text = utf8_data.decode("utf-8")
    except UnicodeDecodeError:
        text = ""
    if _strict_printable_text(text):
        candidates.append((text, "UTF-8", len(utf8_data), len(text) * 10))

    even_data = data[:len(data) // 2 * 2]
    if even_data:
        zero_even = sum(byte == 0 for byte in even_data[0::2]) / (len(even_data) / 2)
        zero_odd = sum(byte == 0 for byte in even_data[1::2]) / (len(even_data) / 2)
        for encoding, zero_shape in (
            ("UTF-16LE", zero_odd),
            ("UTF-16BE", zero_even),
        ):
            # A BOM or a mostly-zero high-byte lane makes this interpretation
            # objectively distinguishable from random 16-bit code points.
            has_bom = even_data.startswith((b"\xff\xfe", b"\xfe\xff"))
            if not has_bom and zero_shape < 0.6:
                continue
            try:
                text = even_data.decode(encoding.lower()).rstrip("\x00")
            except UnicodeDecodeError:
                continue
            if _strict_printable_text(text):
                score = len(text) * 10 + round(zero_shape * 20) + 20
                candidates.append((text, encoding, len(even_data), score))

    return max(candidates, key=lambda item: (item[3], len(item[0]))) if candidates else None


def _strict_printable_text(text: str) -> bool:
    if len(text) < _RECOVER_MIN_TEXT_CHARS:
        return False
    if not all(ch.isprintable() or ch in "\t\n\r" for ch in text):
        return False
    meaningful = sum(ch.isalpha() or ch.isdigit() for ch in text)
    return meaningful >= max(2, len(text) // 2)


def _no_recovery(note: str) -> dict:
    return {
        "recovered": False, "confirmed": False, "candidate": False,
        "text": None, "method": None, "length_bytes": None, "note": note,
    }


def _parse_framings(data: bytes):
    """Yields (text, method, payload length, is_text, framed) for each
    framing that parses. is_text is False when the framing is valid but the
    body is not (mostly) decodable text; framed is False for bare text with
    no header or length to check against."""
    # "Steg" + uint32 version + uint32 length + payload (a common toy-tool layout).
    if data[:4] == b"Steg" and len(data) >= 12:
        version = int.from_bytes(data[4:8], "big")
        length = int.from_bytes(data[8:12], "big")
        if 0 < length <= len(data) - 12:
            # A framed payload has an exact byte length, so leading/trailing
            # whitespace is message content and must not be stripped.  Apart
            # from changing the recovered text, stripping could make a short
            # payload fail the printable-byte ratio check (for example the
            # nine-byte text ``"who i am "`` becomes eight bytes).
            text = _clean_text(data[12:12 + length], strip_edges=False)
            yield (text, f'"Steg" header (version {version}, length {length})', length,
                   _looks_like_text(text, length), True)

    # The online encoder used by the supplied failing sample stores:
    #   ASCII "iOs", NUL, uint32 little-endian payload length, payload bytes.
    # Its five-byte "hello" sample changes only 56 of almost one million RGB
    # samples, far below every statistical detector's sensitivity.  A strict
    # magic+length parser is therefore the correct and deterministic decoder.
    if len(data) >= 9 and data[:3].lower() == b"ios" and data[3] == 0:
        length = int.from_bytes(data[4:8], "little")
        if 0 < length <= len(data) - 8:
            text = _clean_text(data[8:8 + length], strip_edges=False)
            yield (
                text,
                f'"iOs\\0" header + 32-bit little-endian length ({length} bytes)',
                length,
                _looks_like_text(text, length),
                True,
            )

    # uint32 big- or little-endian length prefix, then payload. Both orders
    # are common in small teaching tools and mobile stego applications.
    if len(data) >= 5:
        for byte_order in ("big", "little"):
            length = int.from_bytes(data[:4], byte_order)
            if 0 < length <= len(data) - 4:
                text = _clean_text(data[4:4 + length], strip_edges=False)
                is_text = _looks_like_text(text, length)
                # Yield a structurally valid length frame even when its body
                # is not text.  This both identifies encrypted/compressed
                # payloads honestly and makes the behaviour match the
                # explicit "Steg" framing above.  BabalTools uses the
                # big-endian form over interleaved RGB LSBs.
                yield (
                    text,
                    f"32-bit {byte_order}-endian length prefix ({length} bytes)",
                    length,
                    is_text,
                    True,
                )

    # A binary payload may have no text or length header but still starts with
    # a strong file signature. Four or more fixed bytes are used to keep the
    # chance of a random LSB stream matching negligible.
    for signature, description in (
        (b"\x89PNG\r\n\x1a\n", "embedded PNG signature"),
        (b"\xff\xd8\xff\xe0", "embedded JPEG/JFIF signature"),
        (b"\xff\xd8\xff\xe1", "embedded JPEG/EXIF signature"),
        (b"\xff\xd8\xff\xdb", "embedded JPEG signature"),
        (b"PK\x03\x04", "embedded ZIP signature"),
        (b"%PDF-", "embedded PDF signature"),
        (b"GIF87a", "embedded GIF87a signature"),
        (b"GIF89a", "embedded GIF89a signature"),
        (b"\x1f\x8b\x08", "embedded gzip signature"),
    ):
        if data.startswith(signature):
            yield "", description, None, False, True

    # Text up to the first NUL / known delimiter / undecodable byte.
    body = data
    cut = len(body)
    for delim in _RECOVER_DELIMITERS:
        i = body.find(delim)
        if i != -1:
            cut = min(cut, i)
    text = _clean_text(body[:cut], stop_at_control=True)
    # Unframed text has no length to check against, so it needs a longer
    # run before it is believed: four random bytes are printable ~2% of
    # the time, eight are not.
    if len(text) >= 2 * _RECOVER_MIN_TEXT_CHARS:
        yield text, "delimiter- or NUL-terminated text", len(text.encode("utf-8")), True, False


def _looks_like_text(text: str, length_bytes: int) -> bool:
    """A framed body counts as text when nearly all of its bytes survived
    the printable-UTF-8 clean-up (multi-byte scripts yield fewer characters
    than bytes, so the comparison is on re-encoded length)."""
    if not text:
        return False
    return len(text.encode("utf-8")) >= 0.9 * length_bytes


def _clean_text(raw: bytes, stop_at_control: bool = False,
                strip_edges: bool = True) -> str:
    """UTF-8 decode that keeps printable characters (plus tab/newline) and,
    when asked, stops at the first control byte instead of skipping it."""
    text = raw.decode("utf-8", errors="ignore" if not stop_at_control else "replace")
    out = []
    for ch in text:
        if ch in "\t\n\r" or (ch.isprintable() and ch != "\ufffd"):
            out.append(ch)
        elif stop_at_control:
            break
    cleaned = "".join(out)
    return cleaned.strip() if strip_edges else cleaned


def _save_lsb_preview(arr: np.ndarray, run: dict | None = None) -> str:
    """Writes the amplified LSB plane (each channel's lowest bit as 0/255)
    as a viewing copy. Nearest-neighbour reduction keeps the noise-vs-
    structure contrast a reviewer is looking for. A detected leading run is
    outlined, since a one-row payload is otherwise invisible at preview
    size."""
    bits = ((arr & 1) * 255).astype(np.uint8)
    if bits.shape[2] == 1:
        bits = np.repeat(bits, 3, axis=2)
    elif bits.shape[2] == 2:
        bits = np.repeat(bits[:, :, :1], 3, axis=2)
    elif bits.shape[2] > 3:
        bits = bits[:, :, :3]
    plane = Image.fromarray(bits, "RGB")
    scale = 1.0
    if max(plane.size) > STEGO_PREVIEW_MAX_EDGE:
        scale = STEGO_PREVIEW_MAX_EDGE / max(plane.size)
        plane = plane.resize(
            (max(1, round(plane.width * scale)), max(1, round(plane.height * scale))),
            Image.Resampling.NEAREST,
        )
    if run and run.get("found"):
        draw = ImageDraw.Draw(plane)
        pad = max(4, round(6 * scale))
        x1 = round(run["col1"] * scale)
        y1 = round(run["row1"] * scale)
        # A run that wraps past the first row covers whole rows: box the band.
        if run["row1"] > 0:
            x1 = plane.width - 1
        box = (0, 0, min(plane.width - 1, x1 + pad), min(plane.height - 1, y1 + pad))
        draw.rectangle(box, outline=(255, 40, 40), width=max(2, round(3 * scale)))
    filename = f"{uuid.uuid4().hex}.png"
    plane.save(STEGO_DIR / filename, "PNG", compress_level=3)
    return f"/static/stego/{filename}"


# ---------------------------------------------------------------------------
# 3. Size sanity
# ---------------------------------------------------------------------------
def _size_sanity(raw_bytes: bytes, width: int, height: int) -> dict:
    if not width or not height:
        return {"suspicious": False, "detail": ""}
    if len(raw_bytes) > (width * height * 3) * 1.5:
        return {
            "suspicious": True,
            "detail": "File size is unusually large relative to its pixel dimensions.",
        }
    return {"suspicious": False, "detail": ""}
