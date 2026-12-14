# Walk mode: head-bob reduction

While walking (F9), the camera bobs up and down and from side to side with each step.
This patch scales that walking head-bob down so the view is steadier.

The amount is adjustable in the app (default 0.5):

- 0 turns the walking head-bob off,
- 1.0 is the game's original amount,
- values up to 1.5 make it stronger than normal.

Walking and looking around still work normally. Driving, the free camera and the
small idle sway while standing still are not changed.

Revert restores the original game code. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
