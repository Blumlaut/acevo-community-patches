# Free roam map: show driver numbers in Players tab (deprecated)

This patch is deprecated: driver numbers are now always shown by
**Free roam map: admin tools**. If you already have this patch applied, revert it
before updating the admin tools patch.

The Players tab of the free-roam map shows each driver's car number after their name,
for example `Blumlaut #12`.

The game already sends the number to the interface and uses it on the race leaderboard;
the free-roam player list simply never displayed it. The patch adds it to that list.

Revert puts the original interface file back. Made for the current game version; if an
update changes the interface file, the patcher will say the patch no longer matches.
