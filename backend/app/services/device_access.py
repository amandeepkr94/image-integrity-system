"""Tracks which machines this deployment has been used from."""
import datetime as dt
import ipaddress
import logging
import re
import socket

from sqlalchemy.orm import Session

from app.config import TRACK_DEVICE_ACCESS
from app.models import DeviceAccess

logger = logging.getLogger(__name__)

_DNS_TIMEOUT_SECONDS = 2
_MAX_USERNAMES = 10

# Order matters: Edge's UA contains "Chrome", Chrome's contains "Safari".
_BROWSERS = (
    ("Edge", r"Edg[eA]?/"),
    ("Opera", r"OPR/|Opera"),
    ("Samsung Internet", r"SamsungBrowser"),
    ("Chrome", r"Chrome/|CriOS"),
    ("Firefox", r"Firefox/|FxiOS"),
    ("Safari", r"Safari/"),
    ("curl", r"^curl/"),
    ("Python", r"python-requests|httpx|urllib"),
)

_OPERATING_SYSTEMS = (
    ("Windows 11 / 10", r"Windows NT 10\.0"),
    ("Windows 8.1", r"Windows NT 6\.3"),
    ("Windows 7", r"Windows NT 6\.1"),
    ("Windows", r"Windows"),
    ("Android", r"Android"),
    ("iOS", r"iPhone|iPad|iPod"),
    ("macOS", r"Mac OS X|Macintosh"),
    ("Linux", r"Linux|X11"),
)


def parse_user_agent(user_agent: str | None) -> dict:
    ua = (user_agent or "").strip()
    if not ua:
        return {"browser": None, "operating_system": None, "device_type": "Unknown"}

    browser = next((name for name, pattern in _BROWSERS if re.search(pattern, ua)), None)
    os_name = next((name for name, pattern in _OPERATING_SYSTEMS if re.search(pattern, ua)), None)

    if re.search(r"iPad|Tablet", ua):
        device_type = "Tablet"
    elif re.search(r"Mobile|Android|iPhone", ua):
        device_type = "Mobile"
    elif browser or os_name:
        device_type = "Desktop"
    else:
        device_type = "Unknown"

    return {"browser": browser, "operating_system": os_name, "device_type": device_type}


def _hostname_for(ip: str) -> str | None:
    if not ip or ip in ("unknown", "testclient"):
        return None
    try:
        socket.setdefaulttimeout(_DNS_TIMEOUT_SECONDS)
        return socket.gethostbyaddr(ip)[0]
    except Exception:  # noqa: BLE001
        return None
    finally:
        socket.setdefaulttimeout(None)


def client_ip(request) -> str:
    if request is None:
        return "unknown"
    # X-Forwarded-For is client-controlled; only the first entry, added by the
    # nearest proxy, is worth anything.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return getattr(request.client, "host", None) or "unknown"


def record(db: Session, request, username: str | None, *, event: str) -> None:
    """Upserts this caller's device row. `event` is "login" or "case"."""
    if not TRACK_DEVICE_ACCESS or request is None:
        return

    try:
        ip = client_ip(request)
        user_agent = request.headers.get("user-agent", "")
        now = dt.datetime.utcnow()

        # Keyed on IP *and* user agent: one office IP is often several machines.
        row = (
            db.query(DeviceAccess)
            .filter(DeviceAccess.ip_address == ip, DeviceAccess.user_agent == user_agent)
            .first()
        )

        if row is None:
            row = DeviceAccess(
                ip_address=ip,
                user_agent=user_agent,
                hostname=_hostname_for(ip),   # only on first sight; DNS is slow
                first_seen_at=now,
                login_count=0,
                case_count=0,
                **parse_user_agent(user_agent),
            )
            db.add(row)

        row.last_seen_at = now
        if event == "login":
            row.login_count = (row.login_count or 0) + 1
        elif event == "case":
            row.case_count = (row.case_count or 0) + 1

        if username:
            seen = [u for u in (row.usernames or "").split(",") if u]
            if username in seen:
                seen.remove(username)
            seen.append(username)
            row.usernames = ",".join(seen[-_MAX_USERNAMES:])

        db.commit()
    except Exception as exc:  # noqa: BLE001
        # Accounting must never break the thing being accounted for.
        logger.warning("Could not record device access: %s", exc)
        db.rollback()


def list_devices(db: Session) -> list[dict]:
    rows = db.query(DeviceAccess).order_by(DeviceAccess.last_seen_at.desc()).all()
    return [
        {
            "id": r.id,
            "ip_address": r.ip_address,
            "hostname": r.hostname,
            "browser": r.browser,
            "operating_system": r.operating_system,
            "device_type": r.device_type,
            "user_agent": r.user_agent,
            "usernames": [u for u in (r.usernames or "").split(",") if u],
            "first_seen_at": r.first_seen_at.isoformat() if r.first_seen_at else None,
            "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
            "login_count": r.login_count or 0,
            "case_count": r.case_count or 0,
            "is_local": _is_private(r.ip_address),
        }
        for r in rows
    ]


def _is_private(ip: str | None) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback
