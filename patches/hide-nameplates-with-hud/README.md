# HUD: hide driver nameplates with the HUD

Pressing H hides the HUD widgets, but the driver nameplates above cars stayed on
screen. This patch hides those nameplates too whenever the HUD is hidden, including
when the HUD starts hidden. Showing the HUD again brings the nameplates back.

The Gameplay "Driver nameplates" setting is unchanged, so nameplates still follow
that setting whenever the HUD is visible.

Revert restores the original interface files. Made for the current game version; if
an update changes those files, the patcher will say the patch no longer matches.
