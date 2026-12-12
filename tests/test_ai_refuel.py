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
