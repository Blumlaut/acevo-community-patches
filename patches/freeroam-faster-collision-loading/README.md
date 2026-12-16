# Free roam: faster collision loading

Reduces how much distant track collision the game prepares up front when entering free
roam:

- Colliders are preloaded within **800 m** of spawn points instead of **1200 m**.
- Colliders stream in around cars within **500 m** instead of **800 m**.
- Colliders are kept within **800 m** instead of **1200 m** before being released.

The game already streams track colliders dynamically while driving; these changes simply
shrink that streaming bubble. Collision geometry, track layout, visuals and handling are
unchanged, and distant colliders are still built as you approach them. The loading screen
spends less time building the collision world.

If you notice missing collision or hitching while driving very fast, or on teleport,
revert this patch. It is intended as a performance experiment.

Revert restores the original executable bytes. Made for the current game version; if an
update changes the executable, the patcher will say the patch no longer matches.
