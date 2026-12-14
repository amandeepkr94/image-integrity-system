"""
Module 07 / 11 - Reverse Image Search & Online Source Analysis

Two axes, searched as a grid.

WHAT is searched - three surfaces produced by services/segmentation:
  * full        - the image as uploaded. Finds this exact photo.
  * subject     - the person / foreground, background removed. Finds the same
                  person in other pictures, which the full frame will not.
  * background  - the scene with the subject painted out. Finds the place, a
                  stock backdrop, or the original plate a subject was
                  composited onto.

WHO is asked - three independent providers, because each indexes a different
slice of the web and none is complete:
  * SerpAPI (Google Lens)  - broad visual match over Google's index.
  * TinEye                 - exact/derived copies, with a real first-seen
                             crawl date, which is the field that actually
                             answers "was this online before the claimed
                             capture date?".
  * PimEyes                - face search. Only meaningful on the subject cut-
                             out, and only available with an approved API
                             agreement (see the note in _pimeyes).

Every result is an external, unverified lead. A match means a visually
similar image exists at that URL; it is not proof of origin, authorship or
priority. Publication dates are kept strictly separate from the image's own
EXIF capture date and are labelled with where they came from - a date read
from a provider is not the same thing as one guessed from a URL path, and
this module never presents the second as the first.
"""
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import requests

from app.config import (
    PIMEYES_API_KEY,
    PIMEYES_API_URL,
    PIMEYES_TIMEOUT_SECONDS,
    ENABLE_EXTERNAL_IMAGE_UPLOADS,
    PUBLIC_BASE_URL,
    SERPAPI_ENGINE,
    SERPAPI_KEY,
    SERPAPI_TIMEOUT_SECONDS,
    SOURCE_SEARCH_ENABLED,
    SOURCE_SEARCH_MAX_MATCHES,
    TINEYE_API_KEY,
    TINEYE_API_SECRET,
    TINEYE_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")
_SERPAPI_MAX_UPLOAD = 480 * 1024  # SerpAPI's Image API caps uploads at 500 KB
_NETWORK_ATTEMPTS = 3
_NETWORK_BACKOFF_SECONDS = 0.35
_TRANSIENT_HTTP_STATUSES = {502, 503, 504}

# Which providers are worth spending a call on, per surface. Face search
# against a background plate would burn a credit to find nothing.
_PROVIDERS_FOR = {
    "full": ("serpapi", "tineye", "pimeyes"),
    "subject": ("serpapi", "tineye", "pimeyes"),
    "background": ("serpapi", "tineye"),
}

_REGION_PURPOSE = {
    "full": "Finds this exact image where it has been published or re-shared.",
    "subject": "Finds the person or foreground object in other images, independently of "
               "the scene they were photographed in.",
    "background": "Finds the location or backdrop - and, if the subject was composited in, "
                  "possibly the original plate.",
}


def public_image_url(preview_url: str | None) -> str | None:
    """Turns a /static/... path into an absolute URL a third party can fetch.
    Returns None when no public origin is configured or it is obviously local."""
    base = PUBLIC_BASE_URL
    if not (preview_url and base):
        return None
    base = base.rstrip("/")
    if any(host in base for host in _LOCAL_HOSTS):
        return None
    return f"{base}{preview_url}"


def prepare_full_image(raw_bytes: bytes) -> bytes:
    """The whole-frame search copy.

    The forensic modules read the original bytes; the providers get a bounded
    JPEG instead, because a 50 MP original is minutes of upload for a match
    the provider would have found at a fraction of the size.
    """
    return _fit(raw_bytes, 900 * 1024)


def configured_providers() -> list[str]:
    ready = []
    if SERPAPI_KEY:
        ready.append("serpapi")
    if TINEYE_API_KEY:
        ready.append("tineye")
    if PIMEYES_API_URL and PIMEYES_API_KEY:
        ready.append("pimeyes")
    return ready


def provider_statuses() -> list[dict]:
    """Describe configured providers without exposing credentials or probing them."""
    configured = set(configured_providers())
    definitions = (
        ("serpapi", "SerpAPI (Google Lens)", ("SERPAPI_KEY",)),
        ("tineye", "TinEye", ("TINEYE_API_KEY",)),
        ("pimeyes", "PimEyes", ("PIMEYES_API_URL", "PIMEYES_API_KEY")),
    )
    statuses = []
    for provider_id, name, required_settings in definitions:
        is_configured = provider_id in configured
        if not is_configured:
            status = "not_configured"
            missing = ", ".join(required_settings)
            message = f"Missing required backend setting(s): {missing}."
        elif not SOURCE_SEARCH_ENABLED:
            status = "disabled"
            message = "Credentials are present, but online source search is switched off."
        elif not ENABLE_EXTERNAL_IMAGE_UPLOADS:
            status = "disabled"
            message = "Credentials are present, but external image uploads are disabled."
        else:
            status = "ready"
            message = (
                "Required settings are present. The provider key, quota, and connectivity "
                "are validated only when a search request is made."
            )
        statuses.append({
            "id": provider_id,
            "name": name,
            "configured": is_configured,
            "enabled": status == "ready",
            "status": status,
            "regions": [
                region for region, providers in _PROVIDERS_FOR.items()
                if provider_id in providers
            ],
            "message": message,
        })
    return statuses


def is_search_ready() -> bool:
    """Whether reverse-image providers can be called for this deployment."""
    return SOURCE_SEARCH_ENABLED and ENABLE_EXTERNAL_IMAGE_UPLOADS and bool(configured_providers())


def needs_subject_background_regions(regions: list[str]) -> bool:
    """Whether an active provider will search either derived image surface."""
    if not is_search_ready():
        return False
    ready = set(configured_providers())
    return any(
        region in regions and any(provider in ready for provider in _PROVIDERS_FOR[region])
        for region in ("subject", "background")
    )


def search_all_regions(regions: list[dict]) -> dict:
    """`regions` is a list of {"region", "label", "bytes", "image_url"}.

    Every (region, provider) pair is one network call, and they are all
    independent, so the whole grid runs concurrently - otherwise a case would
    serialise up to eight HTTP round trips.
    """
    ready = configured_providers()

    if not ENABLE_EXTERNAL_IMAGE_UPLOADS:
        return _disabled(
            regions,
            "External image uploads are disabled. Set ENABLE_EXTERNAL_IMAGE_UPLOADS=true "
            "to send image regions to configured reverse-image providers.",
        )
    if not SOURCE_SEARCH_ENABLED:
        return _disabled(regions, "Online source search is switched off "
                                  "(SOURCE_SEARCH_ENABLED=false).")
    if not ready:
        return _disabled(
            regions,
            "No reverse-image provider is configured. Add a SerpAPI, TinEye or PimEyes key "
            "in backend/.env and restart the backend to enable it - every other part of the "
            "analysis is unaffected.",
        )

    provider_states = provider_statuses()
    provider_details = {provider["id"]: provider for provider in provider_states}
    jobs = []
    results: dict[tuple[str, str], dict] = {}
    for region in regions:
        for provider_id in _PROVIDERS_FOR.get(region["region"], ()):
            if provider_id in ready:
                jobs.append((region, provider_id))
            else:
                provider = provider_details[provider_id]
                results[(region["region"], provider_id)] = _unconfigured(
                    provider_id, provider["name"], provider["message"]
                )

    if jobs:
        with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
            futures = {
                pool.submit(_run_provider, provider_id, region): (region["region"], provider_id)
                for region, provider_id in jobs
            }
            for future, key in futures.items():
                try:
                    results[key] = future.result()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("%s search on %s raised %s", key[1], key[0], type(exc).__name__)
                    results[key] = _error(
                        key[1], "The provider could not complete the request.",
                        name=provider_details[key[1]]["name"],
                    )

    out_regions = []
    total = 0
    successful_jobs = 0
    for region in regions:
        providers = [results[(region["region"], pid)]
                     for pid in _PROVIDERS_FOR.get(region["region"], ())
                     if (region["region"], pid) in results]
        merged = _merge(providers)
        configured = [provider for provider in providers if provider["id"] in ready]
        successful = sum(provider["status"] == "ok" for provider in configured)
        successful_jobs += successful
        if not configured:
            status, message = "not_applicable", "No configured provider covers this region."
        elif not successful:
            status, message = "unavailable", "The configured providers could not search this region."
        elif successful < len(configured):
            status, message = "limited", "Some configured providers could not search this region."
        else:
            status, message = "complete", None if merged else "No public matches returned."
        total += len(merged)
        out_regions.append({
            "region": region["region"],
            "label": region["label"],
            "purpose": _REGION_PURPOSE.get(region["region"]),
            "image_url": region.get("image_url"),
            "display_url": region.get("display_url") or region.get("image_url"),
            "providers": providers,
            "matches": merged,
            "match_count": len(merged),
            "status": status,
            "message": message,
        })

    if not jobs:
        status, message = "unavailable", "No prepared image region could be searched by a configured provider."
    elif not successful_jobs:
        status, message = "unavailable", "The configured providers could not complete any image search."
    elif successful_jobs < len(jobs):
        status, message = "limited", "Some configured provider searches could not complete."
    else:
        status, message = "complete", None if total else "No public matches returned by the configured searches."

    return {
        "available": successful_jobs > 0,
        "status": status,
        "configured": True,
        "enabled": True,
        "providers_configured": ready,
        "provider_statuses": provider_states,
        "regions": out_regions,
        "total_matches": total,
        "message": message,
        "note": (
            "Matches are external, unverified leads. A hit means a visually similar image is "
            "indexed at that URL - not that it is the origin of this one. Publication dates come "
            "from the source and are tracked separately from the image's own EXIF capture date; "
            "each is labelled with where it came from."
        ),
    }


def _disabled(regions: list[dict], message: str) -> dict:
    return {
        "available": False,
        "status": "limited",
        "configured": False,
        "enabled": SOURCE_SEARCH_ENABLED and ENABLE_EXTERNAL_IMAGE_UPLOADS,
        "providers_configured": [],
        "provider_statuses": provider_statuses(),
        "regions": [
            {
                "region": r["region"], "label": r["label"],
                "purpose": _REGION_PURPOSE.get(r["region"]),
                "image_url": r.get("image_url"),
                "display_url": r.get("display_url") or r.get("image_url"),
                "providers": [], "matches": [], "match_count": 0,
            }
            for r in regions
        ],
        "total_matches": 0,
        "message": message,
        "note": None,
    }


def _run_provider(provider_id: str, region: dict) -> dict:
    image = region["bytes"]
    if provider_id == "serpapi":
        return _serpapi(image, region)
    if provider_id == "tineye":
        return _tineye(image)
    if provider_id == "pimeyes":
        return _pimeyes(image)
    return _error(provider_id, "unknown provider")


# ---------------------------------------------------------------------------
# Provider: SerpAPI (Google Lens)
# ---------------------------------------------------------------------------
def _serpapi(image: bytes, region: dict) -> dict:
    key = SERPAPI_KEY
    if not key:
        return _unconfigured("serpapi", "SerpAPI (Google Lens)",
                             "Set SERPAPI_KEY in backend/.env and restart the backend.")

    # SerpAPI fetches the image itself. A public URL is the cheaper path; on
    # localhost the Image API accepts the bytes directly, which is why this
    # module works in development at all.
    image_url = public_image_url(region.get("image_url"))
    image_id, upload_error = (None, None) if image_url else _serpapi_upload(image, key)
    if not image_url and not image_id:
        # Say what SerpAPI actually said. The usual cause is an exhausted
        # monthly quota, and a generic "not reachable" message sent people
        # looking at PUBLIC_BASE_URL instead of their SerpAPI account.
        return _error("serpapi", upload_error or "the image could not be uploaded to SerpAPI",
                      name="SerpAPI (Google Lens)")

    params = {"engine": SERPAPI_ENGINE, "api_key": key}
    if image_id:
        params["image_id"] = image_id
    elif SERPAPI_ENGINE == "google_lens":
        params["url"] = image_url
    else:
        params["image_url"] = image_url

    try:
        resp = _request_with_retry(
            "GET", "https://serpapi.com/search", params=params,
            timeout=SERPAPI_TIMEOUT_SECONDS,
        )
        try:
            payload = resp.json()
        except ValueError:
            detail = resp.text[:160].strip()
            return _error(
                "serpapi",
                f"returned HTTP {resp.status_code} without a valid JSON response"
                + (f": {detail}" if detail else ""),
                name="SerpAPI (Google Lens)",
            )
    except requests.Timeout:
        return _error("serpapi", f"timed out after {SERPAPI_TIMEOUT_SECONDS:g}s",
                      name="SerpAPI (Google Lens)")
    except requests.ConnectionError:
        return _error(
            "serpapi",
            f"could not be reached after {_NETWORK_ATTEMPTS} attempts; check the backend/Docker "
            "DNS and internet connection.",
            name="SerpAPI (Google Lens)",
        )
    except Exception as exc:  # noqa: BLE001
        return _error("serpapi", str(exc), name="SerpAPI (Google Lens)")

    if not resp.ok:
        detail = payload.get("error") if isinstance(payload, dict) else None
        return _error(
            "serpapi",
            detail or f"search request returned HTTP {resp.status_code}",
            name="SerpAPI (Google Lens)",
        )
    if payload.get("error"):
        return _error("serpapi", payload["error"], name="SerpAPI (Google Lens)")

    matches = []
    for key_name in ("visual_matches", "image_results", "inline_images", "organic_results"):
        items = payload.get(key_name) or []
        for rank, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            url = item.get("link") or item.get("source")
            if not url:
                continue
            date, date_source = _date_of(item, url)
            matches.append({
                "provider": "SerpAPI (Google Lens)",
                "website": item.get("source") or item.get("displayed_link") or _domain(url),
                "title": item.get("title"),
                "url": url,
                "thumbnail": item.get("thumbnail"),
                "date_discovered": date,
                "date_source": date_source,
                # Google Lens ranks but does not publish a similarity figure.
                # Inventing one from the rank would be fabricated evidence.
                "similarity_percent": None,
                "rank": rank,
            })
        if matches:
            break

    return _ok("serpapi", f"SerpAPI ({SERPAPI_ENGINE})", matches)


def _serpapi_upload(image: bytes, key: str) -> tuple[str | None, str | None]:
    """Uploads the bytes to SerpAPI. Returns (image_id, None) on success, or
    (None, a reason fit to show the examiner) on failure."""
    try:
        resp = _request_with_retry(
            "POST", "https://serpapi.com/image",
            files={"image": ("upload.jpg", _fit(image, _SERPAPI_MAX_UPLOAD), "image/jpeg")},
            data={"api_key": key},
            timeout=SERPAPI_TIMEOUT_SECONDS,
        )
        if resp.ok:
            image_id = resp.json().get("image_id")
            return (image_id, None) if image_id else (None, "SerpAPI accepted the upload but returned no image id")
        logger.info("SerpAPI image upload returned HTTP %s: %s", resp.status_code, resp.text[:200])
        try:
            said = resp.json().get("error")
        except ValueError:
            said = None
        if resp.status_code == 429:
            # Almost always "Your account has run out of searches." (the free
            # plan is 250 a month, and a case uses up to three).
            return None, (f"{said or 'SerpAPI rate limit or quota reached'} - the monthly search "
                          "quota is used up; it resets at the start of the next billing month, or "
                          "upgrade the plan / use another key at serpapi.com")
        if resp.status_code in (401, 403):
            return None, f"{said or 'SerpAPI rejected the key'} - check SERPAPI_KEY in backend/.env"
        return None, f"SerpAPI upload failed (HTTP {resp.status_code}){': ' + said if said else ''}"
    except requests.Timeout:
        return None, f"SerpAPI upload timed out after {SERPAPI_TIMEOUT_SECONDS:g}s"
    except requests.ConnectionError as exc:
        logger.info("SerpAPI image upload network failure after retries: %s", exc)
        return None, (
            f"SerpAPI upload could not reach serpapi.com after {_NETWORK_ATTEMPTS} attempts. "
            f"Check the backend/Docker DNS and internet connection. Last network error: {exc}"
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("SerpAPI image upload failed: %s", exc)
        return None, f"SerpAPI upload failed: {exc}"


# ---------------------------------------------------------------------------
# Provider: TinEye
# ---------------------------------------------------------------------------
def _tineye(image: bytes) -> dict:
    key, api_secret = TINEYE_API_KEY, TINEYE_API_SECRET
    if not key:
        return _unconfigured("tineye", "TinEye",
                             "Set TINEYE_API_KEY (and TINEYE_API_SECRET) in backend/.env and restart the backend.")

    # TinEye issues either a basic-auth key/secret pair or a single bearer
    # key depending on the plan; support both rather than failing on one.
    kwargs = {"auth": (key, api_secret)} if api_secret else {
        "headers": {"X-API-Key": key, "Authorization": f"Bearer {key}"}
    }

    try:
        resp = requests.post(
            "https://api.tineye.com/rest/search/",
            files={"image": ("upload.jpg", image, "image/jpeg")},
            timeout=TINEYE_TIMEOUT_SECONDS,
            **kwargs,
        )
        payload = resp.json()
    except requests.Timeout:
        return _error("tineye", f"timed out after {TINEYE_TIMEOUT_SECONDS:g}s", name="TinEye")
    except Exception as exc:  # noqa: BLE001
        return _error("tineye", str(exc), name="TinEye")

    if resp.status_code in (401, 403):
        return _error("tineye", f"credentials rejected (HTTP {resp.status_code})", name="TinEye")
    if not resp.ok:
        detail = (payload.get("messages") if isinstance(payload, dict) else None) or resp.text[:160]
        return _error("tineye", f"HTTP {resp.status_code}: {detail}", name="TinEye")

    matches = []
    for item in (payload.get("results") or {}).get("matches") or []:
        backlinks = item.get("backlinks") or [{}]
        # TinEye publishes a real match score; it is the only similarity figure
        # in this module that is not None, and it comes straight from them.
        score = item.get("score")
        for link in backlinks[:3]:
            url = link.get("backlink") or link.get("url")
            if not url:
                continue
            crawl = link.get("crawl_date")
            matches.append({
                "provider": "TinEye",
                "website": item.get("domain") or _domain(url),
                "title": link.get("backlink") or item.get("filepath"),
                "url": url,
                "thumbnail": item.get("image_url"),
                "date_discovered": crawl,
                "date_source": "TinEye first-crawl date" if crawl else None,
                "similarity_percent": int(score) if isinstance(score, (int, float)) else None,
                "rank": None,
            })

    return _ok("tineye", "TinEye", matches)


# ---------------------------------------------------------------------------
# Provider: PimEyes (face search)
# ---------------------------------------------------------------------------
def _pimeyes(image: bytes) -> dict:
    """PimEyes has no self-serve developer API: access is granted per
    agreement and the endpoint URL comes with it. Both the URL and the key are
    therefore configurable, and until they are set this provider reports
    itself unavailable rather than pretending to have searched.

    The request follows the shape their API agreement documents - the image as
    multipart `image`, a bearer key - and the response is parsed for the
    result-list shapes they return. A schema mismatch surfaces as a clear
    error, never as silent zero results.
    """
    url, key = PIMEYES_API_URL, PIMEYES_API_KEY
    if not (url and key):
        return _unconfigured(
            "pimeyes", "PimEyes (face search)",
            "PimEyes does not offer a self-serve public API. Once you have an approved API "
            "agreement, set PIMEYES_API_URL and PIMEYES_API_KEY in backend/.env and this "
            "provider activates on the subject cut-out.",
        )

    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            files={"image": ("upload.jpg", image, "image/jpeg")},
            timeout=PIMEYES_TIMEOUT_SECONDS,
        )
        payload = resp.json()
    except requests.Timeout:
        return _error("pimeyes", f"timed out after {PIMEYES_TIMEOUT_SECONDS:g}s",
                      name="PimEyes (face search)")
    except Exception as exc:  # noqa: BLE001
        return _error("pimeyes", str(exc), name="PimEyes (face search)")

    if resp.status_code in (401, 403):
        return _error("pimeyes", f"credentials rejected (HTTP {resp.status_code})",
                      name="PimEyes (face search)")
    if not resp.ok:
        return _error("pimeyes", f"HTTP {resp.status_code}: {resp.text[:160]}",
                      name="PimEyes (face search)")

    items = None
    for key_name in ("results", "matches", "faces", "data", "items"):
        value = payload.get(key_name) if isinstance(payload, dict) else None
        if isinstance(value, list):
            items = value
            break
    if items is None:
        return _error("pimeyes", "the response contained no recognizable result list",
                      name="PimEyes (face search)")

    matches = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url_value = item.get("sourceUrl") or item.get("url") or item.get("pageUrl")
        if not url_value:
            continue
        score = item.get("score") or item.get("similarity") or item.get("confidence")
        if isinstance(score, (int, float)):
            similarity = int(score * 100) if score <= 1 else int(score)
        else:
            similarity = None
        date = item.get("date") or item.get("firstSeen")
        matches.append({
            "provider": "PimEyes (face search)",
            "website": item.get("domain") or _domain(url_value),
            "title": item.get("title") or item.get("caption"),
            "url": url_value,
            "thumbnail": item.get("thumbnailUrl") or item.get("thumbnail"),
            "date_discovered": date,
            "date_source": "PimEyes first-seen date" if date else None,
            "similarity_percent": similarity,
            "rank": None,
        })

    result = _ok("pimeyes", "PimEyes (face search)", matches)
    result["privacy_note"] = (
        "Face search queries a biometric index of people who did not consent to being in this "
        "case. Use it only where your jurisdiction and your authorisation for this examination "
        "permit biometric searching."
    )
    return result


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _request_with_retry(method: str, url: str, **kwargs):
    """Make a provider request with a short retry for transient transport faults.

    DNS failures and prematurely closed connections surface as
    ``requests.ConnectionError``. They are safe to retry here because every
    call is a read-only search or an idempotent image staging upload. Read
    timeouts are deliberately not retried: the provider may already have
    processed that request, and repeating it could spend another search.
    """
    last_error = None
    for attempt in range(_NETWORK_ATTEMPTS):
        try:
            response = requests.request(method, url, **kwargs)
            if (
                response.status_code in _TRANSIENT_HTTP_STATUSES
                and attempt + 1 < _NETWORK_ATTEMPTS
            ):
                response.close()
                time.sleep(_NETWORK_BACKOFF_SECONDS * (2 ** attempt))
                continue
            return response
        except requests.ConnectionError as exc:
            last_error = exc
            if attempt + 1 >= _NETWORK_ATTEMPTS:
                raise
            logger.info(
                "%s %s failed on attempt %d/%d: %s",
                method, url, attempt + 1, _NETWORK_ATTEMPTS, exc,
            )
            time.sleep(_NETWORK_BACKOFF_SECONDS * (2 ** attempt))
    raise last_error  # pragma: no cover - the loop always returns or raises


def _merge(providers: list[dict]) -> list[dict]:
    """One list per region, de-duplicated by URL across providers.

    When two providers return the same page that is a stronger lead than
    either alone, so the surviving row records both names instead of hiding
    the second behind the first.
    """
    by_url: dict[str, dict] = {}
    for provider in providers:
        for match in provider.get("matches") or []:
            url = match["url"]
            existing = by_url.get(url)
            if not existing:
                by_url[url] = {**match, "found_by": [match["provider"]]}
                continue
            existing["found_by"].append(match["provider"])
            # Keep whichever facts the other provider actually had.
            if existing.get("similarity_percent") is None:
                existing["similarity_percent"] = match.get("similarity_percent")
            if not existing.get("date_discovered") and match.get("date_discovered"):
                existing["date_discovered"] = match["date_discovered"]
                existing["date_source"] = match.get("date_source")
            if not existing.get("thumbnail"):
                existing["thumbnail"] = match.get("thumbnail")

    merged = list(by_url.values())
    # Corroborated first, then a real similarity score, then provider rank.
    merged.sort(key=lambda m: (
        -len(m["found_by"]),
        -(m.get("similarity_percent") or 0),
        m.get("rank") or 999,
    ))
    return merged[:SOURCE_SEARCH_MAX_MATCHES]


def _date_of(item: dict, url: str) -> tuple[str | None, str | None]:
    """A date, plus an honest statement of where it came from.

    A provider-supplied date and a date read out of a URL path are different
    kinds of evidence, and a reviewer comparing an online date against an EXIF
    capture date has to be able to tell them apart.
    """
    raw = item.get("date") or item.get("datePublished") or item.get("crawl_date")
    if raw:
        return str(raw).strip(), "reported by the provider"

    # Date-stamped permalinks (/2021/07/14/) are a real, checkable signal.
    m = re.search(r"/(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?:/|$|[-_.])", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "inferred from the URL path"
    m = re.search(r"/(20\d{2})/(0[1-9]|1[0-2])/", url)
    if m:
        return f"{m.group(1)}-{m.group(2)}", "inferred from the URL path"

    return None, None


def _domain(url: str) -> str:
    try:
        return urlparse(url).netloc or url
    except Exception:  # noqa: BLE001
        return url


def _fit(image: bytes, limit: int) -> bytes:
    """Return a bounded JPEG that every reverse-search provider accepts."""
    if len(image) <= limit and image.startswith(b"\xff\xd8\xff"):
        return image
    try:
        import io

        from app.services.imaging import load_rgb

        img, _ = load_rgb(image, 1400)
        for quality in (85, 70, 55, 40, 30):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            if buf.tell() <= limit:
                return buf.getvalue()
    except Exception as exc:  # noqa: BLE001
        raise ValueError("A JPEG copy could not be prepared for reverse search.") from exc
    raise ValueError("The JPEG copy exceeds the reverse-search upload limit.")


def _ok(provider_id: str, name: str, matches: list[dict]) -> dict:
    return {
        "id": provider_id, "name": name, "status": "ok",
        "matches": matches, "match_count": len(matches),
        "message": None if matches else "No public match returned.",
    }


def _unconfigured(provider_id: str, name: str, message: str) -> dict:
    return {
        "id": provider_id, "name": name, "status": "not_configured",
        "matches": [], "match_count": 0, "message": message,
    }


def _error(provider_id: str, detail: str, name: str | None = None) -> dict:
    display = name or provider_id
    safe_detail = str(detail)
    for credential in (SERPAPI_KEY, TINEYE_API_KEY, TINEYE_API_SECRET, PIMEYES_API_KEY):
        if credential:
            safe_detail = safe_detail.replace(credential, "[redacted]")
    return {
        "id": provider_id, "name": display, "status": "error",
        "matches": [], "match_count": 0, "message": f"{display} lookup failed: {safe_detail[:300]}",
    }
