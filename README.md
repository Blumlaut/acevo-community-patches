# AC Evo Community Patches

Small, reversible patches for **Assetto Corsa EVO**. Browse a list, pick what you want,
apply it, and undo it whenever you like.

> **Status: v0.3.0.** Desktop app and command line both work. One patch is available so
> far: [no map border in Eifel free roam](#patches).

## Running it

Desktop app:

```bash
python -m acpatches.gui
```

Command line:

```bash
acpatches list --check      # what is available, and what is already applied
acpatches apply eifel-free-roam-boundary
acpatches revert --all
acpatches game              # which game version was found
```

`pip install -e ".[gui]"` installs the app and an `acpatches` command.

Applying patches writes into the game folder, so Windows asks for administrator rights.
Close the game first.

## Patches

| Patch | What it changes |
| --- | --- |
| **Eifel free roam: no map border** | Lets you drive out past the edge of the Eifel free-roam map. The border wall is replaced with a flat panel and the out-of-bounds rule no longer sends you back. |

Every patch lists the game version it was made for. If the game has moved on, the patch
is shown as **Different game version** and cannot be applied by accident.

## Undo

Use **Revert**. Your original files are kept automatically, and the app verifies each
restore.

If a patch was applied by another tool, this app cannot undo it — it will tell you
instead of guessing. Steam can always restore the game:
**Properties → Installed Files → Verify integrity of game files**.

## Adding a patch

A patch is a small folder describing what to change, e.g.
`patches/my-patch/recipe.json`. Nothing in it is code; it says which file to look in,
what to find, and what to write instead.

```bash
acpatches pkg list --filter eifel                      # look inside the content package
acpatches pkg extract "some\\file.mesh" --out file.bin  # look at one file
acpatches validate patches/my-patch                    # check the recipe
acpatches plan my-patch                                # does it match this game version?
```

Field reference: [docs/RECIPES.md](docs/RECIPES.md).

## Notes

- Windows only, because the game is.
- Patches can stop matching after a game update. The app says so rather than applying
  something it does not recognise.
- Everything is open and reviewable: a patch is a text file you can read before applying.

MIT licensed.
