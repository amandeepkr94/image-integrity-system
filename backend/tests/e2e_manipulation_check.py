"""Exercise editing analysis with isolated DB/storage and no provider calls.

Run inside the backend container: python tests/e2e_manipulation_check.py
Only synthetic test cases are created; their artifacts are deleted afterwards.
"""
from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_manipulation import _textured_control


def main():
    with tempfile.TemporaryDirectory(prefix="iiads-editing-e2e-") as temp_name:
        root = Path(temp_name)
        environment = os.environ.copy()
        environment.update({
            "DATABASE_URL": f"sqlite:///{root / 'test.db'}",
            "IIADS_STATIC_DIR": str(root / "static"),
            "REDIS_URL": "", "ADMIN_USERNAME": "editing_test_admin",
            "ADMIN_PASSWORD": "SyntheticEditingTest9470!", "REQUIRE_AUTH": "true",
            "SOURCE_SEARCH_ENABLED": "false", "ENABLE_REVERSE_GEOCODING": "false",
            "ENABLE_EXTERNAL_IMAGE_UPLOADS": "false",
            "SIGHTENGINE_API_USER": "", "SIGHTENGINE_API_SECRET": "",
            "MOBILEAPI_KEY": "", "SERPAPI_KEY": "", "TINEYE_API_KEY": "",
            "TINEYE_API_SECRET": "", "PIMEYES_API_KEY": "",
        })
        base = "http://127.0.0.1:8001"
        session = requests.Session()
        session.trust_env = False
        cases, previews = [], []
        with (root / "server.log").open("w+") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
                env=environment, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                ready = False
                for _ in range(100):
                    if server.poll() is not None:
                        raise AssertionError("Isolated test backend did not start")
                    try:
                        ready = session.get(base + "/api/health", timeout=1).ok
                    except requests.RequestException:
                        pass
                    if ready:
                        break
                    time.sleep(0.1)
                assert ready, "Isolated backend readiness timed out"
                login = session.post(base + "/api/auth/login", json={
                    "username": environment["ADMIN_USERNAME"], "password": environment["ADMIN_PASSWORD"],
                }, timeout=20)
                login.raise_for_status()

                original = _textured_control()
                edited = original.copy()
                edited.paste(original.crop((60, 70, 210, 220)), (300, 280))
                reports = []
                for name, image in (("control.png", original), ("copy-move.png", edited)):
                    encoded = io.BytesIO()
                    image.save(encoded, "PNG")
                    request_id = str(uuid.uuid4())
                    response = session.post(base + "/api/analyze", files={
                        "file": (name, encoded.getvalue(), "image/png"),
                    }, headers={"X-Analysis-Request-Id": request_id}, timeout=240)
                    response.raise_for_status()
                    report = response.json()
                    cases.append(report["record_id"])
                    reports.append(report)
                    assert "manipulation" in report
                    health = report["analysis_health"]
                    modules = {module["module"]: module["status"] for module in health["modules"]}
                    assert "Editing / manipulation indicators" in modules
                    assert modules["PNG pixel variation"] == "complete", modules
                    assert modules["Subject/background split"] == "not_applicable", modules
                    assert modules["Reverse image search"] == "limited", modules
                    assert health["not_applicable"] == 1
                    assert report["risk_assessment"]["score_method"] == "IIADS review points v2"
                    assert report["ai_deepfake"]["available"] is False
                    recovery = session.get(base + f"/api/analyze/status/{request_id}", timeout=20)
                    recovery.raise_for_status()
                    recovery = recovery.json()
                    assert recovery["status"] == "complete"
                    assert recovery["record_id"] == report["record_id"]
                    assert recovery["modules"]["source_search"]["status"] == modules["Reverse image search"]
                assert reports[0]["manipulation"]["checks"]["clone_detection"]["status"] != "review"
                report = reports[1]
                result = report["manipulation"]
                assert result["status"] == "review"
                assert result["checks"]["clone_detection"]["status"] == "review"
                assert report["risk_assessment"]["dashboard"]["manipulation"] == "Review recommended"
                assert len(result["checks"]["clone_detection"]["regions"]) >= 2
                preview = session.get(base + result["preview_url"], timeout=20)
                preview.raise_for_status()
                assert preview.content.startswith(b"\xff\xd8\xff")
                previews.append(root / "static" / result["preview_url"].split("/static/", 1)[1])
                fetched = session.get(base + f"/api/report/{report['record_id']}", timeout=20)
                fetched.raise_for_status()
                assert fetched.json()["manipulation"] == result
                pdf = session.get(base + f"/api/report/{report['record_id']}/pdf", timeout=60)
                pdf.raise_for_status()
                assert pdf.content.startswith(b"%PDF-")
                print("Real upload -> edited/control analysis -> dashboard review PASS", flush=True)
                print("Marked-region download, saved report reload and PDF export PASS", flush=True)
            finally:
                try:
                    for case_id in cases:
                        deleted = session.delete(base + f"/api/report/{case_id}", timeout=20)
                        deleted.raise_for_status()
                    assert all(not path.exists() for path in previews), "Editing preview survived case deletion"
                    print("Synthetic case and editing artifact cleanup PASS", flush=True)
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)


if __name__ == "__main__":
    main()
