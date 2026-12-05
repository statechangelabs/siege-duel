"""Play a batch of siege-duel games and log traces.

    uv run python scripts/run_matches.py --p0 gemma --p1 claude --games 20 --seed 1000 \
        --swap-sides --run-id NAME --concurrency 4

Seeds seed..seed+games-1. --swap-sides plays each seed twice with sides swapped
(P0 moves first). Writes traces/<run_id>/game_<seed>_<swap>.jsonl and
traces/<run_id>/summary.json (recomputed from the JSONL files), then prints a table.
Ctrl-C stops scheduling, lets running games end after their current turn and still
writes the partial summary. --resume skips games that already finished cleanly.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from siege.match import plan_games, run_batch  # noqa: E402
from siege.traces import format_summary, read_trace, summarize_traces, write_summary  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--p0", required=True, help="player spec for side 0 (e.g. heuristic, claude, gemma:e2b)")
    ap.add_argument("--p1", required=True, help="player spec for side 1")
    ap.add_argument("--games", type=int, default=10, help="number of seeds")
    ap.add_argument("--seed", type=int, default=1000, help="first seed")
    ap.add_argument("--swap-sides", action="store_true", help="also play every seed with sides swapped")
    ap.add_argument("--run-id", default=None, help="run name (default: <p0>_vs_<p1>_<timestamp>)")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--traces-dir", default=str(ROOT / "traces"))
    ap.add_argument("--keep-trajectories", action="store_true", help="keep shot trajectories in traces")
    ap.add_argument("--resume", action="store_true", help="reuse an existing run dir, skipping finished games")
    ap.add_argument("--overwrite", action="store_true", help="replace games in an existing run dir")
    args = ap.parse_args(argv)

    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass

    run_id = args.run_id or "{}_vs_{}_{}".format(
        args.p0.replace(":", "-"), args.p1.replace(":", "-"), datetime.now().strftime("%Y%m%d-%H%M%S"))
    run_dir = Path(args.traces_dir) / run_id
    jobs = plan_games(args.p0, args.p1, args.games, args.seed, args.swap_sides)

    existing = sorted(run_dir.glob("game_*.jsonl")) if run_dir.exists() else []
    if existing and not (args.resume or args.overwrite):
        print(f"{run_dir} already has {len(existing)} traces; pass --resume or --overwrite", file=sys.stderr)
        return 2
    if args.resume:
        done = {p.name for p in existing if read_trace(p).complete}
        skipped = [j for j in jobs if j.filename in done]
        jobs = [j for j in jobs if j.filename not in done]
        if skipped:
            print(f"resume: skipping {len(skipped)} finished games")

    total = len(jobs)
    print(f"run {run_id}: {total} games, concurrency {args.concurrency} -> {run_dir}")
    counter = {"n": 0}
    lock = threading.Lock()
    t0 = time.perf_counter()

    def on_done(job, rec):
        with lock:
            counter["n"] += 1
            if rec.error:
                status = "ERROR " + rec.error.splitlines()[0][:100]
            elif rec.winner is None:
                status = f"draw  hp={rec.hp}"
            else:
                status = f"{rec.winner_label} wins (P{rec.winner})  hp={rec.hp}"
            print(f"[{counter['n']}/{total}] seed {job.seed} swap {job.swap} "
                  f"{job.labels[0]} vs {job.labels[1]}: {status}  turns={rec.turns} {rec.duration_s:.1f}s",
                  flush=True)

    # Batches are often started in the background, where SIGINT is inherited as ignored;
    # make `kill -INT` / Ctrl-C always mean "stop and write the partial summary".
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, signal.default_int_handler)
    stop = threading.Event()
    interrupted = False
    try:
        run_batch(jobs, run_dir, run_id=run_id, concurrency=args.concurrency,
                  keep_trajectories=args.keep_trajectories, stop_event=stop, on_done=on_done)
    except KeyboardInterrupt:
        interrupted = True
        print("interrupted: writing partial summary", file=sys.stderr)

    summary = summarize_traces(run_dir, run_id=run_id)
    summary["interrupted"] = interrupted
    summary["wall_time_s"] = round(time.perf_counter() - t0, 1)
    summary["args"] = vars(args)
    write_summary(summary, run_dir / "summary.json")
    print()
    print(format_summary(summary))
    print(f"\nsummary: {run_dir / 'summary.json'}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    sys.exit(main())
