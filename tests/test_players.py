"""Player tests. No network and no model: SDK/HTTP layers are faked.

Tests that need the real engine are skipped until siege.engine exists.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from siege.players import (Decision, HeuristicPlayer, HumanPlayer, RandomPlayer, make_player)
from siege.players import claude as claude_mod
from siege.players import gemma as gemma_mod
from siege.players import heuristic as heur_mod
from siege.players.llm import Memory, extract_json, strict_schema

FAKE_SCHEMA = {
    "type": "object",
    "properties": {
        "unit": {"type": "string", "enum": ["archer", "ballista", "trebuchet"]},
        "move": {"type": "integer", "minimum": -3, "maximum": 3},
        "angle_deg": {"type": "number", "minimum": 0, "maximum": 90},
        "power": {"type": "number", "minimum": 0, "maximum": 100},
        "reasoning": {"type": "string", "maxLength": 400},
    },
    "required": ["unit", "move", "angle_deg", "power"],
}
FAKE_SYSTEM = "Rules. Reply with only one JSON object."
ACTION = {"unit": "archer", "move": 0, "angle_deg": 45, "power": 70}


def fake_observe(state, player):
    return f"turn {state.turn} seed {state.seed} player {player}"


def fake_state(seed=1, turn=0, cooldowns=None):
    return SimpleNamespace(seed=seed, turn=turn, wind=0, current_player=turn % 2,
                           cooldowns=cooldowns or [{}, {}])


@pytest.fixture
def fake_prompts(monkeypatch):
    fn = lambda: (FAKE_SYSTEM, FAKE_SCHEMA, fake_observe)  # noqa: E731
    monkeypatch.setattr(claude_mod, "prompts", fn)
    monkeypatch.setattr(gemma_mod, "prompts", fn)


# ---------------------------------------------------------------- registry

@pytest.mark.parametrize("spec,cls,name", [
    ("random", RandomPlayer, "random:0"),
    ("random:7", RandomPlayer, "random:7"),
    ("heuristic", HeuristicPlayer, "heuristic"),
    ("heuristic:noisy", HeuristicPlayer, "heuristic:noisy"),
    ("claude", claude_mod.ClaudePlayer, "claude:claude-sonnet-5-5"),
    ("claude:claude-haiku-5-5", claude_mod.ClaudePlayer, "claude:claude-haiku-5-5"),
    ("gemma", gemma_mod.GemmaPlayer, "gemma:e4b"),
    ("gemma:e2b", gemma_mod.GemmaPlayer, "gemma:e2b"),
    ("gemma:e4b", gemma_mod.GemmaPlayer, "gemma:e4b"),
    ("human", HumanPlayer, "human"),
])
def test_make_player(spec, cls, name):
    p = make_player(spec)
    assert isinstance(p, cls) and p.name == name


def test_make_player_details():
    assert make_player("heuristic:noisy").noise > 0
    assert make_player("heuristic").noise == 0
    assert make_player("gemma", temperature=0.2).temperature == 0.2
    assert make_player("gemma").temperature == gemma_mod.BATCH_TEMPERATURE
    for bad in ("nope", "gemma:e9b", "heuristic:weird", "random:x"):
        with pytest.raises(ValueError):
            make_player(bad)
    with pytest.raises(RuntimeError):
        make_player("human").act(fake_state(), 0)
    d = HumanPlayer.decide(ACTION)
    assert d.action == ACTION and json.loads(d.raw) == ACTION


# ---------------------------------------------------------------- random

def test_random_player_is_seeded_and_in_range():
    a = [RandomPlayer(3).act(fake_state(), 0).action for _ in range(1)]
    p1, p2 = RandomPlayer(3), RandomPlayer(3)
    s = fake_state(cooldowns=[{"trebuchet": 2}, {}])
    seq1 = [p1.act(s, 0) for _ in range(50)]
    seq2 = [p2.act(s, 0) for _ in range(50)]
    assert [d.action for d in seq1] == [d.action for d in seq2]
    assert a[0] == seq1[0].action
    for d in seq1:
        act = d.action
        assert isinstance(d, Decision) and json.loads(d.raw) == act
        assert act["unit"] in ("archer", "ballista")  # trebuchet on cooldown
        assert -3 <= act["move"] <= 3 and 0 <= act["angle_deg"] <= 90 and 0 <= act["power"] <= 100


# ---------------------------------------------------------------- heuristic (fake physics)

def test_heuristic_search_finds_hit_window_center():
    def sim(unit, a, p):
        hit = abs(a - 41) <= 2 and abs(p - 67) <= 2
        miss = 0.0 if hit else (p - 67) * 5 + (a - 41)
        return {"outcome": "hit_castle" if hit else "ground", "miss_distance": miss,
                "damage": {"enemy": 30 if hit else 0, "self": 0, "wall": 0}}

    score, a, p, shot = heur_mod.search(sim, "trebuchet")
    assert shot["outcome"] == "hit_castle" and score[0]
    assert abs(a - 41) <= 1 and abs(p - 67) <= 1


def test_heuristic_prefers_trebuchet_and_falls_back(monkeypatch):
    calls = []

    def factory(state, player):
        def sim(unit, a, p):
            calls.append(unit)
            ok = unit != "trebuchet" or not state.cooldowns[player].get("trebuchet")
            hit = ok and abs(a - 30) <= 2 and abs(p - 80) <= 2
            return {"outcome": "hit_castle" if hit else "ground", "miss_distance": 0 if hit else 50,
                    "damage": {"enemy": 10 if hit else 0, "self": 0, "wall": 0}}
        return sim

    monkeypatch.setattr(heur_mod, "make_simulator", factory)
    d = HeuristicPlayer().act(fake_state(), 0)
    assert d.action["unit"] == "trebuchet" and set(calls) == {"trebuchet"}
    d = HeuristicPlayer().act(fake_state(cooldowns=[{"trebuchet": 1}, {}]), 0)
    assert d.action["unit"] == "ballista"


def test_heuristic_noise_perturbs_deterministically(monkeypatch):
    def factory(state, player):
        return lambda u, a, p: {"outcome": "hit_castle" if (a, p) == (40.0, 70.0) else "ground",
                                "miss_distance": 0 if (a, p) == (40.0, 70.0) else 99,
                                "damage": {"enemy": 1 if (a, p) == (40.0, 70.0) else 0, "self": 0}}
    monkeypatch.setattr(heur_mod, "make_simulator", factory)
    exact = HeuristicPlayer().act(fake_state(), 0).action
    assert (exact["angle_deg"], exact["power"]) == (40.0, 70.0)
    n1 = HeuristicPlayer(noise=4, seed=5).act(fake_state(), 0).action
    n2 = HeuristicPlayer(noise=4, seed=5).act(fake_state(), 0).action
    assert n1 == n2 and (n1["angle_deg"], n1["power"]) != (40.0, 70.0)


# ---------------------------------------------------------------- shared LLM helpers

def test_extract_json_tolerates_fences_and_prose():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Sure!\n```json\n{"angle_deg": 40, "power": 60}\n```') == {"angle_deg": 40, "power": 60}
    assert extract_json("no json {here") is None
    assert extract_json("") is None and extract_json(None) is None


def test_strict_schema_drops_constraints():
    s = strict_schema(FAKE_SCHEMA)
    assert s["additionalProperties"] is False
    assert "minimum" not in s["properties"]["move"] and "maxLength" not in s["properties"]["reasoning"]
    assert "minimum" in FAKE_SCHEMA["properties"]["move"]  # original untouched


def test_memory_caps_and_resets():
    m = Memory(max_turns=2)
    for t in range(0, 8, 2):
        m.sync(fake_state(turn=t), 0)
        m.add(f"obs{t}", f"reply{t}")
    m.sync(fake_state(turn=8), 0)
    msgs = m.messages("obs8")
    assert [x["content"] for x in msgs] == ["obs4", "reply4", "obs6", "reply6", "obs8"]
    assert [x["role"] for x in msgs] == ["user", "assistant", "user", "assistant", "user"]
    m.sync(fake_state(seed=2, turn=10), 0)  # new game
    assert m.messages("x") == [{"role": "user", "content": "x"}]
    m.add("a", "b")
    m.sync(fake_state(seed=2, turn=0), 0)  # same seed, restarted
    assert m.turns == []


# ---------------------------------------------------------------- Claude (fake SDK)

class FakeMessages:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def claude_response(text, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""),
                                    SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=321, output_tokens=45),
                           stop_reason=stop, model="claude-sonnet-5-5")


def fake_claude_client(outcomes):
    msgs = FakeMessages(outcomes)
    return SimpleNamespace(messages=msgs, beta=SimpleNamespace(messages=msgs)), msgs


def conn_error():
    import anthropic
    import httpx2

    return anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.invalid"))


def test_claude_request_shape_and_decision(fake_prompts):
    client, msgs = fake_claude_client([claude_response(json.dumps(ACTION))])
    p = claude_mod.ClaudePlayer(client=client)
    d = p.act(fake_state(), 0)
    assert d.action == ACTION and d.raw == json.dumps(ACTION)
    assert d.meta["tokens"] == {"input": 321, "output": 45} and d.meta["error"] is None
    assert d.meta["latency_s"] >= 0 and d.meta["model"] == "claude-sonnet-5-5"
    kw = msgs.calls[0]
    assert kw["model"] == "claude-sonnet-5-5" and kw["system"] == FAKE_SYSTEM
    assert kw["messages"] == [{"role": "user", "content": "turn 0 seed 1 player 0"}]
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    assert "minimum" not in fmt["schema"]["properties"]["angle_deg"]
    assert kw["fallbacks"] == "default" and claude_mod.FALLBACK_BETA in kw["betas"]
    assert "tool_choice" not in kw and "temperature" not in kw


def test_claude_memory_is_capped(fake_prompts):
    n = 9
    client, msgs = fake_claude_client([claude_response(json.dumps(ACTION)) for _ in range(n)])
    p = claude_mod.ClaudePlayer(client=client, memory_turns=6)
    for t in range(n):
        p.act(fake_state(turn=2 * t), 0)
    last = msgs.calls[-1]["messages"]
    assert len(last) == 2 * 6 + 1
    assert last[0]["content"] == "turn 4 seed 1 player 0"  # turns 0 and 2 dropped
    assert last[1] == {"role": "assistant", "content": json.dumps(ACTION)}
    assert last[-1]["content"] == f"turn {2 * (n - 1)} seed 1 player 0"


def test_claude_retries_then_succeeds(fake_prompts, monkeypatch):
    monkeypatch.setattr(claude_mod.time, "sleep", lambda s: None)
    client, msgs = fake_claude_client([conn_error(), conn_error(), claude_response('{"angle_deg":10,"power":5}')])
    d = claude_mod.ClaudePlayer(client=client).act(fake_state(), 0)
    assert d.action == {"angle_deg": 10, "power": 5} and d.meta["attempts"] == 3


def test_claude_gives_up_after_max_retries(fake_prompts, monkeypatch):
    monkeypatch.setattr(claude_mod.time, "sleep", lambda s: None)
    client, msgs = fake_claude_client([conn_error() for _ in range(4)])
    d = claude_mod.ClaudePlayer(client=client, max_retries=3).act(fake_state(), 0)
    assert d.action is None and d.raw == "" and "APIConnectionError" in d.meta["error"]
    assert len(msgs.calls) == 4


def test_claude_garbage_and_refusal(fake_prompts):
    client, _ = fake_claude_client([claude_response("I'd rather not."), claude_response("", stop="refusal")])
    p = claude_mod.ClaudePlayer(client=client)
    assert p.act(fake_state(), 0).action is None
    d = p.act(fake_state(turn=2), 0)
    assert d.action is None and d.meta["error"] == "refusal"


def test_claude_never_exposes_key(fake_prompts, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-SECRET")
    client, _ = fake_claude_client([claude_response(json.dumps(ACTION))])
    d = claude_mod.ClaudePlayer(client=client).act(fake_state(), 0)
    assert "SECRET" not in json.dumps(d.meta) + d.raw


# ---------------------------------------------------------------- Gemma (fake HTTP)

class FakeResp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text or json.dumps(data)

    def json(self):
        return self._data


def gemma_ok(content):
    return FakeResp(200, {"model": "gemma-4-e4b",
                          "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 400, "completion_tokens": 30},
                          "timings": {"prompt_ms": 50.0, "predicted_ms": 300.0, "predicted_per_second": 100.0}})


class FakeHttp:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def post(self, url, json=None):
        self.calls.append((url, json))
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def test_gemma_request_shape_and_decision(fake_prompts, monkeypatch):
    monkeypatch.delenv("GEMMA_BASE_URL", raising=False)
    http = FakeHttp([gemma_ok(json.dumps(ACTION))])
    p = gemma_mod.GemmaPlayer(http=http)
    d = p.act(fake_state(), 1)
    assert d.action == ACTION and d.meta["tokens"] == {"input": 400, "output": 30}
    url, body = http.calls[0]
    assert url == "http://127.0.0.1:8081/v1/chat/completions"
    assert body["messages"][0] == {"role": "system", "content": FAKE_SYSTEM}
    assert body["messages"][1] == {"role": "user", "content": "turn 0 seed 1 player 1"}
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == FAKE_SCHEMA
    assert body["temperature"] == 0.7


def test_gemma_base_url_from_env(fake_prompts, monkeypatch):
    monkeypatch.setenv("GEMMA_BASE_URL", "http://localhost:9999/v1/")
    http = FakeHttp([gemma_ok(json.dumps(ACTION))])
    gemma_mod.GemmaPlayer(http=http).act(fake_state(), 0)
    assert http.calls[0][0] == "http://localhost:9999/v1/chat/completions"


def test_gemma_degrades_response_format(fake_prompts):
    http = FakeHttp([FakeResp(400, text="json_schema not supported"),
                     FakeResp(400, text="response_format not supported"),
                     gemma_ok("Here you go: " + json.dumps(ACTION))])
    p = gemma_mod.GemmaPlayer(http=http)
    d = p.act(fake_state(), 0)
    assert d.action == ACTION and p.mode == "text" and len(d.meta["mode_fallbacks"]) == 2
    assert [c[1].get("response_format", {}).get("type") for c in http.calls] == ["json_schema", "json_object", None]


def test_gemma_retries_transport_errors_and_shares_memory(fake_prompts, monkeypatch):
    import httpx

    monkeypatch.setattr(gemma_mod.time, "sleep", lambda s: None)
    http = FakeHttp([httpx.ConnectError("down"), gemma_ok(json.dumps(ACTION)), gemma_ok("{bad")])
    p = gemma_mod.GemmaPlayer(http=http, memory_turns=6)
    assert p.act(fake_state(turn=0), 0).meta["attempts"] == 2
    d = p.act(fake_state(turn=2), 0)
    assert d.action is None and "no JSON" in d.meta["error"]
    msgs = http.calls[-1][1]["messages"]
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]


def test_gemma_unreachable(fake_prompts, monkeypatch):
    import httpx

    monkeypatch.setattr(gemma_mod.time, "sleep", lambda s: None)
    http = FakeHttp([httpx.ConnectError("down")] * 4)
    d = gemma_mod.GemmaPlayer(http=http, max_retries=3).act(fake_state(), 0)
    assert d.action is None and "ConnectError" in d.meta["error"] and len(http.calls) == 4


# ---------------------------------------------------------------- with the real engine

def _engine():
    return pytest.importorskip("siege.engine", reason="engine not landed yet")


def test_heuristic_hits_on_real_engine():
    engine = _engine()
    hits = 0
    for seed in range(5):
        state = engine.new_game(seed)
        d = HeuristicPlayer().act(state, state.current_player)
        r = engine.step(state, d.action)
        hits += r.shot["outcome"] == "hit_castle"
    assert hits >= 4


def test_heuristic_beats_random_on_real_engine():
    engine = _engine()
    wins = 0
    games = 10
    for seed in range(games):
        state = engine.new_game(seed)
        seats = [HeuristicPlayer(), RandomPlayer(seed)] if seed % 2 == 0 else [RandomPlayer(seed), HeuristicPlayer()]
        h = 0 if seed % 2 == 0 else 1
        while not state.done:
            p = state.current_player
            engine.step(state, seats[p].act(state, p).action)
        wins += state.winner == h
    assert wins >= 8


def test_llm_players_on_real_observation(monkeypatch):
    engine = _engine()
    pytest.importorskip("siege.observation", reason="observation not landed yet")
    state = engine.new_game(3)
    client, msgs = fake_claude_client([claude_response(json.dumps(ACTION))])
    d = claude_mod.ClaudePlayer(client=client).act(state, 0)
    assert d.action == ACTION
    r = engine.step(state, d.action)
    assert not r.invalid
