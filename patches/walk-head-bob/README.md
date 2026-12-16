# Walk mode: reduce head bobbing

While walking (F9), the camera bobs up and down and from side to side with each
step. This patch lets you scale that walking head-bob down so the view is steadier,
and also scale the small idle sway the camera has when you stand still.

Both amounts are adjustable in the app:

**Head-bob amount** (default 0.5) controls the walking bob:

- 0 turns the walking head-bob off,
- 1.0 is the game's original amount,
- values up to 1.5 make it stronger than normal.

**Idle sway** (default 1.0) controls the gentle sway while standing still:

- 0 turns the idle sway off,
- 1.0 is the game's original amount,
- values up to 1.5 make it stronger than normal.

Walking and looking around still work normally. Driving and the free camera are not
changed.

Revert restores the original game code. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
