"""
Central configuration for the Image Integrity & Authenticity Detection System.

All values can be overridden with environment variables (see .env.example).
Defaults are chosen so the whole system runs locally with zero external
services required (SQLite database, no API keys).
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
load_dotenv(BASE_DIR / ".env")


def env(name: str, default: str = "") -> str:
    """Reads an environment variable, treating blank as unset.

    This matters because .env.example ships every optional key present but
    empty (DATABASE_URL=, MOBILEAPI_KEY=, ...) so users can see the
    full list. os.getenv would return "" for those - not the default - which
    would hand SQLAlchemy an empty database URL. Anything blank or whitespace
    is therefore treated as "not configured".
    """
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def env_bool(name: str, default: bool) -> bool:
    return env(name, str(default)).lower() in ("1", "true", "yes", "on")


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)))
    except ValueError:
        return default


# Tests can isolate both their database and their generated evidence files.
# Never point an isolated test DB's orphan reaper at a live storage volume.
STATIC_DIR = Path(env("IIADS_STATIC_DIR", str(BASE_DIR / "app" / "static")))
ASSETS_DIR = BASE_DIR / "app" / "assets"     # bundled model files (not served)
UPLOAD_DIR = STATIC_DIR / "uploads"
ELA_DIR = STATIC_DIR / "ela"
FACES_DIR = STATIC_DIR / "faces"
OCR_DIR = STATIC_DIR / "ocr"              # Module 12 annotated text-region images
ENHANCED_DIR = STATIC_DIR / "enhanced"    # Module 13 technique previews (per case, on demand)
STEGO_DIR = STATIC_DIR / "stego"        # Module 08 LSB bitplane visualizer previews
DEVICES_DIR = STATIC_DIR / "devices"      # Section 4 cached device reference photos
SEGMENT_DIR = STATIC_DIR / "segments"     # Module 07a subject / background cut-outs

for d in (UPLOAD_DIR, ELA_DIR, FACES_DIR, OCR_DIR, ENHANCED_DIR, STEGO_DIR, DEVICES_DIR,
          SEGMENT_DIR):
    d.mkdir(parents=True, exist_ok=True)

# Database - defaults to a local SQLite file so the project runs with zero
# setup. Point DATABASE_URL at a Postgres instance in production, e.g.:
#   postgresql+psycopg2://user:password@localhost:5432/image_integrity
DATABASE_URL = env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'image_integrity.db'}")

# Allowed upload types (Module 01 - File Validation).  Pillow performs the
# authoritative content check; these MIME/extension sets are used for report
# notes and the browser picker, never as the sole reason to reject a valid
# image whose phone or messaging app gave it the wrong suffix.
ALLOWED_CONTENT_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/tiff",
    "image/webp",
    "image/bmp",
    "image/x-ms-bmp",
    "image/gif",
    "image/heic",
    "image/heic-sequence",
    "image/heif",
    "image/heif-sequence",
    "image/avif",
}
ALLOWED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".tiff", ".tif", ".webp", ".bmp", ".dib",
    ".gif", ".heic", ".heif", ".hif", ".avif",
}
SUPPORTED_IMAGE_FORMATS = {"JPEG", "PNG", "TIFF", "WEBP", "BMP", "GIF", "HEIF", "AVIF"}
MAX_UPLOAD_SIZE_MB = env_int("MAX_UPLOAD_SIZE_MB", 150)
MAX_UPLOAD_SIZE_BYTES = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# The service accepts very high-resolution originals and keeps byte-level and
# metadata checks available, but a non-JPEG raster above this working ceiling
# is not decoded nine times in parallel.  JPEG can be reduced by libjpeg while
# decoding; PNG/TIFF/WebP/HEIF generally need their full raster in memory.
MAX_IMAGE_PIXELS = env_int("MAX_IMAGE_PIXELS", 250_000_000)
FULL_PIXEL_ANALYSIS_MAX_MEGAPIXELS = env_float("FULL_PIXEL_ANALYSIS_MAX_MEGAPIXELS", 60)
ANALYSIS_CONCURRENCY = max(1, env_int("ANALYSIS_CONCURRENCY", 2))
BROWSER_PREVIEW_MAX_EDGE = env_int("BROWSER_PREVIEW_MAX_EDGE", 2400)

# Working resolutions for the analysis modules (longest edge, pixels). A large
# upload can be 50-100 megapixels; decoding that in full for every module is
# what makes a case take minutes. Each module decodes at the smallest size
# that still serves its purpose - JPEG draft mode does the reduction inside
# the decoder, so it is many times faster than decode-then-resize. Byte-level
# checks (hashes, EXIF, file-tail scans, LSB statistics) still read the
# original bytes untouched; these only bound the pixel-domain work.
ANALYSIS_MAX_EDGE = {
    "ela": env_int("ELA_MAX_EDGE", 4096),          # native for any phone photo (12-16 MP)
    "ocr": env_int("OCR_MAX_EDGE", 2400),          # text stays legible for Tesseract
    "faces": env_int("FACES_MAX_EDGE", 1600),      # Haar cascades want ~1-2 MP
    "deepfake": env_int("DEEPFAKE_MAX_EDGE", 1536),
    "enhance": env_int("ENHANCE_MAX_EDGE", 1800),  # preview only, never analysed
    "phash": env_int("PHASH_MAX_EDGE", 1024),      # phash reduces to 32 px anyway
}

# Module 07a - subject / background separation. The cut-outs are search inputs
# and viewing aids, never analysed, so this only has to be large enough for a
# reverse-image provider to match on.
SEGMENT_MAX_EDGE = env_int("SEGMENT_MAX_EDGE", 1400)

# Module 03 - reverse geocoding. Google Geocoding is used when a key is set,
# otherwise OpenStreetMap Nominatim (free, rate limited).
ENABLE_REVERSE_GEOCODING = env_bool("ENABLE_REVERSE_GEOCODING", True)
GEOCODER_USER_AGENT = env("GEOCODER_USER_AGENT", "image-integrity-detection-system")

# One Google key covers both the Geocoding API (server-side reverse geocode)
# and the Maps Embed API (the map iframe in the GPS panel). The embed key is
# sent to the browser by design - restrict it by HTTP referrer in the Google
# console, since anything in a web page is public.
GOOGLE_MAPS_API_KEY = env("GOOGLE_MAPS_API_KEY", "")

# ---------------------------------------------------------------------------
# Device & access log - which machines this deployment has been used from
# ---------------------------------------------------------------------------
# When the software is handed to someone else, this is how an administrator
# sees where it actually ran. Rows are keyed on (IP, user agent) and updated
# on sign-in and on every case created. Set false to record nothing at all.
TRACK_DEVICE_ACCESS = env_bool("TRACK_DEVICE_ACCESS", True)

# ---------------------------------------------------------------------------
# Reverse image search & online source analysis
# ---------------------------------------------------------------------------
# Every credential lives in backend/.env and is read once at startup, so
# changing one needs a backend restart. (An admin UI that wrote keys into the
# database used to exist; it was removed - .env is the single source now.)
#
# Each case searches up to three surfaces (the full image, the subject cut-out
# and the background plate) against up to three providers, so a case can cost
# as many as eight provider calls. Trim SOURCE_SEARCH_REGIONS, or set
# SOURCE_SEARCH_ENABLED=false, to spend less.
SOURCE_SEARCH_ENABLED = env_bool("SOURCE_SEARCH_ENABLED", True)
# Image bytes are sent to third-party providers by reverse-image and AI checks.
# Keep those transfers off unless an operator explicitly enables them.
ENABLE_EXTERNAL_IMAGE_UPLOADS = env_bool("ENABLE_EXTERNAL_IMAGE_UPLOADS", False)
SOURCE_SEARCH_REGIONS = [
    r.strip() for r in env("SOURCE_SEARCH_REGIONS", "full,subject,background").split(",")
    if r.strip()
]
SOURCE_SEARCH_MAX_MATCHES = env_int("SOURCE_SEARCH_MAX_MATCHES", 25)

SERPAPI_KEY = env("SERPAPI_KEY", "")
SERPAPI_ENGINE = env("SERPAPI_ENGINE", "google_lens")  # google_lens | google_reverse_image
SERPAPI_TIMEOUT_SECONDS = env_float("SERPAPI_TIMEOUT_SECONDS", 20)

TINEYE_API_KEY = env("TINEYE_API_KEY", "")
TINEYE_API_SECRET = env("TINEYE_API_SECRET", "")
TINEYE_TIMEOUT_SECONDS = env_float("TINEYE_TIMEOUT_SECONDS", 25)

# PimEyes has no self-serve developer API; the endpoint is issued with an
# approved agreement, so it is configuration rather than a constant.
PIMEYES_API_URL = env("PIMEYES_API_URL", "")
PIMEYES_API_KEY = env("PIMEYES_API_KEY", "")
PIMEYES_TIMEOUT_SECONDS = env_float("PIMEYES_TIMEOUT_SECONDS", 30)

# SerpAPI fetches the image itself, so it needs a URL it can reach from the
# internet. Blank on localhost is fine - the image is uploaded directly.
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "")

# Perceptual-hash duplicate matching threshold (Hamming distance out of 64 bits).
PHASH_DUPLICATE_THRESHOLD = env_int("PHASH_DUPLICATE_THRESHOLD", 8)

# ELA (Module 05). ELA_SCALE is the *minimum* residual gain; the module
# raises it automatically (up to 64x) so the residual's 99.5th percentile
# reaches full white. The stored heatmap is a viewing copy bounded to
# ELA_PREVIEW_MAX_EDGE px; the statistics come from the full working frame.
ELA_JPEG_QUALITY = env_int("ELA_JPEG_QUALITY", 90)
ELA_SCALE = env_int("ELA_SCALE", 15)
ELA_PREVIEW_MAX_EDGE = env_int("ELA_PREVIEW_MAX_EDGE", 2048)

# Steganography (Module 08). Pixel-domain LSB statistics are computed on the
# original pixels (never a resized copy - resampling destroys the LSB plane),
# bounded to this many megapixels from the top of the frame for very large
# lossless uploads. The LSB-plane preview is a viewing copy.
STEGO_MAX_MEGAPIXELS = env_float("STEGO_MAX_MEGAPIXELS", 24)
STEGO_PREVIEW_MAX_EDGE = env_int("STEGO_PREVIEW_MAX_EDGE", 1600)
# Aletheia's bounded, embedded Sample Pair Analysis attack.  The full upstream
# ML/Octave toolchain is deliberately not downloaded during an upload request.
ALETHEIA_ENABLED = env_bool("ALETHEIA_ENABLED", True)
ALETHEIA_SPA_THRESHOLD = min(1.0, max(0.05, env_float("ALETHEIA_SPA_THRESHOLD", 0.10)))
# External Module 08 engines. Binwalk is scan-only; StegoVeritas and zsteg use
# bounded probe sets. Every tool runs in a temporary directory with a timeout.
FORENSIC_STEGO_TOOLS_ENABLED = env_bool("FORENSIC_STEGO_TOOLS_ENABLED", True)
STEGOVERITAS_COMMAND = env("STEGOVERITAS_COMMAND", "/usr/local/bin/stegoveritas")
BINWALK_COMMAND = env("BINWALK_COMMAND", "/usr/bin/binwalk")
ZSTEG_COMMAND = env("ZSTEG_COMMAND", "/usr/local/bin/zsteg")
FORENSIC_TOOL_TIMEOUT_SECONDS = min(
    60.0, max(5.0, env_float("FORENSIC_TOOL_TIMEOUT_SECONDS", 20.0))
)
FORENSIC_TOOL_MAX_FILE_MB = min(
    150.0, max(1.0, env_float("FORENSIC_TOOL_MAX_FILE_MB", 50.0))
)

# Optional, examiner-triggered forensic scan.  Unlike the bounded checks above,
# this path may load Aletheia's ML models and is therefore never run during the
# initial upload request.  Every command still has a hard runtime and file-size
# ceiling and receives no API credentials.
DEEP_STEGO_SCAN_ENABLED = env_bool("DEEP_STEGO_SCAN_ENABLED", True)
DEEP_STEGO_TIMEOUT_SECONDS = min(
    900.0, max(30.0, env_float("DEEP_STEGO_TIMEOUT_SECONDS", 300.0))
)
DEEP_STEGO_MAX_FILE_MB = min(
    150.0, max(1.0, env_float("DEEP_STEGO_MAX_FILE_MB", 75.0))
)
ALETHEIA_COMMAND = env("ALETHEIA_COMMAND", "/usr/local/bin/aletheia.py")
STEGEXPOSE_JAR = Path(env("STEGEXPOSE_JAR", "/opt/stegexpose/StegExpose.jar"))
OUTGUESS_COMMAND = env("OUTGUESS_COMMAND", "/usr/bin/outguess")
EXIFTOOL_COMMAND = env("EXIFTOOL_COMMAND", "/usr/bin/exiftool")
STRINGS_COMMAND = env("STRINGS_COMMAND", "/usr/bin/strings")

# Password recovery runs only on a user's deep-scan/recovery action. Docker
# installs RockYou at build time. Custom dictionaries are temporary.
STEGSEEK_COMMAND = env("STEGSEEK_COMMAND", "stegseek")
STEGO_WORDLIST_PATH = Path(env(
    "STEGO_WORDLIST_PATH", "/opt/iiads/wordlists/rockyou.txt"
))
STEGO_PASSWORD_TIMEOUT_SECONDS = min(
    300.0, max(10.0, env_float("STEGO_PASSWORD_TIMEOUT_SECONDS", 120.0))
)
STEGO_CUSTOM_WORDLIST_MAX_MB = min(
    150.0, max(0.1, env_float("STEGO_CUSTOM_WORDLIST_MAX_MB", 150.0))
)

CORS_ORIGINS = env("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")

# ---------------------------------------------------------------------------
# Module 10 - Face detection (YuNet, OpenCV's bundled face DNN)
# ---------------------------------------------------------------------------
# The 232 KB ONNX model ships in app/assets (Apache-2.0, from opencv_zoo), so
# nothing is downloaded at runtime. Faces scoring below the threshold are
# dropped; 0.6 is a balanced default (0.9 = only very confident faces).
FACE_DETECTOR_MODEL = Path(env("FACE_DETECTOR_MODEL",
                              str(ASSETS_DIR / "face_detection_yunet_2023mar.onnx")))
FACE_SCORE_THRESHOLD = env_float("FACE_SCORE_THRESHOLD", 0.6)

# ---------------------------------------------------------------------------
# Module 12 - OCR & Embedded Text Detection
# ---------------------------------------------------------------------------
# Tesseract is self-hosted and needs no API key. If the binary lives somewhere
# non-standard, point TESSERACT_CMD at it.
TESSERACT_CMD = env("TESSERACT_CMD", "")
OCR_MIN_CONFIDENCE = env_int("OCR_MIN_CONFIDENCE", 45)
OCR_LANGUAGES = env("OCR_LANGUAGES", "eng")

# ---------------------------------------------------------------------------
# Section 4 - Device model photo & specs lookup (MobileAPI.dev)
# ---------------------------------------------------------------------------
# One provider, one contract: https://api.mobileapi.dev (docs at
# https://mobileapi.dev/docs/). MOBILEAPI_KEY is the API key from
# https://mobileapi.dev/api-keys, sent as "Authorization: Token <key>".
# The free plan allows 200 requests a month at roughly one every 12 seconds,
# so every lookup is cached and a rate-limited call falls back to the bundled
# offline table without retrying. Without a key the feature still resolves
# canonical model names and core specs from that table.
MOBILEAPI_URL = env("MOBILEAPI_URL", "https://api.mobileapi.dev")
MOBILEAPI_KEY = env("MOBILEAPI_KEY", "")
MOBILEAPI_TIMEOUT_SECONDS = env_float("MOBILEAPI_TIMEOUT_SECONDS", 10)
DEVICE_SPECS_CACHE_TTL_DAYS = env_int("DEVICE_SPECS_CACHE_TTL_DAYS", 30)
# A cache row that never got a provider answer (offline table or no match) is
# re-tried against the provider no more often than this, so a rate-limited
# or offline provider does not cost a request on every single case.
DEVICE_PROVIDER_RETRY_MINUTES = env_int("DEVICE_PROVIDER_RETRY_MINUTES", 60)
# The search hit is answered inside the case request; the full configuration
# (/devices/{id}/) and the photo gallery (/devices/{id}/images/) are fetched
# afterwards by a background worker that spaces provider calls by this many
# seconds (the free plan's limit is ~12 s). Set MOBILEAPI_ENRICH=false to
# stop at the summary and spend one credit per device instead of three.
MOBILEAPI_ENRICH = env_bool("MOBILEAPI_ENRICH", True)
MOBILEAPI_MIN_INTERVAL_SECONDS = env_float("MOBILEAPI_MIN_INTERVAL_SECONDS", 13)
DEVICE_GALLERY_MAX_IMAGES = env_int("DEVICE_GALLERY_MAX_IMAGES", 4)

# ---------------------------------------------------------------------------
# AI-generated / deepfake detection (Sightengine)
# Both models are requested together: 10 operations per image at current rates.
# Credentials stay server-side and are read only at startup.
# ---------------------------------------------------------------------------
SIGHTENGINE_API_USER = env("SIGHTENGINE_API_USER", "")
SIGHTENGINE_API_SECRET = env("SIGHTENGINE_API_SECRET", "")
SIGHTENGINE_TIMEOUT_SECONDS = min(120.0, max(1.0, env_float("SIGHTENGINE_TIMEOUT_SECONDS", 30)))

# ---------------------------------------------------------------------------
# Section 5 - Sessions, audit log & report lifecycle
# ---------------------------------------------------------------------------
# Redis backs session TTL, the report auto-destruction timer and the
# device-specs response cache when available. If REDIS_URL is unset (or Redis
# is unreachable) everything transparently falls back to the database, so the
# project still runs with zero extra services.
REDIS_URL = env("REDIS_URL", "")
SESSION_COOKIE_NAME = env("SESSION_COOKIE_NAME", "iiads_session")
SESSION_TTL_MINUTES = env_int("SESSION_TTL_MINUTES", 120)
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
SESSION_COOKIE_SAMESITE = env("SESSION_COOKIE_SAMESITE", "lax")

# Generated case reports auto-destruct this many hours after creation unless an
# admin explicitly retains them inside the review window (spec section 5).
REPORT_TTL_HOURS = env_float("REPORT_TTL_HOURS", 2)
REPORT_REAPER_INTERVAL_SECONDS = env_int("REPORT_REAPER_INTERVAL_SECONDS", 300)

# First-run bootstrap admin. Accounts are admin-provisioned only - there is no
# public self-signup route - so one seed account has to exist to log in with.
ADMIN_USERNAME = env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = env("ADMIN_PASSWORD", "")  # blank => generated & logged once
ADMIN_FULL_NAME = env("ADMIN_FULL_NAME", "System Administrator")

# Set false only for local experiments - it removes the auth requirement that
# the spec's section 5/6 mandate for every case endpoint.
REQUIRE_AUTH = env_bool("REQUIRE_AUTH", True)
