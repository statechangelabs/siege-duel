"""Deterministic, headless siege-duel engine (docs/spec.md).

Everything here is pure Python with fixed-step physics and seed-derived
randomness (`random.Random(f"{seed}:{tag}")`), so the same seed and the same
actions always produce identical states and state hashes.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass, field
from typing import Any

from .actions import DEFAULT_UNIT, Action, ParseResult, parse_action

DEFAULT_UNITS: dict[str, dict[str, float]] = {
    "archer": {"damage": 10, "blast_radius": 25, "speed_mult": 1.00, "wind_factor": 1.0, "cooldown": 0},
    "ballista": {"damage": 18, "blast_radius": 15, "speed_mult": 1.15, "wind_factor": 0.3, "cooldown": 1},
    "trebuchet": {"damage": 30, "blast_radius": 40, "speed_mult": 0.85, "wind_factor": 0.6, "cooldown": 2},
}

INVALID_PENALTY = -0.1
CORRECTION_PENALTY = -0.02

OUTCOMES = ("hit_castle", "hit_wall", "ground", "out", "self_hit", "no_shot")


@dataclass
class GameConfig:
    width: float = 1000.0
    castle_w: float = 60.0
    castle_h: float = 80.0
    castle_hp: int = 100
    start_x: tuple[float, float] = (150.0, 850.0)
    x_range: tuple[tuple[float, float], tuple[float, float]] = ((60.0, 400.0), (600.0, 940.0))
    wall_x: float = 500.0
    wall_w: float = 30.0
    wall_h_min: int = 60
    wall_h_max: int = 160
    wall_hp: int = 60
    wind_max: int = 10
    vmax: float = 330.0
    gravity: float = 100.0
    wind_accel: float = 2.0
    dt: float = 0.02
    max_steps: int = 2000
    own_castle_grace_steps: int = 10
    trajectory_every: int = 5
    max_turns: int = 40
    move_step: float = 20.0
    units: dict[str, dict[str, float]] = field(default_factory=lambda: copy.deepcopy(DEFAULT_UNITS))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["start_x"] = list(self.start_x)
        d["x_range"] = [list(r) for r in self.x_range]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "GameConfig":
        d = dict(d)
        if "start_x" in d:
            d["start_x"] = tuple(d["start_x"])
        if "x_range" in d:
            d["x_range"] = tuple(tuple(r) for r in d["x_range"])
        if "units" in d:
            d["units"] = copy.deepcopy(d["units"])
        return cls(**d)


@dataclass
class GameState:
    seed: int
    turn: int
    current_player: int
    wind: int
    wall: dict[str, Any]
    castles: list[dict[str, Any]]
    cooldowns: list[dict[str, int]]
    last_shot: list[dict[str, Any] | None]
    done: bool = False
    winner: int | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    config: GameConfig = field(default_factory=GameConfig)

    def to_dict(self, include_history: bool = True) -> dict[str, Any]:
        d = {
            "seed": self.seed,
            "turn": self.turn,
            "current_player": self.current_player,
            "wind": self.wind,
            "wall": copy.deepcopy(self.wall),
            "castles": copy.deepcopy(self.castles),
            "cooldowns": copy.deepcopy(self.cooldowns),
            "last_shot": copy.deepcopy(self.last_shot),
            "done": self.done,
            "winner": self.winner,
            "config": self.config.to_dict(),
        }
        if include_history:
            d["history"] = copy.deepcopy(self.history)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "GameState":
        d = copy.deepcopy(d)
        return cls(
            seed=d["seed"],
            turn=d["turn"],
            current_player=d["current_player"],
            wind=d["wind"],
            wall=d["wall"],
            castles=d["castles"],
            cooldowns=d["cooldowns"],
            last_shot=d["last_shot"],
            done=d["done"],
            winner=d["winner"],
            history=d.get("history", []),
            config=GameConfig.from_dict(d["config"]) if "config" in d else GameConfig(),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_json(cls, s: str) -> "GameState":
        return cls.from_dict(json.loads(s))

    def copy(self) -> "GameState":
        return GameState.from_dict(self.to_dict())

    @property
    def terminal_rewards(self) -> list[float] | None:
        return terminal_rewards(self)


@dataclass
class StepResult:
    player: int
    parse: ParseResult
    action_applied: dict[str, Any] | None
    invalid: bool
    shot: dict[str, Any]
    reward: float
    done: bool
    winner: int | None
    state_hash: str
    warnings: list[str] = field(default_factory=list)
    terminal_rewards: list[float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "parse": self.parse.to_dict(),
            "action_applied": copy.deepcopy(self.action_applied),
            "invalid": self.invalid,
            "shot": copy.deepcopy(self.shot),
            "reward": self.reward,
            "done": self.done,
            "winner": self.winner,
            "state_hash": self.state_hash,
            "warnings": list(self.warnings),
            "terminal_rewards": self.terminal_rewards,
        }


# --------------------------------------------------------------------------- setup


def _rng(seed: int, tag: str | int) -> random.Random:
    return random.Random(f"{seed}:{tag}")


def roll_wind(seed: int, turn: int, cfg: GameConfig) -> int:
    return _rng(seed, turn).randint(-cfg.wind_max, cfg.wind_max)


def new_game(seed: int, cfg: GameConfig | None = None) -> GameState:
    cfg = cfg or GameConfig()
    wall_h = _rng(seed, "wall").randint(cfg.wall_h_min, cfg.wall_h_max)
    return GameState(
        seed=seed,
        turn=0,
        current_player=0,
        wind=roll_wind(seed, 0, cfg),
        wall={"x": cfg.wall_x, "w": cfg.wall_w, "h": wall_h, "hp": cfg.wall_hp},
        castles=[{"x": cfg.start_x[0], "hp": cfg.castle_hp}, {"x": cfg.start_x[1], "hp": cfg.castle_hp}],
        cooldowns=[{u: 0 for u in cfg.units}, {u: 0 for u in cfg.units}],
        last_shot=[None, None],
        config=cfg,
    )


def direction(player: int) -> int:
    """+1 for the left player (fires toward +x), -1 for the right player."""
    return 1 if player == 0 else -1


def legal_units(state: GameState, player: int) -> list[str]:
    return [u for u in state.config.units if state.cooldowns[player].get(u, 0) <= 0]


def state_hash(state: GameState) -> str:
    blob = json.dumps(state.to_dict(include_history=False), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- physics


def _edge_distance(x: float, cx: float, half_w: float) -> float:
    """Distance from x to the nearest edge of [cx - half_w, cx + half_w]; 0 if inside."""
    return max(0.0, abs(x - cx) - half_w)


def miss_distance(impact_x: float, player: int, enemy_x: float, half_w: float) -> float:
    """Signed distance along the firing direction to the enemy castle's nearest edge.

    Negative = short, positive = long, 0 = within the castle's x extent.
    """
    rel = direction(player) * (impact_x - enemy_x)
    if abs(rel) <= half_w:
        return 0.0
    return rel - half_w if rel > 0 else rel + half_w


def _in_rect(x: float, y: float, cx: float, half_w: float, h: float) -> bool:
    return abs(x - cx) <= half_w and 0.0 <= y <= h


def _r1(v: float) -> float:
    return round(v, 1)


def simulate_shot(
    state: GameState,
    player: int,
    unit: str,
    angle_deg: float,
    power: float,
    wind: int | None = None,
) -> dict[str, Any]:
    """Fly one projectile from `player`'s current castle position. Pure: never mutates `state`.

    Returns the shot dict (docs/spec.md, "Shot result"). Damage values are the
    HP actually removed (capped by remaining HP).
    """
    cfg = state.config
    spec = cfg.units[unit]
    w = state.wind if wind is None else wind
    d = direction(player)
    half = cfg.castle_w / 2.0
    own_x = float(state.castles[player]["x"])
    enemy_x = float(state.castles[1 - player]["x"])
    wall = state.wall
    wall_up = wall["hp"] > 0 and wall["h"] > 0

    a = math.radians(angle_deg)
    v = power / 100.0 * cfg.vmax * spec["speed_mult"]
    vx = d * v * math.cos(a)
    vy = v * math.sin(a)
    ax = w * cfg.wind_accel * spec["wind_factor"]
    dt = cfg.dt

    x, y = own_x, cfg.castle_h
    traj: list[list[float]] = [[_r1(x), _r1(y)]]
    outcome = "out"
    ix, iy = x, y
    for step in range(1, cfg.max_steps + 1):
        px, py = x, y
        vx += ax * dt
        vy -= cfg.gravity * dt
        x += vx * dt
        y += vy * dt
        if step % cfg.trajectory_every == 0:
            traj.append([_r1(x), _r1(y)])
        if _in_rect(x, y, enemy_x, half, cfg.castle_h):
            outcome, ix, iy = "hit_castle", x, y
            break
        if step > cfg.own_castle_grace_steps and _in_rect(x, y, own_x, half, cfg.castle_h):
            outcome, ix, iy = "self_hit", x, y
            break
        if wall_up and _in_rect(x, y, wall["x"], wall["w"] / 2.0, wall["h"]):
            outcome, ix, iy = "hit_wall", x, y
            break
        if y <= 0.0:
            # interpolate the crossing of y = 0 for an accurate blast centre
            t = py / (py - y) if py != y else 1.0
            outcome, ix, iy = "ground", px + (x - px) * t, 0.0
            break
        if x < 0.0 or x > cfg.width:
            outcome, ix, iy = "out", x, y
            break
    else:
        outcome, ix, iy = "out", x, y

    if not traj or traj[-1] != [_r1(ix), _r1(iy)]:
        traj.append([_r1(ix), _r1(iy)])

    hp_enemy = state.castles[1 - player]["hp"]
    hp_self = state.castles[player]["hp"]
    dmg = {"enemy": 0, "self": 0, "wall": 0}
    base = int(spec["damage"])
    if outcome == "hit_castle":
        dmg["enemy"] = min(base, hp_enemy)
    elif outcome == "self_hit":
        dmg["self"] = min(base, hp_self)
    elif outcome == "hit_wall":
        dmg["wall"] = min(base, wall["hp"])
    elif outcome == "ground":
        r = float(spec["blast_radius"])
        for who, cx, hp in (("enemy", enemy_x, hp_enemy), ("self", own_x, hp_self)):
            dist = _edge_distance(ix, cx, half)
            if dist < r:
                dmg[who] = min(int(round(base * (1.0 - dist / r))), hp)

    md = 0.0 if outcome == "hit_castle" else miss_distance(ix, player, enemy_x, half)
    return {
        "player": player,
        "unit": unit,
        "angle_deg": float(angle_deg),
        "power": float(power),
        "wind": w,
        "launch_x": own_x,
        "outcome": outcome,
        "impact_x": _r1(ix),
        "impact_y": _r1(iy),
        "miss_distance": _r1(md),
        "damage": dmg,
        "trajectory": traj,
    }


def _no_shot(player: int, wind: int, launch_x: float) -> dict[str, Any]:
    return {
        "player": player,
        "unit": None,
        "angle_deg": None,
        "power": None,
        "wind": wind,
        "launch_x": launch_x,
        "outcome": "no_shot",
        "impact_x": None,
        "impact_y": None,
        "miss_distance": None,
        "damage": {"enemy": 0, "self": 0, "wall": 0},
        "trajectory": [],
    }


# --------------------------------------------------------------------------- turn


def terminal_rewards(state: GameState) -> list[float] | None:
    if not state.done:
        return None
    if state.winner is None:
        return [0.0, 0.0]
    return [1.0 if p == state.winner else -1.0 for p in (0, 1)]


def apply_move(state: GameState, player: int, move: int) -> float:
    """Move `player`'s castle `move` steps toward the enemy, clamped to its range. Returns new x."""
    cfg = state.config
    lo, hi = cfg.x_range[player]
    x = float(state.castles[player]["x"]) + direction(player) * move * cfg.move_step
    x = min(max(x, lo), hi)
    state.castles[player]["x"] = x
    return x


def step(state: GameState, action_or_raw: Any) -> StepResult:
    """Play one turn for `state.current_player`. Mutates and returns the result."""
    if state.done:
        raise ValueError("game is over")
    cfg = state.config
    player = state.current_player
    enemy = 1 - player
    parse = parse_action(action_or_raw)
    warnings = list(parse.warnings)
    action_applied: dict[str, Any] | None = None

    if parse.action is None:
        invalid = True
        shot = _no_shot(player, state.wind, float(state.castles[player]["x"]))
        reward = INVALID_PENALTY
    else:
        invalid = False
        act: Action = parse.action
        unit = act.unit
        if unit not in legal_units(state, player):
            left = state.cooldowns[player].get(unit, 0)
            warnings.append(f"unit {unit!r} is on cooldown ({left} more turn(s)), using {DEFAULT_UNIT}")
            unit = DEFAULT_UNIT
        apply_move(state, player, act.move)
        shot = simulate_shot(state, player, unit, act.angle_deg, act.power)
        dmg = shot["damage"]
        state.castles[enemy]["hp"] = max(0, state.castles[enemy]["hp"] - dmg["enemy"])
        state.castles[player]["hp"] = max(0, state.castles[player]["hp"] - dmg["self"])
        if dmg["wall"]:
            state.wall["hp"] = max(0, state.wall["hp"] - dmg["wall"])
            if state.wall["hp"] == 0:
                state.wall["h"] = 0
        action_applied = {
            "unit": unit,
            "move": act.move,
            "angle_deg": act.angle_deg,
            "power": act.power,
        }
        if act.reasoning is not None:
            action_applied["reasoning"] = act.reasoning
        reward = (dmg["enemy"] - dmg["self"]) / 100.0 + CORRECTION_PENALTY * len(warnings)

    reward = round(reward, 6)

    # cooldowns: tick down this player's timers, then start the fired unit's timer
    cds = state.cooldowns[player]
    for u in cds:
        if cds[u] > 0:
            cds[u] -= 1
    if action_applied is not None:
        cds[action_applied["unit"]] = int(cfg.units[action_applied["unit"]]["cooldown"])

    state.last_shot[player] = shot

    # win check
    hp_me, hp_en = state.castles[player]["hp"], state.castles[enemy]["hp"]
    if hp_me <= 0 and hp_en <= 0:
        state.done, state.winner = True, enemy  # self-destruction: shooter loses
    elif hp_en <= 0:
        state.done, state.winner = True, player
    elif hp_me <= 0:
        state.done, state.winner = True, enemy

    state.history.append(
        {
            "turn": state.turn,
            "player": player,
            "action": copy.deepcopy(action_applied),
            "invalid": invalid,
            "outcome": shot["outcome"],
            "damage": dict(shot["damage"]),
            # shot summary without the trajectory, so observations can show recent shots
            "shot": {k: copy.deepcopy(v) for k, v in shot.items() if k != "trajectory"},
        }
    )

    state.current_player = enemy
    state.turn += 1
    if not state.done and state.turn >= cfg.max_turns:
        a, b = state.castles[0]["hp"], state.castles[1]["hp"]
        state.done = True
        state.winner = 0 if a > b else 1 if b > a else None
    if not state.done:
        state.wind = roll_wind(state.seed, state.turn, cfg)

    return StepResult(
        player=player,
        parse=parse,
        action_applied=action_applied,
        invalid=invalid,
        shot=shot,
        reward=reward,
        done=state.done,
        winner=state.winner,
        state_hash=state_hash(state),
        warnings=warnings,
        terminal_rewards=terminal_rewards(state),
    )


def replay(seed: int, actions: list[Any], cfg: GameConfig | None = None) -> GameState:
    """Replay `actions` (Action, dict, str or None each) from a fresh game. Stops at game end."""
    state = new_game(seed, cfg)
    for a in actions:
        if state.done:
            break
        step(state, a)
    return state
