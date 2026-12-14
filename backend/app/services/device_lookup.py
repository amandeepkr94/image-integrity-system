"""
Section 4 - Device Model Photo & Specs Lookup

Resolves the raw EXIF device model to a canonical device, its summary specs
and a reference photo (downloaded and cached locally). Flow per spec 4.2:
normalize -> cache -> MobileAPI.dev on a miss -> cache the response -> hard
timeout falls back to the no-match state rather than hanging.

The provider is MobileAPI.dev (https://api.mobileapi.dev, docs at
https://mobileapi.dev/docs/). One device search returns the best-matching
device with its summary specification and a product image, so a lookup costs
a single request. That matters because the free plan is 200 requests a month
at about one every 12 seconds: every answer is cached, and a rate-limited or
unreachable provider yields an honest "not resolved" that is retried no more
often than DEVICE_PROVIDER_RETRY_MINUTES.

There is no bundled reference data: without a key, or when the provider has
no match, the card says so. This identifies a hardware model only, never a
person.
"""
import base64
import datetime as dt
import json
import logging
import re
import threading
import time
import uuid

import requests
from sqlalchemy.orm import Session

from app.config import (
    DEVICES_DIR,
    DEVICE_GALLERY_MAX_IMAGES,
    DEVICE_PROVIDER_RETRY_MINUTES,
    DEVICE_SPECS_CACHE_TTL_DAYS,
    MOBILEAPI_KEY,
    MOBILEAPI_ENRICH,
    MOBILEAPI_MIN_INTERVAL_SECONDS,
    MOBILEAPI_TIMEOUT_SECONDS,
    MOBILEAPI_URL,
)
from app.models import DeviceSpecCache
from app.services.serialization import clean_text

logger = logging.getLogger(__name__)

PROVIDER = "mobileapi"
MAX_PHOTO_BYTES = 3 * 1024 * 1024
MAX_SPEC_VALUE_CHARS = 200

# Full-configuration groups on /devices/{id}/, in card order, with the field
# labels the card shows. Fields the provider left blank are dropped.
_SPEC_GROUPS = (
    ("display", "Display", (("type", "Type"), ("size", "Size"), ("resolution", "Resolution"),
                            ("protection", "Protection"), ("other", "Other"))),
    ("platform", "Platform", (("os", "OS"), ("chipset", "Chipset"), ("cpu", "CPU"), ("gpu", "GPU"))),
    ("memory", "Memory", (("internal", "Internal"), ("card_slot", "Card slot"), ("other", "Other"))),
    ("main_camera", "Main camera", (("modules", "Modules"), ("features", "Features"), ("video", "Video"))),
    ("selfie_camera", "Selfie camera", (("modules", "Modules"), ("features", "Features"), ("video", "Video"))),
    ("battery", "Battery", (("type", "Type"), ("charging", "Charging"))),
    ("body", "Body", (("dimensions", "Dimensions"), ("weight", "Weight"), ("build", "Build"),
                      ("sim", "SIM"), ("other", "Other"))),
    ("network", "Network", (("technology", "Technology"), ("speed", "Speed"), ("bands_2g", "2G bands"),
                            ("bands_3g", "3G bands"), ("bands_4g", "4G bands"), ("bands_5g", "5G bands"))),
    ("comms", "Connectivity", (("wlan", "WLAN"), ("bluetooth", "Bluetooth"), ("positioning", "Positioning"),
                               ("nfc", "NFC"), ("radio", "Radio"), ("usb", "USB"))),
    ("sound", "Sound", (("loudspeaker", "Loudspeaker"), ("audio_jack", "3.5mm jack"))),
    ("features", "Features", (("sensors", "Sensors"), ("other", "Other"))),
    ("misc", "Misc", (("model_numbers", "Model numbers"), ("price", "Launch price"),
                      ("sar_us", "SAR (US)"), ("sar_eu", "SAR (EU)"))),
)

# Search-result fields that become spec rows on the card, in display order.
_SPEC_FIELDS = (
    ("screen_resolution", "Display"),
    ("camera", "Main camera"),
    ("hardware", "Hardware"),
    ("storage", "Storage"),
    ("battery_capacity", "Battery"),
    ("weight", "Weight"),
    ("thickness", "Thickness"),
    ("colors", "Colours"),
    ("device_type", "Device type"),
    ("model_numbers", "Model numbers"),
)

# EXIF Make strings, lower-cased, that the provider knows as manufacturers.
# Passing the brand alongside a marketing name is what turns a fuzzy "Redmi
# 6A" search (which returns Redmi A1+/A2+/7A first) into an exact hit.
_KNOWN_MAKES = {
    "samsung", "apple", "google", "oneplus", "xiaomi", "redmi", "poco", "realme",
    "vivo", "oppo", "motorola", "nokia", "huawei", "honor", "asus", "sony", "lg",
    "htc", "lenovo", "zte", "tecno", "infinix", "nothing", "fairphone", "blackberry",
}


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
def normalize_model(raw_model: str | None, manufacturer: str | None = None) -> str:
    """Section 4.2 step 2: trim and canonicalize the EXIF model string into a
    stable cache/lookup key.

    - collapses whitespace and strips punctuation noise
    - drops a duplicated manufacturer prefix ("Samsung SM-G991B" -> "SM-G991B")
    - uppercases, since EXIF casing varies between firmware versions
    """
    if not raw_model:
        return ""
    text = str(raw_model).strip()
    text = re.sub(r"[\x00-\x1f]", "", text)          # stray control bytes
    text = re.sub(r"\s+", " ", text)
    text = text.strip(" -_,;:")

    if manufacturer:
        make = str(manufacturer).strip()
        if make and text.lower().startswith(make.lower()):
            candidate = text[len(make):].strip(" -_")
            if candidate:
                text = candidate

    return text.upper()


def _clean_make(manufacturer: str | None) -> str | None:
    """First word of the EXIF Make, if it names a manufacturer the provider
    indexes ("samsung" from "SAMSUNG ELECTRONICS CO., LTD.")."""
    if not manufacturer:
        return None
    first = re.split(r"[\s,/]+", str(manufacturer).strip().lower())[0]
    return first if first in _KNOWN_MAKES else None


def _looks_like_sku(normalized: str) -> bool:
    """Manufacturer codes (SM-G991B, M2101K6G, XT2223-1, A2650) have digits
    and no spaces; marketing names ("Moto G62 5G", "iPhone 13") have spaces."""
    return " " not in normalized and any(ch.isdigit() for ch in normalized)


# ---------------------------------------------------------------------------
# Response shapes
# ---------------------------------------------------------------------------
def _no_match(raw_model: str | None, normalized: str, reason: str) -> dict:
    return {
        "matched": False,
        "raw_model": raw_model,
        "normalized_model": normalized,
        "model_name": None, "brand": None, "release_year": None,
        "image_url": None, "photo_available": False, "specs": {},
        "match_confidence": "none",
        "source": "none", "cached": False,
        "message": reason,
    }


def provider_configured() -> bool:
    """A single switch the admin panel and the messages below both read from."""
    return bool(MOBILEAPI_URL and MOBILEAPI_KEY)


def _no_match_reason(provider_state: str) -> str:
    """Why nothing resolved - worded so the card says what would fix it."""
    if not provider_configured():
        return ("Device lookups are off until MOBILEAPI_KEY is set in backend/.env.")
    if provider_state == "rate_limited":
        return ("MobileAPI.dev rate limit reached (free plan: about 5 requests a minute, 200 a month). "
                "This model has not been looked up yet - it is retried automatically in a couple of "
                "minutes, or use Retry lookup after a short wait.")
    if provider_state == "unavailable":
        return ("MobileAPI.dev could not be reached (timeout, network error or rejected key); "
                "the lookup is retried automatically in a couple of minutes.")
    return "MobileAPI.dev has no device matching this model string."


# How long a failed answer is honoured before the provider is asked again.
_RETRY_AFTER = {
    "rate_limited": dt.timedelta(minutes=2),
    "unavailable": dt.timedelta(minutes=2),
}


def _photo_note(has_photo: bool) -> str | None:
    """The card states plainly why a frame is empty, and nothing more."""
    if has_photo:
        return None
    return "MobileAPI.dev matched this model but returned no product image for it."


# ---------------------------------------------------------------------------
# Photo caching
# ---------------------------------------------------------------------------
def _store_photo_bytes(data: bytes, ext: str) -> str | None:
    if not data or len(data) > MAX_PHOTO_BYTES:
        return None
    filename = f"{uuid.uuid4().hex}{ext}"
    (DEVICES_DIR / filename).write_bytes(data)
    return f"/static/devices/{filename}"


def _download_photo(image_url: str) -> str | None:
    """Section 4.3: cache/download the reference photo instead of hot-linking
    it long-term. Returns the local /static URL, or None on any failure."""
    try:
        # Full-size images on the provider's host need the key; a thumbnail
        # does not, but sending it there is harmless.
        headers = ({"Authorization": f"Token {MOBILEAPI_KEY}"}
               if image_url.startswith(MOBILEAPI_URL) else {})
        resp = requests.get(image_url, headers=headers, timeout=MOBILEAPI_TIMEOUT_SECONDS)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "").split(";")[0].strip()
        if not content_type.startswith("image/"):
            logger.info("Device photo URL returned non-image content-type %s", content_type)
            return None
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(content_type, ".jpg")
        return _store_photo_bytes(resp.content, ext)
    except Exception as exc:  # noqa: BLE001
        logger.info("Could not cache device photo (%s): %s", image_url, exc)
        return None


def _photo_from_b64(image_b64: str | None) -> str | None:
    """The search result embeds a small thumbnail as base64 - used when the
    full-size image URL fails."""
    if not image_b64:
        return None
    try:
        data = base64.b64decode(image_b64, validate=False)
    except Exception:  # noqa: BLE001
        return None
    ext = ".png" if data.startswith(b"\x89PNG") else ".jpg"
    return _store_photo_bytes(data, ext)


# ---------------------------------------------------------------------------
# MobileAPI.dev client
# ---------------------------------------------------------------------------
def _auth_headers() -> dict:
    return {"Authorization": f"Token {MOBILEAPI_KEY}", "Accept": "application/json"}


# The free plan meters API calls on a rolling window (about 5 per minute,
# and a refused call still counts), so every metered call is timestamped
# here. Image downloads from /images/{id}/ are not metered the same way.
_WINDOW_SECONDS = 60.0
_WINDOW_LIMIT = 5
_call_times: list[float] = []
_call_lock = threading.Lock()


def _calls_in_window() -> int:
    now = time.monotonic()
    with _call_lock:
        _call_times[:] = [t for t in _call_times if now - t < _WINDOW_SECONDS]
        return len(_call_times)


def _note_call() -> None:
    with _call_lock:
        _call_times.append(time.monotonic())


def _foreground_slot_free() -> bool:
    """A case request never waits, but it also never spends a call that the
    provider is certain to refuse."""
    return _calls_in_window() < _WINDOW_LIMIT


def _wait_for_slot() -> None:
    """Sleeps until a background call fits: the per-request gap has passed
    and one slot in the window is left free for a foreground search."""
    while True:
        now = time.monotonic()
        with _call_lock:
            _call_times[:] = [t for t in _call_times if now - t < _WINDOW_SECONDS]
            gap_left = (MOBILEAPI_MIN_INTERVAL_SECONDS - (now - _call_times[-1])) if _call_times else 0.0
            window_full = len(_call_times) >= _WINDOW_LIMIT - 1
            oldest = _call_times[0] if _call_times else now
        if gap_left <= 0 and not window_full:
            return
        wait = gap_left if gap_left > 0 else (_WINDOW_SECONDS - (now - oldest))
        time.sleep(max(0.5, min(wait, 3.0)))


# One lookup per model at a time: the case pipeline, the device card and the
# phone chip all ask for the same model within a second of each other, and
# only the first should reach the provider - the rest read its cache row.
_key_locks: dict[str, threading.Lock] = {}
_key_locks_guard = threading.Lock()


def _lock_for(normalized: str) -> threading.Lock:
    with _key_locks_guard:
        lock = _key_locks.get(normalized)
        if lock is None:
            lock = _key_locks[normalized] = threading.Lock()
        return lock


def _provider_get(path: str, params: dict | None = None) -> tuple[object | None, str]:
    """One authenticated GET with the hard timeout from spec 4.2 step 6.
    Returns (json, state) where state is "ok", "no_match", "rate_limited"
    or "unavailable" - callers must not retry on the last two, since the
    free plan allows about one request every 12 seconds."""
    url = f"{MOBILEAPI_URL.rstrip('/')}{path}"
    if not _foreground_slot_free():
        logger.info("MobileAPI.dev window full - skipping %s rather than spending a refused call.", path)
        return None, "rate_limited"
    _note_call()
    try:
        resp = requests.get(url, params=params, headers=_auth_headers(), timeout=MOBILEAPI_TIMEOUT_SECONDS)
    except requests.Timeout:
        logger.info("MobileAPI.dev timed out after %ss on %s.", MOBILEAPI_TIMEOUT_SECONDS, path)
        return None, "unavailable"
    except Exception as exc:  # noqa: BLE001
        logger.info("MobileAPI.dev request to %s failed: %s", path, exc)
        return None, "unavailable"

    if resp.status_code == 429:
        logger.warning("MobileAPI.dev rate limit hit on %s: %s", path, resp.text[:160])
        return None, "rate_limited"
    if resp.status_code in (401, 403):
        logger.warning("MobileAPI.dev rejected the API key (HTTP %s): %s", resp.status_code, resp.text[:160])
        return None, "unavailable"
    if resp.status_code in (204, 404):
        return None, "no_match"
    if not resp.ok:
        logger.info("MobileAPI.dev returned HTTP %s on %s: %s", resp.status_code, path, resp.text[:160])
        return None, "unavailable"
    try:
        return resp.json(), "ok"
    except ValueError:
        logger.info("MobileAPI.dev returned non-JSON on %s.", path)
        return None, "unavailable"


def _provider_search(params: dict) -> tuple[list, str]:
    payload, state = _provider_get("/devices/search/", params)
    if state != "ok":
        return [], state
    devices = payload.get("devices") if isinstance(payload, dict) else None
    devices = [d for d in (devices or []) if isinstance(d, dict)]
    return devices, ("ok" if devices else "no_match")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _certainty(device: dict) -> float:
    try:
        return float(str(device.get("match_certainty", "0")).rstrip("%"))
    except ValueError:
        return 0.0


def _pick(devices: list, normalized: str, make: str | None) -> tuple[dict | None, str]:
    """The search is fuzzy, so a candidate is only called an exact match when
    the EXIF string is recognisable in its name or model-number list. Failing
    that, the provider's top hit is accepted as a closest match only when it
    is confident *and* carries the same model numerals: a "Galaxy M14 5G"
    that is not in the database must not come back as a Galaxy A23 5G just
    because the ranking scored it 99%."""
    target = _squash(normalized)
    make_sq = _squash(make or "")
    if make_sq and target.startswith(make_sq):
        target = target[len(make_sq):]
    for device in devices:
        name = _squash(device.get("name", ""))
        models = _squash(device.get("model_numbers", ""))
        if target and (target in name or name in target or target in models):
            return device, "exact"
    top = devices[0] if devices else None
    if top and _certainty(top) >= 95:
        haystack = _squash(top.get("name", "")) + _squash(top.get("model_numbers", ""))
        # Network-generation suffixes are not model numerals.
        numerals = re.findall(r"\d+", re.sub(r"[45]g\b", "", target))
        if all(run in haystack for run in numerals):
            return top, "closest match"
    return None, "none"


def _map_device(device: dict, confidence: str) -> dict:
    brand = device.get("manufacturer_name") or device.get("brand_name") or (
        device.get("brand", {}).get("name") if isinstance(device.get("brand"), dict) else None
    )
    name = str(device.get("name") or "").strip()
    model_name = name if not brand or name.lower().startswith(brand.lower()) else f"{brand} {name}"

    released = str(device.get("release_date") or "")
    match = re.search(r"(19|20)\d{2}", released)
    year = match.group(0) if match else (released or None)

    specs: dict[str, str] = {}
    for field, label in _SPEC_FIELDS:
        value = device.get(field)
        if isinstance(value, (str, int, float)):
            text = str(value).strip()
            if text and text.lower() not in ("none", "null", "n/a", "-"):
                specs[label] = text[:MAX_SPEC_VALUE_CHARS]
    if released:
        specs["Release date"] = released[:MAX_SPEC_VALUE_CHARS]

    return {
        "provider_id": device.get("id"),
        "model_name": model_name,
        "brand": brand,
        "release_year": year,
        "image_url": device.get("image_url"),
        "image_b64": device.get("image_b64"),
        "specs": specs,
        "match_confidence": confidence,
    }


def _call_provider(normalized: str, make: str | None) -> tuple[dict | None, str]:
    """Section 4.2 step 4, in one request. A manufacturer code is looked up
    by model number; a marketing name is searched with the brand in front,
    which is what the provider's ranking needs to put the right device first.
    A second request is spent only when the model-number route found nothing
    at all, never on rate limits or errors."""
    if not provider_configured():
        return None, "not_configured"

    if _looks_like_sku(normalized):
        devices, state = _provider_search({"model_number": normalized})
        if state == "no_match":
            query = f"{make} {normalized}" if make else normalized
            devices, state = _provider_search({"name": query})
    else:
        query = f"{make} {normalized}" if make and not normalized.lower().startswith(make) else normalized
        devices, state = _provider_search({"name": query})

    if state != "ok":
        return None, state
    device, confidence = _pick(devices, normalized, make)
    if device is None:
        return None, "no_match"
    return _map_device(device, confidence), "ok"


# ---------------------------------------------------------------------------
# Enrichment: full configuration + gallery, fetched after the case response
# ---------------------------------------------------------------------------
def _map_spec_groups(detail: dict) -> dict:
    """/devices/{id}/ nests one object per specification group. Only the
    fields the provider actually filled in are kept."""
    groups: dict[str, dict[str, str]] = {}
    for key, label, fields in _SPEC_GROUPS:
        node = detail.get(key)
        if not isinstance(node, dict):
            continue
        rows = {}
        for field, field_label in fields:
            value = node.get(field)
            if isinstance(value, (str, int, float)):
                text = str(value).strip()
                if text and text.lower() not in ("none", "null", "n/a", "-"):
                    rows[field_label] = text[:MAX_SPEC_VALUE_CHARS * 2]
        if rows:
            groups[label] = rows
    return groups


def _enrich_summary(detail: dict, specs: dict) -> dict:
    """Top-level detail fields fill any summary rows the search left blank."""
    merged = dict(specs)
    for field, label in _SPEC_FIELDS:
        if label in merged:
            continue
        value = detail.get(field)
        if isinstance(value, (str, int, float)) and str(value).strip():
            merged[label] = str(value).strip()[:MAX_SPEC_VALUE_CHARS]
    if detail.get("description") and "Description" not in merged:
        merged["Description"] = str(detail["description"]).strip()[:MAX_SPEC_VALUE_CHARS * 2]
    return merged


def _fetch_gallery(provider_id: str) -> list[dict]:
    """Downloads the official product photos (front/back/side composites)
    into static/devices/. The list's "thumbnail" entry is the card photo
    already cached from the search, and its "main" entry is a 160 px copy
    served through a metered endpoint (it answers 429 straight after the
    list call), so only the /images/{id}/ gallery entries are fetched."""
    payload, state = _provider_get(f"/devices/{provider_id}/images/", {"limit": DEVICE_GALLERY_MAX_IMAGES + 2})
    if state != "ok" or not isinstance(payload, list):
        return []
    gallery = []
    for item in payload:
        if not isinstance(item, dict) or item.get("type") in ("thumbnail", "main"):
            continue
        url = item.get("image_url")
        local = _download_photo(url) if isinstance(url, str) and url.startswith("http") else None
        if not local and item.get("image_b64"):
            local = _photo_from_b64(item["image_b64"])
        if not local:
            continue
        gallery.append({
            "url": local,
            "caption": (item.get("caption") or "").strip() or None,
            "kind": item.get("type") or "gallery",
        })
        if len(gallery) >= DEVICE_GALLERY_MAX_IMAGES:
            break
    return gallery


_enrich_lock = threading.Lock()
_enrich_inflight: set[str] = set()


def _enrich_in_background(normalized: str) -> None:
    """Spawns the worker for one cache row unless one is already running."""
    with _enrich_lock:
        if normalized in _enrich_inflight:
            return
        _enrich_inflight.add(normalized)
    threading.Thread(target=_enrich_worker, args=(normalized,), daemon=True,
                     name=f"device-enrich-{normalized}").start()


def _enrich_worker(normalized: str) -> None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        record = db.query(DeviceSpecCache).filter(DeviceSpecCache.device_model == normalized).first()
        if record is None or not record.provider_id or record.source != PROVIDER:
            return
        state = _run_enrichment(record)
        record.enrichment_state = state
        record.enriched_at = dt.datetime.utcnow()
        db.commit()
        logger.info("Device enrichment for %s: %s", normalized, state)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Device enrichment for %s failed: %s", normalized, exc)
        db.rollback()
        try:
            record = db.query(DeviceSpecCache).filter(DeviceSpecCache.device_model == normalized).first()
            if record is not None:
                record.enrichment_state = "failed"
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
    finally:
        db.close()
        with _enrich_lock:
            _enrich_inflight.discard(normalized)


def _run_enrichment(record: DeviceSpecCache) -> str:
    """Two provider calls, each after the free-plan gap: the detail object
    (every spec group in one response) and the image list. Returns the
    state to store: "done", or "failed" when the provider refused."""
    _wait_for_slot()
    detail, state = _provider_get(f"/devices/{record.provider_id}/")
    if state != "ok" or not isinstance(detail, dict):
        return "failed"
    groups = _map_spec_groups(detail)
    try:
        summary = json.loads(record.specs_json or "{}")
    except (TypeError, ValueError):
        summary = {}
    record.specs_json = json.dumps(_enrich_summary(detail, summary))
    record.spec_groups_json = json.dumps(groups)
    if not record.release_year and detail.get("release_date"):
        match = re.search(r"(19|20)\d{2}", str(detail["release_date"]))
        record.release_year = match.group(0) if match else record.release_year

    _wait_for_slot()
    gallery = _fetch_gallery(record.provider_id)
    if gallery:
        record.gallery_json = json.dumps(gallery)
    return "done"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def lookup_device(
    db: Session,
    raw_model: str | None,
    manufacturer: str | None = None,
    *,
    force_refresh: bool = False,
) -> dict:
    """Entry point for the phone-icon feature. Cache-first, MobileAPI.dev
    second, honest no-match as the fallback."""
    raw_model = clean_text(raw_model, max_length=500)
    manufacturer = clean_text(manufacturer, max_length=500)
    normalized = normalize_model(raw_model, manufacturer)
    if not normalized:
        return _no_match(raw_model, normalized, "No device/camera model was recorded in this image's metadata.")
    with _lock_for(normalized):
        return _lookup_locked(db, raw_model, manufacturer, normalized, force_refresh)


def _lookup_locked(db: Session, raw_model: str | None, manufacturer: str | None,
                   normalized: str, force_refresh: bool) -> dict:
    # --- step 3: cache check ----------------------------------------------
    now = dt.datetime.utcnow()
    db.expire_all()  # another thread may have filled the row while we waited
    cached = db.query(DeviceSpecCache).filter(DeviceSpecCache.device_model == normalized).first()
    if cached and not force_refresh:
        fetched = cached.fetched_at or now
        if cached.source == PROVIDER:
            # Rows from before enrichment existed carry no provider id and
            # can never be enriched; they fall through to a fresh lookup.
            fresh = fetched + dt.timedelta(days=DEVICE_SPECS_CACHE_TTL_DAYS) > now
            if fresh and (cached.provider_id or not MOBILEAPI_ENRICH):
                # A row whose enrichment never finished (server restarted
                # mid-way, or the provider refused earlier) gets another go.
                if _enrichment_due(cached):
                    cached.enrichment_state = "pending"
                    db.commit()
                    _enrich_in_background(normalized)
                return _from_cache(cached)
        else:
            # A failed answer is honoured only for its retry window, so a
            # rate-limited answer does not cost a request on every case but
            # is not frozen for a month either. A real "no match" keeps the
            # longer window.
            window = _RETRY_AFTER.get(cached.match_confidence or "", dt.timedelta(minutes=DEVICE_PROVIDER_RETRY_MINUTES))
            if provider_configured() and fetched + window > now:
                return _from_cache(cached)

    # --- step 4: provider call ---------------------------------------------
    result, state = _call_provider(normalized, _clean_make(manufacturer))

    if not result:
        # A refusal or outage must never replace a good answer: the card
        # keeps showing what it has, with a note that the refresh failed.
        if state in _RETRY_AFTER and cached is not None and cached.source == PROVIDER and cached.model_name:
            payload = _from_cache(cached)
            payload["message"] = _no_match_reason(state).split(". ", 1)[0] + "; showing the cached answer."
            return payload
        payload = _no_match(raw_model, normalized, _no_match_reason(state))
        payload["match_confidence"] = state if state in _RETRY_AFTER else "none"
        _store_cache(db, normalized, raw_model, payload, source="none")
        return payload

    # --- step 4b: cache the reference photo locally --------------------------
    local_image = None
    if result.get("image_url"):
        local_image = _download_photo(result["image_url"])
    if not local_image:
        local_image = _photo_from_b64(result.get("image_b64"))

    enrich = MOBILEAPI_ENRICH and bool(result.get("provider_id"))
    payload = {
        "matched": True,
        "raw_model": raw_model,
        "normalized_model": normalized,
        "model_name": result["model_name"],
        "brand": result.get("brand"),
        "release_year": result.get("release_year"),
        "image_url": local_image,
        "photo_available": bool(local_image),
        "specs": result.get("specs") or {},
        "spec_groups": {},
        "gallery": [],
        "enrichment_state": "pending" if enrich else None,
        "match_confidence": result.get("match_confidence", "exact"),
        "source": PROVIDER,
        "cached": False,
        "message": _photo_note(bool(local_image)),
    }

    # --- step 5: cache & respond ------------------------------------------
    _store_cache(db, normalized, raw_model, payload, source=PROVIDER, local_image=local_image,
                 upstream_image=result.get("image_url"), provider_id=result.get("provider_id"))
    # The full configuration and gallery cost two more rate-limited calls,
    # so they arrive after this response; the card polls until they do.
    if enrich:
        _enrich_in_background(normalized)
    return payload


def _enrichment_due(record: DeviceSpecCache) -> bool:
    if not MOBILEAPI_ENRICH or not record.provider_id:
        return False
    if record.enrichment_state == "done":
        return False
    with _enrich_lock:
        if record.device_model in _enrich_inflight:
            return False
    if record.enrichment_state == "failed":
        # Enrichment fails almost only on the rate limit, which clears in a
        # minute; a few minutes is long enough to stay out of its way.
        last = record.enriched_at or record.fetched_at or dt.datetime.utcnow()
        return last + dt.timedelta(minutes=5) < dt.datetime.utcnow()
    return True  # pending with no worker: the process restarted mid-way


def _store_cache(db: Session, normalized: str, raw_model: str | None, payload: dict,
                 *, source: str, local_image: str | None = None,
                 upstream_image: str | None = None, provider_id=None) -> None:
    try:
        record = db.query(DeviceSpecCache).filter(DeviceSpecCache.device_model == normalized).first()
        if record is None:
            record = DeviceSpecCache(device_model=normalized)
            db.add(record)
        record.raw_model = raw_model
        record.model_name = payload.get("model_name")
        record.brand = payload.get("brand")
        record.release_year = payload.get("release_year")
        record.image_url = upstream_image
        record.local_image_path = local_image
        record.specs_json = json.dumps(payload.get("specs") or {})
        record.match_confidence = payload.get("match_confidence")
        record.source = source
        record.fetched_at = dt.datetime.utcnow()
        record.provider_id = str(provider_id) if provider_id is not None else None
        # A fresh answer starts enrichment over; anything from before is stale.
        record.spec_groups_json = None
        record.gallery_json = None
        record.enrichment_state = payload.get("enrichment_state")
        record.enriched_at = None
        db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not cache device lookup for %s: %s", normalized, exc)
        db.rollback()


def _loads(text: str | None, default):
    try:
        value = json.loads(text or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _from_cache(record: DeviceSpecCache) -> dict:
    if record.source != PROVIDER or not record.model_name:
        state = record.match_confidence if record.match_confidence in _RETRY_AFTER else "no_match"
        return {
            **_no_match(record.raw_model, record.device_model, _no_match_reason(state)),
            "match_confidence": record.match_confidence or "none",
            "cached": True,
        }

    image = record.local_image_path
    return {
        "matched": True,
        "raw_model": record.raw_model,
        "normalized_model": record.device_model,
        "model_name": record.model_name,
        "brand": record.brand,
        "release_year": record.release_year,
        "image_url": image,
        "photo_available": bool(image),
        "specs": _loads(record.specs_json, {}),
        "spec_groups": _loads(record.spec_groups_json, {}),
        "gallery": _loads(record.gallery_json, []),
        "enrichment_state": record.enrichment_state,
        "match_confidence": record.match_confidence or "exact",
        "source": record.source,
        "cached": True,
        "message": _photo_note(bool(image)),
    }
