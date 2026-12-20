"""Patch-library update tests: download the repo snapshot, keep usable patches only."""

from __future__ import annotations

import io
import json
import pathlib
import tempfile
import unittest
import zipfile

from acpatches import library
from acpatches import recipe as recipes_mod
from acpatches.recipe import RecipeError

SHA = "a" * 40
NEXT_SHA = "b" * 40
TOP = f"acevo-community-patches-{SHA}"


def recipe_json(rid: str, *, version: str = "1.0.0", min_app: str = "") -> str:
    raw = {
        "schema": 1,
        "id": rid,
        "name": rid,
        "version": version,
        "changes": [
            {
                "kind": "bytes",
                "file": "AssettoCorsaEVO.exe",
                "offset": 0,
                "expect": "00",
                "patch": "01",
            }
        ],
    }
    if min_app:
        raw["min_app"] = min_app
    return json.dumps(raw)


def snapshot_bytes(files: dict[str, bytes], top: str = TOP) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(f"{top}/{name}", data)
    return buffer.getvalue()


def patches_snapshot(recipes: dict[str, str], *, version: str = "1.0.0") -> bytes:
    files = {
        f"patches/{rid}/recipe.json": recipe_json(rid, version=version).encode("utf-8")
        for rid in recipes
    }
    return snapshot_bytes(files)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Routes commits and snapshot requests to canned payloads and records URLs."""

    def __init__(self, commits=None, zip_bytes=b"", fail_zip=False):
        self.commits = commits
        self.zip_bytes = zip_bytes
        self.fail_zip = fail_zip
        self.urls: list[str] = []

    def __call__(self, request, timeout):
        url = request.full_url
        self.urls.append(url)
        if "api.github.com" in url:
            if self.commits is None:
                raise OSError("GitHub is down")
            return FakeResponse(self.commits.encode("utf-8"))
        if self.fail_zip:
            raise OSError("download failed")
        return FakeResponse(self.zip_bytes)


class CommitTests(unittest.TestCase):
    def test_extracts_first_sha(self):
        payload = json.dumps([{"sha": SHA}, {"sha": NEXT_SHA}]).encode("utf-8")
        self.assertEqual(library.latest_commit_sha(payload), SHA)

    def test_rejects_unexpected_payloads(self):
        for payload in (b"not json", b"[]", b"{}", b'[{"sha": "short"}]', b"[{}]"):
            with self.subTest(payload=payload):
                with self.assertRaises(Exception):
                    library.latest_commit_sha(payload)

    def test_fetch_asks_the_commits_api(self):
        opener = FakeOpener(commits=json.dumps([{"sha": SHA}]))
        self.assertEqual(library.fetch_latest_sha(opener=opener, timeout=2.0), SHA)
        self.assertEqual(opener.urls, [library.COMMITS_API])


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())

    def _zip(self, files: dict[str, bytes]) -> pathlib.Path:
        path = self.root / "snap.zip"
        path.write_bytes(snapshot_bytes(files))
        return path

    def test_writes_only_the_patches_tree(self):
        zip_path = self._zip(
            {
                "patches/demo/recipe.json": b"{}",
                "patches/demo/files/a.bin": b"data",
                "README.md": b"ignored",
                "acpatches/engine.py": b"ignored",
            }
        )
        dest = self.root / "out"
        count = library.extract_patches(zip_path, dest)
        self.assertEqual(count, 2)
        self.assertTrue((dest / "demo" / "recipe.json").is_file())
        self.assertEqual((dest / "demo" / "files" / "a.bin").read_bytes(), b"data")
        self.assertFalse((dest / "README.md").exists())
        self.assertFalse((dest / "acpatches").exists())

    def test_rejects_traversal_members(self):
        for name in (
            f"{TOP}/patches/../../evil.txt",
            f"{TOP}/patches/demo/../../../evil.txt",
            "/abs/patches/x",
            "C:/patches/x",
        ):
            with self.subTest(name=name):
                zip_path = self.root / "evil.zip"
                with zipfile.ZipFile(zip_path, "w") as archive:
                    archive.writestr(name, b"nope")
                with self.assertRaises(ValueError):
                    library.extract_patches(zip_path, self.root / "safe")
                self.assertFalse((self.root / "evil.txt").exists())


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())

    def _write(self, base: pathlib.Path, rid: str, **kwargs) -> pathlib.Path:
        folder = base / rid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        text = kwargs.pop("text", None)
        path.write_text(text or recipe_json(rid, **kwargs), encoding="utf-8")
        return folder

    def test_skips_apps_too_old_and_invalid_recipes(self):
        staging = self.root / "staging"
        self._write(staging, "ok")
        self._write(staging, "needs-newer", min_app="99.0.0")
        self._write(staging, "new-enough", min_app="0.8.0")
        self._write(staging, "broken", text="{not json")
        kept, skipped = library.prepare_staging(staging, None, "0.8.2")
        self.assertEqual(sorted(kept), ["new-enough", "ok"])
        self.assertEqual(len(skipped), 2)
        self.assertFalse((staging / "needs-newer").exists())
        self.assertFalse((staging / "broken").exists())
        self.assertTrue((staging / "ok").is_dir())

    def test_drops_copies_older_than_the_bundle(self):
        bundled = self.root / "bundled"
        staging = self.root / "staging"
        self._write(bundled, "same", version="2.0.0")
        self._write(staging, "same", version="1.0.0")
        self._write(bundled, "older-bundle", version="1.0.0")
        self._write(staging, "older-bundle", version="2.0.0")
        self._write(bundled, "equal", version="1.0.0")
        self._write(staging, "equal", version="1.0.0")
        kept, skipped = library.prepare_staging(staging, bundled, "0.8.2")
        self.assertEqual(sorted(kept), ["equal", "older-bundle"])
        self.assertEqual(len(skipped), 1)
        self.assertFalse((staging / "same").exists())

    def test_skipped_recipe_keeps_its_previous_copy(self):
        previous = self.root / "previous"
        staging = self.root / "staging"
        self._write(previous, "existing", version="1.0.0")
        self._write(staging, "existing", version="2.0.0", min_app="99.0.0")
        self._write(staging, "brand-new", version="1.0.0", min_app="99.0.0")
        kept, skipped = library.prepare_staging(
            staging, None, "0.8.2", previous_root=previous
        )
        self.assertEqual(sorted(kept), ["existing"])
        self.assertEqual(kept["existing"].version, "1.0.0")
        self.assertEqual(len(skipped), 2)
        self.assertTrue((staging / "existing" / "recipe.json").is_file())
        self.assertFalse((staging / "brand-new").exists())


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.target = self.root / "library" / "patches"
        self.state = self.root / "library" / "patches.json"

    def _install(self, snapshot: bytes, *, sha: str = SHA, **kwargs):
        return library.install_snapshot(
            sha,
            bundled_root=kwargs.pop("bundled_root", None),
            target_dir=self.target,
            state_path=self.state,
            app_version=kwargs.pop("app_version", "0.8.2"),
            opener=FakeOpener(zip_bytes=snapshot, **kwargs),
        )

    def test_first_install_writes_files_and_state(self):
        report = self._install(patches_snapshot({"alpha": None, "beta": None}))
        self.assertEqual(report.added, ["alpha", "beta"])
        self.assertEqual(report.updated, [])
        self.assertEqual(report.removed, [])
        self.assertTrue(report.changed)
        self.assertTrue((self.target / "alpha" / "recipe.json").is_file())
        state = library.load_state(self.state)
        self.assertEqual(state["commit"], SHA)
        self.assertEqual(state["installed"], {"alpha": "1.0.0", "beta": "1.0.0"})

    def test_reports_updates_additions_and_removals(self):
        self._install(patches_snapshot({"alpha": None, "beta": None}))
        files = {
            "patches/alpha/recipe.json": recipe_json("alpha", version="2.0.0").encode(),
            "patches/gamma/recipe.json": recipe_json("gamma").encode(),
        }
        report = self._install(snapshot_bytes(files), sha=NEXT_SHA)
        self.assertEqual(report.added, ["gamma"])
        self.assertEqual(report.updated, ["alpha"])
        self.assertEqual(report.removed, ["beta"])
        self.assertFalse((self.target / "beta").exists())
        self.assertTrue((self.target / "gamma").is_dir())
        self.assertEqual(library.load_state(self.state)["commit"], NEXT_SHA)

    def test_download_failure_keeps_the_previous_library(self):
        self._install(patches_snapshot({"alpha": None}))
        with self.assertRaises(OSError):
            self._install(patches_snapshot({"beta": None}), sha=NEXT_SHA, fail_zip=True)
        self.assertTrue((self.target / "alpha" / "recipe.json").is_file())
        self.assertFalse((self.target / "beta").exists())
        self.assertEqual(library.load_state(self.state)["commit"], SHA)

    def test_all_skipped_snapshot_keeps_the_previous_library(self):
        self._install(patches_snapshot({"alpha": None}))
        # A snapshot whose only recipe needs a newer app keeps the old library
        # but remembers the commit so the update prompt does not repeat.
        files = {
            "patches/future/recipe.json": recipe_json("future", min_app="99.0.0").encode()
        }
        report = self._install(snapshot_bytes(files), sha=NEXT_SHA)
        self.assertFalse(report.changed)
        self.assertEqual(len(report.skipped), 1)
        self.assertTrue((self.target / "alpha" / "recipe.json").is_file())
        state = library.load_state(self.state)
        self.assertEqual(state["commit"], NEXT_SHA)
        self.assertEqual(state["installed"], {"alpha": "1.0.0"})
        self.assertEqual(state["skipped"], report.skipped)

    def test_skipped_recipe_is_retried_after_an_app_update(self):
        files = {
            "patches/future/recipe.json": recipe_json("future", min_app="0.9.0").encode()
        }
        snapshot = snapshot_bytes(files)
        report = self._install(snapshot, app_version="0.8.2")
        self.assertEqual(report.added, [])
        self.assertEqual(len(report.skipped), 1)
        state = library.load_state(self.state)
        self.assertEqual(state["app_version"], "0.8.2")
        self.assertTrue(library.retry_pending(state, "0.9.0"))
        self.assertFalse(library.retry_pending(state, "0.8.2"))

        report = self._install(snapshot, app_version="0.9.0")
        self.assertEqual(report.added, ["future"])
        self.assertEqual(report.skipped, [])
        self.assertTrue((self.target / "future" / "recipe.json").is_file())
        state = library.load_state(self.state)
        self.assertEqual(state["app_version"], "0.9.0")
        self.assertFalse(library.retry_pending(state, "0.9.0"))

    def test_rejects_a_bad_sha_before_network(self):
        opener = FakeOpener(zip_bytes=patches_snapshot({"alpha": None}))
        with self.assertRaises(ValueError):
            library.install_snapshot(
                "../../etc/passwd",
                target_dir=self.target,
                state_path=self.state,
                app_version="0.8.2",
                opener=opener,
            )
        self.assertEqual(opener.urls, [])


class StateTests(unittest.TestCase):
    def test_corrupt_state_reads_as_empty(self):
        path = pathlib.Path(tempfile.mkdtemp()) / "patches.json"
        self.assertEqual(library.load_state(path), {})
        path.write_text("{broken", encoding="utf-8")
        self.assertEqual(library.load_state(path), {})
        path.write_text(json.dumps({"schema": 99}), encoding="utf-8")
        self.assertEqual(library.load_state(path), {})

    def test_round_trips(self):
        path = pathlib.Path(tempfile.mkdtemp()) / "patches.json"
        library.save_state(path, {"commit": SHA, "installed": {"a": "1.0.0"}})
        state = library.load_state(path)
        self.assertEqual(state["commit"], SHA)
        self.assertEqual(state["installed"], {"a": "1.0.0"})

    def test_retry_pending_only_after_app_change_with_skips(self):
        self.assertFalse(library.retry_pending({}, "0.9.0"))
        self.assertTrue(
            library.retry_pending({"commit": SHA, "installed": {}}, "0.9.0")
        )
        skipped = {"commit": SHA, "app_version": "0.8.0", "skipped": ["x: nope"]}
        self.assertTrue(library.retry_pending(skipped, "0.9.0"))
        self.assertFalse(library.retry_pending(skipped, "0.8.0"))
        clean = {"commit": SHA, "app_version": "0.8.0", "skipped": []}
        self.assertFalse(library.retry_pending(clean, "0.9.0"))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())

    def _write(self, base: pathlib.Path, rid: str, version: str) -> pathlib.Path:
        folder = base / rid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "recipe.json"
        path.write_text(recipe_json(rid, version=version), encoding="utf-8")
        return path

    def test_discover_many_lets_the_later_root_win(self):
        bundled = self.root / "bundled"
        downloaded = self.root / "downloaded"
        self._write(bundled, "shared", "1.0.0")
        self._write(bundled, "bundled-only", "1.0.0")
        self._write(downloaded, "shared", "2.0.0")
        self._write(downloaded, "new", "1.0.0")
        recipes = {
            r.id: r for r in recipes_mod.discover_many([bundled, downloaded, self.root / "missing"])
        }
        self.assertEqual(sorted(recipes), ["bundled-only", "new", "shared"])
        self.assertEqual(recipes["shared"].version, "2.0.0")
        self.assertTrue(recipes["shared"].directory.is_relative_to(downloaded))

    def test_discover_many_keeps_a_newer_local_recipe_over_stale_downloaded(self):
        bundled = self.root / "bundled"
        downloaded = self.root / "downloaded"
        self._write(bundled, "shared", "1.2.0")
        self._write(downloaded, "shared", "1.1.0")
        recipes = {
            r.id: r for r in recipes_mod.discover_many([bundled, downloaded])
        }
        self.assertEqual(recipes["shared"].version, "1.2.0")
        self.assertTrue(recipes["shared"].directory.is_relative_to(bundled))

    def test_discover_many_equal_versions_keep_the_first_root(self):
        bundled = self.root / "bundled"
        downloaded = self.root / "downloaded"
        self._write(bundled, "shared", "1.2.0")
        self._write(downloaded, "shared", "1.2.0")
        recipes = {
            r.id: r for r in recipes_mod.discover_many([bundled, downloaded])
        }
        self.assertTrue(recipes["shared"].directory.is_relative_to(bundled))

    def test_catalog_dirs_layers_bundled_then_downloaded(self):
        bundled = self.root / "bundled"
        downloaded = self.root / "downloaded"
        bundled.mkdir()
        self.assertEqual(library.catalog_dirs(bundled, downloaded), [bundled])
        downloaded.mkdir()
        self.assertEqual(library.catalog_dirs(bundled, downloaded), [bundled, downloaded])

    def test_min_app_is_validated_and_parsed(self):
        path = self._write(self.root / "lib", "demo", "1.0.0")
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["min_app"] = "v0.9.0"
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(recipes_mod.load_recipe(path).min_app, "0.9.0")
        for value in ("", "latest", 9, "0.9.x"):
            raw["min_app"] = value
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.subTest(value=value):
                with self.assertRaises(RecipeError):
                    recipes_mod.load_recipe(path)

    def test_discover_many_reports_duplicate_ids_in_one_root(self):
        root = self.root / "dup"
        self._write(root, "a", "1.0.0")
        other = root / "nested"
        other.mkdir()
        (other / "recipe.json").write_text(recipe_json("a"), encoding="utf-8")
        with self.assertRaises(RecipeError):
            recipes_mod.discover_many([root])


if __name__ == "__main__":
    unittest.main()
