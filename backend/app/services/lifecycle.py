"""
Report lifecycle / auto-destruction (spec section 5).

An expired case is removed along with every artifact it generated (upload, ELA
heatmap, annotated faces, OCR annotation, enhancement preview), so no image
data is left on disk. The audit entry survives - audit history is never
silently overwritten.
"""
import asyncio
import datetime as dt
import json
import logging
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from sqlalchemy.orm import Session

from app.config import REPORT_REAPER_INTERVAL_SECONDS, STATIC_DIR
from app.database import SessionLocal
from app.models import AuditLog, DeviceSpecCache, ImageRecord

logger = logging.getLogger(__name__)
_ORPHAN_GRACE_SECONDS = 15 * 60
_GENERATED_DIRS = frozenset({
    "devices", "ela", "enhanced", "faces", "ocr", "segments", "stego", "uploads",
})

# Report keys whose values are /static/... URLs pointing at generated files.
_ARTIFACT_PATHS = (
    ("file", "preview_url"),
    ("ela", "heatmap_url"),
    ("face_object_detection", "annotated_image_url"),
    ("embedded_text", "annotated_image_url"),
    ("steganography", "lsb_preview_url"),
    ("enhancement", "preview_url"),   # reports from before Module 13 became on-demand
)


def is_record_live(record: ImageRecord) -> bool:
    """Whether a case may still be viewed or used by case-scoped tools."""
    if record.retained or record.expires_at is None:
        return True
    return record.expires_at > dt.datetime.utcnow()


def delete_case_artifacts(record: ImageRecord) -> list[str]:
    """Removes every generated file belonging to this case. Returns the
    /static URLs that were actually deleted."""
    removed = []
    try:
        report = json.loads(record.report_json or "{}")
    except (TypeError, ValueError):
        report = {}

    urls = {f"/static/{relative}" for relative in _json_references(record.report_json)}
    for section, key in _ARTIFACT_PATHS:
        url = (report.get(section) or {}).get(key)
        if url:
            urls.add(url)

    # Module 07a writes two files per cut-out (a transparent PNG to look at and
    # a JPEG that went to the providers), nested one level deeper than the
    # flat section/key pairs above reach.
    for cut in ((report.get("subject_background_split") or {}).get("regions") or {}).values():
        for key in ("url", "search_image_url"):
            if cut.get(key):
                urls.add(cut[key])

    # Always include the stored upload, even if the report JSON is unreadable.
    if record.stored_filename:
        urls.add(f"/static/uploads/{record.stored_filename}")

    for url in urls:
        relative = _static_relative(url)
        if relative is None:
            continue
        # Device reference photos are shared across cases via the specs cache,
        # so they are never deleted with an individual case.
        if relative.startswith("devices/"):
            continue
        path = STATIC_DIR / relative
        if not path.resolve().is_relative_to(STATIC_DIR.resolve()):
            continue
        try:
            if path.is_file():
                path.unlink()
                removed.append(url)
        except OSError as exc:
            logger.warning("Could not delete artifact %s: %s", path, exc)

    # Enhancement previews are rendered on demand and not listed in the report,
    # so they are found by name instead. The .json sidecars hold the settings
    # each was rendered with and go with them.
    for path in (STATIC_DIR / "enhanced").glob(f"tech_{record.id}_*"):
        try:
            path.unlink()
            removed.append(f"/static/enhanced/{path.name}")
        except OSError as exc:
            logger.warning("Could not delete artifact %s: %s", path, exc)
    return removed


def _walk_strings(value):
    """Yield strings from nested report/cache JSON without assuming a schema."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def _static_relative(value: str | None) -> str | None:
    """Convert a local /static URL to a safe path relative to STATIC_DIR."""
    if not value or "/static/" not in value:
        return None
    raw = unquote(value.split("/static/", 1)[1].split("?", 1)[0].split("#", 1)[0])
    candidate = PurePosixPath(raw.replace("\\", "/"))
    if candidate.is_absolute() or ".." in candidate.parts or len(candidate.parts) < 2:
        return None
    if candidate.parts[0] not in _GENERATED_DIRS:
        return None
    return candidate.as_posix()


def _json_references(raw: str | None) -> set[str]:
    if not raw:
        return set()
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        # Preserve any syntactically visible local paths even if a legacy row
        # contains malformed JSON. Deletion should fail safe.
        return {
            relative
            for match in re.findall(r"/static/[^\"'<>]+", raw)
            if (relative := _static_relative(match))
        }
    return {
        relative
        for item in _walk_strings(value)
        if (relative := _static_relative(item))
    }


def orphaned_artifact_files(db: Session) -> list[Path]:
    """Return old generated files that no database row can still reach.

    Analysis writes files before committing the case row, so every directory
    uses the same grace period. Device photos referenced by the shared cache
    and on-demand enhancements for live case IDs remain protected.
    """
    referenced: set[str] = set()
    active_case_ids: set[int] = set()

    for record in db.query(ImageRecord).all():
        active_case_ids.add(record.id)
        if record.stored_filename:
            name = Path(record.stored_filename).name
            if name == record.stored_filename:
                referenced.add(f"uploads/{name}")
        referenced.update(_json_references(record.report_json))

    for cached in db.query(DeviceSpecCache).all():
        for value in (
            cached.local_image_path,
            cached.specs_json,
            cached.gallery_json,
            cached.spec_groups_json,
        ):
            if isinstance(value, str):
                relative = _static_relative(value)
                if relative:
                    referenced.add(relative)
                referenced.update(_json_references(value))

    cutoff = time.time() - _ORPHAN_GRACE_SECONDS
    static_root = STATIC_DIR.resolve()
    orphans: list[Path] = []
    for directory in sorted(_GENERATED_DIRS):
        root = STATIC_DIR / directory
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.is_symlink() or path.name == ".gitkeep":
                continue
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(static_root):
                    continue
                relative = resolved.relative_to(static_root).as_posix()
                if relative in referenced:
                    continue
                if directory == "enhanced":
                    match = re.match(r"tech_(\d+)_", path.name)
                    if match and int(match.group(1)) in active_case_ids:
                        continue
                if path.stat().st_mtime <= cutoff:
                    orphans.append(path)
            except OSError:
                continue
    return orphans


def reap_expired_reports(db: Session) -> int:
    """Deletes every case whose TTL has passed and that no admin retained."""
    now = dt.datetime.utcnow()
    expired = (
        db.query(ImageRecord)
        .filter(
            ImageRecord.retained.is_(False),
            ImageRecord.expires_at.isnot(None),
            ImageRecord.expires_at < now,
        )
        .all()
    )
    if not expired:
        return 0

    for record in expired:
        removed = delete_case_artifacts(record)
        db.add(AuditLog(
            actor_id=None,
            actor_username="system",
            action="case.auto_destroyed",
            case_id=record.id,
            detail=(
                f"{record.original_filename}: report TTL expired at "
                f"{record.expires_at.isoformat()}; {len(removed)} artifact file(s) deleted"
            ),
        ))
        db.delete(record)

    db.commit()
    logger.info("Report reaper destroyed %d expired case(s).", len(expired))
    return len(expired)


async def reaper_loop() -> None:
    """Background task started on application startup. Runs one sweep
    immediately so a restart cleans up anything that expired while the
    process was down, then sweeps on the configured interval."""
    while True:
        db = SessionLocal()
        try:
            reap_expired_reports(db)
            from app.security import purge_expired_sessions

            purge_expired_sessions(db)

            for path in orphaned_artifact_files(db):
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("Could not delete orphaned artifact %s: %s", path, exc)
        except Exception as exc:  # noqa: BLE001
            # Never let a bad sweep kill the loop - the next tick retries.
            logger.error("Report reaper sweep failed: %s", exc)
        finally:
            db.close()
        await asyncio.sleep(REPORT_REAPER_INTERVAL_SECONDS)
