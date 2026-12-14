"""Preset file tests: saved setup JSON stays separate from patch state."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from acpatches import presets


class PresetFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.path = self.root / "presets.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(presets.load(self.path), {})

    def test_save_load_overwrite_and_delete(self):
        patches = {
            "walk-left-click-zoom": {"walk_fov": 65, "zoomed_fov": 25.0},
            "eifel-free-roam-boundary": {},
        }
        self.assertEqual(presets.save("Track day", patches, self.path), "Track day")
        self.assertEqual(presets.load(self.path), {"Track day": patches})

        presets.save(
            "Track day",
            {"walk-lower-mouse-sensitivity": {"walk_sensitivity": 0.75}},
            self.path,
        )
        self.assertEqual(
            presets.load(self.path),
            {"Track day": {"walk-lower-mouse-sensitivity": {"walk_sensitivity": 0.75}}},
        )
        self.assertTrue(presets.delete("Track day", self.path))
        self.assertFalse(presets.delete("Track day", self.path))
        self.assertEqual(presets.load(self.path), {})

    def test_invalid_values_are_rejected(self):
        with self.assertRaises(presets.PresetError):
            presets.save("", {}, self.path)
        with self.assertRaises(presets.PresetError):
            presets.save("x" * 81, {}, self.path)
        with self.assertRaises(presets.PresetError):
            presets.save("x", {"patch": {"value": "high"}}, self.path)
        with self.assertRaises(presets.PresetError):
            presets.save("x", {"patch": {"value": float("nan")}}, self.path)
        with self.assertRaises(presets.PresetError):
            presets.save("x", {"patch": ["not", "a", "map"]}, self.path)
        self.assertFalse(self.path.exists())

    def test_malformed_file_reports_error(self):
        self.path.write_text("not json", encoding="utf-8")
        with self.assertRaises(presets.PresetError):
            presets.load(self.path)

        self.path.write_text(
            json.dumps({"schema": 99, "presets": {}}), encoding="utf-8"
        )
        with self.assertRaises(presets.PresetError):
            presets.load(self.path)

        self.path.write_text(
            json.dumps(
                {
                    "schema": presets.SCHEMA,
                    "presets": {"bad": {"patches": {"p": {"v": "nope"}}}},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(presets.PresetError):
            presets.load(self.path)
