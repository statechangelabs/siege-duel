"""Shared plumbing for model players: prompts, per-game memory, JSON parsing."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

MEMORY_TURNS = 0  # observations list your recent shots; multi-turn history pushed Gemma into long thinking

# JSON-schema keywords the Anthropic structured-output compiler rejects.
_UNSUPPORTED = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                "minLength", "maxLength", "pattern", "minItems", "maxItems", "default", "examples"}


def load_env() -> None:
    """Load .env from the repo root (or cwd) without overriding real env vars."""
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:  # pragma: no cover
        return
    path = find_dotenv(usecwd=True) or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
    if path and os.path.exists(path):
        load_dotenv(path, override=False)


def prompts():
    """(SYSTEM_PROMPT, ACTION_SCHEMA, observe) from siege.observation (lazy)."""
    from siege import observation

    return observation.SYSTEM_PROMPT, observation.ACTION_SCHEMA, observation.observe


def strict_schema(schema: dict) -> dict:
    """Copy of `schema` restricted to what Anthropic structured outputs accept:
    no numeric/string constraints, additionalProperties false on every object.
    The engine still clamps out-of-range values."""
    if isinstance(schema, list):
        return [strict_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k in _UNSUPPORTED:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {name: strict_schema(sub) for name, sub in v.items()}
        elif isinstance(v, (dict, list)):
            out[k] = strict_schema(v)
        else:
            out[k] = v
    if out.get("type") == "object":
        out["additionalProperties"] = False
    return out


def extract_json(text: str | None) -> dict | None:
    """First JSON object in `text` (tolerates code fences and prose), else None."""
    if not text:
        return None
    text = text.strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


@dataclass
class Memory:
    """Last N (observation, reply) pairs of one player in one game.

    Resets itself when it sees a different game (seed) or seat, or time going
    backwards (a new game with the same seed)."""

    max_turns: int = MEMORY_TURNS
    key: tuple | None = None
    last_turn: int = -1
    turns: list[tuple[str, str]] = field(default_factory=list)

    def sync(self, state, player: int) -> None:
        key = (getattr(state, "seed", None), player)
        turn = getattr(state, "turn", 0)
        if key != self.key or turn <= self.last_turn:
            self.key, self.turns = key, []
        self.last_turn = turn

    def add(self, observation: str, reply: str) -> None:
        self.turns.append((observation, reply))
        if self.max_turns >= 0:
            del self.turns[: max(0, len(self.turns) - self.max_turns)]

    def messages(self, observation: str) -> list[dict]:
        msgs: list[dict] = []
        for obs, reply in self.turns:
            msgs.append({"role": "user", "content": obs})
            msgs.append({"role": "assistant", "content": reply or "{}"})
        msgs.append({"role": "user", "content": observation})
        return msgs
