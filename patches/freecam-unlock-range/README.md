# Free camera: unlock range from car

The free-roam free camera (press F7, then set the camera mode to **Free**) is no longer
pulled back when you fly more than about 50 metres away from your car, and the "camera
too far" notification no longer appears. You can fly as far as you like.

Everything else about the camera is unchanged: switching modes, flying, and the photo
settings all work as before. Only the distance leash is removed.

Two limits belong to the game itself, not this patch: the terrain only loads collisions
near your car (so the camera can slip under the ground when you are far away), and online
traffic is removed a few hundred metres from the viewer.

Revert restores the original behaviour. Made for the current game version; if an update
changes the camera code, the patcher will say the patch no longer matches instead of
applying it blindly.