"""HTTPS requests with bundled CA roots as well as the system certificate store.

Windows' certificate store can be missing newer roots or fail to chain GitHub's
certificate intermittently. Trusting ``certifi``'s bundle in addition to the
system store keeps patch and release checks reliable without changing how
proxies or the rest of ``urllib`` work.
"""

from __future__ import annotations

import ssl
import threading
import urllib.request

import certifi

_context: ssl.SSLContext | None = None
_context_lock = threading.Lock()


def ssl_context() -> ssl.SSLContext:
    """Return one shared context trusting bundled roots and system roots."""
    global _context
    if _context is None:
        with _context_lock:
            if _context is None:
                context = ssl.create_default_context(cafile=certifi.where())
                try:
                    context.load_default_certs()
                except Exception:
                    pass
                _context = context
    return _context


def open_url(request: urllib.request.Request, timeout: float):
    """Open an HTTPS request using the shared CA context."""
    return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())
