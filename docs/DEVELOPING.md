# Developing

## Setup

```bash
pip install -e ".[gui]"      # app + PySide6
python -m unittest discover -s tests
```

Python 3.9 or newer. The engine's core has no third-party dependencies; `certifi`
supplies CA roots for network checks and PySide6 is only needed for the app. The
`verify` extra (`capstone>=5`) is only needed for `verify-update` on game updates.

## Layout

| Path | What it is |
| --- | --- |
| `acpatches/pe.py` | PE32+ header parsing, RVA/file-offset mapping, section ranges |
| `acpatches/patterns.py` | hex/`??` pattern parsing and scanning |
| `acpatches/kspkg.py` | `content.kspkg` reader/writer, XOR cipher, protobuf padding |
| `acpatches/recipe.py` | recipe schema, validation, discovery |
| `acpatches/net.py` | HTTPS requests with the bundled CA roots plus the system certificate store |
| `acpatches/library.py` | patch-library updates: latest commit, snapshot download, validation, install |
| `acpatches/engine.py` | resolve, plan, apply, verify, revert, status |
| `acpatches/store.py` | per-install state file and backups |
| `acpatches/presets.py` | named saved setups (checked patches + options) |
| `acpatches/target.py` | Steam detection for the game and dedicated server, build identity, admin/running checks |
| `acpatches/verify.py` | `verify-update`: compare recipes against old and new game executables |
| `acpatches/cli.py` | command line |
| `acpatches/gui/` | scanner (Qt-free), table model, window, theme, elevation |

Design rules worth keeping:

- **The engine knows nothing about Qt.** The app is a shell over it; anything that decides
  whether a patch is safe lives in `engine.py`.
- **Nothing is written before every change resolves** to exactly one site with the
  expected bytes present.
- **Originals are recorded before the write**, and every write is read back and compared;
  a mismatch rolls the patch back automatically.
- **A revert never overwrites bytes it did not write** unless forced.
- **Exceptions must not escape into Qt.** A Python exception inside a method Qt calls from
  C++ crashes the process; `setData` and friends coerce and return `False` instead.
- **Scans share reads.** `scanner.scan` passes one cache through planning and status checks,
  so the executable and container entries are read once per scan. `KsPkg` finds entries by
  binary-searching the table hashes instead of parsing all 150k+ entries on every open, and
  version detection only scans a small window around `+release.` in the executable.

## Tests

```bash
python -m unittest discover -s tests      # 176 tests, ~15 s
```

- `test_core.py` — resolution, ambiguity, guards, conflicts, apply/revert, drift, builds,
  game/server target selection and dedicated server install/state handling
- `test_kspkg.py` — package read/write against synthetic packages; payload replacement;
  whole-file hash equality after revert; read-only checks against the real package
- `test_library.py` — patch-library sync against synthetic snapshots and a fake opener:
  commit parsing, zip traversal, skipped recipes and their retry after app updates,
  rollback on failure, overlay order
- `test_net.py` — bundled CA context and default HTTPS opener wiring
- `test_presets.py` — preset file save/load/delete and rejection of malformed data
- `test_gui_smoke.py` — window builds, scans, checkboxes toggle via real mouse clicks,
  options/presets round-trip, apply-all/revert-all selection (skipped when PySide6 is absent)
- `test_verify.py` — update verification catches stale relative call targets and missing
  variant compatibility (skipped when capstone is absent)

Game-dependent tests skip automatically when the game is not installed, so CI passes
anywhere.

When adding an engine behaviour, add the failure case: an ambiguous match, a foreign
edit, an overlapping selection, a length-changing payload. Happy-path tests do not catch
the bugs that matter here.

## Updating patches for a new game build

A game update moves functions and changes code layout. Matching anchors only prove that
the bytes at the edit site exist; inserted code can still contain a relative `CALL`,
`JMP` or RIP-relative reference that now points at the wrong function or data. Always
verify the update against a clean executable of the previous build as well as the new
one:

1. Keep clean, unpatched executables of supported builds in `game-builds/` (gitignored),
   named `AssettoCorsaEVO-<full version>.exe`. After Steam installs an update, copy the new
   clean executable there before applying any patches.
2. Use REA (`reverse-engineer-anything` skill) to compare the affected functions between
   the old and new binaries. Update each recipe's `compatibility` and `tested_with`, and
   add a schema `2` variant for the new build whenever anchors, bytes, relative
   branch/call/RIP displacements or referenced helpers/data changed. Recompute relative
   displacements from the new clean binary — never copy them from the old build just
   because the anchor still matches. Keep the old build's variant working.
3. Run the update verifier with both clean executables:

   ```bash
   pip install -e ".[verify]"
   python -m acpatches.cli verify-update --old game-builds/AssettoCorsaEVO-0.10.1+release.112.exe --new game-builds/AssettoCorsaEVO-0.10.2+release.122.exe
   ```

   Pass `--content-kspkg <unpatched content.kspkg>` to also check packaged byte and
   payload edits. The command checks that every recipe supports the new build and lists
   it in `tested_with`, that every old/new executable anchor resolves cleanly, and that
   every patched instruction sequence keeps the same shape and every direct branch/call
   target either points into the same patch region at the same offset or resolves to a
   function with the same normalised code signature as in the baseline build.
   RIP-relative targets are compared as internal offsets, import names or data contents.
   Loose overrides still need a manual comparison against the new archived file (for
   example `ingame.html` in admin tools).
4. Run the unit tests, apply the updated patches to the clean new install, launch the
   game, and check the newest `Saved Games/ACE/Logs/log-*.txt` for `CRASH DETECTED` or
   `Exception thrown` before reporting the update complete. Also confirm
   `python -m acpatches.cli validate --strict` passes.

`verify-update` deliberately fails when a patch's code shape changes unexpectedly; if a
new game build requires a real logic change, review it with REA and update the recipe
deliberately rather than silencing the check.

## Running the app from the checkout

No build needed: the window runs straight from the source tree.

```bat
run.bat                       :: double-clickable; passes arguments through
python -m acpatches.gui       :: same thing from a terminal
```

`run.bat` keeps the console open if the app exits with an error, so a failure does not
disappear silently. When it asks for administrator rights it relaunches itself elevated
from the checkout. Use `--server-dir <path>` to point at a dedicated server install
outside Steam's default location.

## Running the app without a display

```bash
python -m acpatches.gui --self-test              # scan, print, exit (offscreen)
python -m acpatches.gui --self-test --screenshot out.png
```

`--screenshot` uses the real platform so the system font is used; `--offscreen` forces
the headless path (fallback fonts, fine for layout checks).

## Packaging

```powershell
.\tools\build.ps1                 # build dist\ACEVO-Community-Patches
.\tools\sign.ps1 -Path .\dist\ACEVO-Community-Patches\ACEVO-Community-Patches.exe ...
.\tools\zip.ps1                   # dist\ACEVO-Community-Patches-win64.zip
```

`build.ps1` runs PyInstaller and refuses to build when `pyproject.toml` and
`acpatches/__init__.py` disagree on the version; pass `-ExpectedVersion vX.Y.Z` to also
fail when the checkout is not the tag being released. It writes a PyInstaller version
resource so the executable carries product name, version and company metadata in its PE
header. The result is a folder in `dist/` (about 60 MB) with the executable plus `_internal`.
The app looks for `patches` inside `_internal`, next to the executable, or in its bundle, so
a frozen build finds its own library.

Order matters: build, then sign, then zip. The zip is what gets attached to a release, so
signing it afterwards does nothing. `zip.ps1` also writes `ACEVO-Community-Patches-win64.zip.sha256`
next to the zip and the workflow attaches both files. `--add-data` needs absolute source
paths, or PyInstaller resolves them next to the spec file. Use `--onefile` only if you accept
a slower start, since every launch unpacks to a temp directory, and single-file builds get
flagged by antivirus far more often.

## Signing

Signing needs a certificate, which this project does not currently have. The plumbing is
ready: `tools/sign.ps1` signs with `signtool` (store thumbprint or PFX) and verifies the
result. The release workflow signs automatically once a certificate is configured. Options,
costs and CI setup: [SIGNING.md](SIGNING.md).

## Releasing

The app's startup update check compares `__version__` in `acpatches/__init__.py` with the
latest GitHub release tag, so keep both version fields in sync and tag releases as
`vX.Y.Z`.

1. Bump `version` in `pyproject.toml` and `__version__` in `acpatches/__init__.py`.
2. `git tag vX.Y.Z && git push --tags`
3. The `release` workflow builds the tag, signs it when a certificate is configured, zips
   it as `ACEVO-Community-Patches-win64.zip` with a `.sha256` next to it and creates the
   GitHub release with both assets attached. The asset name stays fixed, so
   `releases/latest/download/<name>` keeps working.

Run the workflow by hand (Actions → release → Run workflow) to check a build without
publishing a release; the zip and checksum come out as a workflow artifact.

## Conventions

- Recipes and docs use the app's vocabulary (`patch`, `apply`, `revert`, `checked`), not
  engine jargon, wherever a user will read it.
- Commit messages say what changed and why; tests state the failure they lock down.
- Prefer three small functions over one clever one when it makes a guard clause obvious.
