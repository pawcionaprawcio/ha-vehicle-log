"""Tests for setup, panel registration and the websocket API."""
import base64
import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vehicle_log.const import DOMAIN
from tests.conftest import save_vehicle, ws_call, ws_raw
from tests.test_store import TWO_VEHICLES
from tests.xlsx_factory import make_xlsx


async def test_panel_registered(hass, setup_entry):
    assert "vehicle-log" in hass.data["frontend_panels"]
    assert hass.data[DOMAIN]["store"] is not None


@pytest.mark.parametrize(
    ("language", "title"),
    [("pl", "Dziennik pojazdu"), ("pl-PL", "Dziennik pojazdu"), ("en", "Vehicle Log"), ("de", "Vehicle Log")],
)
async def test_sidebar_title_follows_language(hass, language, title):
    hass.config.language = language
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Vehicle Log")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data["frontend_panels"]["vehicle-log"].sidebar_title == title


async def test_config_flow_single_instance(hass):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "form"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry" and r["title"] == "Vehicle Log"
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert r["type"] == "abort" and r["reason"] == "single_instance_allowed"


async def test_get_empty(hass, ws):
    view = await ws_call(ws, "vehicle_log/get")
    assert view["vehicles"] == []
    assert "service_types" in view and "fuel_types" in view


async def test_entry_save_accepts_decimal_comma(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={
            "vehicle_id": vid, "kind": "refuel", "date": "2026-11-15",
            "time": "08:30", "odometer": "1000", "litres": "",
            "price_per_litre": "5,79", "total": "289,50", "full_tank": True,
        },
    )
    e = r["vehicles"][0]["entries"][0]
    assert e["litres"] == 50.0 and e["price_per_litre"] == 5.79
    assert e["odometer"] == 1000 and isinstance(e["odometer"], int)


async def test_entry_save_drops_unknown_keys_and_deletes(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={"vehicle_id": vid, "kind": "odometer", "date": "2026-11-15",
               "odometer": "12000", "bogus": 1},
    )
    eid = r["vehicles"][0]["entries"][0]["id"]
    assert "bogus" not in r["vehicles"][0]["entries"][0]
    r = await ws_call(ws, "vehicle_log/entry/delete", entry_id=eid)
    assert r["vehicles"][0]["entries"] == []


async def test_invalid_entry_returns_error(hass, ws):
    msg = await ws_raw(
        ws, "vehicle_log/entry/save",
        entry={"vehicle_id": "nope", "kind": "service", "date": "2026-11-15"},
    )
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"


async def test_vehicle_delete(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(ws, "vehicle_log/vehicle/delete", vehicle_id=vid)
    assert r["vehicles"] == []


async def test_reminder_save_edit_reset_delete(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/reminder/save",
        reminder={
            "vehicle_id": vid, "service_type": "oil_filter", "text": "Olej",
            "interval_km": "10000", "interval_months": "12",
            "baseline_date": "2026-09-08", "baseline_odometer": "60000",
        },
    )
    rem = r["vehicles"][0]["reminders"][0]
    assert rem["interval_km"] == 10000 and rem["baseline_odometer"] == 60000
    # edit without baseline keeps it
    r = await ws_call(
        ws, "vehicle_log/reminder/save",
        reminder={"id": rem["id"], "vehicle_id": vid, "service_type": "oil_filter",
                  "text": "Olej 2", "interval_km": "15000,0", "interval_months": ""},
    )
    rem = r["vehicles"][0]["reminders"][0]
    assert rem["text"] == "Olej 2" and rem["interval_km"] == 15000
    assert rem["interval_months"] is None
    assert rem["baseline_date"] == "2026-09-08"
    r = await ws_call(
        ws, "vehicle_log/reminder/reset",
        reminder_id=rem["id"], date="2026-11-01", odometer="105000",
    )
    rem = r["vehicles"][0]["reminders"][0]
    assert rem["baseline_date"] == "2026-11-01" and rem["baseline_odometer"] == 105000
    r = await ws_call(ws, "vehicle_log/reminder/delete", reminder_id=rem["id"])
    assert r["vehicles"][0]["reminders"] == []


async def test_settings_save(hass, ws):
    r = await ws_call(
        ws, "vehicle_log/settings/save", settings={"forecast_enabled": False}
    )
    assert r["settings"]["forecast_enabled"] is False
    msg = await ws_raw(ws, "vehicle_log/settings/save", settings={"nope": True})
    assert not msg["success"]


async def test_import_reports_counts(hass, ws):
    content = base64.b64encode(make_xlsx(TWO_VEHICLES)).decode()
    r = await ws_call(ws, "vehicle_log/import_xlsx", content_b64=content)
    assert r["result"] == {
        "vehicles_added": 2, "entries_added": 3, "entries_skipped": 0,
    }
    assert {v["name"] for v in r["view"]["vehicles"]} == {"Auto A", "Auto B"}
    r = await ws_call(ws, "vehicle_log/import_xlsx", content_b64=content)
    assert r["result"] == {
        "vehicles_added": 0, "entries_added": 0, "entries_skipped": 3,
    }


async def test_invalid_import_returns_error(hass, ws):
    content = base64.b64encode(b"junk").decode()
    msg = await ws_raw(ws, "vehicle_log/import_xlsx", content_b64=content)
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"
    msg = await ws_raw(ws, "vehicle_log/import_xlsx", content_b64="!!notb64!!")
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"


async def test_subscribe_pushes_on_change(hass, ws):
    await ws.send_json({"id": 100, "type": "vehicle_log/subscribe"})
    first = await ws.receive_json()
    assert first["id"] == 100 and first["type"] == "result" and first["success"]
    ev = await ws.receive_json()
    assert ev["type"] == "event" and ev["event"]["view"]["vehicles"] == []
    await ws.send_json({
        "id": 101, "type": "vehicle_log/vehicle/save", "vehicle": {"name": "Nowe"},
    })
    msgs = [await ws.receive_json(), await ws.receive_json()]
    events = [m for m in msgs if m["id"] == 100]
    assert len(events) == 1
    assert events[0]["event"]["view"]["vehicles"][0]["name"] == "Nowe"
    # unsubscribe stops pushes
    await ws.send_json({"id": 102, "type": "unsubscribe_events", "subscription": 100})
    assert (await ws.receive_json())["success"]
    store = hass.data[DOMAIN]["store"]
    # only the integration's own listeners remain (coordinator + due check)
    assert len(store._listeners) == 2
    assert hass.data[DOMAIN]["coordinator"]._store_changed in store._listeners


async def test_unload_removes_panel(hass, setup_entry):
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert "vehicle-log" not in hass.data["frontend_panels"]
    assert DOMAIN not in hass.data


async def test_reload_keeps_data(hass, setup_entry, hass_ws_client):
    ws = await hass_ws_client(hass)
    await save_vehicle(ws, "Zostaje")
    await hass.config_entries.async_reload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert "vehicle-log" in hass.data["frontend_panels"]
    ws2 = await hass_ws_client(hass)
    view = await ws_call(ws2, "vehicle_log/get")
    assert [v["name"] for v in view["vehicles"]] == ["Zostaje"]


async def test_non_integral_odometer_is_rejected(hass, ws):
    vid = await save_vehicle(ws)
    entry = {"vehicle_id": vid, "kind": "odometer", "date": "2026-11-15"}
    for bad in ("61.250", 61.250, "1e999", "nan", "inf", "-5"):
        msg = await ws_raw(ws, "vehicle_log/entry/save", entry={**entry, "odometer": bad})
        assert not msg["success"], bad
    view = await ws_call(ws, "vehicle_log/get")
    assert view["vehicles"][0]["entries"] == []
    msg = await ws_raw(
        ws, "vehicle_log/reminder/reset", reminder_id="x", date="2026-11-15",
        odometer="61.250",
    )
    assert not msg["success"]


async def test_whole_number_with_decimal_zero_is_accepted(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={"vehicle_id": vid, "kind": "odometer", "date": "2026-11-15",
               "odometer": "61250,0"},
    )
    assert r["vehicles"][0]["entries"][0]["odometer"] == 61250


async def test_thousands_separators_of_any_kind_are_stripped(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={"vehicle_id": vid, "kind": "odometer", "date": "2026-11-15",
               "odometer": "61 200"},
    )
    assert r["vehicles"][0]["entries"][0]["odometer"] == 61200
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={"vehicle_id": vid, "kind": "service", "service_type": "wheels",
               "date": "2026-11-15", "labour": "1 250,5"},
    )
    assert any(e["labour"] == 1250.5 for e in r["vehicles"][0]["entries"])


async def test_huge_reminder_interval_is_rejected_not_persisted(hass, ws):
    vid = await save_vehicle(ws)
    msg = await ws_raw(
        ws, "vehicle_log/reminder/save",
        reminder={"vehicle_id": vid, "service_type": "oil_filter", "text": "Olej",
                  "interval_months": 100000},
    )
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"
    view = await ws_call(ws, "vehicle_log/get")
    assert view["vehicles"][0]["reminders"] == []
    msg = await ws_raw(
        ws, "vehicle_log/reminder/save",
        reminder={"vehicle_id": vid, "service_type": "oil_filter", "text": "O",
                  "interval_months": 12, "baseline_date": "nope"},
    )
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"


async def test_settings_are_range_checked(hass, ws):
    for bad in ({"odometer_reminder_days": 0}, {"odometer_reminder_days": "x"},
                {"forecast_enabled": "yes"}):
        msg = await ws_raw(ws, "vehicle_log/settings/save", settings=bad)
        assert not msg["success"] and msg["error"]["code"] == "invalid_input"


async def test_client_generated_entry_id_makes_retry_idempotent(hass, ws):
    vid = await save_vehicle(ws)
    entry = {"id": "ab12cd34ef56ab12cd34ef56ab12cd34", "vehicle_id": vid,
             "kind": "refuel", "date": "2026-11-15", "odometer": 61200,
             "litres": 40, "total": 240, "full_tank": True}
    await ws_call(ws, "vehicle_log/entry/save", entry=entry)
    r = await ws_call(ws, "vehicle_log/entry/save", entry=entry)
    entries = r["vehicles"][0]["entries"]
    assert len(entries) == 1 and entries[0]["id"] == entry["id"]


async def test_setup_survives_corrupt_storage(hass, hass_storage):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    hass_storage[DOMAIN] = {
        "version": 1, "minor_version": 1, "key": DOMAIN,
        "data": {
            "vehicles": [
                {"id": "v1", "name": "Stare", "purchase_date": None, "icon": None},
                {"id": "v2", "purchase_date": None, "icon": None},
                {"id": "v3", "name": "Zla data", "purchase_date": "zle", "icon": None},
            ],
            "entries": [
                {"id": "e1", "vehicle_id": "v1", "date": "2026-11-01", "odometer": 10,
                 "service_type": "odometer_update"},
                {"id": "e2", "vehicle_id": "v1", "kind": "odometer", "date": "0001-01-01",
                 "odometer": 999999, "service_type": "odometer_update"},
                {"id": "e3", "vehicle_id": "v1", "kind": "odometer", "date": "2026-11-01",
                 "odometer": 1000, "service_type": "odometer_update"},
                {"id": "e4", "vehicle_id": "gone", "kind": "odometer", "date": "2026-11-01",
                 "odometer": 5, "service_type": "odometer_update"},
            ],
            "reminders": [
                {"id": "r1", "vehicle_id": "v1", "service_type": "oil_filter",
                 "interval_months": 1, "interval_km": None,
                 "baseline_date": "2026-01-01", "baseline_odometer": 0},
                {"id": "r2", "vehicle_id": "v1", "service_type": "oil_filter",
                 "text": "Zle", "interval_months": 12, "interval_km": None,
                 "baseline_date": "nie-data", "baseline_odometer": None},
            ],
            "settings": {"odometer_reminder_days": "dużo"},
            "notified": [],
        },
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Vehicle Log")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    store = hass.data[DOMAIN]["store"]
    assert [v["id"] for v in store.data["vehicles"]] == ["v1", "v3"]
    assert store.data["vehicles"][1]["purchase_date"] is None
    assert {q["id"] for q in store.data["quarantine"]} >= {"v2", "e1", "e2", "e4", "r2"}
    assert [e["id"] for e in store.data["entries"]] == ["e3"]
    assert [r["id"] for r in store.data["reminders"]] == ["r1"]
    coordinator = hass.data[DOMAIN]["coordinator"]
    assert coordinator.data["vehicles"][0]["entries"][0]["id"] == "e3"
    assert store.data["settings"]["odometer_reminder_days"] == 120


def test_manifest_version_matches_const():
    import json
    from pathlib import Path

    from custom_components.vehicle_log.const import VERSION

    manifest = Path(__file__).parent.parent / "custom_components/vehicle_log/manifest.json"
    assert json.loads(manifest.read_text())["version"] == VERSION


async def test_entry_save_parses_petrol_price_comma(hass, ws):
    vid = await save_vehicle(ws)
    r = await ws_call(
        ws, "vehicle_log/entry/save",
        entry={
            "vehicle_id": vid, "kind": "refuel", "date": "2026-12-01",
            "odometer": "1000", "litres": "40", "total": "120",
            "fuel_type": "LPG", "full_tank": True, "petrol_price": "6,49",
        },
    )
    assert r["vehicles"][0]["entries"][0]["petrol_price"] == 6.49


async def test_vehicle_save_parses_consumption_comma(hass, ws):
    view = await ws_call(
        ws, "vehicle_log/vehicle/save",
        vehicle={"name": "Car", "petrol_l_per_100km": "8,5"},
    )
    assert view["vehicles"][0]["petrol_l_per_100km"] == 8.5
    view = await ws_call(
        ws, "vehicle_log/vehicle/save",
        vehicle={"id": view["vehicles"][0]["id"], "name": "Car", "petrol_l_per_100km": ""},
    )
    assert view["vehicles"][0]["petrol_l_per_100km"] is None


# --- AI refuel options -------------------------------------------------------

import stat as _stat  # noqa: E402

from homeassistant.data_entry_flow import FlowResultType  # noqa: E402


def _exe(tmp_path):
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | _stat.S_IXUSR)
    return str(path)


async def _set_options(hass, entry, **values):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"claude_path": "", "claude_token": "", "claude_model": "sonnet", **values},
    )
    await hass.async_block_till_done()
    return result


async def test_options_flow_saves(hass, setup_entry, tmp_path):
    path = _exe(tmp_path)
    result = await _set_options(hass, setup_entry, claude_path=path, claude_token="tok")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup_entry.options == {
        "claude_path": path, "claude_token": "tok", "claude_model": "sonnet"
    }


async def test_options_flow_rejects_missing_path(hass, setup_entry, tmp_path):
    result = await _set_options(hass, setup_entry, claude_path=str(tmp_path / "nope"))
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"claude_path": "not_executable"}


async def test_options_flow_rejects_non_executable(hass, setup_entry, tmp_path):
    path = tmp_path / "claude"
    path.write_text("x")
    path.chmod(0o644)
    result = await _set_options(hass, setup_entry, claude_path=str(path))
    assert result["errors"] == {"claude_path": "not_executable"}


async def test_view_ai_available_false_by_default(hass, ws):
    view = await ws_call(ws, "vehicle_log/get")
    assert view["ai_available"] is False


async def test_view_ai_available_true_with_valid_path(hass, setup_entry, tmp_path, hass_ws_client):
    await _set_options(hass, setup_entry, claude_path=_exe(tmp_path))
    client = await hass_ws_client(hass)
    view = await ws_call(client, "vehicle_log/get")
    assert view["ai_available"] is True
    view_json = json.dumps(view)
    assert "claude_path" not in view_json and "claude_token" not in view_json


# --- recognize_refuel --------------------------------------------------------

from unittest.mock import patch  # noqa: E402

from custom_components.vehicle_log.ai_refuel import AiError  # noqa: E402
from custom_components.vehicle_log.const import FUEL_TYPES  # noqa: E402

_IMG = base64.b64encode(b"\xff\xd8jpeg-bytes").decode()
_SUGGESTION = {"odometer": 206290, "date": None, "time": None, "refuels": [], "notes": ""}


def _configure_ai(hass):
    hass.data[DOMAIN]["ai_options"] = {"claude_path": "/x/claude", "claude_token": "", "claude_model": "sonnet"}


async def _recognize(ws, vehicle_id, images=None):
    images = images if images is not None else [{"data": _IMG, "taken_at": None}]
    return await ws_raw(ws, "vehicle_log/recognize_refuel", vehicle_id=vehicle_id, images=images)


async def test_recognize_not_configured(hass, ws):
    vid = await save_vehicle(ws)
    msg = await _recognize(ws, vid)
    assert msg["error"]["code"] == "ai_not_configured"


@pytest.mark.parametrize(
    "images",
    [
        [],
        [{"data": _IMG, "taken_at": None}] * 6,
        [{"data": "not base64!!", "taken_at": None}],
        [{"data": base64.b64encode(b"x" * 1_000_001).decode(), "taken_at": None}],
        [{"data": base64.b64encode(b"x" * 900_000).decode(), "taken_at": None}] * 3,
    ],
    ids=["none", "six", "bad_b64", "too_big", "total_too_big"],
)
async def test_recognize_invalid_images(hass, ws, images):
    _configure_ai(hass)
    vid = await save_vehicle(ws)
    with patch("custom_components.vehicle_log.ai_refuel.recognize") as rec:
        msg = await _recognize(ws, vid, images)
    assert msg["error"]["code"] == "invalid_input"
    rec.assert_not_called()


async def test_recognize_unknown_vehicle(hass, ws):
    _configure_ai(hass)
    msg = await _recognize(ws, "nope")
    assert msg["error"]["code"] == "invalid_input"


async def test_recognize_error_code_passed_through(hass, ws):
    _configure_ai(hass)
    vid = await save_vehicle(ws)
    with patch("custom_components.vehicle_log.ai_refuel.recognize", side_effect=AiError("ai_timeout")):
        msg = await _recognize(ws, vid)
    assert msg["error"]["code"] == "ai_timeout"


@pytest.mark.parametrize("code", ["ai_busy", "ai_not_configured", "ai_timeout"])
async def test_recognize_failure_stores_no_photos(hass, ws, code):
    import os

    from custom_components.vehicle_log import photos

    _configure_ai(hass)
    vid = await save_vehicle(ws)
    with patch("custom_components.vehicle_log.ai_refuel.recognize", side_effect=AiError(code)):
        msg = await _recognize(ws, vid)
    assert msg["error"]["code"] == code
    directory = photos.photo_dir(hass)
    assert not os.path.isdir(directory) or os.listdir(directory) == []


async def test_recognize_success_stores_photos(hass, ws):
    import os

    from custom_components.vehicle_log import photos

    _configure_ai(hass)
    vid = await save_vehicle(ws)
    with patch("custom_components.vehicle_log.ai_refuel.recognize", return_value=dict(_SUGGESTION)):
        msg = await _recognize(ws, vid)
    assert msg["success"], msg
    assert len(msg["result"]["photos"]) == 1
    assert os.listdir(photos.photo_dir(hass)) == msg["result"]["photos"]


async def test_recognize_success_context_and_taken_at(hass, ws, freezer):
    freezer.move_to("2026-12-16T12:00:00+01:00")
    _configure_ai(hass)
    await hass.config.async_set_time_zone("Europe/Warsaw")
    view = await ws_call(ws, "vehicle_log/vehicle/save", vehicle={"name": "LPG car", "fuel_types": ["LPG", "Pb95"]})
    vid = next(v["id"] for v in view["vehicles"] if v["name"] == "LPG car")
    await ws_call(ws, "vehicle_log/entry/save", entry={
        "vehicle_id": vid, "kind": "odometer", "date": "2026-12-01", "odometer": 206000})
    images = [
        {"data": _IMG, "taken_at": "2026-12-10T09:20:00Z"},
        {"data": _IMG, "taken_at": "2026-12-10T09:15:30Z"},
        {"data": _IMG, "taken_at": "garbage"},
    ]
    with patch("custom_components.vehicle_log.ai_refuel.recognize", return_value=dict(_SUGGESTION)) as rec:
        msg = await _recognize(ws, vid, images)
    assert msg["success"], msg
    _hass, _opts, imgs, vehicle, last, choices = rec.call_args.args
    assert imgs == [b"\xff\xd8jpeg-bytes"] * 3
    assert vehicle["id"] == vid
    assert last == 206000
    assert choices == ["LPG", "Pb95"]
    assert msg["result"]["date"] == "2026-12-10"
    assert msg["result"]["time"] == "10:15"
    assert msg["result"]["odometer"] == 206290


async def test_recognize_vehicle_without_fuels_gets_all(hass, ws, freezer):
    freezer.move_to("2026-12-16T12:00:00+01:00")
    _configure_ai(hass)
    vid = await save_vehicle(ws)
    suggestion = dict(_SUGGESTION, date="2026-12-09", time="18:00")
    with patch("custom_components.vehicle_log.ai_refuel.recognize", return_value=suggestion) as rec:
        msg = await _recognize(ws, vid, [{"data": _IMG, "taken_at": "2026-12-10T09:15:30Z"}])
    assert rec.call_args.args[4] is None
    assert rec.call_args.args[5] == list(FUEL_TYPES)
    assert msg["result"]["date"] == "2026-12-09" and msg["result"]["time"] == "18:00"


@pytest.mark.parametrize(
    ("model_date", "taken_at", "date", "time", "reset"),
    [
        # photo date within 2 weeks is used (local time of the earliest photo)
        (None, "2026-12-03T08:00:00Z", "2026-12-03", "09:00", None),
        # EXIF time comes without a zone: local time
        (None, "2026-12-15T17:45:00", "2026-12-15", "17:45", None),
        # older than 2 weeks: not reliable, today instead
        (None, "2026-11-30T08:00:00Z", "2026-12-16", "12:00", "2026-11-30"),
        # in the future by more than 2 weeks: today too
        (None, "2027-01-05T08:00:00Z", "2026-12-16", "12:00", "2027-01-05"),
        # a date the model read is checked the same way
        ("2026-10-01", None, "2026-12-16", "12:00", "2026-10-01"),
        ("2026-12-14", None, "2026-12-14", "18:00", None),
    ],
)
async def test_recognize_date_older_than_two_weeks_becomes_today(
    hass, ws, freezer, model_date, taken_at, date, time, reset
):
    await hass.config.async_set_time_zone("Europe/Warsaw")
    freezer.move_to("2026-12-16T12:00:00+01:00")
    _configure_ai(hass)
    vid = await save_vehicle(ws)
    suggestion = dict(_SUGGESTION, date=model_date, time="18:00" if model_date else None)
    with patch("custom_components.vehicle_log.ai_refuel.recognize", return_value=suggestion):
        msg = await _recognize(ws, vid, [{"data": _IMG, "taken_at": taken_at}])
    assert msg["success"], msg
    assert msg["result"]["date"] == date
    assert msg["result"]["time"] == time
    assert msg["result"].get("date_reset") == reset


async def test_entry_save_many_ws(hass, ws):
    vid = await save_vehicle(ws)
    entries = [
        {"id": "a" * 32, "vehicle_id": vid, "kind": "refuel", "date": "2026-12-12",
         "odometer": "206290", "fuel_type": "LPG", "litres": "28,29", "total": "110,05",
         "petrol_price": "5,82", "full_tank": True},
        {"id": "b" * 32, "vehicle_id": vid, "kind": "refuel", "date": "2026-12-12",
         "odometer": "206290", "fuel_type": "Pb95", "litres": "7,1", "total": "41,32",
         "full_tank": True},
    ]
    await ws_call(ws, "vehicle_log/entry/save_many", entries=entries)
    r = await ws_call(ws, "vehicle_log/entry/save_many", entries=entries)  # retry
    saved = r["vehicles"][0]["entries"]
    assert len(saved) == 2
    lpg = next(e for e in saved if e["fuel_type"] == "LPG")
    assert lpg["petrol_price"] == 5.82 and lpg["litres"] == 28.29


async def test_entry_save_many_ws_invalid_saves_nothing(hass, ws):
    vid = await save_vehicle(ws)
    good = {"vehicle_id": vid, "kind": "refuel", "date": "2026-12-12", "litres": 1, "total": 5}
    msg = await ws_raw(ws, "vehicle_log/entry/save_many",
                       entries=[good, {**good, "date": "nope"}])
    assert not msg["success"] and msg["error"]["code"] == "invalid_input"
    view = await ws_call(ws, "vehicle_log/get")
    assert view["vehicles"][0]["entries"] == []


async def test_recognize_keeps_model_time_without_date(hass, ws):
    _configure_ai(hass)
    await hass.config.async_set_time_zone("Europe/Warsaw")
    vid = await save_vehicle(ws)
    suggestion = dict(_SUGGESTION, date=None, time="18:42")
    with patch("custom_components.vehicle_log.ai_refuel.recognize", return_value=suggestion):
        msg = await _recognize(ws, vid, [{"data": _IMG, "taken_at": "2026-12-10T09:15:30Z"}])
    assert msg["result"]["date"] == "2026-12-10"
    assert msg["result"]["time"] == "18:42"
