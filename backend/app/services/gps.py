"""
Module 03 - GPS & Geolocation Intelligence

Extracts latitude / longitude / altitude / GPS timestamp / direction from the
EXIF GPS IFD, then reverse-geocodes the coordinate. If no GPS metadata is
present this says so explicitly - it never invents or estimates a location.
"""
import io
import logging
import math

import requests
from PIL import Image

from app.config import (
    ENABLE_REVERSE_GEOCODING,
    GEOCODER_USER_AGENT,
    GOOGLE_MAPS_API_KEY,
)

logger = logging.getLogger(__name__)

_GPS_TAG_NAMES = {
    0: "GPSVersionID", 1: "GPSLatitudeRef", 2: "GPSLatitude", 3: "GPSLongitudeRef",
    4: "GPSLongitude", 5: "GPSAltitudeRef", 6: "GPSAltitude", 7: "GPSTimeStamp",
    12: "GPSSpeedRef", 13: "GPSSpeed", 17: "GPSImgDirectionRef", 18: "GPSImgDirection",
    29: "GPSDateStamp",
}


def _to_degrees(value):
    """EXIF stores GPS as ((deg,1),(min,1),(sec,100)) rationals."""
    def r(x):
        try:
            return float(x[0]) / float(x[1])
        except (TypeError, ZeroDivisionError):
            return float(x)

    degrees, minutes, seconds = map(r, value)
    if not math.isfinite(degrees) or degrees < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise ValueError("invalid degrees, minutes or seconds")
    return degrees + minutes / 60 + seconds / 3600


def _unavailable(message: str, status: str = "limited") -> dict:
    return {
        "available": False,
        "status": status,
        "message": message,
        "coordinate_source": None,
        "coordinates_inferred": False,
        "latitude": None,
        "longitude": None,
        "altitude_m": None,
        "direction_deg": None,
        "timestamp_utc": None,
        "place_name": None,
        "geocoder": None,
        "map_embed_available": False,
    }


def extract_gps(raw_bytes: bytes) -> dict:
    gps_ifd = {}
    with Image.open(io.BytesIO(raw_bytes)) as img:
        exif = img.getexif()
        try:
            raw_gps = exif.get_ifd(0x8825)
            for tag_id, value in raw_gps.items():
                gps_ifd[_GPS_TAG_NAMES.get(tag_id, tag_id)] = value
        except Exception:  # noqa: BLE001
            return _unavailable("The embedded EXIF GPS directory could not be read.", "unavailable")

    if not gps_ifd:
        return _unavailable(
            "GPS location not available in embedded EXIF metadata. Exact coordinates "
            "cannot generally be recovered from pixels alone, and this module does not "
            "estimate a location from visual content.",
            "not_present",
        )

    lat_ref = gps_ifd.get("GPSLatitudeRef")
    lon_ref = gps_ifd.get("GPSLongitudeRef")
    if (
        "GPSLatitude" not in gps_ifd or "GPSLongitude" not in gps_ifd
        or lat_ref not in ("N", b"N", "S", b"S")
        or lon_ref not in ("E", b"E", "W", b"W")
    ):
        return _unavailable("EXIF GPS metadata is missing coordinates or valid hemisphere references.")

    try:
        lat = _to_degrees(gps_ifd["GPSLatitude"])
        lon = _to_degrees(gps_ifd["GPSLongitude"])
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return _unavailable("EXIF GPS coordinate values could not be read.")
    if lat_ref in ("S", b"S"):
        lat = -lat
    if lon_ref in ("W", b"W"):
        lon = -lon
    if not math.isfinite(lat) or not math.isfinite(lon) or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return _unavailable("GPS metadata contains coordinates outside the valid latitude/longitude range.")

    altitude = None
    if "GPSAltitude" in gps_ifd:
        try:
            a = gps_ifd["GPSAltitude"]
            altitude = float(a[0]) / float(a[1]) if isinstance(a, tuple) else float(a)
            if gps_ifd.get("GPSAltitudeRef") in (1, b"\x01"):
                altitude = -altitude
            if not math.isfinite(altitude):
                altitude = None
        except Exception:  # noqa: BLE001
            altitude = None

    direction = None
    if "GPSImgDirection" in gps_ifd:
        try:
            d = gps_ifd["GPSImgDirection"]
            direction = float(d[0]) / float(d[1]) if isinstance(d, tuple) else float(d)
            if not math.isfinite(direction):
                direction = None
        except Exception:  # noqa: BLE001
            direction = None

    timestamp_utc = None
    if "GPSTimeStamp" in gps_ifd and "GPSDateStamp" in gps_ifd:
        try:
            h, m, s = gps_ifd["GPSTimeStamp"]
            timestamp_utc = (
                f"{gps_ifd['GPSDateStamp']} "
                f"{int(float(h)):02d}:{int(float(m)):02d}:{int(float(s)):02d} UTC"
            )
        except Exception:  # noqa: BLE001
            timestamp_utc = None

    place_name, geocoder = (None, None)
    if ENABLE_REVERSE_GEOCODING:
        place_name, geocoder = _reverse_geocode(lat, lon)

    return {
        "available": True,
        "status": "available",
        "message": None,
        "coordinate_source": "EXIF GPS IFD",
        "coordinates_inferred": False,
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
        "altitude_m": round(altitude, 2) if altitude is not None else None,
        "direction_deg": round(direction, 1) if direction is not None else None,
        "timestamp_utc": timestamp_utc,
        "place_name": place_name,
        "geocoder": geocoder,
        # Tells the frontend whether to render the Google Maps embed or fall
        # back to the OpenStreetMap embed. The key itself is never sent here.
        "map_embed_available": bool(GOOGLE_MAPS_API_KEY),
    }


def _reverse_geocode(lat: float, lon: float) -> tuple[str | None, str | None]:
    if GOOGLE_MAPS_API_KEY:
        address = _google_geocode(lat, lon)
        if address:
            return address, "google"
        # Fall through to Nominatim rather than losing the place name.
    address = _nominatim_geocode(lat, lon)
    return (address, "nominatim") if address else (None, None)


def _google_geocode(lat: float, lon: float) -> str | None:
    try:
        resp = requests.get(
            "https://maps.googleapis.com/maps/api/geocode/json",
            params={"latlng": f"{lat},{lon}", "key": GOOGLE_MAPS_API_KEY},
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status")
        if status == "OK" and data.get("results"):
            return data["results"][0].get("formatted_address")
        if status == "ZERO_RESULTS":
            return None
        # REQUEST_DENIED / OVER_QUERY_LIMIT etc. - surface the reason once so a
        # misconfigured key is diagnosable instead of silently degrading.
        logger.warning(
            "Google geocoding returned %s: %s", status, data.get("error_message", "no detail")
        )
        return None
    except Exception as exc:  # noqa: BLE001
        logger.info("Google geocoding unavailable: %s", exc)
        return None


def _nominatim_geocode(lat: float, lon: float) -> str | None:
    try:
        from geopy.geocoders import Nominatim

        geolocator = Nominatim(user_agent=GEOCODER_USER_AGENT, timeout=8)
        location = geolocator.reverse((lat, lon), language="en", exactly_one=True)
        return location.address if location else None
    except Exception as exc:  # noqa: BLE001
        logger.info("Nominatim reverse geocoding unavailable: %s", exc)
        return None
