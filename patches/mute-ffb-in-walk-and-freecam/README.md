# Force feedback: mute in walk mode and free camera

While the game is in walk mode (F9) or the free camera, the steering wheel stops
receiving force feedback. Driving force feedback is unchanged.

The game already silences force feedback in a few other situations (when the car is
on a dyno or a flat plane); this patch makes walk mode and the free camera do the
same, including the extra curb, slip and impact effects.

Revert restores the original game code. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
