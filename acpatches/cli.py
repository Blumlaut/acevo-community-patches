"""Command line front end.

Deliberately boring: every command is usable both by a person and by a script
(`--json`), and nothing here writes unless the command says so.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from . import engine, kspkg, recipe as recipes_mod, target as target_mod, verify as verify_mod
from .recipe import Recipe, RecipeError
from .store import Store
from .target import Install, TargetError, is_admin

DEFAULT_PATCH_DIR = "patches"


# ---------------------------------------------------------------------------
# selection
# ---------------------------------------------------------------------------


def _looks_like_path(token: str) -> bool:
    return token.endswith(".json") or "/" in token or "\\" in token


def load_selection(tokens: list[str], patch_dir: pathlib.Path) -> list[Recipe]:
    if not tokens:
        raise RecipeError("no patches selected")
    library = None
    selected: list[Recipe] = []
    for token in tokens:
        if _looks_like_path(token):
            selected.append(recipes_mod.load_recipe(token))
            continue
        if library is None:
            if not patch_dir.is_dir():
                raise RecipeError(f"patch directory not found: {patch_dir}")
            library = {r.id: r for r in recipes_mod.discover(patch_dir)}
        if token not in library:
            known = ", ".join(sorted(library)) or "none"
            raise RecipeError(f"unknown patch {token!r} (available: {known})")
        selected.append(library[token])

    seen: set[str] = set()
    for recipe in selected:
        if recipe.id in seen:
            raise RecipeError(f"patch {recipe.id!r} selected twice")
        seen.add(recipe.id)
    return selected


def load_all(patch_dir: pathlib.Path) -> list[Recipe]:
    if not patch_dir.is_dir():
        raise RecipeError(f"patch directory not found: {patch_dir}")
    return recipes_mod.discover(patch_dir)


def apply_overrides(selection: list[Recipe], specs: list[str]) -> list[Recipe]:
    """Apply `patch.parameter=value` command-line overrides."""
    if not specs:
        return selection
    by_id = {recipe.id: recipe for recipe in selection}
    grouped: dict[str, dict[str, float]] = {}
    for spec in specs:
        if "=" not in spec:
            raise RecipeError(f"--set {spec!r}: expected patch.parameter=value")
        left, raw_value = spec.split("=", 1)
        if "." not in left:
            raise RecipeError(f"--set {spec!r}: expected patch.parameter=value")
        patch_id, param_id = left.rsplit(".", 1)
        if patch_id not in by_id:
            raise RecipeError(f"--set {spec!r}: patch {patch_id!r} is not selected")
        try:
            value = float(raw_value)
        except ValueError:
            raise RecipeError(f"--set {spec!r}: value must be a number") from None
        grouped.setdefault(patch_id, {})[param_id] = value
    return [
        by_id[recipe.id].with_values(grouped[recipe.id])
        if recipe.id in grouped
        else recipe
        for recipe in selection
    ]


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------


def _table(rows: list[list[str]], headers: list[str]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def _emit(args, payload) -> None:
    if args.json:
        print(json.dumps(payload, indent=2))
        return
    print(payload)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def _group_by_target(recipes: list[Recipe]) -> dict[str, list[Recipe]]:
    grouped: dict[str, list[Recipe]] = {}
    for recipe in recipes:
        grouped.setdefault(recipe.target, []).append(recipe)
    return grouped


def _resolve_targets(
    args, installs: dict[str, Install | None], target_keys
) -> dict[str, Install]:
    """Require an install folder for every target in target_keys."""
    found: dict[str, Install] = {}
    for key in target_keys:
        install = installs.get(key)
        if install is None:
            spec = target_mod.target_spec(key)
            raise TargetError(f"no {spec.noun} folder found; pass {spec.dir_flag}")
        found[key] = install
    return found


def _store_state(install: Install | None, cache: dict | None = None):
    if install is None:
        return None, {"patches": {}}
    store = Store(install.directory)
    state, _ = engine.reconcile_state(store, cache=cache)
    return store, state


def cmd_list(args, installs: dict[str, Install | None]) -> int:
    available = load_all(args.patch_dir)
    cache: dict = {}
    game_store, game_state = _store_state(installs.get(target_mod.GAME), cache=cache)
    server_store, server_state = _store_state(installs.get(target_mod.SERVER), cache=cache)
    stores = {target_mod.GAME: game_store, target_mod.SERVER: server_store}
    states = {target_mod.GAME: game_state, target_mod.SERVER: server_state}
    rows = []
    payload = []
    for recipe in available:
        key = recipe.target
        install = installs.get(key)
        store = stores.get(key)
        state = states.get(key, {"patches": {}})
        entry = state["patches"].get(recipe.id)
        if install is None:
            status = "unavailable"
        elif recipe.deprecated:
            if entry:
                base = engine._status_from_entry(store, recipe.id, entry)["status"]
                status = "deprecated" if base == "applied" else f"deprecated ({base})"
            else:
                status = "deprecated"
        elif entry:
            status = engine._status_from_entry(store, recipe.id, entry)["status"]
        elif args.check:
            # Accurate state for patches we did not apply (e.g. another tool
            # patched the file). Reads each target file once per patch.
            plan = engine.plan_recipe(recipe, install)
            status = plan.describe_state() if plan.ok else "unresolved"
        else:
            status = "not applied"
        targets = ", ".join(sorted({c.file for c in recipe.all_changes}))
        rows.append([recipe.id, key, recipe.version, status, targets])
        payload.append(
            {
                "id": recipe.id,
                "target": key,
                "version": recipe.version,
                "status": status,
                "state": recipe.state,
                "deprecated": recipe.deprecated,
                "targets": targets,
                "name": recipe.name,
                "description": recipe.description,
            }
        )
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(_table(rows, ["id", "target", "version", "status", "targets"]))
    return 0


def cmd_validate(args, installs: dict[str, Install | None]) -> int:
    targets = (
        [recipes_mod.load_recipe(t) for t in args.targets]
        if args.targets
        else load_all(args.patch_dir)
    )
    failures = 0
    for recipe in targets:
        problems = []
        groups = (
            [
                (f"variants[{index}]", variant.changes)
                for index, variant in enumerate(recipe.variants)
            ]
            if recipe.variants
            else [("", recipe.changes)]
        )
        for prefix, changes in groups:
            for index, change in enumerate(changes):
                if change.kind == "bytes" and not change.anchors:
                    where = f"{prefix}.changes[{index}]" if prefix else f"changes[{index}]"
                    problems.append(
                        f"{where}: pinned to an offset; it will break on the next "
                        "game update unless that is intentional"
                    )
        label = "ok" if not problems else "warn"
        suffix = (
            f"{len(recipe.all_changes)} change(s) in {len(recipe.variants)} variants"
            if recipe.variants
            else f"{len(recipe.changes)} change(s)"
        )
        print(f"{label:4}  {recipe.id} v{recipe.version}  ({suffix})")
        for problem in problems:
            print(f"      {problem}")
        if problems:
            failures += 1
    return 0 if failures == 0 else 0 if not args.strict else 1


def cmd_plan(args, installs: dict[str, Install | None]) -> int:
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    grouped = _group_by_target(selection)
    wanted = {args.target} if args.target else set(grouped)
    if args.target and not wanted <= set(grouped):
        spec = target_mod.target_spec(args.target)
        raise RecipeError(f"no {spec.noun} patch selected")
    required = _resolve_targets(args, installs, wanted)
    cache: dict = {}
    rows = []
    exit_code = 0
    for key in sorted(grouped):
        if args.target and key != args.target:
            continue
        install = required[key]
        store = Store(install.directory)
        state, _ = engine.reconcile_state(store, cache=cache)
        plans = engine.plan_set(grouped[key], install, state)
        for plan in plans:
            detail = "; ".join(plan.errors + plan.warnings)
            rows.append(
                [
                    plan.recipe.id,
                    key,
                    plan.describe_state(),
                    "refused" if plan.errors else ("warn" if plan.warnings else "ok"),
                    detail,
                ]
            )
            if plan.errors:
                exit_code = 1
            for hit in plan.hits:
                where = f"0x{hit.offset:x}" if hit.offset is not None else "-"
                rows.append(
                    ["", "", f"  {pathlib.Path(hit.change.file).name} {where}", hit.state, ""]
                )
    _emit(args, _table(rows, ["patch", "target", "resolves", "verdict", "detail"]))
    return exit_code


def cmd_apply(args, installs: dict[str, Install | None]) -> int:
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    grouped = _group_by_target(selection)
    if args.target:
        spec = target_mod.target_spec(args.target)
        if args.target not in grouped:
            raise RecipeError(f"no {spec.noun} patch selected")
        grouped = {args.target: grouped[args.target]}
    required = _resolve_targets(args, installs, grouped)
    results = []
    for key in sorted(grouped):
        install = required[key]
        store = Store(install.directory)
        state, _ = engine.reconcile_state(store)
        plans = engine.plan_set(grouped[key], install, state)
        results.extend(engine.apply_plans(plans, store, dry_run=args.dry_run))
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_update(args, installs: dict[str, Install | None]) -> int:
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    grouped = _group_by_target(selection)
    if args.target:
        spec = target_mod.target_spec(args.target)
        if args.target not in grouped:
            raise RecipeError(f"no {spec.noun} patch selected")
        grouped = {args.target: grouped[args.target]}
    required = _resolve_targets(args, installs, grouped)
    results = []
    for key in sorted(grouped):
        install = required[key]
        store = Store(install.directory)
        for recipe in grouped[key]:
            results.append(
                engine.update_patch(store, recipe, install=install, dry_run=args.dry_run)
            )
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_revert(args, installs: dict[str, Install | None]) -> int:
    results = []
    if args.all:
        targets = [args.target] if args.target else [target_mod.GAME, target_mod.SERVER]
        available = [key for key in targets if installs.get(key) is not None]
        if not available:
            spec = target_mod.target_spec(args.target or target_mod.GAME)
            raise TargetError(f"no {spec.noun} folder found; pass {spec.dir_flag}")
        any_applied = False
        for key in available:
            install = installs[key]
            store = Store(install.directory)
            ids = sorted(store.load().get("patches", {}))
            if ids:
                any_applied = True
            results.extend(
                engine.revert_patch(store, patch_id, force=args.force, dry_run=args.dry_run)
                for patch_id in ids
            )
        if not any_applied:
            print("nothing is applied")
            return 0
    else:
        selection = load_selection(args.targets, args.patch_dir)
        grouped = _group_by_target(selection)
        if args.target:
            spec = target_mod.target_spec(args.target)
            if args.target not in grouped:
                raise RecipeError(f"no {spec.noun} patch selected")
            grouped = {args.target: grouped[args.target]}
        required = _resolve_targets(args, installs, grouped)
        for key in sorted(grouped):
            install = required[key]
            store = Store(install.directory)
            results.extend(
                engine.revert_patch(store, recipe.id, force=args.force, dry_run=args.dry_run)
                for recipe in grouped[key]
            )
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_status(args, installs: dict[str, Install | None]) -> int:
    rows = []
    if args.targets:
        selection = load_selection(args.targets, args.patch_dir)
        grouped = _group_by_target(selection)
        if args.target:
            spec = target_mod.target_spec(args.target)
            if args.target not in grouped:
                raise RecipeError(f"no {spec.noun} patch selected")
            grouped = {args.target: grouped[args.target]}
        for key in sorted(grouped):
            install = installs.get(key)
            if install is None:
                rows.append(["-", key, "unavailable", f"no {target_mod.target_spec(key).noun} folder"])
                continue
            store = Store(install.directory)
            for item in engine.status(store, grouped[key]):
                rows.append([item["id"], key, item["status"], item["detail"]])
    else:
        targets = [args.target] if args.target else [target_mod.GAME, target_mod.SERVER]
        for key in targets:
            install = installs.get(key)
            if install is None:
                continue
            store = Store(install.directory)
            for item in engine.status(store):
                rows.append([item["id"], key, item["status"], item["detail"]])
        if not rows:
            spec = target_mod.target_spec(args.target or target_mod.GAME)
            if installs.get(args.target or target_mod.GAME) is None:
                rows = [["-", args.target or target_mod.GAME, "no folder", f"pass {spec.dir_flag}"]]
            else:
                rows = [
                    [
                        "-",
                        args.target or target_mod.GAME,
                        "nothing applied",
                        "no patch has been applied to this install by this tool",
                    ]
                ]
    _emit(args, _table(rows, ["patch", "target", "status", "detail"]) if not args.json else rows)
    return 0


def cmd_pkg(args, installs: dict[str, Install | None]) -> int:
    """Inspect a package: what is in it, and what a single entry contains."""
    key = args.target or target_mod.GAME
    install = installs.get(key)
    if install is not None:
        package = install.path_of(args.package)
    else:
        package = pathlib.Path(args.package)
    with kspkg.KsPkg(str(package)) as pkg:
        if args.pkg_action == "extract":
            entry = pkg.require(args.entry)
            payload = pkg.read_payload(entry)
            if args.out:
                pathlib.Path(args.out).write_bytes(payload)
                print(f"wrote {len(payload)} bytes to {args.out}")
            else:
                sys.stdout.buffer.write(payload)
            return 0

        entries = pkg.entries
        if args.filter:
            needle = args.filter.casefold()
            entries = [e for e in entries if needle in e.path.casefold()]
        if args.limit:
            entries = entries[: args.limit]
        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "path": e.path,
                            "size": e.size,
                            "offset": e.offset,
                            "ciphered": e.is_ciphered,
                            "directory": e.is_directory,
                        }
                        for e in entries
                    ],
                    indent=2,
                )
            )
            return 0
        if not entries:
            print("no matching entries")
            return 0
        rows = [
            [e.path, f"0x{e.size:x}", "xor" if e.is_ciphered else "-"]
            for e in entries
            if not e.is_directory
        ]
        print(f"{len(pkg.entries)} entries in {pathlib.Path(package).name}; showing {len(rows)}")
        print(_table(rows, ["path", "size", "payload"]))
    return 0


def pretty_identifier(name: str) -> str:
    if name.startswith("version:"):
        return name[len("version:"):]
    if name.startswith("steam:"):
        return f"Steam build {name[len('steam:'):]}"
    if name.startswith("sha256:"):
        return f"exact executable {name[7:15]}…"
    if name.startswith("build:"):
        return f"build {name[6:14]}"
    return name


def cmd_game(args, installs: dict[str, Install | None]) -> int:
    key = args.target or target_mod.GAME
    install = installs.get(key)
    if install is None:
        spec = target_mod.target_spec(key)
        raise TargetError(f"no {spec.noun} folder found; pass {spec.dir_flag}")
    info = install.describe()
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    rows = [
        ["target", info.get("target_label", key)],
        ["folder", info["directory"]],
        ["version", install.version() or "(not found)"],
        ["steam build", install.steam_buildid() or "(no manifest)"],
        ["size", f"{info['size']:,} bytes"],
        ["sha256", info["sha256"]],
    ]
    print(_table(rows, ["", ""]))
    print()
    print("identifiers a recipe may use:")
    for name in sorted(info["identifiers"]):
        print(f"  {pretty_identifier(name):32} {name}")
    return 0


def cmd_info(args, installs: dict[str, Install | None]) -> int:
    recipe = load_selection([args.targets[0]], args.patch_dir)[0]
    if args.json:
        print(
            json.dumps(
                {
                    "id": recipe.id,
                    "target": recipe.target,
                    "name": recipe.name,
                    "version": recipe.version,
                    "state": recipe.state,
                    "deprecated": recipe.deprecated,
                    "authors": recipe.authors,
                    "description": recipe.description,
                    "preview": recipe.preview,
                    "requires": recipe.requires,
                    "conflicts": recipe.conflicts,
                    "builds": recipe.game.builds,
                    "parameters": [p.to_dict() for p in recipe.parameters],
                    "values": recipe.values,
                    "changes": [
                        {
                            "kind": c.kind,
                            "file": c.file or c.target,
                            "anchors": c.anchors,
                            "expect": c.expect.hex(),
                            "patch": c.patch.hex(),
                        }
                        for c in recipe.changes
                    ],
                    "variants": [
                        {
                            "compatibility": list(variant.compatibility),
                            "changes": [
                                {
                                    "kind": c.kind,
                                    "file": c.file or c.target,
                                    "anchors": c.anchors,
                                    "expect": c.expect.hex(),
                                    "patch": c.patch.hex(),
                                }
                                for c in variant.changes
                            ],
                        }
                        for variant in recipe.variants
                    ],
                },
                indent=2,
            )
        )
        return 0
    print(f"{recipe.name}  [{recipe.id} v{recipe.version}]")
    print(f"target: {recipe.target_label}")
    if recipe.deprecated:
        print("state: deprecated (can only be reverted, not applied or updated)")
    if recipe.authors:
        print(f"by {', '.join(recipe.authors)}")
    if recipe.preview:
        print(f"preview: {recipe.preview}")
    if recipe.game.is_generic:
        print("game version: any")
    else:
        print(
            "game version: "
            + ", ".join(pretty_identifier(item) for item in recipe.game.compatibility)
        )
    if recipe.description:
        print()
        print(recipe.description)
    if recipe.parameters:
        print()
        print("options:")
        for parameter in recipe.parameters:
            print(
                f"  {parameter.id}: {parameter.label} (default "
                f"{parameter.default:g}, {parameter.minimum:g}..{parameter.maximum:g}, "
                f"step {parameter.step:g}{(' ' + parameter.unit) if parameter.unit else ''})"
            )
            if parameter.help:
                print(f"      {parameter.help}")
    print()
    groups = (
        [
            (
                f"variant[{index}] ({', '.join(pretty_identifier(item) for item in variant.compatibility)}): ",
                variant.changes,
            )
            for index, variant in enumerate(recipe.variants)
        ]
        if recipe.variants
        else [("", recipe.changes)]
    )
    for prefix, changes in groups:
        for index, change in enumerate(changes):
            target = change.file if change.kind == "bytes" else change.target
            print(f"{prefix}changes[{index}] {change.kind}: {target}")
            if change.kind == "bytes":
                for anchor in change.anchors:
                    print(f"    anchor     {anchor}")
                if change.offset is not None:
                    print(f"    offset     0x{change.offset:x}")
                if change.rva is not None:
                    print(f"    rva        0x{change.rva:x}")
                if change.write_at:
                    print(f"    write_at   {change.write_at}")
                print(f"    expect     {change.expect.hex(' ')}")
                print(f"    patch      {change.patch.hex(' ')}")
                for guard in change.guards:
                    print(f"    guard      {guard.hex(' ')}")
            else:
                print(f"    replace    {change.replace}")
    return 0


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def cmd_verify_update(args, installs: dict[str, Install | None]) -> int:
    try:
        checks = verify_mod.verify_update(
            args.patch_dir,
            args.old,
            args.new,
            content_kspkg=args.content_kspkg,
        )
    except verify_mod.VerifyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": check.recipe_id,
                        "version": check.version,
                        "ok": check.ok,
                        "errors": check.errors,
                        "warnings": check.warnings,
                        "changes_checked": check.changes_checked,
                    }
                    for check in checks
                ],
                indent=2,
            )
        )
    else:
        rows = []
        for check in checks:
            status = "ok" if check.ok else "FAIL"
            detail = f"{check.changes_checked} change(s)"
            if check.warnings:
                detail += " - " + "; ".join(check.warnings)
            if check.errors:
                detail += " - " + "; ".join(check.errors)
            rows.append([check.recipe_id, check.version, status, detail])
        print(_table(rows, ["id", "version", "result", "detail"]))
    return 0 if all(check.ok for check in checks) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="acpatches",
        description="Apply and revert declarative Assetto Corsa EVO patches.",
    )
    parser.add_argument("--game-dir", help="game folder (default: found via Steam)")
    parser.add_argument(
        "--server-dir",
        help="Assetto Corsa EVO Dedicated Server folder (default: found via Steam)",
    )
    parser.add_argument(
        "--target",
        choices=[target_mod.GAME, target_mod.SERVER],
        default=None,
        help="install to use for commands that are not patch-specific (default: game)",
    )
    parser.add_argument(
        "--patch-dir", default=DEFAULT_PATCH_DIR, type=pathlib.Path, help="recipe library"
    )
    parser.add_argument("--json", action="store_true", help="machine readable output")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="list available patches and their state")
    p.add_argument(
        "--check",
        action="store_true",
        help="also inspect the files, so patches applied by other tools are shown",
    )

    p = sub.add_parser("validate", help="check recipes for problems")
    p.add_argument("targets", nargs="*")
    p.add_argument("--strict", action="store_true", help="exit non-zero on warnings")

    p = sub.add_parser("plan", help="resolve a selection without writing anything")
    p.add_argument("targets", nargs="+")
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="PATCH.PARAM=VALUE",
        help="override a patch option (repeatable)",
    )

    p = sub.add_parser("apply", help="apply a selection")
    p.add_argument("targets", nargs="+")
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="PATCH.PARAM=VALUE",
        help="override a patch option (repeatable)",
    )
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser(
        "update",
        help="update an applied patch to a newer recipe or new option values",
    )
    p.add_argument("targets", nargs="+")
    p.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="PATCH.PARAM=VALUE",
        help="override a patch option (repeatable)",
    )
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("revert", help="restore the original files")
    p.add_argument("targets", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--force", action="store_true", help="restore even over foreign changes")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("status", help="what is applied, and is it intact")
    p.add_argument("targets", nargs="*")

    p = sub.add_parser("pkg", help="inspect a .kspkg (list, filter, extract)")
    p.add_argument("pkg_action", choices=["list", "extract"])
    p.add_argument("--package", default="content.kspkg", help="package path")
    p.add_argument("--filter", help="only entries containing this text")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("entry", nargs="?", help="entry path, for extract")
    p.add_argument("--out", help="write the extracted payload here")

    sub.add_parser("game", help="show the detected game version and build")

    p = sub.add_parser("info", help="show what a patch changes")
    p.add_argument("targets", nargs="+")

    p = sub.add_parser(
        "verify-update",
        help="verify recipes against clean old and new game executables",
    )
    p.add_argument("--old", required=True, help="clean executable of the baseline build")
    p.add_argument("--new", required=True, help="clean executable of the new build")
    p.add_argument(
        "--content-kspkg",
        help="clean content.kspkg to check packaged changes as well",
    )

    return parser


COMMANDS = {
    "list": cmd_list,
    "validate": cmd_validate,
    "plan": cmd_plan,
    "apply": cmd_apply,
    "update": cmd_update,
    "revert": cmd_revert,
    "pkg": cmd_pkg,
    "game": cmd_game,
    "status": cmd_status,
    "info": cmd_info,
    "verify-update": cmd_verify_update,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    installs: dict[str, Install | None] = {}
    for key, explicit in (
        (target_mod.GAME, args.game_dir),
        (target_mod.SERVER, args.server_dir),
    ):
        try:
            if explicit:
                installs[key] = Install(explicit, target=key)
            else:
                installs[key] = Install.__new__(Install).resolve(None, target=key)
        except TargetError:
            installs[key] = None

    if args.command in ("apply", "update", "revert"):
        running = target_mod.running_targets()
        if running:
            names = " and ".join(target_mod.TARGETS[key].label for key in running)
            print(f"error: {names} is running - close it first", file=sys.stderr)
            return 2
        if not is_admin() and not args.dry_run:
            print(
                "error: patching Program Files needs elevation - rerun this from an "
                "elevated prompt, or use --dry-run",
                file=sys.stderr,
            )
            return 2

    try:
        return COMMANDS[args.command](args, installs)
    except TargetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2 if args.command in ("plan", "apply", "update", "revert") else 1
    except (RecipeError, engine.PatchError, verify_mod.VerifyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
