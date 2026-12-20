# Writing a patch

A patch is a folder with a `recipe.json` in it. It says *which file to look in*, *what to
find*, and *what to write instead*. Nothing in it is code: the app reads it, checks every
condition, and either applies it exactly or refuses and tells you why.

```
patches/
  eifel-free-roam-boundary/
    recipe.json
    README.md                 optional, for people browsing the folder
    preview.png               optional image shown in the app
    files/                    replacement files for file, payload and loose changes
      wall_plane_2x2.mesh
```

Rename the folder to the patch `id`. Keep the two identical; the app rejects duplicates.

## The fast path

1. Copy `patches/eifel-free-roam-boundary` and rename it.
2. Change `id`, `name`, `description`, and the `changes` to describe your edit.
3. `acpatches validate <your patch>` — checks the recipe for mistakes.
4. `acpatches plan <your patch>` — confirms it finds exactly one place to change on the
   game version you have.
5. `acpatches apply <your patch>` with the game closed, then check it in game.
6. `acpatches revert <your patch>` and confirm the game is unchanged again.

`plan` and `validate` never write anything, so they are safe to run as often as you like.

## Finding what to change

You need a rough idea of what the game does before you can patch it. Useful tools:

```bash
acpatches game                        # detected game version and build identifiers
acpatches game --target server        # dedicated server version and build identifiers
acpatches pkg list --filter eifel     # list files inside content.kspkg
acpatches pkg extract "content\\...\\thing.mesh" --out thing.bin
acpatches plan <patch>                # where would this patch land, does it still match
acpatches info <patch>                # what a patch declares
```

For code, a disassembler is the normal tool (Ghidra is free). You are looking for a small,
stable decision — a comparison, a limit, a branch — rather than "the whole feature".

## A byte edit

```json
{
  "kind": "bytes",
  "file": "AssettoCorsaEVO.exe",
  "region": ".text",
  "anchors": ["48 83 EC 28 48 83 79 ?? ?? 74 ?? 80 B9 ?? ?? ?? ?? ?? 74 ?? C5 FA 10 02"],
  "write_at": 0,
  "expect": "48 83 EC",
  "patch": "32 C0 C3",
  "guards": ["34 01", "83 C4 28 C3"],
  "guard_window": 128
}
```

How it resolves:

- **`anchors`** are byte patterns; `??` is a wildcard. List every variant you accept — the
  matches of all of them are pooled.
- **`write_at`** is how far into the match the edit starts.
- **`expect`** is what must be there *now*. It is also what gets restored on revert.
- **`patch`** is what replaces it. Shorter than `expect` is normal (turning an instruction
  into `ret`, for example).
- **`guards`** are extra byte strings that must appear *after* the edit site, within
  `guard_window` bytes. They are how you say "this is that function" rather than "this
  looks similar". Without guards, a generic anchor will eventually match the wrong
  function on some future build.
- **`region`** limits scanning to a PE section; drop it to scan the whole file (needed for
  non-PE files, or for data files).

Exactly one anchor match must hold `expect`, otherwise the patch reports `ambiguous` or
`no match` and changes nothing.

### Anchoring rules of thumb

- Anchor on the code shape, not on an offset. Offsets break on every update; instruction
  sequences usually survive.
- Wildcard the displacement bytes of `cmp`/`mov`/`jmp` operands — those move when
  unrelated code changes.
- Prefer 10–25 bytes of anchor. Too short matches everywhere; too long breaks needlessly.
- Add at least one guard that captures the *meaning* of the function (`xor al, 1` for an
  inversion, a distinctive call, a stack restore), not just its shape.
- Never anchor on data that the game writes at runtime.

## Adding options

If a patch is built around a number the user might reasonably want to tune, expose it as
a parameter instead of hard-coding it:

```json
"parameters": [
  {
    "id": "walk_sensitivity",
    "label": "Walk mouse sensitivity",
    "type": "float",
    "default": 0.5,
    "min": 0.1,
    "max": 1.5,
    "step": 0.05,
    "help": "Lower values turn more slowly while walking."
  }
]
```

Then replace the four bytes of the float constant in the patch with a slot:

```json
"patch": [{"param": "walk_sensitivity", "as": "float32le"}]
```

Or mix literal hex and slots for an instruction immediate:

```json
"patch": [
  "B8",
  {"param": "zoomed_fov", "as": "float32le"},
  "E9 05 00 00 00"
]
```

The slot is always four bytes (`float32le`, `int32le` or `uint32le`), and the finished
patch must be the same length as `expect`. Defaults must exercise the same values you
tested; adding a parameter should not silently change an existing patch.

## Editing inside a package

Add `container` and `file` becomes the path of an entry inside `content.kspkg`:

```json
{
  "kind": "bytes",
  "container": "content.kspkg",
  "file": "content\\tracks\\eifel\\objects\\invisible_walls\\perimeter_wall.mesh",
  "anchors": ["4D 45 53 48"],
  "write_at": 16,
  "expect": "00 00 F0 42",
  "patch": "00 00 70 42"
}
```

The entry is read, decoded, edited at the same length, and written back in place: the
package's file table is untouched, so offsets and other files stay valid, and revert is
exact. Use `acpatches pkg extract` to look at the entry's contents first.

If the change is too structural for a byte edit, replace the whole entry instead:

```json
{
  "kind": "payload",
  "container": "content.kspkg",
  "file": "content\\tracks\\eifel\\objects\\invisible_walls\\perimeter_wall.mesh",
  "replace": "files/wall_plane_2x2.mesh",
  "pad": "protobuf",
  "sha256_before": "013dcdd6..."
}
```

The replacement must be no bigger than the original; it is padded to the exact original
size with a field that parsers skip. `sha256_before` makes the patch refuse if the entry
is not the content you tested against — always include it.

## Replacing a plain file

```json
{
  "kind": "file",
  "target": "system/somefile.ini",
  "replace": "files/somefile.ini",
  "sha256_before": "..."
}
```

Only for small files. The original is copied into the backup store, so revert restores it.
Don't use this for `content.kspkg` — it is over a hundred gigabytes.

## Saying which game version it is for

The game ships no version number in the usual Windows sense, but it does carry its own:

```json
"game": {
  "compatibility": ["version:0.10.1+release.112", "steam:27315482"],
  "tested_with": ["version:0.10.1+release.112"]
}
```

`compatibility` is either `"generic"` or a list of identifiers; `acpatches game` prints the
ones your install has. A patch applies only when one of them matches — otherwise it is
shown as *Different game version* and refused.

Patches target the game by default (`"exe": "AssettoCorsaEVO.exe"`, or omit `exe`). To
write a dedicated server patch, set `"exe": "AssettoCorsaEVOServer.exe"` and point its
changes at files in the dedicated server folder. Use `acpatches --target server game`
(and `acpatches --target server plan ...` or `acpatches --server-dir <path> apply ...`)
to inspect and test it; the dedicated server has its own Steam manifest and content archive. Existing
recipes need no changes and stay game patches.

- Use `version:` or `steam:` when the patch depends on specific code or content.
- Use `"generic"` only when the patch is anchored on something you are confident is
  stable, and you accept that it may need re-testing after an update.
- Keep `tested_with` up to date: it is what you tell users you verified.

If the same patch needs different anchors or patch bytes on another game build, use a
schema `2` recipe with `variants` instead of listing both builds in one `changes` list:

```json
"schema": 2,
"variants": [
  {
    "compatibility": ["version:0.10.1+release.112", "steam:27315482"],
    "changes": [ ... ]
  },
  {
    "compatibility": ["version:0.10.2+release.122", "steam:27449094"],
    "changes": [ ... ]
  }
]
```

Each variant is a complete change set for its builds; the app picks the one matching the
installed game. Omit `game.compatibility` to have it derived as the union of the variants.
See [RECIPES.md](RECIPES.md#variants) for the details and validation rules. If the same
changes work on every supported build, keep one `changes` list and list all builds in
`game.compatibility`.

When the game updates, matching anchors are not enough: inserted code can contain a
relative `CALL`, `JMP` or RIP-relative reference to a helper function whose address moved.
Do not just add the new build to `compatibility`/`tested_with`. Compare the old and new
clean executables with REA, split the recipe into schema `2` variants when targets or
offsets differ, and run the repository's update check before publishing the recipe:

```bash
pip install -e ".[verify]"
python -m acpatches.cli verify-update --old game-builds/AssettoCorsaEVO-0.10.1+release.112.exe --new game-builds/AssettoCorsaEVO-0.10.2+release.122.exe
```

See `DEVELOPING.md#updating-patches-for-a-new-game-build` for the full checklist.

## Bundling files and depending on another patch

A patch can contain more than one change. `changes[]` is a bundle: every change is
applied together and reverted together, and any replacement files live under the
recipe's `files/` folder. For example `patches/freeroam-admin-tools` bundles two
`loose` changes — an overridden `uiresources/ingame.html` and a new
`uiresources/js/freeroam-admin.js` — so the UI change and its script ship as one patch.

Loose files only work when the game has been told to prefer them over the archive. That
support is another patch (`prefer-loose-overrides`, shown as *Core: Loose file support*
in the app), so a loose patch declares the dependency:

```json
"requires": ["prefer-loose-overrides"]
```

When a patch requires another patch, the user must apply both together (or apply the
dependency first). The app resolves the order, shows the dependent patch as *Needs
another patch* until the dependency is selected or applied, and refuses to run a loose
patch without the enabler. The same rule applies when one patch edits a loose file
created by another patch: declare that patch in `requires`.

Use `conflicts` for patches that must not be applied together:

```json
"conflicts": ["some-other-patch"]
```

## Retiring a patch

When a patch is superseded or no longer worth offering, set `"state": "deprecated"` in
its `recipe.json` instead of deleting it straight away. Deprecated patches can no longer
be applied or updated, but users who already have one installed can still revert it.
Delete the recipe folder only after existing users have had a chance to remove it.

## Testing checklist

Before sharing a patch:

- [ ] `validate` is clean (it warns about offset pinning).
- [ ] `plan` shows exactly one hit per change, and the state is `clean`.
- [ ] Applied on an unpatched install, the effect is what you intended.
- [ ] `status` says `applied` afterwards, not `drifted`.
- [ ] Reverted, the game is back to normal (a Steam verify reports no changed files).
- [ ] Applied twice in a row is a no-op, not a double patch.
- [ ] The description says what the patch does **and what it does not do**.
- [ ] A preview image is included if it helps explain the patch (`preview.png` beside
      `recipe.json`, or `preview` in the recipe).
- [ ] If the patch adds loose files, it declares the required priority patch in
      `requires`, and any patch that edits someone else's loose file declares that
      patch in `requires` too.

## When things refuse

| Message | What it means |
| --- | --- |
| `no match for the anchor pattern` | game updated, or the anchor is wrong |
| `ambiguous: N clean / M patched matches` | anchor too generic — add guards or more fixed bytes |
| `candidate(s) but none hold the expected bytes` | something is there, but not what you expect |
| `made for game version …` | the patch is bound to different builds |
| `already patched (no backup recorded by this tool)` | another tool applied it; this one cannot undo it |
| `changed by something else since we patched it` | Steam update or third-party edit; revert refused |
| `overlaps patch X` | two ticked patches write the same bytes |

`--force` exists on revert for the case where you know better, but it restores the backup
over whatever is there now. Use it only on a patch you wrote and understand.

## Sharing

Open a pull request adding `patches/<your-id>/` with:

- `recipe.json` (with `compatibility` and `tested_with` filled in),
- a short `README.md` saying what it does,
- any `files/` it needs,
- the version you tested on.

CI runs the app's tests and validates every recipe, so a broken recipe shows up in the PR.

Once a pull request is merged to `main`, installed apps see the change the next time they
check for patch updates, without a new app release. That makes `version` important: bump it
whenever a patch changes, so applied copies show **Update available**. Recipes that need
something only a newer app can do set `min_app` to that app version; older apps skip them
and try them again after the app updates.
Deprecate a patch before removing it, so users can still revert a copy they applied
before the folder disappears from the library.

## Development

See [DEVELOPING.md](DEVELOPING.md) for the test suite, headless runs, and packaging.
