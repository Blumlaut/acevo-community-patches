"""Administrator handling: notice early, re-launch deliberately."""

from __future__ import annotations

import ctypes
import subprocess
import sys

from ..target import is_admin


def is_elevated() -> bool:
    return is_admin()


def relaunch_command(args: list[str]) -> tuple[str, str]:
    """Return the executable and command line for an elevated relaunch.

    A frozen build is already the app's entry point, so the exe is started
    directly with the forwarded arguments. A source checkout has to go through
    the interpreter with ``-m acpatches.gui``.
    """
    forwarded = list(args)
    if getattr(sys, "frozen", False):
        return sys.executable, subprocess.list2cmdline(forwarded)
    return sys.executable, subprocess.list2cmdline(["-m", "acpatches.gui", *forwarded])


def relaunch_elevated(args: list[str] | None = None) -> bool:
    """Re-start this program through UAC, preserving its arguments.

    Returns True when the elevated instance was started (the caller should then
    quit). Returns False when the user declined or this is not Windows.
    """
    if sys.platform != "win32":
        return False
    forwarded = list(sys.argv[1:] if args is None else args)
    executable, parameters = relaunch_command(forwarded)
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", executable, parameters, None, 1
        )
    except Exception:
        return False
    return int(result) > 32
