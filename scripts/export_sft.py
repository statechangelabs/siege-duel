"""Export game traces as training data.

    uv run python scripts/export_sft.py traces/<run_id> [more dirs/files] --out data/sft/<name>.jsonl \
        [--who winner|all|<player spec or label>] [--min-reward X] [--format sft|rl] [--gamma 0.95]

--format sft (default): chat-format JSONL, one example per valid turn:
    {"messages": [system, user=observation, assistant=canonical JSON action (+reasoning)],
     "meta": {run, seed, swap, turn, player, player_spec, label, reward, won, file}}
  Invalid (unparseable) turns are always excluded. Default --who winner: only the
  winning player's turns (draws and errored/incomplete games contribute nothing).

--format rl: one record per turn, invalid turns included (they carry the -0.1 penalty):
    {"prompt": [system, user], "completion": raw model output,
     "canonical_completion": canonical action JSON or null, "reward": per-turn shaping reward,
     "terminal_reward": +1/-1/0 for that player, "return_to_go": discounted return from this
     turn over the player's own turns (terminal reward added at its last turn), "gamma", "invalid", "meta"}
  Default --who all.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from siege.traces import Trace, iter_traces  # noqa: E402

ACTION_KEYS = ("unit", "move", "angle_deg", "power")


def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return x
    x = round(float(x), 1)
    return int(x) if x.is_integer() else x


def canonical_action(action: dict | None, reasoning: str = "keep") -> str | None:
    """Stable JSON for an action: fixed key order, integral numbers as ints."""
    if not action:
        return None
    out = {k: _num(action[k]) for k in ACTION_KEYS if k in action}
    text = action.get("reasoning")
    if text and reasoning != "drop":
        if reasoning == "first":
            out = {"reasoning": text, **out}
        else:
            out["reasoning"] = text
    return json.dumps(out, ensure_ascii=False)


def _fallback_system_prompt() -> str:
    try:
        from siege.observation import SYSTEM_PROMPT

        return SYSTEM_PROMPT
    except Exception:
        return ""


def selected(tr: Trace, side: int, who: str) -> bool:
    if who == "all":
        return True
    if who == "winner":
        return tr.result is not None and tr.result.get("winner") == side
    label, spec = tr.label(side), tr.spec(side)
    return who in (label, spec)


def _meta(tr: Trace, t: dict, won: bool | None) -> dict:
    h = tr.header or {}
    side = t.get("player")
    return {"run": h.get("run_id"), "seed": h.get("seed"), "swap": h.get("swap"), "turn": t.get("turn"),
            "player": side, "player_spec": tr.spec(side), "label": tr.label(side),
            "reward": t.get("reward"), "won": won, "file": tr.path.name}


def _won(tr: Trace, side: int) -> bool | None:
    w = tr.result.get("winner") if tr.result else None
    return None if w is None else (w == side)  # None = draw


def sft_examples(traces, who: str = "winner", min_reward: float | None = None, reasoning: str = "keep"):
    fallback = None
    for tr in traces:
        if not tr.complete:
            continue
        for t in tr.turns:
            side = t.get("player")
            if t.get("invalid") or not selected(tr, side, who):
                continue
            if min_reward is not None and (t.get("reward") is None or t["reward"] < min_reward):
                continue
            action = t.get("action_applied") or t.get("parsed_action")
            if action and t.get("parsed_action") and "reasoning" not in action:
                action = {**action, "reasoning": t["parsed_action"].get("reasoning")}
            content = canonical_action(action, reasoning)
            if content is None:
                continue
            sp = t.get("system_prompt")
            if not sp:
                fallback = _fallback_system_prompt() if fallback is None else fallback
                sp = fallback
            yield {
                "messages": [
                    {"role": "system", "content": sp},
                    *(t.get("context") or []),
                    {"role": "user", "content": t.get("observation") or ""},
                    {"role": "assistant", "content": content},
                ],
                "meta": _meta(tr, t, _won(tr, side)),
            }


def rl_records(traces, who: str = "all", min_reward: float | None = None, gamma: float = 0.95,
               reasoning: str = "keep"):
    fallback = None
    for tr in traces:
        if not tr.complete:
            continue
        terminal = tr.result.get("terminal_rewards") or [0.0, 0.0]
        for side in (0, 1):
            if not selected(tr, side, who):
                continue
            turns = sorted((t for t in tr.turns if t.get("player") == side), key=lambda t: t.get("turn") or 0)
            rtg = [0.0] * len(turns)
            g = 0.0
            for i in range(len(turns) - 1, -1, -1):
                r = float(turns[i].get("reward") or 0.0)
                if i == len(turns) - 1:
                    r += float(terminal[side])
                g = r + gamma * g
                rtg[i] = round(g, 6)
            for t, g in zip(turns, rtg):
                if min_reward is not None and (t.get("reward") is None or t["reward"] < min_reward):
                    continue
                sp = t.get("system_prompt")
                if not sp:
                    fallback = _fallback_system_prompt() if fallback is None else fallback
                    sp = fallback
                action = None if t.get("invalid") else (t.get("action_applied") or t.get("parsed_action"))
                if action and t.get("parsed_action") and "reasoning" not in action:
                    action = {**action, "reasoning": t["parsed_action"].get("reasoning")}
                yield {
                    "prompt": [{"role": "system", "content": sp},
                               *(t.get("context") or []),
                               {"role": "user", "content": t.get("observation") or ""}],
                    "completion": t.get("raw_output") or "",
                    "canonical_completion": canonical_action(action, reasoning),
                    "reward": t.get("reward"),
                    "terminal_reward": terminal[side],
                    "return_to_go": g,
                    "gamma": gamma,
                    "invalid": bool(t.get("invalid")),
                    "meta": _meta(tr, t, _won(tr, side)),
                }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="run dirs (traces/<run_id>) or game_*.jsonl files")
    ap.add_argument("--out", required=True, help="output JSONL, e.g. data/sft/<name>.jsonl")
    ap.add_argument("--format", choices=["sft", "rl"], default="sft")
    ap.add_argument("--who", default=None,
                    help="winner (sft default), all (rl default), or a player spec/label like claude")
    ap.add_argument("--min-reward", type=float, default=None, help="keep turns with per-turn reward >= X")
    ap.add_argument("--gamma", type=float, default=0.95, help="discount for return_to_go (rl)")
    ap.add_argument("--reasoning", choices=["keep", "first", "drop"], default="keep",
                    help="reasoning in the target JSON: keep (last key), first, or drop")
    args = ap.parse_args(argv)

    traces = list(iter_traces(args.paths))
    skipped = sum(1 for t in traces if not t.complete)
    if args.format == "sft":
        rows = sft_examples(traces, args.who or "winner", args.min_reward, args.reasoning)
    else:
        rows = rl_records(traces, args.who or "all", args.min_reward, args.gamma, args.reasoning)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    print(f"wrote {n} {args.format} records from {len(traces)} games ({skipped} errored/incomplete skipped) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
