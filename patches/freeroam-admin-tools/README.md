# Free roam map: admin tools

Adds admin tools to the Players tab of the free-roam map. Currently this adds a red
**Kick** button next to each player. It is shown to server admins and sends the
game's kick command for that player's car number into chat.

This patch needs **Core: Loose file support** first. It does not replace the
game's UI script, so the driver-number and map-zoom patches keep working.

Revert restores the original files. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
