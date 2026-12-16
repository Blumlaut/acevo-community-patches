"""Package tests, against packages we build ourselves.

The real `content.kspkg` is 105 GB, so writes are never exercised against it;
instead a package is synthesised with the same layout (payload area, then the
XOR-ciphered table, terminated by a zero path hash) and the round trip is
checked at byte level, including the whole-file digest. Most tests use a 32 MB
table to stay quick; one builds the 64 MB table the current game ships, to
check the size is detected rather than assumed.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import struct
import tempfile
import unittest

from acpatches import engine, kspkg
from acpatches import recipe as recipemod
from test_core import FakeInstall

KEY = bytes.fromhex("c1 35 11 7d a9 21 97 5f 9f")
TEST_KEY = bytes.fromhex("c135117da921979f")
TEST_TABLE_SIZE = 0x2000000
CURRENT_TABLE_SIZE = 0x4000000


def build_package(
    path: pathlib.Path,
    files: dict[str, bytes],
    ciphered: bool = True,
    table_size: int = TEST_TABLE_SIZE,
    hash_encoding: str = "utf-8",
) -> None:
    payload_area = bytearray()
    entries = []
    for name, payload in files.items():
        offset = len(payload_area)
        payload_area += kspkg.xor_bytes(payload, TEST_KEY) if ciphered else payload
        entries.append((name, offset, len(payload)))

    entries.sort(key=lambda item: kspkg.fnv1a64(item[0], hash_encoding))
    table = bytearray(table_size)
    for index, (name, offset, size) in enumerate(entries):
        base = index * kspkg.ENTRY_SIZE
        encoded = name.encode("utf-8")
        table[base : base + len(encoded)] = encoded
        struct.pack_into("<i", table, base + 0xE0, 0)
        struct.pack_into("<h", table, base + 0xE4, kspkg.FLAG_XOR if ciphered else 0)
        struct.pack_into("<h", table, base + 0xE6, len(encoded))
        struct.pack_into("<Q", table, base + 0xE8, kspkg.fnv1a64(name, hash_encoding))
        struct.pack_into("<q", table, base + 0xF0, size)
        struct.pack_into("<q", table, base + 0xF8, offset)

    path.write_bytes(bytes(payload_area) + kspkg.xor_bytes(bytes(table), TEST_KEY))


GEOMETRY = (
    b"\x00" * 16
    + b"MESH"  # marker to find
    + b"\x00" * 12
    + struct.pack("<f", 120.0)  # a distance we will change
    + b"\x00" * 16
)


class PackageReadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.pkg = self.root / "content.kspkg"
        build_package(
            self.pkg,
            {
                r"content\tracks\eifel\wall.mesh": GEOMETRY,
                r"system\settings.ini": b"key=value\n",
            },
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_key_is_recovered(self):
        with kspkg.KsPkg(self.pkg) as package:
            self.assertEqual(package.key, TEST_KEY)

    def test_table_size_is_detected(self):
        # 32 MB table (the synthesised default) is recognised...
        with kspkg.KsPkg(self.pkg) as package:
            self.assertEqual(package._table_size, TEST_TABLE_SIZE)
        # ...and so is the 64 MB table the current game ships.
        big = self.root / "big.kspkg"
        build_package(big, {r"uiresources\js\components.js": b"xh();\n"}, table_size=CURRENT_TABLE_SIZE)
        with kspkg.KsPkg(big) as package:
            self.assertEqual(package._table_size, CURRENT_TABLE_SIZE)
            self.assertEqual(
                package.read_payload(package.require(r"uiresources\js\components.js")),
                b"xh();\n",
            )

    def test_payloads_round_trip(self):
        with kspkg.KsPkg(self.pkg) as package:
            self.assertEqual(
                package.read_payload(package.require(r"content\tracks\eifel\wall.mesh")),
                GEOMETRY,
            )
            self.assertEqual(
                package.read_payload(package.require(r"system\settings.ini")),
                b"key=value\n",
            )

    def test_lookup_is_case_and_separator_insensitive(self):
        with kspkg.KsPkg(self.pkg) as package:
            self.assertIsNotNone(package.find("CONTENT/Tracks/EIFEL/wall.mesh"))
            self.assertIsNone(package.find(r"content\tracks\eifel\nope.mesh"))

    def test_lookup_uses_utf16_hash_without_parsing_whole_table(self):
        # Shipped packages hash UTF-16LE paths (tests use UTF-8 by default).
        utf16 = self.root / "utf16.kspkg"
        build_package(
            utf16,
            {r"uiresources\js\components.js": b"xh();\n"},
            table_size=CURRENT_TABLE_SIZE,
            hash_encoding="utf-16-le",
        )
        with kspkg.KsPkg(utf16) as package:
            entry = package.require(r"uiresources\js\components.js")
            self.assertEqual(entry.path, r"uiresources\js\components.js")
            self.assertIsNone(package._entries)
            self.assertEqual(package.read_payload(entry), b"xh();\n")
            self.assertIsNone(package._entries)

    def test_unicode_paths_and_case_insensitive_lookup(self):
        for encoding in ("utf-16-le", "utf-8"):
            with self.subTest(encoding=encoding):
                path = self.root / f"paquete 文件-{encoding}.kspkg"
                build_package(
                    path,
                    {r"café\文件.js": b"contents", r"ui\app.js": b"x"},
                    table_size=TEST_TABLE_SIZE,
                    hash_encoding=encoding,
                )
                with kspkg.KsPkg(path) as package:
                    self.assertEqual(
                        package.read_payload(package.require(r"café\文件.js")),
                        b"contents",
                    )
                    self.assertIsNotNone(package.find("CAFÉ/文件.JS"))
                    self.assertIsNone(package.find("missing/文件.js"))

    def test_surrogate_path_does_not_break_hash_or_lookup(self):
        # Invalid UTF-8 names are decoded with surrogateescape; hashing them as
        # UTF-16 must not raise.
        self.assertGreater(kspkg.fnv1a64("bad\udcffpath", "utf-16-le"), 0)
        with kspkg.KsPkg(self.pkg) as package:
            self.assertIsNone(package.find("bad\udcffpath"))

    def test_write_refuses_length_change(self):
        with kspkg.KsPkg(self.pkg) as package:
            entry = package.require(r"system\settings.ini")
            with self.assertRaises(kspkg.KsPkgError):
                package.write_payload(entry, b"longer than before\n")

    def test_unreadable_package_is_reported(self):
        broken = self.root / "broken.kspkg"
        broken.write_bytes(b"MZ" * 10)
        with self.assertRaises(kspkg.KsPkgError):
            kspkg.KsPkg(broken)


class PackagePatchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.game = self.root / "game"
        self.game.mkdir()
        self.pkg = self.game / "content.kspkg"
        build_package(
            self.pkg,
            {
                r"content\tracks\eifel\wall.mesh": GEOMETRY,
                r"content\tracks\eifel\other.mesh": b"untouched" * 4,
            },
        )
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.install = FakeInstall(self.game)
        self.store = __import__("acpatches.store", fromlist=["Store"]).Store(
            self.game, root=self.root / "state"
        )
        self._guard = engine._require_mutation_allowed
        engine._require_mutation_allowed = lambda: None

        folder = self.lib / "eifel-wall"
        folder.mkdir()
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "eifel-wall",
                    "name": "Eifel wall distance",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "bytes",
                            "container": "content.kspkg",
                            "file": r"content\tracks\eifel\wall.mesh",
                            "anchors": ["4D 45 53 48"],
                            "write_at": 16,
                            "expect": "00 00 F0 42",
                            "patch": "00 00 70 42",
                        }
                    ],
                }
            )
        )
        self.recipe = recipemod.load_recipe(folder / "recipe.json")

    def tearDown(self):
        engine._require_mutation_allowed = self._guard
        self._tmp.cleanup()

    def entry_bytes(self, name: str) -> bytes:
        with kspkg.KsPkg(self.pkg) as package:
            return package.read_payload(package.require(name))

    def test_plan_resolves_inside_package(self):
        plan = engine.plan_recipe(self.recipe, self.install)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.CLEAN)
        self.assertEqual(plan.hits[0].container, "content.kspkg")

    def test_apply_changes_only_the_targeted_bytes(self):
        before = self.entry_bytes(r"content\tracks\eifel\wall.mesh")
        other_before = self.entry_bytes(r"content\tracks\eifel\other.mesh")
        results = engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        self.assertEqual(results[0]["status"], "applied")

        after = self.entry_bytes(r"content\tracks\eifel\wall.mesh")
        self.assertEqual(len(after), len(before))
        self.assertEqual(after[:32], before[:32])
        self.assertEqual(after[36:], before[36:])
        self.assertEqual(after[32:36], bytes.fromhex("00007042"))
        # untouched payload and, crucially, an unchanged table
        self.assertEqual(self.entry_bytes(r"content\tracks\eifel\other.mesh"), other_before)

        entry = self.store.load()["patches"]["eifel-wall"]
        self.assertEqual(entry["files"][0]["kind"], "kspkg")
        self.assertEqual(entry["files"][0]["changes"][0]["orig"], "0000f042")

    def test_multiple_changes_to_one_package_entry_apply_together(self):
        folder = self.lib / "two-changes"
        folder.mkdir()
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "two-changes",
                    "name": "Two changes in one entry",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "bytes",
                            "container": "content.kspkg",
                            "file": r"content\tracks\eifel\wall.mesh",
                            "anchors": ["4D 45 53 48"],
                            "write_at": 16,
                            "expect": "00 00 F0 42",
                            "patch": "00 00 70 42",
                        },
                        {
                            "kind": "bytes",
                            "container": "content.kspkg",
                            "file": r"content\tracks\eifel\wall.mesh",
                            "anchors": ["4D 45 53 48"],
                            "write_at": 24,
                            "expect": "00 00 00 00",
                            "patch": "01 02 03 04",
                        },
                    ],
                }
            )
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        before = self.entry_bytes(r"content\tracks\eifel\wall.mesh")
        original_digest = hashlib.sha256(self.pkg.read_bytes()).hexdigest()
        results = engine.apply_plans(
            engine.plan_set([recipe], self.install, self.store.load()), self.store
        )
        self.assertEqual(results[0]["status"], "applied")
        after = self.entry_bytes(r"content\tracks\eifel\wall.mesh")
        self.assertEqual(after[32:36], bytes.fromhex("00007042"))
        self.assertEqual(after[40:44], bytes.fromhex("01020304"))
        self.assertEqual(after[:32], before[:32])
        self.assertEqual(after[36:40], before[36:40])
        self.assertEqual(after[44:], before[44:])

        state_entry = self.store.load()["patches"]["two-changes"]
        self.assertEqual(len(state_entry["files"]), 1)
        self.assertEqual(len(state_entry["files"][0]["changes"]), 2)
        applied_plan = engine.plan_recipe(recipe, self.install, state_entry)
        self.assertTrue(applied_plan.ok, applied_plan.errors)
        self.assertTrue(applied_plan.applied)
        self.assertEqual(engine.status(self.store)[0]["status"], "applied")

        result = engine.revert_patch(self.store, "two-changes")
        self.assertEqual(result["status"], "reverted")
        self.assertEqual(hashlib.sha256(self.pkg.read_bytes()).hexdigest(), original_digest)

    def test_revert_restores_the_package_exactly(self):
        original = hashlib.sha256(self.pkg.read_bytes()).hexdigest()
        engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        self.assertNotEqual(hashlib.sha256(self.pkg.read_bytes()).hexdigest(), original)

        result = engine.revert_patch(self.store, "eifel-wall")
        self.assertEqual(result["status"], "reverted")
        self.assertEqual(hashlib.sha256(self.pkg.read_bytes()).hexdigest(), original)

    def test_status_reports_drift_inside_package(self):
        engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        self.assertEqual(engine.status(self.store)[0]["status"], "applied")

        # simulate somebody else rewriting the entry
        with kspkg.KsPkg(self.pkg) as package:
            entry = package.require(r"content\tracks\eifel\wall.mesh")
            payload = bytearray(package.read_payload(entry))
            payload[32:36] = b"\x11\x11\x11\x11"
            package.write_payload(entry, bytes(payload))

        self.assertEqual(engine.status(self.store)[0]["status"], "drifted")
        refused = engine.revert_patch(self.store, "eifel-wall")
        self.assertEqual(refused["status"], "refused")
        self.assertIn("changed by something else", refused["detail"])

    def test_external_package_corruption_is_reported_not_crashed(self):
        from acpatches.gui import scanner

        engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        # Simulate an external tool truncating or replacing content.kspkg.
        self.pkg.write_bytes(b"MZ" * 10)

        status = engine.status(self.store)[0]
        self.assertEqual(status["status"], "files missing")
        self.assertIn("unreadable", status["detail"])

        entry = self.store.load()["patches"]["eifel-wall"]
        plan = engine.plan_recipe(self.recipe, self.install, entry)
        self.assertFalse(plan.ok)
        self.assertTrue(any("cannot read" in error for error in plan.errors))

        result = scanner.scan(self.lib, self.install, self.store)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.rows[0].kind, scanner.KIND_UNRESOLVED)

        refused = engine.revert_patch(self.store, "eifel-wall")
        self.assertEqual(refused["status"], "refused")
        self.assertIn("cannot read", refused["detail"])

    def test_missing_entry_is_refused(self):
        folder = self.lib / "missing"
        folder.mkdir()
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "missing",
                    "name": "missing",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "bytes",
                            "container": "content.kspkg",
                            "file": r"content\tracks\eifel\absent.mesh",
                            "anchors": ["4D 45 53 48"],
                            "expect": "00 00 F0 42",
                            "patch": "00 00 70 42",
                        }
                    ],
                }
            )
        )
        plan = engine.plan_recipe(recipemod.load_recipe(folder / "recipe.json"), self.install)
        self.assertFalse(plan.ok)
        self.assertIn("is not in content.kspkg", plan.errors[0])

    def test_plain_package_without_cipher_flag(self):
        plain = self.game / "plain.kspkg"
        build_package(plain, {r"a\b.dat": b"HELLO_WORLD_1234"}, ciphered=False)
        with kspkg.KsPkg(plain) as package:
            entry = package.require(r"a\b.dat")
            self.assertFalse(entry.is_ciphered)
            self.assertEqual(package.read_payload(entry), b"HELLO_WORLD_1234")
            package.write_payload(entry, b"HELLO_WORLD_5678")
        with kspkg.KsPkg(plain) as package:
            self.assertEqual(package.read_payload(package.require(r"a\b.dat")), b"HELLO_WORLD_5678")


class PayloadPatchTests(unittest.TestCase):
    """Replacing a whole entry, which is how the Eifel wall patch works."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.game = self.root / "game"
        self.game.mkdir()
        self.pkg = self.game / "content.kspkg"
        self.original = b"ORIGINAL-GEOMETRY-DATA-" * 10
        build_package(self.pkg, {r"content\wall.mesh": self.original})
        self.lib = self.root / "lib"
        (self.lib / "p" / "files").mkdir(parents=True)
        (self.lib / "p" / "files" / "small.mesh").write_bytes(b"SMALL")
        (self.lib / "p" / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "p",
                    "name": "p",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "payload",
                            "container": "content.kspkg",
                            "file": r"content\wall.mesh",
                            "replace": "files/small.mesh",
                            "pad": "protobuf",
                            "sha256_before": hashlib.sha256(self.original).hexdigest(),
                        }
                    ],
                }
            )
        )
        self.recipe = recipemod.load_recipe(self.lib / "p" / "recipe.json")
        self.install = FakeInstall(self.game)
        self.store = __import__("acpatches.store", fromlist=["Store"]).Store(
            self.game, root=self.root / "state"
        )
        self._guard = engine._require_mutation_allowed
        engine._require_mutation_allowed = lambda: None

    def tearDown(self):
        engine._require_mutation_allowed = self._guard
        self._tmp.cleanup()

    def payload(self) -> bytes:
        with kspkg.KsPkg(self.pkg) as package:
            return package.read_payload(package.require(r"content\wall.mesh"))

    def test_replace_then_revert_is_exact(self):
        digest = hashlib.sha256(self.pkg.read_bytes()).hexdigest()
        results = engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        self.assertEqual(results[0]["status"], "applied")

        replaced = self.payload()
        self.assertEqual(len(replaced), len(self.original))
        self.assertTrue(replaced.startswith(b"SMALL"))
        self.assertEqual(engine.status(self.store)[0]["status"], "applied")

        self.assertEqual(engine.revert_patch(self.store, "p")["status"], "reverted")
        self.assertEqual(self.payload(), self.original)
        self.assertEqual(hashlib.sha256(self.pkg.read_bytes()).hexdigest(), digest)

    def test_replan_with_recorded_state_resolves_payload(self):
        engine.apply_plans(
            engine.plan_set([self.recipe], self.install, self.store.load()), self.store
        )
        entry = self.store.load()["patches"]["p"]
        plan = engine.plan_recipe(self.recipe, self.install, entry)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.hits[0].state, engine.PATCHED)

    def test_whitespace_padding_for_text_payload(self):
        folder = self.lib / "text"
        folder.mkdir()
        replacement = b"console.log('hi');"
        (folder / "new.js").write_bytes(replacement)
        (folder / "recipe.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "id": "text",
                    "name": "text",
                    "version": "1.0.0",
                    "changes": [
                        {
                            "kind": "payload",
                            "container": "content.kspkg",
                            "file": r"content\wall.mesh",
                            "replace": "new.js",
                            "pad": "whitespace",
                            "sha256_before": hashlib.sha256(self.original).hexdigest(),
                        }
                    ],
                }
            )
        )
        recipe = recipemod.load_recipe(folder / "recipe.json")
        digest = hashlib.sha256(self.pkg.read_bytes()).hexdigest()
        results = engine.apply_plans(
            engine.plan_set([recipe], self.install, self.store.load()), self.store
        )
        self.assertEqual(results[0]["status"], "applied")
        patched = self.payload()
        self.assertEqual(len(patched), len(self.original))
        self.assertEqual(patched[: len(replacement)], replacement)
        self.assertEqual(patched[len(replacement) :], b" " * (len(self.original) - len(replacement)))
        self.assertEqual(engine.revert_patch(self.store, "text")["status"], "reverted")
        self.assertEqual(hashlib.sha256(self.pkg.read_bytes()).hexdigest(), digest)

    def test_foreign_content_is_refused_by_sha(self):
        # same length, different content: what a game update would look like
        scrambled = bytes(byte ^ 0xFF for byte in self.original)
        with kspkg.KsPkg(self.pkg) as package:
            entry = package.require(r"content\wall.mesh")
            package.write_payload(entry, scrambled)
        plan = engine.plan_recipe(self.recipe, self.install)
        self.assertFalse(plan.ok)
        self.assertIn("not the original", " ".join(plan.errors))


class RealPackageTests(unittest.TestCase):
    """Read-only checks against the shipped package."""

    def setUp(self):
        from acpatches import target

        directory = target.find_game_dir()
        if directory is None:
            self.skipTest("Assetto Corsa EVO is not installed")
        self.path = pathlib.Path(directory) / "content.kspkg"
        if not self.path.is_file():
            self.skipTest("content.kspkg not present")

    def test_table_parses_and_known_file_matches_documented_content(self):
        with kspkg.KsPkg(self.path) as package:
            self.assertGreater(len(package.entries), 1000)
            self.assertEqual(package.key[::-1].hex(), "9f9721a97d1135c1")
            entry = package.require(r"system\camerasettings.camerasettings")
            payload = package.read_payload(entry)
            self.assertEqual(len(payload), 78)
            self.assertTrue(payload.startswith(bytes.fromhex("0a1b0d")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
