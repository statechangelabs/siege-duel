import json
import threading

import pytest

import siege.match as match
from fakes import (CLAMPED, FAKE_ENGINE, GARBAGE, MISS, Exploding, Scripted, SharpShooter, make_fake_player,
                   target_power)
from siege.match import plan_games, play_game, replay_trace, run_batch
from siege.traces import format_summary, read_trace, summarize_traces, token_counts


def lines(path):
    return [json.loads(x) for x in open(path)]


@pytest.fixture
def fake_runtime(monkeypatch):
    """Route the CLI scripts to the fake engine and fake players."""
    monkeypatch.setattr(match, "default_engine", lambda: FAKE_ENGINE)
    import siege.players

    monkeypatch.setattr(siege.players, "make_player", make_fake_player, raising=False)


def test_trace_structure(tmp_path):
    path = tmp_path / "g.jsonl"
    rec = play_game(7, SharpShooter(), Scripted([MISS]), path, run_id="r1", labels=["sharp", "miss"],
                    engine=FAKE_ENGINE)
    recs = lines(path)
    assert recs[0]["type"] == "header" and recs[-1]["type"] == "result"
    assert all(r["type"] == "turn" for r in recs[1:-1])
    h = recs[0]
    for k in ("run_id", "seed", "swap", "players", "sides", "config", "git_sha", "timestamp", "version"):
        assert k in h, k
    assert h["run_id"] == "r1" and h["seed"] == 7 and h["sides"] == {"0": "sharp", "1": "miss"}
    assert h["config"] == {"max_turns": 12, "damage": 30}
    t = recs[1]
    for k in ("turn", "player", "player_name", "observation", "system_prompt", "raw_output", "parsed_action",
              "parse_errors", "warnings", "invalid", "shot", "reward", "state_hash", "latency_s", "tokens"):
        assert k in t, k
    assert "trajectory" not in t["shot"]
    assert [r["turn"] for r in recs[1:-1]] == list(range(1, len(recs) - 1))
    # sharp hits every turn for 30 -> 4 hits kill: P0 turns 1,3,5,7
    res = recs[-1]
    assert rec.winner == 0 and res["winner"] == 0 and res["winner_label"] == "sharp"
    assert res["turns"] == 7 == rec.turns and res["hp"] == [100, 0]
    assert res["terminal_rewards"] == [1.0, -1.0] and res["error"] is None
    assert recs[1]["reward"] == 0.3 and recs[1]["shot"]["outcome"] == "hit_castle"


def test_keep_trajectories(tmp_path):
    path = tmp_path / "g.jsonl"
    play_game(7, SharpShooter(), SharpShooter(), path, engine=FAKE_ENGINE, keep_trajectories=True)
    assert "trajectory" in lines(path)[1]["shot"]


def test_invalid_and_clamped_turns_logged(tmp_path):
    path = tmp_path / "g.jsonl"
    rec = play_game(3, Scripted([GARBAGE]), Scripted([CLAMPED]), path, engine=FAKE_ENGINE)
    tr = read_trace(path)
    p0 = [t for t in tr.turns if t["player"] == 0]
    p1 = [t for t in tr.turns if t["player"] == 1]
    assert all(t["invalid"] and t["parsed_action"] is None and t["parse_errors"] for t in p0)
    assert all(t["raw_output"] == GARBAGE and t["shot"]["outcome"] == "no_shot" for t in p0)
    assert all(t["reward"] == -0.1 for t in p0)
    assert all(not t["invalid"] and t["warnings"] == ["power clamped to 100"] for t in p1)
    assert rec.invalid_counts == [6, 0] and tr.result["invalid_counts"] == [6, 0]
    assert rec.winner is None and tr.result["terminal_rewards"] == [0.0, 0.0]  # 12 turns, no damage: draw


def test_player_exception_recorded_not_raised(tmp_path):
    path = tmp_path / "g.jsonl"
    rec = play_game(5, Exploding(after=2), Scripted([MISS]), path, engine=FAKE_ENGINE)
    assert rec.error and "ConnectionError" in rec.error and rec.winner is None
    tr = read_trace(path)
    assert len(tr.turns) == 4 == rec.turns  # P0 failed on its 3rd act (turn 5)
    assert "ConnectionError" in tr.result["error"] and not tr.complete


def test_stop_event_interrupts(tmp_path):
    ev = threading.Event()
    ev.set()
    rec = play_game(5, SharpShooter(), SharpShooter(), tmp_path / "g.jsonl", engine=FAKE_ENGINE, stop_event=ev)
    assert rec.error == "interrupted"
    assert read_trace(tmp_path / "g.jsonl").result["error"] == "interrupted"


def test_replay_check(tmp_path):
    path = tmp_path / "g.jsonl"
    play_game(11, Scripted([GARBAGE, MISS, CLAMPED]), SharpShooter(), path, engine=FAKE_ENGINE)
    rep = replay_trace(path, engine=FAKE_ENGINE)
    assert rep.ok and rep.turns_checked == len(read_trace(path).turns)
    rep = replay_trace(path, engine=FAKE_ENGINE, mode="raw")
    assert rep.ok, rep.mismatches
    # tamper with one logged action -> replay diverges
    recs = lines(path)
    recs[3]["parsed_action"]["power"] = target_power(11, recs[3]["player"])
    tampered = tmp_path / "t.jsonl"
    tampered.write_text("".join(json.dumps(r) + "\n" for r in recs))
    rep = replay_trace(tampered, engine=FAKE_ENGINE)
    assert not rep.ok and "state_hash" in rep.mismatches[0]


def test_plan_games_swap_and_labels():
    jobs = plan_games("gemma", "claude", 2, 1000, swap_sides=True)
    assert [(j.seed, j.swap, j.specs, j.labels) for j in jobs] == [
        (1000, 0, ["gemma", "claude"], ["gemma", "claude"]),
        (1000, 1, ["claude", "gemma"], ["claude", "gemma"]),
        (1001, 0, ["gemma", "claude"], ["gemma", "claude"]),
        (1001, 1, ["claude", "gemma"], ["claude", "gemma"]),
    ]
    assert jobs[1].filename == "game_1000_1.jsonl"
    mirror = plan_games("heuristic", "heuristic", 1, 5, swap_sides=True)
    assert mirror[0].labels == ["heuristic#a", "heuristic#b"] and mirror[1].labels == ["heuristic#b", "heuristic#a"]


def test_run_batch_survives_errors_and_fresh_players(tmp_path):
    made = []

    def mk(spec):
        p = make_fake_player(spec)
        made.append(p)
        return p

    jobs = plan_games("sharp", "exploding:3", 3, 100, swap_sides=True)
    recs = run_batch(jobs, tmp_path, run_id="b", concurrency=4, make_player=mk, engine=FAKE_ENGINE)
    assert len(recs) == 6 and len(made) == 12 and len({id(p) for p in made}) == 12
    assert sorted(p.name for p in tmp_path.glob("game_*.jsonl")) == sorted(j.filename for j in jobs)
    by = {(r.seed, r.swap): r for r in recs}
    # sharp (4 hits) kills before exploding's 4th act when sharp moves first; as P1 sharp gets its 4th
    # shot at turn 8, exploding's 4th act is turn 7 -> error.
    assert all(by[(s, 0)].winner_label == "sharp" and by[(s, 0)].error is None for s in (100, 101, 102))
    assert all(by[(s, 1)].error and "ConnectionError" in by[(s, 1)].error for s in (100, 101, 102))
    summ = summarize_traces(tmp_path)
    assert summ["n_games"] == 6 and summ["n_complete"] == 3 and summ["n_errors"] == 3
    assert summ["players"]["sharp"]["wins"] == 3 and summ["players"]["sharp"]["win_rate"] == 1.0


def test_bad_spec_is_a_game_error(tmp_path):
    jobs = plan_games("sharp", "nope", 1, 1, swap_sides=False)
    recs = run_batch(jobs, tmp_path, run_id="b", make_player=make_fake_player, engine=FAKE_ENGINE)
    assert recs[0].error and "ValueError" in recs[0].error


def _write(path, header, turns, result):
    with open(path, "w") as fh:
        for r in [header, *turns, result] if result else [header, *turns]:
            fh.write(json.dumps(r) + "\n")


def _hdr(seed, swap, a, b):
    return {"type": "header", "run_id": "m", "seed": seed, "swap": swap,
            "players": [{"side": 0, "label": a, "spec": a}, {"side": 1, "label": b, "spec": b}]}


def _turn(n, side, outcome="ground", enemy=0, invalid=False, warnings=(), lat=1.0, tokens=None, reward=0.0):
    shot = {"outcome": "no_shot" if invalid else outcome, "damage": {"enemy": enemy, "self": 0, "wall": 0}}
    return {"type": "turn", "turn": n, "player": side, "invalid": invalid, "warnings": list(warnings),
            "shot": shot, "latency_s": lat, "tokens": tokens, "reward": reward}


def test_summary_math(tmp_path):
    # game 1: A (P0) beats B in 4 turns
    _write(tmp_path / "game_1_0.jsonl", _hdr(1, 0, "A", "B"), [
        _turn(1, 0, "hit_castle", 18, lat=2.0, tokens={"input": 100, "output": 10}),
        _turn(2, 1, invalid=True, lat=4.0, tokens={"input_tokens": 50, "output_tokens": 5}),
        _turn(3, 0, "ground", 6, warnings=["power clamped"], lat=1.0, tokens={"input": 100, "output": 10}),
        _turn(4, 1, "ground", 0, lat=2.0, tokens=7),
    ], {"type": "result", "winner": 0, "turns": 4, "error": None})
    # game 2 (swapped): draw in 2 turns
    _write(tmp_path / "game_1_1.jsonl", _hdr(1, 1, "B", "A"), [
        _turn(1, 0, "wall", 0, lat=None), _turn(2, 1, "hit_castle", 30, lat=3.0),
    ], {"type": "result", "winner": None, "turns": 2, "error": None})
    # game 3: errored after 1 turn (turn stats count, outcome doesn't)
    _write(tmp_path / "game_2_0.jsonl", _hdr(2, 0, "A", "B"), [_turn(1, 0, invalid=True, lat=0.0)],
           {"type": "result", "winner": None, "turns": 1, "error": "boom"})
    # game 4: incomplete (no result line)
    _write(tmp_path / "game_2_1.jsonl", _hdr(2, 1, "B", "A"), [], None)

    s = summarize_traces(tmp_path)
    assert (s["n_games"], s["n_complete"], s["n_errors"], s["draws"]) == (4, 2, 2, 1)
    assert s["avg_turns"] == 3.0 and s["side_wins"] == {"0": 1, "1": 0, "draw": 1}
    a, b = s["players"]["A"], s["players"]["B"]
    assert (a["games"], a["wins"], a["draws"], a["losses"], a["win_rate"]) == (2, 1, 1, 0, 0.5)
    assert (b["games"], b["wins"], b["draws"], b["losses"], b["win_rate"]) == (2, 0, 1, 1, 0.0)
    assert a["games_as_p0"] == 1 and a["wins_as_p0"] == 1 and b["games_as_p0"] == 1
    # A turns: g1 t1,t3; g2 t2; g3 t1(invalid) = 4 turns, 1 invalid, 1 warned, 3 shots, dmg 18+6+30
    assert (a["turns"], a["invalid_turns"], a["warned_turns"], a["shots"]) == (4, 1, 1, 3)
    assert a["invalid_rate"] == 0.25 and a["warning_rate"] == 0.25
    assert a["avg_damage_per_shot"] == pytest.approx(54 / 3) and a["direct_hit_rate"] == pytest.approx(2 / 3)
    assert a["avg_latency_s"] == pytest.approx((2 + 1 + 3 + 0) / 4)
    assert (a["tokens_in"], a["tokens_out"], a["tokens_total"]) == (200, 20, 220)
    # B turns: g1 t2(invalid), t4; g2 t1 (wall, latency missing) = 3 turns, 2 shots
    assert (b["turns"], b["invalid_turns"], b["shots"], b["direct_hits"]) == (3, 1, 2, 0)
    assert b["avg_damage_per_shot"] == 0 and b["avg_latency_s"] == pytest.approx(3.0)
    assert b["tokens_total"] == 62
    table = format_summary(s)
    assert "A" in table and "50.0%" in table and "game_2_0.jsonl: boom" in table


def test_token_counts():
    assert token_counts(None) == (0, 0)
    assert token_counts(12) == (0, 12)
    assert token_counts({"prompt_tokens": 3, "completion_tokens": 4}) == (3, 4)
    assert token_counts({"input": 3, "total": 10}) == (3, 7)


def test_cli_end_to_end(tmp_path, fake_runtime, capsys):
    import replay_trace as replay_cli
    import run_matches
    import summarize

    rc = run_matches.main(["--p0", "sharp", "--p1", "garbage", "--games", "3", "--seed", "40", "--swap-sides",
                           "--run-id", "e2e", "--concurrency", "3", "--traces-dir", str(tmp_path)])
    assert rc == 0
    run_dir = tmp_path / "e2e"
    assert len(list(run_dir.glob("game_*_*.jsonl"))) == 6
    summ = json.loads((run_dir / "summary.json").read_text())
    assert summ["n_complete"] == 6 and summ["players"]["sharp"]["wins"] == 6
    assert summ["players"]["garbage"]["invalid_rate"] == pytest.approx(
        summ["players"]["garbage"]["invalid_turns"] / summ["players"]["garbage"]["turns"])
    out = capsys.readouterr().out
    assert "sharp" in out and "invalid%" in out

    # summarize recomputes the same numbers from disk
    before = summ["players"]
    (run_dir / "summary.json").unlink()
    assert summarize.main([str(run_dir)]) == 0
    assert json.loads((run_dir / "summary.json").read_text())["players"] == before

    # rerun without --resume refuses; --resume skips everything
    assert run_matches.main(["--p0", "sharp", "--p1", "garbage", "--games", "3", "--seed", "40",
                             "--run-id", "e2e", "--traces-dir", str(tmp_path)]) == 2
    assert run_matches.main(["--p0", "sharp", "--p1", "garbage", "--games", "3", "--seed", "40", "--swap-sides",
                             "--run-id", "e2e", "--traces-dir", str(tmp_path), "--resume"]) == 0
    assert "skipping 6 finished games" in capsys.readouterr().out

    assert replay_cli.main([str(run_dir)]) == 0
    assert "6/6 traces replay exactly" in capsys.readouterr().out


def test_cli_keyboard_interrupt_writes_partial_summary(tmp_path, fake_runtime, monkeypatch):
    import run_matches

    import _thread
    import time

    real = match.play_game
    calls = {"n": 0}

    def ctrl_c_during_game_2(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            _thread.interrupt_main()  # what Ctrl-C does: KeyboardInterrupt in the main thread
            time.sleep(0.2)  # the game is "in flight" when the stop event gets set
        return real(*a, **k)

    monkeypatch.setattr(match, "play_game", ctrl_c_during_game_2)
    rc = run_matches.main(["--p0", "sharp", "--p1", "garbage", "--games", "4", "--seed", "1",
                           "--run-id", "ki", "--traces-dir", str(tmp_path), "--concurrency", "1"])
    assert rc == 130
    summ = json.loads((tmp_path / "ki" / "summary.json").read_text())
    assert summ["interrupted"] is True and summ["n_complete"] == 1
    # game 2 stopped before its first turn; games 3-4 were never started
    assert [g["file"] for g in summ["games"]] == ["game_1_0.jsonl", "game_2_0.jsonl"]
    assert summ["games"][1]["error"] == "interrupted"


# ----------------------------------------------------------------- real engine, once it lands


def test_real_engine_game_replays(tmp_path):
    pytest.importorskip("siege.engine")
    players = pytest.importorskip("siege.players")
    if not hasattr(players, "make_player"):
        pytest.skip("siege.players.make_player not available yet")
    match.default_engine.cache_clear()
    path = tmp_path / "real.jsonl"
    rec = play_game(1234, "heuristic", "random", path, run_id="real")
    assert rec.error is None, rec.error
    tr = read_trace(path)
    assert tr.complete and tr.header["config"] is not None and len(tr.turns) == rec.turns
    assert all(t["state_hash"] for t in tr.turns)
    rep = replay_trace(path)
    assert rep.ok, rep.mismatches
