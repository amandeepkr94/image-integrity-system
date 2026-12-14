"""Small helpers for values that cross the image -> JSON -> database boundary.

Camera metadata is untrusted binary input.  Several phone makers NUL-pad EXIF
ASCII fields (for example ``"Xiaomi\x00..."``).  PostgreSQL correctly rejects a
NUL inside a text value, so every external string is cleaned before it reaches
the report or a model column.
"""
from __future__ import annotations

import unicodedata
import math
from collections.abc import Mapping


def clean_text(
    value,
    *,
    max_length: int | None = None,
    strip_edges: bool = True,
    normalize: bool = True,
) -> str | None:
    """Return a valid UTF-8, NUL-free string while preserving readable text."""
    if value is None:
        return None
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)

    # NUL is illegal in PostgreSQL text.  Lone UTF-16 surrogates can also
    # arrive through malformed EXIF and cannot be encoded as UTF-8.
    text = text.replace("\x00", "")
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    if normalize:
        text = unicodedata.normalize("NFC", text)
    if strip_edges:
        text = text.strip()
    if max_length is not None:
        text = text[:max_length]
    return text or None


def sanitize_for_storage(value, *, preserve_text_paths=()):
    """Recursively remove database-hostile values from a report structure.

    ``preserve_text_paths`` identifies decoded evidence whose leading/trailing
    whitespace and Unicode composition are part of the evidence. NUL bytes and
    invalid UTF-8 are still made safe for PostgreSQL and JSON storage.
    """
    preserved = frozenset(tuple(path) for path in preserve_text_paths)
    return _sanitize_for_storage(value, preserved, ())


def _sanitize_for_storage(value, preserved, path):
    if isinstance(value, str):
        verbatim = path in preserved
        return clean_text(
            value,
            strip_edges=not verbatim,
            normalize=not verbatim,
        ) or ""
    if isinstance(value, bytes):
        verbatim = path in preserved
        return clean_text(
            value,
            strip_edges=not verbatim,
            normalize=not verbatim,
        ) or ""
    if isinstance(value, Mapping):
        cleaned = {}
        for key, item in value.items():
            safe_key = (
                (clean_text(key) or "unknown")
                if isinstance(key, (str, bytes))
                else key
            )
            cleaned[safe_key] = _sanitize_for_storage(
                item, preserved, path + (safe_key,)
            )
        return cleaned
    if isinstance(value, list):
        return [
            _sanitize_for_storage(item, preserved, path + (index,))
            for index, item in enumerate(value)
        ]
    if isinstance(value, tuple):
        return [
            _sanitize_for_storage(item, preserved, path + (index,))
            for index, item in enumerate(value)
        ]
    if isinstance(value, set):
        return [
            _sanitize_for_storage(item, preserved, path + (index,))
            for index, item in enumerate(sorted(value, key=str))
        ]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
