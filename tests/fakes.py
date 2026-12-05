"""Small stand-ins for the engine and players, shaped like the docs/spec.md API.

The fake game: each side has a secret target power (from the seed). A shot whose
power is within 3 of the target hits for 30; otherwise it lands on the ground for 0.
Unparseable output is a no-op turn. MAX_TURNS 12, then higher HP wins.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

from siege.match import EngineAPI

SYSTEM_PROMPT = "You are playing a fake duel. Reply with only one JSON object."


@dataclass
class FakeConfig:
    max_turns: int = 12
    damage: int = 30


@dataclass
class FakeState:
    seed: int
    cfg: FakeConfig
    turn: int = 1
    current_player: int = 0
    wind: int = 0
    castles: list = field(default_factory=lambda: [{"x": 150, "hp": 100}, {"x": 850, "hp": 100}])
    done: bool = False
    winner: int | None = None

    def to_dict(self):
        return asdict(self)


@dataclass
class ParseResult:
    action: dict | None
    errors: list
    warnings: list


@dataclass
class StepResult:
    player: int
    parse: ParseResult
    action_applied: dict | None
    invalid: bool
    shot: dict
    reward: float
    done: bool
    winner: int | None
    state_hash: str


def target_power(seed: int, side: int) -> int:
    return 40 + (seed * 7 + side * 13) % 40


def parse_action(raw) -> ParseResult:
    if raw is None:
        return ParseResult(None, ["empty output"], [])
    if isinstance(raw, str):
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return ParseResult(None, ["no JSON object"], [])
        try:
            raw = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            return ParseResult(None, [f"bad JSON: {e}"], [])
    if not isinstance(raw, dict) or "power" not in raw or "angle_deg" not in raw:
        return ParseResult(None, ["missing angle_deg or power"], [])
    warnings = []
    power = float(raw["power"])
    if power > 100:
        power = 100.0
        warnings.append("power clamped to 100")
    act = {"unit": raw.get("unit", "archer"), "move": int(raw.get("move", 0)),
           "angle_deg": float(raw["angle_deg"]), "power": power}
    if raw.get("reasoning"):
        act["reasoning"] = str(raw["reasoning"])[:400]
    return ParseResult(act, [], warnings)


def _hash(state: FakeState) -> str:
    return hashlib.sha256(json.dumps(state.to_dict(), sort_keys=True).encode()).hexdigest()[:16]


def new_game(seed: int, cfg: FakeConfig | None = None) -> FakeState:
    st = FakeState(seed=seed, cfg=cfg or FakeConfig())
    st.wind = (seed % 21) - 10
    return st


def step(state: FakeState, raw) -> StepResult:
    side = state.current_player
    pr = parse_action(raw)
    invalid = pr.action is None
    enemy = 1 - side
    if invalid:
        shot = {"player": side, "outcome": "no_shot", "damage": {"enemy": 0, "self": 0, "wall": 0},
                "miss_distance": None}
    else:
        delta = pr.action["power"] - target_power(state.seed, side)
        hit = abs(delta) <= 3
        dmg = state.cfg.damage if hit else 0
        state.castles[enemy]["hp"] = max(0, state.castles[enemy]["hp"] - dmg)
        shot = {"player": side, "unit": pr.action["unit"], "outcome": "hit_castle" if hit else "ground",
                "damage": {"enemy": dmg, "self": 0, "wall": 0}, "miss_distance": 0.0 if hit else delta * 5,
                "trajectory": [[0.0, 0.0], [1.0, 1.0]]}
    reward = shot["damage"]["enemy"] / 100 - (0.1 if invalid else 0) - 0.02 * len(pr.warnings)
    if state.castles[enemy]["hp"] <= 0:
        state.done, state.winner = True, side
    elif state.turn >= state.cfg.max_turns:
        state.done = True
        h0, h1 = state.castles[0]["hp"], state.castles[1]["hp"]
        state.winner = None if h0 == h1 else (0 if h0 > h1 else 1)
    state.current_player = enemy
    state.turn += 1
    state.wind = ((state.seed + state.turn) % 21) - 10
    return StepResult(side, pr, pr.action, invalid, shot, round(reward, 4), state.done, state.winner, _hash(state))


def observe(state: FakeState, player: int) -> str:
    return (f"turn {state.turn}/{state.cfg.max_turns}; you are {'LEFT' if player == 0 else 'RIGHT'}; "
            f"HP {state.castles[player]['hp']} vs {state.castles[1 - player]['hp']}; wind {state.wind}")


FAKE_ENGINE = EngineAPI(new_game=new_game, step=step, observe=observe, system_prompt=SYSTEM_PROMPT,
                        config_cls=FakeConfig, name="tests.fakes")


# --------------------------------------------------------------------------- players


@dataclass
class Decision:
    raw: str
    action: dict | None = None
    meta: dict = field(default_factory=dict)


class SharpShooter:
    """Always hits (knows the target power). Reports latency and tokens."""

    name = "sharp"

    def act(self, state, player):
        a = {"unit": "archer", "move": 0, "angle_deg": 45, "power": target_power(state.seed, player),
             "reasoning": "aim true"}
        return Decision(json.dumps(a), a, {"model": "fake-sharp", "latency_s": 0.5,
                                           "tokens": {"input": 100, "output": 20}})


class Scripted:
    """Cycles through a list of raw outputs (strings) regardless of state."""

    def __init__(self, outputs, name="scripted"):
        self.outputs, self.name, self.i = list(outputs), name, 0

    def act(self, state, player):
        raw = self.outputs[self.i % len(self.outputs)]
        self.i += 1
        return Decision(raw, None, {"latency_s": 0.1, "tokens": 7})


class Exploding:
    name = "exploding"

    def __init__(self, after=2):
        self.after, self.n = after, 0

    def act(self, state, player):
        self.n += 1
        if self.n > self.after:
            raise ConnectionError("model server went away")
        return Decision('{"angle_deg": 45, "power": 1}')


MISS = '{"unit": "archer", "angle_deg": 45, "power": 1}'
GARBAGE = "I think I will fire at the castle!"
CLAMPED = '{"angle_deg": 45, "power": 250}'


def make_fake_player(spec: str):
    kind, _, arg = spec.partition(":")
    if kind == "sharp":
        return SharpShooter()
    if kind == "miss":
        return Scripted([MISS], name="miss")
    if kind == "garbage":
        return Scripted([GARBAGE, MISS], name="garbage")
    if kind == "exploding":
        return Exploding(int(arg or 2))
    raise ValueError(spec)
