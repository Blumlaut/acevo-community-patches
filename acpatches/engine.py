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

from . import kspkg, patterns, pe as pemod, target as target_mod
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
        "preexisting",
    )

    def __init__(
        self,
        index,
        change,
        path,
        offset,
        state,
        detail="",
        container=None,
        entry_path=None,
        preexisting=False,
    ):
        self.index = index
        self.change = change
        self.path = path
        self.offset = offset
        self.state = state
        self.detail = detail
        self.container = container
        self.entry_path = entry_path
        self.preexisting = preexisting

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


def _path_key(path: str | pathlib.Path) -> str:
    return str(path).replace("\\", "/").casefold()


def _refresh_loose_owner_hashes(
    state: dict,
    store: Store,
    touched_paths: list[str],
    *,
    exclude_id: str | None = None,
) -> None:
    """Keep loose-file records in step when a dependent patch edits their file.

    A loose patch owns a file it created; another patch that changes that file
    (with a declared dependency) changes its expected digest. Update the owner
    record to the current on-disk content after each apply/revert so status and
    revert continue to recognise the chain.
    """
    keys = {_path_key(path) for path in touched_paths}
    if not keys:
        return
    for patch_id, entry in state.get("patches", {}).items():
        if patch_id == exclude_id:
            continue
        for file_entry in entry.get("files", []):
            if file_entry.get("kind") != "loose":
                continue
            if _path_key(file_entry.get("path", "")) not in keys:
                continue
            target = pathlib.Path(store.game_dir) / file_entry.get("path", "")
            if target.is_file():
                file_entry["sha256_after"] = _sha(target.read_bytes())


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
        patched_hits = [h for h in self.hits if h.state == PATCHED]
        if patched_hits and all(
            h.change.kind == "loose" and getattr(h, "preexisting", False)
            for h in patched_hits
        ):
            return "not applied"
        return f"partial ({patched}/{len(self.hits)} applied)"


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------


def _read(path: pathlib.Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise PatchError(f"cannot read {path}: {exc}") from None


def _pad_payload(change: Change, replacement: bytes, size: int) -> bytes:
    if change.pad == "protobuf":
        return kspkg.pad_protobuf(replacement, size)
    if change.pad == "whitespace":
        return kspkg.pad_whitespace(replacement, size)
    return replacement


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


def _load_target(
    path: pathlib.Path,
    cache: dict | None,
    overlay: dict[pathlib.Path, bytes] | None = None,
):
    """Read a target file once per scan, with its PE image if it is one."""
    if overlay is not None and path in overlay:
        return overlay[path], None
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


def _select_variant_recipe(recipe: Recipe, install: Install, plan: Plan) -> Recipe:
    """Resolve a multi-build recipe to the variant for this install."""
    if not recipe.variants:
        return recipe
    selected, reason = recipe.resolve_for(install.identifiers())
    if reason is None:
        plan.recipe = selected
        return selected
    if reason == "no variant matches this game version":
        if not any(e.startswith("made for game version") for e in plan.errors):
            plan.errors.append(
                "made for game version "
                f"{', '.join(recipe.game.compatibility)}; this is {install.label()} "
                "(no variant for this build)"
            )
    else:
        plan.errors.append(f"ambiguous recipe: {reason}")
    return recipe


def plan_recipe(
    recipe: Recipe,
    install: Install,
    state_entry: dict | None = None,
    cache: dict | None = None,
    overlay: dict[pathlib.Path, bytes] | None = None,
) -> Plan:
    plan = Plan(recipe, install)

    if recipe.deprecated and state_entry is None:
        plan.errors.append(
            "deprecated: this patch can no longer be applied; revert it if it is installed"
        )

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

    recipe = _select_variant_recipe(recipe, install, plan)

    if state_entry:
        _hits_from_state(plan, state_entry, cache)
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
                    wanted = _pad_payload(change, replacement, len(payload))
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
        if change.kind == "loose":
            try:
                replacement = (recipe.directory / (change.replace or "")).resolve().read_bytes()
            except OSError as exc:
                plan.errors.append(f"{relative}: cannot read replacement ({exc})")
                continue
            current = overlay[path] if overlay is not None and path in overlay else None
            if current is not None:
                if _sha(current) == _sha(replacement):
                    plan.hits.append(Hit(index, change, path, None, PATCHED))
                else:
                    plan.errors.append(
                        f"{relative}: a loose file is already provided by another patch"
                    )
                    plan.hits.append(
                        Hit(
                            index,
                            change,
                            path,
                            None,
                            NOT_FOUND,
                            "a loose file is already provided by another patch",
                        )
                    )
            elif path.exists():
                preexisting = False
                if not path.is_file():
                    state, detail = NOT_FOUND, "target path is not a file"
                    plan.errors.append(f"{relative}: {detail}")
                elif _sha(path.read_bytes()) == _sha(replacement):
                    state, detail = PATCHED, ""
                    preexisting = True
                else:
                    state, detail = NOT_FOUND, "a file already exists there with different content"
                    plan.errors.append(f"{relative}: {detail}")
                plan.hits.append(
                    Hit(
                        index,
                        change,
                        path,
                        None,
                        state,
                        detail,
                        preexisting=preexisting,
                    )
                )
            else:
                plan.hits.append(Hit(index, change, path, None, CLEAN))
            continue
        if not path.is_file() and not (overlay is not None and path in overlay):
            plan.errors.append(f"{relative}: file not found in the game folder")
            continue

        if change.kind == "bytes":
            data, image = _load_target(path, cache, overlay)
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
        current = (
            overlay[path] if overlay is not None and path in overlay else _read(path)
        )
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


def _state_matches(change: Change, file_entry: dict, relative: str) -> bool:
    """Whether a recorded file entry is the one a recipe change edited."""
    if change.container:
        expected_kind = "payload" if change.kind == "payload" else "kspkg"
        if file_entry.get("kind") != expected_kind:
            return False
        return file_entry.get("entry", "").replace("/", "\\").casefold() == (
            change.file.replace("/", "\\").casefold()
        )
    recorded_path = pathlib.Path(file_entry.get("path", "")).as_posix().lower()
    relative_path = pathlib.PurePath(relative).as_posix().lower()
    if change.kind == "loose":
        return recorded_path == relative_path
    return recorded_path.endswith(relative_path)


def _next_recorded_change(
    file_entry: dict,
    used_changes: set[tuple[int, int]],
    position: int,
) -> tuple[int, dict] | None:
    """Pick the next unused recorded change inside a file entry.

    Changes are recorded in recipe order, and parameters can make the stored
    patch bytes differ from the recipe's defaults, so matching follows order
    rather than comparing the patched bytes.
    """
    for change_index, recorded in enumerate(file_entry.get("changes") or []):
        if (position, change_index) not in used_changes:
            return change_index, recorded
    return None


def _hits_from_state(
    plan: Plan, entry: dict, cache: dict | None = None
) -> None:
    """Re-derive hit state from what we recorded when we applied the patch.

    Scanning cannot work after the patch is applied (its anchor bytes are gone),
    so a previously applied patch is always resolved from the state file, and
    verified byte by byte against the file as it is now. Several bytes changes
    can share one recorded container entry, so changes are matched inside the
    entry as well as across entries.
    """
    recorded: list[dict] = list(entry.get("files") or [])
    try:
        used_entries: set[int] = set()
        used_changes: set[tuple[int, int]] = set()
        for index, change in enumerate(plan.recipe.changes):
            if change.container:
                relative = change.container
            elif change.kind == "bytes":
                relative = change.file
            else:
                relative = change.target or change.file
            path = plan.install.path_of(relative)
            matched = None
            for position, file_entry in enumerate(recorded):
                if not _state_matches(change, file_entry, relative):
                    continue
                if change.kind == "bytes":
                    found = _next_recorded_change(
                        file_entry, used_changes, position
                    )
                    if found is not None:
                        matched = (position, file_entry, found[0], found[1])
                        break
                elif position not in used_entries:
                    matched = (position, file_entry, None, None)
                    break
            if matched is None:
                plan.hits.append(
                    Hit(index, change, path, None, NOT_FOUND, "no recorded state for this change")
                )
                plan.errors.append(f"{relative}: no recorded state; apply state is incomplete")
                continue
            match_position, file_entry, change_index, change_entry = matched
            if change.kind == "bytes":
                used_changes.add((match_position, change_index))
            else:
                used_entries.add(match_position)
            if not path.is_file():
                plan.hits.append(Hit(index, change, path, None, NOT_FOUND, "file is missing"))
                plan.errors.append(f"{relative}: file is missing")
                continue
            if change.container:
                try:
                    data, _ = _read_container(
                        plan.install.directory, change.container, change.file, cache
                    )
                except (OSError, kspkg.KsPkgError) as exc:
                    plan.hits.append(
                        Hit(index, change, path, None, NOT_FOUND, f"cannot read ({exc})")
                    )
                    plan.errors.append(f"{relative}: cannot read ({exc})")
                    continue
            else:
                try:
                    data, _ = _load_target(path, cache)
                except PatchError as exc:
                    plan.hits.append(
                        Hit(index, change, path, None, NOT_FOUND, str(exc))
                    )
                    plan.errors.append(f"{relative}: {exc}")
                    continue
            if change.kind == "bytes":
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
                    plan.hits.append(
                        Hit(
                            index,
                            change,
                            path,
                            None,
                            PATCHED,
                            preexisting=bool(
                                change.kind == "loose"
                                and file_entry.get("preexisting")
                            ),
                        )
                    )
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
    applied_ids = set(known)
    recipe_by_id = {r.id: r for r in recipes}
    selected_ids = set(recipe_by_id)

    # Order selected recipes so dependencies are planned and applied first.
    ordered: list[Recipe] = []
    pending = list(recipes)
    done: set[str] = set()
    while pending:
        picked = None
        for recipe in pending:
            if all(req not in selected_ids or req in done for req in recipe.requires):
                picked = recipe
                break
        if picked is None:
            ordered.extend(pending)  # cycle; errors are reported below
            break
        ordered.append(picked)
        done.add(picked.id)
        pending.remove(picked)

    def depends_on(recipe_id: str, target_id: str, seen: set[str] | None = None) -> bool:
        if recipe_id == target_id:
            return True
        seen = set() if seen is None else seen
        if recipe_id in seen:
            return False
        seen.add(recipe_id)
        recipe = recipe_by_id.get(recipe_id)
        if recipe is None:
            return False
        return any(
            req in recipe_by_id and depends_on(req, target_id, seen)
            for req in recipe.requires
        )

    overlay: dict[pathlib.Path, bytes] = {}
    plans: list[Plan] = []
    for recipe in ordered:
        state_entry = known.get(recipe.id)
        plan = plan_recipe(
            recipe, install, state_entry, cache, overlay=overlay if state_entry is None else None
        )
        plans.append(plan)
        if plan.ok and state_entry is None:
            for hit in plan.hits:
                if hit.state != CLEAN:
                    continue
                change = hit.change
                path = hit.path
                try:
                    if change.kind == "loose":
                        overlay[path] = (
                            recipe.directory / (change.replace or "")
                        ).resolve().read_bytes()
                    elif change.kind == "file" and path in overlay:
                        overlay[path] = (
                            recipe.directory / (change.replace or "")
                        ).resolve().read_bytes()
                    elif change.kind == "bytes" and path in overlay and hit.offset is not None:
                        data = bytearray(overlay[path])
                        end = hit.offset + len(change.patch)
                        data[hit.offset:end] = change.patch
                        overlay[path] = bytes(data)
                except OSError:
                    pass

    ids = [p.recipe.id for p in plans]
    by_id = {p.recipe.id: p for p in plans}

    for plan in plans:
        for required in plan.recipe.requires:
            if required not in selected_ids and required not in applied_ids:
                plan.errors.append(f"requires patch {required!r} (not selected or applied)")
        for blocked in plan.recipe.conflicts:
            if blocked in selected_ids:
                plan.errors.append(f"conflicts with patch {blocked!r}")

    applied_loose_owners: dict[str, tuple[str, bool]] = {}
    for owner_id, entry in known.items():
        for file_entry in entry.get("files", []):
            if file_entry.get("kind") == "loose":
                try:
                    owner_path = install.path_of(file_entry.get("path", ""))
                except Exception:
                    continue
                applied_loose_owners[_path_key(owner_path)] = (
                    owner_id,
                    bool(file_entry.get("preexisting")),
                )

    loose_targets: dict[str, str] = {}
    for plan in plans:
        for hit in plan.hits:
            if hit.change.kind != "loose":
                continue
            key = _path_key(hit.path)
            owner = loose_targets.get(key)
            if owner is None:
                loose_targets[key] = plan.recipe.id
            elif owner != plan.recipe.id:
                rel = hit.path.relative_to(install.directory)
                for rid in (owner, plan.recipe.id):
                    error = f"both write the loose file {rel}"
                    if error not in by_id[rid].errors:
                        by_id[rid].errors.append(error)
            applied_owner = applied_loose_owners.get(key)
            if (
                applied_owner is not None
                and applied_owner[0] != plan.recipe.id
                and not applied_owner[1]
            ):
                rel = hit.path.relative_to(install.directory)
                by_id[plan.recipe.id].errors.append(
                    f"loose file {rel} is already provided by applied patch "
                    f"{applied_owner[0]!r}"
                )

    # A patch may modify a loose file another selected patch provides, but only
    # when it declares a dependency on that patch so ordering is unambiguous.
    loose_owners: dict[str, tuple[str, pathlib.Path]] = {}
    for plan in plans:
        for hit in plan.hits:
            if hit.change.kind != "loose" or hit.state not in (CLEAN, PATCHED):
                continue
            if (
                hit.state == CLEAN
                or getattr(hit, "preexisting", False)
                or plan.recipe.id in applied_ids
            ):
                loose_owners.setdefault(_path_key(hit.path), (plan.recipe.id, hit.path))
    for plan in plans:
        for hit in plan.hits:
            if hit.change.kind == "loose" or hit.state == PATCHED:
                continue
            key = _path_key(hit.path)
            owner = loose_owners.get(key)
            if not owner or owner[0] == plan.recipe.id or owner[0] in applied_ids:
                continue
            creator = owner[0]
            if not depends_on(plan.recipe.id, creator):
                by_id[plan.recipe.id].errors.append(
                    f"modifies loose file {hit.path.relative_to(install.directory)} "
                    f"from {creator!r}; add a dependency on {creator!r}"
                )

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

    # Whole-file replacements (and two loose creations) need a clear order:
    # either a dependency exists, or the patches conflict.
    touching: dict[str, dict[str, object]] = {}
    for plan in plans:
        for hit in plan.hits:
            if hit.state != CLEAN:
                continue
            touching.setdefault(str(hit.path).casefold(), {})[plan.recipe.id] = hit
    for key, entries in touching.items():
        if len(entries) < 2:
            continue
        ids_here = sorted(entries)
        for i, a_id in enumerate(ids_here):
            for b_id in ids_here[i + 1:]:
                a_hit = entries[a_id]
                b_hit = entries[b_id]
                kinds = {a_hit.change.kind, b_hit.change.kind}
                if "file" not in kinds and "loose" not in kinds:
                    continue
                if depends_on(a_id, b_id) or depends_on(b_id, a_id):
                    continue
                rel = a_hit.path.relative_to(install.directory)
                if "loose" in kinds:
                    # The precise dependency error was added above.
                    continue
                for rid in (a_id, b_id):
                    by_id[rid].errors.append(
                        f"both change {rel} without a dependency between them"
                    )
    return plans

def _container_key(container: str, entry_path: str) -> tuple[str, str]:
    return (
        str(container).replace("/", "\\").casefold(),
        str(entry_path).replace("/", "\\").casefold(),
    )


def _original_snapshots(
    store: Store, state_entry: dict, cache: dict | None = None
) -> tuple[
    dict[pathlib.Path, bytes],
    dict[tuple[str, str], bytes],
    set[pathlib.Path],
    list[str],
]:
    """Reconstruct the pre-patch content of everything an applied patch owns.

    Used before updating an applied patch so the new recipe can be resolved
    against the original bytes without first writing anything to disk.
    """
    files: dict[pathlib.Path, bytes] = {}
    containers: dict[tuple[str, str], bytes] = {}
    file_work: dict[pathlib.Path, bytearray] = {}
    container_work: dict[tuple[str, str], bytearray] = {}
    current_files: dict[pathlib.Path, bytes] = {}
    current_containers: dict[tuple[str, str], bytes] = {}
    missing_files: set[pathlib.Path] = set()
    errors: list[str] = []

    for file_entry in state_entry.get("files", []):
        kind = file_entry.get("kind")
        if kind == "bytes":
            path = pathlib.Path(store.game_dir) / file_entry.get("path", "")
            try:
                current = current_files.get(path)
                if current is None:
                    current = path.read_bytes()
                    current_files[path] = current
                working = file_work.get(path)
                if working is None:
                    working = bytearray(current)
                    file_work[path] = working
                for change in file_entry.get("changes", []):
                    offset = int(change["offset"])
                    length = int(change["length"])
                    patch = bytes.fromhex(change["patch"])
                    orig = bytes.fromhex(change["orig"])
                    if current[offset : offset + length] != patch:
                        errors.append(
                            f"{file_entry.get('path')}@0x{offset:x} was changed by something else"
                        )
                        continue
                    working[offset : offset + length] = orig
            except (OSError, KeyError, ValueError) as exc:
                errors.append(f"{file_entry.get('path')}: cannot read original ({exc})")
            continue

        if kind == "kspkg":
            container = file_entry.get("path", "")
            entry_path = file_entry.get("entry", "")
            key = _container_key(container, entry_path)
            try:
                current = current_containers.get(key)
                if current is None:
                    current, resolved = _read_container(
                        store.game_dir, container, entry_path, cache
                    )
                    entry_path = resolved
                    key = _container_key(container, entry_path)
                    current_containers[key] = current
                working = container_work.get(key)
                if working is None:
                    working = bytearray(current)
                    container_work[key] = working
                for change in file_entry.get("changes", []):
                    offset = int(change["offset"])
                    length = int(change["length"])
                    patch = bytes.fromhex(change["patch"])
                    orig = bytes.fromhex(change["orig"])
                    if current[offset : offset + length] != patch:
                        errors.append(
                            f"{entry_path}@0x{offset:x} was changed by something else"
                        )
                        continue
                    working[offset : offset + length] = orig
            except (OSError, kspkg.KsPkgError, KeyError, ValueError) as exc:
                errors.append(f"{entry_path}: cannot read original ({exc})")
            continue

        if kind == "payload":
            container = file_entry.get("path", "")
            entry_path = file_entry.get("entry", "")
            key = _container_key(container, entry_path)
            try:
                current, resolved = _read_container(
                    store.game_dir, container, entry_path, cache
                )
                entry_path = resolved
                key = _container_key(container, entry_path)
                if _sha(current) != file_entry.get("sha256_after"):
                    errors.append(f"{entry_path} was changed by something else")
                    continue
                containers[key] = store.read_backup(file_entry["backup"])
            except (OSError, kspkg.KsPkgError, KeyError) as exc:
                errors.append(f"{entry_path}: cannot read original ({exc})")
            continue

        if kind == "file":
            path = pathlib.Path(store.game_dir) / file_entry.get("path", "")
            try:
                current = path.read_bytes()
                if _sha(current) != file_entry.get("sha256_after"):
                    errors.append(f"{file_entry.get('path')} was changed by something else")
                    continue
                files[path] = store.read_backup(file_entry["backup"])
            except (OSError, KeyError) as exc:
                errors.append(f"{file_entry.get('path')}: cannot read original ({exc})")
            continue

        if kind == "loose":
            path = pathlib.Path(store.game_dir) / file_entry.get("path", "")
            try:
                current = path.read_bytes()
                if _sha(current) != file_entry.get("sha256_after"):
                    errors.append(f"{file_entry.get('path')} was changed by something else")
                    continue
                missing_files.add(path)
            except OSError as exc:
                errors.append(f"{file_entry.get('path')}: cannot read original ({exc})")
            continue

        errors.append(f"unknown applied-file record kind {kind!r}")

    for path, working in file_work.items():
        files[path] = bytes(working)
    for key, working in container_work.items():
        containers[key] = bytes(working)
    return files, containers, missing_files, errors


def plan_update(
    recipe: Recipe,
    install: Install,
    state_entry: dict,
    store: Store,
    cache: dict | None = None,
) -> Plan:
    """Resolve a newer recipe/option set against the pre-patch content."""
    plan = Plan(recipe, install)

    if recipe.deprecated:
        plan.errors.append(
            "deprecated: this patch can no longer be updated; revert it to remove it"
        )
        return plan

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

    recipe = _select_variant_recipe(recipe, install, plan)

    original_files, original_containers, original_missing, snapshot_errors = (
        _original_snapshots(store, state_entry, cache)
    )
    plan.errors.extend(snapshot_errors)
    if plan.errors:
        return plan

    if cache is None:
        cache = {}
    for index, change in enumerate(recipe.changes):
        if change.container and change.kind in ("bytes", "payload"):
            key = _container_key(change.container, change.file)
            try:
                if key in original_containers:
                    payload = original_containers[key]
                    entry_path = change.file
                else:
                    payload, entry_path = _read_container(
                        install.directory,
                        change.container,
                        change.file,
                        cache,
                    )
                    key = _container_key(change.container, entry_path)
            except (OSError, kspkg.KsPkgError) as exc:
                plan.errors.append(f"{change.container}: {exc}")
                continue
            package = install.path_of(change.container)
            if change.kind == "bytes":
                offset, state, detail = _locate_bytes(change, payload, None)
                if state != CLEAN:
                    plan.errors.append(f"{change.file} inside {change.container}: {detail or state}")
                plan.hits.append(
                    Hit(index, change, package, offset, state, detail, change.container, entry_path)
                )
            else:
                try:
                    replacement = (
                        recipe.directory / (change.replace or "")
                    ).resolve().read_bytes()
                    wanted = _pad_payload(change, replacement, len(payload))
                except (OSError, kspkg.KsPkgError) as exc:
                    plan.errors.append(f"{change.file}: {exc}")
                    continue
                if len(wanted) != len(payload):
                    plan.errors.append(
                        f"{change.file}: replacement must be exactly {len(payload)} bytes"
                    )
                    continue
                if payload == wanted:
                    plan.errors.append(f"{change.file}: replacement is unchanged")
                    state = NOT_FOUND
                elif change.sha256_before and _sha(payload) != change.sha256_before:
                    plan.errors.append(f"{change.file}: original does not match recipe")
                    state = NOT_FOUND
                else:
                    state = CLEAN
                plan.hits.append(
                    Hit(index, change, package, None, state, "", change.container, entry_path)
                )
            continue

        relative = change.file if change.kind == "bytes" else (change.target or change.file)
        try:
            path = install.path_of(relative)
        except Exception as exc:
            plan.errors.append(f"{relative}: {exc}")
            continue
        if change.kind == "loose":
            try:
                (recipe.directory / (change.replace or "")).resolve().read_bytes()
            except OSError as exc:
                plan.errors.append(f"{relative}: cannot read replacement ({exc})")
                continue
            if path in original_missing:
                plan.hits.append(Hit(index, change, path, None, CLEAN))
            elif path.exists():
                plan.errors.append(f"{relative}: a file already exists in the game folder")
                plan.hits.append(Hit(index, change, path, None, NOT_FOUND))
            else:
                plan.hits.append(Hit(index, change, path, None, CLEAN))
            continue
        try:
            data = original_files.get(path)
            if data is None:
                data, _ = _load_target(path, cache)
        except (OSError, PatchError) as exc:
            plan.errors.append(f"{relative}: cannot read ({exc})")
            continue

        if change.kind == "bytes":
            image = None
            if path.suffix.lower() == ".exe":
                try:
                    image = pemod.PE64(str(path), data)
                except pemod.PEError:
                    image = None
            offset, state, detail = _locate_bytes(change, data, image)
            if state != CLEAN:
                plan.errors.append(f"{relative}: {detail or state}")
            plan.hits.append(Hit(index, change, path, offset, state, detail))
            continue

        try:
            replacement = (recipe.directory / (change.replace or "")).resolve().read_bytes()
        except OSError as exc:
            plan.errors.append(f"{relative}: cannot read replacement ({exc})")
            continue
        if _sha(data) == _sha(replacement):
            plan.errors.append(f"{relative}: replacement is unchanged")
            state = NOT_FOUND
        elif change.sha256_before and _sha(data) != change.sha256_before:
            plan.errors.append(f"{relative}: original does not match recipe")
            state = NOT_FOUND
        else:
            state = CLEAN
        plan.hits.append(Hit(index, change, path, None, state))

    return plan


def update_patch(
    store: Store,
    recipe: Recipe,
    install: Install | None = None,
    *,
    dry_run: bool = False,
) -> dict:
    """Update an applied patch to a newer recipe version and/or option values.

    The new recipe is resolved against the reconstructed pre-patch content
    before anything is touched. Execution then restores the original and
    applies the new recipe through the normal apply path, so the original
    backup and reversibility rules remain intact.
    """
    if recipe.deprecated:
        return {
            "id": recipe.id,
            "status": "refused",
            "detail": "deprecated: revert it to remove it instead of updating",
        }
    state, dropped = reconcile_state(store)
    entry = state["patches"].get(recipe.id)
    if not entry:
        if recipe.id in dropped:
            return {
                "id": recipe.id,
                "status": "skipped",
                "detail": "old record cleared (the game files changed since it was applied)",
            }
        return {"id": recipe.id, "status": "skipped", "detail": "not applied by this tool"}
    if install is None:
        directory = pathlib.Path(store.game_dir)
        if (directory / target_mod.SERVER_EXE_NAME).is_file():
            install = Install(directory, target=target_mod.SERVER)
        else:
            install = Install(directory)
    if (
        entry.get("version") == recipe.version
        and dict(entry.get("parameters") or {}) == dict(recipe.values)
    ):
        return {"id": recipe.id, "status": "skipped", "detail": "already up to date"}

    plan = plan_update(recipe, install, entry, store)
    if not plan.ok:
        return {"id": recipe.id, "status": "refused", "detail": "; ".join(plan.errors)}
    if dry_run:
        return {"id": recipe.id, "status": "would update", "detail": f"v{recipe.version}"}

    _require_mutation_allowed()
    reverted = revert_patch(store, recipe.id)
    if reverted.get("status") != "reverted":
        return {
            "id": recipe.id,
            "status": "failed",
            "detail": f"could not restore original for update: {reverted.get('detail', '')}",
        }
    plans = plan_set([recipe], install, store.load())
    results = apply_plans(plans, store)
    result = next((r for r in results if r.get("id") == recipe.id), None)
    if result and result.get("status") == "applied":
        return {"id": recipe.id, "status": "updated", "detail": f"v{recipe.version}"}
    detail = result.get("detail") if result else "new recipe could not be applied"
    return {
        "id": recipe.id,
        "status": "failed",
        "detail": f"restored original, then apply failed: {detail}",
    }


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _require_mutation_allowed() -> None:
    running = target_mod.running_targets()
    if running:
        names = " and ".join(target_mod.TARGETS[key].label for key in running)
        raise PatchError(f"{names} is running - close it first")
    if not target_mod.is_admin():
        raise PatchError(
            "the game folder is protected; run this elevated (the patcher will not "
            "write to Program Files unelevated)"
        )


def _remove_empty_parents(path: pathlib.Path, root: pathlib.Path) -> None:
    try:
        root_resolved = root.resolve()
        parent = path.parent.resolve()
    except OSError:
        return
    while parent != root_resolved and root_resolved in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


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
                        f"{h.path.name}@0x{h.offset:x}" if h.offset is not None else h.path.name
                        for h in plan.hits
                        if h.state == CLEAN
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
            if hit is None:
                continue
            preexisting_loose = (
                change.kind == "loose"
                and hit.state == PATCHED
                and getattr(hit, "preexisting", False)
            )
            if hit.state != CLEAN and not preexisting_loose:
                continue

            if change.container and change.kind == "payload":
                payload, entry_path = _read_container(
                    store.game_dir, change.container or "", change.file
                )
                replacement = (
                    recipe.directory / (change.replace or "")
                ).resolve().read_bytes()
                patched = _pad_payload(change, replacement, len(payload))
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
                key = _container_key(change.container or "", entry_path)
                existing_position = next(
                    (
                        position
                        for position, existing in enumerate(entry_files)
                        if existing.get("kind") == "kspkg"
                        and _container_key(
                            existing.get("path", ""), existing.get("entry", "")
                        )
                        == key
                    ),
                    None,
                )
                if existing_position is None:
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
                else:
                    entry = entry_files[existing_position]
                    patched = bytearray(payloads[existing_position])
                    patched[offset : offset + len(change.patch)] = change.patch
                    patched = bytes(patched)
                    entry["changes"].append(
                        {
                            "offset": offset,
                            "length": len(change.patch),
                            "orig": original.hex(),
                            "patch": change.patch.hex(),
                        }
                    )
                    entry["entry_sha256_after"] = _sha(patched)
                    payloads[existing_position] = patched
                continue

            relative = str(hit.path.relative_to(store.game_dir))
            if change.kind == "loose":
                source = (recipe.directory / (change.replace or "")).resolve()
                replacement = source.read_bytes()
                if preexisting_loose:
                    entry_files.append(
                        {
                            "kind": "loose",
                            "path": relative,
                            "sha256_after": _sha(replacement),
                            "preexisting": True,
                        }
                    )
                    continue
                if hit.path.exists():
                    raise PatchError(f"{relative}: already exists in the game folder")
                entry_files.append(
                    {
                        "kind": "loose",
                        "path": relative,
                        "sha256_after": _sha(replacement),
                    }
                )
                payloads[len(entry_files) - 1] = replacement
                continue

            data = hit.path.read_bytes()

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
                elif entry["kind"] == "loose":
                    if entry.get("preexisting"):
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with open(path, "xb") as handle:
                        handle.write(payloads[position])
                        handle.flush()
                        os_fsync(handle)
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

        touched_paths = [
            entry["path"]
            for entry in entry_files
            if entry["kind"] in ("bytes", "file")
            or (entry["kind"] == "loose" and not entry.get("preexisting"))
        ]
        _refresh_loose_owner_hashes(
            state, store, touched_paths, exclude_id=recipe.id
        )
        state["patches"][recipe.id]["status"] = "applied"
        store.save(state)
        results.append({"id": recipe.id, "status": "applied", "detail": ""})

    return results


def os_fsync(f) -> None:
    import os

    os.fsync(f.fileno())


def install_build(store: Store) -> dict:
    for name in (target_mod.EXE_NAME, target_mod.SERVER_EXE_NAME):
        exe = pathlib.Path(store.game_dir) / name
        if exe.is_file():
            return {
                "exe": name,
                "size": exe.stat().st_size,
                "sha256": target_mod.exe_sha256(exe),
            }
    return {}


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
            elif file_entry["kind"] == "loose":
                if file_entry.get("preexisting"):
                    continue
                if path.is_file() and _sha(path.read_bytes()) == file_entry.get(
                    "sha256_after"
                ):
                    path.unlink()
                    _remove_empty_parents(path, pathlib.Path(store.game_dir))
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
    loose_deletes: list[pathlib.Path] = []

    owned_loose = {
        _path_key(file_entry.get("path", ""))
        for file_entry in entry.get("files", [])
        if file_entry.get("kind") == "loose" and not file_entry.get("preexisting")
    }
    if owned_loose and not force:
        dependents = sorted(
            other_id
            for other_id, other in state.get("patches", {}).items()
            if other_id != patch_id
            and any(
                _path_key(other_file.get("path", "")) in owned_loose
                for other_file in other.get("files", [])
            )
        )
        if dependents:
            return {
                "id": patch_id,
                "status": "refused",
                "detail": (
                    "other applied patches still use this loose file: "
                    + ", ".join(dependents)
                    + " - revert them first"
                ),
            }

    for file_entry in entry.get("files", []):
        path = pathlib.Path(store.game_dir) / file_entry["path"]
        if file_entry["kind"] == "loose":
            if path.is_file():
                if (
                    _sha(path.read_bytes()) != file_entry.get("sha256_after")
                    and not force
                ):
                    drift.append(f"{file_entry['path']} was changed by something else")
                    continue
                if not file_entry.get("preexisting"):
                    loose_deletes.append(path)
            elif path.exists():
                drift.append(f"{file_entry['path']} is not a file")
            continue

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
    for path in loose_deletes:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        _remove_empty_parents(path, pathlib.Path(store.game_dir))

    touched_paths = [
        file_entry["path"]
        for file_entry in entry.get("files", [])
        if file_entry.get("kind") in ("bytes", "file")
    ]
    _refresh_loose_owner_hashes(
        state, store, touched_paths, exclude_id=patch_id
    )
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


def _status_from_entry(
    store: Store, patch_id: str, entry: dict, cache: dict | None = None
) -> dict:
    intact = True
    missing = []
    for file_entry in entry.get("files", []):
        if file_entry["kind"] == "payload":
            try:
                payload, _ = _read_container(
                    store.game_dir, file_entry["path"], file_entry["entry"], cache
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
                    store.game_dir, file_entry["path"], file_entry["entry"], cache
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
        try:
            data, _ = _load_target(path, cache)
        except (OSError, PatchError):
            missing.append(file_entry["path"])
            continue
        if file_entry["kind"] == "bytes":
            for change in file_entry["changes"]:
                got = data[change["offset"] : change["offset"] + change["length"]]
                if got != bytes.fromhex(change["patch"]):
                    intact = False
        else:
            if _sha(data) != file_entry.get("sha256_after"):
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


def reconcile_state(
    store: Store, state: dict | None = None, cache: dict | None = None
) -> tuple[dict, dict[str, str]]:
    """Drop recorded patches whose applied bytes are no longer in the game files.

    A Steam update, a manual replace or another tool can remove a patch behind
    our back. Keeping the record would leave the patch stuck: its bytes are
    gone, so reverting would write stale pre-patch bytes over new game files,
    and planning refuses because the recorded state no longer matches disk.

    When the patched bytes are gone there is nothing to revert, so the record
    and its backups are stale bookkeeping and get dropped; the patch is then
    planned fresh against the files on disk (ready to apply, already patched by
    something else, or for another game version until its recipe is updated).
    Game files are never written here.

    Returns the state and a mapping of dropped patch id -> previous status.
    """
    if state is None:
        state = store.load()
    patches = state.get("patches", {})
    if not patches or not pathlib.Path(store.game_dir).is_dir():
        return state, {}
    dropped: dict[str, str] = {}
    for patch_id in sorted(patches):
        entry = patches[patch_id]
        status = _status_from_entry(store, patch_id, entry, cache)
        if status["status"] == "applied":
            continue
        if status["status"] == "files missing" and not _entry_deleted(store, entry):
            # The files are still there but unreadable (locked, corrupt).
            # Keep the record: it may be transient, and revert already
            # refuses safely rather than writing anything.
            continue
        dropped[patch_id] = status["status"]
        patches.pop(patch_id)
        store.drop_backups(patch_id)
    if dropped:
        store.save(state)
    return state, dropped


def _entry_deleted(store: Store, entry: dict) -> bool:
    """Whether any recorded target file is gone from the game folder."""
    for file_entry in entry.get("files", []):
        path = pathlib.Path(file_entry.get("path", ""))
        if not path.is_absolute():
            path = pathlib.Path(store.game_dir) / path
        if not path.is_file():
            return True
    return False
