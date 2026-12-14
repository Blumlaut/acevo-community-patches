# Walk mode: lower mouse sensitivity

While walking (F9) the mouse turns a quarter as fast as it does by default.

The game multiplies every mouse movement by the same factor for this mode; the patch
changes that factor from 2.0 to 0.5. Turning with the keyboard or a gamepad in walk mode
is slowed by the same amount, because it uses the same factor.

Revert restores the original value. Nothing else about the walking camera changes.

Made for the current game version. If a game update changes the code, the patcher will
say the patch no longer matches instead of applying it blindly.
