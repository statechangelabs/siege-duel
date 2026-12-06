# siege-duel

A minimal two-player castle-siege artillery duel, built as a **harness and RL environment** for the HALO post-training competition (team StateChange).

Each turn a player picks a siege unit, moves their castle up to 3 steps, and fires a projectile with an angle and a power. Gravity, a wind that changes every turn, and a destructible wall in the middle decide where it lands. Every decision is one **structured JSON action**, so a human (in the browser), simple bots, a small local model (Gemma 4) and a frontier model (Claude Sonnet) all play through the same interface. Every game is logged as a trace that can be turned into SFT / distillation data or RL episodes.

The game is original: it borrows genre mechanics from 2D artillery / castle-siege games (see [docs/research.md](docs/research.md)), not their names, characters or art.

## The rules in 30 seconds

- Two castles (100 HP) on a 1000-unit field, a stone wall in the middle (60 HP, height set by the seed).
- On your turn: choose a unit, move your castle `-3..+3` steps (20 units each, positive = toward the enemy), then fire with `angle_deg` 0–90 and `power` 0–100.
- Units:

  | unit | damage | blast radius | notes |
  |---|---|---|---|
  | `archer` | 10 | 25 | always ready, fully affected by wind |
  | `ballista` | 18 | 15 | faster, flat, barely affected by wind, 1-turn cooldown |
  | `trebuchet` | 30 | 40 | slow and heavy, 2-turn cooldown |

- Direct hits do full damage; ground hits splash with falloff, including onto your own castle. The wall blocks shots until it is destroyed.
- A castle at 0 HP loses. After 40 turns (20 each) the higher HP wins.
- Physics is fixed-step and fully deterministic: a game replays exactly from its seed plus its actions. The full contract is [docs/spec.md](docs/spec.md).

An action looks like:

```json
{"unit": "trebuchet", "move": 1, "angle_deg": 48, "power": 77, "reasoning": "last shot landed 40 short"}
```

Unparseable output becomes a no-op turn (logged, reward −0.1). Out-of-range values are clamped (logged, −0.02 each).

## Setup

You need [uv](https://docs.astral.sh/uv/) and, for Gemma, llama.cpp's `llama-server` (`brew install llama.cpp`) plus a Gemma 4 GGUF.

```bash
uv sync
cp .env.example .env     # put ANTHROPIC_API_KEY=... in it (only needed for Claude players)
uv run pytest            # engine, players, runner and server tests; no network needed
```

`.env` is gitignored. Never commit it.

### Local Gemma

```bash
scripts/start_gemma.sh            # Gemma 4 E4B (default) on http://127.0.0.1:8081/v1
scripts/start_gemma.sh e2b        # or the smaller E2B
GEMMA_MODEL_PATH=/path/to/model.gguf scripts/start_gemma.sh
```

By default it looks for `gemma-4-E4B_q4_0-it.gguf` / `gemma-4-E2B_q4_0-it.gguf` in `~/Library/Application Support/BreakTheBot/models/` (shared with break-the-bot). Add `--parallel 2` (and `GEMMA_CTX=16384`) to serve two games at once. `GemmaPlayer` uses llama-server's OpenAI-compatible API with a JSON-schema-constrained `response_format`, falling back to `json_object`, then plain text.

## Play in the browser (human vs AI)

```bash
scripts/play.sh                   # starts Gemma if it isn't running, then the web server
# or, by hand:
uv run python -m siege.server     # http://127.0.0.1:8010
```

Pick an opponent (Gemma E4B, Gemma E2B, Claude Sonnet, Easy bot, Heuristic, Random) and your side, then play. Controls: unit cards or keys `1` `2` `3`; move buttons; angle and power sliders (←/→ angle, ↑/↓ power); `space` fires. A short aiming guide shows the first part of the arc. The AI's reasoning for each shot is shown under the log.

![game](docs/screenshots/vs_gemma_e4b.png)

Every browser game is saved as a trace in `traces/web/`.

## Run matches in bulk

```bash
uv run python scripts/run_matches.py --p0 gemma --p1 claude --games 20 --seed 1000 \
    --swap-sides --run-id gemma_vs_sonnet --concurrency 2
```

Player specs: `random`, `random:SEED`, `heuristic`, `heuristic:noisy`, `heuristic:easy`, `claude` (= `claude-sonnet-5-5`), `claude:<model-id>`, `gemma`, `gemma:e2b`, `gemma:e4b`. `--swap-sides` plays each seed from both sides (player 0 moves first). The runner prints, per player: win rate, draws, average turns, invalid-action rate, clamp/warning rate, damage per shot, direct-hit rate, latency and tokens.

```bash
uv run python scripts/summarize.py traces/gemma_vs_sonnet          # recompute stats from the JSONL files
uv run python scripts/replay_trace.py traces/gemma_vs_sonnet/game_1000_0.jsonl   # verify determinism
```

## Traces

`traces/<run_id>/game_<seed>_<swap>.jsonl`, one file per game (gitignored):

1. a `header` line: run id, seed, sides, player specs, engine config, git commit, timestamp;
2. one `turn` line per turn: the observation and system prompt the player saw (plus any earlier chat `context`), the **raw model output**, the parsed and applied action, parse errors and warnings, `invalid`, the shot result, the **per-turn reward**, HP, state hash, latency and tokens;
3. a `result` line: winner, turns, HP, **terminal rewards** (+1 / −1 / 0), invalid counts.

`traces/<run_id>/summary.json` holds the batch statistics.

## Training data

```bash
# SFT / distillation: chat-format examples of the winning player's valid turns
uv run python scripts/export_sft.py traces/gemma_vs_sonnet --out data/sft/sonnet_wins.jsonl --who winner
# only one player's turns (e.g. the teacher), whatever the result
uv run python scripts/export_sft.py traces/gemma_vs_sonnet --out data/sft/sonnet.jsonl --who claude
# RL: per-turn prompt, raw completion, reward, terminal reward, discounted return-to-go
uv run python scripts/export_sft.py traces/gemma_vs_sonnet --format rl --out data/rl/gemma_vs_sonnet.jsonl
```

Each SFT line is `{"messages": [system, user = observation, assistant = canonical JSON action], "meta": {...}}`, the format TRL / Unsloth / mlx-lm expect for chat fine-tuning.

## Plan: SFT → RL → evaluation

1. **Baseline.** Measure Gemma 4 E4B (and E2B) against `random`, `heuristic:noisy`, `heuristic` and Claude Sonnet on a fixed seed set (e.g. 1000–1049, both sides). Key numbers: win rate, invalid-action rate, direct-hit rate, average damage per shot, turns to win.
2. **Distillation (SFT).** Collect many Sonnet games (Sonnet vs Sonnet, Sonnet vs heuristic and vs Gemma) and export Sonnet's turns, weighted to winning games and to turns that hit. Optionally add the heuristic bot's turns as a cheap, perfectly-aimed teacher for aiming. LoRA fine-tune Gemma 4 on these chat examples (mlx-lm on the Mac for E2B/E4B, or TRL/Unsloth on a hosted GPU), merge, convert to GGUF and serve with `scripts/start_gemma.sh` via `GEMMA_MODEL_PATH`.
3. **RL.** The environment is deterministic, cheap and has dense rewards (damage dealt minus damage taken per shot, invalid/clamp penalties, ±1 at the end), which suits GRPO-style training: sample several actions for the same observation, score each with `engine.simulate_shot` (an exact, instant reward for that shot) and the game outcome, and update. The `--format rl` export carries per-turn rewards and returns-to-go for offline methods.
4. **Evaluation.** Re-run the baseline suite with the trained checkpoint on held-out seeds: trained Gemma vs Sonnet and vs the heuristic bots, compared with the base model; plus human vs trained Gemma in the browser (traces in `traces/web/`), compared with human vs base Gemma. Report win rate, invalid rate and direct-hit rate per round.

## Layout

```
siege/engine.py        game state, physics, step(), replay(), simulate_shot()
siege/actions.py       action parsing, validation and clamping
siege/observation.py   text observation, ACTION_SCHEMA, SYSTEM_PROMPT
siege/players/         random, heuristic, Claude, Gemma players + make_player()
siege/match.py         play_game / run_batch / replay
siege/traces.py        JSONL traces and summaries
siege/server.py        FastAPI server for the browser game
static/                browser UI (canvas, no build step)
scripts/               run_matches, summarize, replay_trace, export_sft, start_gemma, play
docs/                  spec (engine contract), research, worklog
```
