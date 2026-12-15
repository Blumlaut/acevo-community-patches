"""Update-check tests: only report a strictly newer release, never break on errors."""

from __future__ import annotations

import json
import pathlib
import re
import unittest

from acpatches import __version__, updates


class VersionTests(unittest.TestCase):
    def test_parse_version_accepts_plain_and_v_prefixed(self):
        self.assertEqual(updates.parse_version("0.7.1"), (0, 7, 1))
        self.assertEqual(updates.parse_version("v0.7.2"), (0, 7, 2))
        self.assertEqual(updates.parse_version("V1"), (1,))

    def test_parse_version_rejects_unexpected_values(self):
        for value in ("", "latest", "v0.7.2-beta", "0.7.x", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    updates.parse_version(value)

    def test_is_newer_compares_numeric_segments(self):
        self.assertTrue(updates.is_newer("0.7.1", "v0.7.2"))
        self.assertTrue(updates.is_newer("0.7.1", "0.8.0"))
        self.assertTrue(updates.is_newer("0.7.1", "1.0.0"))
        self.assertFalse(updates.is_newer("0.7.1", "v0.7.1"))
        self.assertFalse(updates.is_newer("0.7.1", "v0.7.0"))
        self.assertFalse(updates.is_newer("0.7.0", "0.7"))
        self.assertFalse(updates.is_newer("0.10.0", "0.9.9"))


class ReleaseResponseTests(unittest.TestCase):
    def test_extracts_tag_name(self):
        payload = json.dumps({"tag_name": " v0.7.2 "}).encode("utf-8")
        self.assertEqual(updates.latest_release_tag(payload), "v0.7.2")

    def test_rejects_unexpected_response(self):
        for payload in (b"not json", b"[]", b"{}", b'{"tag_name": ""}'):
            with self.subTest(payload=payload):
                with self.assertRaises(Exception):
                    updates.latest_release_tag(payload)

    def test_fetch_uses_opener_and_parses_response(self):
        seen = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size):
                return json.dumps({"tag_name": "v0.8.0"}).encode("utf-8")

        def opener(request, timeout):
            seen.append((request, timeout))
            return Response()

        tag = updates.fetch_latest_tag(timeout=1.5, opener=opener)
        self.assertEqual(tag, "v0.8.0")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][1], 1.5)
        self.assertEqual(seen[0][0].full_url, updates.LATEST_RELEASE_API)


class CheckForUpdateTests(unittest.TestCase):
    def test_returns_newer_release(self):
        info = updates.check_for_update("0.7.1", fetch=lambda: "v0.7.2")
        self.assertEqual(info, updates.UpdateInfo("0.7.1", "0.7.2"))
        self.assertEqual(info.releases_url, updates.RELEASES_URL)

    def test_returns_none_when_up_to_date_or_older(self):
        for tag in ("v0.7.1", "0.7.1", "v0.7.0"):
            with self.subTest(tag=tag):
                self.assertIsNone(
                    updates.check_for_update("0.7.1", fetch=lambda tag=tag: tag)
                )

    def test_returns_none_on_fetch_failure(self):
        def fetch():
            raise OSError("GitHub is down")

        self.assertIsNone(updates.check_for_update("0.7.1", fetch=fetch))

    def test_returns_none_on_unexpected_tag(self):
        for tag in ("", "latest", "v0.7.2-beta"):
            with self.subTest(tag=tag):
                self.assertIsNone(
                    updates.check_for_update("0.7.1", fetch=lambda tag=tag: tag)
                )


class PackagingTests(unittest.TestCase):
    def test_app_version_matches_pyproject(self):
        pyproject = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(__version__, match.group(1))


if __name__ == "__main__":
    unittest.main()
