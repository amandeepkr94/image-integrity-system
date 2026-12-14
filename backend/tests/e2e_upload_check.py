"""Manual Docker integration check for the two upload regressions.

Run while the Compose stack is up:
    python tests/e2e_upload_check.py http://localhost:3000

Inside the backend container the default origin is http://frontend.
Temporary cases are deleted after the assertions complete.
"""
from __future__ import annotations

import io
import json
import os
import sys
import uuid

import numpy as np
import requests
from PIL import Image


def main() -> None:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://frontend").rstrip("/")
    session = requests.Session()
    login = session.post(
        f"{base}/api/auth/login",
        json={
            "username": os.environ.get("ADMIN_USERNAME", "admin"),
            "password": os.environ["ADMIN_PASSWORD"],
        },
        timeout=30,
    )
    print("login", login.status_code)
    login.raise_for_status()

    health = session.get(f"{base}/api/health", timeout=15)
    health.raise_for_status()
    assert health.json()["modules"] == 13
    status = session.get(f"{base}/api/auth/status", timeout=15)
    status.raise_for_status()
    assert status.json()["authenticated"] is True
    print("health_and_session", "ok")

    _check_admin_routes(session, base)

    case_ids: list[int] = []
    try:
        report = _upload_nul_exif(session, base)
        case_ids.append(report["record_id"])
        assert report["metadata"]["camera_device"]["manufacturer"] == "Xiaomi"
        assert report["metadata"]["camera_device"]["model"] == "M2006C3MII"
        assert "\u0000" not in json.dumps(report)
        assert report["steganography"]["external_tools"]["zsteg"]["status"] == "not_applicable"
        print("nul_exif_db_saved", report["case_number"])
        _check_case_routes(session, base, report)

        report = _upload_alpha_symbol_payload(session, base)
        case_ids.append(report["record_id"])
        recovery = report["steganography"]["payload_recovery"]
        assert recovery and recovery["recovered"]
        assert recovery["text"] == "api symbol payload"
        assert "alpha symbols" in recovery["method"]
        assert "UTF-16LE" in recovery["method"]
        print("stego_recovered", recovery["text"])

        report = _upload_babaltools_payload(session, base)
        case_ids.append(report["record_id"])
        recovery = report["steganography"]["payload_recovery"]
        print("babaltools_recovery", json.dumps(recovery, ensure_ascii=False))
        assert recovery and recovery["recovered"]
        assert recovery["text"] == "who i am "
        assert "32-bit big-endian length prefix" in recovery["method"]
        assert "interleaved" in recovery["method"]
        assert "bit plane 0" in recovery["method"]
        print("babaltools_stego_recovered", repr(recovery["text"]))

        report = _upload_ios_payload(session, base)
        case_ids.append(report["record_id"])
        recovery = report["steganography"]["payload_recovery"]
        assert report["steganography"]["verdict"] == "payload_recovered"
        assert recovery and recovery["recovered"]
        assert recovery["text"] == "hello"
        assert '"iOs\\0" header' in recovery["method"]
        assert report["steganography"]["aletheia"]["engine"] == "Aletheia"
        external = report["steganography"]["external_tools"]
        assert external["stegoveritas"]["status"] == "completed", external
        assert external["zsteg"]["status"] == "completed", external
        assert external["binwalk"]["status"] == "completed", external
        print(
            "external_stego_tools",
            external["stegoveritas"]["outcome"],
            external["zsteg"]["outcome"],
            external["binwalk"]["outcome"],
        )
        print("ios_stego_recovered", repr(recovery["text"]))

        report = _upload_zsteg_bmp_payload(session, base)
        case_ids.append(report["record_id"])
        zsteg = report["steganography"]["external_tools"]["zsteg"]
        assert zsteg["status"] == "completed", zsteg
        assert zsteg["outcome"] == "review", zsteg
        assert any(
            candidate["text"] == "ZSTEG VERIFIED PAYLOAD 9470"
            for candidate in zsteg["text_candidates"]
        ), zsteg
        print("zsteg_bmp_recovered", zsteg["text_candidates"][0]["text"])

        for label, report in _upload_phone_formats(session, base):
            case_ids.append(report["record_id"])
            assert report["file"]["detected_format"] == label
            print("phone_format_saved", label, report["case_number"])

        invalid = session.post(
            f"{base}/api/analyze",
            files={"file": ("broken.jpg", b"this is not an image", "image/jpeg")},
            timeout=30,
        )
        assert invalid.status_code == 422, invalid.text
        print("corrupt_image_rejected", invalid.status_code)

        if os.environ.get("IIADS_RUN_LARGE_E2E") == "1":
            report = _upload_large_jpeg(session, base)
            case_ids.append(report["record_id"])
            assert report["file"]["width"] == 9000
            assert report["file"]["height"] == 6000
            print("large_jpeg_saved", report["case_number"], report["file"]["resolution"])
    finally:
        for case_id in case_ids:
            response = session.delete(f"{base}/api/report/{case_id}", timeout=30)
            print("cleanup", case_id, response.status_code)


def _check_admin_routes(session: requests.Session, base: str) -> None:
    system = session.get(f"{base}/api/admin/system", timeout=30)
    system.raise_for_status()
    assert "integrations" in system.json()

    username = f"e2e_{uuid.uuid4().hex[:10]}"
    created = session.post(
        f"{base}/api/admin/users",
        json={
            "username": username,
            "password": "Temporary9470@",
            "full_name": "E2E Temporary User",
            "role": "investigator",
        },
        timeout=30,
    )
    created.raise_for_status()
    user = created.json()
    try:
        updated = session.patch(
            f"{base}/api/admin/users/{user['id']}",
            json={"full_name": "E2E Updated User", "is_active": False},
            timeout=30,
        )
        updated.raise_for_status()
        assert updated.json()["full_name"] == "E2E Updated User"
        assert updated.json()["is_active"] is False
    finally:
        deleted = session.delete(f"{base}/api/admin/users/{user['id']}", timeout=30)
        deleted.raise_for_status()
    print("admin_user_crud", "ok")


def _check_case_routes(session: requests.Session, base: str, report: dict) -> None:
    case_id = report["record_id"]

    history = session.get(f"{base}/api/history", timeout=30)
    history.raise_for_status()
    assert any(row["id"] == case_id for row in history.json())

    fetched = session.get(f"{base}/api/report/{case_id}", timeout=30)
    fetched.raise_for_status()
    assert fetched.json()["hashing"]["sha256"] == report["hashing"]["sha256"]

    preview_url = report["file"]["preview_url"]
    preview = session.get(f"{base}{preview_url}", timeout=30)
    preview.raise_for_status()
    assert preview.content.startswith(b"\xff\xd8\xff")
    assert report["file"]["preview_is_normalized"] is True

    techniques = session.get(f"{base}/api/techniques", timeout=30)
    techniques.raise_for_status()
    catalog = techniques.json()["techniques"]
    assert len(catalog) == 6
    enhanced = session.post(
        f"{base}/api/techniques/{case_id}",
        json={"technique": "gamma", "params": {"gamma": 0.7}},
        timeout=60,
    )
    enhanced.raise_for_status()
    enhanced_payload = enhanced.json()
    assert enhanced_payload["available"] is True
    enhanced_asset = session.get(f"{base}{enhanced_payload['preview_url']}", timeout=30)
    enhanced_asset.raise_for_status()

    source = session.post(
        f"{base}/api/report/{case_id}/sources",
        json={
            "url": "https://example.com/e2e-source",
            "region": "manual",
            "title": "Integration source",
            "found_by": ["manual review"],
            "similarity_percent": 87,
            "note": "Created by the integration check",
        },
        timeout=30,
    )
    source.raise_for_status()
    source_id = source.json()["id"]
    annotated = session.patch(
        f"{base}/api/report/{case_id}/sources/{source_id}",
        json={"assessment": "related", "note": "Verified route behavior"},
        timeout=30,
    )
    annotated.raise_for_status()
    assert annotated.json()["assessment"] == "related"

    pdf = session.get(f"{base}/api/report/{case_id}/pdf", timeout=120)
    pdf.raise_for_status()
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.content.startswith(b"%PDF-") and len(pdf.content) > 1000

    removed = session.delete(
        f"{base}/api/report/{case_id}/sources/{source_id}", timeout=30
    )
    removed.raise_for_status()

    retained = session.post(f"{base}/api/admin/reports/{case_id}/retain", timeout=30)
    retained.raise_for_status()
    assert retained.json()["retained"] is True
    released = session.post(f"{base}/api/admin/reports/{case_id}/release", timeout=30)
    released.raise_for_status()
    assert released.json()["retained"] is False
    print("case_routes_pdf_lifecycle", "ok")


def _upload_nul_exif(session: requests.Session, base: str) -> dict:
    photo = Image.new("RGB", (320, 240), (33, 88, 144))
    exif = Image.Exif()
    exif[271] = "Xiaomi\x00\x00"
    exif[272] = "M2006C3MII\x00"
    output = io.BytesIO()
    photo.save(output, "JPEG", quality=90, exif=exif)
    return _upload(
        session,
        base,
        "IMG_20261013_144225.jpg.jpeg",
        output.getvalue(),
        "image/jpeg",
    )


def _upload_alpha_symbol_payload(session: requests.Session, base: str) -> dict:
    rng = np.random.default_rng(9470)
    pixels = rng.integers(0, 256, (128, 128, 4), dtype=np.uint8)
    pixels[:, :, 3] = 255
    text = "api symbol payload"
    bits = np.unpackbits(
        np.frombuffer(text.encode("utf-16le"), dtype=np.uint8), bitorder="little"
    )
    bits = np.pad(bits, (0, (-bits.size) % 3))
    symbols = (
        bits.reshape(-1, 3) * np.array([1, 2, 4], dtype=np.uint8)
    ).sum(axis=1).astype(np.uint8)
    flat = pixels.reshape(-1, 4)
    flat[: len(symbols), 3] = 245 + symbols
    output = io.BytesIO()
    Image.fromarray(pixels, "RGBA").save(output, "PNG")
    return _upload(session, base, "hidden-alpha-symbols.png", output.getvalue(), "image/png")


def _upload_babaltools_payload(session: requests.Session, base: str) -> dict:
    """Create the framed RGB-LSB layout used by BabalTools' web encoder."""
    message = "who i am "
    payload = message.encode("utf-8")
    framed = len(payload).to_bytes(4, "big") + payload
    bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8), bitorder="big")

    rng = np.random.default_rng(20261024)
    pixels = rng.integers(0, 256, (120, 160, 3), dtype=np.uint8)
    flat = pixels.reshape(-1)
    flat[: bits.size] = (flat[: bits.size] & 0xFE) | bits

    output = io.BytesIO()
    Image.fromarray(pixels, "RGB").save(output, "PNG")
    return _upload(
        session,
        base,
        "babaltools-hidden-message.png",
        output.getvalue(),
        "image/png",
    )


def _upload_ios_payload(session: requests.Session, base: str) -> dict:
    """Create the iOs\0 + uint32-LE framing used by the failing online encoder."""
    message = b"hello"
    framed = b"iOs\x00" + len(message).to_bytes(4, "little") + message
    bits = np.unpackbits(np.frombuffer(framed, dtype=np.uint8), bitorder="big")

    rng = np.random.default_rng(20261025)
    pixels = rng.integers(0, 256, (120, 160, 3), dtype=np.uint8)
    flat = pixels.reshape(-1)
    flat[: bits.size] = (flat[: bits.size] & 0xFE) | bits

    output = io.BytesIO()
    Image.fromarray(pixels, "RGB").save(output, "PNG")
    return _upload(
        session,
        base,
        "online-ios-hidden-message.png",
        output.getvalue(),
        "image/png",
    )


def _upload_zsteg_bmp_payload(session: requests.Session, base: str) -> dict:
    """Embed unframed text in the canonical zsteg RGB/LSB/xy layout."""
    message = b"ZSTEG VERIFIED PAYLOAD 9470"
    bits = np.unpackbits(np.frombuffer(message, dtype=np.uint8), bitorder="big")
    rng = np.random.default_rng(9470)
    pixels = rng.integers(0, 256, (128, 128, 3), dtype=np.uint8)
    flat = pixels.reshape(-1)
    flat[: bits.size] = (flat[: bits.size] & 0xFE) | bits

    output = io.BytesIO()
    Image.fromarray(pixels, "RGB").save(output, "BMP")
    return _upload(
        session,
        base,
        "zsteg-hidden-message.bmp",
        output.getvalue(),
        "image/bmp",
    )


def _upload_phone_formats(session: requests.Session, base: str):
    from pillow_heif import from_pillow

    image = Image.new("RGB", (160, 120), (70, 130, 190))

    heif_output = io.BytesIO()
    from_pillow(image).save(heif_output, quality=80)
    # Deliberately use the wrong suffix to verify content-based detection.
    yield "HEIF", _upload(
        session, base, "phone-export.jpg", heif_output.getvalue(), "image/heic"
    )

    avif_output = io.BytesIO()
    image.save(avif_output, "AVIF", quality=80)
    yield "AVIF", _upload(
        session, base, "phone-export.avif", avif_output.getvalue(), "image/avif"
    )


def _upload_large_jpeg(session: requests.Session, base: str) -> dict:
    image = Image.new("RGB", (9000, 6000), (42, 92, 142))
    output = io.BytesIO()
    image.save(output, "JPEG", quality=88)
    image.close()
    return _upload(
        session, base, "54-megapixel-camera.jpg", output.getvalue(), "image/jpeg"
    )


def _upload(
    session: requests.Session,
    base: str,
    filename: str,
    payload: bytes,
    content_type: str,
) -> dict:
    response = session.post(
        f"{base}/api/analyze",
        files={"file": (filename, payload, content_type)},
        timeout=360,
    )
    print(filename, response.status_code)
    if response.status_code != 200:
        print(response.text[:500])
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    main()
