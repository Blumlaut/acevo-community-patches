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
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    HAVE_QT = True
except Exception:  # pragma: no cover - depends on the environment
    HAVE_QT = False

from acpatches import engine, presets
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
        self._base_recipe = self.recipe(
            anchors=[scanner_anchor()], guards=["34 01", "83 C4 28 C3"]
        )
        self.window = MainWindow(
            self.lib,
            str(self.game),
            self.theme,
            install=self.install,
            autoscan=False,
            preset_path=self.root / "presets.json",
            server_install=None,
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

        # details follow the selected row
        self.window.table.selectRow(0)
        self.app.processEvents()
        self.window._on_selection()
        self.assertIn("test-patch", self.window.details.toPlainText())

        # actions follow the checkboxes, not the selection
        self.assertEqual(self.window._checked_rows(), [])
        self.assertEqual(
            self.window.action_apply.toolTip(), "Tick the patches you want to apply"
        )

        self.window.model.set_checked({result.rows[0].id})
        self.assertEqual(len(self.window._checked_rows()), 1)

        # elevation gating, independent of whether the test host is elevated
        import acpatches.gui.window as window_module

        original = window_module.is_elevated
        try:
            window_module.is_elevated = lambda: False
            self.window._update_actions()
            self.assertFalse(self.window.action_apply.isEnabled())
            self.assertIn("administrator", self.window.action_apply.toolTip())

            window_module.is_elevated = lambda: True
            self.window._update_actions()
            self.assertTrue(self.window.action_apply.isEnabled())
        finally:
            window_module.is_elevated = original
            self.window._update_actions()

    def test_parameter_editor_shows_and_records_changes(self):
        import json
        import struct

        from PySide6.QtWidgets import QDoubleSpinBox

        from acpatches import recipe as recipemod

        folder = self.lib / "param"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "param",
                    "name": "param",
                    "version": "1.0.0",
                    "parameters": [
                        {
                            "id": "value",
                            "label": "Value",
                            "type": "float",
                            "default": 1.5,
                            "min": 0.0,
                            "max": 3.0,
                            "step": 0.25,
                        }
                    ],
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "offset": 0,
                            "expect": "90 90 90 90",
                            "patch": [{"param": "value", "as": "float32le"}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        row = scanner.PatchRow(recipe, scanner.KIND_APPLICABLE, values=dict(recipe.values))
        self.window._render_parameters([row])
        self.app.processEvents()

        self.assertFalse(self.window.params_box.isHidden())
        fields = self.window.params_host.findChildren(QDoubleSpinBox)
        self.assertEqual(len(fields), 1)
        self.assertAlmostEqual(fields[0].value(), 1.5)
        fields[0].setValue(2.25)
        self.app.processEvents()
        self.assertEqual(self.window._param_values["param"]["value"], 2.25)
        self.assertFalse(self.window.params_notice.isVisible())

        # Switching selection must not discard the value; applying another
        # patch and then clicking this one should still use 2.25.
        other = scanner.PatchRow(None, scanner.KIND_APPLICABLE)
        self.window._render_parameters([other])
        self.assertTrue(self.window.params_box.isHidden())
        self.window._render_parameters([row])
        fields = self.window.params_host.findChildren(QDoubleSpinBox)
        self.assertAlmostEqual(fields[0].value(), 2.25)
        resolved = self.window._recipe_with_values(row)
        self.assertEqual(resolved.values, {"value": 2.25})
        self.assertEqual(resolved.changes[0].patch, struct.pack("<f", 2.25))

    def test_presets_save_restore_and_delete(self):
        import json

        from acpatches import recipe as recipemod

        folder = self.lib / "param"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "param",
                    "name": "param",
                    "version": "1.0.0",
                    "parameters": [
                        {
                            "id": "value",
                            "label": "Value",
                            "type": "float",
                            "default": 1.5,
                            "min": 0.0,
                            "max": 3.0,
                            "step": 0.25,
                        }
                    ],
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "offset": 0,
                            "expect": "90 90 90 90",
                            "patch": [{"param": "value", "as": "float32le"}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        param = recipemod.load_recipe(folder / "recipe.json")
        base = self.window._install()
        rows = [
            scanner.PatchRow(self._base_recipe, scanner.KIND_APPLICABLE),
            scanner.PatchRow(param, scanner.KIND_APPLICABLE, values=dict(param.values)),
        ]
        self.window.result = scanner.ScanResult(patch_dir=self.lib, rows=rows)
        self.window.model.set_rows(rows)
        self.window.model.set_checked({"test-patch", "param"})
        self.window._param_values["param"] = {"value": 2.25}

        self.assertTrue(self.window._save_preset("Track day", confirm=False))
        self.assertEqual(
            presets.load(self.window.preset_path),
            {
                "Track day": {
                    "test-patch": {},
                    "param": {"value": 2.25},
                }
            },
        )
        self.assertEqual(self.window.preset_box.currentText(), "Track day")

        self.window.model.set_checked({"test-patch"})
        self.window._param_values["param"] = {"value": 1.0}
        self.assertTrue(self.window._load_preset("Track day"))
        self.assertEqual(self.window.model.checked_ids(), {"test-patch", "param"})
        self.assertEqual(self.window._param_values["param"], {"value": 2.25})
        self.assertAlmostEqual(
            self.window._recipe_with_values(rows[1]).values["value"], 2.25
        )

        self.assertTrue(self.window._delete_preset("Track day", confirm=False))
        self.assertNotIn("Track day", self.window._presets)
        self.assertEqual(presets.load(self.window.preset_path), {})

    def test_apply_all_and_revert_all_use_all_matching_rows(self):
        import acpatches.gui.window as window_module

        rows = [
            scanner.PatchRow(self._base_recipe, scanner.KIND_APPLICABLE),
            scanner.PatchRow(self._base_recipe, scanner.KIND_APPLIED),
            scanner.PatchRow(self._base_recipe, scanner.KIND_INCOMPATIBLE),
        ]
        # PatchRow.id comes from the recipe; give each a distinct id.
        for index, row in enumerate(rows):
            row.recipe = self.recipe(
                rid=f"p{index}", anchors=[scanner_anchor()], guards=["34 01", "83 C4 28 C3"]
            )
        self.window.result = scanner.ScanResult(patch_dir=self.lib, rows=rows)
        self.window.model.set_rows(rows)

        original_elevated = window_module.is_elevated
        try:
            window_module.is_elevated = lambda: True
            self.window._update_actions()
            self.assertTrue(self.window.apply_all_button.isEnabled())
            self.assertTrue(self.window.revert_all_button.isEnabled())

            applied = []
            updated = []
            reverted = []

            def fake_checked(apply_rows, update_rows):
                applied.extend(apply_rows)
                updated.extend(update_rows)

            self.window._apply_checked = fake_checked
            self.window._revert_rows = lambda picked: reverted.extend(picked)
            self.window._apply_all()
            self.window._revert_all()
            self.assertEqual([row.id for row in applied], ["p0"])
            self.assertEqual(updated, [])
            self.assertEqual([row.id for row in reverted], ["p1"])
        finally:
            window_module.is_elevated = original_elevated
            self.window._update_actions()

    def test_applied_patch_shows_update_for_new_version_or_options(self):
        import json

        from PySide6.QtWidgets import QDoubleSpinBox

        from acpatches import recipe as recipemod

        folder = self.lib / "param"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "param",
                    "name": "param",
                    "version": "1.2.0",
                    "parameters": [
                        {
                            "id": "value",
                            "label": "Value",
                            "type": "float",
                            "default": 1.5,
                            "min": 0.0,
                            "max": 3.0,
                            "step": 0.25,
                        }
                    ],
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "offset": 0,
                            "expect": "90 90 90 90",
                            "patch": [{"param": "value", "as": "float32le"}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        row = scanner.PatchRow(
            recipe,
            scanner.KIND_UPDATE,
            values={"value": 1.5},
            applied_version="1.1.0",
        )
        self.window.result = scanner.ScanResult(patch_dir=self.lib, rows=[row])
        self.window.model.set_rows([row])
        self.window.model.set_checked({row.id})
        self.window._param_values["param"] = {"value": 1.5}
        self.window._render_parameters([row])
        self.window._render_details([row])

        import acpatches.gui.window as window_module

        original_elevated = window_module.is_elevated
        try:
            window_module.is_elevated = lambda: True
            self.window._update_actions()
            self.assertEqual(row.label, "Update available")
            self.assertTrue(row.outdated)
            self.assertTrue(self.window._row_update_needed(row))
            self.assertTrue(self.window.action_apply.isEnabled())
            self.assertEqual(self.window.apply_button.text(), "Update checked")
            self.assertTrue(self.window.params_notice.isVisible())
            self.assertIn("newer version", self.window.params_notice.text())
            self.assertIn("v1.2.0", self.window.params_notice.text())
            self.assertIn("Update available", self.window.details.toPlainText())

            row.applied_version = "1.2.0"
            fields = self.window.params_host.findChildren(QDoubleSpinBox)
            fields[0].setValue(2.25)
            self.app.processEvents()
            self.assertTrue(self.window._row_update_needed(row))
            self.assertEqual(self.window._recipe_with_values(row).values, {"value": 2.25})
            self.assertFalse(row.outdated)
            self.assertIn("already applied", self.window.params_notice.text())
            row.applied_version = "1.1.0"
            self.window._update_param_notice()
            self.assertIn("options have changed", self.window.params_notice.text())

            self.window.model.set_checked(set())
            self.window._update_actions()
            self.assertEqual(self.window.apply_button.text(), "Apply checked")
            self.assertFalse(self.window.action_apply.isEnabled())

            self.window.result = scanner.ScanResult(patch_dir=self.lib, rows=[row])
            self.window._update_summary()
            self.assertIn("1 update available", self.window.summary.text())
            labels = [self.window.filter_box.itemText(i) for i in range(self.window.filter_box.count())]
            self.assertIn("Update available", labels)
        finally:
            window_module.is_elevated = original_elevated
            self.window._update_actions()

    def test_preview_image_shown_for_selected_patch(self):
        from PySide6.QtGui import QColor, QImage

        folder = self.lib / "preview-patch"
        folder.mkdir(parents=True)
        image = QImage(64, 36, QImage.Format_ARGB32)
        image.fill(QColor("#3b82f6"))
        self.assertTrue(image.save(str(folder / "preview.png")))
        recipe = self.recipe(
            rid="preview-patch",
            anchors=[scanner_anchor()],
            guards=["34 01", "83 C4 28 C3"],
        )
        self.assertEqual(recipe.preview, "preview.png")
        row = scanner.PatchRow(
            recipe, scanner.KIND_APPLICABLE, values=dict(recipe.values)
        )
        self.window._render_details([row])
        self.app.processEvents()
        self.assertTrue(self.window.preview.isVisible())
        self.assertFalse(self.window.preview.pixmap().isNull())

        plain = scanner.PatchRow(self._base_recipe, scanner.KIND_APPLICABLE)
        self.window._render_details([plain])
        self.app.processEvents()
        self.assertFalse(self.window.preview.isVisible())

        self.window._render_details([row, plain])
        self.app.processEvents()
        self.assertFalse(self.window.preview.isVisible())

    def test_about_links_to_repository(self):
        from PySide6.QtWidgets import QMessageBox

        import acpatches.gui.window as window_module

        captured = {}
        original_exec = QMessageBox.exec

        def fake_exec(box):
            captured["text"] = box.text()
            captured["buttons"] = [button.text() for button in box.buttons()]
            return 0

        QMessageBox.exec = fake_exec
        try:
            self.window._about()
        finally:
            QMessageBox.exec = original_exec
        from acpatches import __version__

        self.assertIn("https://github.com/Blumlaut/acevo-community-patches", captured["text"])
        self.assertIn(f"Version {__version__}", captured["text"])
        self.assertIn("Open GitHub", captured["buttons"])

    def test_update_popup_links_to_releases(self):
        from acpatches import updates

        self.window._on_update_checked(
            updates.UpdateInfo(current="0.7.1", latest="0.8.0")
        )
        self.app.processEvents()
        box = self.window._update_box
        self.assertIsNotNone(box)
        self.assertEqual(box.windowTitle(), "Update available")
        self.assertIn("v0.8.0", box.text())
        self.assertIn("v0.7.1", box.text())
        self.assertIn(updates.RELEASES_URL, box.text())
        self.assertEqual(box.windowModality(), Qt.NonModal)
        box.close()
        self.window._update_box = None

        self.window._on_update_checked(None)
        self.assertIsNone(self.window._update_box)

    def test_patch_library_install_adds_the_downloaded_folder_to_the_catalog(self):
        from acpatches import library

        target = self.root / "downloaded" / "patches"
        target.mkdir(parents=True)
        self.window.library_dir = target
        self.window.bundled_dir = self.lib
        report = library.UpdateReport(
            commit="a" * 40, skipped=["future: needs app v99.0.0"], library_dir=target
        )
        self.window._on_patches_installed(report)
        self.assertEqual(self.window.patch_dirs, [self.lib, target])
        self.assertIn("1 skipped", self.window.statusBar().currentMessage())

    def test_patch_check_retries_skipped_recipes_after_app_update(self):
        from acpatches import __version__

        sha = "a" * 40
        calls = []
        self.window.library_dir = self.root / "downloaded"
        self.window._library_manual = False
        self.window._install_patch_updates = lambda value: calls.append(value)
        state = {
            "commit": sha,
            "app_version": "0.0.1",
            "skipped": ["future: needs app v0.9.2"],
        }
        self.window._on_patch_checked((state, sha))
        self.assertEqual(calls, [sha])
        self.window._library_syncing = False
        state["app_version"] = __version__
        self.window._on_patch_checked((state, sha))
        self.assertEqual(calls, [sha])

    def test_checkbox_toggle_via_model(self):
        result = scanner.scan(self.lib, self.window._install(), None)
        self.window.model.set_rows(result.rows)
        row = result.rows[0]
        index = self.window.model.index(0, 0)
        self.assertEqual(self.window.model.data(index, Qt.CheckStateRole), Qt.Unchecked)
        self.window.model.setData(index, Qt.Checked, Qt.CheckStateRole)
        self.assertEqual(self.window.model.checked_ids(), {row.id})
        self.window.model.setData(index, Qt.Unchecked, Qt.CheckStateRole)
        self.assertEqual(self.window.model.checked_ids(), set())

    def test_checked_rows_survive_rescan_only_if_still_present(self):
        result = scanner.scan(self.lib, self.window._install(), None)
        self.window.model.set_rows(result.rows)
        self.window.model.set_checked({result.rows[0].id, "gone"})
        self.window.model.set_rows(result.rows)
        self.assertEqual(self.window.model.checked_ids(), {result.rows[0].id})

    def test_clicking_the_checkbox_cell_toggles(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest

        result = scanner.scan(self.lib, self.window._install(), None)
        self.window.model.set_rows(result.rows)
        self.app.processEvents()
        cell = self.window.table.visualRect(self.window.proxy.index(0, 0))
        point = QPoint(cell.left() + 2, cell.center().y())

        QTest.mouseClick(self.window.table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.app.processEvents()
        self.assertEqual(self.window.model.checked_ids(), {result.rows[0].id})

        QTest.mouseClick(self.window.table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.app.processEvents()
        self.assertEqual(self.window.model.checked_ids(), set())

        # the patch name column only selects, it never ticks
        name_cell = self.window.table.visualRect(self.window.proxy.index(0, 1))
        QTest.mouseClick(
            self.window.table.viewport(), Qt.LeftButton, Qt.NoModifier, name_cell.center()
        )
        self.app.processEvents()
        self.assertEqual(self.window.model.checked_ids(), set())

    def test_unavailable_server_patch_is_greyed_out_and_cannot_be_ticked(self):
        import json

        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest

        folder = self.lib / "server-patch"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "server-patch",
                    "name": "Server patch",
                    "version": "1.0.0",
                    "game": {"exe": "AssettoCorsaEVOServer.exe"},
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVOServer.exe",
                            "region": ".text",
                            "anchors": [scanner_anchor()],
                            "expect": "48 83 EC",
                            "patch": "32 C0 C3",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        result = scanner.scan(
            self.lib, self.window._install(), None, server_install=None
        )
        server_row = next(row for row in result.rows if row.id == "server-patch")
        self.assertEqual(server_row.kind, scanner.KIND_UNAVAILABLE)
        self.window.result = result
        self.window.model.set_rows(result.rows)
        self.window._apply_filter()
        self.app.processEvents()

        source_row = next(
            index
            for index, row in enumerate(self.window.model._rows)
            if row.id == "server-patch"
        )
        index = self.window.model.index(source_row, 0)
        flags = self.window.model.flags(index)
        self.assertFalse(bool(flags & Qt.ItemIsUserCheckable))
        self.assertIsNone(self.window.model.data(index, Qt.CheckStateRole))
        color = self.window.model.data(index, Qt.ForegroundRole)
        self.assertIsNotNone(color)
        grey = self.theme["status"]["unavailable"]
        self.assertEqual(color.name(), grey.lower())

        self.assertFalse(
            self.window.model.setData(index, Qt.Checked, Qt.CheckStateRole)
        )
        self.window.model.set_checked({"server-patch"})
        self.assertEqual(self.window.model.checked_ids(), set())
        self.window._select_all()
        self.assertNotIn("server-patch", self.window.model.checked_ids())

        proxy_index = self.window.proxy.mapFromSource(index)
        cell = self.window.table.visualRect(proxy_index)
        point = QPoint(cell.left() + 2, cell.center().y())
        QTest.mouseClick(
            self.window.table.viewport(), Qt.LeftButton, Qt.NoModifier, point
        )
        self.app.processEvents()
        self.assertNotIn("server-patch", self.window.model.checked_ids())

        self.window._render_details([server_row])
        self.assertIn("Assetto Corsa EVO Dedicated Server", self.window.details.toPlainText())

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
