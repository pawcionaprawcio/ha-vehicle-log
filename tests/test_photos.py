"""AI-origin marker on entries and refuel photos kept until confirmed."""
import base64
import os
import time
from unittest.mock import patch

import pytest

from custom_components.vehicle_log import photos
from custom_components.vehicle_log.const import DOMAIN
from custom_components.vehicle_log.store import VehicleLogStore
from custom_components.vehicle_log.xlsx_import import parse_car_notes_xlsx
from tests.conftest import save_vehicle, ws_call, ws_raw
from tests.test_store import TWO_VEHICLES, _seed
from tests.xlsx_factory import make_xlsx

REAL_PHOTO_DIR = photos.photo_dir  # conftest points photo_dir at tmp_path
P1 = "a" * 32 + ".jpg"
P2 = "b" * 32 + ".png"
P3 = "c" * 32 + ".webp"
JPEG = b"\xff\xd8\xff\xe0jpeg-bytes"
PNG = b"\x89PNG\r\n\x1a\nrest"
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


async def _store(hass) -> VehicleLogStore:
    store = VehicleLogStore(hass)
    await store.async_load()
    return store


def _refuel(vid, **kw):
    e = {
        "vehicle_id": vid, "kind": "refuel", "date": "2026-12-12",
        "odometer": 1000, "total": 150.0, "litres": 50.0, "full_tank": True,
        "fuel_type": "LPG",
    }
    e.update(kw)
    return e


def _put(hass, *names, age_s=0):
    directory = photos.photo_dir(hass)
    os.makedirs(directory, exist_ok=True)
    for name in names:
        path = os.path.join(directory, name)
        with open(path, "wb") as fh:
            fh.write(JPEG)
        if age_s:
            old = time.time() - age_s
            os.utime(path, (old, old))


def _exists(hass, name):
    return os.path.exists(os.path.join(photos.photo_dir(hass), name))


# --- store: fields -----------------------------------------------------------


async def test_manual_entry_gets_ai_defaults(hass):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"]))
    assert e["ai"] is False and e["ai_pending"] is False and e["photos"] == []


async def test_ai_entry_keeps_marker_and_photos(hass):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(
        _refuel(v["id"], ai=True, ai_pending=True, photos=[P1, P2, P3])
    )
    assert e["ai"] is True and e["ai_pending"] is True
    assert e["photos"] == [P1, P2, P3]


@pytest.mark.parametrize("patch_", [
    {"ai": "yes"},
    {"ai": None},
    {"ai_pending": 1},
    {"ai": True, "ai_pending": True, "photos": "a.jpg"},
    {"ai": True, "ai_pending": True, "photos": ["../../etc/passwd"]},
    {"ai": True, "ai_pending": True, "photos": ["A" * 32 + ".jpg"]},
    {"ai": True, "ai_pending": True, "photos": ["a" * 32 + ".gif"]},
    {"ai": True, "ai_pending": True, "photos": [P1, P1]},
    {"ai": True, "ai_pending": True, "photos": [f"{i:032x}.jpg" for i in range(6)]},
    {"ai": True, "ai_pending": True, "photos": [5]},
    {"ai": False, "ai_pending": True},
    {"ai": True, "ai_pending": False, "photos": [P1]},
], ids=["ai_text", "ai_none", "pending_int", "photos_text", "traversal", "upper",
        "gif", "duplicate", "too_many", "not_text", "pending_without_ai",
        "photos_without_pending"])
async def test_ai_fields_reject_bad_input(hass, patch_):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    with pytest.raises(ValueError):
        await store.async_save_entry(_refuel(v["id"], **patch_))
    assert store.data["entries"] == []


async def test_confirmed_ai_entry_has_no_photos(hass):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"], ai=True, ai_pending=False))
    assert e["ai"] is True and e["ai_pending"] is False and e["photos"] == []


async def test_edit_without_ai_fields_keeps_stored_ones(hass):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(
        _refuel(v["id"], ai=True, ai_pending=True, photos=[P1])
    )
    edited = await store.async_save_entry(_refuel(v["id"], id=e["id"], litres=40.0))
    assert edited["ai"] is True and edited["ai_pending"] is True
    assert edited["photos"] == [P1]
    assert edited["litres"] == 40.0


async def test_old_entries_get_ai_defaults(hass, hass_storage):
    _seed(
        hass_storage,
        vehicles=[{"id": "v1", "name": "A", "purchase_date": None, "icon": None, "fuel_types": []}],
        entries=[{"id": "e1", "vehicle_id": "v1", "kind": "odometer",
                  "date": "2026-12-01", "odometer": 1000}],
    )
    store = await _store(hass)
    e = store.data["entries"][0]
    assert e["ai"] is False and e["ai_pending"] is False and e["photos"] == []


async def test_load_repairs_bad_ai_fields(hass, hass_storage):
    base = {"vehicle_id": "v1", "kind": "refuel", "fuel_type": "LPG", "date": "2026-12-01",
            "odometer": 1000, "total": 150.0, "litres": 50.0, "price_per_litre": 3.0,
            "full_tank": True}
    _seed(
        hass_storage,
        vehicles=[{"id": "v1", "name": "A", "purchase_date": None, "icon": None, "fuel_types": []}],
        entries=[
            {**base, "id": "e1", "ai": "x", "ai_pending": None, "photos": "nope"},
            {**base, "id": "e2", "ai": False, "ai_pending": True, "photos": []},
            {**base, "id": "e3", "ai": False, "ai_pending": False, "photos": [P1]},
            {**base, "id": "e4", "ai": True, "ai_pending": True, "photos": [P1, "../x"]},
        ],
    )
    store = await _store(hass)
    e1, e2, e3, e4 = store.data["entries"]
    assert (e1["ai"], e1["ai_pending"], e1["photos"]) == (False, False, [])
    assert (e2["ai"], e2["ai_pending"]) == (True, True)
    # photos are never dropped silently: the entry becomes pending AI again
    assert (e3["ai"], e3["ai_pending"], e3["photos"]) == (True, True, [P1])
    assert (e4["ai"], e4["ai_pending"], e4["photos"]) == (True, True, [])
    assert store.data["quarantine"] == []


async def test_import_entries_have_ai_defaults(hass):
    store = await _store(hass)
    await store.async_import(parse_car_notes_xlsx(make_xlsx(TWO_VEHICLES)))
    assert store.data["entries"]
    assert all(
        e["ai"] is False and e["ai_pending"] is False and e["photos"] == []
        for e in store.data["entries"]
    )


# --- store: photo files deleted when no longer referenced ---------------------


async def test_confirm_deletes_photos(hass):
    store = await _store(hass)
    _put(hass, P1, P2)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(
        _refuel(v["id"], ai=True, ai_pending=True, photos=[P1, P2])
    )
    await hass.async_block_till_done()
    assert _exists(hass, P1) and _exists(hass, P2)
    await store.async_save_entry({**e, "ai_pending": False, "photos": []})
    await hass.async_block_till_done()
    assert not _exists(hass, P1) and not _exists(hass, P2)
    assert store.data["entries"][0]["ai"] is True


async def test_delete_entry_and_vehicle_delete_photos(hass):
    store = await _store(hass)
    _put(hass, P1, P2, P3)
    v = await store.async_save_vehicle({"name": "Car"})
    e1, e2 = await store.async_save_entries([
        _refuel(v["id"], ai=True, ai_pending=True, photos=[P1, P2]),
        _refuel(v["id"], fuel_type="Pb95", ai=True, ai_pending=True, photos=[P1, P2]),
    ])
    other = await store.async_save_vehicle({"name": "Other"})
    await store.async_save_entry(_refuel(other["id"], ai=True, ai_pending=True, photos=[P3]))
    await store.async_delete_entry(e1["id"])
    await hass.async_block_till_done()
    assert _exists(hass, P1)  # still referenced by the second refuel
    await store.async_delete_vehicle(v["id"])
    await hass.async_block_till_done()
    assert not _exists(hass, P1) and not _exists(hass, P2)
    assert _exists(hass, P3)


async def test_photos_deleted_only_after_data_is_saved(hass, hass_storage):
    store = await _store(hass)
    _put(hass, P1)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"], ai=True, ai_pending=True, photos=[P1]))
    await hass.async_block_till_done()
    seen = []
    real_save = store._store.async_save

    async def save(data):
        seen.append(_exists(hass, P1))
        await real_save(data)

    with patch.object(store._store, "async_save", save):
        await store.async_save_entry({**e, "ai_pending": False, "photos": []})
        await hass.async_block_till_done()
    assert seen and seen[0] is True  # the file was still there while saving
    stored = hass_storage[DOMAIN]["data"]["entries"][0]
    assert stored["photos"] == [] and stored["ai_pending"] is False
    assert not _exists(hass, P1)


async def test_photos_kept_when_save_fails(hass, caplog):
    store = await _store(hass)
    _put(hass, P1)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"], ai=True, ai_pending=True, photos=[P1]))
    await hass.async_block_till_done()
    with patch.object(store._store, "async_save", side_effect=OSError("disk full")):
        await store.async_delete_entry(e["id"])
        await hass.async_block_till_done()
    assert _exists(hass, P1)
    assert "Could not save" in caplog.text


async def test_photo_delete_errors_are_logged_not_raised(hass, caplog):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"], ai=True, ai_pending=True, photos=[P1]))
    with patch("custom_components.vehicle_log.photos.os.remove", side_effect=PermissionError("no")):
        await store.async_delete_entry(e["id"])
        await hass.async_block_till_done()
    assert store.data["entries"] == []
    assert "Could not delete" in caplog.text


async def test_missing_photo_file_does_not_block_save(hass):
    store = await _store(hass)
    v = await store.async_save_vehicle({"name": "Car"})
    e = await store.async_save_entry(_refuel(v["id"], ai=True, ai_pending=True, photos=[P1]))
    assert e["photos"] == [P1]
    await store.async_delete_entry(e["id"])
    await hass.async_block_till_done()


# --- photo module ------------------------------------------------------------


def test_photo_dir_is_in_config(hass):
    path = REAL_PHOTO_DIR(hass)
    assert path == hass.config.path("vehicle_log", "photos")


@pytest.mark.parametrize(("data", "ext"), [(JPEG, "jpg"), (PNG, "png"), (WEBP, "webp"),
                                           (b"???", "jpg")])
def test_write_photos_extension_from_magic(tmp_path, data, ext):
    ids = photos.write_photos(str(tmp_path / "p"), [data])
    assert len(ids) == 1 and ids[0].endswith(f".{ext}")
    assert photos.PHOTO_ID_RE.fullmatch(ids[0])
    assert (tmp_path / "p" / ids[0]).read_bytes() == data


async def test_sweep_deletes_old_unreferenced_files_only(hass, hass_storage):
    _put(hass, P1, P2, age_s=25 * 3600)
    _put(hass, P3)  # fresh: a recognition may still be on its way to a save
    stale = "d" * 32 + ".jpg"
    _put(hass, stale, age_s=25 * 3600)
    _seed(
        hass_storage,
        vehicles=[{"id": "v1", "name": "A", "purchase_date": None, "icon": None, "fuel_types": []}],
        entries=[{"id": "e1", "vehicle_id": "v1", "kind": "refuel", "fuel_type": "LPG",
                  "date": "2026-12-01", "odometer": 1000, "total": 150.0, "litres": 50.0,
                  "full_tank": True, "ai": True, "ai_pending": True, "photos": [P1]}],
        quarantine=[{"id": "q1", "photos": [P2], "reason": "x"}],
    )
    store = await _store(hass)
    removed = await photos.async_sweep(hass, store)
    assert removed == [stale]
    assert _exists(hass, P1) and _exists(hass, P2) and _exists(hass, P3)
    assert not _exists(hass, stale)


async def test_sweep_without_directory_is_quiet(hass):
    store = await _store(hass)
    assert await photos.async_sweep(hass, store) == []


async def test_sweep_runs_at_setup(hass, hass_ws_client):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    stale = "e" * 32 + ".jpg"
    _put(hass, stale, age_s=25 * 3600)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Vehicle Log")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not _exists(hass, stale)


async def test_daily_tick_sweeps(hass, ws, freezer, setup_entry):
    from datetime import datetime

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    # reload at a known frozen time so the 09:00 tick is scheduled from it
    freezer.move_to("2026-12-12 10:00:00")
    assert await hass.config_entries.async_reload(setup_entry.entry_id)
    await hass.async_block_till_done()
    stale = "f" * 32 + ".jpg"
    _put(hass, stale, age_s=25 * 3600)
    now = datetime(2026, 12, 13, 9, 0, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    assert not _exists(hass, stale)


# --- websocket ---------------------------------------------------------------


def _configure_ai(hass):
    hass.data[DOMAIN]["ai_options"] = {"claude_path": "/x/claude", "claude_token": "", "claude_model": "sonnet"}


_SUGGESTION = {"odometer": 206290, "date": "2026-12-12", "time": "10:00", "refuels": [], "notes": ""}


async def test_recognize_stores_photos_after_cli_and_returns_ids(hass, ws):
    _configure_ai(hass)
    vid = await save_vehicle(ws)
    images = [{"data": base64.b64encode(JPEG).decode(), "taken_at": None},
              {"data": base64.b64encode(PNG).decode(), "taken_at": None}]
    seen = {}

    async def fake(_hass, _opts, imgs, *_rest):
        directory = photos.photo_dir(hass)
        seen["files"] = sorted(os.listdir(directory)) if os.path.isdir(directory) else []
        return dict(_SUGGESTION)

    with patch("custom_components.vehicle_log.ai_refuel.recognize", side_effect=fake):
        result = await ws_call(ws, "vehicle_log/recognize_refuel", vehicle_id=vid, images=images)
    ids = result["photos"]
    assert len(ids) == 2 and ids[0].endswith(".jpg") and ids[1].endswith(".png")
    assert seen["files"] == []
    assert sorted(os.listdir(photos.photo_dir(hass))) == sorted(ids)
    got = await ws_call(ws, "vehicle_log/photo/get", photo_id=ids[1])
    assert got["content_type"] == "image/png"
    assert base64.b64decode(got["data"]) == PNG


async def test_recognize_failure_stores_no_photos(hass, ws):
    from custom_components.vehicle_log.ai_refuel import AiError

    _configure_ai(hass)
    vid = await save_vehicle(ws)
    images = [{"data": base64.b64encode(JPEG).decode(), "taken_at": None}]
    with patch("custom_components.vehicle_log.ai_refuel.recognize", side_effect=AiError("ai_failed")):
        msg = await ws_raw(ws, "vehicle_log/recognize_refuel", vehicle_id=vid, images=images)
    assert msg["error"]["code"] == "ai_failed"
    assert not os.path.isdir(photos.photo_dir(hass)) or os.listdir(photos.photo_dir(hass)) == []


@pytest.mark.parametrize("photo_id", ["../secrets.yaml", "a" * 32 + ".gif", "x.jpg", ""])
async def test_photo_get_rejects_bad_ids(hass, ws, photo_id):
    msg = await ws_raw(ws, "vehicle_log/photo/get", photo_id=photo_id)
    assert msg["error"]["code"] == "invalid_input"


async def test_photo_get_unknown_is_not_found(hass, ws):
    msg = await ws_raw(ws, "vehicle_log/photo/get", photo_id=P1)
    assert msg["error"]["code"] == "not_found"


async def test_ws_ai_entry_round_trip(hass, ws):
    vid = await save_vehicle(ws)
    view = await ws_call(ws, "vehicle_log/entry/save", entry=_refuel(
        vid, ai=True, ai_pending=True, photos=[P1]))
    e = view["vehicles"][0]["entries"][0]
    assert (e["ai"], e["ai_pending"], e["photos"]) == (True, True, [P1])
    msg = await ws_raw(ws, "vehicle_log/entry/save", entry=_refuel(vid, ai=False, ai_pending=True))
    assert msg["error"]["code"] == "invalid_input"
