# Worklog

Which task ran on which model, and what happened. Lead session: claude-sonnet-5-5 on branch `akshay-rakheja/dev-sonnet`.

| Date | Task | Agent / model | Dispatch | Result |
|---|---|---|---|---|
| 2026-12-05 | Skeleton + engine contract (`docs/spec.md`) | lead (claude-sonnet-5-5) | — | done |
| 2026-12-05 | (b) Engine, schema, tests | claude / claude-opus-5-5 (Orca default) | ctx_84b8a558cc1d | done (cfdabc6), 105 tests, no safeguard blocks |
| 2026-12-05 | (c) Players: random, heuristic, Claude, Gemma | claude / claude-opus-5-5 | ctx_d3d2dfeb2215 | done (4c42e21), no safeguard blocks |
| 2026-12-05 | (e) Match runner, traces, SFT/RL export | claude / claude-opus-5-5 | ctx_8fad22ce00cd | done (3c3b59f), no safeguard blocks |
| 2026-12-05 | (a) Research → `docs/research.md` | claude / claude-opus-5-5 | ctx_5a52e072c4e3 | done (558d3aa). Note: child worktrees branch from main, not this branch, so workers had to rebase onto the skeleton themselves |
| 2026-12-05 | (d) Browser UI + server | claude / claude-opus-5-5 | ctx_d71f82eb9e3c | done (46ff770, 172 tests). Orca crashed mid-turn once (not a model block); same worker resumed by message |

## Integration notes (lead)

- Orca child worktrees branch from `main`, not from the lead branch, so every worker had to fast-forward onto the skeleton commit itself. Next time: push the skeleton first or tell workers to merge the lead branch.
- So far no worker on claude-opus-5-5 was blocked by safeguards on this content (an artillery game), so no retries on other models were needed.
- Gemma 4 E4B fix: with multi-turn chat history it switched into thinking mode and hit `max_tokens` with empty content (2 of 4 early turns invalid). Fixed by making the observation self-contained (last 4 own shots listed) and sending single-turn prompts (`MEMORY_TURNS = 0`).
- Traces now log `context` (any earlier chat turns sent), and SFT/RL exports rebuild the exact prompt from it.
- Baseline batch: Gemma E4B 0-10 vs claude-sonnet-5-5 (docs/baseline.md). All six workers/tasks ran on claude-opus-5-5 with no safeguard blocks.
