"""Web server tests: FastAPI TestClient, bot opponents only, no network."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from siege import server
from siege.match import replay_trace
from siege.players import Decision
from siege.traces import read_trace


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SIEGE_TRACES_DIR", str(tmp_path / "web"))
    server.GAMES.clear()
    return TestClient(server.app)


def new_game(client, **kw):
    body = {"seed": 7, "opponent": "heuristic:noisy", "human_side": 0, **kw}
    r = client.post("/api/games", json=body)
    assert r.status_code == 200, r.text
    return r.json()


HUMAN = {"unit": "archer", "move": 0, "angle_deg": 45, "power": 62}


def test_index_and_static(client):
    assert "Siege Duel" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_create_game_view(client):
    v = new_game(client)
    assert v["your_turn"] and not v["done"] and v["turn"] == 0
    assert v["state"]["seed"] == 7
    assert "Turn 1/40" in v["observation"]
    assert [u["id"] for u in v["units"]] == ["archer", "ballista", "trebuchet"]
    assert all(u["ready"] for u in v["units"])
    assert v["opponent_label"] == "Heuristic bot (noisy)"
    assert client.get(f"/api/games/{v['game_id']}").json()["game_id"] == v["game_id"]


def test_random_seed_when_missing(client):
    r = client.post("/api/games", json={"opponent": "random", "human_side": 0})
    assert isinstance(r.json()["state"]["seed"], int)


def test_unknown_opponent_is_400(client):
    r = client.post("/api/games", json={"opponent": "nope", "human_side": 0})
    assert r.status_code == 400
    assert "nope" in r.json()["detail"]
    assert client.post("/api/games", json={"opponent": "human"}).status_code == 400


def test_unknown_game_is_404(client):
    assert client.get("/api/games/missing").status_code == 404
    assert client.post("/api/games/missing/ai_turn").status_code == 404


def test_turn_order_is_enforced(client):
    v = new_game(client)
    gid = v["game_id"]
    assert client.post(f"/api/games/{gid}/ai_turn").status_code == 409  # human moves first
    r = client.post(f"/api/games/{gid}/action", json=HUMAN)
    assert r.status_code == 200
    assert client.post(f"/api/games/{gid}/action", json=HUMAN).status_code == 409  # AI's turn now
    assert client.post(f"/api/games/{gid}/ai_turn").status_code == 200


def test_human_on_right_ai_moves_first(client):
    v = new_game(client, human_side=1)
    assert not v["your_turn"]
    r = client.post(f"/api/games/{v['game_id']}/ai_turn").json()
    assert r["result"]["player"] == 0 and r["your_turn"]
    assert r["log"][0]["text"].startswith("Heuristic bot (noisy):")


def test_full_game_via_api_and_trace(client, tmp_path):
    v = new_game(client, opponent="heuristic")
    gid = v["game_id"]
    steps = 0
    while not v["done"]:
        if v["your_turn"]:
            r = client.post(f"/api/games/{gid}/action", json=HUMAN)
        else:
            r = client.post(f"/api/games/{gid}/ai_turn")
        assert r.status_code == 200, r.text
        v = r.json()
        res = v["result"]
        assert res["shot"]["trajectory"], "UI needs the full trajectory to animate"
        assert v["log_line"] == v["log"][-1]["text"]
        if "ai" in v:
            assert v["ai"]["raw"] and v["ai"]["invalid"] is False
        steps += 1
        assert steps <= 40
    assert v["winner"] in (0, 1, None)
    assert client.post(f"/api/games/{gid}/action", json=HUMAN).status_code == 409

    path = tmp_path / "web" / f"game_{gid}.jsonl"
    tr = read_trace(path)
    assert tr.header["run_id"] == "web" and tr.header["seed"] == 7
    assert [p["spec"] for p in tr.header["players"]] == ["human", "heuristic"]
    assert len(tr.turns) == steps
    assert {t["player_name"] for t in tr.turns} == {"human", "heuristic"}
    assert all("trajectory" not in t["shot"] for t in tr.turns)
    assert tr.complete and tr.result["winner"] == v["winner"] and tr.result["turns"] == steps
    rep = replay_trace(path)
    assert rep.ok, rep.mismatches


def test_preview_is_partial_and_pure(client):
    v = new_game(client)
    gid = v["game_id"]
    before = client.get(f"/api/games/{gid}").json()["state"]
    req = {"unit": "trebuchet", "move": 2, "angle_deg": 50, "power": 70}
    p = client.post(f"/api/games/{gid}/preview", json=req).json()
    p2 = client.post("/api/preview", json={**req, "game_id": gid}).json()
    assert p == p2
    assert p["launch_x"] == before["castles"][0]["x"] + 40
    assert p["points"][0] == [p["launch_x"], 80.0]
    # compare with the real shot: the guide is only the first ~35% of it
    s = server.GAMES[gid].state.copy()
    server.apply_move(s, 0, 2)
    full = server.simulate_shot(s, 0, "trebuchet", 50, 70)["trajectory"]
    assert len(p["points"]) < len(full)
    assert p["points"] == full[: len(p["points"])]
    assert len(p["points"]) <= int(len(full) * 0.35) + 1
    assert client.get(f"/api/games/{gid}").json()["state"] == before
    assert client.post("/api/preview", json=req).status_code == 400


def test_cooldown_shown_in_units(client):
    v = new_game(client)
    gid = v["game_id"]
    client.post(f"/api/games/{gid}/action", json={**HUMAN, "unit": "trebuchet"})
    v = client.post(f"/api/games/{gid}/ai_turn").json()
    treb = next(u for u in v["units"] if u["id"] == "trebuchet")
    assert not treb["ready"] and treb["turns_left"] == 2


class FakeAI:
    name = "fake"

    def __init__(self, decisions):
        self.decisions = list(decisions)

    def act(self, state, player):
        d = self.decisions.pop(0)
        if isinstance(d, Exception):
            raise d
        return d


def _with_fake(client, decisions):
    v = new_game(client)
    gid = v["game_id"]
    server.GAMES[gid].opponent = FakeAI(decisions)
    client.post(f"/api/games/{gid}/action", json=HUMAN)
    return gid


def test_invalid_ai_output_is_noop(client):
    gid = _with_fake(client, [Decision(raw="I think I will aim high!", action=None, meta={"model": "fake"})])
    r = client.post(f"/api/games/{gid}/ai_turn")
    assert r.status_code == 200
    v = r.json()
    assert v["ai"]["invalid"] is True
    assert v["ai"]["parse_errors"]
    assert v["ai"]["raw"] == "I think I will aim high!"
    assert v["result"]["shot"]["outcome"] == "no_shot"
    assert "invalid" in v["log_line"]
    assert v["your_turn"]


def test_ai_reasoning_returned(client):
    raw = json.dumps({"unit": "ballista", "move": 1, "angle_deg": 40, "power": 80, "reasoning": "aim long"})
    gid = _with_fake(client, [Decision(raw=raw, action=json.loads(raw), meta={"model": "fake", "latency_s": 1.5})])
    v = client.post(f"/api/games/{gid}/ai_turn").json()
    assert v["ai"]["reasoning"] == "aim long"
    assert v["result"]["action_applied"]["unit"] == "ballista"
    tr = read_trace(server.GAMES[gid].trace.path)
    assert tr.turns[-1]["latency_s"] == 1.5 and tr.turns[-1]["raw_output"] == raw


def test_ai_transport_error_is_502_and_retryable(client):
    ok = json.dumps({"unit": "archer", "move": 0, "angle_deg": 45, "power": 60})
    gid = _with_fake(
        client,
        [
            Decision(raw="", action=None, meta={"error": "ConnectError: connection refused"}),
            RuntimeError("server exploded"),
            Decision(raw=ok, action=json.loads(ok), meta={}),
        ],
    )
    r = client.post(f"/api/games/{gid}/ai_turn")
    assert r.status_code == 502 and "connection refused" in r.json()["detail"]
    r = client.post(f"/api/games/{gid}/ai_turn")
    assert r.status_code == 502 and "server exploded" in r.json()["detail"]
    assert client.get(f"/api/games/{gid}").json()["turn"] == 1  # the AI's turn was not consumed
    r = client.post(f"/api/games/{gid}/ai_turn")
    assert r.status_code == 200 and r.json()["turn"] == 2


def test_shot_line():
    shot = {"unit": "archer", "outcome": "ground", "miss_distance": -85.3,
            "damage": {"enemy": 0, "self": 0, "wall": 0}}
    assert server.shot_line("Gemma", shot, False) == "Gemma: archer landed 85 short"
    wall = {"unit": "trebuchet", "outcome": "hit_wall", "miss_distance": -200,
            "damage": {"enemy": 0, "self": 0, "wall": 30}}
    assert server.shot_line("You", wall, False) == "You: trebuchet hit the wall for 30"
    assert "invalid" in server.shot_line("X", {"outcome": "no_shot"}, True)
