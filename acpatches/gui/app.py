"""GUI entry point.

`python -m acpatches.gui` runs it. `--self-test` scans, renders one selection and
optionally writes a screenshot, without needing a display - that is what CI runs.
"""

from __future__ import annotations

import argparse
import io
import os
import pathlib
import sys

from . import scanner
from .window import MainWindow


def default_patch_dir() -> pathlib.Path:
    """Where the patch library lives, for a source checkout or a frozen build."""
    import sys

    if getattr(sys, "frozen", False):
        for base in (
            pathlib.Path(getattr(sys, "_MEIPASS", "")) if getattr(sys, "_MEIPASS", "") else None,
            pathlib.Path(sys.executable).resolve().parent,
            pathlib.Path(sys.executable).resolve().parent / "_internal",
        ):
            if base is not None and (base / "patches").is_dir():
                return base / "patches"
    else:
        source_root = pathlib.Path(__file__).resolve().parents[2]
        candidate = source_root / "patches"
        if candidate.is_dir():
            return candidate
    from ..store import data_root

    return data_root() / "patches"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="acpatches-gui", description="Apply and revert AC EVO patches."
    )
    parser.add_argument("--patch-dir", type=pathlib.Path, default=None)
    parser.add_argument("--game-dir", default=None)
    parser.add_argument(
        "--theme", choices=["system", "light", "dark"], default="system"
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="scan once, render, and exit (no display needed)",
    )
    parser.add_argument("--screenshot", default=None, help="write a PNG of the window")
    parser.add_argument(
        "--offscreen",
        action="store_true",
        help="render without a display (uses fallback fonts)",
    )
    return parser


def _ensure_std_streams() -> None:
    """A windowed (console=False) build has no stdout/stderr; argparse needs them."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:  # pragma: no cover - last resort
                setattr(sys, name, io.StringIO())


def main(argv: list[str] | None = None) -> int:
    _ensure_std_streams()
    args = build_parser().parse_args(argv)

    # Offscreen has no access to the system font database, so screenshots would
    # be rendered with a fallback face. Only go offscreen when there is nothing
    # to look at, or when explicitly asked.
    if args.offscreen or (args.self_test and not args.screenshot):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from . import theme as theme_mod

    app = QApplication(sys.argv[:1])
    app.setApplicationName("AC Evo Community Patches")
    app.setOrganizationName("Blumlaut")
    colors = theme_mod.apply_theme(app, args.theme)

    patch_dir = args.patch_dir or default_patch_dir()
    window = MainWindow(patch_dir, args.game_dir, colors)

    if args.self_test or args.screenshot:
        install = window._install()
        store = window._store(install) if install else None
        result = scanner.scan(patch_dir, install, store)
        window.result = result
        window.model.set_rows(result.rows)
        window._update_summary()
        window._update_banner()
        window.resize(1080, 660)
        window.show()
        app.processEvents()
        if result.rows:
            window.table.selectRow(0)
            window.model.set_checked({result.rows[0].id})
            app.processEvents()
            window._on_selection()
            window._update_actions()
        print(f"patch dir : {patch_dir}")
        print(f"game dir  : {result.game_dir or '(not found)'}")
        print(f"build     : {result.build or '-'}")
        print(f"patches   : {len(result.rows)}")
        for row in result.rows:
            print(f"  {row.kind:12} {row.id}  {row.detail}")
        if result.errors:
            print("errors    :", "; ".join(result.errors))
        if args.screenshot:
            target = pathlib.Path(args.screenshot)
            target.parent.mkdir(parents=True, exist_ok=True)
            window.grab().save(str(target))
            print(f"screenshot: {target}")
        return 0

    window.show()
    window.check_for_updates()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
