import math

import pytest

from siege.actions import Action, extract_json_object, parse_action


def test_plain_dict():
    r = parse_action({"unit": "ballista", "move": 2, "angle_deg": 40, "power": 60})
    assert r.ok and r.errors == [] and r.warnings == []
    assert r.action == Action(unit="ballista", move=2, angle_deg=40.0, power=60.0)
    assert isinstance(r.action.angle_deg, float) and isinstance(r.action.power, float)


def test_action_instance_roundtrip():
    a = Action(unit="trebuchet", move=-1, angle_deg=33.5, power=71.25, reasoning="hi")
    r = parse_action(a)
    assert r.action == a and not r.warnings


def test_plain_json_string():
    r = parse_action('{"unit": "archer", "move": 0, "angle_deg": 45, "power": 70}')
    assert r.ok and not r.warnings


@pytest.mark.parametrize(
    "raw",
    [
        '```json\n{"unit": "archer", "move": 1, "angle_deg": 45, "power": 70}\n```',
        '```\n{"unit": "archer", "move": 1, "angle_deg": 45, "power": 70}\n```',
        'Sure! Here is my move:\n```json\n{"unit": "archer", "move": 1, "angle_deg": 45, "power": 70}\n```\nGood luck.',
        'I think {the wind} matters. {"unit": "archer", "move": 1, "angle_deg": 45, "power": 70} done',
        'My action: {"unit": "archer", "move": 1, "angle_deg": 45, "power": 70, "reasoning": "a {nested} brace"}',
    ],
)
def test_fences_and_prose(raw):
    r = parse_action(raw)
    assert r.ok, r.errors
    assert (r.action.unit, r.action.move, r.action.angle_deg, r.action.power) == ("archer", 1, 45.0, 70.0)


def test_first_object_wins():
    r = parse_action('{"unit": "ballista", "angle_deg": 10, "power": 20, "move": 0} {"unit": "archer", "angle_deg": 80, "power": 90}')
    assert r.action.unit == "ballista" and r.action.angle_deg == 10.0


def test_numeric_strings():
    r = parse_action({"unit": "archer", "move": "2", "angle_deg": "45", "power": " 70.5 "})
    assert r.ok and not r.warnings
    assert (r.action.move, r.action.angle_deg, r.action.power) == (2, 45.0, 70.5)


@pytest.mark.parametrize(
    "raw",
    [
        {"unit": "archer", "move": 0, "angle_deg": float("nan"), "power": 50},
        {"unit": "archer", "move": 0, "angle_deg": 45, "power": float("inf")},
        {"unit": "archer", "move": 0, "angle_deg": "nan", "power": 50},
        '{"unit": "archer", "move": 0, "angle_deg": NaN, "power": 50}',
        '{"unit": "archer", "move": 0, "angle_deg": 45, "power": Infinity}',
        {"unit": "archer", "move": float("nan"), "angle_deg": 45, "power": 50},
    ],
)
def test_nan_inf_are_errors(raw):
    r = parse_action(raw)
    assert r.action is None and r.errors


@pytest.mark.parametrize(
    "raw,missing",
    [
        ({"unit": "archer", "move": 0, "power": 50}, "angle_deg"),
        ({"unit": "archer", "move": 0, "angle_deg": 50}, "power"),
        ({}, "angle_deg"),
    ],
)
def test_missing_required(raw, missing):
    r = parse_action(raw)
    assert r.action is None
    assert any(missing in e for e in r.errors)


def test_missing_move_defaults_to_zero_without_warning():
    r = parse_action({"unit": "archer", "angle_deg": 45, "power": 50})
    assert r.ok and r.action.move == 0 and not r.warnings


def test_missing_unit_defaults_to_archer_with_warning():
    r = parse_action({"move": 0, "angle_deg": 45, "power": 50})
    assert r.action.unit == "archer"
    assert len(r.warnings) == 1 and "unit" in r.warnings[0]


@pytest.mark.parametrize("unit", ["catapult", "", 7, "ARCHERS"])
def test_unknown_unit_falls_back(unit):
    r = parse_action({"unit": unit, "move": 0, "angle_deg": 45, "power": 50})
    assert r.ok and r.action.unit == "archer"
    assert len(r.warnings) == 1 and "unknown unit" in r.warnings[0]


def test_unit_case_insensitive():
    r = parse_action({"unit": " Trebuchet ", "move": 0, "angle_deg": 45, "power": 50})
    assert r.action.unit == "trebuchet" and not r.warnings


def test_clamping_each_field_warns():
    r = parse_action({"unit": "archer", "move": 9, "angle_deg": 120, "power": -5})
    assert r.ok
    assert (r.action.move, r.action.angle_deg, r.action.power) == (3, 90.0, 0.0)
    assert len(r.warnings) == 3

    r = parse_action({"unit": "archer", "move": -7, "angle_deg": -10, "power": 150})
    assert (r.action.move, r.action.angle_deg, r.action.power) == (-3, 0.0, 100.0)
    assert len(r.warnings) == 3


def test_non_integer_move_is_rounded_with_warning():
    r = parse_action({"unit": "archer", "move": 1.6, "angle_deg": 45, "power": 50})
    assert r.action.move == 2 and len(r.warnings) == 1
    r = parse_action({"unit": "archer", "move": 2.0, "angle_deg": 45, "power": 50})
    assert r.action.move == 2 and not r.warnings


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "I will fire the trebuchet at 45 degrees.",
        "[1, 2, 3]",
        '"just a string"',
        "42",
        "null",
        "```json\n[45, 70]\n```",
        '{"unit": "archer", "angle_deg": 45, "power": 50',  # truncated
        [45, 70],
        42,
    ],
)
def test_unparseable_or_non_object(raw):
    r = parse_action(raw)
    assert r.action is None and r.errors


def test_none_is_error():
    r = parse_action(None)
    assert r.action is None and r.errors


@pytest.mark.parametrize("bad", ["forty", True, None, [45], {"v": 1}])
def test_non_numeric_angle_is_error(bad):
    r = parse_action({"unit": "archer", "move": 0, "angle_deg": bad, "power": 50})
    assert r.action is None and r.errors


def test_reasoning_truncated_and_kept():
    r = parse_action({"unit": "archer", "move": 0, "angle_deg": 45, "power": 50, "reasoning": "x" * 1000})
    assert len(r.action.reasoning) == 400 and not r.warnings


def test_extra_keys_ignored():
    r = parse_action({"unit": "archer", "move": 0, "angle_deg": 45, "power": 50, "foo": 1})
    assert r.ok and "foo" not in r.action.to_dict()


def test_extract_json_object_helper():
    v, err = extract_json_object('x ```json\n{"a": 1}\n``` y')
    assert v == {"a": 1} and err is None
    v, err = extract_json_object("nothing here")
    assert v is None and err


def test_parse_result_to_dict():
    d = parse_action({"angle_deg": 45, "power": 200}).to_dict()
    assert d["action"]["power"] == 100.0 and len(d["warnings"]) == 2 and d["errors"] == []
    assert not math.isnan(d["action"]["angle_deg"])
