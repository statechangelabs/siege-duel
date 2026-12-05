"""Action parsing and validation (docs/spec.md, "Validation").

`parse_action` turns a dict or raw model output into a validated `Action`.
It never raises on bad input: problems are reported as `errors` (the action
is unusable -> no-op turn) or `warnings` (a field was clamped/corrected; each
warning costs a small reward penalty in the engine).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

UNIT_IDS: tuple[str, ...] = ("archer", "ballista", "trebuchet")
DEFAULT_UNIT = "archer"

ANGLE_MIN, ANGLE_MAX = 0.0, 90.0
POWER_MIN, POWER_MAX = 0.0, 100.0
MOVE_MIN, MOVE_MAX = -3, 3
REASONING_MAX = 400


@dataclass
class Action:
    unit: str = DEFAULT_UNIT
    move: int = 0
    angle_deg: float = 45.0
    power: float = 50.0
    reasoning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "unit": self.unit,
            "move": self.move,
            "angle_deg": self.angle_deg,
            "power": self.power,
        }
        if self.reasoning is not None:
            d["reasoning"] = self.reasoning
        return d


@dataclass
class ParseResult:
    action: Action | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.action is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.to_dict() if self.action else None,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*(.*?)```", re.DOTALL)


def extract_json_object(text: str) -> tuple[Any, str | None]:
    """Return (value, error). Finds the first JSON object in `text`.

    Tolerates code fences and prose around the object. If the whole text (or
    the first fenced block) is valid JSON but not an object, that value is
    returned so the caller can report "not an object".
    """
    s = text.strip()
    if not s:
        return None, "empty output"
    candidates = [s]
    m = _FENCE_RE.search(s)
    if m:
        candidates.insert(0, m.group(1).strip())
    for c in candidates:
        try:
            return json.loads(c), None
        except (ValueError, RecursionError):
            pass
    decoder = json.JSONDecoder()
    i = s.find("{")
    while i != -1:
        try:
            value, _ = decoder.raw_decode(s, i)
            return value, None
        except (ValueError, RecursionError):
            i = s.find("{", i + 1)
    return None, "no JSON object found in output"


def _to_number(name: str, value: Any) -> tuple[float | None, str | None]:
    if isinstance(value, bool) or value is None:
        return None, f"{name} must be a number, got {value!r}"
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        try:
            num = float(value.strip())
        except ValueError:
            return None, f"{name} must be a number, got {value!r}"
    else:
        return None, f"{name} must be a number, got {type(value).__name__}"
    if math.isnan(num) or math.isinf(num):
        return None, f"{name} must be finite, got {value!r}"
    return num, None


def _clamp(name: str, num: float, lo: float, hi: float, warnings: list[str]) -> float:
    if num < lo or num > hi:
        clamped = min(max(num, lo), hi)
        warnings.append(f"{name} {num:g} out of range [{lo:g}, {hi:g}], clamped to {clamped:g}")
        return clamped
    return num


def parse_action(raw: Any) -> ParseResult:
    """Validate a dict, an `Action`, or a raw string (model output)."""
    if raw is None:
        return ParseResult(None, ["no action"], [])
    if isinstance(raw, Action):
        raw = raw.to_dict()
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        value, err = extract_json_object(raw)
        if err:
            return ParseResult(None, [err], [])
        raw = value
    if not isinstance(raw, dict):
        return ParseResult(None, [f"action must be a JSON object, got {type(raw).__name__}"], [])

    errors: list[str] = []
    warnings: list[str] = []

    nums: dict[str, float] = {}
    for key in ("angle_deg", "power"):
        if key not in raw:
            errors.append(f"missing {key}")
            continue
        num, err = _to_number(key, raw[key])
        if err:
            errors.append(err)
        else:
            nums[key] = num  # type: ignore[assignment]

    move = 0
    if "move" in raw and raw["move"] is not None:
        num, err = _to_number("move", raw["move"])
        if err:
            errors.append(err)
        else:
            assert num is not None
            if num != int(num):
                rounded = int(round(num))
                warnings.append(f"move {num:g} is not an integer, rounded to {rounded}")
                num = float(rounded)
            move = int(_clamp("move", num, MOVE_MIN, MOVE_MAX, warnings))

    if errors:
        return ParseResult(None, errors, warnings)

    angle = _clamp("angle_deg", nums["angle_deg"], ANGLE_MIN, ANGLE_MAX, warnings)
    power = _clamp("power", nums["power"], POWER_MIN, POWER_MAX, warnings)

    unit_raw = raw.get("unit")
    if unit_raw is None:
        unit = DEFAULT_UNIT
        warnings.append(f"missing unit, using {DEFAULT_UNIT}")
    else:
        u = str(unit_raw).strip().lower()
        if u in UNIT_IDS:
            unit = u
        else:
            unit = DEFAULT_UNIT
            warnings.append(f"unknown unit {unit_raw!r}, using {DEFAULT_UNIT}")

    reasoning = raw.get("reasoning")
    if reasoning is not None:
        reasoning = str(reasoning)[:REASONING_MAX]

    return ParseResult(
        Action(unit=unit, move=move, angle_deg=float(angle), power=float(power), reasoning=reasoning),
        [],
        warnings,
    )
