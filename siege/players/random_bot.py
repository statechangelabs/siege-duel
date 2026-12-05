"""Uniform random baseline."""

from __future__ import annotations

import random

from .base import Decision, bot_decision

UNITS = ("archer", "ballista", "trebuchet")


def _legal_units(state, player: int) -> list[str]:
    try:
        from siege.engine import legal_units

        units = list(legal_units(state, player))
        return units or ["archer"]
    except Exception:  # engine not importable or state is a fake
        cds = state.cooldowns[player] if getattr(state, "cooldowns", None) else {}
        return [u for u in UNITS if not cds.get(u, 0)] or ["archer"]


class RandomPlayer:
    """Picks a legal unit, a move, an angle and a power uniformly at random
    from its own seeded RNG (never the engine's)."""

    def __init__(self, seed: int | None = None):
        self.seed = seed
        self.rng = random.Random(seed)
        self.name = "random" if seed is None else f"random:{seed}"

    def act(self, state, player: int) -> Decision:
        r = self.rng
        action = {
            "unit": r.choice(_legal_units(state, player)),
            "move": r.randint(-3, 3),
            "angle_deg": round(r.uniform(5, 85), 1),
            "power": round(r.uniform(20, 100), 1),
        }
        return bot_decision(action, model="random", seed=self.seed, latency_s=0.0)
