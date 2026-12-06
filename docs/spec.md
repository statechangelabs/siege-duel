# siege-duel: engine contract (v1)

This is the shared contract every module builds against. Change it only by editing this file in the same commit as the code.

Python 3.11+, managed with `uv` (`pyproject.toml` at the repo root, `package = false`, deps: fastapi, uvicorn, anthropic, httpx, python-dotenv; dev: pytest). Code lives in the `siege/` package. Tests in `tests/`, run with `uv run pytest`.

## World

- 2D side view. Width `W = 1000`, ground at `y = 0` (flat), `y` up.
- Two players, `0` (left, faces +x) and `1` (right, faces -x).
- **Castle**: a rectangle `CASTLE_W = 60` wide, `CASTLE_H = 80` tall, `x` = its center. HP 100.
  - Player 0's castle center starts at x=150 and may stay in [60, 400]. Player 1's starts at x=850, range [600, 940].
- **Wall**: a destructible stone wall in the middle, center x=500, width 30, height from the seed (uniform integer 60..160), HP 60. When its HP reaches 0 it is gone (height 0). Projectiles that hit it stop there and damage it.
- **Wind**: integer in [-10, 10], positive pushes toward +x. Rerolled from the seeded RNG at the start of every turn (the first turn's wind is rolled at game creation).
- All randomness comes from one `random.Random(seed)` stored in the engine (its state is part of serialized state, e.g. as `rng_state` via `getstate()` converted to JSON lists, or by re-deriving from `seed` + turn index: `random.Random(f"{seed}:{turn}")`; the second is simpler and preferred).

## Units (original, generic siege units)

| id | damage | blast_radius | speed_mult | wind_factor | cooldown (turns) |
|---|---|---|---|---|---|
| `archer` | 10 | 25 | 1.00 | 1.0 | 0 |
| `ballista` | 18 | 15 | 1.15 | 0.3 | 1 |
| `trebuchet` | 30 | 40 | 0.85 | 0.6 | 2 |

Cooldown N means after firing it, that player cannot use it for their next N turns. Each player tracks `cooldowns: {unit: turns_left}`.

## Turn

A turn is one structured action by the current player:

```json
{"unit": "archer", "move": 0, "angle_deg": 45, "power": 70, "reasoning": "optional short text"}
```

- `move`: integer -3..+3. Positive = **toward the enemy** for both players. Each step is 20 units; the result is clamped to the player's range.
- `angle_deg`: 0..90, measured from the ground, always aimed toward the enemy.
- `power`: 0..100.
- `reasoning`: optional string (≤ 400 chars kept), ignored by the engine, logged.

Order within a turn: apply move, then fire. Then decrement the firing player's cooldowns, check win, switch player, increment `turn`, reroll wind.

### Validation (`siege/actions.py`)

`parse_action(raw: str | dict) -> ParseResult(action: Action | None, errors: list[str], warnings: list[str])`

- Accepts a dict or a string; for strings, extract the first JSON object (tolerate code fences and surrounding prose).
- Unparseable / not an object / missing `angle_deg` or `power` → `action=None`, errors filled. The engine treats `None` as a **no-op turn** (no move, no shot, turn passes) and logs `invalid=True`.
- Numeric values out of range are **clamped** with a warning. Non-integer `move` is rounded. Missing `move` → 0, missing `unit` → `archer` (warning). Unknown unit or unit on cooldown → `archer` with a warning (cooldown check happens in the engine, which has the state).
- Numeric strings ("45") are accepted; NaN/inf → error.

## Physics (deterministic)

- Launch point: top-center of the firing castle (`x`, `CASTLE_H`).
- `v = power / 100 * VMAX * speed_mult`, `VMAX = 330`. `vx = dir * v * cos(a)`, `vy = v * sin(a)`.
- Gravity `G = 100` (down). Wind acceleration `ax = wind * WIND_ACCEL * wind_factor`, `WIND_ACCEL = 2.0`.
- Semi-implicit Euler with fixed `DT = 0.02`, max 2000 steps. Pure Python floats, no numpy, no time-based anything.
- Collision checked each step, in this order: enemy castle rect, own castle rect (only after the projectile has left it, i.e. after the first 10 steps), wall rect (if HP > 0), ground (`y <= 0`), out of bounds (`x < 0` or `x > W`) → "out", no damage.
- Damage:
  - Direct hit on a castle: full `damage` to that castle.
  - Wall hit: full `damage` to the wall; no castle damage.
  - Ground impact at `x_i`: each castle whose nearest edge is within `blast_radius` of `x_i` takes `round(damage * (1 - d / blast_radius))` (d = distance to nearest edge). This includes your own castle (self-damage).
- HP never goes below 0. Damage values are integers.

## Shot result (returned and stored as `last_shot` per player)

```json
{"player": 0, "unit": "archer", "angle_deg": 45.0, "power": 70.0, "wind": 3,
 "outcome": "hit_castle | hit_wall | ground | out | self_hit | no_shot",
 "impact_x": 712.4, "impact_y": 0.0,
 "miss_distance": -85.3,
 "damage": {"enemy": 0, "self": 0, "wall": 0},
 "trajectory": [[x, y], ...]}
```

- `miss_distance`: signed distance along the firing direction from the impact point to the nearest edge of the enemy castle. Negative = short, positive = long, 0 = hit. `null` for `no_shot`.
- `trajectory`: points sampled every 5 steps plus the impact point, rounded to 1 decimal (for the UI and for logs).

## Game end

- A castle at 0 HP loses immediately. If both hit 0 on the same shot, the shooter loses (self-destruction).
- `MAX_TURNS = 40` total turns (20 each). Then the higher HP wins; equal HP = draw.
- Player 0 moves first.

## Engine API (`siege/engine.py`)

```python
cfg = GameConfig()                    # constants above, overridable
state = new_game(seed: int, cfg=None) -> GameState
state.to_dict() / GameState.from_dict(d)   # JSON round-trip, exact
result = step(state, action_or_raw) -> StepResult  # mutates and returns; accepts Action, dict, str or None
# StepResult: player, parse (ParseResult), action_applied (dict|None), invalid (bool),
#             shot (dict), reward (float, for the acting player), done, winner (0|1|None), state_hash
replay(seed, actions: list) -> GameState    # deterministic replay
legal_units(state, player) -> list[str]
```

`GameState` fields: `seed, turn, current_player, wind, wall {x, w, h, hp}, castles [{x, hp}, {x, hp}], cooldowns [{...}, {...}], last_shot [shot|None, shot|None], done, winner, history (list of compact per-turn records: player, action, invalid, outcome, damage)`.

Also exported: `simulate_shot(state, player, unit, angle_deg, power, wind=None) -> shot dict` (pure, never mutates; used by the heuristic bot and the UI preview), `state_hash(state)`, `terminal_rewards(state) -> [r0, r1] | None`, `GameConfig`, `GameState.to_json()/from_json()`, `StepResult.to_dict()`, `ParseResult.to_dict()`. Everything is re-exported from `siege`.

### Engine implementation notes (v1, normative)

- `GameState.to_dict()` also carries `config` (the `GameConfig` as a dict) so a state with overridden constants round-trips exactly. `state_hash` = sha256 of `json.dumps(to_dict() without history, sort_keys=True, separators=(",", ":"))`.
- `turn` counts completed turns from 0; the observation shows `turn + 1`. The game ends when `turn` reaches `MAX_TURNS`.
- Randomness: wall height from `random.Random(f"{seed}:wall").randint(60, 160)`; wind for turn t from `random.Random(f"{seed}:{t}").randint(-10, 10)`. No RNG state is stored.
- `StepResult` additionally has `warnings` (parse warnings + engine warnings such as the cooldown fallback) and `terminal_rewards` (`[r0, r1]` when done, else `None`). Each entry in `warnings` costs `-0.02`. Rewards are rounded to 6 decimals.
- Parsing: missing `move` → 0 silently; non-integer `move` is rounded with a warning; unknown keys are ignored; `reasoning` is truncated to 400 chars silently; unit names are case-insensitive.
- Cooldown: after a turn, the acting player's timers tick down by 1 (also on invalid turns), then the fired unit's timer is set to its cooldown N, so it is unusable for exactly that player's next N turns.
- Outcome `self_hit` = direct hit on your own castle. A ground blast that splashes your own castle keeps outcome `ground` with `damage.self > 0`.
- Ground impact point is linearly interpolated to `y = 0` between the last two steps. Castle/wall/out impact points are the step position.
- `damage` values are the HP actually removed (capped by remaining castle/wall HP). Shots that reach `max_steps` count as `out`.
- Shot dicts also carry `launch_x` (castle x after the move). For `no_shot`, `unit/angle_deg/power/impact_*/miss_distance` are `null` and `trajectory` is `[]`; it is still stored in `last_shot`.

## Rewards (for RL)

Per turn, for the acting player: `(enemy_damage - self_damage) / 100`, `-0.1` if the action was invalid (unparseable), `-0.02` per clamped/corrected field. At game end the winner gets `+1`, the loser `-1`, a draw `0` (`terminal_reward`, logged separately from the per-turn shaping reward).

## Observation (`siege/observation.py`)

`observe(state, player) -> str`: compact text from that player's point of view: turn N/40, you are LEFT/RIGHT, your HP and x, enemy HP and x, distance between castles, wall height/HP/x, wind (number + "toward enemy" / "toward you"), units with damage/blast/cooldown status, your last shot result in words ("landed 85 short of the enemy castle", "hit the wall for 18"), the enemy's last shot, and the action format. Also:

- `ACTION_SCHEMA`: JSON Schema of the action object (for structured outputs / JSON mode).
- `SYSTEM_PROMPT`: rules of the game for a model player, ending with "Reply with only one JSON object."

## Players (`siege/players/`)

```python
class Player(Protocol):
    name: str
    def act(self, state: GameState, player: int) -> Decision
# Decision: raw (str, exact model output or JSON of the bot's action), action (dict|None),
#           meta (dict: model id, latency_s, tokens, error)
```

Implementations: `RandomPlayer(seed)`, `HeuristicPlayer(noise=0.0, seed=0)` (searches a grid of angle/power per unit with `engine.simulate_shot(state, player, unit, angle_deg, power)` under the current wind and picks a direct hit with the strongest unit off cooldown; `noise` = Gaussian std dev in degrees/power added to its aim), `ClaudePlayer(model="claude-sonnet-5-5")` (Anthropic SDK, JSON-schema structured output via `output_config.format`), `GemmaPlayer(base_url, model)` (OpenAI-compatible llama-server, `response_format` json_schema with json_object / plain-text fallbacks; `base_url` defaults to `GEMMA_BASE_URL` or `http://127.0.0.1:8081/v1`), `HumanPlayer` (the web UI supplies actions via `HumanPlayer.decide(action)`; `act()` raises). Model players keep the last 6 (observation, reply) pairs of the current game as conversation history. A registry `make_player(spec: str, **kwargs)` with specs `random`, `random:SEED`, `heuristic`, `heuristic:noisy`, `claude`, `claude:<model-id>`, `gemma`, `gemma:e2b`, `gemma:e4b`, `human`; kwargs go to the constructor (e.g. `make_player("gemma", temperature=0.2)`). `scripts/start_gemma.sh [e4b|e2b]` starts llama-server on port 8081.

## Traces

One JSONL file per game under `traces/<run_id>/game_<seed>_<swap>.jsonl` (`swap` = 0, or 1 for the side-swapped replay of the same seed with `--swap-sides`), written by `siege/match.py play_game` and flushed line by line:

- line 1 `{"type": "header", version, run_id, seed, swap, players: [{side, label, spec, name}, ...], sides: {"0": label, "1": label}, engine, config (GameConfig dict), git_sha, git_dirty, timestamp (UTC ISO), keep_trajectories}`. `label` is the stats identity of a player (its spec; mirror matches get `#a`/`#b`).
- one `{"type": "turn", ...}` per turn: `turn, player, player_name, player_spec, model, observation, system_prompt, raw_output, parsed_action, action_applied, parse_errors, warnings (StepResult.warnings), invalid, shot` (without `trajectory` unless `--keep-trajectories`)`, reward, hp ([hp0, hp1] after the turn), wind_next, done, state_hash, latency_s, tokens, player_error (Decision.meta.error)`.
- last line `{"type": "result", winner, winner_label, turns, hp, terminal_rewards, invalid_counts, duration_s, error}`. `error` is null for a finished game; otherwise the exception text or `"interrupted"` (the game is excluded from win/draw stats). A missing result line means the process died mid-game.

`traces/<run_id>/summary.json` is always recomputed from the JSONL files (`scripts/summarize.py`). `scripts/replay_trace.py` re-executes the logged actions from the seed and asserts every `state_hash` (and with `--raw`, every reward and invalid flag) matches.

Training exports (`scripts/export_sft.py`, outputs under the gitignored `data/sft/`, `data/rl/`): SFT rows are `{"messages": [system, user=observation, assistant=canonical action JSON incl. reasoning], "meta": {run, seed, swap, turn, player, player_spec, label, reward, won, file}}` with invalid turns always excluded; RL rows are `{prompt, completion (raw output), canonical_completion, reward, terminal_reward, return_to_go, gamma, invalid, meta}` where `return_to_go` discounts over that player's own turns with the terminal reward added at its last turn.

## Web UI (`siege/server.py`, `static/`)

`uv run python -m siege.server` (or `scripts/play.sh`, which also starts/reuses llama-server on :8081) serves the browser client on `http://127.0.0.1:8000` (`HOST`/`PORT` env). Games are kept in memory. JSON API:

- `POST /api/games {seed?, opponent: player spec, human_side: 0|1}` → game view (`game_id, human_side, opponent, opponent_label, state, observation, units [{id, damage, blast_radius, cooldown, turns_left, ready, ...}], your_turn, done, winner, turn, max_turns, log`). The opponent is built with `make_player(spec)`; Gemma uses `temperature=PLAY_TEMPERATURE` (0.2).
- `POST /api/games/{id}/action {unit, move, angle_deg, power}` (409 unless it is the human's turn) → `{result: StepResult.to_dict() (shot with full trajectory), log_line, ...view}`.
- `POST /api/games/{id}/ai_turn` (409 unless it is the AI's turn) runs `Player.act` in a worker thread → same plus `ai {raw, action, reasoning, meta, latency_s, invalid, parse_errors, warnings}`. If the player raises, or returns no output with `meta.error` (model server down), it answers 502 and the AI's turn is **not** consumed, so the client can retry. Unparseable output is stepped as usual (no-op turn, `invalid=true`).
- `POST /api/games/{id}/preview` (or `POST /api/preview` with `game_id`) `{unit, move, angle_deg, power}` → `{launch_x, points}`: `simulate_shot` with the current wind after the move, truncated **server-side** to the first 35% of the trajectory points (an aiming guide, not a solution).
- `GET /api/games/{id}` → game view.

Every browser game is traced in the batch-runner format under `traces/web/game_<game_id>.jsonl` (`SIEGE_TRACES_DIR` overrides): header with `run_id: "web"`, `game_id`, `human_side`, `source: "web"`; the human's `player_name`/`player_spec` is `"human"`; turns written as they are played; result line at game end. `scripts/replay_trace.py` and `scripts/summarize.py` work on them.
