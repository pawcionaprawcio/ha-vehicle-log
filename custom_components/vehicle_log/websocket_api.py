"""Websocket API used by the Vehicle Log panel."""

from __future__ import annotations

import base64
import binascii
import logging
import math
import re
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from . import ai_refuel, photos
from .ai_refuel import AiError, ai_options
from .calc import build_view, last_reading
from .const import DATE_TRUST_DAYS, DOMAIN, FUEL_TYPES
from .store import VehicleLogStore
from .xlsx_import import parse_car_notes_xlsx

NUMERIC_FIELDS = (
    "odometer", "parts", "labour", "tax_pct", "discount_pct", "discount_amount",
    "total", "litres", "price_per_litre", "interval_km", "interval_months",
    "baseline_odometer", "petrol_price",
)
INT_FIELDS = ("odometer", "interval_km", "interval_months", "baseline_odometer")

_LOGGER = logging.getLogger(__name__)


def num(value: Any) -> float | None:
    """Parse a finite number; accept ',' or '.' decimals; ''/None -> None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise vol.Invalid("not a number")
    try:
        if isinstance(value, (int, float)):
            result = float(value)
        elif isinstance(value, str):
            # \s also covers NBSP and thin spaces used as thousands separators.
            text = re.sub(r"\s", "", value).replace(",", ".")
            if not text:
                return None
            result = float(text)
        else:
            raise vol.Invalid("not a number")
    except (ValueError, OverflowError) as err:
        raise vol.Invalid(f"not a number: {value!r}") from err
    if not math.isfinite(result):
        raise vol.Invalid(f"not a finite number: {value!r}")
    return result


def _whole(key: str, value: float) -> int:
    if not value.is_integer():
        raise vol.Invalid(f"{key} must be a whole number")
    return int(value)


def _numbers(payload: dict) -> dict:
    out = dict(payload)
    for key in NUMERIC_FIELDS:
        if key in out:
            value = num(out[key])
            if value is not None and key in INT_FIELDS:
                value = _whole(key, value)
            out[key] = value
    return out


def _entry(value: Any) -> dict:
    if not isinstance(value, dict):
        raise vol.Invalid("expected an object")
    return _numbers(value)


def _reminder(value: Any) -> dict:
    return _entry(value)


def _store(hass: HomeAssistant) -> VehicleLogStore:
    return hass.data[DOMAIN]["store"]


def _view(hass: HomeAssistant) -> dict:
    view = build_view(_store(hass).data, dt_util.now().date())
    view["ai_available"] = ai_options(hass) is not None
    return view


def _mutation(
    command: str,
    schema: dict,
    action: Callable[[VehicleLogStore, dict], Awaitable[None]],
):
    """Build a command that runs `action` and replies with the new view."""

    @websocket_api.websocket_command({vol.Required("type"): command, **schema})
    @websocket_api.async_response
    async def handler(hass: HomeAssistant, connection, msg: dict) -> None:
        try:
            await action(_store(hass), msg)
        except (ValueError, ArithmeticError) as err:
            connection.send_error(msg["id"], "invalid_input", str(err))
            return
        connection.send_result(msg["id"], _view(hass))

    return handler


def _vehicle(value: Any) -> dict:
    if not isinstance(value, dict):
        raise vol.Invalid("expected an object")
    out = dict(value)
    if "petrol_l_per_100km" in out:
        out["petrol_l_per_100km"] = num(out["petrol_l_per_100km"])
    return out


async def _vehicle_save(store, msg):
    await store.async_save_vehicle(msg["vehicle"])


async def _vehicle_delete(store, msg):
    await store.async_delete_vehicle(msg["vehicle_id"])


async def _entry_save(store, msg):
    await store.async_save_entry(msg["entry"])


async def _entry_save_many(store, msg):
    await store.async_save_entries(msg["entries"])


async def _entry_delete(store, msg):
    await store.async_delete_entry(msg["entry_id"])


async def _reminder_save(store, msg):
    await store.async_save_reminder(msg["reminder"])


async def _reminder_delete(store, msg):
    await store.async_delete_reminder(msg["reminder_id"])


async def _reminder_reset(store, msg):
    await store.async_reset_reminder(
        msg["reminder_id"], msg["date"], msg.get("odometer")
    )


async def _settings_save(store, msg):
    await store.async_save_settings(msg["settings"])


def _int_or_none(value: Any) -> int | None:
    parsed = num(value)
    return None if parsed is None else _whole("odometer", parsed)


@websocket_api.websocket_command({vol.Required("type"): "vehicle_log/get"})
@websocket_api.async_response
async def ws_get(hass: HomeAssistant, connection, msg: dict) -> None:
    connection.send_result(msg["id"], _view(hass))


@websocket_api.websocket_command({vol.Required("type"): "vehicle_log/subscribe"})
@websocket_api.async_response
async def ws_subscribe(hass: HomeAssistant, connection, msg: dict) -> None:
    msg_id = msg["id"]

    @callback
    def push() -> None:
        connection.send_message(
            websocket_api.event_message(msg_id, {"view": _view(hass)})
        )

    connection.subscriptions[msg_id] = _store(hass).add_listener(push)
    connection.send_result(msg_id)
    push()


@websocket_api.websocket_command(
    {vol.Required("type"): "vehicle_log/import_xlsx", vol.Required("content_b64"): str}
)
@websocket_api.async_response
async def ws_import(hass: HomeAssistant, connection, msg: dict) -> None:
    try:
        content = base64.b64decode(msg["content_b64"], validate=True)
    except (binascii.Error, ValueError) as err:
        connection.send_error(msg["id"], "invalid_input", f"invalid base64: {err}")
        return
    try:
        parsed = await hass.async_add_executor_job(parse_car_notes_xlsx, content)
        result = await _store(hass).async_import(parsed)
    except ValueError as err:  # includes XlsxFormatError
        connection.send_error(msg["id"], "invalid_input", str(err))
        return
    connection.send_result(msg["id"], {"result": result, "view": _view(hass)})


def _decode_images(images: Any) -> list[bytes]:
    if not isinstance(images, list) or not 1 <= len(images) <= ai_refuel.MAX_IMAGES:
        raise ValueError(f"attach 1 to {ai_refuel.MAX_IMAGES} photos")
    out = []
    for image in images:
        try:
            data = base64.b64decode(image["data"], validate=True)
        except (binascii.Error, ValueError, TypeError, KeyError):
            raise ValueError("a photo is not valid base64") from None
        if not data or len(data) > ai_refuel.MAX_IMAGE_BYTES:
            raise ValueError("a photo is too large (max 1 MB)")
        out.append(data)
    if sum(len(d) for d in out) > ai_refuel.MAX_TOTAL_BYTES:
        raise ValueError("the photos are too large together (max 2.5 MB)")
    return out


def _earliest_taken_at(images: list) -> Any:
    times = []
    for image in images:
        raw = image.get("taken_at") if isinstance(image, dict) else None
        parsed = dt_util.parse_datetime(raw) if isinstance(raw, str) else None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
            times.append(dt_util.as_local(parsed))
    return min(times) if times else None


def _apply_date(result: dict, taken_at: Any) -> None:
    """Fill the refuel date: the model's, else the earliest photo's, else now.

    A date more than DATE_TRUST_DAYS away from today cannot be relied on (a wrong
    camera clock, an old screenshot, a misread): today is used instead and
    `date_reset` carries the dropped date so the form can say so.
    """
    now = dt_util.now()
    if result.get("date") is None:
        when = taken_at or now
        result["date"] = when.date().isoformat()
        if result.get("time") is None:
            result["time"] = when.strftime("%H:%M")
    try:
        day = date.fromisoformat(result["date"])
    except (TypeError, ValueError):
        day = None
    if day is None or abs((day - now.date()).days) > DATE_TRUST_DAYS:
        result["date_reset"] = result["date"]
        result["date"] = now.date().isoformat()
        result["time"] = now.strftime("%H:%M")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "vehicle_log/recognize_refuel",
        vol.Required("vehicle_id"): str,
        vol.Required("images"): list,
    }
)
@websocket_api.async_response
async def ws_recognize_refuel(hass: HomeAssistant, connection, msg: dict) -> None:
    """Suggest refuel values from pump photos. Never writes to the store."""
    options = ai_options(hass)
    if options is None:
        connection.send_error(msg["id"], "ai_not_configured", "AI refuel is not configured")
        return
    data = _store(hass).data
    vehicle = next((v for v in data["vehicles"] if v["id"] == msg["vehicle_id"]), None)
    try:
        if vehicle is None:
            raise ValueError("unknown vehicle_id")
        images = _decode_images(msg["images"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return
    entries = [e for e in data["entries"] if e.get("vehicle_id") == vehicle["id"]]
    last = last_reading(entries)
    choices = list(vehicle.get("fuel_types") or FUEL_TYPES)
    try:
        result = await ai_refuel.recognize(
            hass, options, images, vehicle, last[1] if last else None, choices
        )
    except AiError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    # Stored only after a successful recognition and kept until the user
    # confirms the entry; a form that is never saved leaves orphans that the
    # daily sweep removes after 24 h.
    try:
        photo_ids = await hass.async_add_executor_job(
            photos.write_photos, photos.photo_dir(hass), images
        )
    except OSError as err:
        _LOGGER.warning("Could not store the refuel photos: %s", err)
        photo_ids = []
    _apply_date(result, _earliest_taken_at(msg["images"]))
    result["photos"] = photo_ids
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {vol.Required("type"): "vehicle_log/photo/get", vol.Required("photo_id"): str}
)
@websocket_api.async_response
async def ws_photo_get(hass: HomeAssistant, connection, msg: dict) -> None:
    """One stored refuel photo as base64."""
    if not photos.is_photo_id(msg["photo_id"]):
        connection.send_error(msg["id"], "invalid_input", "invalid photo id")
        return
    found = await hass.async_add_executor_job(
        photos.read_photo, photos.photo_dir(hass), msg["photo_id"]
    )
    if found is None:
        connection.send_error(msg["id"], "not_found", "photo not found")
        return
    content_type, data = found
    connection.send_result(
        msg["id"], {"content_type": content_type, "data": base64.b64encode(data).decode()}
    )


def async_register_websocket_api(hass: HomeAssistant) -> None:
    commands = [
        ws_get,
        ws_subscribe,
        ws_import,
        ws_recognize_refuel,
        ws_photo_get,
        _mutation("vehicle_log/vehicle/save", {vol.Required("vehicle"): _vehicle}, _vehicle_save),
        _mutation("vehicle_log/vehicle/delete", {vol.Required("vehicle_id"): str}, _vehicle_delete),
        _mutation("vehicle_log/entry/save", {vol.Required("entry"): _entry}, _entry_save),
        _mutation(
            "vehicle_log/entry/save_many", {vol.Required("entries"): [_entry]}, _entry_save_many
        ),
        _mutation("vehicle_log/entry/delete", {vol.Required("entry_id"): str}, _entry_delete),
        _mutation("vehicle_log/reminder/save", {vol.Required("reminder"): _reminder}, _reminder_save),
        _mutation("vehicle_log/reminder/delete", {vol.Required("reminder_id"): str}, _reminder_delete),
        _mutation(
            "vehicle_log/reminder/reset",
            {
                vol.Required("reminder_id"): str,
                vol.Required("date"): str,
                vol.Optional("odometer"): vol.Any(None, _int_or_none),
            },
            _reminder_reset,
        ),
        _mutation("vehicle_log/settings/save", {vol.Required("settings"): dict}, _settings_save),
    ]
    for command in commands:
        websocket_api.async_register_command(hass, command)
