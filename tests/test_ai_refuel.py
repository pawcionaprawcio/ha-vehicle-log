"""Tests for the AI refuel recognition (parser, prompt and subprocess runner)."""
import json

import pytest

from custom_components.vehicle_log import ai_refuel
from custom_components.vehicle_log.ai_refuel import AiError, build_prompt, parse_result
from custom_components.vehicle_log.const import FUEL_TYPES

LPG_PB = ["LPG", "Pb95"]

TWO = {
    "odometer": 206290,
    "date": None,
    "time": None,
    "refuels": [
        {"fuel_type": "Pb95", "litres": 7.10, "price_per_litre": 5.82, "total": 41.32, "petrol_price": None},
        {"fuel_type": "LPG", "litres": 28.29, "price_per_litre": 3.89, "total": 110.05, "petrol_price": 5.82},
    ],
    "notes": "",
}


def _parse(obj, choices=LPG_PB, last=206000):
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return parse_result(text, fuel_choices=choices, last_odometer=last)


def test_parse_two_refuels():
    r = _parse(TWO)
    assert r["odometer"] == 206290
    lpg, pb = r["refuels"]
    assert lpg == {"fuel_type": "LPG", "litres": 28.29, "price_per_litre": 3.89,
                   "total": 110.05, "petrol_price": 5.82}
    assert pb["fuel_type"] == "Pb95" and pb["total"] == 41.32
    assert pb["petrol_price"] is None


def test_parse_fenced_and_prose():
    text = "Here you go:\n```json\n" + json.dumps(TWO) + "\n```\nDone."
    assert _parse(text)["odometer"] == 206290


def test_parse_garbage_raises():
    with pytest.raises(AiError) as err:
        _parse("no idea")
    assert err.value.code == "ai_failed"


def test_odometer_below_last_nulled():
    r = _parse(TWO, last=206300)
    assert r["odometer"] is None
    assert r["notes"]


def test_odometer_jump_nulled():
    r = _parse(TWO, last=200000)
    assert r["odometer"] is None
    assert r["notes"]


def test_odometer_without_history_kept():
    assert _parse(TWO, last=None)["odometer"] == 206290


def test_price_mismatch_drops_price():
    obj = {**TWO, "refuels": [{"fuel_type": "LPG", "litres": 28.29, "price_per_litre": 4.50,
                               "total": 110.05, "petrol_price": None}]}
    r = _parse(obj)
    (lpg,) = r["refuels"]
    assert lpg["price_per_litre"] is None
    assert lpg["litres"] == 28.29 and lpg["total"] == 110.05
    assert r["notes"]


def test_fuel_not_allowed_nulled():
    obj = {**TWO, "refuels": [{"fuel_type": "ON", "litres": 40, "price_per_litre": 7.15,
                               "total": 286.0, "petrol_price": None}]}
    assert _parse(obj)["refuels"][0]["fuel_type"] is None
    assert _parse(obj, choices=FUEL_TYPES)["refuels"][0]["fuel_type"] == "ON"


def test_petrol_price_only_on_lpg():
    obj = {**TWO, "refuels": [{"fuel_type": "Pb95", "litres": 7.1, "price_per_litre": 5.82,
                               "total": 41.32, "petrol_price": 5.82}]}
    assert _parse(obj)["refuels"][0]["petrol_price"] is None


def test_bad_field_values_nulled():
    obj = {"odometer": "abc", "date": "2026-13-40", "time": "25:00", "notes": 5,
           "refuels": [{"fuel_type": "LPG", "litres": -3, "price_per_litre": 3.89,
                        "total": "abc", "petrol_price": 999}]}
    r = _parse(obj)
    assert r["odometer"] is None and r["date"] is None and r["time"] is None
    (lpg,) = r["refuels"]
    assert lpg["litres"] is None and lpg["total"] is None and lpg["petrol_price"] is None
    assert lpg["price_per_litre"] == 3.89 and lpg["fuel_type"] == "LPG"
    assert isinstance(r["notes"], str)


def test_good_date_and_time_kept():
    r = _parse({**TWO, "date": "2026-12-02", "time": "16:25"})
    assert r["date"] == "2026-12-02" and r["time"] == "16:25"


def test_more_than_two_refuels_truncated():
    item = {"fuel_type": "LPG", "litres": 10, "price_per_litre": 3.89, "total": 38.9}
    assert len(_parse({**TWO, "refuels": [item, item, item]})["refuels"]) == 2


def test_refuels_not_a_list():
    assert _parse({**TWO, "refuels": "x"})["refuels"] == []


def test_decimal_comma_strings():
    obj = {**TWO, "refuels": [{"fuel_type": "LPG", "litres": "28,29", "price_per_litre": "3,89",
                               "total": "110,05", "petrol_price": "5,82"}]}
    lpg = _parse(obj)["refuels"][0]
    assert (lpg["litres"], lpg["price_per_litre"], lpg["total"], lpg["petrol_price"]) == (
        28.29, 3.89, 110.05, 5.82)


def test_build_prompt_contains_context():
    vehicle = {"name": "Testowe", "fuel_types": LPG_PB}
    p = build_prompt(["1.jpg", "2.jpg"], vehicle, 206000, "2026-12-12")
    for needle in ("1.jpg", "2.jpg", "LPG", "206000", "TRIP", "null", "2026-12-12"):
        assert needle in p


# --- subprocess runner -------------------------------------------------------

import asyncio  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
from unittest.mock import patch  # noqa: E402

TOKEN = "sk-ant-oat01-SECRET-test-token"
VEHICLE = {"id": "v1", "name": "Test car", "fuel_types": LPG_PB}


class FakeProc:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, wait=None, on_call=None):
        self._stdout, self._stderr = stdout, stderr
        self.returncode = returncode
        self._wait = wait
        self._on_call = on_call
        self.killed = False

    async def communicate(self):
        if self._on_call:
            self._on_call()
        if self._wait is not None:
            await self._wait()
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True

    async def wait(self):
        return self.returncode


def _envelope(result, is_error=False):
    return json.dumps({"type": "result", "is_error": is_error, "result": result}).encode()


@pytest.fixture
def claude_bin(tmp_path):
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def _opts(path, token=TOKEN, model="sonnet"):
    return {"claude_path": path, "claude_token": token, "claude_model": model}


async def _run(hass, opts, proc, images=(b"img-1", b"img-2"), calls=None):
    async def fake_exec(*argv, **kw):
        if calls is not None:
            calls.append((argv, kw))
        return proc

    with patch.object(ai_refuel.asyncio, "create_subprocess_exec", fake_exec):
        return await ai_refuel.recognize(
            hass, opts, list(images), VEHICLE, 206000, LPG_PB
        )


async def test_recognize_success(hass, claude_bin):
    proc = FakeProc(stdout=_envelope(json.dumps(TWO)))
    r = await _run(hass, _opts(claude_bin), proc)
    assert r["odometer"] == 206290
    assert [x["fuel_type"] for x in r["refuels"]] == ["LPG", "Pb95"]


async def test_recognize_argv_and_env(hass, claude_bin):
    seen = {}
    calls = []

    def on_call():
        argv, kw = calls[0]
        cwd = kw["cwd"]
        seen["cwd"] = cwd
        seen["files"] = {n: open(os.path.join(cwd, n), "rb").read() for n in sorted(os.listdir(cwd))}

    proc = FakeProc(stdout=_envelope(json.dumps(TWO)), on_call=on_call)
    await _run(hass, _opts(claude_bin), proc, calls=calls)
    argv, kw = calls[0]
    assert argv[0] == claude_bin
    assert "-p" in argv
    joined = " ".join(argv)
    assert "--output-format json" in joined
    assert "--model sonnet" in joined
    tools = argv[argv.index("--tools") + 1]
    assert tools == "Read"
    allowed = argv[argv.index("--allowedTools") + 1]
    assert allowed == f"Read(/{os.path.realpath(seen['cwd'])}/**)"
    assert allowed.startswith("Read(//")
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "--max-turns 10" in joined
    assert all(TOKEN not in a for a in argv)
    assert kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    assert kw["env"]["HOME"]
    assert seen["files"] == {"1.jpg": b"img-1", "2.jpg": b"img-2"}
    assert not os.path.exists(seen["cwd"])


async def test_recognize_without_token_has_no_token_env(hass, claude_bin):
    calls = []
    proc = FakeProc(stdout=_envelope(json.dumps(TWO)))
    await _run(hass, _opts(claude_bin, token=""), proc, calls=calls)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in calls[0][1]["env"]


async def test_recognize_timeout(hass, claude_bin):
    calls = []

    async def forever():
        await asyncio.sleep(10)

    proc = FakeProc(wait=forever)
    with patch.object(ai_refuel, "TIMEOUT_S", 0.05), pytest.raises(AiError) as err:
        await _run(hass, _opts(claude_bin), proc, calls=calls)
    assert err.value.code == "ai_timeout"
    assert proc.killed
    assert not os.path.exists(calls[0][1]["cwd"])


async def test_recognize_not_logged_in(hass, claude_bin):
    proc = FakeProc(stdout=_envelope("Not logged in · Please run /login", is_error=True), returncode=1)
    with pytest.raises(AiError) as err:
        await _run(hass, _opts(claude_bin), proc)
    assert err.value.code == "ai_auth"


async def test_recognize_is_error_with_exit_zero_is_auth(hass, claude_bin):
    proc = FakeProc(stdout=_envelope("Invalid API key · Please run /login", is_error=True), returncode=0)
    with pytest.raises(AiError) as err:
        await _run(hass, _opts(claude_bin), proc)
    assert err.value.code == "ai_auth"


async def test_recognize_failure_sanitized(hass, claude_bin):
    calls = []
    proc = FakeProc(stderr=f"boom: env token={TOKEN} crashed".encode(), returncode=1)
    with pytest.raises(AiError) as err:
        await _run(hass, _opts(claude_bin), proc, calls=calls)
    assert err.value.code == "ai_failed"
    assert TOKEN not in str(err.value)
    assert "SECRET" not in str(err.value)
    assert not os.path.exists(calls[0][1]["cwd"])


async def test_recognize_busy(hass, claude_bin):
    release = asyncio.Event()
    started = asyncio.Event()

    async def blocked():
        started.set()
        await release.wait()

    first = FakeProc(stdout=_envelope(json.dumps(TWO)), wait=blocked)

    async def fake_exec(*argv, **kw):
        return first

    with patch.object(ai_refuel.asyncio, "create_subprocess_exec", fake_exec):
        task = asyncio.ensure_future(
            ai_refuel.recognize(hass, _opts(claude_bin), [b"x"], VEHICLE, None, LPG_PB)
        )
        await started.wait()
        with pytest.raises(AiError) as err:
            await ai_refuel.recognize(hass, _opts(claude_bin), [b"y"], VEHICLE, None, LPG_PB)
        assert err.value.code == "ai_busy"
        release.set()
        r = await task
    assert r["odometer"] == 206290


async def test_recognize_missing_binary(hass, tmp_path):
    with pytest.raises(AiError) as err:
        await _run(hass, _opts(str(tmp_path / "nope")), FakeProc())
    assert err.value.code == "ai_not_configured"


async def test_recognize_garbage_envelope(hass, claude_bin):
    proc = FakeProc(stdout=b"not json at all")
    with pytest.raises(AiError) as err:
        await _run(hass, _opts(claude_bin), proc)
    assert err.value.code == "ai_failed"


async def test_recognize_kills_process_on_cancel(hass, claude_bin):
    started = asyncio.Event()
    calls = []

    async def blocked():
        started.set()
        await asyncio.sleep(10)

    proc = FakeProc(wait=blocked)

    async def fake_exec(*argv, **kw):
        calls.append(kw)
        return proc

    with patch.object(ai_refuel.asyncio, "create_subprocess_exec", fake_exec):
        task = asyncio.ensure_future(
            ai_refuel.recognize(hass, _opts(claude_bin), [b"x"], VEHICLE, None, LPG_PB)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert proc.killed
    assert not os.path.exists(calls[0]["cwd"])


async def test_recognize_exec_oserror_is_not_configured(hass, claude_bin):
    calls = []

    async def fake_exec(*argv, **kw):
        calls.append(kw)
        raise PermissionError("exec format error")

    with patch.object(ai_refuel.asyncio, "create_subprocess_exec", fake_exec), pytest.raises(
        AiError
    ) as err:
        await ai_refuel.recognize(hass, _opts(claude_bin), [b"x"], VEHICLE, None, LPG_PB)
    assert err.value.code == "ai_not_configured"
    assert not os.path.exists(calls[0]["cwd"])
