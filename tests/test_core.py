"""Tests for the patch engine.

The cases that matter are the failure cases: an ambiguous match, a file someone
else changed, a selection that overlaps, a patch already applied by another
tool. A patcher that only works on the happy path is a data-loss bug.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import struct
import sys
import tempfile
import unittest
from unittest import mock

from acpatches import engine, patterns
from acpatches import recipe as recipemod
from acpatches import store as storemod

ANCHOR = "48 83 EC 28 48 83 79 ?? ?? 74 ?? 80 B9 ?? ?? ?? ?? ?? 74 ?? C5 FA 10 02"
EXPECT = "48 83 EC"
PATCH = "32 C0 C3"
GUARDS = ["34 01", "83 C4 28 C3"]

# sub rsp,0x28 / cmp [rcx+8],0 / jz / cmp byte [rcx+0],0 / jz / vmovss / xor al,1 / add rsp,0x28; ret
FUNCTION = bytes.fromhex(
    "4883EC28" "4883790800" "7410" "80B900000000 00" "7408" "C5FA1002" "3401" "83C428C3"
)


def make_recipe(
    path: pathlib.Path,
    rid: str,
    *,
    anchors: list[str] | None = None,
    expect: str = EXPECT,
    patch: str = PATCH,
    guards: list[str] | None = None,
    write_at: int = 0,
    offset: int | None = None,
    requires: list[str] | None = None,
    builds: list[str] | None = None,
    compatibility=None,
    target_file: str = "AssettoCorsaEVO.exe",
    exe: str = "AssettoCorsaEVO.exe",
    version: str = "1.0.0",
) -> pathlib.Path:
    change: dict = {
        "kind": "bytes",
        "file": target_file,
        "region": ".text",
        "expect": expect,
        "patch": patch,
    }
    if anchors is not None:
        change["anchors"] = anchors
        change["write_at"] = write_at
    if offset is not None:
        change["offset"] = offset
    if guards is not None:
        change["guards"] = guards
        change["guard_window"] = 128
    raw = {
        "schema": 1,
        "id": rid,
        "name": rid,
        "version": version,
        "game": _game_section(builds, compatibility, exe),
        "changes": [change],
    }
    if requires:
        raw["requires"] = requires
    folder = path / rid
    folder.mkdir(parents=True, exist_ok=True)
    recipe_path = folder / "recipe.json"
    recipe_path.write_text(json.dumps(raw), encoding="utf-8")
    return recipe_path


def _game_section(builds, compatibility, exe="AssettoCorsaEVO.exe"):
    game = {"exe": exe}
    if compatibility is not None:
        game["compatibility"] = compatibility
    elif builds:
        game["builds"] = builds
    return game


class FakeInstall:
    """The slice of Install the engine actually uses, over a temp folder."""

    exe_name = "AssettoCorsaEVO.exe"

    def __init__(self, directory: pathlib.Path):
        self.directory = pathlib.Path(directory).resolve()

    def path_of(self, relative: str) -> pathlib.Path:
        target = (self.directory / relative).resolve()
        if self.directory not in target.parents and target != self.directory:
            raise ValueError(f"path escapes the game folder: {relative}")
        return target

    def build_key(self) -> str:
        digest = hashlib.sha256(self.path_of(self.exe_name).read_bytes()).hexdigest()
        return f"sha256:{digest}"

    def identifiers(self) -> set:
        digest = hashlib.sha256(self.path_of(self.exe_name).read_bytes()).hexdigest()
        return {
            f"sha256:{digest}",
            "build:1234abcd:%d" % self.path_of(self.exe_name).stat().st_size,
            "version:9.9.9+release.1",
            "version:9.9.9",
            "steam:999",
        }

    def label(self) -> str:
        return "9.9.9+release.1"


class ServerFakeInstall(FakeInstall):
    exe_name = "AssettoCorsaEVOServer.exe"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.game = self.root / "game"
        self.game.mkdir()
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.exe = self.game / "AssettoCorsaEVO.exe"
        self.exe.write_bytes(b"\x90" * 64 + FUNCTION + b"\x90" * 64)
        self.install = FakeInstall(self.game)
        self.store = storemod.Store(self.game, root=self.root / "state")
        self._original_guard = engine._require_mutation_allowed
        engine._require_mutation_allowed = lambda: None

    def tearDown(self):
        engine._require_mutation_allowed = self._original_guard
        self._tmp.cleanup()

    # helpers -------------------------------------------------------------
    def recipe(self, **kwargs):
        path = make_recipe(self.lib, kwargs.pop("rid", "test-patch"), **kwargs)
        return recipemod.load_recipe(path)

    def plan(self, recipe, state=None):
        return engine.plan_recipe(recipe, self.install, state)

    def apply(self, *recipes):
        plans = engine.plan_set(list(recipes), self.install, self.store.load())
        return engine.apply_plans(plans, self.store)


class PatternTests(unittest.TestCase):
    def test_wildcards_and_mask(self):
        pattern, mask = patterns.parse_pattern("48 83 ?? 28")
        self.assertEqual(pattern, bytes([0x48, 0x83, 0x00, 0x28]))
        self.assertEqual(mask, (True, True, False, True))

    def test_rejects_short_byte(self):
        with self.assertRaises(patterns.PatternError):
            patterns.parse_pattern("4 83")

    def test_rejects_all_wildcards(self):
        pattern, mask = patterns.parse_pattern("?? ??")
        with self.assertRaises(patterns.PatternError):
            patterns.find_all(b"\x00" * 8, pattern, mask)

    def test_find_all(self):
        data = b"\x00\x48\x83\xec\x28\x00\x48\x83\xec\x28"
        pattern, mask = patterns.parse_pattern("48 83 EC 28")
        self.assertEqual(patterns.find_all(data, pattern, mask), [1, 6])


class RecipeTests(Base):
    def test_bad_schema_rejected(self):
        path = make_recipe(self.lib, "x")
        raw = json.loads(path.read_text())
        raw["schema"] = 99
        path.write_text(json.dumps(raw))
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_two_locators_rejected(self):
        path = make_recipe(self.lib, "x", anchors=[ANCHOR], offset=16)
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_bad_hex_rejected(self):
        path = make_recipe(self.lib, "x", expect="zz")
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_duplicate_ids_rejected(self):
        make_recipe(self.lib, "same")
        make_recipe(self.lib / "second", "same")
        with self.assertRaises(recipemod.RecipeError):
            recipemod.discover(self.lib)

    def test_invalid_payload_padding_rejected(self):
        path = make_recipe(self.lib, "bad-pad", anchors=[ANCHOR], guards=GUARDS)
        folder = path.parent
        (folder / "new.bin").write_bytes(b"x")
        raw = json.loads(path.read_text())
        raw["changes"] = [
            {
                "kind": "payload",
                "container": "content.kspkg",
                "file": r"content\wall.mesh",
                "replace": "new.bin",
                "pad": "zeros",
            }
        ]
        path.write_text(json.dumps(raw))
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_preview_image_discovered_and_validated(self):
        path = make_recipe(self.lib, "previewed", anchors=[ANCHOR], guards=GUARDS)
        folder = path.parent
        (folder / "preview.png").write_bytes(b"image")
        recipe = recipemod.load_recipe(path)
        self.assertEqual(recipe.preview, "preview.png")
        self.assertEqual(recipe.preview_path, folder / "preview.png")

        raw = json.loads(path.read_text())
        (folder / "art").mkdir()
        (folder / "art" / "shot.webp").write_bytes(b"image")
        raw["preview"] = "art/shot.webp"
        path.write_text(json.dumps(raw))
        self.assertEqual(recipemod.load_recipe(path).preview, "art/shot.webp")

        for bad in ("missing.png", "../preview.png", "/abs.png", "preview.gif"):
            raw["preview"] = bad
            path.write_text(json.dumps(raw))
            with self.subTest(preview=bad), self.assertRaises(recipemod.RecipeError):
                recipemod.load_recipe(path)


class PlanTests(Base):
    def test_clean_resolution(self):
        plan = self.plan(self.recipe(anchors=[ANCHOR], guards=GUARDS))
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.describe_state(), "not applied")
        hit = plan.hits[0]
        self.assertEqual(self.exe.read_bytes()[hit.offset : hit.offset + 3], bytes.fromhex(EXPECT))

    def test_ambiguous_match_refused(self):
        self.exe.write_bytes(b"\x90" * 32 + FUNCTION + FUNCTION)
        plan = self.plan(self.recipe(anchors=[ANCHOR], guards=GUARDS))
        self.assertFalse(plan.ok)
        self.assertEqual(plan.hits[0].state, engine.AMBIGUOUS)

    def test_missing_signature_refused(self):
        self.exe.write_bytes(b"\x90" * 128)
        plan = self.plan(self.recipe(anchors=[ANCHOR], guards=GUARDS))
        self.assertEqual(plan.hits[0].state, engine.NOT_FOUND)
        self.assertFalse(plan.ok)

    def test_guard_prevents_wrong_function(self):
        self.exe.write_bytes(b"\x90" * 64 + FUNCTION)
        plan = self.plan(self.recipe(anchors=[ANCHOR], guards=["DE AD BE EF"]))
        self.assertEqual(plan.hits[0].state, engine.NOT_FOUND)

    def test_version_mismatch_is_refused(self):
        plan = self.plan(
            self.recipe(
                anchors=[ANCHOR], guards=GUARDS, compatibility=["version:0.0.0"]
            )
        )
        self.assertFalse(plan.ok)
        self.assertTrue(any("made for game version" in e for e in plan.errors))

    def test_version_match_is_accepted(self):
        plan = self.plan(
            self.recipe(
                anchors=[ANCHOR], guards=GUARDS, compatibility=["version:9.9.9"]
            )
        )
        self.assertTrue(plan.ok, plan.errors)

    def test_exact_hash_match_is_accepted(self):
        digest = hashlib.sha256(self.exe.read_bytes()).hexdigest()
        plan = self.plan(
            self.recipe(
                anchors=[ANCHOR], guards=GUARDS, compatibility=[f"sha256:{digest}"]
            )
        )
        self.assertTrue(plan.ok, plan.errors)

    def test_generic_applies_anywhere(self):
        plan = self.plan(
            self.recipe(anchors=[ANCHOR], guards=GUARDS, compatibility="generic")
        )
        self.assertTrue(plan.ok, plan.errors)

    def test_invalid_compatibility_rejected(self):
        path = make_recipe(self.lib, "x", compatibility=["0.10.1"])
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_foreign_patch_is_detected(self):
        data = bytearray(self.exe.read_bytes())
        offset = data.find(bytes.fromhex(EXPECT))
        data[offset : offset + 3] = bytes.fromhex(PATCH)
        self.exe.write_bytes(bytes(data))
        plan = self.plan(self.recipe(anchors=[ANCHOR], guards=GUARDS))
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.PATCHED)
        self.assertIn("no backup", plan.hits[0].detail)


class ParameterTests(Base):
    def make_param_recipe(self, **overrides):
        self.exe.write_bytes(b"\x90" * 16 + b"AAAA" + b"\x00" * 8 + b"\x90" * 16)
        raw = {
            "schema": 1,
            "id": "param-patch",
            "name": "parameter patch",
            "version": "1.0.0",
            "parameters": [
                {
                    "id": "value",
                    "label": "Value",
                    "type": "float",
                    "default": 1.5,
                    "min": -2.0,
                    "max": 3.0,
                    "step": 0.25,
                }
            ],
            "changes": [
                {
                    "kind": "bytes",
                    "file": "AssettoCorsaEVO.exe",
                    "anchors": ["41 41 41 41"],
                    "write_at": 4,
                    "expect": "00 00 00 00",
                    "patch": [{"param": "value", "as": "float32le"}],
                }
            ],
        }
        raw.update(overrides)
        folder = self.lib / raw["id"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return recipemod.load_recipe(path)

    def test_defaults_resolve_into_the_patch(self):
        recipe = self.make_param_recipe()
        self.assertEqual(recipe.values, {"value": 1.5})
        self.assertEqual(recipe.parameters[0].minimum, -2.0)
        self.assertEqual(recipe.changes[0].patch, struct.pack("<f", 1.5))

        custom = recipe.with_values({"value": 2.25})
        self.assertEqual(custom.values, {"value": 2.25})
        self.assertEqual(custom.changes[0].patch, struct.pack("<f", 2.25))
        # The loaded recipe is not mutated by a per-selection override.
        self.assertEqual(recipe.changes[0].patch, struct.pack("<f", 1.5))

    def test_custom_value_is_written_and_recorded(self):
        recipe = self.make_param_recipe().with_values({"value": 2.25})
        original = self.exe.read_bytes()
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(
            self.exe.read_bytes()[20:24], struct.pack("<f", 2.25)
        )
        entry = self.store.load()["patches"]["param-patch"]
        self.assertEqual(entry["parameters"], {"value": 2.25})

        plan = self.plan(recipe, entry)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.PATCHED)
        self.assertEqual(engine.revert_patch(self.store, "param-patch")["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), original)

    def test_bad_parameter_recipe_is_rejected(self):
        cases = [
            ({"default": 4.0}, "default must be between"),
            ({"min": 2.0, "max": 2.0}, "min must be less than max"),
            ({"type": "integer", "default": 1.5}, "whole number"),
            ({"step": 0}, "greater than zero"),
        ]
        base = {
            "id": "value",
            "label": "Value",
            "type": "float",
            "default": 1.5,
            "min": -2.0,
            "max": 3.0,
            "step": 0.25,
        }
        for change, message in cases:
            raw = dict(base)
            raw.update(change)
            with self.assertRaises(recipemod.RecipeError) as caught:
                self.make_param_recipe(parameters=[raw])
            self.assertIn(message, str(caught.exception))

    def test_override_validation_and_unknown_parameter(self):
        recipe = self.make_param_recipe()
        with self.assertRaises(recipemod.RecipeError):
            recipe.with_values({"nope": 1.0})
        with self.assertRaises(recipemod.RecipeError):
            recipe.with_values({"value": 9.0})
        with self.assertRaises(recipemod.RecipeError):
            recipe.with_values({"value": float("nan")})

    def test_segment_length_must_match_expect(self):
        good = self.make_param_recipe()
        raw = json.loads(good.path.read_text())
        raw["changes"][0]["expect"] = "00 00 00"
        good.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(good.path)

    def test_cli_overrides_are_applied_to_the_selection(self):
        from acpatches import cli

        recipe = self.make_param_recipe()
        selected = cli.apply_overrides([recipe], ["param-patch.value=2.25"])
        self.assertEqual(selected[0].values, {"value": 2.25})
        self.assertEqual(selected[0].id, recipe.id)
        with self.assertRaises(recipemod.RecipeError):
            cli.apply_overrides([recipe], ["param-patch.value"])
        with self.assertRaises(recipemod.RecipeError):
            cli.apply_overrides([recipe], ["other.value=1"])
        with self.assertRaises(recipemod.RecipeError):
            cli.apply_overrides([recipe], ["param-patch.nope=1"])

    def test_float64_parameter_round_trip(self):
        self.exe.write_bytes(b"\x90" * 16 + b"ABCDEFGH" + b"\x00" * 8 + b"\x90" * 16)
        raw = {
            "schema": 1,
            "id": "param64-patch",
            "name": "64-bit parameter patch",
            "version": "1.0.0",
            "parameters": [
                {
                    "id": "value",
                    "type": "float",
                    "default": 12.5,
                    "min": 1,
                    "max": 100,
                    "step": 0.5,
                }
            ],
            "changes": [
                {
                    "kind": "bytes",
                    "file": "AssettoCorsaEVO.exe",
                    "anchors": ["41 42 43 44 45 46 47 48"],
                    "write_at": 8,
                    "expect": "00 00 00 00 00 00 00 00",
                    "patch": [{"param": "value", "as": "float64le"}],
                }
            ],
        }
        folder = self.lib / raw["id"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        recipe = recipemod.load_recipe(path)
        self.assertEqual(recipe.changes[0].patch, struct.pack("<d", 12.5))
        recipe = recipe.with_values({"value": 25.75})
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(
            self.exe.read_bytes()[24:32], struct.pack("<d", 25.75)
        )
        self.assertEqual(
            engine.revert_patch(self.store, "param64-patch")["status"], "reverted"
        )

    def test_unknown_parameter_in_segment_is_rejected(self):
        good = self.make_param_recipe()
        raw = json.loads(good.path.read_text())
        raw["changes"][0]["patch"] = [{"param": "missing", "as": "float32le"}]
        good.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(good.path)


class VariantRecipeTests(Base):
    def make_variant_recipe(self, *, compat_a=None, compat_b=None, parameter=False):
        compat_a = compat_a or ["version:9.9.9+release.1"]
        compat_b = compat_b or ["version:8.8.8+release.2"]
        raw = {
            "schema": 2,
            "id": "variant-patch",
            "name": "Variant patch",
            "version": "1.0.0",
            "game": {
                "exe": "AssettoCorsaEVO.exe",
                "tested_with": compat_a + compat_b,
            },
            "variants": [
                {
                    "compatibility": compat_a,
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "region": ".text",
                            "anchors": [ANCHOR],
                            "expect": EXPECT,
                            "patch": PATCH,
                            "guards": GUARDS,
                        }
                    ],
                },
                {
                    "compatibility": compat_b,
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "region": ".text",
                            "anchors": [ANCHOR],
                            "expect": EXPECT,
                            "patch": "31 C0 C3",
                            "guards": GUARDS,
                        }
                    ],
                },
            ],
        }
        if parameter:
            raw["parameters"] = [
                {
                    "id": "value",
                    "label": "Value",
                    "type": "float",
                    "default": 1.5,
                    "min": -2.0,
                    "max": 3.0,
                    "step": 0.25,
                }
            ]
            for variant in raw["variants"]:
                change = variant["changes"][0]
                change["expect"] = "00 00 00 00"
                change["patch"] = [{"param": "value", "as": "float32le"}]
                change["anchors"] = ["41 41 41 41"]
                change["write_at"] = 4
                change["guards"] = []
        folder = self.lib / raw["id"]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return recipemod.load_recipe(path)

    def test_variants_load_and_derive_compatibility(self):
        recipe = self.make_variant_recipe()
        self.assertEqual(recipe.schema, 2)
        self.assertEqual(recipe.changes, [])
        self.assertEqual(
            recipe.game.compatibility,
            ["version:9.9.9+release.1", "version:8.8.8+release.2"],
        )
        self.assertEqual(len(recipe.variants), 2)
        selected, error = recipe.resolve_for({"version:9.9.9+release.1"})
        self.assertIsNone(error)
        self.assertEqual(selected.variants, [])
        self.assertEqual(selected.changes[0].patch, bytes.fromhex(PATCH))
        selected, error = recipe.resolve_for({"version:8.8.8+release.2"})
        self.assertIsNone(error)
        self.assertEqual(selected.changes[0].patch, bytes.fromhex("31 C0 C3"))
        _, error = recipe.resolve_for({"version:0.0.0"})
        self.assertIn("no variant", error)

    def test_overlapping_variant_builds_rejected(self):
        with self.assertRaises(recipemod.RecipeError) as caught:
            self.make_variant_recipe(
                compat_a=["version:9.9.9+release.1"],
                compat_b=["version:9.9.9+release.1"],
            )
        self.assertIn("already used", str(caught.exception))

    def test_variants_must_be_schema_2_and_match_game_compatibility(self):
        recipe = self.make_variant_recipe()
        raw = json.loads(recipe.path.read_text(encoding="utf-8"))
        raw["schema"] = 1
        recipe.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(recipemod.RecipeError) as caught:
            recipemod.load_recipe(recipe.path)
        self.assertIn("requires schema 2", str(caught.exception))

        raw["schema"] = 2
        raw["game"]["compatibility"] = ["version:9.9.9+release.1"]
        recipe.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(recipemod.RecipeError) as caught:
            recipemod.load_recipe(recipe.path)
        self.assertIn("must match the builds listed in variants", str(caught.exception))

    def test_variants_select_for_install_and_apply(self):
        recipe = self.make_variant_recipe()
        self.install.identifiers = lambda: {"version:9.9.9+release.1"}
        plan = self.plan(recipe)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].change.patch, bytes.fromhex(PATCH))

        self.install.identifiers = lambda: {"version:8.8.8+release.2"}
        plan = self.plan(recipe)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].change.patch, bytes.fromhex("31 C0 C3"))

        original = self.exe.read_bytes()
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertNotEqual(self.exe.read_bytes(), original)
        self.assertEqual(engine.revert_patch(self.store, recipe.id)["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), original)

    def test_variant_parameters_resolve_in_every_variant(self):
        recipe = self.make_variant_recipe(parameter=True)
        for variant in recipe.variants:
            self.assertEqual(
                variant.changes[0].patch, struct.pack("<f", 1.5)
            )
        custom = recipe.with_values({"value": 2.25})
        for variant in custom.variants:
            self.assertEqual(
                variant.changes[0].patch, struct.pack("<f", 2.25)
            )

    def test_variant_no_match_is_refused(self):
        recipe = self.make_variant_recipe(
            compat_a=["version:1.0.0"], compat_b=["version:2.0.0"]
        )
        plan = self.plan(recipe)
        self.assertFalse(plan.ok)
        self.assertTrue(any("made for game version" in e for e in plan.errors))


class UpdateTests(Base):
    def make_param_recipe(self, version: str = "1.0.0", *, reset_exe: bool = True):
        if reset_exe:
            self.exe.write_bytes(b"\x90" * 16 + b"AAAA" + b"\x00" * 8 + b"\x90" * 16)
        raw = {
            "schema": 1,
            "id": "param-patch",
            "name": "parameter patch",
            "version": version,
            "parameters": [
                {
                    "id": "value",
                    "label": "Value",
                    "type": "float",
                    "default": 1.5,
                    "min": -2.0,
                    "max": 3.0,
                    "step": 0.25,
                }
            ],
            "changes": [
                {
                    "kind": "bytes",
                    "file": "AssettoCorsaEVO.exe",
                    "anchors": ["41 41 41 41"],
                    "write_at": 4,
                    "expect": "00 00 00 00",
                    "patch": [{"param": "value", "as": "float32le"}],
                }
            ],
        }
        folder = self.lib / "param-patch"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return recipemod.load_recipe(path)

    def test_update_applied_patch_option_and_version(self):
        recipe = self.make_param_recipe()
        original = self.exe.read_bytes()
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(self.exe.read_bytes()[20:24], struct.pack("<f", 1.5))

        newer = self.make_param_recipe(version="1.1.0", reset_exe=False).with_values({"value": 2.25})
        result = engine.update_patch(self.store, newer, self.install)
        self.assertEqual(result["status"], "updated", result)
        self.assertEqual(result["detail"], "v1.1.0")
        self.assertEqual(self.exe.read_bytes()[20:24], struct.pack("<f", 2.25))
        entry = self.store.load()["patches"]["param-patch"]
        self.assertEqual(entry["version"], "1.1.0")
        self.assertEqual(entry["parameters"], {"value": 2.25})
        plan = self.plan(newer, entry)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.describe_state(), "applied")

        self.assertEqual(engine.revert_patch(self.store, "param-patch")["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), original)

    def test_update_skips_when_nothing_changed(self):
        recipe = self.make_param_recipe()
        self.apply(recipe)
        result = engine.update_patch(self.store, recipe, self.install)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["detail"], "already up to date")

    def test_update_same_version_with_new_options(self):
        recipe = self.make_param_recipe()
        original = self.exe.read_bytes()
        self.apply(recipe)
        newer = self.make_param_recipe(reset_exe=False).with_values({"value": -1.0})
        result = engine.update_patch(self.store, newer, self.install)
        self.assertEqual(result["status"], "updated", result)
        self.assertEqual(self.exe.read_bytes()[20:24], struct.pack("<f", -1.0))
        self.assertEqual(
            self.store.load()["patches"]["param-patch"]["parameters"], {"value": -1.0}
        )
        engine.revert_patch(self.store, "param-patch")
        self.assertEqual(self.exe.read_bytes(), original)

    def test_update_not_applied_is_skipped_and_dry_run_writes_nothing(self):
        recipe = self.make_param_recipe()
        original = self.exe.read_bytes()
        result = engine.update_patch(self.store, recipe, self.install)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.exe.read_bytes(), original)

        self.apply(recipe)
        patched = self.exe.read_bytes()
        newer = self.make_param_recipe(version="1.1.0", reset_exe=False).with_values(
            {"value": 2.25}
        )
        dry = engine.update_patch(self.store, newer, self.install, dry_run=True)
        self.assertEqual(dry["status"], "would update")
        self.assertEqual(self.exe.read_bytes(), patched)
        self.assertEqual(self.store.load()["patches"]["param-patch"]["version"], "1.0.0")

    def test_update_drops_stale_record_when_applied_bytes_changed(self):
        recipe = self.make_param_recipe()
        self.apply(recipe)
        data = bytearray(self.exe.read_bytes())
        data[20] ^= 0xFF
        self.exe.write_bytes(bytes(data))
        drifted = self.exe.read_bytes()

        newer = self.make_param_recipe(version="1.1.0", reset_exe=False).with_values({"value": 2.25})
        result = engine.update_patch(self.store, newer, self.install)
        self.assertEqual(result["status"], "skipped")
        self.assertIn("old record cleared", result["detail"])
        # Nothing was rewritten; the record of the vanished patch was forgotten.
        self.assertEqual(self.exe.read_bytes(), drifted)
        self.assertNotIn("param-patch", self.store.load()["patches"])

    def test_update_refuses_when_new_recipe_does_not_match_original(self):
        recipe = self.make_param_recipe()
        original = self.exe.read_bytes()
        self.apply(recipe)
        newer = self.make_param_recipe(version="1.1.0", reset_exe=False).with_values({"value": 2.25})
        raw = json.loads(newer.path.read_text())
        raw["changes"][0]["anchors"] = ["41 41 41 42"]  # cannot match original
        newer.path.write_text(json.dumps(raw), encoding="utf-8")
        newer = recipemod.load_recipe(newer.path)

        result = engine.update_patch(self.store, newer, self.install)
        self.assertEqual(result["status"], "refused")
        self.assertIn("no match", result["detail"])
        # Preflight failed, so the applied patch was left untouched.
        self.assertEqual(self.exe.read_bytes()[20:24], struct.pack("<f", 1.5))
        self.assertEqual(self.store.load()["patches"]["param-patch"]["version"], "1.0.0")
        self.assertEqual(engine.revert_patch(self.store, "param-patch")["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), original)

    def test_scanner_reports_outdated_applied_patch(self):
        from acpatches.gui import scanner

        recipe = self.make_param_recipe()
        self.apply(recipe)
        self.make_param_recipe(version="1.1.0", reset_exe=False)
        result = scanner.scan(self.lib, self.install, self.store)
        row = next(row for row in result.rows if row.id == "param-patch")
        self.assertEqual(row.kind, scanner.KIND_UPDATE)
        self.assertEqual(row.label, "Update available")
        self.assertTrue(row.outdated)
        self.assertTrue(row.revertible)
        self.assertFalse(row.actionable)
        self.assertEqual(row.applied_version, "1.0.0")
        self.assertIn("newer version v1.1.0 available", row.detail)


class ApplyTests(Base):
    def test_apply_then_revert_round_trip(self):
        original = self.exe.read_bytes()
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS)
        results = self.apply(recipe)
        self.assertEqual(results[0]["status"], "applied")

        patched = self.exe.read_bytes()
        self.assertNotEqual(patched, original)
        self.assertEqual(len(patched), len(original))

        # state records the original bytes, and status sees it as applied
        entry = self.store.load()["patches"][recipe.id]
        self.assertEqual(entry["status"], "applied")
        recorded = entry["files"][0]["changes"][0]
        self.assertEqual(recorded["orig"], EXPECT.replace(" ", "").lower())
        self.assertEqual([r["status"] for r in engine.status(self.store)], ["applied"])

        # re-planning consults state, not the (now unmatched) anchor
        replan = self.plan(recipe, self.store.load()["patches"][recipe.id])
        self.assertEqual(replan.describe_state(), "applied")
        self.assertEqual(self.apply(recipe)[0]["status"], "skipped")

        revert = engine.revert_patch(self.store, recipe.id)
        self.assertEqual(revert["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), original)
        self.assertEqual(self.store.load()["patches"], {})

    def test_two_changes_in_one_file_both_revert(self):
        payload = b"\x90" * 16 + b"AAAA" + b"\x90" * 16 + b"BBBB" + b"\x90" * 16
        self.exe.write_bytes(payload)
        folder = self.lib / "multi"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "multi",
                    "name": "two edits in one file",
                    "version": "1.0.0",
                    "game": {"exe": "AssettoCorsaEVO.exe"},
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "region": ".text",
                            "anchors": ["41 41 41 41"],
                            "write_at": 0,
                            "expect": "41 41",
                            "patch": "11 11",
                        },
                        {
                            "kind": "bytes",
                            "file": "AssettoCorsaEVO.exe",
                            "region": ".text",
                            "anchors": ["42 42 42 42"],
                            "write_at": 0,
                            "expect": "42 42",
                            "patch": "22 22",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        patched = self.exe.read_bytes()
        self.assertIn(b"\x11\x11", patched)
        self.assertIn(b"\x22\x22", patched)
        self.assertEqual(engine.revert_patch(self.store, "multi")["status"], "reverted")
        self.assertEqual(self.exe.read_bytes(), payload)

    def test_revert_refuses_foreign_change(self):
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS)
        self.apply(recipe)
        data = bytearray(self.exe.read_bytes())
        offset = data.find(bytes.fromhex(PATCH))
        data[offset] = 0x90
        self.exe.write_bytes(bytes(data))

        blocked = engine.revert_patch(self.store, recipe.id)
        self.assertEqual(blocked["status"], "refused")
        self.assertIn("changed by something else", blocked["detail"])

        forced = engine.revert_patch(self.store, recipe.id, force=True)
        self.assertEqual(forced["status"], "reverted")

    def test_revert_of_unknown_patch_is_noop(self):
        result = engine.revert_patch(self.store, "nope")
        self.assertEqual(result["status"], "skipped")

    def test_scanner_drops_stale_record_after_external_change(self):
        from acpatches.gui import scanner

        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS)
        original = self.exe.read_bytes()
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")

        # Another tool (or a Steam update) restored the executable behind our
        # back. The record is stale: the patch is no longer in the file, so it
        # can simply be applied again rather than being stuck.
        self.exe.write_bytes(original)
        result = scanner.scan(self.lib, self.install, self.store)
        self.assertIn(recipe.id, result.dropped)
        self.assertEqual(result.rows[0].kind, scanner.KIND_APPLICABLE)
        self.assertNotIn(recipe.id, self.store.load()["patches"])
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")

        # Or the executable disappeared entirely.
        self.exe.unlink()
        result = scanner.scan(self.lib, self.install, self.store)
        self.assertNotIn(recipe.id, self.store.load()["patches"])
        self.assertEqual(result.rows[0].kind, scanner.KIND_UNRESOLVED)

    def test_scanner_drops_record_when_game_update_needs_updated_recipe(self):
        from acpatches.gui import scanner

        old = self.recipe(
            anchors=[ANCHOR], guards=GUARDS, compatibility=["version:9.9.9+release.1"]
        )
        original = self.exe.read_bytes()
        self.assertEqual(self.apply(old)[0]["status"], "applied")

        # Game update: same build bytes here for the test, new version identity.
        self.exe.write_bytes(original)
        self.install.identifiers = lambda: {"version:9.9.9+release.2"}
        self.install.label = lambda: "9.9.9+release.2"

        # Before the recipe is updated it resolves as another game version,
        # not as a stuck applied patch.
        blocked = scanner.scan(self.lib, self.install, self.store)
        self.assertIn("test-patch", blocked.dropped)
        self.assertEqual(blocked.rows[0].kind, scanner.KIND_INCOMPATIBLE)
        self.assertIn("old record cleared", blocked.rows[0].detail)

        # A recipe updated for the new game version applies fresh.
        updated = self.recipe(
            anchors=[ANCHOR],
            guards=GUARDS,
            compatibility=["version:9.9.9+release.2"],
            version="1.1.0",
        )
        result = scanner.scan(self.lib, self.install, self.store)
        self.assertEqual(result.rows[0].kind, scanner.KIND_APPLICABLE)
        self.assertEqual(self.apply(updated)[0]["status"], "applied")

    def test_dry_run_writes_nothing(self):
        original = self.exe.read_bytes()
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS)
        plans = engine.plan_set([recipe], self.install, self.store.load())
        results = engine.apply_plans(plans, self.store, dry_run=True)
        self.assertEqual(results[0]["status"], "would apply")
        self.assertEqual(self.exe.read_bytes(), original)
        self.assertEqual(self.store.load()["patches"], {})

    def test_whole_file_change_and_revert(self):
        target = self.game / "system" / "settings.ini"
        target.parent.mkdir()
        target.write_bytes(b"original\n")
        folder = self.lib / "filepatch"
        (folder / "files").mkdir(parents=True)
        (folder / "files" / "settings.ini").write_bytes(b"patched\n")
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "filepatch",
                    "name": "file patch",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "file",
                            "target": "system/settings.ini",
                            "replace": "files/settings.ini",
                            "sha256_before": hashlib.sha256(b"original\n").hexdigest(),
                        }
                    ],
                }
            )
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(target.read_bytes(), b"patched\n")
        self.assertEqual(engine.revert_patch(self.store, "filepatch")["status"], "reverted")
        self.assertEqual(target.read_bytes(), b"original\n")

    def test_file_change_refuses_unexpected_content(self):
        target = self.game / "thing.bin"
        target.write_bytes(b"something else\n")
        folder = self.lib / "filepatch2"
        (folder / "files").mkdir(parents=True)
        (folder / "files" / "thing.bin").write_bytes(b"patched\n")
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "filepatch2",
                    "name": "file patch",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "file",
                            "target": "thing.bin",
                            "replace": "files/thing.bin",
                            "sha256_before": hashlib.sha256(b"expected\n").hexdigest(),
                        }
                    ],
                }
            )
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        plan = self.plan(recipe)
        self.assertFalse(plan.ok)
        self.assertEqual(target.read_bytes(), b"something else\n")


class SelectionTests(Base):
    def test_overlapping_patches_refused(self):
        first = self.recipe(rid="a", anchors=[ANCHOR], guards=GUARDS, patch="32 C0 C3")
        second = self.recipe(rid="b", anchors=[ANCHOR], guards=GUARDS, patch="31 C0 C3")
        plans = engine.plan_set([first, second], self.install, self.store.load())
        self.assertFalse(any(p.ok for p in plans))
        self.assertTrue(any("overlaps" in e for p in plans for e in p.errors))

    def test_missing_requirement_refused(self):
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS, requires=["base-pack"])
        plans = engine.plan_set([recipe], self.install, self.store.load())
        self.assertFalse(plans[0].ok)
        self.assertIn("requires patch", plans[0].errors[0])

    def test_applied_requirement_satisfies_dependency(self):
        base = self.recipe(rid="base", anchors=[ANCHOR], guards=GUARDS)
        self.apply(base)
        dependent = self.recipe(
            rid="dependent", anchors=[ANCHOR], guards=GUARDS, requires=["base"]
        )
        plans = engine.plan_set([dependent], self.install, self.store.load())
        self.assertTrue(plans[0].ok, plans[0].errors)


class StoreTests(Base):
    def test_state_is_atomic_and_keyed_per_install(self):
        other = storemod.Store(self.root / "elsewhere", root=self.root / "state")
        self.assertNotEqual(self.store.directory, other.directory)

    def test_corrupt_state_is_reported(self):
        self.store.directory.mkdir(parents=True, exist_ok=True)
        self.store.state_path.write_text("{not json")
        with self.assertRaises(RuntimeError):
            self.store.load()


class ArbitraryFileTests(Base):
    """`bytes` changes are not special-cased for the executable."""

    def test_plain_text_file_round_trip(self):
        target = self.game / "system" / "settings.ini"
        target.parent.mkdir()
        target.write_bytes(b"max_distance = 120\n")
        folder = self.lib / "ini-patch"
        folder.mkdir()
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "ini-patch",
                    "name": "ini patch",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": "system/settings.ini",
                            "anchors": ["6D 61 78 5F 64 69 73 74 61 6E 63 65 20 3D 20"],
                            "write_at": 15,
                            "expect": "31 32 30",
                            "patch": "32 34 30",
                        }
                    ],
                }
            )
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        plan = engine.plan_recipe(recipe, self.install)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(target.read_bytes(), b"max_distance = 240\n")
        self.assertEqual(engine.revert_patch(self.store, "ini-patch")["status"], "reverted")
        self.assertEqual(target.read_bytes(), b"max_distance = 120\n")

    def test_missing_target_file_is_refused(self):
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS, target_file="nope.bin")
        plan = engine.plan_recipe(recipe, self.install)
        self.assertFalse(plan.ok)
        self.assertIn("not found", plan.errors[0])


class LoosePatchTests(Base):
    def make_loose(
        self,
        rid: str,
        target: str,
        content: bytes,
        *,
        version: str = "1.0.0",
        requires: list[str] | None = None,
        replace: str = "files/payload.bin",
    ):
        folder = self.lib / rid
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / replace
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
        raw = {
            "schema": 1,
            "id": rid,
            "name": rid,
            "version": version,
            "changes": [
                {
                    "kind": "loose",
                    "target": target,
                    "replace": replace,
                }
            ],
        }
        if requires:
            raw["requires"] = requires
        (folder / "recipe.json").write_text(json.dumps(raw), encoding="utf-8")
        return recipemod.load_recipe(folder / "recipe.json")

    def test_recipe_validates_loose_source(self):
        folder = self.lib / "bad"
        folder.mkdir()
        raw = {
            "schema": 1,
            "id": "bad",
            "name": "bad",
            "version": "1.0.0",
            "changes": [
                {"kind": "loose", "target": "uiresources/x.txt", "replace": "missing.txt"}
            ],
        }
        path = folder / "recipe.json"
        path.write_text(json.dumps(raw))
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)
        raw["changes"][0]["replace"] = "../escape.txt"
        (self.lib / "escape.txt").write_bytes(b"x")
        path.write_text(json.dumps(raw))
        with self.assertRaises(recipemod.RecipeError):
            recipemod.load_recipe(path)

    def test_loose_apply_and_revert_round_trip(self):
        recipe = self.make_loose("loose", "uiresources/override.txt", b"hello")
        plan = self.plan(recipe)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.CLEAN)
        dry = engine.apply_plans(
            engine.plan_set([recipe], self.install, self.store.load()),
            self.store,
            dry_run=True,
        )
        self.assertEqual(dry[0]["status"], "would apply")
        self.assertFalse((self.game / "uiresources" / "override.txt").exists())

        result = self.apply(recipe)
        self.assertEqual(result[0]["status"], "applied")
        loose = self.game / "uiresources" / "override.txt"
        self.assertEqual(loose.read_bytes(), b"hello")
        self.assertEqual(engine.status(self.store)[0]["status"], "applied")
        entry = self.store.load()["patches"]["loose"]["files"][0]
        self.assertEqual(entry["kind"], "loose")

        self.assertEqual(engine.revert_patch(self.store, "loose")["status"], "reverted")
        self.assertFalse(loose.exists())
        self.assertFalse((self.game / "uiresources").exists())

    def test_existing_different_loose_file_is_refused(self):
        target = self.game / "uiresources" / "override.txt"
        target.parent.mkdir()
        target.write_bytes(b"someone else's file")
        recipe = self.make_loose("loose", "uiresources/override.txt", b"hello")
        plan = self.plan(recipe)
        self.assertFalse(plan.ok)
        self.assertEqual(plan.hits[0].state, engine.NOT_FOUND)
        self.assertIn("already exists", " ".join(plan.errors))
        self.assertEqual(target.read_bytes(), b"someone else's file")

    def test_changed_loose_file_refuses_revert_until_forced(self):
        recipe = self.make_loose("loose", "override.txt", b"hello")
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        target = self.game / "override.txt"
        target.write_bytes(b"changed")
        refused = engine.revert_patch(self.store, "loose")
        self.assertEqual(refused["status"], "refused")
        self.assertTrue(target.exists())
        forced = engine.revert_patch(self.store, "loose", force=True)
        self.assertEqual(forced["status"], "reverted")
        self.assertFalse(target.exists())

    def test_missing_loose_file_still_clears_state(self):
        recipe = self.make_loose("loose", "override.txt", b"hello")
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        (self.game / "override.txt").unlink()
        self.assertEqual(engine.revert_patch(self.store, "loose")["status"], "reverted")
        self.assertNotIn("loose", self.store.load()["patches"])

    def test_loose_patch_requires_dependency(self):
        recipe = self.make_loose(
            "loose", "override.txt", b"hello", requires=["prefer-loose-overrides"]
        )
        plans = engine.plan_set([recipe], self.install, self.store.load())
        self.assertFalse(plans[0].ok)
        self.assertIn("requires patch", plans[0].errors[0])

    def test_update_loose_patch_replaces_content_and_reverts(self):
        first = self.make_loose("loose", "uiresources/override.txt", b"one", version="1.0.0")
        self.assertEqual(self.apply(first)[0]["status"], "applied")
        second = self.make_loose("loose", "uiresources/override.txt", b"two", version="1.1.0")
        result = engine.update_patch(self.store, second, install=self.install)
        self.assertEqual(result["status"], "updated")
        self.assertEqual((self.game / "uiresources" / "override.txt").read_bytes(), b"two")
        self.assertEqual(self.store.load()["patches"]["loose"]["version"], "1.1.0")
        self.assertEqual(engine.revert_patch(self.store, "loose")["status"], "reverted")
        self.assertFalse((self.game / "uiresources" / "override.txt").exists())

    def make_byte_edit(self, rid, target, anchor, expect, patch, requires):
        folder = self.lib / rid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": rid,
                    "name": rid,
                    "version": "1.0.0",
                    "requires": requires,
                    "changes": [
                        {
                            "kind": "bytes",
                            "file": target,
                            "anchors": [anchor],
                            "expect": expect,
                            "patch": patch,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return recipemod.load_recipe(folder / "recipe.json")

    def make_file_replace(self, rid, target, content, requires):
        folder = self.lib / rid
        files = folder / "files"
        files.mkdir(parents=True, exist_ok=True)
        (files / "new.bin").write_bytes(content)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": rid,
                    "name": rid,
                    "version": "1.0.0",
                    "requires": requires,
                    "changes": [
                        {"kind": "file", "target": target, "replace": "files/new.bin"}
                    ],
                }
            ),
            encoding="utf-8",
        )
        return recipemod.load_recipe(folder / "recipe.json")

    def test_dependent_patch_can_edit_loose_file(self):
        base = self.make_loose(
            "base", "uiresources/test.txt", b"ALPHA BETA GAMMA"
        )
        edit = self.make_byte_edit(
            "edit",
            "uiresources/test.txt",
            "42 45 54 41",
            "42 45 54 41",
            "42 4F 54 41",
            ["base"],
        )
        plans = engine.plan_set([edit, base], self.install, self.store.load())
        self.assertEqual([plan.recipe.id for plan in plans], ["base", "edit"])
        self.assertTrue(all(plan.ok for plan in plans), [plan.errors for plan in plans])
        results = engine.apply_plans(plans, self.store)
        self.assertEqual({r["id"]: r["status"] for r in results}, {"base": "applied", "edit": "applied"})
        target = self.game / "uiresources" / "test.txt"
        self.assertEqual(target.read_bytes(), b"ALPHA BOTA GAMMA")
        self.assertEqual(
            {row["id"]: row["status"] for row in engine.status(self.store)},
            {"base": "applied", "edit": "applied"},
        )
        _, dropped = engine.reconcile_state(self.store)
        self.assertEqual(dropped, {})
        refused = engine.revert_patch(self.store, "base")
        self.assertEqual(refused["status"], "refused")
        self.assertIn("revert them first", refused["detail"])
        self.assertEqual(engine.revert_patch(self.store, "edit")["status"], "reverted")
        self.assertEqual(target.read_bytes(), b"ALPHA BETA GAMMA")
        self.assertEqual(engine.revert_patch(self.store, "base")["status"], "reverted")
        self.assertFalse(target.exists())

    def test_dependent_patch_can_replace_loose_file(self):
        base = self.make_loose("base", "uiresources/test.txt", b"old")
        replace = self.make_file_replace(
            "replace", "uiresources/test.txt", b"new content", ["base"]
        )
        plans = engine.plan_set([replace, base], self.install, self.store.load())
        self.assertTrue(all(plan.ok for plan in plans), [plan.errors for plan in plans])
        engine.apply_plans(plans, self.store)
        target = self.game / "uiresources" / "test.txt"
        self.assertEqual(target.read_bytes(), b"new content")
        self.assertEqual(
            {row["id"]: row["status"] for row in engine.status(self.store)},
            {"base": "applied", "replace": "applied"},
        )
        _, dropped = engine.reconcile_state(self.store)
        self.assertEqual(dropped, {})
        self.assertEqual(engine.revert_patch(self.store, "replace")["status"], "reverted")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(engine.revert_patch(self.store, "base")["status"], "reverted")
        self.assertFalse(target.exists())

    def test_modifying_loose_file_without_dependency_refused(self):
        base = self.make_loose("base", "uiresources/test.txt", b"ALPHA BETA")
        edit = self.make_byte_edit(
            "edit",
            "uiresources/test.txt",
            "42 45 54 41",
            "42 45 54 41",
            "42 4F 54 41",
            [],
        )
        plans = engine.plan_set([base, edit], self.install, self.store.load())
        edit_plan = next(plan for plan in plans if plan.recipe.id == "edit")
        self.assertFalse(edit_plan.ok)
        self.assertIn("add a dependency", " ".join(edit_plan.errors))

    def test_two_patches_writing_same_loose_file_refused(self):
        first = self.make_loose("a", "uiresources/same.txt", b"a")
        second = self.make_loose("b", "uiresources/same.txt", b"b")
        plans = engine.plan_set([first, second], self.install, self.store.load())
        self.assertFalse(any(plan.ok for plan in plans))
        self.assertTrue(
            any("both write the loose file" in error for plan in plans for error in plan.errors)
        )

    def test_two_selected_loose_patches_same_content_conflict(self):
        target = self.game / "uiresources" / "same.txt"
        target.parent.mkdir()
        target.write_bytes(b"same")
        first = self.make_loose("a", "uiresources/same.txt", b"same")
        second = self.make_loose("b", "uiresources/same.txt", b"same")
        plans = engine.plan_set([first, second], self.install, self.store.load())
        self.assertFalse(any(plan.ok for plan in plans))
        self.assertTrue(
            any("both write the loose file" in error for plan in plans for error in plan.errors)
        )

    def test_preexisting_matching_loose_file_is_preserved(self):
        from acpatches.gui import scanner

        target = self.game / "uiresources" / "override.txt"
        target.parent.mkdir()
        target.write_bytes(b"hello")
        recipe = self.make_loose("loose", "uiresources/override.txt", b"hello")
        raw = json.loads(recipe.path.read_text(encoding="utf-8"))
        raw["changes"].append(
            {
                "kind": "bytes",
                "file": "AssettoCorsaEVO.exe",
                "anchors": [ANCHOR],
                "expect": EXPECT,
                "patch": PATCH,
                "guards": GUARDS,
                "guard_window": 128,
            }
        )
        recipe.path.write_text(json.dumps(raw), encoding="utf-8")
        recipe = recipemod.load_recipe(recipe.path)
        plan = self.plan(recipe)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.PATCHED)
        self.assertTrue(plan.hits[0].preexisting)
        self.assertEqual(plan.describe_state(), "not applied")
        scanned = scanner.scan(self.lib, self.install, self.store)
        self.assertEqual(scanned.rows[0].kind, scanner.KIND_APPLICABLE)
        self.assertIn("loose file already present", scanned.rows[0].detail)

        original_exe = self.exe.read_bytes()
        self.assertEqual(self.apply(recipe)[0]["status"], "applied")
        self.assertEqual(target.read_bytes(), b"hello")
        entry = self.store.load()["patches"]["loose"]["files"][0]
        self.assertTrue(entry["preexisting"])
        self.assertEqual(engine.status(self.store)[0]["status"], "applied")

        self.assertEqual(engine.revert_patch(self.store, "loose")["status"], "reverted")
        self.assertEqual(target.read_bytes(), b"hello")
        self.assertEqual(self.exe.read_bytes(), original_exe)

    def test_second_loose_patch_cannot_take_over_applied_file(self):
        first = self.make_loose("a", "uiresources/same.txt", b"same")
        second = self.make_loose("b", "uiresources/same.txt", b"same")
        self.assertEqual(self.apply(first)[0]["status"], "applied")
        plans = engine.plan_set([second], self.install, self.store.load())
        self.assertFalse(plans[0].ok)
        self.assertTrue(
            any("already provided by applied patch" in error for error in plans[0].errors)
        )

    def test_shared_preexisting_loose_file_both_ready_and_conflict(self):
        from acpatches.gui import scanner

        target = self.game / "uiresources" / "shared.txt"
        target.parent.mkdir()
        target.write_bytes(b"same")
        (self.game / "a.ini").write_bytes(b"AAAA")
        (self.game / "b.ini").write_bytes(b"BBBB")
        first = self.make_loose("a", "uiresources/shared.txt", b"same")
        second = self.make_loose("b", "uiresources/shared.txt", b"same")
        for recipe, name, before, after in (
            (first, "a.ini", "41 41 41 41", "42 41 41 41"),
            (second, "b.ini", "42 42 42 42", "43 42 42 42"),
        ):
            raw = json.loads(recipe.path.read_text(encoding="utf-8"))
            raw["changes"].append(
                {
                    "kind": "bytes",
                    "file": name,
                    "anchors": [before],
                    "expect": before,
                    "patch": after,
                }
            )
            recipe.path.write_text(json.dumps(raw), encoding="utf-8")
        first = recipemod.load_recipe(first.path)
        second = recipemod.load_recipe(second.path)
        scanned = scanner.scan(self.lib, self.install, self.store)
        self.assertEqual([row.kind for row in scanned.rows], [scanner.KIND_APPLICABLE] * 2)
        self.assertTrue(
            all("loose file already present" in row.detail for row in scanned.rows)
        )
        plans = engine.plan_set([first, second], self.install, self.store.load())
        self.assertFalse(any(plan.ok for plan in plans))
        self.assertTrue(
            all(
                any("both write the loose file" in error for error in plan.errors)
                for plan in plans
            )
        )


class DedicatedServerTests(Base):
    """Recipes can target the dedicated server without affecting the game."""

    def _server_recipe(self, rid="server-patch", **kwargs):
        kwargs.setdefault("target_file", "AssettoCorsaEVOServer.exe")
        kwargs.setdefault("exe", "AssettoCorsaEVOServer.exe")
        return self.recipe(rid=rid, **kwargs)

    def _server_install(self):
        directory = self.root / "server"
        directory.mkdir()
        (directory / "AssettoCorsaEVOServer.exe").write_bytes(
            b"\x90" * 64 + FUNCTION + b"\x90" * 64
        )
        install = ServerFakeInstall(directory)
        store = storemod.Store(directory, root=self.root / "state")
        return install, store

    def test_recipes_default_to_the_game(self):
        recipe = self.recipe(anchors=[ANCHOR], guards=GUARDS)
        self.assertEqual(recipe.target, "game")
        server = self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        self.assertEqual(server.target, "server")

    def test_server_recipe_is_unavailable_without_server_install(self):
        from acpatches.gui import scanner

        self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        result = scanner.scan(self.lib, self.install, self.store)
        row = next(row for row in result.rows if row.id == "server-patch")
        self.assertEqual(row.kind, scanner.KIND_UNAVAILABLE)
        self.assertEqual(row.target, "server")
        self.assertIn("Dedicated server not installed", row.detail)
        self.assertFalse(row.selectable)
        self.assertFalse(row.actionable)
        self.assertEqual(row.label, "Unavailable")
        self.assertIsNone(result.server_dir)
        self.assertEqual(result.server_build, "")

    def test_game_patch_still_available_when_server_is_missing(self):
        from acpatches.gui import scanner

        self.recipe(rid="game-patch", anchors=[ANCHOR], guards=GUARDS)
        self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        result = scanner.scan(self.lib, self.install, self.store)
        by_id = {row.id: row for row in result.rows}
        self.assertEqual(by_id["game-patch"].kind, scanner.KIND_APPLICABLE)
        self.assertEqual(by_id["game-patch"].target, "game")
        self.assertEqual(by_id["server-patch"].kind, scanner.KIND_UNAVAILABLE)

    def test_server_recipe_scans_applies_and_reverts_on_server(self):
        from acpatches.gui import scanner

        server_install, server_store = self._server_install()
        server_exe = server_install.path_of("AssettoCorsaEVOServer.exe")
        original = server_exe.read_bytes()
        game_original = self.exe.read_bytes()
        recipe = self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        result = scanner.scan(
            self.lib,
            self.install,
            self.store,
            server_install=server_install,
            server_store=server_store,
        )
        row = next(row for row in result.rows if row.id == "server-patch")
        self.assertEqual(row.kind, scanner.KIND_APPLICABLE)
        self.assertEqual(row.target, "server")
        self.assertEqual(result.server_dir, str(server_install.directory))

        plans = engine.plan_set([recipe], server_install, server_store.load())
        self.assertEqual(engine.apply_plans(plans, server_store)[0]["status"], "applied")
        self.assertNotEqual(server_exe.read_bytes(), original)
        self.assertEqual(self.exe.read_bytes(), game_original)
        self.assertEqual(engine.status(server_store)[0]["status"], "applied")
        self.assertEqual(engine.revert_patch(server_store, "server-patch")["status"], "reverted")
        self.assertEqual(server_exe.read_bytes(), original)

    def test_server_recipe_resolves_when_game_is_missing(self):
        from acpatches.gui import scanner

        server_install, server_store = self._server_install()
        self.recipe(rid="game-patch", anchors=[ANCHOR], guards=GUARDS)
        self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        result = scanner.scan(
            self.lib,
            None,
            None,
            server_install=server_install,
            server_store=server_store,
        )
        by_id = {row.id: row for row in result.rows}
        self.assertEqual(by_id["game-patch"].kind, scanner.KIND_UNAVAILABLE)
        self.assertEqual(by_id["server-patch"].kind, scanner.KIND_APPLICABLE)
        self.assertEqual(by_id["server-patch"].target, "server")

    def test_server_recipe_is_refused_on_game_install(self):
        recipe = self._server_recipe(anchors=[ANCHOR], guards=GUARDS)
        plan = engine.plan_recipe(recipe, self.install)
        self.assertFalse(plan.ok)
        self.assertTrue(
            any("targets 'AssettoCorsaEVOServer.exe'" in error for error in plan.errors)
        )


class TargetDetectionTests(unittest.TestCase):
    def test_exe_mapping_and_specs(self):
        from acpatches import target

        self.assertEqual(target.target_for_exe("AssettoCorsaEVO.exe"), target.GAME)
        self.assertEqual(
            target.target_for_exe("assettocorsaevoserver.EXE"), target.SERVER
        )
        self.assertEqual(target.target_spec(target.GAME).appid, "3058630")
        self.assertEqual(target.target_spec(target.SERVER).appid, "4564210")
        self.assertEqual(target.target_spec(target.SERVER).dir_flag, "--server-dir")

    def test_finds_server_dir_without_game_dir(self):
        from acpatches import target

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            server = root / "steamapps" / "common" / target.SERVER_DIR_NAME
            server.mkdir(parents=True)
            (server / target.SERVER_EXE_NAME).write_bytes(b"MZ")
            with mock.patch.object(target, "_steam_root", return_value=root):
                self.assertEqual(target.find_server_dir(), server)
                self.assertIsNone(target.find_game_dir())

    def test_server_install_reads_the_server_manifest(self):
        from acpatches import target
        from test_verify import make_exe

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            server = root / "steamapps" / "common" / target.SERVER_DIR_NAME
            server.mkdir(parents=True)
            (server / target.SERVER_EXE_NAME).write_bytes(
                make_exe(b"\x90" * 16, "0.10.2+release.122")
            )
            steamapps = root / "steamapps"
            (steamapps / "appmanifest_3058630.acf").write_text(
                '"buildid" "27449094"\n', encoding="utf-8"
            )
            (steamapps / "appmanifest_4564210.acf").write_text(
                '"buildid" "27449200"\n', encoding="utf-8"
            )
            install = target.Install(server, target=target.SERVER)
            self.assertEqual(install.target, target.SERVER)
            self.assertEqual(install.steam_buildid(), "27449200")
            self.assertIn("steam:27449200", install.identifiers())
            self.assertNotIn("steam:27449094", install.identifiers())


class RunningProcessTests(unittest.TestCase):
    def test_empty_name_is_not_running(self):
        from acpatches import target

        self.assertFalse(target.is_running(""))

    def test_non_windows_never_reports_running(self):
        from acpatches import target

        with mock.patch.object(target.sys, "platform", "linux"):
            self.assertFalse(target.is_running())

    def test_matches_name_case_insensitively(self):
        from acpatches import target

        with mock.patch.object(target.sys, "platform", "win32"), mock.patch.object(
            target, "_running_executable_names", return_value={"assettocorsaevo.exe"}
        ):
            self.assertTrue(target.is_running("AssettoCorsaEVO.exe"))
            self.assertFalse(target.is_running("Other.exe"))

    def test_snapshot_failure_is_not_running(self):
        from acpatches import target

        with mock.patch.object(target.sys, "platform", "win32"), mock.patch.object(
            target, "_running_executable_names", side_effect=OSError("no snapshot")
        ):
            self.assertFalse(target.is_running())

    @unittest.skipUnless(sys.platform == "win32", "Windows process snapshot")
    def test_sees_current_process_and_absent_process(self):
        from acpatches import target

        own_name = pathlib.Path(sys.executable).name
        self.assertTrue(target.is_running(own_name.upper()))
        self.assertFalse(target.is_running("definitely-not-running-xyz.exe"))


class VersionStringTests(unittest.TestCase):
    @staticmethod
    def version_for(data: bytes):
        from types import SimpleNamespace

        from acpatches import target

        install = target.Install.__new__(target.Install)
        install._pe = SimpleNamespace(data=data)
        return install.version()

    def test_reads_the_single_version_string(self):
        data = b"prefix" + b"0.10.1+release.112" + b"suffix"
        self.assertEqual(self.version_for(data), "0.10.1+release.112")

    def test_ignores_markers_without_a_version(self):
        data = b"+release. junk 1.2.3+release.42 more +release."
        self.assertEqual(self.version_for(data), "1.2.3+release.42")

    def test_multiple_versions_are_ambiguous(self):
        data = b"0.10.1+release.112\x001.2.3+release.42"
        self.assertIsNone(self.version_for(data))

    def test_missing_or_truncated_version_is_none(self):
        for data in (b"", b"0.10.1", b"0.10.1+release.", b"1.2.3+release"):
            with self.subTest(data=data):
                self.assertIsNone(self.version_for(data))

    def test_version_at_file_start_and_near_end(self):
        self.assertEqual(
            self.version_for(b"1.2.3+release.45"), "1.2.3+release.45"
        )
        self.assertEqual(
            self.version_for(b"x" * 50 + b"1.2.3+release.45"), "1.2.3+release.45"
        )


class UnicodePathTests(unittest.TestCase):
    def test_scan_apply_and_revert_in_unicode_folders(self):
        from acpatches.gui import scanner

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "café 世界"
            game = root / "Juego" / "Assetto Corsa EVO"
            game.mkdir(parents=True)
            exe = game / "AssettoCorsaEVO.exe"
            original = b"\x90" * 64 + FUNCTION + b"\x90" * 64
            exe.write_bytes(original)
            lib = root / "recetas ñ"
            make_recipe(lib, "unicode-patch", anchors=[ANCHOR], guards=GUARDS)
            recipe = recipemod.load_recipe(lib / "unicode-patch" / "recipe.json")
            install = FakeInstall(game)
            store = storemod.Store(game, root=root / "estado")

            result = scanner.scan(lib, install, store)
            self.assertEqual(len(result.rows), 1)
            self.assertEqual(result.rows[0].kind, scanner.KIND_APPLICABLE)

            guard = engine._require_mutation_allowed
            engine._require_mutation_allowed = lambda: None
            try:
                plans = engine.plan_set([recipe], install, store.load())
                results = engine.apply_plans(plans, store)
                self.assertEqual(results[0]["status"], "applied")
                self.assertEqual(engine.status(store)[0]["status"], "applied")
                self.assertEqual(engine.revert_patch(store, "unicode-patch")["status"], "reverted")
            finally:
                engine._require_mutation_allowed = guard
            self.assertEqual(exe.read_bytes(), original)


class RealExecutableTests(unittest.TestCase):
    """Read-only checks against the real game, when it is installed."""

    def setUp(self):
        from acpatches import target

        directory = target.find_game_dir()
        if directory is None:
            self.skipTest("Assetto Corsa EVO is not installed")
        self.install = target.Install(directory)

    def test_shipped_recipe_resolves(self):
        from acpatches import recipe as recipemod
        from acpatches import store as storemod
        from acpatches import target

        path = pathlib.Path(__file__).resolve().parents[1] / "patches"
        found = recipemod.discover(path)
        installs = {target.GAME: self.install}
        server_dir = target.find_server_dir()
        if server_dir is not None:
            installs[target.SERVER] = target.Install(server_dir, target=target.SERVER)
        for recipe in found:
            install = installs.get(recipe.target)
            if install is None:
                continue
            store = storemod.Store(install.directory)
            state = store.load().get("patches", {})
            entry = state.get(recipe.id)
            if entry and entry.get("version") != recipe.version:
                # An applied patch recorded from an older recipe version is
                # checked against the reconstructed pre-patch content; that is
                # also what an in-place update uses.
                plan = engine.plan_update(recipe, install, entry, store)
            else:
                # A patch this tool already applied resolves through its recorded
                # state; everything else must resolve against the bytes on disk.
                plan = engine.plan_recipe(recipe, install, entry)
            # clean (unpatched) or patched (already applied, by us or another
            # tool) are both acceptable; unresolved or ambiguous are not.
            if recipe.deprecated and entry is None:
                self.assertTrue(
                    any("deprecated" in error for error in plan.errors),
                    f"{recipe.id}: {plan.errors}",
                )
            else:
                self.assertTrue(plan.ok, f"{recipe.id}: {plan.errors}")
            for hit in plan.hits:
                self.assertIn(hit.state, (engine.CLEAN, engine.PATCHED), hit.detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
