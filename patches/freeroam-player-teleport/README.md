# Free roam map: teleport and navigate to players

Adds **Teleport** and **Navigate** buttons when you click another driver on the
free-roam map, matching the buttons on landmark popups. You can click a driver
marker on the map or that driver's row in the Players tab.

- **Teleport** moves your car to that player's position.
- **Navigate** starts route guidance to that player.

Your own marker has no actions, and buttons stay disabled if the game does not
report a matching driver from its current driver list.

This patch needs **Core: Loose file support** first. It works alongside the
admin-tools and map-zoom patches. Teleport reuses the game's driver-navigation
request and a small game-code change, so the recipe is pinned to the game
version shown here; after a game update the patcher will refuse until it is
updated.

Revert restores the original files.
