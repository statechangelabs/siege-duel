"""Browser UI server: a human plays siege-duel against any AI player.

Run with `uv run python -m siege.server` and open http://127.0.0.1:8010
(override with the HOST / PORT environment variables).

Games live in memory. Every game is also logged as a JSONL trace under
`traces/web/game_<id>.jsonl` (format: docs/spec.md, "Traces"); the human's
player name is "human". Set SIEGE_TRACES_DIR to log somewhere else.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import secrets
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .engine import GameState, apply_move, legal_units, new_game, simulate_shot, step
from .match import git_info
from .observation import SYSTEM_PROMPT, observe
from .players import Decision, HumanPlayer, make_player
from .players.gemma import PLAY_TEMPERATURE
from .traces import TRACE_VERSION, TraceWriter

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "static"
PREVIEW_FRACTION = 0.35  # the aiming guide shows only the first part of the arc

OPPONENTS: dict[str, str] = {
    "gemma": "Gemma E4B",
    "gemma:e4b": "Gemma E4B",
    "gemma:e2b": "Gemma E2B",
    "claude": "Claude Sonnet",
    "heuristic": "Heuristic bot",
    "heuristic:noisy": "Heuristic bot (noisy)",
    "random": "Random bot",
}


def traces_dir() -> Path:
    return Path(os.environ.get("SIEGE_TRACES_DIR", str(ROOT / "traces" / "web")))


# --------------------------------------------------------------------------- players

# per-spec constructor kwargs for interactive play
PLAYER_KWARGS: dict[str, dict[str, Any]] = {
    # steadier play against humans; fail fast so the UI can show "retry"
    "gemma": {"temperature": PLAY_TEMPERATURE, "max_retries": 1},
    "claude": {"max_retries": 1},
}


def make_opponent(spec: str, seed: int) -> Any:
    """Build the AI player with siege.players.make_player.

    Raises ValueError with a readable message for specs that cannot be built.
    """
    kind = spec.split(":", 1)[0].lower()
    if kind == "human":
        raise ValueError("the opponent must be an AI player")
    kwargs = dict(PLAYER_KWARGS.get(kind, {}))
    if kind == "random" and ":" not in spec:
        kwargs["seed"] = seed
    if kind == "heuristic":
        kwargs["seed"] = seed
    try:
        return make_player(spec, **kwargs)
    except Exception as e:  # noqa: BLE001 - surface any construction error to the UI
        raise ValueError(f"cannot create opponent {spec!r}: {e}") from e


# --------------------------------------------------------------------------- games


@dataclass
class Game:
    id: str
    state: GameState
    human_side: int
    opponent_spec: str
    opponent: Any
    trace: TraceWriter
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    log: list[dict[str, Any]] = field(default_factory=list)
    invalid_counts: list[int] = field(default_factory=lambda: [0, 0])
    started: float = field(default_factory=time.perf_counter)
    closed: bool = False

    @property
    def ai_side(self) -> int:
        return 1 - self.human_side

    @property
    def opponent_label(self) -> str:
        return OPPONENTS.get(self.opponent_spec, self.opponent_spec)

    def spec(self, side: int) -> str:
        return "human" if side == self.human_side else self.opponent_spec

    def player_name(self, side: int) -> str:
        if side == self.human_side:
            return "human"
        return str(getattr(self.opponent, "name", self.opponent_spec))

    def finish(self, error: str | None = None) -> None:
        """Write the result line (match.py format) and close the trace."""
        if self.closed:
            return
        self.closed = True
        s = self.state
        winner = s.winner if error is None else None
        rewards = None
        if error is None:
            rewards = [0.0, 0.0] if winner not in (0, 1) else [1.0 if p == winner else -1.0 for p in (0, 1)]
        try:
            self.trace.write(
                {
                    "type": "result",
                    "winner": winner,
                    "winner_label": self.spec(winner) if winner in (0, 1) else None,
                    "turns": s.turn,
                    "hp": [c["hp"] for c in s.castles],
                    "terminal_rewards": rewards,
                    "invalid_counts": list(self.invalid_counts),
                    "duration_s": round(time.perf_counter() - self.started, 3),
                    "error": error,
                }
            )
        finally:
            self.trace.close()


GAMES: dict[str, Game] = {}
MAX_GAMES = 200  # oldest games are dropped (their traces end with error "abandoned")


def units_table(state: GameState, player: int) -> list[dict[str, Any]]:
    legal = set(legal_units(state, player))
    return [
        {
            "id": u,
            "damage": spec["damage"],
            "blast_radius": spec["blast_radius"],
            "speed_mult": spec["speed_mult"],
            "wind_factor": spec["wind_factor"],
            "cooldown": spec["cooldown"],
            "turns_left": state.cooldowns[player].get(u, 0),
            "ready": u in legal,
        }
        for u, spec in state.config.units.items()
    ]


def game_view(g: Game) -> dict[str, Any]:
    s = g.state
    return {
        "game_id": g.id,
        "human_side": g.human_side,
        "opponent": g.opponent_spec,
        "opponent_label": g.opponent_label,
        "state": s.to_dict(include_history=False),
        "observation": observe(s, g.human_side),
        "units": units_table(s, g.human_side),
        "your_turn": (not s.done) and s.current_player == g.human_side,
        "done": s.done,
        "winner": s.winner,
        "turn": s.turn,
        "max_turns": s.config.max_turns,
        "log": g.log,
    }


def shot_line(who: str, shot: dict[str, Any], invalid: bool) -> str:
    """One log line per shot, e.g. "You: trebuchet hit the wall for 30"."""
    if invalid or shot["outcome"] == "no_shot":
        return f"{who}: invalid action, turn skipped"
    unit, o, dmg = shot["unit"], shot["outcome"], shot["damage"]
    if o == "hit_castle":
        txt = f"{unit} hit the enemy castle for {dmg['enemy']}"
    elif o == "self_hit":
        txt = f"{unit} hit its own castle for {dmg['self']}"
    elif o == "hit_wall":
        txt = f"{unit} hit the wall for {dmg['wall']}"
    elif o == "out":
        txt = f"{unit} flew out of bounds"
    else:
        md = shot["miss_distance"] or 0.0
        txt = f"{unit} landed at the enemy castle" if md == 0 else (
            f"{unit} landed {abs(md):.0f} {'short' if md < 0 else 'long'}")
        extra = []
        if dmg["enemy"]:
            extra.append(f"splash {dmg['enemy']}")
        if dmg["self"]:
            extra.append(f"self-damage {dmg['self']}")
        if extra:
            txt += " (" + ", ".join(extra) + ")"
    return f"{who}: {txt}"


def apply_turn(g: Game, decision: Decision, measured_s: float) -> dict[str, Any]:
    """Step the engine with a Decision and log the turn (same record as match.play_game)."""
    s = g.state
    side = s.current_player
    obs = observe(s, side)
    turn_no = s.turn
    meta = dict(decision.meta or {})
    # like the batch runner: the engine parses the exact raw output when there is one
    action_input: Any = decision.raw if (decision.raw or "").strip() else decision.action
    res = step(s, action_input)
    if res.invalid:
        g.invalid_counts[side] += 1
    lat = meta.get("latency_s")
    g.trace.write(
        {
            "type": "turn",
            "turn": turn_no,
            "player": side,
            "player_name": g.player_name(side),
            "player_spec": g.spec(side),
            "model": meta.get("model"),
            "observation": obs,
            "system_prompt": None if side == g.human_side else SYSTEM_PROMPT,
            "raw_output": decision.raw,
            "parsed_action": res.parse.action.to_dict() if res.parse.action else None,
            "action_applied": res.action_applied,
            "parse_errors": list(res.parse.errors),
            "warnings": list(res.warnings),
            "invalid": res.invalid,
            "shot": {k: v for k, v in res.shot.items() if k != "trajectory"},
            "reward": res.reward,
            "hp": [c["hp"] for c in s.castles],
            "wind_next": s.wind,
            "done": res.done,
            "state_hash": res.state_hash,
            "latency_s": lat if isinstance(lat, (int, float)) else round(measured_s, 4),
            "tokens": meta.get("tokens"),
            "player_error": meta.get("error"),
        }
    )
    if res.done:
        g.finish()
    who = "You" if side == g.human_side else g.opponent_label
    line = shot_line(who, res.shot, res.invalid)
    g.log.append({"turn": turn_no, "player": side, "text": line})
    return {"result": res.to_dict(), "log_line": line}


# --------------------------------------------------------------------------- API


class NewGame(BaseModel):
    seed: int | None = None
    opponent: str = "heuristic:noisy"
    human_side: int = Field(0, ge=0, le=1)


class HumanAction(BaseModel):
    unit: str = "archer"
    move: int = 0
    angle_deg: float = 45.0
    power: float = 50.0


class PreviewReq(HumanAction):
    game_id: str | None = None


app = FastAPI(title="siege-duel")


def _get(game_id: str) -> Game:
    g = GAMES.get(game_id)
    if g is None:
        raise HTTPException(404, f"no game {game_id!r}")
    return g


@app.get("/api/opponents")
def list_opponents() -> dict[str, Any]:
    return {"opponents": [{"spec": k, "label": v} for k, v in OPPONENTS.items() if k != "gemma:e4b"]}


@app.post("/api/games")
def create_game(req: NewGame) -> dict[str, Any]:
    seed = req.seed if req.seed is not None else random.SystemRandom().randint(0, 2**31 - 1)
    spec = req.opponent.strip()
    try:
        opponent = make_opponent(spec, seed)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    gid = secrets.token_hex(4)
    state = new_game(seed)
    trace = TraceWriter(traces_dir() / f"game_{gid}.jsonl")
    g = Game(gid, state, req.human_side, spec, opponent, trace)
    specs = [g.spec(0), g.spec(1)]
    trace.write(
        {
            "type": "header",
            "version": TRACE_VERSION,
            "run_id": "web",
            "seed": seed,
            "swap": 0,
            "players": [
                {"side": s, "label": specs[s], "spec": specs[s], "name": g.player_name(s)} for s in (0, 1)
            ],
            "sides": {"0": specs[0], "1": specs[1]},
            "engine": "siege.engine",
            "config": state.config.to_dict(),
            **git_info(),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "keep_trajectories": False,
            "game_id": gid,
            "human_side": req.human_side,
            "source": "web",
        }
    )
    while len(GAMES) >= MAX_GAMES:
        old = GAMES.pop(next(iter(GAMES)))
        old.finish(error="abandoned")
    GAMES[gid] = g
    return game_view(g)


@app.get("/api/games/{game_id}")
def get_game(game_id: str) -> dict[str, Any]:
    return game_view(_get(game_id))


@app.post("/api/games/{game_id}/action")
async def human_action(game_id: str, act: HumanAction) -> dict[str, Any]:
    g = _get(game_id)
    async with g.lock:
        if g.state.done:
            raise HTTPException(409, "game is over")
        if g.state.current_player != g.human_side:
            raise HTTPException(409, "it is not your turn")
        out = apply_turn(g, HumanPlayer.decide(act.model_dump()), 0.0)
        return {**out, **game_view(g)}


@app.post("/api/games/{game_id}/ai_turn")
async def ai_turn(game_id: str) -> Any:
    g = _get(game_id)
    async with g.lock:
        s = g.state
        if s.done:
            raise HTTPException(409, "game is over")
        if s.current_player != g.ai_side:
            raise HTTPException(409, "it is not the AI's turn")
        t0 = time.perf_counter()
        try:
            # the model call may take seconds: keep the event loop free
            decision = await asyncio.to_thread(g.opponent.act, s.copy(), g.ai_side)
        except Exception as e:  # noqa: BLE001 - model server down, API errors, ...
            return JSONResponse(
                status_code=502,
                content={
                    "detail": f"{g.opponent_label} failed: {type(e).__name__}: {e}",
                    "trace": traceback.format_exc(limit=3),
                },
            )
        measured = time.perf_counter() - t0
        meta = dict(decision.meta or {})
        if meta.get("error") and not (decision.raw or "").strip():
            # no model output at all (server down, timeout): don't burn the AI's turn, let the user retry
            return JSONResponse(
                status_code=502,
                content={"detail": f"{g.opponent_label} failed: {meta['error']}", "meta": _jsonable(meta)},
            )
        out = apply_turn(g, decision, measured)
        res = out["result"]
        applied = res["action_applied"] or {}
        reasoning = applied.get("reasoning")
        if reasoning is None and isinstance(decision.action, dict):
            reasoning = decision.action.get("reasoning")
        ai = {
            "raw": decision.raw,
            "action": decision.action,
            "reasoning": reasoning,
            "meta": _jsonable(meta),
            "latency_s": round(measured, 3),
            "invalid": res["invalid"],
            "parse_errors": res["parse"]["errors"],
            "warnings": res["warnings"],
        }
        return {**out, "ai": ai, **game_view(g)}


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str))


def _preview(g: Game, req: HumanAction) -> dict[str, Any]:
    s = g.state.copy()
    side = g.human_side
    move = int(max(-3, min(3, req.move)))
    apply_move(s, side, move)
    unit = req.unit if req.unit in s.config.units else "archer"
    angle = max(0.0, min(90.0, float(req.angle_deg)))
    power = max(0.0, min(100.0, float(req.power)))
    shot = simulate_shot(s, side, unit, angle, power)  # uses the current wind
    pts = shot["trajectory"]
    n = max(2, math.ceil(len(pts) * PREVIEW_FRACTION))
    # only the start of the arc: an aiming guide, not a solution
    return {"launch_x": s.castles[side]["x"], "points": pts[:n], "fraction": PREVIEW_FRACTION}


@app.post("/api/preview")
def preview(req: PreviewReq) -> dict[str, Any]:
    if not req.game_id:
        raise HTTPException(400, "game_id is required")
    return _preview(_get(req.game_id), req)


@app.post("/api/games/{game_id}/preview")
def preview_game(game_id: str, req: HumanAction) -> dict[str, Any]:
    return _preview(_get(game_id), req)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8010"))
    print(f"siege-duel UI on http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
