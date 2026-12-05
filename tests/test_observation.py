import json

from siege import ACTION_SCHEMA, SYSTEM_PROMPT, new_game, observe, parse_action, replay, simulate_shot, step


def test_observation_basic_fields():
    s = new_game(7)
    s.wind = 4
    o = observe(s, 0)
    assert "Turn 1/40" in o and "LEFT" in o
    assert "HP 100" in o and "x=150" in o and "x=850" in o and "Distance 700" in o
    assert f"height {s.wall['h']}" in o and "HP 60" in o
    assert "+4 (toward enemy)" in o
    assert "archer" in o and "ballista" in o and "trebuchet" in o
    assert "Your recent shots: none yet" in o
    o1 = observe(s, 1)
    assert "RIGHT" in o1 and "+4 (toward you)" in o1


def test_observation_length_bound():
    for seed in range(10):
        s = new_game(seed)
        for a in [
            {"unit": "trebuchet", "move": 3, "angle_deg": 45, "power": 80},
            {"unit": "ballista", "move": -3, "angle_deg": 33.3, "power": 91.7},
            "garbage",
            {"unit": "archer", "move": 0, "angle_deg": 90, "power": 50},
        ]:
            step(s, a)
            assert len(observe(s, 0)) <= 1200
            assert len(observe(s, 1)) <= 1200


def test_observation_cooldown_and_last_shots():
    s = new_game(7)
    step(s, {"unit": "trebuchet", "move": 0, "angle_deg": 45, "power": 80})
    step(s, "no idea")
    o0 = observe(s, 0)
    assert "trebuchet: dmg 30, blast 40, cooldown 2; NOT READY (2 more turn(s))" in o0
    assert "Enemy last shot: invalid action, no shot fired" in o0
    o1 = observe(s, 1)
    assert "invalid action, no shot fired" in o1.split("Your recent shots")[1]
    assert "Enemy last shot: trebuchet 45deg power 80" in o1


def test_shot_words_short_long_wall_hit():
    s = new_game(1)
    s.wind = 0
    s.wall["h"] = 100
    # short / long ground shots, worded with the measured distance
    s.wall["hp"] = 0
    short = simulate_shot(s, 0, "archer", 55, 70)
    assert short["outcome"] == "ground" and short["miss_distance"] < 0
    s.last_shot[0] = short
    assert f"landed {abs(short['miss_distance']):.1f} short of the enemy castle" in observe(s, 0)
    long_ = simulate_shot(s, 0, "archer", 55, 87)
    assert long_["outcome"] == "ground" and long_["miss_distance"] > 0
    s.last_shot[0] = long_
    assert "past the enemy castle" in observe(s, 0)
    s.last_shot[1] = None
    assert "Wall: destroyed" in observe(s, 0)
    # the enemy sees it from their side
    assert "past your castle" in observe(s, 1)

    s = new_game(1)
    s.wind = 0
    s.wall["h"] = 100
    r = step(s, {"unit": "archer", "move": 0, "angle_deg": 0, "power": 100})
    assert r.shot["outcome"] == "hit_wall"
    assert "hit the wall for 10" in observe(s, 0)


def test_game_over_shown():
    s = replay(3, [None] * 40)
    assert "game over: draw" in observe(s, 0)


def test_action_schema_shape():
    assert ACTION_SCHEMA["type"] == "object"
    assert ACTION_SCHEMA["additionalProperties"] is False
    assert set(ACTION_SCHEMA["required"]) == {"angle_deg", "power", "unit", "move"}
    assert "reasoning" in ACTION_SCHEMA["properties"] and "reasoning" not in ACTION_SCHEMA["required"]
    assert ACTION_SCHEMA["properties"]["unit"]["enum"] == ["archer", "ballista", "trebuchet"]
    json.dumps(ACTION_SCHEMA)


def test_system_prompt():
    assert SYSTEM_PROMPT.rstrip().endswith("Reply with only one JSON object.")
    for word in ("archer", "ballista", "trebuchet", "wind", "angle_deg", "power", "move", "40 turns"):
        assert word in SYSTEM_PROMPT
    assert len(SYSTEM_PROMPT) < 3000


def test_example_action_in_prompt_parses():
    start = SYSTEM_PROMPT.index("Action format: ") + len("Action format: ")
    line = SYSTEM_PROMPT[start:].splitlines()[0]
    r = parse_action(line)
    # unit placeholder "archer|ballista|trebuchet" is not a real unit -> falls back with a warning
    assert r.ok and r.action.angle_deg == 45.0 and r.action.power == 70.0


def test_recent_shots_listed_oldest_first_and_capped():
    s = new_game(3)
    for _ in range(6):
        step(s, {"unit": "archer", "move": 1, "angle_deg": 50, "power": 60})
        step(s, "not json")
    o = observe(s, 0)
    block = o.split("Your recent shots (oldest first):")[1].split("Enemy last shot")[0]
    lines = [l for l in block.strip().splitlines() if l.startswith("- turn")]
    assert len(lines) == 4
    assert lines[0].startswith("- turn 5 ") and lines[-1].startswith("- turn 11 ")
    assert "archer 50deg power 60" in lines[-1]
    o1 = observe(s, 1)
    assert o1.count("invalid action, no shot fired") >= 4
