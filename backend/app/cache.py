"""
Redis-backed key/value cache with a transparent in-process fallback.

Spec section 2 lists Redis for session TTL, the report auto-destruction timer
and the device-specs response cache. Redis is genuinely used when REDIS_URL is
set and reachable; when it isn't, this falls back to an in-process dict with
the same TTL semantics so the project still runs with zero extra services
(sessions additionally persist in the `sessions` table, so a restart with no
Redis doesn't silently log everyone out mid-window).
"""
import logging
import threading
import time
from typing import Optional

from app.config import REDIS_URL

logger = logging.getLogger(__name__)

_redis_client = None
_redis_checked = False
_local_store: dict[str, tuple[str, float]] = {}
_local_lock = threading.Lock()


def get_redis():
    """Returns a connected Redis client, or None when Redis isn't configured
    or isn't reachable. The connection is probed once and then remembered."""
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    if not REDIS_URL:
        logger.info("REDIS_URL not set - using in-process cache fallback.")
        return None
    try:
        import redis

        client = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=2)
        client.ping()
        _redis_client = client
        logger.info("Connected to Redis at %s", REDIS_URL)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Redis unavailable (%s) - using in-process cache fallback.", exc)
        _redis_client = None
    return _redis_client


def is_redis_active() -> bool:
    return get_redis() is not None


def cache_set(key: str, value: str, ttl_seconds: Optional[int] = None) -> None:
    client = get_redis()
    if client is not None:
        try:
            if ttl_seconds:
                client.setex(key, ttl_seconds, value)
            else:
                client.set(key, value)
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis set failed (%s) - falling back to local cache.", exc)
    expiry = time.time() + ttl_seconds if ttl_seconds else float("inf")
    with _local_lock:
        _local_store[key] = (value, expiry)


def cache_get(key: str) -> Optional[str]:
    client = get_redis()
    if client is not None:
        try:
            return client.get(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis get failed (%s) - falling back to local cache.", exc)
    with _local_lock:
        entry = _local_store.get(key)
        if not entry:
            return None
        value, expiry = entry
        if expiry < time.time():
            _local_store.pop(key, None)
            return None
        return value


def cache_delete(key: str) -> None:
    client = get_redis()
    if client is not None:
        try:
            client.delete(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis delete failed (%s).", exc)
    with _local_lock:
        _local_store.pop(key, None)
