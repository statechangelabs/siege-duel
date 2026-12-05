"""Scripted physics-aware bot.

It knows the rules: for each candidate unit it simulates a coarse grid of
(angle, power) shots under the current wind, using the engine's own physics,
then refines around the best candidate. It prefers the strongest unit that is
off cooldown and can land a direct hit; otherwise it takes the shot with the
best expected damage, then the smallest miss distance.

With ``noise > 0`` it perturbs the chosen angle and power with Gaussian noise
(std dev ``noise`` degrees / power points) from its own seeded RNG, which
makes it a beatable, imperfect teacher.
"""

from __future__ import annotations

import copy
import random
from typing import Callable

from .base import Decision, bot_decision

PREFERENCE = ("trebuchet", "ballista", "archer")
COARSE_ANGLES = list(range(10, 90, 5))
COARSE_POWERS = list(range(25, 101, 5))
NOISY_STD = 4.0

Shot = dict
SimFn = Callable[[str, float, float], Shot]


def make_simulator(state, player: int) -> SimFn:
    """Return f(unit, angle_deg, power) -> shot dict for `player` firing now,
    with no move, under the current wind. Never mutates `state`.

    Uses ``engine.simulate_shot(state, player, unit, angle_deg, power)`` when
    the engine provides it; otherwise steps a copy of the state.
    """
    from siege import engine

    sim = getattr(engine, "simulate_shot", None)
    if sim is not None:
        def via_engine(unit: str, angle: float, power: float) -> Shot:
            return _as_shot(sim(state, player, unit, angle, power))

        try:
            via_engine(PREFERENCE[-1], 45.0, 50.0)
            return via_engine
        except TypeError:
            pass  # different signature: fall back to step-on-a-copy

    base = state.to_dict()

    def via_step(unit: str, angle: float, power: float) -> Shot:
        s = engine.GameState.from_dict(copy.deepcopy(base))
        result = engine.step(s, {"unit": unit, "move": 0, "angle_deg": angle, "power": power})
        return _as_shot(result.shot)

    return via_step


def _as_shot(shot) -> Shot:
    if isinstance(shot, dict):
        return shot
    if hasattr(shot, "to_dict"):
        return shot.to_dict()
    return dict(vars(shot))


def _score(shot: Shot) -> tuple:
    dmg = shot.get("damage") or {}
    enemy, own = dmg.get("enemy", 0) or 0, dmg.get("self", 0) or 0
    miss = shot.get("miss_distance")
    miss = abs(miss) if miss is not None else 1e9
    direct = shot.get("outcome") == "hit_castle" and own == 0
    return (direct, enemy - 2 * own, -miss)


def _legal_units(state, player: int) -> list[str]:
    try:
        from siege.engine import legal_units

        units = list(legal_units(state, player))
    except Exception:
        cds = state.cooldowns[player]
        units = [u for u in PREFERENCE if not cds.get(u, 0)]
    return [u for u in PREFERENCE if u in units] or ["archer"]


def search(sim: SimFn, unit: str) -> tuple[tuple, float, float, Shot]:
    """Coarse grid, then a 1-unit refinement around the best cell."""
    best = None
    for a in COARSE_ANGLES:
        for p in COARSE_POWERS:
            shot = sim(unit, float(a), float(p))
            cand = (_score(shot), float(a), float(p), shot)
            if best is None or cand[0] > best[0]:
                best = cand
    _, a0, p0, _ = best
    hits = []
    for da in range(-4, 5):
        for dp in range(-4, 5):
            a, p = a0 + da, p0 + dp
            if not (0 <= a <= 90 and 0 <= p <= 100):
                continue
            shot = sim(unit, a, p)
            cand = (_score(shot), a, p, shot)
            if cand[0][0]:
                hits.append(cand)
            if cand[0] > best[0]:
                best = cand
    if hits:
        # Aim at the middle of the hit window: more robust than its edge.
        hits.sort(key=lambda c: (c[1], c[2]))
        mid = hits[len(hits) // 2]
        if mid[0][1] >= best[0][1]:
            best = mid
    return best


class HeuristicPlayer:
    def __init__(self, noise: float = 0.0, seed: int | None = 0, name: str | None = None):
        self.noise = float(noise)
        self.rng = random.Random(seed)
        self.name = name or ("heuristic" if not self.noise else f"heuristic:noise={self.noise:g}")

    def act(self, state, player: int) -> Decision:
        sim = make_simulator(state, player)
        best = None
        for unit in _legal_units(state, player):
            cand = search(sim, unit)
            if best is None or cand[0] > best[1][0]:
                best = (unit, cand)
            if cand[0][0]:  # direct hit with the strongest available unit
                break
        unit, (score, angle, power, shot) = best
        if self.noise:
            angle = min(90.0, max(0.0, angle + self.rng.gauss(0, self.noise)))
            power = min(100.0, max(0.0, power + self.rng.gauss(0, self.noise)))
        action = {
            "unit": unit,
            "move": 0,
            "angle_deg": round(angle, 1),
            "power": round(power, 1),
            "reasoning": f"simulated {shot.get('outcome')} with {unit} "
                         f"(miss {shot.get('miss_distance')}, wind {getattr(state, 'wind', '?')})",
        }
        return bot_decision(action, model=self.name, latency_s=0.0,
                            predicted_outcome=shot.get("outcome"), noise=self.noise)
