# Core: Loose file support

This is a core patch that other patches can depend on. It makes the game check the
game folder for extra files before it reads the copy inside its content archive.

Patches that add loose files require this patch. Without it, the game ignores loose
files while its archive is present. With it, a file placed in the matching folder
under the game folder takes priority. For example, a loose file at
`uiresources\menu.html` overrides the archived one.

Other patches can depend on this one and add loose files of their own. A loose file
added by one patch can also be edited by another patch that depends on it, as long as
the two patches do not conflict.

You can also use this yourself to override game files by hand — see
`docs/LOOSE-FILES.md`.

Revert restores the original game code. Made for the current game version; if a game
update changes the code, the patcher will say the patch no longer matches.
