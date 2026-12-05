"""Game traces: JSONL writer/reader and run summaries computed from trace files.

One file per game (see docs/spec.md, "Traces"):

    line 1      {"type": "header", ...}
    lines 2..n  {"type": "turn", ...}     one per turn
    last line   {"type": "result", ...}   absent if the process died mid-game

Every statistic in a run summary is recomputed from these files, never from
in-memory state, so `scripts/summarize.py` and `scripts/run_matches.py` agree.
"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

TRACE_VERSION = 1


# --------------------------------------------------------------------------- writing


class TraceWriter:
    """Append-only JSONL writer. Each record is flushed immediately so a crash or
    Ctrl-C leaves a readable (if incomplete) trace."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "w", encoding="utf-8")
        self._lock = threading.Lock()

    def write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=_json_default)
        with self._lock:
            self._fh.write(line + "\n")
            self._fh.flush()

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()

    def __enter__(self) -> "TraceWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(obj)
    if isinstance(obj, (set, tuple)):
        return list(obj)
    return str(obj)


# --------------------------------------------------------------------------- reading


@dataclass
class Trace:
    path: Path
    header: dict | None = None
    turns: list[dict] = field(default_factory=list)
    result: dict | None = None
    bad_lines: int = 0

    @property
    def complete(self) -> bool:
        """Finished normally: has a result line without an error."""
        return self.result is not None and not self.result.get("error")

    @property
    def error(self) -> str | None:
        if self.result is None:
            return "incomplete trace (no result line)"
        return self.result.get("error")

    def label(self, side: int) -> str:
        """Stable identity of the player on `side` (used for stats)."""
        p = (self.header or {}).get("players") or []
        if side < len(p):
            return p[side].get("label") or p[side].get("spec") or f"P{side}"
        return f"P{side}"

    def spec(self, side: int) -> str:
        p = (self.header or {}).get("players") or []
        if side < len(p):
            return p[side].get("spec") or p[side].get("label") or f"P{side}"
        return f"P{side}"


def read_trace(path: str | os.PathLike) -> Trace:
    tr = Trace(path=Path(path))
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                tr.bad_lines += 1  # e.g. a half-written last line after a hard kill
                continue
            kind = rec.get("type")
            if kind == "header":
                tr.header = rec
            elif kind == "turn":
                tr.turns.append(rec)
            elif kind == "result":
                tr.result = rec
    return tr


def trace_files(paths: str | os.PathLike | Iterable[str | os.PathLike]) -> list[Path]:
    """Expand run directories and/or files into a sorted list of game_*.jsonl files."""
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            out.extend(sorted(p.glob("game_*.jsonl")))
        elif p.is_file():
            out.append(p)
        else:
            raise FileNotFoundError(p)
    return out


def iter_traces(paths) -> Iterator[Trace]:
    for f in trace_files(paths):
        yield read_trace(f)


# --------------------------------------------------------------------------- stats helpers


def token_counts(tokens: Any) -> tuple[int, int]:
    """Normalize a Decision.meta['tokens'] value to (input, output).

    Accepts an int (counted as output), or a dict using any of the usual key names."""
    if tokens is None:
        return 0, 0
    if isinstance(tokens, bool):
        return 0, 0
    if isinstance(tokens, (int, float)):
        return 0, int(tokens)
    if isinstance(tokens, dict):
        def pick(*keys):
            for k in keys:
                v = tokens.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return int(v)
            return None

        inp = pick("input", "input_tokens", "prompt_tokens", "prompt") or 0
        out = pick("output", "output_tokens", "completion_tokens", "completion")
        if out is None:
            total = pick("total", "total_tokens")
            out = (total - inp) if total is not None else 0
        return inp, out
    return 0, 0


def shot_fired(shot: dict | None) -> bool:
    return bool(shot) and shot.get("outcome") not in (None, "no_shot")


def _rate(num: float, den: float) -> float | None:
    return (num / den) if den else None


class _PlayerAcc:
    def __init__(self, label: str, spec: str):
        self.label, self.spec = label, spec
        self.games = self.wins = self.losses = self.draws = 0
        self.games_as_p0 = self.wins_as_p0 = 0
        self.game_turns = 0  # sum of total game length over completed games
        self.turns = self.invalid = self.warned = 0
        self.shots = self.direct_hits = 0
        self.damage_enemy = self.damage_self = self.damage_wall = 0
        self.latency_sum = 0.0
        self.latency_n = 0
        self.tokens_in = self.tokens_out = 0
        self.reward_sum = 0.0
        self.player_errors = 0

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "spec": self.spec,
            "games": self.games,
            "wins": self.wins,
            "losses": self.losses,
            "draws": self.draws,
            "win_rate": _rate(self.wins, self.games),
            "games_as_p0": self.games_as_p0,
            "wins_as_p0": self.wins_as_p0,
            "avg_game_turns": _rate(self.game_turns, self.games),
            "turns": self.turns,
            "invalid_turns": self.invalid,
            "invalid_rate": _rate(self.invalid, self.turns),
            "warned_turns": self.warned,
            "warning_rate": _rate(self.warned, self.turns),
            "shots": self.shots,
            "damage_dealt": self.damage_enemy,
            "self_damage": self.damage_self,
            "wall_damage": self.damage_wall,
            "avg_damage_per_shot": _rate(self.damage_enemy, self.shots),
            "direct_hits": self.direct_hits,
            "direct_hit_rate": _rate(self.direct_hits, self.shots),
            "avg_latency_s": _rate(self.latency_sum, self.latency_n),
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "tokens_total": self.tokens_in + self.tokens_out,
            "avg_turn_reward": _rate(self.reward_sum, self.turns),
            "player_errors": self.player_errors,
        }


def summarize_traces(paths, run_id: str | None = None) -> dict:
    """Compute the run summary from trace files (directories or files).

    Game outcomes (wins/draws/losses, avg turns) count only complete games.
    Per-turn stats (invalid rate, damage, latency, tokens) count every logged turn,
    including turns from games that later errored or were interrupted."""
    players: dict[str, _PlayerAcc] = {}
    games: list[dict] = []
    side_wins = {"0": 0, "1": 0, "draw": 0}
    n_complete = 0
    total_turns = 0
    run_ids: set[str] = set()

    for tr in iter_traces(paths):
        h = tr.header or {}
        if h.get("run_id"):
            run_ids.add(h["run_id"])
        accs = []
        for side in (0, 1):
            lab = tr.label(side)
            if lab not in players:
                players[lab] = _PlayerAcc(lab, tr.spec(side))
            accs.append(players[lab])

        for t in tr.turns:
            a = accs[t.get("player", 0)]
            a.turns += 1
            if t.get("invalid"):
                a.invalid += 1
            if t.get("warnings"):
                a.warned += 1
            if t.get("player_error"):
                a.player_errors += 1
            shot = t.get("shot")
            if shot_fired(shot):
                a.shots += 1
                dmg = shot.get("damage") or {}
                a.damage_enemy += int(dmg.get("enemy") or 0)
                a.damage_self += int(dmg.get("self") or 0)
                a.damage_wall += int(dmg.get("wall") or 0)
                if shot.get("outcome") == "hit_castle":
                    a.direct_hits += 1
            lat = t.get("latency_s")
            if isinstance(lat, (int, float)) and math.isfinite(lat):
                a.latency_sum += float(lat)
                a.latency_n += 1
            ti, to = token_counts(t.get("tokens"))
            a.tokens_in += ti
            a.tokens_out += to
            r = t.get("reward")
            if isinstance(r, (int, float)):
                a.reward_sum += float(r)

        res = tr.result or {}
        winner = res.get("winner")
        games.append({
            "file": tr.path.name,
            "seed": h.get("seed"),
            "swap": h.get("swap"),
            "p0": tr.label(0),
            "p1": tr.label(1),
            "winner_side": winner,
            "winner": tr.label(winner) if winner in (0, 1) else None,
            "turns": res.get("turns", len(tr.turns)),
            "hp": res.get("hp"),
            "error": tr.error,
        })
        if not tr.complete:
            continue
        n_complete += 1
        turns = int(res.get("turns") or len(tr.turns))
        total_turns += turns
        side_wins[str(winner) if winner in (0, 1) else "draw"] += 1
        for side, a in enumerate(accs):
            a.games += 1
            a.game_turns += turns
            if side == 0:
                a.games_as_p0 += 1
            if winner is None:
                a.draws += 1
            elif winner == side:
                a.wins += 1
                if side == 0:
                    a.wins_as_p0 += 1
            else:
                a.losses += 1
        if accs[0] is accs[1]:
            # Same label on both sides (shouldn't happen: run_matches disambiguates
            # mirror matches). Undo the double count of games.
            a = accs[0]
            a.games -= 1
            a.game_turns -= turns

    return {
        "run_id": run_id or (sorted(run_ids)[0] if len(run_ids) == 1 else sorted(run_ids)),
        "n_games": len(games),
        "n_complete": n_complete,
        "n_errors": len(games) - n_complete,
        "avg_turns": _rate(total_turns, n_complete),
        "draws": side_wins["draw"],
        "side_wins": side_wins,
        "players": {k: v.to_dict() for k, v in players.items()},
        "games": games,
    }


def write_summary(summary: dict, path: str | os.PathLike) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def _num(x: float | None, fmt: str = "{:.2f}") -> str:
    return "-" if x is None else fmt.format(x)


def format_summary(summary: dict) -> str:
    cols = ["player", "games", "W", "D", "L", "win%", "avg turns", "invalid%", "warn%",
            "dmg/shot", "direct%", "latency s", "tokens"]
    rows = []
    for p in summary["players"].values():
        rows.append([
            p["label"], str(p["games"]), str(p["wins"]), str(p["draws"]), str(p["losses"]),
            _pct(p["win_rate"]), _num(p["avg_game_turns"], "{:.1f}"), _pct(p["invalid_rate"]),
            _pct(p["warning_rate"]), _num(p["avg_damage_per_shot"]), _pct(p["direct_hit_rate"]),
            _num(p["avg_latency_s"]), str(p["tokens_total"]),
        ])
    widths = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]

    def fmt(r):
        return "  ".join(v.ljust(w) if i == 0 else v.rjust(w) for i, (v, w) in enumerate(zip(r, widths)))

    sw = summary["side_wins"]
    lines = [
        f"run {summary['run_id']}: {summary['n_complete']}/{summary['n_games']} games complete"
        f" ({summary['n_errors']} errored/incomplete), draws {summary['draws']},"
        f" avg turns {_num(summary['avg_turns'], '{:.1f}')},"
        f" side wins P0={sw['0']} P1={sw['1']}",
        fmt(cols),
        fmt(["-" * w for w in widths]),
        *(fmt(r) for r in rows),
    ]
    errs = [g for g in summary["games"] if g["error"]]
    for g in errs[:10]:
        lines.append(f"  ! {g['file']}: {g['error'].splitlines()[0][:160]}")
    if len(errs) > 10:
        lines.append(f"  ! ... {len(errs) - 10} more")
    return "\n".join(lines)
