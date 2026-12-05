"""Player protocol and Decision record shared by every player implementation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from siege.engine import GameState


@dataclass
class Decision:
    """What a player decided on one turn.

    raw:    exact model output text, or the JSON of a bot's action.
    action: the action dict handed to the engine (None = unparseable; the
            engine treats it as a no-op turn). Model players pass the raw
            parse of their output here; the engine re-validates and clamps.
    meta:   model id, latency_s, tokens, error and any player-specific extras.
    """

    raw: str
    action: dict | None
    meta: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Player(Protocol):
    name: str

    def act(self, state: "GameState", player: int) -> Decision: ...


def bot_decision(action: dict, **meta: Any) -> Decision:
    """Decision for a scripted bot: raw is the JSON of its action."""
    return Decision(raw=json.dumps(action, sort_keys=True), action=action, meta=dict(meta))
