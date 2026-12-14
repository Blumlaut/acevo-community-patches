# Mute force feedback when the game window is not focused

While another window is in the foreground (after alt-tabbing, or after clicking
a window on another monitor), the steering wheel stops receiving force feedback.
As soon as the game window is active again, force feedback returns immediately.

Normal driving force feedback while the game is focused is unchanged. If Windows
focus information cannot be read, force feedback is left as normal so the wheel
cannot stay muted unexpectedly. This patch can be used together with
"Mute force feedback in walk mode and free camera".

Revert restores the original game code. Made for the current game version; if a
game update changes the code, the patcher will say the patch no longer matches.
