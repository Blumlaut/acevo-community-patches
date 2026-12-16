# Walk mode: walk and run speed

While walking (F9), this patch lets you change how fast you move. Walking and
running are both scaled by the same amount, so running stays faster than walking.

The speed is adjustable in the app (default 2.0):

- 1.0 is the game's normal walking speed,
- 2.0 walks and runs twice as fast as normal,
- lower values slow you down, down to 0.5x.

Driving and the free camera are not changed.

Revert restores the original game code. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
