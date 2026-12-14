# AC Evo Community Patches

Declarative, reversible patches for **Assetto Corsa EVO**. A patch is described in
JSON: which bytes change, how to find them, and what must be there first. Nothing is
executed from a recipe, every write is backed by the original bytes recorded before it
happened, and a revert refuses to run over bytes it did not write.

> **Status: v0.2.0.** The engine and CLI are complete and tested (40 tests, including
> read-only checks against a real installation and a real 105 GB content package). A
> patch can edit any file in the game folder, or **a specific file inside
> `content.kspkg`**. The patch library holds one recipe, ported from
> [acevo-eifel-boundarybreak](https://github.com/Blumlaut/acevo-eifel-boundarybreak).
> A GUI and a distributed recipe index are the next steps.

## Why a patcher instead of a script loader

Assetto Corsa EVO ships no script API: no Lua/Python/Squirrel VM, no native table, no
reflection surface. A runtime scripting platform therefore costs one reverse-engineering
effort *per capability*, forever, and that cost lands on the person maintaining the
platform.

A patcher inverts that. The unit of work is a patch, which one contributor can write in
an evening, and which the platform then distributes, versions, verifies, applies and
reverts for everyone else. The platform never needs to understand the game; it needs to
know how to apply and undo a described change safely.

## Using it

```bash
python -m acpatches.cli list --check      # what is available, and what is applied
python -m acpatches.cli info  eifel-free-roam-no-respawn
python -m acpatches.cli plan  eifel-free-roam-no-respawn      # resolve, write nothing
python -m acpatches.cli apply eifel-free-roam-no-respawn --dry-run
python -m acpatches.cli apply eifel-free-roam-no-respawn      # elevated, game closed
python -m acpatches.cli status
python -m acpatches.cli revert --all

# inspecting a package while writing a patch
python -m acpatches.cli pkg list --filter eifel
python -m acpatches.cli pkg extract "system\\camerasettings.camerasettings" --out out.bin
```

`pip install -e .` gives you an `acpatches` command instead.

Exit codes: `0` success, `1` refused or failed, `2` usage error. Every command takes
`--json` for scripted use, `--game-dir` to point at a non-Steam install, and
`--patch-dir` to choose a recipe library.

## Safety model

| rule | why |
| --- | --- |
| Resolve before writing: every change must match exactly one site with the expected original bytes | a patcher that guesses is a crash |
| Record the original bytes in the state file *before* the write | a crash mid-write is always recoverable |
| Re-read and verify after every write, roll back automatically on mismatch | a partial patch never survives |
| Refuse to revert bytes that no longer match what we wrote | Steam updates and other tools move on; restoring blind would corrupt |
| Detect a patch applied by another tool, and refuse to double-apply | your exe may already be patched — that is normal, not an error |
| Refuse overlapping patches in one selection | two patches on one byte is a support nightmare |
| Inside a package, edit the payload in place and never rewrite the file table | offsets and ciphered payloads stay valid, so a revert is exact |
| Refuse to run while the game is running, and refuse to write to Program Files unelevated | Windows keeps the image locked; the folder is protected |
| Recipes are data; nothing in them is executed | a patch library is a reviewable artefact, not a plugin ecosystem |

A recipe can be pinned to exact game builds (`sha256:` list) or written to survive
updates by anchoring on code patterns. `validate` warns about pinned offsets for that
reason.

## Writing a patch

A minimal recipe that turns a function's first instruction into `xor al, al; ret`:

```json
{
  "schema": 1,
  "id": "eifel-free-roam-no-respawn",
  "name": "Eifel free roam: no out-of-bounds respawn",
  "version": "1.0.0",
  "authors": ["Blumlaut"],
  "game": { "exe": "AssettoCorsaEVO.exe" },
  "changes": [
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
  ]
}
```

Full field reference: [docs/RECIPES.md](docs/RECIPES.md).

Before sending a recipe: `acpatches validate <recipe>` then `acpatches plan <recipe>`
against an unpatched install, and check that it resolves to exactly one site.

## Limits, stated plainly

- Two change kinds: `bytes` (byte edits, in a plain file or in a package entry) and
  `file` (whole-file replacement for small files). Entries cannot be added or removed,
  and edits must preserve the payload length — payloads are not compressed, so this is
  almost never a restriction.
- `content.kspkg` is 105 GB: writes are verified by re-reading the entry and comparing
  the payload digest, not by hashing the whole package.
- A patch that stores no backup cannot be undone by this tool — it detects that state
  and says so instead of pretending.
- No signing or trust chain yet. Recipes are plain JSON reviewed in pull requests; the
  tool executes nothing from them, but you should still read what you apply.
- Windows only, single executable target per patch.

## Development

```bash
python -m unittest discover -s tests       # 40 tests; game-specific ones skip if absent
```

Layout: `acpatches/pe.py` (PE32+ mapping), `patterns.py` (hex/`??` scanning),
`kspkg.py` (package reader/writer), `recipe.py` (schema and validation),
`engine.py` (resolve/apply/revert/status), `store.py` (state and backups), `cli.py`,
`target.py` (Steam detection, build identity).

MIT licensed.
