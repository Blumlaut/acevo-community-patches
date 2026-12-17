"""Tests for verifying recipe updates against two game builds."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import struct
import tempfile
import unittest

from acpatches import verify

HAS_CAPSTONE = importlib.util.find_spec("capstone") is not None

OLD_VERSION = "0.10.1+release.112"
NEW_VERSION = "0.10.2+release.122"
OLD_HELPER = "53 B8 01 00 00 00 83 C0 02 5B C3"
NEW_HELPER = "53 B8 03 00 00 00 83 C0 04 5B C3"
WRONG_HELPER = "55 31 C0 FF C0 5D C3"
SITE_RVA = 0x1080
OLD_HELPER_RVA = 0x1200
NEW_HELPER_RVA = 0x1240


def _align(value: int, step: int) -> int:
    return (value + step - 1) // step * step


def make_exe(code: bytes, version: str) -> bytes:
    """A tiny valid PE32+ image with a .text and a .rdata section."""
    text_size = _align(len(code), 0x1000)
    text_off = 0x400
    text = code.ljust(text_size, b"\xcc")
    rdata = (version.encode("ascii") + b"\0").ljust(0x200, b"\0")
    rdata_off = text_off + text_size

    image = bytearray(0x400)
    image[0:2] = b"MZ"
    e_lfanew = 0x80
    struct.pack_into("<I", image, 0x3C, e_lfanew)
    image[e_lfanew : e_lfanew + 4] = b"PE\0\0"
    coff = e_lfanew + 4
    struct.pack_into(
        "<HHIIIHH", image, coff, 0x8664, 2, 0x6B22C5E3, 0, 0, 0xF0, 0x22
    )
    opt = coff + 20
    struct.pack_into("<H", image, opt, 0x20B)
    struct.pack_into("<I", image, opt + 16, 0x1000)
    struct.pack_into("<Q", image, opt + 24, 0x140000000)
    struct.pack_into("<I", image, opt + 56, 0x3000)
    struct.pack_into("<I", image, opt + 108, 16)
    sections = (
        (b".text\0\0\0", text_size, 0x1000, text_size, text_off),
        (b".rdata\0\0", len(rdata), 0x2000, len(rdata), rdata_off),
    )
    table = opt + 0xF0
    for name, vsize, va, rsize, roff in sections:
        struct.pack_into("<8sIIII", image, table, name, vsize, va, rsize, roff)
        table += 40
    return bytes(image) + bytes(text) + bytes(rdata)


def call_patch(target_rva: int) -> str:
    relative = target_rva - (SITE_RVA + 5)
    return ("E8 " + struct.pack("<i", relative).hex(" ")).upper()


def make_recipe(
    directory: pathlib.Path,
    *,
    schema: int = 2,
    old_patch: str,
    new_patch: str | None = None,
    compatibility_old: bool = True,
    compatibility_new: bool = True,
    tested_with_new: bool = True,
) -> pathlib.Path:
    compat = []
    if compatibility_old:
        compat.append(f"version:{OLD_VERSION}")
    if compatibility_new:
        compat.append(f"version:{NEW_VERSION}")
    tested = [f"version:{OLD_VERSION}"]
    if tested_with_new:
        tested.append(f"version:{NEW_VERSION}")
    change = {
        "kind": "bytes",
        "file": "AssettoCorsaEVO.exe",
        "region": ".text",
        "anchors": ["90 90 90 90 90 90 90 90"],
        "write_at": 0,
        "expect": "90 90 90 90 90",
        "patch": old_patch,
    }
    raw: dict = {
        "schema": schema,
        "id": "test-patch",
        "name": "Test patch",
        "version": "1.0.0",
        "game": {
            "exe": "AssettoCorsaEVO.exe",
            "compatibility": compat,
            "tested_with": tested,
        },
    }
    if schema == 2:
        new_change = dict(change)
        new_change["patch"] = new_patch or old_patch
        variants = [
            {
                "compatibility": [f"version:{OLD_VERSION}"],
                "changes": [change],
            },
        ]
        if compatibility_new:
            variants.append(
                {
                    "compatibility": [f"version:{NEW_VERSION}"],
                    "changes": [new_change],
                }
            )
        raw["variants"] = variants
    else:
        raw["changes"] = [change]
    folder = directory / "test-patch"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "recipe.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return folder


@unittest.skipUnless(HAS_CAPSTONE, "capstone is needed for verify-update tests")
class VerifyUpdateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.lib = self.root / "patches"
        self.lib.mkdir()

        def code(*helpers: tuple[int, str]) -> bytes:
            data = bytearray(0x1000)
            data[SITE_RVA - 0x1000 : SITE_RVA - 0x1000 + 8] = b"\x90" * 8
            for helper_rva, helper in helpers:
                helper_bytes = bytes.fromhex(helper)
                start = helper_rva - 0x1000
                data[start : start + len(helper_bytes)] = helper_bytes
            return bytes(data)

        self.old_exe = self.root / "old.exe"
        self.new_exe = self.root / "new.exe"
        self.old_exe.write_bytes(
            make_exe(code((OLD_HELPER_RVA, OLD_HELPER)), OLD_VERSION)
        )
        self.new_exe.write_bytes(
            make_exe(
                code(
                    (OLD_HELPER_RVA, WRONG_HELPER),
                    (NEW_HELPER_RVA, NEW_HELPER),
                ),
                NEW_VERSION,
            )
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_updated_target_passes(self):
        make_recipe(
            self.lib,
            old_patch=call_patch(OLD_HELPER_RVA),
            new_patch=call_patch(NEW_HELPER_RVA),
        )
        checks = verify.verify_update(self.lib, self.old_exe, self.new_exe)
        self.assertEqual(len(checks), 1)
        self.assertTrue(checks[0].ok, checks[0].errors)

    def test_stale_call_target_is_rejected(self):
        stale = call_patch(OLD_HELPER_RVA)
        make_recipe(self.lib, old_patch=stale, new_patch=stale)
        checks = verify.verify_update(self.lib, self.old_exe, self.new_exe)
        self.assertFalse(checks[0].ok)
        self.assertTrue(
            any("call target" in error for error in checks[0].errors),
            checks[0].errors,
        )

    def test_shared_recipe_with_stale_target_is_rejected(self):
        stale = call_patch(OLD_HELPER_RVA)
        make_recipe(self.lib, schema=1, old_patch=stale, new_patch=stale)
        checks = verify.verify_update(self.lib, self.old_exe, self.new_exe)
        self.assertFalse(checks[0].ok)
        self.assertTrue(
            any("different function" in error for error in checks[0].errors),
            checks[0].errors,
        )

    def test_missing_new_build_compatibility_is_rejected(self):
        make_recipe(
            self.lib,
            old_patch=call_patch(OLD_HELPER_RVA),
            new_patch=call_patch(NEW_HELPER_RVA),
            compatibility_new=False,
        )
        # A schema 2 variant set has no variant for the new build.
        checks = verify.verify_update(self.lib, self.old_exe, self.new_exe)
        self.assertFalse(checks[0].ok)
        self.assertTrue(
            any("no variant matches" in error for error in checks[0].errors),
            checks[0].errors,
        )

    def test_tested_with_must_mention_new_build(self):
        make_recipe(
            self.lib,
            old_patch=call_patch(OLD_HELPER_RVA),
            new_patch=call_patch(NEW_HELPER_RVA),
            tested_with_new=False,
        )
        checks = verify.verify_update(self.lib, self.old_exe, self.new_exe)
        self.assertFalse(checks[0].ok)
        self.assertTrue(
            any("tested_with" in error for error in checks[0].errors),
            checks[0].errors,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
