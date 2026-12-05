# siege-duel

A minimal two-player castle-siege artillery game built as a **harness / RL environment** for the HALO post-training competition (team StateChange).

Each turn a player picks a unit, moves their castle, and fires a projectile (angle + power). Every decision is a **structured action** (JSON), so humans, a small open model (Gemma), and a frontier model (Claude Sonnet) can all play through the same interface. Games are logged as traces for distillation / RL training of the small model.

Status: being set up.
