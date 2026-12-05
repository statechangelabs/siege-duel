import json
import math
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from siege import (
    GameConfig,
    GameState,
    legal_units,
    new_game,
    replay,
    simulate_shot,
    state_hash,
    step,
)

ROOT = Path(__file__).resolve().parents[1]


def calm(seed=1, wall_h=None):
    s = new_game(seed)
    s.wind = 0
    if wall_h is not None:
        s.wall["h"] = wall_h
    return s


def random_actions(n, seed):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        out.append(
            {
                "unit": rng.choice(["archer", "ballista", "trebuchet"]),
                "move": rng.randint(-3, 3),
                "angle_deg": round(rng.uniform(20, 70), 2),
                "power": round(rng.uniform(40, 100), 2),
            }
        )
    return out


def find_shot(state, player, unit, want, angles=range(0, 91), powers=range(0, 101)):
    for a in angles:
        for p in powers:
            shot = simulate_shot(state, player, unit, a, p)
            if shot["outcome"] == want:
                return a, p, shot
    return None


# ----------------------------------------------------------------- setup / determinism


def test_new_game_defaults():
    s = new_game(123)
    assert s.turn == 0 and s.current_player == 0 and not s.done and s.winner is None
    assert [c["x"] for c in s.castles] == [150.0, 850.0]
    assert [c["hp"] for c in s.castles] == [100, 100]
    assert s.wall["x"] == 500 and s.wall["w"] == 30 and s.wall["hp"] == 60
    assert 60 <= s.wall["h"] <= 160 and isinstance(s.wall["h"], int)
    assert -10 <= s.wind <= 10
    assert s.cooldowns == [{"archer": 0, "ballista": 0, "trebuchet": 0}] * 2
    assert s.last_shot == [None, None] and s.history == []


def test_seeds_vary_wall_and_wind():
    walls = {new_game(seed).wall["h"] for seed in range(50)}
    winds = {new_game(seed).wind for seed in range(50)}
    assert len(walls) > 10 and len(winds) > 5
    for seed in range(200):
        s = new_game(seed)
        assert 60 <= s.wall["h"] <= 160 and -10 <= s.wind <= 10


@pytest.mark.parametrize("seed", [0, 1, 42, 9999])
def test_same_seed_same_actions_identical(seed):
    acts = random_actions(40, seed)
    a, b = new_game(seed), new_game(seed)
    for act in acts:
        if a.done:
            break
        ra, rb = step(a, act), step(b, dict(act))
        assert ra.state_hash == rb.state_hash
        assert ra.to_dict() == rb.to_dict()
    assert a.to_dict() == b.to_dict()
    assert state_hash(a) == state_hash(b)


def test_different_seeds_diverge():
    acts = random_actions(10, 5)
    hashes = {state_hash(replay(seed, acts)) for seed in range(10)}
    assert len(hashes) == 10


def test_hash_stable_across_processes():
    code = (
        "import json,random\n"
        "from siege import replay, state_hash\n"
        "rng=random.Random(3)\n"
        "acts=[{'unit':rng.choice(['archer','ballista','trebuchet']),'move':rng.randint(-3,3),"
        "'angle_deg':rng.uniform(20,70),'power':rng.uniform(40,100)} for _ in range(30)]\n"
        "print(state_hash(replay(77, acts)))\n"
    )
    outs = set()
    for hs in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hs, "PYTHONPATH": str(ROOT)}
        outs.add(subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip())
    assert len(outs) == 1 and len(outs.pop()) == 64


def test_hash_ignores_history_but_not_state():
    s = new_game(3)
    t = s.copy()
    t.history.append({"note": "x"})
    assert state_hash(s) == state_hash(t)
    t.castles[0]["hp"] -= 1
    assert state_hash(s) != state_hash(t)


# ----------------------------------------------------------------- serialization / replay


def test_json_roundtrip_fresh_mid_and_end():
    s = new_game(11)
    acts = random_actions(60, 11)
    checkpoints = [s.to_dict()]
    for i, a in enumerate(acts):
        if s.done:
            break
        step(s, a)
        if i in (0, 5, 17):
            checkpoints.append(s.to_dict())
    checkpoints.append(s.to_dict())
    for d in checkpoints:
        text = json.dumps(d)
        restored = GameState.from_dict(json.loads(text))
        assert restored.to_dict() == d
        assert GameState.from_json(restored.to_json()).to_dict() == d


def test_restored_state_steps_identically():
    s = new_game(21)
    acts = random_actions(40, 21)
    for a in acts[:7]:
        step(s, a)
    r = GameState.from_dict(json.loads(json.dumps(s.to_dict())))
    for a in acts[7:]:
        if s.done:
            break
        ra, rb = step(s, a), step(r, a)
        assert ra.to_dict() == rb.to_dict()
    assert s.to_dict() == r.to_dict()


def test_custom_config_roundtrip():
    cfg = GameConfig(max_turns=10, vmax=300.0)
    s = new_game(5, cfg)
    step(s, {"unit": "archer", "angle_deg": 45, "power": 60, "move": 1})
    r = GameState.from_dict(json.loads(json.dumps(s.to_dict())))
    assert r.config == cfg and r.to_dict() == s.to_dict()


def test_replay_matches_manual_and_stops_at_end():
    acts = random_actions(100, 8) + [None, "garbage"]
    s = new_game(8)
    for a in acts:
        if s.done:
            break
        step(s, a)
    r = replay(8, acts)
    assert r.to_dict() == s.to_dict()
    assert r.done and len(r.history) <= 40


def test_replay_accepts_mixed_inputs():
    acts = [
        {"unit": "archer", "move": 0, "angle_deg": 45, "power": 70},
        '```json\n{"unit": "ballista", "move": 1, "angle_deg": 40, "power": 80}\n```',
        None,
        "not json",
    ]
    s = replay(4, acts)
    assert s.turn == 4
    assert [h["invalid"] for h in s.history] == [False, False, True, True]


def test_step_after_done_raises():
    s = replay(1, [None] * 40)
    assert s.done
    with pytest.raises(ValueError):
        step(s, None)


# ----------------------------------------------------------------- turn flow


def test_turn_flow_and_wind_reroll():
    s = new_game(9)
    winds = [s.wind]
    for i in range(6):
        assert s.current_player == i % 2
        step(s, None)
        assert s.turn == i + 1
        winds.append(s.wind)
    expected = [random.Random(f"9:{t}").randint(-10, 10) for t in range(7)]
    assert winds == expected


def test_invalid_action_is_noop():
    s = new_game(2)
    before = s.to_dict()
    r = step(s, "I refuse to play")
    assert r.invalid and r.action_applied is None and r.reward == -0.1
    assert r.shot["outcome"] == "no_shot" and r.shot["miss_distance"] is None
    assert s.castles == before["castles"] and s.wall == before["wall"]
    assert s.turn == 1 and s.current_player == 1
    assert s.last_shot[0]["outcome"] == "no_shot"
    assert s.history[-1]["invalid"] is True and s.history[-1]["action"] is None


def test_cooldowns():
    s = new_game(6)
    shot = {"move": 0, "angle_deg": 45, "power": 60}
    r = step(s, {**shot, "unit": "trebuchet"})  # p0 turn 0
    assert r.action_applied["unit"] == "trebuchet"
    assert s.cooldowns[0]["trebuchet"] == 2
    assert legal_units(s, 0) == ["archer", "ballista"]
    step(s, None)  # p1
    r = step(s, {**shot, "unit": "trebuchet"})  # p0 turn 2: blocked -> archer
    assert r.action_applied["unit"] == "archer" and any("cooldown" in w for w in r.warnings)
    assert r.warnings and not r.parse.warnings
    assert s.cooldowns[0]["trebuchet"] == 1
    step(s, None)
    r = step(s, {**shot, "unit": "ballista"})  # p0 turn 4: trebuchet still blocked; fire ballista
    assert r.action_applied["unit"] == "ballista"
    assert s.cooldowns[0] == {"archer": 0, "ballista": 1, "trebuchet": 0}
    step(s, None)
    r = step(s, {**shot, "unit": "ballista"})  # p0 turn 6: ballista blocked -> archer
    assert r.action_applied["unit"] == "archer"
    step(s, None)
    r = step(s, {**shot, "unit": "trebuchet"})  # p0 turn 8: trebuchet available again
    assert r.action_applied["unit"] == "trebuchet" and not r.warnings
    # the other player's cooldowns are independent
    assert s.cooldowns[1] == {"archer": 0, "ballista": 0, "trebuchet": 0}


def test_invalid_turn_still_ticks_cooldown():
    s = new_game(6)
    step(s, {"unit": "trebuchet", "move": 0, "angle_deg": 45, "power": 60})
    step(s, None)
    step(s, None)  # p0 invalid turn counts as one of the N turns
    assert s.cooldowns[0]["trebuchet"] == 1


def test_warning_penalty_in_reward():
    s = calm()
    r = step(s, {"move": 0, "angle_deg": 45, "power": 300})  # missing unit + clamped power
    assert len(r.warnings) == 2
    dmg = r.shot["damage"]
    assert r.reward == pytest.approx((dmg["enemy"] - dmg["self"]) / 100 - 0.04)


@pytest.mark.parametrize(
    "player,moves,expected",
    [
        (0, [-3, -3, -3], 60.0),   # away from enemy, clamped at 60
        (0, [3] * 6, 400.0),       # toward enemy, clamped at 400
        (0, [2, -1], 170.0),
        (1, [3] * 6, 600.0),       # toward enemy = -x, clamped at 600
        (1, [-3, -3], 940.0),      # away from enemy = +x, clamped at 940
        (1, [1], 830.0),
    ],
)
def test_move_range_clamping(player, moves, expected):
    s = new_game(13)
    for m in moves:
        if s.current_player != player:
            step(s, None)
        # angle 90 power 0 would self-hit; use a harmless shot straight out of bounds over the enemy
        step(s, {"unit": "archer", "move": m, "angle_deg": 45, "power": 100})
        if s.done:
            break
    assert s.castles[player]["x"] == expected
    assert s.history[-1]["action"]["move"] == moves[-1]


def test_move_shifts_launch_point():
    s = calm()
    r = step(s, {"unit": "archer", "move": 2, "angle_deg": 45, "power": 50})
    assert r.shot["launch_x"] == 190.0 and r.shot["trajectory"][0] == [190.0, 80.0]


# ----------------------------------------------------------------- physics


def test_tuning_every_unit_can_clear_tallest_wall():
    for player in (0, 1):
        s = calm(wall_h=160)
        for unit in ("archer", "ballista", "trebuchet"):
            found = find_shot(s, player, unit, "hit_castle")
            assert found is not None, (player, unit)
            a, p, shot = found
            assert shot["damage"]["enemy"] == s.config.units[unit]["damage"]
            assert max(pt[1] for pt in shot["trajectory"]) > 160


def test_tuning_archer_full_power_45_goes_out():
    for player in (0, 1):
        shot = simulate_shot(calm(), player, "archer", 45, 100)
        assert shot["outcome"] == "out"
        assert shot["miss_distance"] > 0
        assert shot["damage"] == {"enemy": 0, "self": 0, "wall": 0}


def test_flight_matches_closed_form():
    # no wall, no wind: ground impact close to the analytic range from launch height 80
    s = calm()
    s.wall["hp"] = 0
    s.wall["h"] = 0
    s.castles[1]["x"] = 2000.0  # move the enemy out of the way
    s.config = GameConfig(width=5000.0)
    v = 0.6 * 330
    a = math.radians(40)
    vx, vy = v * math.cos(a), v * math.sin(a)
    t = (vy + math.sqrt(vy * vy + 2 * 100 * 80)) / 100
    expected = 150 + vx * t
    shot = simulate_shot(s, 0, "archer", 40, 60)
    assert shot["outcome"] == "ground"
    assert abs(shot["impact_x"] - expected) < 5


def test_angle_90_lands_on_own_castle():
    for player in (0, 1):
        s = calm()
        if player == 1:
            step(s, None)
            s.wind = 0
        r = step(s, {"unit": "archer", "move": 0, "angle_deg": 90, "power": 50})
        assert r.shot["outcome"] == "self_hit"
        assert r.shot["damage"] == {"enemy": 0, "self": 10, "wall": 0}
        assert s.castles[player]["hp"] == 90
        assert r.reward == pytest.approx(-0.1)
        assert r.shot["miss_distance"] < 0


def test_power_zero_drops_on_own_castle():
    s = calm()
    shot = simulate_shot(s, 0, "trebuchet", 45, 0)
    assert shot["outcome"] == "self_hit" and shot["damage"]["self"] == 30


def test_angle_zero():
    s = calm(wall_h=100)
    # too slow to leave the own castle before dropping: lands on it
    weak = simulate_shot(s, 0, "archer", 0, 20)
    assert weak["outcome"] == "self_hit" and weak["damage"]["self"] == 10
    # medium flat shot falls short on open ground
    mid = simulate_shot(s, 0, "archer", 0, 60)
    assert mid["outcome"] == "ground" and mid["miss_distance"] < 0
    assert mid["trajectory"][1][1] < 80  # never rises
    # flat full-power shot is too low to clear the wall
    assert simulate_shot(s, 0, "archer", 0, 100)["outcome"] == "hit_wall"


def test_blast_falloff():
    s = calm()
    s.wall["hp"] = 0
    s.wall["h"] = 0
    seen_partial = seen_zero = False
    for p10 in range(600, 1000):
        shot = simulate_shot(s, 0, "trebuchet", 45, p10 / 10)
        if shot["outcome"] != "ground":
            continue
        d = abs(shot["miss_distance"])
        expected = round(30 * (1 - d / 40)) if d < 40 else 0
        assert abs(shot["damage"]["enemy"] - expected) <= 1  # impact_x is rounded to 0.1
        seen_partial |= 0 < shot["damage"]["enemy"] < 30
        seen_zero |= shot["damage"]["enemy"] == 0
    assert seen_partial and seen_zero


def test_wall_hit_and_destroyed_then_shots_pass():
    s = calm(seed=3, wall_h=120)
    act = {"unit": "archer", "move": 0, "angle_deg": 0, "power": 100}
    for i in range(6):
        s.wind = 0
        r = step(s, act)
        assert r.shot["outcome"] == "hit_wall"
        assert r.shot["damage"] == {"enemy": 0, "self": 0, "wall": 10}
        assert r.shot["miss_distance"] < 0
        step(s, None)
    assert s.wall["hp"] == 0 and s.wall["h"] == 0
    s.wind = 0
    r = step(s, act)
    assert r.shot["outcome"] == "ground" and r.shot["impact_x"] > 515


def test_wall_damage_capped():
    s = calm(wall_h=120)
    s.wall["hp"] = 5
    r = step(s, {"unit": "trebuchet", "move": 0, "angle_deg": 0, "power": 100})
    assert r.shot["outcome"] == "hit_wall" and r.shot["damage"]["wall"] == 5
    assert s.wall == {"x": 500.0, "w": 30.0, "h": 0, "hp": 0}


def test_direct_hit_both_players():
    for player in (0, 1):
        s = calm(wall_h=100)
        if player == 1:
            step(s, None)
            s.wind = 0
        a, p, _ = find_shot(s, player, "ballista", "hit_castle")
        r = step(s, {"unit": "ballista", "move": 0, "angle_deg": a, "power": p})
        assert r.shot["outcome"] == "hit_castle"
        assert r.shot["miss_distance"] == 0
        assert r.shot["damage"] == {"enemy": 18, "self": 0, "wall": 0}
        assert s.castles[1 - player]["hp"] == 82
        assert r.reward == pytest.approx(0.18)


def test_miss_distance_sign_short_and_long():
    for player in (0, 1):
        s = calm(wall_h=60)
        s.wall["hp"] = 0
        s.wall["h"] = 0
        enemy_x = s.castles[1 - player]["x"]
        shorts, longs = [], []
        for p2 in range(120, 201):
            shot = simulate_shot(s, player, "archer", 55, p2 / 2)
            if shot["outcome"] == "ground":
                rel = (shot["impact_x"] - enemy_x) * (1 if player == 0 else -1)
                if rel < -30:
                    shorts.append(shot)
                    assert shot["miss_distance"] == pytest.approx(rel + 30, abs=0.11)
                elif rel > 30:
                    longs.append(shot)
                    assert shot["miss_distance"] == pytest.approx(rel - 30, abs=0.11)
        assert shorts and all(sh["miss_distance"] < 0 for sh in shorts)
        assert longs and all(sh["miss_distance"] > 0 for sh in longs)


def test_wind_pushes_projectile():
    s = calm()
    base = simulate_shot(s, 0, "archer", 45, 60)["impact_x"]
    tail = simulate_shot(s, 0, "archer", 45, 60, wind=10)["impact_x"]
    head = simulate_shot(s, 0, "archer", 45, 60, wind=-10)["impact_x"]
    assert head < base < tail
    # ballista is much less affected than archer
    b0 = simulate_shot(s, 0, "ballista", 45, 50)["impact_x"]
    b1 = simulate_shot(s, 0, "ballista", 45, 50, wind=10)["impact_x"]
    assert (b1 - b0) < (tail - base)


def test_simulate_shot_is_pure():
    s = new_game(17)
    before = json.dumps(s.to_dict(), sort_keys=True)
    simulate_shot(s, 0, "trebuchet", 50, 80)
    simulate_shot(s, 1, "archer", 90, 50, wind=-10)
    assert json.dumps(s.to_dict(), sort_keys=True) == before


def test_trajectory_sampling_and_rounding():
    shot = simulate_shot(calm(), 0, "archer", 50, 70)
    traj = shot["trajectory"]
    assert traj[0] == [150.0, 80.0]
    assert traj[-1] == [shot["impact_x"], shot["impact_y"]]
    for x, y in traj:
        assert round(x, 1) == x and round(y, 1) == y


# ----------------------------------------------------------------- game end


def test_max_turns_draw():
    s = replay(31, [None] * 50)
    assert s.done and s.turn == 40 and s.winner is None
    assert s.terminal_rewards == [0.0, 0.0]


def test_max_turns_hp_tiebreak():
    s = new_game(31)
    for _ in range(39):
        step(s, None)
    s.castles[0]["hp"] = 40
    s.castles[1]["hp"] = 55
    r = step(s, None)
    assert r.done and r.winner == 1 and s.turn == 40
    assert r.terminal_rewards == [-1.0, 1.0]


def test_kill_wins_immediately():
    s = calm(wall_h=100)
    s.castles[1]["hp"] = 5
    a, p, _ = find_shot(s, 0, "archer", "hit_castle")
    r = step(s, {"unit": "archer", "move": 0, "angle_deg": a, "power": p})
    assert r.done and r.winner == 0 and s.castles[1]["hp"] == 0
    assert r.shot["damage"]["enemy"] == 5  # damage capped by remaining HP
    assert r.terminal_rewards == [1.0, -1.0]


def test_self_kill_loses():
    s = calm()
    s.castles[0]["hp"] = 3
    r = step(s, {"unit": "archer", "move": 0, "angle_deg": 90, "power": 50})
    assert r.done and r.winner == 1 and s.castles[0]["hp"] == 0


def test_simultaneous_zero_hp_shooter_loses():
    s = calm()
    s.wall["hp"] = 0
    s.wall["h"] = 0
    s.castles[0]["x"] = 300.0
    s.castles[1]["x"] = 380.0  # edges at 330 and 350: one blast can reach both
    s.castles[0]["hp"] = 5
    s.castles[1]["hp"] = 5
    found = None
    for a in range(60, 90):
        for p2 in range(0, 200):
            shot = simulate_shot(s, 0, "trebuchet", a, p2 / 2)
            if shot["outcome"] == "ground" and shot["damage"]["enemy"] > 0 and shot["damage"]["self"] > 0:
                found = (a, p2 / 2)
                break
        if found:
            break
    assert found is not None
    r = step(s, {"unit": "trebuchet", "move": 0, "angle_deg": found[0], "power": found[1]})
    assert s.castles[0]["hp"] == 0 and s.castles[1]["hp"] == 0
    assert r.done and r.winner == 1


def test_history_records():
    s = replay(10, [{"unit": "archer", "move": 1, "angle_deg": 45, "power": 60}, None])
    h0, h1 = s.history
    assert h0["player"] == 0 and h0["turn"] == 0 and h0["action"]["move"] == 1 and not h0["invalid"]
    assert set(h0) == {"turn", "player", "action", "invalid", "outcome", "damage", "shot"}
    assert h1["player"] == 1 and h1["invalid"] and h1["outcome"] == "no_shot"


def test_full_random_games_are_consistent():
    for seed in range(20):
        s = new_game(seed)
        acts = random_actions(40, seed + 100)
        for a in acts:
            if s.done:
                break
            r = step(s, a)
            for c in s.castles:
                assert 0 <= c["hp"] <= 100
            assert r.shot["outcome"] in ("hit_castle", "hit_wall", "ground", "out", "self_hit")
            json.dumps(r.to_dict())
        assert s.done
