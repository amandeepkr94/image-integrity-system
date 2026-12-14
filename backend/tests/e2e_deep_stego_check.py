"""Exercise real extraction through Nginx, the API, PostgreSQL and downloads.

Run inside the rebuilt backend: python tests/e2e_deep_stego_check.py
Only synthetic images and temporary cases created here are deleted.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import requests
from PIL import Image

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"


def main():
    base = "http://frontend"
    session = requests.Session()
    response = session.post(f"{base}/api/auth/login", json={
        "username": os.environ.get("ADMIN_USERNAME", "admin"),
        "password": os.environ["ADMIN_PASSWORD"],
    }, timeout=30)
    response.raise_for_status()
    case_ids, artifacts = [], []

    def upload(path, mime):
        response = session.post(f"{base}/api/analyze", files={"file": (path.name, path.read_bytes(), mime)}, timeout=240)
        response.raise_for_status()
        report = response.json()
        case_ids.append(report["record_id"])
        return report

    def verify_payload(case_id, result, expected):
        assert result["record_id"] == case_id
        assert result.get("risk_assessment")
        stego = result["steganography"]
        assert stego["verdict"] == "payload_recovered", stego.get("password_recovery")
        recovery = stego["payload_recovery"]
        payload_url = recovery["download_url"]
        artifacts.append(STATIC_DIR / payload_url.split("/static/", 1)[1])
        downloaded = session.get(base + payload_url, timeout=30)
        downloaded.raise_for_status()
        assert downloaded.content == expected
        fetched = session.get(f"{base}/api/report/{case_id}", timeout=30)
        fetched.raise_for_status()
        assert fetched.json()["steganography"]["payload_recovery"] == recovery
        password_result = stego.get("password_recovery") or {}
        if password_result:
            assert password_result["sha256"] == hashlib.sha256(expected).hexdigest()
            assert "passphrase" not in password_result
        return recovery

    try:
        with tempfile.TemporaryDirectory(prefix="iiads-recovery-e2e-") as temp_name:
            root = Path(temp_name)
            pixels = np.random.default_rng(9470).integers(0, 256, (256, 256, 3), dtype=np.uint8)
            cover = root / "cover.jpg"
            Image.fromarray(pixels).save(cover, quality=95)

            def embed(name, payload, password):
                source, destination = root / "payload.txt", root / name
                source.write_bytes(payload)
                subprocess.run(["steghide", "embed", "-cf", str(cover), "-ef", str(source), "-sf", str(destination), "-p", password, "-f"], check=True, capture_output=True, timeout=20)
                return destination

            expected = "  Known custom recovery: नमस्ते\n".encode("utf-8")
            secret = "synthetic-case-passphrase-9470"
            report = upload(embed("custom.jpg", expected, secret), "image/jpeg")
            case_id = report["record_id"]
            endpoint = f"{base}/api/report/{case_id}/steganography"
            # Options and manual recovery work immediately after upload, without
            # requiring any statistical detector to recommend password recovery.
            options = session.get(endpoint + "/recovery-options", timeout=30)
            options.raise_for_status()
            assert options.json()["supported"] and options.json()["available"] and options.json()["builtin_available"]
            assert requests.get(endpoint + "/recovery-options", timeout=30).status_code == 401
            assert requests.post(endpoint + "/password-recovery", timeout=30).status_code == 401
            for filename, content, status in (("words.exe", b"guess", 422), ("words.txt", b"", 422), ("words.txt", b"\x00\xff", 422)):
                invalid = session.post(endpoint + "/password-recovery", data={"wordlist_source": "custom"}, files={"wordlist": (filename, content, "text/plain")}, timeout=30)
                assert invalid.status_code == status, invalid.text
            wrong = session.post(endpoint + "/password-recovery", data={"wordlist_source": "custom"}, files={"wordlist": ("wrong.txt", b"definitely-not-the-password\n", "text/plain")}, timeout=150)
            wrong.raise_for_status()
            assert wrong.json()["steganography"]["password_recovery"]["status"] == "not_found", wrong.text
            # A BOM and Windows line endings must not become part of passwords.
            wordlist = ("\ufeffwrong\r\n" + secret + "\r\n").encode("utf-8")
            recovered = session.post(endpoint + "/password-recovery", data={"wordlist_source": "custom"}, files={"wordlist": ("case-words.txt", wordlist, "text/plain")}, timeout=150)
            recovered.raise_for_status()
            recovery = verify_payload(case_id, recovered.json(), expected)
            assert recovery["text"] == expected.decode("utf-8")
            print("custom_wordlist_wrong_then_correct_bom_crlf_unicode_download_reload PASS", flush=True)
            repeat = session.post(endpoint + "/deep-scan", timeout=240)
            repeat.raise_for_status()
            assert repeat.json()["steganography"]["verdict"] == "payload_recovered"
            print("repeat_scan_preserves_payload PASS", flush=True)

            default_payload = b"Default dictionary recovered this message."
            report = upload(embed("default.jpg", default_payload, "password123"), "image/jpeg")
            case_id = report["record_id"]
            recovered = session.post(f"{base}/api/report/{case_id}/steganography/password-recovery", data={"wordlist_source": "builtin"}, timeout=150)
            recovered.raise_for_status()
            verify_payload(case_id, recovered.json(), default_payload)
            print("default_dictionary_recovery PASS", flush=True)

            binary_payload = bytes(range(256)) * 2
            report = upload(embed("binary.jpg", binary_payload, ""), "image/jpeg")
            case_id = report["record_id"]
            recovered = session.post(f"{base}/api/report/{case_id}/steganography/deep-scan", timeout=240)
            recovered.raise_for_status()
            recovery = verify_payload(case_id, recovered.json(), binary_payload)
            assert recovery["text"] is None
            print("deep_scan_binary_download PASS", flush=True)

            png = root / "clean.png"
            Image.new("RGB", (128, 128), (100, 120, 160)).save(png)
            report = upload(png, "image/png")
            case_id = report["record_id"]
            deep = session.post(f"{base}/api/report/{case_id}/steganography/deep-scan", timeout=240)
            deep.raise_for_status()
            tools = deep.json()["steganography"]["deep_scan"]["tools"]
            assert tools["stegexpose"]["status"] == "completed"
            assert tools["steghide"]["status"] == "not_applicable"
            print("png_stegexpose_format_routing PASS", flush=True)
    finally:
        for case_id in case_ids:
            deleted = session.delete(f"{base}/api/report/{case_id}", timeout=30)
            deleted.raise_for_status()
        assert all(not path.exists() for path in artifacts), "A recovered artifact survived case deletion"
        print("temporary_case_and_payload_cleanup PASS", flush=True)


if __name__ == "__main__":
    main()
