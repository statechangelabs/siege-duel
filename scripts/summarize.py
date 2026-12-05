"""Recompute a run summary from its JSONL traces (never from in-memory state).

    uv run python scripts/summarize.py traces/<run_id> [more run dirs or game files]

Prints the table and, for a single run dir, rewrites <run_dir>/summary.json
(--no-write to skip; --json to print the JSON instead of the table).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from siege.traces import format_summary, summarize_traces, write_summary  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true", help="print the summary JSON")
    ap.add_argument("--no-write", action="store_true", help="don't write summary.json")
    args = ap.parse_args(argv)

    summary = summarize_traces(args.paths)
    if len(args.paths) == 1 and Path(args.paths[0]).is_dir() and not args.no_write:
        old = Path(args.paths[0]) / "summary.json"
        if old.exists():  # keep run metadata written by run_matches
            prev = json.loads(old.read_text())
            for k in ("interrupted", "wall_time_s", "args"):
                if k in prev:
                    summary[k] = prev[k]
        write_summary(summary, old)
    print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
