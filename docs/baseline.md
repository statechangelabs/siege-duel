# Baselines (2026-12-05)

Engine commit 97fec2f or later. Seeds 1000-1004, both sides (`--swap-sides`), 10 games. Gemma 4 E4B (q4_0 GGUF, llama.cpp, temperature 0.7, single-turn prompts) vs `claude-sonnet-5-5`.

| player | games | wins | avg turns | invalid | direct-hit rate | dmg/shot | latency/turn |
|---|---|---|---|---|---|---|---|
| gemma (E4B) | 10 | 0 | 16.9 | 0.0% | 23.2% | 4.7 | 9.2 s |
| claude-sonnet-5-5 | 10 | 10 | 16.9 | 0.0% | 54.0% | 11.5 | 6.0 s |

Bot reference (20 seeds x both sides): `heuristic:noisy` beat `random` 40-0, average 15.2 turns; random hits the castle 0.3% of shots.

Reproduce:

```bash
scripts/start_gemma.sh e4b --parallel 2
uv run python scripts/run_matches.py --p0 gemma --p1 claude --games 5 --seed 1000 --swap-sides --run-id baseline_gemma_vs_sonnet --concurrency 2
```

The first attempt exposed a Gemma failure mode (multi-turn chat history triggered long thinking and empty outputs); see docs/worklog.md.
