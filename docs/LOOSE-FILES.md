# Overriding game files with loose files

The game stores most of its files inside one `content.kspkg`. Normally, changing one of those files
means unpacking that archive and repacking it.

The **Core: Loose file support** patch makes that unnecessary. With it applied, the
game looks in the game folder first. If a file with the right name is there, the game
uses yours instead of the one in the archive. So you can change a game file by simply
putting your version in the game folder.

## How to do it

Example: changing the main menu page. The game's page is `menu.html`, stored in the
archive at `uiresources\menu.html`.

1. Close the game.
2. In the app, apply the **Core: Loose file support** patch.
3. Put your `menu.html` at `<game folder>\uiresources\menu.html`. Create the
   `uiresources` folder if it does not exist yet. You can edit a copy of the
   original, or use a file someone else made for you.
4. Start the game. It now loads your page instead of its own.

To undo it, delete the file you added (and the folder if it is now empty) and start
the game again. Nothing else in the install is touched.

## Good to know

- The file must be at the **same path** the game's file uses, including the folder
  names. The game matches files by name.
- Your file completely replaces the game's file.
- You can also add **new files** the game does not have. The *Free roam map: admin
  tools* patch works like this: it replaces `uiresources\ingame.html` and adds a new
  script next to it, `uiresources\js\freeroam-admin.js`.
- The *Photo mode: photographer controls and focus guide* patch also adds a new
  script, `uiresources\js\photo-mode-pro.js`, imported from the game's interface
  bundle so it does not need to replace `ingame.html`.
- Without **Core: Loose file support** applied, the game ignores loose files.
- The core patch is made for a specific game version, so it needs to be re-applied after every update.

## Finding names and getting the originals

If you have the command line (see
[DEVELOPING.md](DEVELOPING.md)), it can list what is in the archive and copy a file
out so you can edit it as a starting point:

```bash
acpatches pkg list --filter menu
acpatches pkg extract "uiresources\menu.html" --out menu.html
```
