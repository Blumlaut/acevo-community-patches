# AC Evo Community Patches

Small tweaks for **Assetto Corsa EVO** and its dedicated server.

![The app](docs/images/app.png)

## What is this?

A handful of community-made tweaks for Assetto Corsa EVO in one small app. You pick the
ones you want, press a button, and they are on. Change your mind, press another button,
and everything is back to normal.

## Download and run

1. Download the latest release:
   **[ACEVO-Community-Patches-win64.zip](https://github.com/Blumlaut/acevo-community-patches/releases/latest/download/ACEVO-Community-Patches-win64.zip)**
2. Unzip it anywhere you like (Don't put it in the game folder.)
3. Open **`ACEVO-Community-Patches.exe`**.
4. If Windows asks whether to allow the app to make changes, choose **Yes**. It needs
   that permission to write into the game folder, and only when you apply something.

There is nothing else to install. The game and dedicated server folders are found
automatically through Steam; if one isn't, the app will let you point at it once and
remembers it (**File → Choose game folder…** / **Choose dedicated server folder…**).

> Windows may warn that the app is from an unrecognised publisher, because the code is not signed. Choose **More info → Run anyway** if you are comfortable with that.
>
> To clear that download flag instead: right-click the zip, open **Properties**, tick
> **Unblock** and apply it before extracting, or run
> `Unblock-File .\ACEVO-Community-Patches-win64.zip` in PowerShell first. Each release page
> also has a `.sha256` file, so you can compare it with
> `Get-FileHash .\ACEVO-Community-Patches-win64.zip -Algorithm SHA256`.

## Using it

1. **Tick** the patches you want on the left.
2. If the patch has options, adjust them on the right before applying.
3. Press **Apply checked** and confirm — or use **Apply all** to apply every patch that is ready.
4. To undo, tick the patch again and press **Revert checked**, or use **Revert all**.

Use **Save preset…** to remember which patches are ticked and their options. Pick a saved
preset and press **Load** to restore that setup without changing anything until you apply.

An applied patch with a newer version shows the status **Update available**. To update it,
or to change options on an applied patch, adjust its options, tick it, and the button
becomes **Update checked**. This updates the applied patch without reverting it first.

Close the game and the dedicated server before applying or reverting to either one.

Patches update without a new app download. On launch the app checks whether the project
has published newer patches since the last check, and asks whether to download them.
Choosing **Update
patches** downloads them, refreshes the list, and marks applied patches with **Update
available**. You can also check again from **Help → Check for patch updates…**. What you
have applied stays as it is until you update it.

Patches that need a newer app version are skipped when downloading and kept at the copy
you already had, if any. After the app itself is updated, the app silently checks the
same patches again and installs the ones it can now use, without asking about the same
update twice.

On launch, the app also briefly checks GitHub for a newer release of the app itself. If
one exists, it shows a small notice linking to the releases page; it never downloads or
installs app updates automatically.

## Patches

The same list shows patches for the game and for the dedicated server; the **Target**
column says which one each patch changes. Server patches are shown **Unavailable** and
greyed out when the dedicated server isn't installed, and can't be ticked or applied.
Existing patches remain game patches by default.

| Patch | What it does |
| --- | --- |
| **Core: Loose file support** | Lets patches add extra files to the game folder and have the game load them ahead of its content archive. Patches that add loose files need this first. |
| **Free roam: remove map border** | Lets you drive out past the edge of the Eifel free-roam map. The border wall is replaced with a flat panel, and the rule that sends you back is disabled. |
| **Free roam: faster collision loading** | Preloads and keeps a smaller area of distant track collision around the player in free roam, so the loading screen spends less time building the collision world. |
| **Walk mode: lower mouse sensitivity** | While walking (F9), the mouse turns a quarter as fast by default; the sensitivity is adjustable. |
| **Walk mode: field of view and zoom** | Adjustable walking and zoomed field of view; while walking (F9), hold the left mouse button to zoom in. Only works while the game window is active. |
| **Walk mode: reduce head bobbing** | Makes the camera bob while walking steadier and lets you scale the idle sway while standing still. Adjustable from off to stronger than normal; head-bob defaults to half. |
| **Walk mode: walk and run speed** | While walking (F9), walking and running speed are multiplied. Adjustable from 0.5× to 4×; default is 2×, and 1× is normal speed. |
| **HUD: hide nameplates and POI panel with the HUD** | Hides the driver nameplates above cars and the free-roam current POI / activity card whenever the HUD is hidden with the H key or when the HUD starts hidden; showing the HUD brings them back. |
| **Free roam map: zoom out further** | The free-roam map can zoom out twice as far, so more of the map fits on screen. |
| **Free roam map: admin tools** | Shows each driver's car number in the Players tab of the free-roam map for everyone, and adds an Admin menu for server admins: kick, ban, mute/unmute, send to pits and disqualify. Needs Core: Loose file support. |
| **Free roam map: teleport and navigate to players** | Click another driver on the free-roam map to get a popup with Teleport and Navigate buttons, matching landmark popups. Own marker has no actions. Needs Core: Loose file support. |
| **Video settings: unlock hidden quality options** | Exposes engine settings missing from the Video Settings screen: Volumetrics and Veil can be turned Off, and Mirror View Distance and Ground Quality get their own sliders. |
| **Photo mode: photographer controls and focus guide** | Replaces the free-camera / photo-mode depth-of-field rows with f-numbers, a 0.3–1000 m focus slider, near/far/hyperfocal guide, autofocus readout, bokeh and lens-effect controls and an optional focus overlay. Needs Core: Loose file support. |
| **Force feedback: mute in walk mode and free camera** | While walking (F9) or using the free camera, the steering wheel stops receiving force feedback. |
| **Force feedback: mute when game is in background** | While another window is active (alt-tab or another monitor), the steering wheel stops receiving force feedback until the game is focused again. |
| **Free roam traffic density (game)** | Adjusts the game's Off/Low/Medium/High traffic car limits, the global traffic ceiling and the lane-length density scaling. |
| **Free roam traffic density (dedicated server)** | Same traffic density tuning for `AssettoCorsaEVOServer.exe`. |

You can also place your own files in the game folder to replace the game's — no
unpacking of the content archive needed. See
**[Overriding game files with loose files](docs/LOOSE-FILES.md)**.

## If something goes wrong

- **The patch says "Different game version"** — the game updated. Wait for the patch to
  be updated, or use the version of the game it was made for.
- **The game or dedicated server updated while patches were applied** — Steam replaced
  the patched files, so those patches are no longer installed. The app drops the stale
  record and lists them as "Ready to apply" (or "Different game version" until the patch
  is updated for the new build). Nothing is reverted for you; use Steam's **Verify
  integrity of game files** if you want to be sure the folder is clean.
- **Something looks broken in game** — press **Revert checked**. If the app can't undo
  the change because another tool modified the file, it will say so instead of guessing.
- **Still broken?** In Steam: right-click Assetto Corsa EVO → **Properties** →
  **Installed Files** → **Verify integrity of game files** (on the game or on
  *Assetto Corsa EVO Dedicated Server*). That restores everything from scratch.
- **The app reports an error** — the message tells you where the details were written
  (`%LOCALAPPDATA%\ACEVO-Community-Patches\gui.log`). Attach that file when reporting.

Your backups, downloaded patches and the record of what was applied live in
`%LOCALAPPDATA%\ACEVO-Community-Patches`.

## A note on trust

A patch is a small text file you can read before applying. Nothing in a patch is
executable code. When you accept a patch update, the app downloads the project's `patches`
folder from GitHub and checks every recipe before using it; it applies only the patch
folders that are in its `patches` directory.

## Writing your own patches

Start here: **[docs/AUTHORING.md](docs/AUTHORING.md)** — a step-by-step guide to making
and testing a patch. Field-by-field reference: **[docs/RECIPES.md](docs/RECIPES.md)**.
Working on the app itself: **[docs/DEVELOPING.md](docs/DEVELOPING.md)**.

## License

MIT.
