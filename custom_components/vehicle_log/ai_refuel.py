"""Refuel recognition from pump photos with the Claude Code CLI.

The integration runs the `claude` binary as a subprocess with the photos in a
temporary directory. The model only suggests values: nothing here writes to
the store. Every value is validated and dropped (set to None) when it does not
make sense, so the form never gets something the user would not catch.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .store import (
    LPG,
    _check_amount,
    _check_date,
    _check_odometer,
    _check_petrol_price,
    _check_time,
)

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 2_500_000
MAX_REFUELS = 2
TIMEOUT_S = 120
ODOMETER_JUMP_MAX = 5000
PRICE_TOLERANCE = 0.02

_REFUEL_KEYS = ("fuel_type", "litres", "price_per_litre", "total", "petrol_price")

_PROMPT = """\
You read photos taken at a fuel station and fill in a refuel log entry.
Read these image files in the current directory with the Read tool: {files}.
They can show, in any order: the car's instrument cluster (odometer), the fuel
dispenser display after filling, and the station's price board.

Vehicle: {name}. Fuels this vehicle uses: {fuels}.
Last known odometer reading: {last}. A new reading is normally a little higher.
Today is {today}.

Rules:
- Odometer: the total distance in km (a 6-digit number next to "km"). Never use
  the TRIP A / TRIP B counter.
- A dispenser display shows the amount in zl, the volume in L and the unit price
  in zl/L. Use only dispensers photographed close up; a dispenser visible in the
  background of another photo belongs to someone else, ignore it.
- Several dispensers photographed close up mean several refuels at the same stop
  (for example LPG and Pb95). Give one refuel per dispenser, at most {max_refuels}.
- Identify each dispenser's fuel by matching its unit price to the price board
  (LPG is much cheaper than petrol), or by labels on the dispenser.
  Use these fuel names: Pb95, Pb98, ON (diesel), LPG.
- For an LPG refuel, petrol_price is the Pb95 unit price from the price board or
  from a Pb95 dispenser, if visible; otherwise null.
- Displays may use "." or "," as the decimal separator. Answer with "." numbers.
- date (YYYY-MM-DD) and time (HH:MM) only if a photo shows them, else null.
- If you are not sure about a value, use null. Do not guess.

Answer with exactly one JSON object and nothing else:
{{"odometer": int|null, "date": str|null, "time": str|null,
  "refuels": [{{"fuel_type": str|null, "litres": number|null,
               "price_per_litre": number|null, "total": number|null,
               "petrol_price": number|null}}],
  "notes": "short remarks in Polish about anything unclear, or empty"}}
"""


class AiError(Exception):
    """A recognition failure with a code the panel can translate."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def build_prompt(files: list[str], vehicle: dict, last_odometer: int | None, today: str) -> str:
    fuels = ", ".join(vehicle.get("fuel_types") or []) or "unknown"
    return _PROMPT.format(
        files=", ".join(files),
        name=vehicle.get("name") or "?",
        fuels=fuels,
        last=last_odometer if last_odometer is not None else "unknown",
        today=today,
        max_refuels=MAX_REFUELS,
    )


def _extract_json(text: str) -> dict:
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise AiError("ai_failed", "no JSON object in the answer") from None
        try:
            obj = json.loads(text[start : end + 1])
        except ValueError as err:
            raise AiError("ai_failed", "the answer is not valid JSON") from err
    if not isinstance(obj, dict):
        raise AiError("ai_failed", "the answer is not a JSON object")
    return obj


def _num(value: Any) -> Any:
    """Accept '28,29' style strings; anything else goes to the validators as is."""
    if isinstance(value, str):
        text = value.strip().replace(" ", "").replace(",", ".")
        try:
            return float(text)
        except ValueError:
            return value
    return value


def _safe(check, value: Any) -> Any:
    try:
        return check(value)
    except (ValueError, TypeError, ArithmeticError):
        return None


def _positive(label: str, value: Any) -> float | None:
    value = _check_amount(label, _num(value))
    if value is not None and value <= 0:
        raise ValueError(f"{label} must be positive")
    return None if value is None else float(value)


def _time(value: Any) -> str | None:
    value = _check_time(value)
    if value is not None:
        hour, minute = int(value[0:2]), int(value[3:5])
        if hour > 23 or minute > 59:
            raise ValueError("time out of range")
    return value


def _refuel(raw: Any, fuel_choices: list[str], notes: list[str]) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    fuel = raw.get("fuel_type")
    item = {
        "fuel_type": fuel if isinstance(fuel, str) and fuel in fuel_choices else None,
        "litres": _safe(lambda v: _positive("litres", v), raw.get("litres")),
        "price_per_litre": _safe(lambda v: _positive("price_per_litre", v), raw.get("price_per_litre")),
        "total": _safe(lambda v: _positive("total", v), raw.get("total")),
        "petrol_price": _safe(lambda v: _check_petrol_price(_num(v)), raw.get("petrol_price")),
    }
    if item["fuel_type"] != LPG:
        item["petrol_price"] = None
    litres, price, total = item["litres"], item["price_per_litre"], item["total"]
    if None not in (litres, price, total) and abs(litres * price - total) / total > PRICE_TOLERANCE:
        item["price_per_litre"] = None
        notes.append("Cena za litr nie zgadzała się z litrami i kwotą — wylicz ją z formularza.")
    return item


def parse_result(text: str, *, fuel_choices: list[str], last_odometer: int | None) -> dict:
    """Turn the model's answer into validated suggestions; unsure values become None."""
    obj = _extract_json(text)
    notes: list[str] = []
    model_notes = obj.get("notes")
    if isinstance(model_notes, str) and model_notes.strip():
        notes.append(model_notes.strip()[:500])

    odometer = _safe(lambda v: _check_odometer("odometer", _num(v)), obj.get("odometer"))
    if isinstance(odometer, float):
        odometer = int(odometer) if odometer.is_integer() else None
    if odometer is not None and last_odometer is not None and not (
        last_odometer <= odometer <= last_odometer + ODOMETER_JUMP_MAX
    ):
        notes.append(
            f"Odczytany licznik {odometer} km nie pasuje do ostatniego stanu "
            f"{last_odometer} km — wpisz go ręcznie."
        )
        odometer = None

    raw_refuels = obj.get("refuels")
    raw_refuels = raw_refuels if isinstance(raw_refuels, list) else []
    refuels = [_refuel(r, fuel_choices, notes) for r in raw_refuels[:MAX_REFUELS]]
    refuels.sort(key=lambda r: r["fuel_type"] != LPG)

    return {
        "odometer": odometer,
        "date": _safe(lambda v: _check_date("date", v), obj.get("date")),
        "time": _safe(_time, obj.get("time")),
        "refuels": refuels,
        "notes": " ".join(notes),
    }
