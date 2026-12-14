"""Resolve, apply, verify and revert patches.

Invariants this file exists to enforce:

  * nothing is written until every change in the selection has resolved to
    exactly one site with the expected original bytes present;
  * the original bytes are recorded in the state file *before* the write, so a
    crash mid-write is always recoverable;
  * a revert refuses to run over bytes it did not write (Steam update, user
    edit, third-party tool) unless explicitly forced;
  * two selected patches may never touch overlapping bytes.
"""

from __future__ import annotations

import datetime
import hashlib
import pathlib

from . import kspkg, patterns, pe as pemod
from .recipe import Change, Recipe
from .store import Store
from .target import Install

CLEAN = "clean"
PATCHED = "patched"
NOT_FOUND = "not_found"
AMBIGUOUS = "ambiguous"


class PatchError(Exception):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _guards_ok(data: bytes, offset: int, change: Change) -> bool:
    """Guards must appear *after* the write site, within guard_window bytes.

    Forward-only by design: it is what makes 'this is the function that returns
    a bool then restores the stack' a checkable statement rather than a guess.
    """
    if not change.guards:
        return True
    hi = min(len(data), offset + len(change.expect) + change.guard_window)
    window = data[offset:hi]
    return all(guard in window for guard in change.guards)


class Hit:
    """One change, resolved against one file on disk."""

    __slots__ = (
        "index",
        "change",
        "path",
        "offset",
        "state",
        "detail",
        "container",
        "entry_path",
    )

    def __init__(
        self, index, change, path, offset, state, detail="", container=None, entry_path=None
    ):
        self.index = index
        self.change = change
        self.path = path
        self.offset = offset
        self.state = state
        self.detail = detail
        self.container = container
        self.entry_path = entry_path

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<Hit {self.path.name}@{self.offset} {self.state}>"


def _package_path(game_dir, container: str) -> pathlib.Path:
    return pathlib.Path(game_dir) / container


def _read_container(
    game_dir, container: str, entry_path: str, cache: dict | None = None
) -> tuple[bytes, str]:
    """Read a payload out of a package; returns (plaintext, resolved entry path)."""
    key = ("pkg", str(container).lower(), entry_path.replace("/", "\\").casefold())
    if cache is not None and key in cache:
        return cache[key]
    with kspkg.KsPkg(str(_package_path(game_dir, container))) as package:
        entry = package.require(entry_path)
        value = (package.read_payload(entry), entry.path)
    if cache is not None:
        cache[key] = value
    return value


def _write_container(game_dir, container: str, entry_path: str, payload: bytes) -> None:
    with kspkg.KsPkg(str(_package_path(game_dir, container))) as package:
        entry = package.require(entry_path)
        package.write_payload(entry, payload)


class Plan:
    def __init__(self, recipe: Recipe, install: Install):
        self.recipe = recipe
        self.install = install
        self.hits: list[Hit] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def applied(self) -> bool:
        return bool(self.hits) and all(h.state == PATCHED for h in self.hits)

    @property
    def actionable(self) -> bool:
        return self.ok and any(h.state == CLEAN for h in self.hits)

    def describe_state(self) -> str:
        if any(h.state in (NOT_FOUND, AMBIGUOUS) for h in self.hits):
            return "unresolved"
        clean = sum(1 for h in self.hits if h.state == CLEAN)
        patched = sum(1 for h in self.hits if h.state == PATCHED)
        if clean == len(self.hits):
            return "not applied"
        if patched == len(self.hits):
            return "applied"
        return f"partial ({patched}/{len(self.hits)} applied)"


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------


def _read(path: pathlib.Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise PatchError(f"cannot read {path}: {exc}") from None


def _patched_variant(change: Change, text: str):
    """Anchor with the write site already replaced by the patch bytes.

    Lets a recipe recognise its own work in a file someone else patched (or in a
    file we patched before the state file was lost) without declaring a second
    pattern. Only derivable when the patch is the same length as `expect`.
    """
    if len(change.patch) != len(change.expect) or not text:
        return None
    pattern, mask = patterns.parse_pattern(text)
    pattern = bytearray(pattern)
    mask = list(mask)
    for index in range(len(change.expect)):
        position = change.write_at + index
        if position >= len(pattern):
            return None
        pattern[position] = change.patch[index]
        mask[position] = True
    return bytes(pattern), tuple(mask)


def _locate_bytes(
    change: Change, data: bytes, image: pemod.PE64 | None
) -> tuple[int | None, str, str]:
    """Return (offset, state, detail) for a bytes change."""
    candidates: list[int] = []
    patched_candidates: list[int] = []

    if change.offset is not None:
        candidates = [change.offset]
    elif change.rva is not None:
        if image is None:
            return None, NOT_FOUND, "rva targeting needs a PE file"
        try:
            candidates = [image.rva_to_offset(change.rva)]
        except pemod.PEError as exc:
            return None, NOT_FOUND, str(exc)
    else:
        start, end = (0, len(data))
        if image is not None:
            try:
                start, end = image.region_range(change.region)
            except pemod.PEError as exc:
                return None, NOT_FOUND, str(exc)
        for text in change.anchors:
            try:
                pattern, mask = patterns.parse_pattern(text)
            except patterns.PatternError as exc:
                return None, NOT_FOUND, f"bad anchor {text!r}: {exc}"
            for found in patterns.find_all(data, pattern, mask, start, end):
                offset = found + change.write_at
                if offset not in candidates:
                    candidates.append(offset)

            derived = _patched_variant(change, text)
            if derived is not None:
                d_pattern, d_mask = derived
                for found in patterns.find_all(data, d_pattern, d_mask, start, end):
                    offset = found + change.write_at
                    if offset not in patched_candidates:
                        patched_candidates.append(offset)

    candidates = sorted(candidates)
    patched_candidates = sorted(patched_candidates)
    clean = [
        o
        for o in candidates
        if data[o : o + len(change.expect)] == change.expect
        and _guards_ok(data, o, change)
    ]
    patched = [
        o
        for o in candidates + patched_candidates
        if data[o : o + len(change.patch)] == change.patch and _guards_ok(data, o, change)
    ]

    if len(clean) == 1:
        return clean[0], CLEAN, ""
    if not clean and len(patched) == 1:
        return patched[0], PATCHED, "already patched (no backup recorded by this tool)"
    if not clean and not patched:
        if not candidates:
            return None, NOT_FOUND, "no match for the anchor pattern"
        return None, NOT_FOUND, f"{len(candidates)} candidate(s) but none hold the expected bytes"
    return None, AMBIGUOUS, f"ambiguous: {len(clean)} clean / {len(patched)} patched matches"


def _load_target(path: pathlib.Path, cache: dict | None):
    """Read a target file once per scan, with its PE image if it is one."""
    if cache is not None and path in cache:
        return cache[path]
    data = _read(path)
    image = None
    if path.suffix.lower() == ".exe":
        try:
            image = pemod.PE64(str(path), data)
        except pemod.PEError:
            image = None
    value = (data, image)
    if cache is not None:
        cache[path] = value
    return value


def plan_recipe(
    recipe: Recipe,
    install: Install,
    state_entry: dict | None = None,
    cache: dict | None = None,
) -> Plan:
    plan = Plan(recipe, install)

    if recipe.game.exe and recipe.game.exe != install.exe_name:
        plan.errors.append(
            f"recipe targets {recipe.game.exe!r}, this install has {install.exe_name!r}"
        )

    compatibility = recipe.game.compatibility
    if compatibility != "generic":
        available = install.identifiers()
        if not set(compatibility) & available:
            plan.errors.append(
                "made for game version "
                f"{', '.join(compatibility)}; this is {install.label()}"
            )

    if state_entry:
        _hits_from_state(plan, state_entry)
        return plan

    for index, change in enumerate(recipe.changes):
        if change.container and change.kind in ("bytes", "payload"):
            try:
                package = install.path_of(change.container)
            except Exception as exc:
                plan.errors.append(f"{change.container}: {exc}")
                continue
            if not package.is_file():
                plan.errors.append(f"{change.container}: package not found")
                continue
            try:
                payload, entry_path = _read_container(
                    install.directory, change.container, change.file, cache
                )
            except kspkg.KsPkgError as exc:
                plan.errors.append(f"{change.container}: {exc}")
                continue
            offset = None
            if change.kind == "bytes":
                offset, state, detail = _locate_bytes(change, payload, None)
            else:
                try:
                    replacement = (
                        recipe.directory / (change.replace or "")
                    ).resolve().read_bytes()
                except OSError as exc:
                    plan.errors.append(f"{change.file}: cannot read replacement ({exc})")
                    continue
                try:
                    wanted = (
                        kspkg.pad_protobuf(replacement, len(payload))
                        if change.pad == "protobuf"
                        else replacement
                    )
                except kspkg.KsPkgError as exc:
                    plan.errors.append(f"{change.file}: {exc}")
                    continue
                if len(wanted) != len(payload):
                    plan.errors.append(
                        f"{change.file}: replacement must be exactly "
                        f"{len(payload)} bytes"
                    )
                    continue
                if payload == wanted:
                    state, detail = PATCHED, ""
                elif change.sha256_before and _sha(payload) != change.sha256_before:
                    state, detail = (
                        NOT_FOUND,
                        "entry content is not the original this patch expects",
                    )
                else:
                    state, detail = CLEAN, ""
            plan.hits.append(
                Hit(
                    index,
                    change,
                    package,
                    offset,
                    state,
                    detail,
                    change.container,
                    entry_path,
                )
            )
            if state in (NOT_FOUND, AMBIGUOUS):
                plan.errors.append(f"{change.file} inside {change.container}: {detail}")
            continue

        relative = change.file if change.kind == "bytes" else (change.target or change.file)
        try:
            path = install.path_of(relative)
        except Exception as exc:
            plan.errors.append(f"{relative}: {exc}")
            continue
        if not path.is_file():
            plan.errors.append(f"{relative}: file not found in the game folder")
            continue

        if change.kind == "bytes":
            data, image = _load_target(path, cache)
            offset, state, detail = _locate_bytes(change, data, image)
            plan.hits.append(Hit(index, change, path, offset, state, detail))
            if state in (NOT_FOUND, AMBIGUOUS):
                plan.errors.append(f"{relative}: {detail}")
            continue

        # whole-file change
        source = (recipe.directory / (change.replace or "")).resolve()
        try:
            replacement = source.read_bytes()
        except OSError as exc:
            plan.errors.append(f"{relative}: cannot read replacement ({exc})")
            continue
        current = _read(path)
        current_sha = _sha(current)
        target_sha = _sha(replacement)
        if current_sha == target_sha:
            plan.hits.append(Hit(index, change, path, None, PATCHED))
        elif change.sha256_before and current_sha != change.sha256_before:
            plan.hits.append(Hit(index, change, path, None, NOT_FOUND))
            plan.errors.append(
                f"{relative}: unexpected content (sha256 {current_sha[:12]}…, "
                f"recipe expects {change.sha256_before[:12]}…)"
            )
        else:
            plan.hits.append(Hit(index, change, path, None, CLEAN))

    return plan


def _hits_from_state(plan: Plan, entry: dict) -> None:
    """Re-derive hit state from what we recorded when we applied the patch.

    Scanning cannot work after the patch is applied (its anchor bytes are gone),
    so a previously applied patch is always resolved from the state file, and
    verified byte by byte against the file as it is now.
    """
    recorded: list[dict] = list(entry.get("files") or [])
    try:
        used: set[int] = set()
        for index, change in enumerate(plan.recipe.changes):
            if change.container:
                relative = change.container
            elif change.kind == "bytes":
                relative = change.file
            else:
                relative = change.target or change.file
            path = plan.install.path_of(relative)
            match_position = None
            for position, file_entry in enumerate(recorded):
                if position in used:
                    continue
                if change.container:
                    expected_kind = "payload" if change.kind == "payload" else "kspkg"
                    if file_entry.get("kind") != expected_kind:
                        continue
                    if file_entry.get("entry", "").replace("/", "\\").casefold() != (
                        change.file.replace("/", "\\").casefold()
                    ):
                        continue
                elif not pathlib.Path(
                    file_entry.get("path", "")
                ).as_posix().lower().endswith(
                    pathlib.PurePath(relative).as_posix().lower()
                ):
                    continue
                match_position = position
                break
            if match_position is None:
                plan.hits.append(
                    Hit(index, change, path, None, NOT_FOUND, "no recorded state for this change")
                )
                plan.errors.append(f"{relative}: no recorded state; apply state is incomplete")
                continue
            used.add(match_position)
            file_entry = recorded[match_position]
            if not path.is_file():
                plan.hits.append(Hit(index, change, path, None, NOT_FOUND, "file is missing"))
                plan.errors.append(f"{relative}: file is missing")
                continue
            if change.container:
                try:
                    data, _ = _read_container(
                        plan.install.directory, change.container, change.file
                    )
                except (OSError, kspkg.KsPkgError) as exc:
                    plan.hits.append(
                        Hit(index, change, path, None, NOT_FOUND, f"cannot read ({exc})")
                    )
                    plan.errors.append(f"{relative}: cannot read ({exc})")
                    continue
            else:
                data = path.read_bytes()
            if change.kind == "bytes":
                change_entry = (file_entry.get("changes") or [{}])[0]
                offset = int(change_entry.get("offset", 0))
                patch = bytes.fromhex((change_entry.get("patch") or change.patch.hex()))
                orig = bytes.fromhex((change_entry.get("orig") or change.expect.hex()))
                current = data[offset : offset + len(patch)]
                if current == patch:
                    state = PATCHED
                elif current == orig:
                    state = CLEAN
                else:
                    state = NOT_FOUND
                    plan.errors.append(
                        f"{relative}@0x{offset:x}: changed by something else since we "
                        "patched it (Steam update or another tool)"
                    )
                plan.hits.append(
                    Hit(
                        index,
                        change,
                        path,
                        offset,
                        state,
                        "",
                        change.container,
                        file_entry.get("entry"),
                    )
                )
            else:
                current_sha = _sha(data)
                if current_sha == file_entry.get("sha256_after"):
                    plan.hits.append(Hit(index, change, path, None, PATCHED))
                elif current_sha == file_entry.get("sha256_before"):
                    plan.hits.append(Hit(index, change, path, None, CLEAN))
                else:
                    plan.hits.append(Hit(index, change, path, None, NOT_FOUND))
                    plan.errors.append(
                        f"{relative}: changed by something else since we patched it"
                    )
    except OSError as exc:
        plan.errors.append(f"cannot read patched files: {exc}")


def plan_set(
    recipes: list[Recipe],
    install: Install,
    state: dict | None = None,
    cache: dict | None = None,
) -> list[Plan]:
    """Plan a selection and reject selections that cannot coexist."""
    known = (state or {}).get("patches", {})
    plans = [
        plan_recipe(r, install, known.get(r.id), cache) for r in recipes
    ]
    ids = [p.recipe.id for p in plans]
    by_id = {p.recipe.id: p for p in plans}

    selected = set(ids)
    applied_ids = set((state or {}).get("patches", {}))

    for plan in plans:
        for required in plan.recipe.requires:
            if required not in selected and required not in applied_ids:
                plan.errors.append(f"requires patch {required!r} (not selected or applied)")
        for blocked in plan.recipe.conflicts:
            if blocked in selected:
                plan.errors.append(f"conflicts with patch {blocked!r}")

    # overlapping byte ranges across the selection
    owners: dict[str, list[tuple[int, int, str]]] = {}
    for plan in plans:
        for hit in plan.hits:
            if hit.state == PATCHED or hit.offset is None:
                continue
            key = str(hit.path).lower()
            owners.setdefault(key, []).append(
                (hit.offset, hit.offset + len(hit.change.patch), plan.recipe.id)
            )
    for path, ranges in owners.items():
        ranges.sort()
        for i in range(len(ranges) - 1):
            a_start, a_end, a_id = ranges[i]
            b_start, b_end, b_id = ranges[i + 1]
            if a_end > b_start and a_id != b_id:
                for rid in (a_id, b_id):
                    by_id[rid].errors.append(
                        f"overlaps patch {b_id if rid == a_id else a_id} at "
                        f"0x{a_start:x} in {pathlib.Path(path).name}"
                    )
    return plans


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _require_mutation_allowed() -> None:
    from .target import is_admin, is_running

    if is_running():
        raise PatchError("Assetto Corsa EVO is running - close the game first")
    if not is_admin():
        raise PatchError(
            "the game folder is protected; run this elevated (the patcher will not "
            "write to Program Files unelevated)"
        )


def apply_plans(
    plans: list[Plan], store: Store, *, dry_run: bool = False
) -> list[dict]:
    results: list[dict] = []
    state = store.load()

    blocked = [p for p in plans if not p.ok]
    if blocked:
        for plan in blocked:
            for error in plan.errors:
                results.append({"id": plan.recipe.id, "status": "refused", "detail": error})
        return results

    todo = [p for p in plans if p.actionable]
    for plan in plans:
        if not plan.actionable:
            detail = plan.describe_state()
            notes = sorted({h.detail for h in plan.hits if h.detail})
            if notes:
                detail += " - " + "; ".join(notes)
            results.append(
                {
                    "id": plan.recipe.id,
                    "status": "skipped" if plan.ok else "refused",
                    "detail": detail,
                }
            )

    if dry_run:
        for plan in todo:
            results.append(
                {
                    "id": plan.recipe.id,
                    "status": "would apply",
                    "detail": "; ".join(
                        f"{h.path.name}@0x{h.offset:x}" for h in plan.hits if h.state == CLEAN
                    ),
                }
            )
        return results

    if todo:
        _require_mutation_allowed()

    for plan in todo:
        recipe = plan.recipe
        entry_files: list[dict] = []
        payloads: dict[int, bytes] = {}

        for index, change in enumerate(recipe.changes):
            hit = next((h for h in plan.hits if h.index == index), None)
            if hit is None or hit.state != CLEAN:
                continue

            if change.container and change.kind == "payload":
                payload, entry_path = _read_container(
                    store.game_dir, change.container or "", change.file
                )
                replacement = (
                    recipe.directory / (change.replace or "")
                ).resolve().read_bytes()
                patched = (
                    kspkg.pad_protobuf(replacement, len(payload))
                    if change.pad == "protobuf"
                    else replacement
                )
                if len(patched) != len(payload):
                    raise PatchError(
                        f"{change.file}: replacement must be exactly "
                        f"{len(payload)} bytes"
                    )
                backup = store.backup_file(recipe.id, change.file, payload)
                entry_files.append(
                    {
                        "kind": "payload",
                        "path": change.container,
                        "entry": entry_path,
                        "sha256_before": _sha(payload),
                        "sha256_after": _sha(patched),
                        "backup": backup,
                    }
                )
                payloads[len(entry_files) - 1] = patched
                continue

            if change.container and change.kind == "bytes":
                payload, entry_path = _read_container(
                    store.game_dir, change.container or "", change.file
                )
                offset = hit.offset
                original = payload[offset : offset + len(change.patch)]
                patched = bytearray(payload)
                patched[offset : offset + len(change.patch)] = change.patch
                patched = bytes(patched)
                entry_files.append(
                    {
                        "kind": "kspkg",
                        "path": change.container,
                        "entry": entry_path,
                        "entry_sha256_before": _sha(payload),
                        "entry_sha256_after": _sha(patched),
                        "changes": [
                            {
                                "offset": offset,
                                "length": len(change.patch),
                                "orig": original.hex(),
                                "patch": change.patch.hex(),
                            }
                        ],
                    }
                )
                payloads[len(entry_files) - 1] = patched
                continue

            data = hit.path.read_bytes()
            relative = str(hit.path.relative_to(store.game_dir))

            if change.kind == "bytes":
                offset = hit.offset
                entry_files.append(
                    {
                        "kind": "bytes",
                        "path": relative,
                        "sha256_before": _sha(data),
                        "changes": [
                            {
                                "offset": offset,
                                "length": len(change.patch),
                                "orig": data[offset : offset + len(change.patch)].hex(),
                                "patch": change.patch.hex(),
                            }
                        ],
                    }
                )
            else:
                source = (recipe.directory / (change.replace or "")).resolve()
                replacement = source.read_bytes()
                backup = store.backup_file(
                    recipe.id, change.target or hit.path.name, data
                )
                entry_files.append(
                    {
                        "kind": "file",
                        "path": relative,
                        "sha256_before": _sha(data),
                        "sha256_after": _sha(replacement),
                        "backup": backup,
                    }
                )
                payloads[len(entry_files) - 1] = replacement

        # Record intent and originals first, so a crash mid-write is recoverable.
        state["patches"][recipe.id] = {
            "version": recipe.version,
            "applied_at": _now(),
            "build": install_build(store),
            "parameters": dict(recipe.values),
            "files": entry_files,
            "status": "pending-write",
        }
        store.save(state)

        try:
            for position, entry in enumerate(entry_files):
                path = pathlib.Path(store.game_dir) / entry["path"]
                if entry["kind"] == "bytes":
                    with open(path, "r+b") as handle:
                        for change in entry["changes"]:
                            handle.seek(change["offset"])
                            handle.write(bytes.fromhex(change["patch"]))
                        handle.flush()
                        os_fsync(handle)
                elif entry["kind"] in ("kspkg", "payload"):
                    _write_container(
                        store.game_dir, entry["path"], entry["entry"], payloads[position]
                    )
                else:
                    with open(path, "wb") as handle:
                        handle.write(payloads[position])
                        handle.flush()
                        os_fsync(handle)
        except (OSError, kspkg.KsPkgError) as exc:
            _rollback(store, state, recipe.id)
            results.append(
                {
                    "id": recipe.id,
                    "status": "failed",
                    "detail": f"{exc} - changes rolled back",
                }
            )
            continue

        verification = _verify_entry_files(store, entry_files)
        if verification:
            _rollback(store, state, recipe.id)
            results.append(
                {"id": recipe.id, "status": "failed", "detail": verification + " - rolled back"}
            )
            continue

        state["patches"][recipe.id]["status"] = "applied"
        store.save(state)
        results.append({"id": recipe.id, "status": "applied", "detail": ""})

    return results


def os_fsync(f) -> None:
    import os

    os.fsync(f.fileno())


def install_build(store: Store) -> dict:
    from . import target

    exe = pathlib.Path(store.game_dir) / target.EXE_NAME
    if not exe.is_file():
        return {}
    return {
        "size": exe.stat().st_size,
        "sha256": target.exe_sha256(exe),
    }


def _verify_entry_files(store: Store, entry_files: list[dict]) -> str:
    for entry in entry_files:
        if entry["kind"] == "payload":
            try:
                payload, _ = _read_container(store.game_dir, entry["path"], entry["entry"])
            except (OSError, kspkg.KsPkgError) as exc:
                return f"cannot re-read {entry['entry']} ({exc})"
            if _sha(payload) != entry["sha256_after"]:
                return f"{entry['entry']}: replacement did not stick"
            continue
        if entry["kind"] == "kspkg":
            try:
                payload, _ = _read_container(store.game_dir, entry["path"], entry["entry"])
            except (OSError, kspkg.KsPkgError) as exc:
                return f"cannot re-read {entry['entry']} ({exc})"
            for change in entry["changes"]:
                got = payload[change["offset"] : change["offset"] + change["length"]]
                if got != bytes.fromhex(change["patch"]):
                    return (
                        f"{entry['entry']} in {entry['path']}: bytes at "
                        f"0x{change['offset']:x} did not stick"
                    )
            continue
        path = pathlib.Path(store.game_dir) / entry["path"]
        try:
            data = path.read_bytes()
        except OSError as exc:
            return f"cannot re-read {entry['path']} ({exc})"
        if entry["kind"] == "bytes":
            for change in entry["changes"]:
                got = data[
                    change["offset"] : change["offset"] + change["length"]
                ]
                if got != bytes.fromhex(change["patch"]):
                    return f"{entry['path']}: bytes at 0x{change['offset']:x} did not stick"
        else:
            if _sha(data) != entry["sha256_after"]:
                return f"{entry['path']}: replacement did not stick"
    return ""


def _rollback(store: Store, state: dict, patch_id: str) -> None:
    entry = state["patches"].get(patch_id)
    if not entry:
        return
    for file_entry in entry.get("files", []):
        path = pathlib.Path(store.game_dir) / file_entry["path"]
        try:
            if file_entry["kind"] == "bytes":
                with open(path, "r+b") as f:
                    for change in file_entry["changes"]:
                        f.seek(change["offset"])
                        f.write(bytes.fromhex(change["orig"]))
                    f.flush()
                    os_fsync(f)
            elif file_entry["kind"] == "payload":
                payload = store.read_backup(file_entry["backup"])
                _write_container(
                    store.game_dir, file_entry["path"], file_entry["entry"], payload
                )
            elif file_entry["kind"] == "kspkg":
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"]
                )
                edited = bytearray(payload)
                for change in file_entry["changes"]:
                    offset = change["offset"]
                    edited[offset : offset + change["length"]] = bytes.fromhex(change["orig"])
                _write_container(
                    store.game_dir, file_entry["path"], file_entry["entry"], bytes(edited)
                )
            else:
                payload = store.read_backup(file_entry["backup"])
                with open(path, "wb") as f:
                    f.write(payload)
                    f.flush()
                    os_fsync(f)
        except (OSError, kspkg.KsPkgError):
            pass
    state["patches"].pop(patch_id, None)
    store.save(state)
    store.drop_backups(patch_id)


# ---------------------------------------------------------------------------
# revert / status
# ---------------------------------------------------------------------------


def revert_patch(store: Store, patch_id: str, *, force: bool = False, dry_run: bool = False) -> dict:
    state = store.load()
    entry = state["patches"].get(patch_id)
    if not entry:
        return {"id": patch_id, "status": "skipped", "detail": "not applied by this tool"}

    drift: list[str] = []
    payloads: list[tuple[pathlib.Path, bytes]] = []
    bytes_targets: dict[pathlib.Path, bytes] = {}
    container_writes: list[tuple[str, str, bytes]] = []

    for file_entry in entry.get("files", []):
        path = pathlib.Path(store.game_dir) / file_entry["path"]
        if file_entry["kind"] == "payload":
            try:
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"]
                )
            except (OSError, kspkg.KsPkgError) as exc:
                drift.append(f"{file_entry['entry']}: cannot read ({exc})")
                continue
            if _sha(payload) != file_entry.get("sha256_after") and not force:
                drift.append(f"{file_entry['entry']} was changed by something else")
                continue
            try:
                container_writes.append(
                    (
                        file_entry["path"],
                        file_entry["entry"],
                        store.read_backup(file_entry["backup"]),
                    )
                )
            except OSError as exc:
                drift.append(f"backup for {file_entry['entry']} is missing ({exc})")
            continue

        if file_entry["kind"] == "kspkg":
            try:
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"]
                )
            except (OSError, kspkg.KsPkgError) as exc:
                drift.append(f"{file_entry['entry']}: cannot read ({exc})")
                continue
            edited = bytearray(payload)
            for change in file_entry["changes"]:
                offset = change["offset"]
                length = change["length"]
                current = payload[offset : offset + length]
                if current == bytes.fromhex(change["orig"]) and not force:
                    continue  # already reverted
                if current != bytes.fromhex(change["patch"]):
                    drift.append(
                        f"{file_entry['entry']}@0x{offset:x} was changed by something else"
                    )
                    continue
                edited[offset : offset + length] = bytes.fromhex(change["orig"])
            container_writes.append(
                (file_entry["path"], file_entry["entry"], bytes(edited))
            )
            continue
        if file_entry["kind"] == "bytes":
            # Several changes can land in the same file. Edit one working copy
            # and write it once at the end; separate snapshots would overwrite
            # each other's restores.
            data = bytes_targets.get(path)
            if data is None:
                data = path.read_bytes()
            for change in file_entry["changes"]:
                offset = change["offset"]
                length = change["length"]
                current = data[offset : offset + length]
                if current == bytes.fromhex(change["orig"]) and not force:
                    continue  # already reverted
                if current != bytes.fromhex(change["patch"]):
                    drift.append(
                        f"{file_entry['path']}@0x{offset:x} was changed by something else"
                    )
                    continue
                edited = bytearray(data)
                edited[offset : offset + length] = bytes.fromhex(change["orig"])
                data = bytes(edited)
            bytes_targets[path] = data
        else:
            data = path.read_bytes()
            if _sha(data) != file_entry.get("sha256_after") and not force:
                drift.append(f"{file_entry['path']} was changed by something else")
            try:
                payloads.append((path, store.read_backup(file_entry["backup"])))
            except OSError as exc:
                drift.append(f"backup for {file_entry['path']} is missing ({exc})")

    if drift and not force:
        return {
            "id": patch_id,
            "status": "refused",
            "detail": "; ".join(drift) + " - use --force to restore the backup anyway",
        }

    for path, data in bytes_targets.items():
        payloads.append((path, data))

    if dry_run:
        return {"id": patch_id, "status": "would revert", "detail": ""}

    _require_mutation_allowed()
    for path, data in payloads:
        with open(path, "wb") as f:
            f.write(data)
            f.flush()
            os_fsync(f)
    for container, entry_path, data in container_writes:
        _write_container(store.game_dir, container, entry_path, data)

    state["patches"].pop(patch_id, None)
    store.save(state)
    store.drop_backups(patch_id)
    return {"id": patch_id, "status": "reverted", "detail": ""}


def status(store: Store, recipes: list[Recipe] | None = None) -> list[dict]:
    state = store.load()
    rows: list[dict] = []
    known = state.get("patches", {})

    if recipes:
        for recipe in recipes:
            entry = known.get(recipe.id)
            if not entry:
                rows.append({"id": recipe.id, "status": "not applied", "detail": ""})
                continue
            rows.append(_status_from_entry(store, recipe.id, entry))
    else:
        for patch_id, entry in sorted(known.items()):
            rows.append(_status_from_entry(store, patch_id, entry))
    return rows


def _status_from_entry(store: Store, patch_id: str, entry: dict) -> dict:
    intact = True
    missing = []
    for file_entry in entry.get("files", []):
        if file_entry["kind"] == "payload":
            try:
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"]
                )
            except (OSError, kspkg.KsPkgError):
                missing.append(f"{file_entry['entry']} (unreadable)")
                continue
            if _sha(payload) != file_entry.get("sha256_after"):
                intact = False
            continue
        if file_entry["kind"] == "kspkg":
            try:
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"]
                )
            except (OSError, kspkg.KsPkgError):
                missing.append(f"{file_entry['entry']} (unreadable)")
                continue
            for change in file_entry["changes"]:
                got = payload[change["offset"] : change["offset"] + change["length"]]
                if got != bytes.fromhex(change["patch"]):
                    intact = False
            continue
        path = pathlib.Path(store.game_dir) / file_entry["path"]
        if not path.is_file():
            missing.append(file_entry["path"])
            continue
        if file_entry["kind"] == "bytes":
            data = path.read_bytes()
            for change in file_entry["changes"]:
                got = data[change["offset"] : change["offset"] + change["length"]]
                if got != bytes.fromhex(change["patch"]):
                    intact = False
        else:
            if _sha(path.read_bytes()) != file_entry.get("sha256_after"):
                intact = False

    if missing:
        return {"id": patch_id, "status": "files missing", "detail": ", ".join(missing)}
    if intact:
        return {
            "id": patch_id,
            "status": "applied",
            "detail": f"v{entry.get('version', '?')} since {entry.get('applied_at', '?')}",
        }
    return {
        "id": patch_id,
        "status": "drifted",
        "detail": "patched files changed since apply (Steam update or other tool) - revert is unsafe",
    }
