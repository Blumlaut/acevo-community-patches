"""Command line front end.

Deliberately boring: every command is usable both by a person and by a script
(`--json`), and nothing here writes unless the command says so.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from . import engine, kspkg, recipe as recipes_mod, verify as verify_mod
from .recipe import Recipe, RecipeError
from .store import Store
from .target import Install, TargetError, is_admin, is_running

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


def cmd_list(args, install: Install | None) -> int:
    available = load_all(args.patch_dir)
    store = Store(install.directory) if install else None
    state = engine.reconcile_state(store)[0] if store else {"patches": {}}
    rows = []
    for recipe in available:
        entry = state["patches"].get(recipe.id)
        if recipe.deprecated:
            if entry:
                base = engine._status_from_entry(store, recipe.id, entry)["status"]
                status = "deprecated" if base == "applied" else f"deprecated ({base})"
            else:
                status = "deprecated"
        elif entry:
            status = engine._status_from_entry(store, recipe.id, entry)["status"]
        elif args.check and install is not None:
            # Accurate state for patches we did not apply (e.g. another tool
            # patched the file). Reads each target file once per patch.
            plan = engine.plan_recipe(recipe, install)
            status = plan.describe_state() if plan.ok else "unresolved"
        else:
            status = "not applied"
        targets = ", ".join(sorted({c.file for c in recipe.all_changes}))
        rows.append([recipe.id, recipe.version, status, targets])
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": r.id,
                        "version": r.version,
                        "status": row[2],
                        "state": r.state,
                        "deprecated": r.deprecated,
                        "targets": row[3],
                        "name": r.name,
                        "description": r.description,
                    }
                    for r, row in zip(available, rows)
                ],
                indent=2,
            )
        )
    else:
        print(_table(rows, ["id", "version", "status", "targets"]))
    return 0


def cmd_validate(args, install: Install | None) -> int:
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


def cmd_plan(args, install: Install | None) -> int:
    if install is None:
        raise TargetError("planning needs a game folder (pass --game-dir)")
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    store = Store(install.directory)
    state, _ = engine.reconcile_state(store)
    plans = engine.plan_set(selection, install, state)

    rows = []
    exit_code = 0
    for plan in plans:
        detail = "; ".join(plan.errors + plan.warnings)
        rows.append(
            [
                plan.recipe.id,
                plan.describe_state(),
                "refused" if plan.errors else ("warn" if plan.warnings else "ok"),
                detail,
            ]
        )
        if plan.errors:
            exit_code = 1
        for hit in plan.hits:
            where = f"0x{hit.offset:x}" if hit.offset is not None else "-"
            rows.append(["", f"  {pathlib.Path(hit.change.file).name} {where}", hit.state, ""])
    _emit(args, _table(rows, ["patch", "resolves", "verdict", "detail"]))
    return exit_code


def cmd_apply(args, install: Install | None) -> int:
    if install is None:
        raise TargetError("applying needs a game folder (pass --game-dir)")
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    store = Store(install.directory)
    state, _ = engine.reconcile_state(store)
    plans = engine.plan_set(selection, install, state)
    results = engine.apply_plans(plans, store, dry_run=args.dry_run)
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_update(args, install: Install | None) -> int:
    if install is None:
        raise TargetError("updating needs a game folder (pass --game-dir)")
    selection = load_selection(args.targets, args.patch_dir)
    selection = apply_overrides(selection, args.set)
    store = Store(install.directory)
    results = [
        engine.update_patch(store, recipe, install=install, dry_run=args.dry_run)
        for recipe in selection
    ]
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_revert(args, install: Install | None) -> int:
    if install is None:
        raise TargetError("reverting needs a game folder (pass --game-dir)")
    store = Store(install.directory)
    state = store.load()
    if args.all:
        ids = sorted(state["patches"])
        if not ids:
            print("nothing is applied")
            return 0
    else:
        ids = [r.id for r in load_selection(args.targets, args.patch_dir)]
    results = [
        engine.revert_patch(store, patch_id, force=args.force, dry_run=args.dry_run)
        for patch_id in ids
    ]
    rows = [[r["id"], r["status"], r["detail"]] for r in results]
    _emit(args, _table(rows, ["patch", "result", "detail"]) if not args.json else results)
    if any(r["status"] in ("failed", "refused") for r in results):
        return 1
    return 0


def cmd_status(args, install: Install | None) -> int:
    if install is not None:
        store = Store(install.directory)
        selection = (
            load_selection(args.targets, args.patch_dir) if args.targets else None
        )
        rows = [[r["id"], r["status"], r["detail"]] for r in engine.status(store, selection)]
        if not rows:
            rows = [["-", "nothing applied", "no patch has been applied to this install by this tool"]]
    else:
        rows = [["-", "no game folder", "pass --game-dir"]]
    _emit(args, _table(rows, ["patch", "status", "detail"]) if not args.json else rows)
    return 0


def cmd_pkg(args, install: Install | None) -> int:
    """Inspect a package: what is in it, and what a single entry contains."""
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


def cmd_game(args, install: Install | None) -> int:
    if install is None:
        raise TargetError("no game folder found; pass --game-dir")
    info = install.describe()
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    rows = [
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


def cmd_info(args, install: Install | None) -> int:
    recipe = load_selection([args.targets[0]], args.patch_dir)[0]
    if args.json:
        print(
            json.dumps(
                {
                    "id": recipe.id,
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


def cmd_verify_update(args, install: Install | None) -> int:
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

    install: Install | None = None
    try:
        if args.game_dir:
            install = Install(args.game_dir)
        else:
            try:
                install = Install.__new__(Install).resolve(None)
            except TargetError:
                install = None
    except TargetError as exc:
        if args.command in ("plan", "apply", "update", "revert"):
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"note: {exc}", file=sys.stderr)

    if args.command in ("apply", "update", "revert") and install is not None:
        if is_running():
            print("error: Assetto Corsa EVO is running - close the game first", file=sys.stderr)
            return 2
        if not is_admin() and not args.dry_run:
            print(
                "error: patching Program Files needs elevation - rerun this from an "
                "elevated prompt, or use --dry-run",
                file=sys.stderr,
            )
            return 2

    try:
        return COMMANDS[args.command](args, install)
    except (RecipeError, engine.PatchError, TargetError, verify_mod.VerifyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
