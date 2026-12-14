"""Administrator handling: notice early, re-launch deliberately."""

from __future__ import annotations

import ctypes
import subprocess
import sys

from ..target import is_admin


def is_elevated() -> bool:
    return is_admin()


def relaunch_elevated(args: list[str] | None = None) -> bool:
    """Re-start this program through UAC, preserving its arguments.

    Returns True when the elevated instance was started (the caller should then
    quit). Returns False when the user declined or this is not Windows.
    """
    if sys.platform != "win32":
        return False
    forwarded = list(sys.argv[1:] if args is None else args)
    parameters = subprocess.list2cmdline(["-m", "acpatches.gui", *forwarded])
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, parameters, None, 1
        )
    except Exception:
        return False
    return int(result) > 32
