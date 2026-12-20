# Free roam map: teleport and navigate to players

Adds **Teleport** and **Navigate** buttons when you click another driver on the
free-roam map, matching the buttons on landmark popups. You can click a driver
marker on the map or that driver's row in the Players tab.

- **Teleport** snaps the destination to the nearest road from the game's road
network and places your car a few metres along the road away from the player, so
you do not spawn inside their car. If road data is unavailable it falls back to
an offset along the player's heading. The game resolves the ground height and
applies its normal temporary teleport ghosting/collision protection. Teleport also
resumes the game mode after closing the map, matching the normal map close path,
so paused audio and gameplay resume.
- **Navigate** starts route guidance to their current position.

The buttons use the coordinates the game syncs for other players, so they keep
working even when the game does not provide a driver/car id list. Your own marker
has no actions, and buttons stay disabled while the game reports no coordinates
for that player.

This patch needs **Core: Loose file support** first. It works alongside the
admin-tools and map-zoom patches. Teleport and navigation reuse the game's
navigation request and a small game-code change, so the recipe is pinned to the
game version shown here; after a game update the patcher will refuse until it is
updated.

Revert restores the original files.
