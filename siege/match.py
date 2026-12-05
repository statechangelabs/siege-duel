"""Match runner: plays one game between two players and writes its trace.

Coded against the engine contract in docs/spec.md:
  siege.engine:      new_game(seed, cfg) -> GameState, step(state, raw) -> StepResult, GameConfig
  siege.observation: observe(state, player) -> str, SYSTEM_PROMPT
  siege.players:     make_player(spec) -> Player; Player.act(state, player) -> Decision(raw, action, meta)

The engine is reached through `EngineAPI` so tests can inject a fake engine.
"""

from __future__ import annotations

import dataclasses
import functools
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from siege.traces import TRACE_VERSION, TraceWriter, read_trace

REPO_ROOT = Path(__file__).resolve().parent.parent


class GameInterrupted(Exception):
    """Raised inside play_game when the stop event is set (Ctrl-C in the runner)."""


# --------------------------------------------------------------------------- engine adapter


@dataclass
class EngineAPI:
    new_game: Callable[..., Any]
    step: Callable[[Any, Any], Any]
    observe: Callable[[Any, int], str]
    system_prompt: str = ""
    config_cls: type | None = None
    name: str = "siege.engine"


@functools.lru_cache(maxsize=1)
def default_engine() -> EngineAPI:
    from siege import engine as eng

    try:
        from siege.observation import SYSTEM_PROMPT, observe
    except ImportError:  # tolerate observe living in the engine module
        observe = eng.observe
        SYSTEM_PROMPT = getattr(eng, "SYSTEM_PROMPT", "")
    return EngineAPI(
        new_game=eng.new_game,
        step=eng.step,
        observe=observe,
        system_prompt=SYSTEM_PROMPT,
        config_cls=getattr(eng, "GameConfig", None),
    )


def to_jsonable(obj: Any) -> Any:
    """Convert engine objects (dataclasses, objects with to_dict) to plain JSON data."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if hasattr(obj, "to_dict"):
        return to_jsonable(obj.to_dict())
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj))
    return str(obj)


def config_dict(engine: EngineAPI, cfg: Any) -> dict | None:
    if cfg is None and engine.config_cls is not None:
        try:
            cfg = engine.config_cls()
        except Exception:
            cfg = None
    return to_jsonable(cfg) if cfg is not None else None


def config_from_dict(engine: EngineAPI, d: dict | None) -> Any:
    if d is None or engine.config_cls is None:
        return None
    if hasattr(engine.config_cls, "from_dict"):
        return engine.config_cls.from_dict(d)
    return engine.config_cls(**d)


@functools.lru_cache(maxsize=1)
def git_info() -> dict:
    def run(*args):
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10)

    try:
        sha = run("rev-parse", "HEAD").stdout.strip() or None
        dirty = bool(run("status", "--porcelain", "--untracked-files=no").stdout.strip())
    except Exception:
        sha, dirty = None, None
    return {"git_sha": sha, "git_dirty": dirty}


# --------------------------------------------------------------------------- records


@dataclass
class GameRecord:
    seed: int
    swap: int
    players: list[str]  # labels, index = side
    specs: list[str]
    run_id: str | None = None
    winner: int | None = None  # side, None = draw (or error)
    winner_label: str | None = None
    turns: int = 0
    hp: list[int] | None = None
    terminal_rewards: list[float] | None = None
    invalid_counts: list[int] = field(default_factory=lambda: [0, 0])
    error: str | None = None
    duration_s: float = 0.0
    trace_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _resolve_player(p: Any) -> tuple[Any, str]:
    """Accept a Player or a spec string. Returns (player, spec)."""
    if isinstance(p, str):
        from siege.players import make_player

        return make_player(p), p
    return p, getattr(p, "spec", None) or getattr(p, "name", None) or type(p).__name__


def _decision_input(dec: Any) -> Any:
    """What we hand to engine.step: the exact raw output (the engine parses it, so
    invalid / clamped bookkeeping is canonical), else the player's action dict."""
    if isinstance(dec, str) or dec is None:
        return dec
    if isinstance(dec, dict) and "raw" not in dec and "action" not in dec:
        return dec  # a bare action dict
    raw = _get(dec, "raw")
    if isinstance(raw, str) and raw.strip():
        return raw
    return _get(dec, "action")


def _shot_for_log(shot: Any, keep_trajectories: bool) -> dict | None:
    shot = to_jsonable(shot)
    if isinstance(shot, dict) and not keep_trajectories:
        shot = {k: v for k, v in shot.items() if k != "trajectory"}
    return shot


def _hp(state: Any) -> list | None:
    castles = _get(state, "castles")
    if not castles:
        return None
    return [_get(c, "hp") for c in castles]


# --------------------------------------------------------------------------- play


def play_game(
    seed: int,
    p0: Any,
    p1: Any,
    trace_path: str | Path | None = None,
    *,
    run_id: str | None = None,
    swap: int = 0,
    labels: list[str] | None = None,
    cfg: Any = None,
    keep_trajectories: bool = False,
    engine: EngineAPI | None = None,
    stop_event: threading.Event | None = None,
    max_steps: int = 1000,
    extra_header: dict | None = None,
) -> GameRecord:
    """Play one game. p0 plays side 0 (moves first), p1 side 1.

    p0/p1 are Player objects or spec strings (resolved with siege.players.make_player).
    Never raises for in-game failures: any exception (player, engine, I/O) ends the
    game and is stored in GameRecord.error and the trace's result line."""
    engine = engine or default_engine()
    (pl0, spec0), (pl1, spec1) = _resolve_player(p0), _resolve_player(p1)
    players, specs = [pl0, pl1], [spec0, spec1]
    labels = list(labels) if labels else list(specs)
    rec = GameRecord(seed=seed, swap=swap, players=labels, specs=specs, run_id=run_id,
                     trace_path=str(trace_path) if trace_path else None)
    writer = TraceWriter(trace_path) if trace_path else None
    t_start = time.perf_counter()
    state = None
    n = 0
    try:
        header = {
            "type": "header",
            "version": TRACE_VERSION,
            "run_id": run_id,
            "seed": seed,
            "swap": swap,
            "players": [
                {"side": s, "label": labels[s], "spec": specs[s], "name": getattr(players[s], "name", None)}
                for s in (0, 1)
            ],
            "sides": {"0": labels[0], "1": labels[1]},
            "engine": engine.name,
            "config": config_dict(engine, cfg),
            **git_info(),
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "keep_trajectories": keep_trajectories,
            **(extra_header or {}),
        }
        if writer:
            writer.write(header)

        state = engine.new_game(seed, cfg) if cfg is not None else engine.new_game(seed)
        while not _get(state, "done"):
            if stop_event is not None and stop_event.is_set():
                raise GameInterrupted("interrupted")
            if n >= max_steps:
                raise RuntimeError(f"game did not finish within {max_steps} steps")
            side = _get(state, "current_player")
            turn_no = _get(state, "turn")
            obs = engine.observe(state, side)
            t0 = time.perf_counter()
            dec = players[side].act(state, side)
            measured = time.perf_counter() - t0
            meta = dict(_get(dec, "meta") or {}) if not isinstance(dec, (str, type(None))) else {}

            result = engine.step(state, _decision_input(dec))
            parse = _get(result, "parse")
            invalid = bool(_get(result, "invalid"))
            if invalid:
                rec.invalid_counts[side] += 1
            raw = _get(dec, "raw") if not isinstance(dec, (str, type(None))) else dec
            lat = meta.get("latency_s")
            turn = {
                "type": "turn",
                "turn": turn_no,
                "player": side,
                "player_name": getattr(players[side], "name", labels[side]),
                "player_spec": specs[side],
                "model": meta.get("model"),
                "observation": obs,
                # earlier chat turns the player sent before this observation (LLM memory); [] for bots
                "context": meta.get("context") or [],
                "system_prompt": engine.system_prompt,
                "raw_output": raw,
                "parsed_action": to_jsonable(_get(parse, "action")),
                "action_applied": to_jsonable(_get(result, "action_applied")),
                "parse_errors": list(_get(parse, "errors") or []),
                # StepResult.warnings = parse warnings + engine ones (cooldown fallback); each costs -0.02
                "warnings": list(_get(result, "warnings", None) or _get(parse, "warnings") or []),
                "invalid": invalid,
                "shot": _shot_for_log(_get(result, "shot"), keep_trajectories),
                "reward": _get(result, "reward"),
                "hp": _hp(state),
                "wind_next": _get(state, "wind"),
                "done": bool(_get(result, "done")),
                "state_hash": _get(result, "state_hash"),
                "latency_s": lat if isinstance(lat, (int, float)) else round(measured, 4),
                "tokens": meta.get("tokens"),
                "player_error": meta.get("error"),
            }
            if writer:
                writer.write(turn)
            n += 1

        winner = _get(state, "winner")
        rec.winner = winner
        rec.winner_label = labels[winner] if winner in (0, 1) else None
        rec.turns = n
        rec.hp = _hp(state)
        rec.terminal_rewards = [0.0, 0.0] if winner not in (0, 1) else [1.0 if s == winner else -1.0 for s in (0, 1)]
    except BaseException as e:  # noqa: BLE001 - recorded, never kills the batch
        if isinstance(e, KeyboardInterrupt):
            rec.error = "interrupted"
        elif isinstance(e, GameInterrupted):
            rec.error = "interrupted"
        else:
            rec.error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=8)}"
        rec.winner = rec.winner_label = None
        rec.turns = n
        if state is not None:
            rec.hp = _hp(state)
    finally:
        rec.duration_s = round(time.perf_counter() - t_start, 3)
        if writer:
            try:
                writer.write({
                    "type": "result",
                    "winner": rec.winner,
                    "winner_label": rec.winner_label,
                    "turns": rec.turns,
                    "hp": rec.hp,
                    "terminal_rewards": rec.terminal_rewards,
                    "invalid_counts": rec.invalid_counts,
                    "duration_s": rec.duration_s,
                    "error": rec.error,
                })
            finally:
                writer.close()
    return rec


# --------------------------------------------------------------------------- replay check


@dataclass
class ReplayReport:
    path: str
    turns_checked: int = 0
    mismatches: list[str] = field(default_factory=list)
    skipped: str | None = None

    @property
    def ok(self) -> bool:
        return not self.mismatches and self.skipped is None


def replay_trace(path: str | Path, engine: EngineAPI | None = None, mode: str = "parsed") -> ReplayReport:
    """Re-execute a trace from its seed and compare every state_hash.

    mode="parsed": feed each turn's parsed (already clamped) action; invalid turns as None.
    mode="raw": feed the exact raw model output, so parsing is re-done too; then the
    per-turn reward and invalid flag must also match (clamp penalties are only visible
    when re-parsing the raw text)."""
    engine = engine or default_engine()
    tr = read_trace(path)
    rep = ReplayReport(path=str(path))
    if tr.header is None:
        rep.skipped = "no header"
        return rep
    cfg = config_from_dict(engine, tr.header.get("config"))
    state = engine.new_game(tr.header["seed"], cfg) if cfg is not None else engine.new_game(tr.header["seed"])
    for t in tr.turns:
        where = f"turn {t.get('turn')}"
        if _get(state, "turn") != t.get("turn") or _get(state, "current_player") != t.get("player"):
            rep.mismatches.append(
                f"{where}: replay is at turn {_get(state, 'turn')} player {_get(state, 'current_player')},"
                f" trace says player {t.get('player')}")
            break
        if mode == "raw" and isinstance(t.get("raw_output"), str) and t["raw_output"].strip():
            action = t["raw_output"]
        else:
            action = None if t.get("invalid") else t.get("parsed_action")
        res = engine.step(state, action)
        rep.turns_checked += 1
        got = _get(res, "state_hash")
        if got != t.get("state_hash"):
            rep.mismatches.append(f"{where}: state_hash {got} != logged {t.get('state_hash')}")
            break
        if mode == "raw":
            if _get(res, "reward") != t.get("reward"):
                rep.mismatches.append(f"{where}: reward {_get(res, 'reward')} != logged {t.get('reward')}")
            if bool(_get(res, "invalid")) != bool(t.get("invalid")):
                rep.mismatches.append(f"{where}: invalid {_get(res, 'invalid')} != logged {t.get('invalid')}")
    if not rep.mismatches and tr.result is not None and not tr.result.get("error"):
        if not _get(state, "done"):
            rep.mismatches.append("replayed game is not done but the trace has a result")
        elif _get(state, "winner") != tr.result.get("winner"):
            rep.mismatches.append(f"winner {_get(state, 'winner')} != logged {tr.result.get('winner')}")
    return rep


# --------------------------------------------------------------------------- batches


@dataclass
class GameJob:
    seed: int
    swap: int
    specs: list[str]  # index = side
    labels: list[str]

    @property
    def filename(self) -> str:
        return f"game_{self.seed}_{self.swap}.jsonl"


def player_labels(p0_spec: str, p1_spec: str) -> tuple[str, str]:
    """Stats identity of the --p0 / --p1 players. Mirror matches get suffixes."""
    if p0_spec == p1_spec:
        return f"{p0_spec}#a", f"{p1_spec}#b"
    return p0_spec, p1_spec


def plan_games(p0_spec: str, p1_spec: str, games: int, seed: int, swap_sides: bool) -> list[GameJob]:
    la, lb = player_labels(p0_spec, p1_spec)
    jobs = []
    for s in range(seed, seed + games):
        jobs.append(GameJob(s, 0, [p0_spec, p1_spec], [la, lb]))
        if swap_sides:
            jobs.append(GameJob(s, 1, [p1_spec, p0_spec], [lb, la]))
    return jobs


def run_batch(
    jobs: list[GameJob],
    run_dir: str | Path,
    *,
    run_id: str,
    concurrency: int = 1,
    make_player: Callable[[str], Any] | None = None,
    engine: EngineAPI | None = None,
    cfg: Any = None,
    keep_trajectories: bool = False,
    stop_event: threading.Event | None = None,
    on_done: Callable[[GameJob, GameRecord], None] | None = None,
) -> list[GameRecord]:
    """Play jobs on a thread pool (players do network I/O). Each game gets fresh
    player instances. Exceptions are captured per game. If the stop event is set
    (the CLI sets it on Ctrl-C), queued games are cancelled and running games stop
    after their current turn with error="interrupted"."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    if make_player is None:
        from siege.players import make_player as _mp

        make_player = _mp
    stop_event = stop_event or threading.Event()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    def one(job: GameJob) -> GameRecord:
        path = run_dir / job.filename
        if stop_event.is_set():
            return GameRecord(job.seed, job.swap, job.labels, job.specs, run_id=run_id, error="interrupted")
        try:
            players = [make_player(job.specs[0]), make_player(job.specs[1])]
        except Exception as e:  # bad spec, missing key, ...: record it in a trace like any game error
            class _Broken:
                name = "unavailable"

                def act(self, state, player, _e=e):
                    raise _e

            players = [_Broken(), _Broken()]
        for p, spec in zip(players, job.specs):
            try:
                p.spec = spec
            except Exception:
                pass
        return play_game(job.seed, players[0], players[1], path, run_id=run_id, swap=job.swap,
                         labels=job.labels, cfg=cfg, keep_trajectories=keep_trajectories,
                         engine=engine, stop_event=stop_event)

    records: list[GameRecord] = []
    ex = ThreadPoolExecutor(max_workers=max(1, concurrency), thread_name_prefix="game")
    futures = {ex.submit(one, j): j for j in jobs}
    try:
        for fut in as_completed(futures):
            job = futures[fut]
            try:
                rec = fut.result()
            except BaseException as e:  # play_game doesn't raise; belt and braces
                rec = GameRecord(job.seed, job.swap, job.labels, job.specs, run_id=run_id, error=repr(e))
            records.append(rec)
            if on_done:
                on_done(job, rec)
    except KeyboardInterrupt:
        stop_event.set()
        ex.shutdown(wait=False, cancel_futures=True)
        running = [f for f in futures if not f.done()]
        if running:
            import sys

            print(f"\ninterrupted: waiting for {len(running)} running game(s) to stop after their current"
                  " turn (Ctrl-C again to abandon them)", file=sys.stderr, flush=True)
            try:
                for fut in as_completed(running):
                    if not fut.cancelled() and fut.exception() is None:
                        records.append(fut.result())
            except KeyboardInterrupt:
                pass
        raise
    ex.shutdown(wait=True)
    return records
