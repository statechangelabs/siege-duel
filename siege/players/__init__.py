"""Pluggable players. Build one from a spec string with ``make_player``.

Specs: random, random:SEED, heuristic, heuristic:noisy, claude,
claude:<model-id>, gemma, gemma:e2b, gemma:e4b, human.
Model players import their SDKs lazily, so bots work without network deps.
"""

from __future__ import annotations

from .base import Decision, Player, bot_decision
from .heuristic import NOISY_STD, HeuristicPlayer
from .random_bot import RandomPlayer


class HumanPlayer:
    """Placeholder seat for a person. The web UI collects the action and wraps
    it with ``decide``; the batch runner cannot drive it."""

    name = "human"

    def act(self, state, player: int) -> Decision:
        raise RuntimeError("human players are driven by the web UI, not the batch runner")

    @staticmethod
    def decide(action: dict | str | None, **meta) -> Decision:
        import json

        raw = action if isinstance(action, str) else json.dumps(action)
        parsed = action if isinstance(action, dict) else None
        return Decision(raw=raw, action=parsed, meta={"model": "human", **meta})


def make_player(spec: str, **kwargs) -> Player:
    """Build a player from a spec string; kwargs go to the constructor
    (e.g. ``make_player("gemma", temperature=0.2)``)."""
    kind, _, arg = spec.strip().partition(":")
    kind = kind.lower()
    if kind == "random":
        return RandomPlayer(seed=int(arg) if arg else kwargs.pop("seed", 0), **kwargs)
    if kind == "heuristic":
        if arg in ("", "exact"):
            return HeuristicPlayer(**kwargs)
        if arg == "noisy":
            kwargs.setdefault("noise", NOISY_STD)
            return HeuristicPlayer(name="heuristic:noisy", **kwargs)
        if arg == "easy":  # for new human players: aims roughly, misses a lot
            kwargs.setdefault("noise", 4 * NOISY_STD)
            return HeuristicPlayer(name="heuristic:easy", **kwargs)
        raise ValueError(f"unknown heuristic variant {arg!r} (use heuristic, heuristic:noisy or heuristic:easy)")
    if kind == "claude":
        from .claude import DEFAULT_MODEL, ClaudePlayer

        return ClaudePlayer(model=arg or DEFAULT_MODEL, **kwargs)
    if kind == "gemma":
        from .gemma import GemmaPlayer

        variant = (arg or "e4b").lower()
        if variant not in ("e2b", "e4b"):
            raise ValueError(f"unknown gemma variant {arg!r} (use e2b or e4b)")
        return GemmaPlayer(model=variant, **kwargs)
    if kind == "human":
        return HumanPlayer()
    raise ValueError(f"unknown player spec {spec!r}")


__all__ = ["Decision", "Player", "bot_decision", "make_player", "RandomPlayer",
           "HeuristicPlayer", "HumanPlayer"]
