"""Text observations, action schema and system prompt for model players (docs/spec.md)."""

from __future__ import annotations

from typing import Any

from .actions import MOVE_MAX, MOVE_MIN, REASONING_MAX, UNIT_IDS
from .engine import GameState, direction

ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "unit": {
            "type": "string",
            "enum": list(UNIT_IDS),
            "description": "Which siege unit fires this turn. Must not be on cooldown.",
        },
        "move": {
            "type": "integer",
            "minimum": MOVE_MIN,
            "maximum": MOVE_MAX,
            "description": "Castle move before firing, -3..3 steps of 20; positive = toward the enemy.",
        },
        "angle_deg": {
            "type": "number",
            "minimum": 0,
            "maximum": 90,
            "description": "Launch angle in degrees above the ground, 0..90, always aimed toward the enemy.",
        },
        "power": {
            "type": "number",
            "minimum": 0,
            "maximum": 100,
            "description": "Launch power, 0..100.",
        },
        "reasoning": {
            "type": "string",
            "maxLength": REASONING_MAX,
            "description": f"Optional short reasoning (at most {REASONING_MAX} characters are kept).",
        },
    },
    "required": ["angle_deg", "power", "unit", "move"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are playing Siege Duel, a turn-based 2D artillery duel. Two castles face each other across a flat field 1000 units wide with a stone wall in the middle. Each castle has 100 HP; reduce the enemy castle to 0 to win.

Each turn you: pick a unit, optionally move your castle, then fire one projectile.
- Units (damage / blast radius / cooldown):
  archer: 10 / 25 / none. Standard speed, fully affected by wind.
  ballista: 18 / 15 / 1 turn. 15% faster, barely affected by wind (30%).
  trebuchet: 30 / 40 / 2 turns. 15% slower, partly affected by wind (60%).
  Cooldown N: after firing that unit you cannot use it on your next N turns.
- move: -3..3 steps of 20 units; positive moves toward the enemy (clamped to your zone).
- angle_deg: 0..90 above the ground, always aimed toward the enemy. power: 0..100.
- Physics: gravity pulls down; wind (-10..10, rerolled every turn) pushes the projectile sideways for its whole flight. A projectile hits the first thing it touches: a castle (full damage), the wall (damages the wall; it collapses at 0 HP) or the ground (splash damage to any castle within the blast radius, falling off with distance, including your own). Shots that leave the field do nothing. Firing nearly straight up or too weakly can land on your own castle.
- The game lasts 40 turns (20 each); then the castle with more HP wins, equal HP is a draw.
- Use the feedback from your last shot ("short" = landed before the enemy castle, "long" = past it) to correct angle and power.

Action format: {"unit": "archer|ballista|trebuchet", "move": 0, "angle_deg": 45, "power": 70, "reasoning": "short optional note"}
Reply with only one JSON object."""


def _fmt(v: float) -> str:
    return f"{v:g}" if v == int(v) else f"{v:.1f}"


def _describe_shot(shot: dict[str, Any] | None, mine: bool) -> str:
    if shot is None:
        return "none yet"
    if shot["outcome"] == "no_shot":
        return "invalid action, no shot fired"
    head = f"{shot['unit']} {_fmt(shot['angle_deg'])}deg power {_fmt(shot['power'])} wind {shot['wind']:+d}: "
    dmg = shot["damage"]
    target = "the enemy castle" if mine else "your castle"
    o = shot["outcome"]
    if o == "hit_castle":
        body = f"direct hit on {target} for {dmg['enemy']}"
    elif o == "self_hit":
        body = f"hit {'your own' if mine else 'its own'} castle for {dmg['self']}"
    elif o == "hit_wall":
        body = f"hit the wall for {dmg['wall']}"
    else:
        md = shot["miss_distance"]
        if o == "out":
            body = "flew out of bounds " + ("long" if md > 0 else "behind")
        elif md == 0:
            body = f"landed at the base of {target}"
        else:
            body = f"landed {_fmt(abs(md))} {'short of' if md < 0 else 'past'} {target}"
        splash = []
        if dmg["enemy"]:
            splash.append(f"{target} -{dmg['enemy']}")
        if dmg["self"]:
            splash.append(f"{'your own' if mine else 'its own'} castle -{dmg['self']}")
        if splash:
            body += " (splash: " + ", ".join(splash) + ")"
    return head + body


RECENT_SHOTS = 4


def _recent_shots(state: GameState, player: int) -> list[str]:
    """Your last few shots (oldest first) so a single prompt is enough to correct aim."""
    mine = [h for h in state.history if h["player"] == player and "shot" in h][-RECENT_SHOTS:]
    last = state.last_shot[player]
    if last is not None and (not mine or mine[-1]["shot"] != {k: v for k, v in last.items() if k != "trajectory"}):
        # last_shot set without a matching history entry (e.g. a hand-built state): show it too
        mine = (mine + [{"turn": state.turn - 1, "player": player, "invalid": last.get("outcome") == "no_shot",
                         "action": {"move": 0}, "shot": last}])[-RECENT_SHOTS:]
    if not mine:
        return ["Your recent shots: none yet."]
    out = ["Your recent shots (oldest first):"]
    for h in mine:
        shot = h.get("shot")
        if shot is None or h.get("invalid"):
            out.append(f"- turn {h['turn'] + 1}: invalid action, no shot fired")
            continue
        move = (h.get("action") or {}).get("move", 0)
        where = f"from x={_fmt(shot['launch_x'])}" if "launch_x" in shot else ""
        out.append(f"- turn {h['turn'] + 1} (move {move:+d} {where}): {_describe_shot(shot, True)}")
    return out


def observe(state: GameState, player: int) -> str:
    """Compact text view of the game from `player`'s point of view."""
    cfg = state.config
    me, en = state.castles[player], state.castles[1 - player]
    lo, hi = cfg.x_range[player]
    side = "LEFT" if player == 0 else "RIGHT"
    dist = abs(en["x"] - me["x"])
    toward = state.wind * direction(player)
    wind_txt = "calm" if state.wind == 0 else ("toward enemy" if toward > 0 else "toward you")
    wall = state.wall
    if wall["hp"] > 0 and wall["h"] > 0:
        wall_txt = f"Wall: x={_fmt(wall['x'])}, height {_fmt(wall['h'])}, HP {wall['hp']}."
    else:
        wall_txt = "Wall: destroyed."
    unit_lines = []
    for u, spec in cfg.units.items():
        cd = state.cooldowns[player].get(u, 0)
        status = "READY" if cd <= 0 else f"NOT READY ({cd} more turn(s))"
        unit_lines.append(
            f"- {u}: dmg {spec['damage']:g}, blast {spec['blast_radius']:g}, "
            f"cooldown {spec['cooldown']:g}; {status}"
        )
    turn_txt = f"Turn {min(state.turn + 1, cfg.max_turns)}/{cfg.max_turns}"
    if state.done:
        res = "draw" if state.winner is None else ("you won" if state.winner == player else "you lost")
        turn_txt += f" (game over: {res})"
    lines = [
        f"{turn_txt}. You are {side} (player {player}).",
        f"You: HP {me['hp']}, x={_fmt(me['x'])} (zone {_fmt(lo)}-{_fmt(hi)}). "
        f"Enemy: HP {en['hp']}, x={_fmt(en['x'])}. Distance {_fmt(dist)}.",
        wall_txt,
        f"Wind: {state.wind:+d} ({wind_txt}).",
        "Units:",
        *unit_lines,
        *_recent_shots(state, player),
        f"Enemy last shot: {_describe_shot(state.last_shot[1 - player], False)}.",
        'Reply with JSON: {"unit": str, "move": -3..3, "angle_deg": 0..90, "power": 0..100, "reasoning": str}',
    ]
    return "\n".join(lines)
