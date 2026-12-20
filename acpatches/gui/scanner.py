"""Scanning: recipes on disk + install state + resolution, in one pass.

Deliberately free of Qt so it can be tested and reused (a future CLI summary, a
TUI, CI) without a display or a Qt dependency.

Recipes target either the game or the dedicated server by their `game.exe`.
Both installs are scanned independently; a recipe whose target is not installed
stays in the list as an unavailable (greyed out) row.
"""

from __future__ import annotations

import datetime
import pathlib
from dataclasses import dataclass, field

from .. import engine
from .. import recipe as recipes_mod
from .. import target as target_mod
from ..recipe import Recipe, RecipeError
from ..store import Store
from ..target import Install, TargetError, is_admin, is_running

# status kinds, strongest first
KIND_APPLIED = "applied"
KIND_UPDATE = "update"
KIND_APPLICABLE = "applicable"
KIND_EXTERNAL = "external"
KIND_PARTIAL = "partial"
KIND_DEPRECATED = "deprecated"
KIND_BLOCKED = "blocked"
KIND_INCOMPATIBLE = "incompatible"
KIND_UNRESOLVED = "unresolved"
KIND_UNAVAILABLE = "unavailable"
KIND_INVALID = "invalid"

LABELS = {
    KIND_APPLIED: "Applied",
    KIND_UPDATE: "Update available",
    KIND_APPLICABLE: "Ready to apply",
    KIND_EXTERNAL: "Patched outside this tool",
    KIND_PARTIAL: "Partly patched outside this tool",
    KIND_DEPRECATED: "Deprecated",
    KIND_BLOCKED: "Needs another patch",
    KIND_INCOMPATIBLE: "Different game version",
    KIND_UNRESOLVED: "Does not fit this game",
    KIND_UNAVAILABLE: "Unavailable",
    KIND_INVALID: "Invalid recipe",
}

UNAVAILABLE_DETAIL = {
    target_mod.GAME: "select or install the game",
    target_mod.SERVER: "Dedicated server not installed",
}


@dataclass
class PatchRow:
    recipe: Recipe | None
    kind: str
    detail: str = ""
    plan: object | None = None
    changes: list[dict] = field(default_factory=list)
    values: dict = field(default_factory=dict)
    applied_version: str = ""
    applied: bool = False
    target: str = ""

    def __post_init__(self) -> None:
        plan_recipe = getattr(self.plan, "recipe", None)
        if plan_recipe is not None and plan_recipe is not self.recipe:
            self.recipe = plan_recipe
        if not self.target:
            self.target = self.recipe.target if self.recipe is not None else target_mod.GAME

    @property
    def id(self) -> str:
        return self.recipe.id if self.recipe else "?"

    @property
    def name(self) -> str:
        return self.recipe.name if self.recipe else "?"

    @property
    def version(self) -> str:
        return self.recipe.version if self.recipe else "-"

    @property
    def target_label(self) -> str:
        return target_mod.target_spec(self.target).label

    @property
    def target_short(self) -> str:
        return "Dedicated server" if self.target == target_mod.SERVER else "Game"

    @property
    def selectable(self) -> bool:
        return self.kind != KIND_UNAVAILABLE

    @property
    def authors(self) -> str:
        if not self.recipe or not self.recipe.authors:
            return "-"
        return ", ".join(self.recipe.authors)

    @property
    def targets(self) -> str:
        if not self.recipe:
            return "-"
        seen: list[str] = []
        for change in self.recipe.all_changes:
            target = change.container or change.target or change.file
            target = target.replace("\\", "/")
            if target not in seen:
                seen.append(target)
        return ", ".join(seen)

    @property
    def label(self) -> str:
        return LABELS.get(self.kind, self.kind)

    @property
    def actionable(self) -> bool:
        return self.kind == KIND_APPLICABLE

    @property
    def revertible(self) -> bool:
        if self.kind == KIND_DEPRECATED:
            return self.applied
        return self.kind in (KIND_APPLIED, KIND_UPDATE)

    @property
    def outdated(self) -> bool:
        return bool(
            self.revertible
            and self.recipe is not None
            and not self.recipe.deprecated
            and self.applied_version
            and self.applied_version != self.recipe.version
        )


@dataclass
class ScanResult:
    patch_dir: pathlib.Path
    patch_dirs: list[pathlib.Path] = field(default_factory=list)
    rows: list[PatchRow] = field(default_factory=list)
    game_dir: str | None = None
    build: str = ""
    server_dir: str | None = None
    server_build: str = ""
    elevated: bool = False
    game_running: bool = False
    server_running: bool = False
    dropped: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    scanned_at: str = ""

    @property
    def any_running(self) -> bool:
        return self.game_running or self.server_running

    def running_labels(self) -> list[str]:
        names = []
        if self.game_running:
            names.append(target_mod.TARGETS[target_mod.GAME].label)
        if self.server_running:
            names.append(target_mod.TARGETS[target_mod.SERVER].label)
        return names

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for row in self.rows:
            out[row.kind] = out.get(row.kind, 0) + 1
        return out


def _change_summary(change) -> str:
    """One plain sentence per change, for the details panel."""
    if change.kind == "bytes":
        if change.container:
            return "edited inside this file"
        name = pathlib.Path(change.file or "").name.casefold()
        if name == target_mod.SERVER_EXE_NAME.casefold():
            return "small change to the server code"
        if (change.file or "").lower().endswith(".exe"):
            return "small change to the game code"
        return "small change to this file"
    if change.kind == "payload":
        return "replaced with a smaller stand-in"
    if change.kind == "loose":
        return "adds a loose file for the game to load"
    return "replaced"


def describe_plan(plan, recipe: Recipe) -> list[dict]:
    """What a patch would do, in the order the recipe declares it."""
    rows: list[dict] = []
    hits = {hit.index: hit for hit in getattr(plan, "hits", [])}
    plan_changes = getattr(getattr(plan, "recipe", None), "changes", None)
    changes = plan_changes if plan_changes else recipe.all_changes
    for index, change in enumerate(changes):
        hit = hits.get(index)
        entry: dict = {
            "index": index,
            "kind": change.kind,
            "summary": _change_summary(change),
            "target": change.container or change.target or change.file,
            "file": change.file if change.container else None,
            "expect": change.expect.hex(" "),
            "patch": change.patch.hex(" "),
            "anchors": list(change.anchors),
            "offset": getattr(hit, "offset", None),
            "state": getattr(hit, "state", "unknown"),
            "detail": getattr(hit, "detail", ""),
        }
        if change.kind in ("file", "loose"):
            entry["replace"] = change.replace
        rows.append(entry)
    return rows


def _row_values(recipe: Recipe, entry: dict | None = None) -> dict:
    """Values shown in the editor: applied values when known, else defaults."""
    values = dict(recipe.values)
    if entry:
        params = recipe.parameter_map()
        for pid, value in (entry.get("parameters") or {}).items():
            parameter = params.get(pid)
            if parameter is None:
                continue
            try:
                values[pid] = parameter.coerce(value)
            except recipes_mod.RecipeError:
                pass
    return values


def _patch_dirs(value) -> list[pathlib.Path]:
    if isinstance(value, (list, tuple)):
        return [pathlib.Path(item) for item in value]
    return [pathlib.Path(value)]


def _seed_cache(cache: dict, install: Install | None) -> None:
    if install is None:
        return
    try:
        image = install.pe()
        cache[install.path_of(install.exe_name)] = (image.data, image)
    except Exception:
        pass


def scan(
    patch_dir: str | pathlib.Path | list[pathlib.Path],
    install: Install | None = None,
    store: Store | None = None,
    *,
    server_install: Install | None = None,
    server_store: Store | None = None,
) -> ScanResult:
    dirs = _patch_dirs(patch_dir)
    primary = dirs[0] if dirs else pathlib.Path("patches")
    result = ScanResult(
        patch_dir=primary,
        patch_dirs=dirs,
        elevated=is_admin(),
        game_running=is_running(target_mod.EXE_NAME),
        server_running=is_running(target_mod.SERVER_EXE_NAME),
        scanned_at=datetime.datetime.now().strftime("%H:%M:%S"),
    )

    try:
        if not dirs:
            raise RecipeError("no patch directory configured")
        recipes = recipes_mod.discover_many(dirs)
    except RecipeError as exc:
        result.errors.append(str(exc))
        return result

    installs: dict[str, Install | None] = {
        target_mod.GAME: install,
        target_mod.SERVER: server_install,
    }
    stores: dict[str, Store | None] = {
        target_mod.GAME: store,
        target_mod.SERVER: server_store,
    }
    if install is None and server_install is None:
        for recipe in recipes:
            target = recipe.target
            result.rows.append(
                PatchRow(
                    recipe,
                    KIND_UNAVAILABLE,
                    UNAVAILABLE_DETAIL[target],
                    values=dict(recipe.values),
                    target=target,
                )
            )
        return result

    if install is not None:
        result.game_dir = str(install.directory)
        result.build = install.label()
    if server_install is not None:
        result.server_dir = str(server_install.directory)
        result.server_build = server_install.label()

    cache: dict = {}
    states: dict[str, dict] = {}
    for key, target_install in installs.items():
        if target_install is None:
            states[key] = {"patches": {}}
            continue
        target_store = stores.get(key)
        if target_store is None:
            target_store = Store(target_install.directory)
            stores[key] = target_store
        try:
            state = target_store.load()
        except RuntimeError as exc:
            result.errors.append(str(exc))
            state = {"patches": {}}
        _seed_cache(cache, target_install)
        # A game/server update or another tool can remove a patch from the
        # files. Those records are stale: drop them and plan the patch fresh
        # instead of leaving it stuck as unrevertable.
        state, dropped = engine.reconcile_state(target_store, state, cache)
        result.dropped.update(dropped)
        states[key] = state

    for recipe in recipes:
        target_key = recipe.target
        target_install = installs.get(target_key)
        if target_install is None:
            result.rows.append(
                PatchRow(
                    recipe,
                    KIND_UNAVAILABLE,
                    UNAVAILABLE_DETAIL.get(target_key, "not installed"),
                    values=dict(recipe.values),
                    target=target_key,
                )
            )
            continue
        target_store = stores[target_key]
        state = states[target_key]
        entry = state.get("patches", {}).get(recipe.id)
        if recipe.deprecated:
            if entry:
                plan = engine.plan_recipe(recipe, target_install, entry, cache)
                detail = "Tick it and click Revert checked to remove it."
                result.rows.append(
                    PatchRow(
                        recipe,
                        KIND_DEPRECATED,
                        detail,
                        plan,
                        describe_plan(plan, recipe),
                        values=_row_values(recipe, entry),
                        applied_version=str(entry.get("version") or ""),
                        applied=True,
                        target=target_key,
                    )
                )
                continue
            plan = engine.plan_recipe(recipe, target_install, None, cache)
            result.rows.append(
                PatchRow(
                    recipe,
                    KIND_DEPRECATED,
                    "This patch can no longer be applied.",
                    plan,
                    describe_plan(plan, recipe),
                    values=dict(recipe.values),
                    target=target_key,
                )
            )
            continue
        if entry:
            status = engine._status_from_entry(target_store, recipe.id, entry, cache)
            kind = KIND_APPLIED if status["status"] == "applied" else KIND_UNRESOLVED
            applied_version = str(entry.get("version") or "")
            if kind == KIND_APPLIED and applied_version and applied_version != recipe.version:
                kind = KIND_UPDATE
                plan = engine.plan_update(recipe, target_install, entry, target_store, cache)
            else:
                plan = engine.plan_recipe(recipe, target_install, entry, cache)
            detail = status.get("detail", "")
            if kind == KIND_UPDATE:
                detail = (
                    (detail + ", ") if detail else ""
                ) + f"newer version v{recipe.version} available"
            result.rows.append(
                PatchRow(
                    recipe,
                    kind,
                    detail,
                    plan,
                    describe_plan(plan, recipe),
                    values=_row_values(recipe, entry),
                    applied_version=applied_version,
                    applied=kind in (KIND_APPLIED, KIND_UPDATE),
                    target=target_key,
                )
            )
            continue

        try:
            plan = engine.plan_recipe(recipe, target_install, None, cache)
        except Exception as exc:  # a bad recipe must not take the list down
            result.rows.append(
                PatchRow(
                    recipe,
                    KIND_INVALID,
                    str(exc),
                    values=dict(recipe.values),
                    target=target_key,
                )
            )
            continue

        if plan.errors:
            requires = [e for e in plan.errors if e.startswith("requires patch")]
            wrong_version = [e for e in plan.errors if e.startswith("made for game version")]
            if wrong_version:
                kind = KIND_INCOMPATIBLE
                detail = f"made for {_version_names(recipe)}, this is {target_install.label()}"
            elif requires:
                ids = [e.split("'")[1] for e in requires if "'" in e]
                kind = KIND_BLOCKED
                detail = "needs " + ", ".join(ids) + " first" if ids else "; ".join(requires)
            else:
                kind = KIND_UNRESOLVED
                detail = "; ".join(_plain_error(error) for error in plan.errors)
        else:
            states_seen = {hit.state for hit in plan.hits}
            patched_hits = [h for h in plan.hits if h.state == engine.PATCHED]
            if states_seen == {engine.PATCHED}:
                kind, detail = KIND_EXTERNAL, "already patched by another tool"
            elif patched_hits and all(
                h.change.kind == "loose" and getattr(h, "preexisting", False)
                for h in patched_hits
            ):
                kind, detail = KIND_APPLICABLE, "loose file already present"
            elif engine.PATCHED in states_seen:
                kind, detail = KIND_PARTIAL, "some sites are already patched"
            else:
                kind, detail = KIND_APPLICABLE, "; ".join(plan.warnings)
        if recipe.id in result.dropped:
            note = "old record cleared"
            detail = f"{note}: {detail}" if detail else note
        result.rows.append(
            PatchRow(
                recipe,
                kind,
                detail,
                plan,
                describe_plan(plan, recipe),
                values=dict(recipe.values),
                target=target_key,
            )
        )

    result.rows.sort(key=lambda row: (row.kind != KIND_APPLICABLE, row.name.casefold()))
    return result


def _version_names(recipe: Recipe) -> str:
    """Readable game versions a recipe was made for."""
    from ..cli import pretty_identifier

    items = list(recipe.game.compatibility)
    versions = [item[len("version:"):] for item in items if item.startswith("version:")]
    return ", ".join(versions or [pretty_identifier(item) for item in items])


def _plain_error(error: str) -> str:
    """Swap engine jargon for wording that makes sense in the patch list."""
    if "no match for the anchor pattern" in error:
        target = error.split(":", 1)[0]
        return f"{target}: does not fit this version of the game"
    return error


def resolve_install(game_dir: str | None, target: str = target_mod.GAME) -> Install | None:
    from ..pe import PEError

    try:
        if game_dir:
            return Install(game_dir, target=target)
        return Install.__new__(Install).resolve(None, target=target)
    except (TargetError, PEError):
        return None


def resolve_installs(
    game_dir: str | None = None,
    server_dir: str | None = None,
) -> dict[str, Install | None]:
    return {
        target_mod.GAME: resolve_install(game_dir, target_mod.GAME),
        target_mod.SERVER: resolve_install(server_dir, target_mod.SERVER),
    }
