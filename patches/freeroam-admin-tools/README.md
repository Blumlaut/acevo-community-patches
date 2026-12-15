# Free roam map: admin tools

Shows each driver's car number next to their name in the Players tab of the
free-roam map for everyone, for example `Blumlaut #12`.

For server admins, it also adds an **Admin** menu button next to each player.
The menu sends the server's chat commands for that player's car number:

- Kick
- Ban permanently
- Mute / Unmute
- Send to pits
- Disqualify

This patch needs **Core: Loose file support** first. It includes the driver-number
template change directly, so the separate driver-numbers patch is deprecated and
merged into this one. If you already have that patch applied, revert it before
updating the admin tools patch. The map-zoom patch keeps working.

Revert restores the original files. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
