"""Refuel recognition from pump photos with the Claude Code CLI.

The integration runs the `claude` binary as a subprocess with the photos in a
temporary directory. The model only suggests values: nothing here writes to
the store. Every value is validated and dropped (set to None) when it does not
make sense, so the form never gets something the user would not catch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from typing import Any

from homeassistant.util import dt as dt_util

from .const import DOMAIN, MAX_PHOTOS
from .store import (
    LPG,
    _check_amount,
    _check_date,
    _check_odometer,
    _check_petrol_price,
    _check_time,
)

MAX_IMAGES = MAX_PHOTOS
MAX_IMAGE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 2_500_000
MAX_REFUELS = 2
TIMEOUT_S = 120
ODOMETER_JUMP_MAX = 5000
PRICE_TOLERANCE = 0.02
# The CLI counts every Read as a turn: 5 photos + the answer, with room to spare.
MAX_TURNS = 10

_LOGGER = logging.getLogger(__name__)

# One recognition at a time: a second tap gets "ai_busy" instead of a queue.
_LOCK = asyncio.Lock()

_AUTH_RE = re.compile(
    r"/login|not logged in|unauthori[sz]ed|invalid.{0,20}(token|api key)|\b401\b|oauth",
    re.IGNORECASE,
)
_SECRET_RE = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")
# Environment passed through to the CLI; everything else is dropped.
_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "TMPDIR")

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


# --- subprocess runner -------------------------------------------------------


def executable(path: str) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def ai_options(hass) -> dict | None:
    """The CLI options when AI refuels are usable, else None.

    The binary check runs at entry setup (in the executor) and is cached in
    hass.data; an options change reloads the entry, so the cache stays fresh.
    """
    data = hass.data.get(DOMAIN) or {}
    return data.get("ai_options")


def _sanitize(text: str, token: str) -> str:
    if token:
        text = text.replace(token, "***")
    text = _SECRET_RE.sub("***", text)
    text = " ".join(text.split())
    return text[:200]


def _write_images(images: list[bytes]) -> tuple[str, list[str]]:
    tmp = tempfile.mkdtemp(prefix="vehicle_log_ai_")
    names = []
    for i, data in enumerate(images, start=1):
        name = f"{i}.jpg"
        with open(os.path.join(tmp, name), "wb") as fh:
            fh.write(data)
        names.append(name)
    return tmp, names


def _home(hass, token: str, tmp: str) -> str:
    """HOME for the CLI: /config/claude/home if present, the real HOME when the
    CLI uses its own login (no token), else the throwaway temp dir."""
    home = hass.config.path("claude", "home")
    if os.path.isdir(home):
        return home
    if not token and os.environ.get("HOME"):
        return os.environ["HOME"]
    return tmp


def _envelope_result(stdout: bytes) -> tuple[bool, str]:
    """Return (is_error, result text) from the `--output-format json` envelope."""
    try:
        env = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        raise AiError("ai_failed", "unexpected output from claude") from None
    if not isinstance(env, dict):
        raise AiError("ai_failed", "unexpected output from claude")
    result = env.get("result")
    return bool(env.get("is_error")), result if isinstance(result, str) else ""


async def recognize(
    hass,
    options: dict,
    images: list[bytes],
    vehicle: dict,
    last_odometer: int | None,
    fuel_choices: list[str],
) -> dict:
    """Run Claude Code on the photos and return validated suggestions."""
    path = (options.get("claude_path") or "").strip()
    token = (options.get("claude_token") or "").strip()
    model = (options.get("claude_model") or "").strip() or "sonnet"
    if not await hass.async_add_executor_job(executable, path):
        raise AiError("ai_not_configured")
    if _LOCK.locked():
        raise AiError("ai_busy")

    async with _LOCK:
        tmp, names = await hass.async_add_executor_job(_write_images, images)
        try:
            today = dt_util.now().date().isoformat()
            prompt = build_prompt(names, vehicle, last_odometer, today)
            env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
            env["HOME"] = _home(hass, token, tmp)
            env["DISABLE_AUTOUPDATER"] = "1"
            if token:
                env["CLAUDE_CODE_OAUTH_TOKEN"] = token
            try:
                proc = await asyncio.create_subprocess_exec(
                    path, "-p", prompt,
                    "--output-format", "json",
                    "--model", model,
                    # Read is the only tool and may open only the photos' temp dir;
                    # "//" marks an absolute path in a permission rule. dontAsk
                    # denies anything not pre-approved, and no MCP server loads.
                    "--tools", "Read",
                    "--allowedTools", f"Read(/{os.path.realpath(tmp)}/**)",
                    "--permission-mode", "dontAsk",
                    "--strict-mcp-config",
                    "--max-turns", str(MAX_TURNS),
                    cwd=tmp, env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as err:
                # the binary vanished or cannot be run since the check above
                _LOGGER.warning("Could not start Claude Code: %s", err)
                raise AiError("ai_not_configured") from None
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                _LOGGER.warning("Claude Code did not answer in %s s", TIMEOUT_S)
                raise AiError("ai_timeout") from None
            except asyncio.CancelledError:
                # the panel went away (websocket closed): do not leave the CLI running
                proc.kill()
                raise
        finally:
            await hass.async_add_executor_job(shutil.rmtree, tmp, True)

    err_text = stderr.decode("utf-8", "replace")
    try:
        is_error, result = _envelope_result(stdout)
    except AiError:
        if proc.returncode:
            code = "ai_auth" if _AUTH_RE.search(err_text) else "ai_failed"
            _LOGGER.warning("Claude Code failed (%s, exit %s)", code, proc.returncode)
            raise AiError(code, _sanitize(err_text, token)) from None
        raise
    if is_error or proc.returncode:
        reason = result or err_text
        code = "ai_auth" if _AUTH_RE.search(reason) else "ai_failed"
        _LOGGER.warning("Claude Code failed (%s, exit %s)", code, proc.returncode)
        raise AiError(code, _sanitize(reason, token))
    return parse_result(result, fuel_choices=fuel_choices, last_odometer=last_odometer)

