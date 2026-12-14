"""GUI smoke test: the window builds, scans and shows what it should.

Runs headless (offscreen platform), so it works in CI. Skipped when PySide6 is
not installed - the engine's own tests never need Qt.
"""

from __future__ import annotations

import os
import pathlib
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

try:
    from PySide6.QtWidgets import QApplication

    HAVE_QT = True
except Exception:  # pragma: no cover - depends on the environment
    HAVE_QT = False

from acpatches import engine
from acpatches.gui import scanner
from test_core import Base


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class WindowTests(Base):
    def setUp(self):
        super().setUp()
        self.app = QApplication.instance() or QApplication([])
        from acpatches.gui import theme
        from acpatches.gui.window import MainWindow

        self.theme = theme.apply_theme(self.app, "dark")
        self.recipe(anchors=[scanner_anchor()], guards=["34 01", "83 C4 28 C3"])
        self.window = MainWindow(
            self.lib, str(self.game), self.theme, install=self.install, autoscan=False
        )
        self.window.resize(1080, 660)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        super().tearDown()

    def test_scan_populates_and_selects(self):
        result = scanner.scan(self.lib, self.window._install(), None)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.rows[0].kind, scanner.KIND_APPLICABLE)

        self.window.model.set_rows(result.rows)
        self.app.processEvents()
        self.assertEqual(self.window.proxy.rowCount(), 1)

        self.window.table.selectRow(0)
        self.app.processEvents()
        self.window._on_selection()
        self.assertEqual(len(self.window._selected_rows()), 1)
        details = self.window.details.toPlainText()
        self.assertIn("test-patch", details)

    def test_incompatible_recipe_is_reported(self):
        path = make_bound_recipe(self.lib)
        recipe = __import__("acpatches.recipe", fromlist=["load_recipe"]).load_recipe(path)
        plan = engine.plan_recipe(recipe, self.window._install())
        self.assertFalse(plan.ok)
        row = scanner.PatchRow(recipe, scanner.KIND_INCOMPATIBLE)
        self.assertEqual(row.label, "Different game version")


def scanner_anchor() -> str:
    from test_core import ANCHOR

    return ANCHOR


def make_bound_recipe(library: pathlib.Path) -> pathlib.Path:
    import json

    folder = library / "bound"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "recipe.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "id": "bound",
                "name": "bound",
                "version": "1.0.0",
                "game": {"compatibility": ["version:0.0.0"]},
                "changes": [
                    {
                        "kind": "bytes",
                        "file": "AssettoCorsaEVO.exe",
                        "anchors": [scanner_anchor()],
                        "expect": "48 83 EC",
                        "patch": "32 C0 C3",
                    }
                ],
            }
        )
    )
    return folder / "recipe.json"


if __name__ == "__main__":
    unittest.main(verbosity=2)
