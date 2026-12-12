"""Pump photos of AI refuels, kept on disk until the user confirms the entry.

Files live flat in ``<config>/vehicle_log/photos``; the file name is the photo id
stored in an entry's ``photos`` list. A file goes away when no entry references
it any more (see ``VehicleLogStore._changed``) or, for recognitions that never
became an entry, through the sweep once it is older than ``SWEEP_AGE_S``.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Iterable
from typing import Any

from .const import DOMAIN, PHOTO_ID_RE

_LOGGER = logging.getLogger(__name__)

SWEEP_AGE_S = 24 * 3600
CONTENT_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def photo_dir(hass) -> str:
    return hass.config.path(DOMAIN, "photos")


def is_photo_id(value: Any) -> bool:
    return isinstance(value, str) and PHOTO_ID_RE.fullmatch(value) is not None


def extension(data: bytes) -> str:
    """File extension from the magic bytes; anything unknown is treated as JPEG."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "jpg"


def referenced_photos(data: dict) -> set[str]:
    """Photo ids referenced by entries, and by quarantined records (kept safe too)."""
    refs: set[str] = set()
    for item in [*(data.get("entries") or []), *(data.get("quarantine") or [])]:
        if isinstance(item, dict) and isinstance(item.get("photos"), list):
            refs.update(p for p in item["photos"] if is_photo_id(p))
    return refs


def write_photos(directory: str, images: list[bytes]) -> list[str]:
    """Write images under new ids (blocking); returns the ids in order."""
    os.makedirs(directory, exist_ok=True)
    ids = []
    for data in images:
        photo_id = f"{uuid.uuid4().hex}.{extension(data)}"
        with open(os.path.join(directory, photo_id), "wb") as fh:
            fh.write(data)
        ids.append(photo_id)
    return ids


def read_photo(directory: str, photo_id: str) -> tuple[str, bytes] | None:
    """(content type, bytes) of a stored photo, or None if it does not exist."""
    if not is_photo_id(photo_id):
        raise ValueError("invalid photo id")
    try:
        with open(os.path.join(directory, photo_id), "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return None
    return CONTENT_TYPES[photo_id.rsplit(".", 1)[1]], data


def delete_photos(directory: str, ids: Iterable[str]) -> None:
    """Delete the given photos (blocking); errors are logged, never raised."""
    for photo_id in ids:
        if not is_photo_id(photo_id):
            continue
        try:
            os.remove(os.path.join(directory, photo_id))
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOGGER.warning("Could not delete photo %s: %s", photo_id, err)


def sweep(directory: str, referenced: set[str], now: float | None = None) -> list[str]:
    """Delete unreferenced files older than SWEEP_AGE_S (blocking); returns their names."""
    now = time.time() if now is None else now
    removed = []
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return []
    except OSError as err:
        _LOGGER.warning("Could not list photos: %s", err)
        return []
    for name in names:
        if name in referenced:
            continue
        path = os.path.join(directory, name)
        try:
            if not os.path.isfile(path) or now - os.path.getmtime(path) < SWEEP_AGE_S:
                continue
            os.remove(path)
            removed.append(name)
        except OSError as err:
            _LOGGER.warning("Could not delete photo %s: %s", name, err)
    return removed


async def async_delete(hass, ids: Iterable[str]) -> None:
    await hass.async_add_executor_job(delete_photos, photo_dir(hass), list(ids))


async def async_sweep(hass, store) -> list[str]:
    """Remove leftovers of recognitions that never became an entry."""
    removed = await hass.async_add_executor_job(
        sweep, photo_dir(hass), referenced_photos(store.data)
    )
    if removed:
        _LOGGER.info("Removed %d unused refuel photo(s)", len(removed))
    return removed
