# Recipe reference

A recipe is a JSON object in its own folder, named `recipe.json`:

```
patches/
  eifel-free-roam-no-respawn/
    recipe.json
    README.md          (optional, shown by nothing yet but good practice)
    preview.png        (optional image shown in the app)
    files/...          (replacement files for kind "file", "payload" and "loose")
```

`acpatches list` discovers every `recipe.json` under the patch directory (default
`patches/`), recursively, and rejects duplicate ids.

Nothing in a recipe is executed. The engine only reads it.

## Top level

| field | required | meaning |
| --- | --- | --- |
| `schema` | yes | `1` or `2`; `2` adds `variants` for targeting multiple game builds |
| `id` | yes | stable identifier, `[A-Za-z0-9._-]+`; never reuse for a different patch |
| `name` | yes | human readable name |
| `version` | yes | the patch's own version (not the game's) |
| `authors` | no | list of names |
| `description` | no | what it does and what it does not do |
| `state` | no | `active` (default) or `deprecated`; a deprecated patch can only be reverted, never applied or updated |
| `min_app` | no | oldest app version that can use this patch, such as `"0.9.0"`; older apps skip it when downloading patch updates |
| `preview` | no | optional image in the recipe folder shown in the app; defaults to `preview.png`/`.jpg`/`.jpeg`/`.webp` when present |
| `requires` | no | patch ids that must also be applied (or already applied) |
| `conflicts` | no | patch ids that cannot be applied together |
| `game` | no | target executable and supported builds |
| `parameters` | no | bounded numeric options the user can change before applying |
| `changes` | yes* | non-empty list of changes; required unless `variants` is used instead |

### `min_app`

Recipe `schema` already stops older apps from loading recipes that use a newer schema.
When a patch relies on an app fix rather than a new recipe field, set `min_app` to the
first app release that has the fix:

```json
"min_app": "0.9.0"
```

Older apps skip that patch when they sync the patch library and keep whatever copy they
had before. The skipped patch is downloaded again after the app updates to a newer
version, without asking about the same patch update twice. Bundled patches never need it.
It is a simple dotted version, with no suffix.

### `state`

A patch is `active` by default. Set `"state": "deprecated"` when a patch should
be retired without breaking existing installs:

```json
"state": "deprecated"
```

A deprecated patch is still discovered and shown in the app, but it can only be
removed: applying it and updating it are both refused, while reverting an
already-applied copy works as usual. This lets a recipe library keep a recipe
around long enough for users to revert it before deleting the folder entirely.

The boolean `"deprecated": true` is accepted as a shorthand for
`"state": "deprecated"`; if both fields are present they must agree.

### Dependencies and conflicts

`requires` lists patch ids that must be selected together with this patch, or
already applied to the install. Selecting only the dependent patch is refused
with `requires patch '...' (not selected or applied)`. Selected dependencies are
planned and applied first, so a chain of patches can be applied in one action.

```json
"requires": ["prefer-loose-overrides"]
```

This is how `freeroam-admin-tools` depends on the *Core: Loose file support*
patch (`prefer-loose-overrides`): the admin tools add loose files, and the core
patch is what makes the game load loose files ahead of its archive.

`conflicts` lists patch ids that must not be selected together:

```json
"conflicts": ["some-other-patch"]
```

A recipe may not require or conflict with itself. Dependencies are not applied
automatically — tick or pass both patches, or apply the dependency first.

### `game`

```json
"game": {
  "exe": "AssettoCorsaEVO.exe",
  "compatibility": ["version:0.10.1+release.112", "steam:27315482"],
  "tested_with": ["version:0.10.1+release.112"]
}
```

`exe` names the executable the recipe targets and therefore selects which install it
patches:

| `exe` | target |
| --- | --- |
| `AssettoCorsaEVO.exe` (default when omitted) | the game |
| `AssettoCorsaEVOServer.exe` | the dedicated server |

Existing recipes that omit `game.exe` are client/game patches, as before; no schema
change is needed. Reusable changes such as `file`, `payload`, `loose` and packaged
`bytes` still use paths relative to that target's folder (`content.kspkg`,
`uiresources/...`, and so on). The app detects both installs separately and keeps one
state folder per install. If the dedicated server isn't installed, server recipes are
listed as *Unavailable* and cannot be ticked or applied.

`compatibility` is either the string `"generic"` (the patch is not tied to a game
version) or a list of identifiers. The patch applies only when **one** of them matches
the detected install; otherwise it is refused and shown as *Different game version*.

Accepted identifiers:

| identifier | matches | notes |
| --- | --- | --- |
| `version:0.10.1+release.112` | the game's own version string | read from the executable; `0.10.1` also matches the base number |
| `steam:27315482` | Steam's build number for the install | changes when any depot updates, content included |
| `sha256:<64 hex>` | the exact executable | strictest; also changes with re-downloads |
| `build:<8 hex>:<size>` | the executable's build stamp and size | survives a re-download of the same build |

Find the current values with `acpatches game` for the game, or
`acpatches game --target server` for the dedicated server (`--server-dir <path>` also
overrides Steam detection). The dedicated server reads its Steam build id from its own
manifest (app `4564210`), so `steam:` values differ from the game's. `tested_with` is
informational: it records what a patch was verified against without restricting it.

Prefer `version:` or `steam:` when a patch depends on specific game code or content, and
`"generic"` when it only depends on something stable you have anchored properly. The
Eifel patch uses both a version and a Steam build so a re-released build of the same
version still works.

### `variants`

When a patch needs different anchors or different bytes for different game builds
(for example the game's main branch and its experimental beta), use schema `2`
and replace `changes` with `variants`:

```json
{
  "schema": 2,
  "id": "example-patch",
  "game": {
    "exe": "AssettoCorsaEVO.exe",
    "tested_with": ["version:0.10.1+release.112", "version:0.10.2+release.122"]
  },
  "variants": [
    {
      "compatibility": ["version:0.10.1+release.112", "steam:27315482"],
      "changes": [ ... changes for that build ... ]
    },
    {
      "compatibility": ["version:0.10.2+release.122", "steam:27449094"],
      "changes": [ ... changes for that build ... ]
    }
  ]
}
```

Each variant has its own `compatibility` list (the same identifiers as `game.compatibility`;
`"generic"` is not allowed) and a complete `changes` list. The app picks the one variant
whose compatibility matches the detected install, then resolves, applies, updates and
reverts only that variant. The compatibility identifiers must be disjoint across variants
so a build never matches two variants.

When `variants` is used, `game.compatibility` is optional: omit it and it is derived as the
union of all variant compatibility lists, which is what `acpatches list`, `info` and the app
show. If `game.compatibility` is supplied it must match that union. A recipe cannot have
both `changes` and `variants`. `parameters` are declared once at the top level and every
variant may use their slots. Schema `2` recipes are skipped by older app versions that
only understand schema `1`.

Use `variants` when the two builds need different changes. If the same anchors, expected
bytes and patches work on both builds, keep a single `changes` list and put both builds in
`game.compatibility`.

### Preview image

A patch can include one optional preview image shown in the app when the patch is
selected. Put `preview.png`, `preview.jpg`, `preview.jpeg` or `preview.webp` next to
`recipe.json`, or point to a file explicitly with `"preview": "art/screenshot.webp"`.
The path must stay inside the recipe folder; PNG, JPEG and WebP are accepted.

Wide images work best. The app scales the image to the details panel while keeping its
aspect ratio.

## `parameters`

A patch can expose one or more numeric options. The defaults are used unless the user
changes them, so adding parameters does not change how an existing recipe behaves.

```json
"parameters": [
  {
    "id": "zoomed_fov",
    "label": "Zoomed FOV",
    "type": "float",
    "default": 30,
    "min": 10,
    "max": 50,
    "step": 1,
    "unit": "°",
    "help": "Field of view while holding the left mouse button while walking."
  }
]
```

| field | required | meaning |
| --- | --- | --- |
| `id` | yes | name used by `patch` segments and `--set`; letters, digits and underscores |
| `label` | no | what the app shows; defaults to `id` |
| `type` | no | `float` (default) or `integer` |
| `default` | yes | value used when the user does not choose one |
| `min` / `max` | yes | hard bounds; values outside them are rejected |
| `step` | no | UI increment; defaults to `0.1` for floats and `1` for integers |
| `unit` | no | suffix shown next to the value, such as `°` |
| `help` | no | one sentence shown as the field tooltip |

Values are embedded in a change's `patch` as fixed-width slots. A `patch` can therefore
be either a hex string (the existing form) or a list of hex strings and parameter slots:

```json
"patch": [
  "B8",
  {"param": "zoomed_fov", "as": "float32le"},
  "E9 05 00 00 00"
]
```

Supported encodings are `float32le` (four bytes), `float64le` (eight bytes),
`int32le` and `uint32le` (four bytes). A float parameter can use `float32le` or
`float64le` as long as the slot matches the target value; an integer parameter must use
`int32le` or `uint32le`. The resolved patch must be exactly as long as `expect`, so a
parameter can never change the size of an edit or the file layout.

Parameters are validated when the recipe loads: defaults and bounds must be finite,
`min` must be below `max`, the default must be inside the range, and every referenced
parameter must exist. Applied values are recorded in `state.json`; revert still restores
the original bytes exactly.

From the command line, override options with `--set` on `plan` or `apply`:

```bash
acpatches apply walk-left-click-zoom --set walk-left-click-zoom.zoomed_fov=25
```

## `changes[]`

Each change is one of the kinds below.

### `kind: "bytes"`

| field | required | meaning |
| --- | --- | --- |
| `file` | yes | path relative to the game folder, or the entry path when `container` is set |
| `container` | no | a `.kspkg` holding `file`; the edit happens inside the package |
| `region` | no | PE section to scan (`.text` for code); omit to scan the whole file |
| `anchors` | one locator | hex patterns with `??` wildcards; the site is `match + write_at` |
| `offset` | one locator | absolute file offset |
| `rva` | one locator | virtual address relative to the image base |
| `write_at` | no | offset from the anchor match to the write site (default 0) |
| `expect` | yes | the bytes that must be there now; recorded for the revert |
| `patch` | yes | the bytes to write |
| `guards` | no | byte strings that must also appear, forward from the write site |
| `guard_window` | no | how far forward to look for guards (default 128) |

Exactly one locator (`anchors`, `offset`, or `rva`) is allowed. Anchors are tried in
order and their matches are pooled, so list every variant of the code shape you accept.

Matching has no tolerance for guesswork:

- every pooled candidate must hold `expect` (and the guards) to count as **clean**;
- a candidate holding `patch` instead counts as **already patched** — the engine derives
  that signature from `expect`/`patch`, which is how it recognises work done by another
  tool;
- one clean candidate → appliable; more than one → `ambiguous`; none → `not_found`.

Both refusals leave the file untouched.

#### Editing inside a package

Set `container` and `file` becomes the entry path inside that package:

```json
{
  "kind": "bytes",
  "container": "content.kspkg",
  "file": "content\\tracks\\eifel\\wall.mesh",
  "anchors": ["...", "..."],
  "write_at": 0,
  "expect": "...",
  "patch": "..."
}
```

The engine opens the package, decodes the entry payload (entries may be XOR-ciphered
with the package key — the engine follows the entry's own flag), finds the site in the
*plaintext*, edits it, and writes the payload back in place. Consequences worth knowing:

- Payloads are not compressed, so a same-length edit needs no table change: the file
  table is never touched, and offsets stay valid.
- `region` and `rva` are rejected inside a container (there is no PE image to map).
- `offset`, if used, is relative to the entry payload.
- Revert restores the recorded original bytes into the same entry and rewrites the
  payload; a test asserts the whole package file hashes back to its pre-patch digest.
- A changed payload length is refused rather than shifted. Adding or removing entries is
  not supported.

To find the entry you want:

```bash
acpatches pkg list --filter eifel            # what is in the package
acpatches pkg extract "system\camerasettings.camerasettings" --out camerasettings.bin
acpatches pkg --target server list --filter serverconfig   # the dedicated server package
```

### `kind: "file"`

| field | required | meaning |
| --- | --- | --- |
| `target` | yes | path inside the game folder |
| `replace` | yes | file inside the recipe folder that replaces it |
| `sha256_before` | no | refuse unless the current file has this digest |

The original is copied into the backup store before the replacement, so revert is a
restore rather than a reconstruction. Use this for small files (settings, configs). Do
not use it for `content.kspkg`.

### `kind: "payload"`

Replaces the entire content of a file inside a package, keeping its size.

| field | required | meaning |
| --- | --- | --- |
| `container` | yes | the package holding the file |
| `file` | yes | entry path inside the package |
| `replace` | yes | file inside the recipe folder that becomes the new content |
| `pad` | no | `"protobuf"` (default), `"whitespace"` or `"none"` |
| `sha256_before` | no | refuse unless the current entry has this digest |

Packages cannot grow or shift, so the replacement must be no larger than the original
and is padded to the exact original size. With `"protobuf"`, the padding is an unknown
field that every parser skips, which is how a tiny asset can stand in for a large one.
With `"whitespace"`, trailing spaces are added, which is useful for text entries such
as JS, JSON, HTML or CSS. `"none"` requires a replacement that is already exactly the
right size. The whole original entry is kept in the backup store, so revert restores
it exactly.

Use this when a change is too large or too structural for a byte edit — replacing a
mesh, for example. Prefer `kind: "bytes"` when a small edit will do; it keeps the
backup tiny.

### `kind: "loose"`

Adds a file to the game folder (creating parent directories) without changing the
content archive. It is intended for files that a priority enabler loads before the
archive, so a loose patch normally declares a dependency on that enabler.

| field | required | meaning |
| --- | --- | --- |
| `target` | yes | path inside the game folder |
| `replace` | yes | file inside the recipe folder whose bytes become the new file |

The target must not already exist with different content. If it already exists with
exactly the same content, the patch treats it as pre-existing: applying the rest of the
patch records it without overwriting it, and reverting leaves it in place because this
tool did not create it. Otherwise revert verifies the file is still the one the patch
wrote, then deletes it and any empty directories it created.

Loose files can be built on:

```json
"requires": ["prefer-loose-overrides"]
```

A patch with `requires` on the patch that adds a loose file can edit or replace that
file with a `bytes` or `file` change; both can be selected and applied together because
the dependency order is resolved first. While such a dependent patch is applied, the
loose patch's status stays applied, and reverting the loose patch is refused until the
dependent patch is reverted first.

Two selected patches cannot both declare the same loose file target, even when they
contain identical content. A loose file already created by an applied patch also cannot
be taken over by a second loose patch. Overlapping byte edits are a conflict, and two
patches changing the same file without a dependency between them are refused.

## Bundling multiple changes in one patch

A recipe can bundle as many changes as it needs in `changes[]`. They are applied and
reverted together as one unit: if any change fails to resolve, nothing in the patch is
written. Put replacement files under the recipe's `files/` folder.

`freeroam-admin-tools` is a complete example. It declares a dependency on the loose
file enabler and bundles two loose files that work together:

```json
{
  "id": "freeroam-admin-tools",
  "requires": ["prefer-loose-overrides"],
  "changes": [
    {
      "kind": "loose",
      "target": "uiresources/ingame.html",
      "replace": "files/ingame.html"
    },
    {
      "kind": "loose",
      "target": "uiresources/js/freeroam-admin.js",
      "replace": "files/freeroam-admin.js"
    }
  ]
}
```

The first loose file overrides an archived UI file and loads the second, new script.
Both live in the patch folder and are added or removed together. The same pattern works
for any mix of `bytes`, `file`, `payload` and `loose` changes in one recipe.

## Passing `expect`/`patch` sizes

`patch` may be shorter than `expect` (common: turn the first instruction into `ret`). If
it is longer, an anchor is required so the engine knows what it is overwriting — recipes
that would silently overwrite following bytes are rejected at load time.

## What a good patch looks like

- Patch as little as possible: a return value, a branch, a limit. Every extra byte is
  another way to break.
- Anchor on the code shape the compiler produced, not on an offset, and wildcard the
  displacement bytes. Displacements move; instruction sequences rarely do.
- Add `guards` that identify *which* function you found, not just that some function
  matched. The Eifel recipe requires both the `xor al, 1` inversion and the stack
  restore, so a lookalike cannot be patched by accident.
- Run `validate` (warns about offset pinning) and `plan` against an unpatched install
  before publishing. `plan` must report exactly one hit.
- Say in `description` what the patch does *not* cover.

## Versioning

`version` is the patch's version. Bump it whenever the change set changes. Two recipes
with the same `id` in a library are rejected, so a library can be a plain git repository
where the newest recipe file wins by review, not by search order.

## State, backups, and what lives where

```
%LOCALAPPDATA%\ACEVO-Community-Patches\
  patches\                      downloaded patch library
  patches.json                  last synced commit, syncing app version, skipped recipes and installed patch versions
  <install key>\
    state.json                  what this tool applied, with original bytes
    backups\<patch id>\<file>.<sha>.bak    whole files, for kind "file"
```

When the bundled/local patch folder and the downloaded library in
`%LOCALAPPDATA%` both contain the same patch id, the recipe with the newer `version`
wins; equal versions keep the bundled/local copy. This keeps a local checkout's recipe
from being hidden by a stale downloaded library, while still letting downloaded updates
override the older patches bundled with the app.

One state folder per game or dedicated server folder (keyed by its path), so a second
install never shares a backup. `status` compares the recorded state against the files on disk and reports
`drifted` when something else changed them. Planning, apply, update and the GUI scan
reconcile the record first: when the patched bytes are no longer present (a Steam update,
a manual verify, another tool) the stale record and its backups are dropped instead of
leaving the patch stuck. The patch is then planned fresh against the files on disk, so it
shows as ready to apply (or different game version until its recipe is updated), and the
files are never written during reconciliation. If a recorded file is still on disk but
unreadable (locked or corrupt), the record is kept and revert refuses safely.

## Troubleshooting

| message | meaning |
| --- | --- |
| `no match for the anchor pattern` | game updated, or the recipe is for another build |
| `ambiguous: N clean / M patched matches` | anchor too generic; add guards or more fixed bytes |
| `candidate(s) but none hold the expected bytes` | something is there, but not what the recipe expects |
| `already patched (no backup recorded by this tool)` | another tool applied this; this tool cannot revert it |
| `changed by something else since we patched it` | Steam update or third-party edit; revert is refused |
| `overlaps patch X at 0x…` | two selected patches write the same bytes |
| `… is not in content.kspkg` | the entry path is wrong (check `acpatches pkg list --filter …`) |
| `refusing to change payload length` | the patch does not preserve the entry size |
