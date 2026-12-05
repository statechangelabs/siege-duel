"""siege-duel: a deterministic two-player castle-siege artillery duel (see docs/spec.md)."""

from .actions import UNIT_IDS, Action, ParseResult, parse_action
from .engine import (
    GameConfig,
    GameState,
    StepResult,
    legal_units,
    new_game,
    replay,
    simulate_shot,
    state_hash,
    step,
    terminal_rewards,
)
from .observation import ACTION_SCHEMA, SYSTEM_PROMPT, observe

__all__ = [
    "ACTION_SCHEMA",
    "SYSTEM_PROMPT",
    "UNIT_IDS",
    "Action",
    "GameConfig",
    "GameState",
    "ParseResult",
    "StepResult",
    "legal_units",
    "new_game",
    "observe",
    "parse_action",
    "replay",
    "simulate_shot",
    "state_hash",
    "step",
    "terminal_rewards",
]
