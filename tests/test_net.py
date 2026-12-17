"""Network helper tests: bundled CA roots are used by both GitHub checks."""

from __future__ import annotations

import io
import unittest
import urllib.request

from acpatches import library, net, updates


class NetTests(unittest.TestCase):
    def test_ssl_context_is_shared_and_trusts_roots(self):
        context = net.ssl_context()
        self.assertIs(context, net.ssl_context())
        self.assertGreater(len(context.get_ca_certs()), 0)

    def test_open_url_passes_the_shared_context(self):
        seen = {}
        original = net.urllib.request.urlopen

        def fake(urlopen_request, *, timeout, context):
            seen["request"] = urlopen_request
            seen["timeout"] = timeout
            seen["context"] = context
            return "response"

        net.urllib.request.urlopen = fake
        try:
            request = urllib.request.Request("https://example.invalid")
            result = net.open_url(request, timeout=3.5)
        finally:
            net.urllib.request.urlopen = original
        self.assertEqual(result, "response")
        self.assertEqual(seen["request"], request)
        self.assertEqual(seen["timeout"], 3.5)
        self.assertIs(seen["context"], net.ssl_context())

    def test_github_checks_default_to_the_reliable_opener(self):
        original = net.open_url
        calls = []

        def fake(request, timeout):
            calls.append(request.full_url)
            if "releases" in request.full_url:
                payload = b'{"tag_name": "v0.8.3"}'
            else:
                payload = b'[{"sha": "' + b"a" * 40 + b'"}]'
            response = io.BytesIO(payload)
            response.__enter__ = lambda: response
            response.__exit__ = lambda *exc: False
            return response

        net.open_url = fake
        try:
            self.assertEqual(updates.fetch_latest_tag(), "v0.8.3")
            self.assertEqual(library.fetch_latest_sha(), "a" * 40)
        finally:
            net.open_url = original
        self.assertEqual(calls, [updates.LATEST_RELEASE_API, library.COMMITS_API])


if __name__ == "__main__":
    unittest.main()
