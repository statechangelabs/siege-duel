# siege-duel: genre research

siege-duel is an original game. It borrows only genre mechanics from the games below. It uses none of their names, characters, art, levels or numbers. The rules are in [spec.md](spec.md).

## The genre in one paragraph

"Artillery games" are usually two-player, usually turn-based games in which cannons or tanks try to destroy each other. Early versions asked the player for the turret **angle** and shot **power** and nothing else ([Wikipedia: Artillery game](https://en.wikipedia.org/wiki/Artillery_game)). Every game below adds a few things to that core: wind, destructible terrain, movement, unit or weapon choice, and more than one target.

## Reference games

| Game | What it adds to angle + power | Sources |
|---|---|---|
| **Castle Busters** (mobile, 2025) | Castle vs castle with "physics-based artillery". You draft a crew of heroes with different abilities (some deal damage, some buff, some revive). Castles can be fortified with walls and gadgets, and the castle is "on wheels". Walls blast apart and towers collapse to expose heroes. You win by "taking out their entire crew or turning their castle into rubble". The App Store calls it turn-based, but an IGDB-derived listing says real-time, so the sources disagree. Reviewers say unit placement dominates and that most heroes "do essentially the same thing". | [App Store](https://apps.apple.com/us/app/castle-busters/id6746328263), [NextQuest](https://nextquest.dev/games/castle-busters) |
| **Scorched Earth** (1991) | Tanks on 2D terrain. You set angle and power each turn. It added wind, destructible terrain, a weapon shop and many settings, and it became the template for later artillery games. | [Wikipedia](https://en.wikipedia.org/wiki/Scorched_Earth_(video_game)), [GOG](https://www.gog.com/dreamlist/game/scorched-earth-1991) |
| **Worms** (1995 onward) | Teams of units on fully destructible terrain, where explosions carve circular craters. Turns are timed. Some weapons are pushed by gravity and wind, while others fire straight. A turn ends after firing or taking damage. There are 20+ weapons, and sets of allowed weapons can be saved as "schemes". | [Wikipedia](https://en.wikipedia.org/wiki/Worms_(video_game)), [Giant Bomb](https://www.giantbomb.com/worms/3030-2007/) |
| **Pocket Tanks** | Two tanks, many weapons, and limited movement: a small fixed step, up to 4 times per game. Weapons can also add or remove dirt. Score is based on damage. | [Wikipedia](https://en.wikipedia.org/wiki/Pocket_Tanks), [Giant Bomb](https://giantbomb.com/wiki/Games/Pocket_Tanks) |
| **Gunbound** | You move, then set angle and power. Turn order comes from a **delay** value: heavier weapons and items push your next turn later. Wind changes every few turns. | [official guide](https://gunbound.gnjoy.asia/guides/gameplay/EN), [Wikipedia](https://en.wikipedia.org/wiki/Gunbound) |
| **Bowmasters** | A 1v1 duel where you drag to set power and angle. Every character has the same HP, but their projectiles differ. Straight, fast projectiles hit hard but are hard to land. Round, slow ones are easier to land but weaker. Headshots deal more damage. | [Prima Games](https://primagames.com/tips/bowmasters-tips-and-tricks), [HyperX](https://blog.hyperx.com/article/2624/bowmasters-cheats-tips-and-strategy-guide) |
| **Angry Birds-style siege** | You shoot from a fixed slingshot (angle + speed) at rigid-body structures that collapse. Weak points matter. The game is single-player and has no opponent turn. | [Wikipedia](https://en.wikipedia.org/wiki/Angry_Birds_(video_game)), [complexity paper](https://arxiv.org/abs/1812.07793) |

## Core mechanics across the genre

- **Bases and HP.** Each side has an HP pool, either per castle or tank (Scorched Earth, Pocket Tanks, Bowmasters) or per unit (Worms, Castle Busters crews). Castle games put HP into structures as well, and destroying a wall opens new lines of fire.
- **Movement.** Movement is usually scarce: Pocket Tanks allows a few fixed steps, and Gunbound moves cost turn time or delay. It trades position against aim, because moving changes the range, so your last shot stops being a useful calibration.
- **Unit or weapon choice.** There are three ways to make choices differ: damage vs ease of landing (Bowmasters), area vs direct damage (blast radius in Scorched Earth and Worms), and cost (Gunbound delay, Scorched Earth's shop). A choice is only meaningful if no unit dominates the others. Castle Busters reviewers complain about exactly this.
- **Projectile physics.** Every game uses a ballistic arc set by angle and initial speed, with constant gravity. Wind adds a horizontal force, which is re-rolled each turn (Scorched Earth, Pocket Tanks) or every few turns (Gunbound). Some projectiles ignore wind or fly straight (Worms).
- **Destructible structures and terrain.** Craters or collapses change future shots (Scorched Earth, Worms, Angry Birds, Castle Busters). This creates a long-term plan: dig or break a path first, then hit the target.
- **Turn order.** The usual rule is strict alternation. Gunbound uses a delay-based queue, and some games in the genre are real-time ([Wikipedia](https://en.wikipedia.org/wiki/Artillery_game)). Worms adds a turn timer.
- **Win conditions.** You win by reducing the enemy base or crew to 0, or by doing more damage or scoring more points by a limit (Pocket Tanks).
- **What makes it skill-based.** (1) **Closed-loop correction**: each miss tells you how far short or long you were, and good players bracket the target the way artillery crews do. (2) **Reading the conditions**: wind strength and direction, range, and obstacles set the angle you should pick (Gunbound guides suggest a lower angle into a headwind). (3) **Resource and tempo decisions**: when to use the heavy weapon, when to move, and when to break a wall first. (4) **Consistency**: the same inputs give the same result, so skill can be learned. Luck enters only through wind and the map.

## What siege-duel borrows and why

| Genre mechanic | siege-duel (spec.md) | Why |
|---|---|---|
| Castle with HP | One castle per side, `HP 100`, 60×80 rectangle | Gives one clear scalar objective that is easy to put in a text observation. |
| Scarce movement | `move` −3..+3 steps of 20, clamped to each side's range | Adds a choice of range. Moving also breaks your calibration, which is a real trade-off, and the range limits stop the castles from meeting. |
| Choosing a unit | `archer` / `ballista` / `trebuchet`, which differ in damage, blast radius, speed, wind sensitivity and cooldown | Combines the Bowmasters damage-vs-accuracy axis with the Gunbound cost idea (cooldown instead of delay). The weakest unit is always available, so no turn is wasted. |
| Angle + power, gravity, wind | `angle_deg` 0..90, `power` 0..100, `G=100`, wind −10..10 re-rolled every turn and scaled per unit | The genre core. Wind re-rolled each turn makes the agent read the observation instead of replaying one memorised shot. Per-unit `wind_factor` makes the ballista the low-wind choice. |
| Destructible obstacle | Middle wall with seeded height 60..160 and HP 60, removed at 0 | A small taste of destructible terrain. Shooting the wall is a legitimate multi-turn plan, and the wall gets in the way of flat shots. |
| Splash damage | Ground impacts within `blast_radius` deal linear falloff damage, including to yourself | Near misses still give some reward, which is denser feedback for RL. Self-damage punishes careless short shots. |
| Strict alternation | Player 0 first, one action per turn, `MAX_TURNS=40` | The simplest turn order for an LLM loop and for logs. The turn cap keeps episodes bounded. |
| Win condition | Castle at 0 HP loses. At the cap, higher HP wins. | Standard for the genre. The tie-break means a game can never stall. |
| Miss feedback | `miss_distance` (signed short/long) in the shot result and in words in the observation | This is the "closed-loop correction" skill, turned into text an LLM can use. |
| Determinism | Fixed-step Euler, one seeded RNG, exact replay | The consistency property, plus reproducible evals and traces. |

We left out turn timers (the model's latency is not a skill we want to measure), shops and economy, multiple units per side, rigid-body collapse, and real-time play. Each of these adds state or randomness that a small model cannot see or act on in a single JSON action.

## Ideas for later

Each idea comes with a guess at how it would affect learnability for a small LLM agent. **+** means easier or richer signal, **−** means harder.

- **Terrain (hills, craters).** This is the most genre-typical addition. **−** The landing point is no longer a smooth function of power, so the "short by 85 → add power" rule breaks near ridges. The terrain would also need a text encoding, such as a coarse height list. Add it after agents reliably bracket on flat ground.
- **More units / special shots** (for example a bouncing shot, a wall-piercing bolt, a self-heal). **+** More strategy. **−** The action space and the prompt grow, and balance gets harder. Keep each unit's numbers in the observation and add one unit at a time, checking win rates against `HeuristicPlayer`.
- **Fog / hidden information** (for example the enemy position or the wind is only approximate). **−** This turns the game into a POMDP, so the agent needs memory across turns: the trace history must be in the prompt, or a running summary must be. It is good for testing in-context inference, but rewards become noisier.
- **Simultaneous turns** (both players submit, then both shots resolve). It removes the first-move advantage and fits batched rollouts. **−** You can no longer react to the enemy's last shot within a turn, so it becomes a game of guessing what the opponent will do. It is harder to credit-assign, and the observation must explain the order in which shots resolve.
- **Wind that persists or drifts** instead of being re-rolled. **+** Calibrating across turns pays off more, which should make the learning curve steeper and more visible. **−** It encourages memorising wind.
- **Rebuilding / repairing the castle or wall as an action.** This adds defence vs offence tempo. **−** A cautious agent may stall until the turn cap, so it would need a cost or a cooldown.
- **Curriculum knobs**: no wind → wind; no wall → wall; fixed seed → random seeds. **+** These are cheap to add to `GameConfig`, and they are probably the most useful "later" item for training small models.
- **Delay-based turn order** (Gunbound style: heavy units push your next turn later). **+** A clean tempo trade-off. **−** The agent must reason about a turn queue, and each episode can have a different number of turns per player, which complicates comparing rewards.
