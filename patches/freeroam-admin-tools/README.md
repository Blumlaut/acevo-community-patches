# Free roam map: admin tools

Adds an **Admin** menu button next to each player in the Players tab of the
free-roam map. It is shown to server admins and sends the server's chat commands
for that player's car number:

- Kick
- Ban permanently
- Mute / Unmute
- Send to pits
- Disqualify
- Ballast (kg)
- Restrictor (%)
- Add / remove time penalty (seconds)

This patch needs **Core: Loose file support** first. It does not replace the
game's UI script, so the driver-number and map-zoom patches keep working.

Revert restores the original files. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
