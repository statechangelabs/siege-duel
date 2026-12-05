"""Determinism check: re-execute logged actions from the seed and compare every state_hash.

    uv run python scripts/replay_trace.py traces/<run_id>/game_1000_0.jsonl [more files or run dirs]

Exits 1 if any game diverges. Games that ended with an error are replayed up to
their last logged turn.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from siege.match import replay_trace  # noqa: E402
from siege.traces import trace_files  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--raw", action="store_true",
                    help="replay the raw model outputs (re-parse) and also check rewards and invalid flags")
    ap.add_argument("-q", "--quiet", action="store_true", help="only print failures")
    args = ap.parse_args(argv)

    bad = 0
    files = trace_files(args.paths)
    for f in files:
        rep = replay_trace(f, mode="raw" if args.raw else "parsed")
        if rep.ok:
            if not args.quiet:
                print(f"OK    {f} ({rep.turns_checked} turns)")
        else:
            bad += 1
            print(f"FAIL  {f}: {rep.skipped or '; '.join(rep.mismatches)}")
    print(f"{len(files) - bad}/{len(files)} traces replay exactly")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
