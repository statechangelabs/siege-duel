import json

import pytest

import export_sft
from fakes import CLAMPED, FAKE_ENGINE, GARBAGE, MISS, SYSTEM_PROMPT, Exploding, Scripted, SharpShooter, target_power
from siege.match import play_game
from siege.traces import iter_traces, read_trace


def hit(seed, side, reasoning=None):
    a = {"unit": "ballista", "move": 1, "angle_deg": 45, "power": target_power(seed, side)}
    if reasoning:
        a["reasoning"] = reasoning
    return json.dumps(a)


@pytest.fixture
def run_dir(tmp_path):
    d = tmp_path / "run"
    # game A: winner is P1 (sharp); loser P0 mixes garbage (invalid), misses and clamped shots
    play_game(10, Scripted([GARBAGE, MISS, CLAMPED], name="mixed"), SharpShooter(), d / "game_10_0.jsonl",
              run_id="exp", labels=["mixed", "sharp"], engine=FAKE_ENGINE)
    # game B: P0 wins with some invalid turns of its own (they must never be exported)
    play_game(11, Scripted([GARBAGE, hit(11, 0, "line it up")], name="sloppy"), Scripted([MISS]),
              d / "game_11_0.jsonl", run_id="exp", labels=["sloppy", "miss"], engine=FAKE_ENGINE)
    # game C: draw -> no winner examples
    play_game(12, Scripted([MISS]), Scripted([MISS]), d / "game_12_0.jsonl", run_id="exp",
              labels=["miss#a", "miss#b"], engine=FAKE_ENGINE)
    # game D: errored -> skipped entirely
    play_game(13, Exploding(after=1), Scripted([MISS]), d / "game_13_0.jsonl", run_id="exp",
              labels=["exploding", "miss"], engine=FAKE_ENGINE)
    return d


def test_sft_winner_only_and_invalid_excluded(run_dir):
    traces = list(iter_traces(run_dir))
    ex = list(export_sft.sft_examples(traces))
    a = read_trace(run_dir / "game_10_0.jsonl")
    b = read_trace(run_dir / "game_11_0.jsonl")
    want_a = [t for t in a.turns if t["player"] == 1]
    want_b = [t for t in b.turns if t["player"] == 0 and not t["invalid"]]
    assert a.result["winner"] == 1 and b.result["winner"] == 0
    assert len(want_b) < len([t for t in b.turns if t["player"] == 0])  # there were invalid turns to drop
    assert len(ex) == len(want_a) + len(want_b)
    assert all(e["meta"]["won"] is True for e in ex)
    assert {e["meta"]["label"] for e in ex} == {"sharp", "sloppy"}
    assert {e["meta"]["seed"] for e in ex} == {10, 11}

    e = ex[0]
    assert [m["role"] for m in e["messages"]] == ["system", "user", "assistant"]
    assert e["messages"][0]["content"] == SYSTEM_PROMPT
    assert e["messages"][1]["content"] == want_a[0]["observation"]
    assert e["meta"] == {"run": "exp", "seed": 10, "swap": 0, "turn": want_a[0]["turn"], "player": 1,
                         "player_spec": "sharp", "label": "sharp", "reward": want_a[0]["reward"], "won": True,
                         "file": "game_10_0.jsonl"}
    # canonical JSON: fixed key order, integral floats as ints, reasoning last
    assert e["messages"][2]["content"] == json.dumps(
        {"unit": "archer", "move": 0, "angle_deg": 45, "power": target_power(10, 1), "reasoning": "aim true"})
    sloppy = [x for x in ex if x["meta"]["label"] == "sloppy"][0]
    assert json.loads(sloppy["messages"][2]["content"]) == {
        "unit": "ballista", "move": 1, "angle_deg": 45, "power": target_power(11, 0), "reasoning": "line it up"}


def test_sft_who_and_min_reward(run_dir):
    traces = list(iter_traces(run_dir))
    mixed = list(export_sft.sft_examples(traces, who="mixed"))
    a = read_trace(run_dir / "game_10_0.jsonl")
    valid_mixed = [t for t in a.turns if t["player"] == 0 and not t["invalid"]]
    assert len(mixed) == len(valid_mixed) and all(e["meta"]["won"] is False for e in mixed)
    # the clamped shot is exported with the clamped (canonical) power
    assert any(json.loads(e["messages"][2]["content"])["power"] == 100 for e in mixed)

    every = list(export_sft.sft_examples(traces, who="all"))
    complete = [t for tr in traces if tr.complete for t in tr.turns if not t["invalid"]]
    assert len(every) == len(complete)
    assert any(e["meta"]["won"] is None for e in every)  # draw game
    assert all(e["meta"]["seed"] != 13 for e in every)  # errored game skipped

    good = list(export_sft.sft_examples(traces, who="all", min_reward=0.1))
    assert good and all(e["meta"]["reward"] >= 0.1 for e in good)
    assert len(good) == sum(1 for t in complete if t["reward"] >= 0.1)

    nor = list(export_sft.sft_examples(traces, reasoning="drop"))
    assert all("reasoning" not in json.loads(e["messages"][2]["content"]) for e in nor)
    first = list(export_sft.sft_examples(traces, reasoning="first"))
    assert list(json.loads(first[0]["messages"][2]["content"]))[0] == "reasoning"


def test_rl_records_return_to_go(run_dir):
    traces = [read_trace(run_dir / "game_10_0.jsonl")]
    gamma = 0.9
    recs = list(export_sft.rl_records(traces, who="all", gamma=gamma))
    assert len(recs) == len(traces[0].turns)  # invalid turns included
    p0 = [r for r in recs if r["meta"]["player"] == 0]
    assert any(r["invalid"] and r["completion"] == GARBAGE and r["canonical_completion"] is None for r in p0)
    assert all(r["terminal_reward"] == -1.0 for r in p0)
    # recompute discounted return by hand
    rewards = [r["reward"] for r in p0]
    g, expect = 0.0, []
    for i in range(len(rewards) - 1, -1, -1):
        g = rewards[i] + (-1.0 if i == len(rewards) - 1 else 0.0) + gamma * g
        expect.append(g)
    assert [r["return_to_go"] for r in p0] == pytest.approx(expect[::-1])
    p1 = [r for r in recs if r["meta"]["player"] == 1]
    assert p1[-1]["return_to_go"] == pytest.approx(p1[-1]["reward"] + 1.0)
    assert [m["role"] for m in recs[0]["prompt"]] == ["system", "user"]


def test_cli_writes_files(run_dir, tmp_path, capsys):
    out = tmp_path / "data" / "sft" / "x.jsonl"
    assert export_sft.main([str(run_dir), "--out", str(out)]) == 0
    rows = [json.loads(x) for x in open(out)]
    assert rows and all(r["meta"]["won"] for r in rows)
    assert "1 errored/incomplete skipped" in capsys.readouterr().out
    rl = tmp_path / "data" / "rl" / "x.jsonl"
    assert export_sft.main([str(run_dir / "game_10_0.jsonl"), "--out", str(rl), "--format", "rl",
                            "--gamma", "1.0"]) == 0
    rows = [json.loads(x) for x in open(rl)]
    assert rows[0]["gamma"] == 1.0 and "return_to_go" in rows[0]


def test_gitignore_covers_data():
    from pathlib import Path

    ignore = (Path(__file__).resolve().parent.parent / ".gitignore").read_text().split()
    assert "data/sft/" in ignore and "data/rl/" in ignore and "traces/" in ignore


def test_context_is_kept_in_sft_and_rl(tmp_path):
    """LLM players send earlier turns as chat history; exports must reproduce the exact prompt."""
    ctx = [{"role": "user", "content": "obs t1"}, {"role": "assistant", "content": '{"unit":"archer"}'}]
    header = {"type": "header", "run_id": "ctx", "seed": 1, "swap": 0, "players": [{"spec": "a", "label": "a"}, {"spec": "b", "label": "b"}]}
    turn = {"type": "turn", "turn": 3, "player": 0, "player_name": "a", "player_spec": "a",
            "observation": "obs t3", "context": ctx, "system_prompt": "SYS",
            "raw_output": '{"unit":"archer","move":0,"angle_deg":40,"power":60}',
            "parsed_action": {"unit": "archer", "move": 0, "angle_deg": 40, "power": 60},
            "action_applied": {"unit": "archer", "move": 0, "angle_deg": 40, "power": 60},
            "invalid": False, "reward": 0.1, "warnings": [], "parse_errors": []}
    result = {"type": "result", "winner": 0, "turns": 1, "hp": [100, 0], "terminal_rewards": [1, -1],
              "invalid_counts": [0, 0]}
    d = tmp_path / "run"
    d.mkdir()
    (d / "game_1_0.jsonl").write_text("\n".join(json.dumps(x) for x in (header, turn, result)) + "\n")
    traces = list(iter_traces(d))
    sft = list(export_sft.sft_examples(traces))
    assert len(sft) == 1
    assert [m["content"] for m in sft[0]["messages"][:4]] == ["SYS", "obs t1", '{"unit":"archer"}', "obs t3"]
    assert sft[0]["messages"][-1]["role"] == "assistant"
    rl = list(export_sft.rl_records(traces))
    assert [m["content"] for m in rl[0]["prompt"]] == ["SYS", "obs t1", '{"unit":"archer"}', "obs t3"]
