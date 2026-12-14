"""Elevation relaunch tests: frozen builds must not pass ``-m`` to the exe."""

from __future__ import annotations

import subprocess
import sys
import unittest
from unittest import mock

from acpatches.gui import elevate


class RelaunchCommandTests(unittest.TestCase):
    def test_source_checkout_uses_module_entry(self):
        with mock.patch.object(sys, "executable", r"C:\Python\python.exe"), \
                mock.patch.object(sys, "frozen", False, create=True):
            exe, parameters = elevate.relaunch_command(["--patch-dir", "D:/patches"])
        self.assertEqual(exe, r"C:\Python\python.exe")
        self.assertEqual(
            parameters,
            subprocess.list2cmdline(["-m", "acpatches.gui", "--patch-dir", "D:/patches"]),
        )

    def test_frozen_build_runs_exe_directly(self):
        with mock.patch.object(sys, "executable", r"C:\Apps\Patches.exe"), \
                mock.patch.object(sys, "frozen", True, create=True):
            exe, parameters = elevate.relaunch_command(
                ["--patch-dir", "D:/my patches", "--game-dir", "D:/game"]
            )
        self.assertEqual(exe, r"C:\Apps\Patches.exe")
        self.assertEqual(
            parameters,
            subprocess.list2cmdline(
                ["--patch-dir", "D:/my patches", "--game-dir", "D:/game"]
            ),
        )
        self.assertNotIn("-m acpatches.gui", parameters)

    def test_relaunch_elevated_starts_the_elevated_command(self):
        calls = []

        class FakeShell:
            @staticmethod
            def ShellExecuteW(*args):
                calls.append(args)
                return 33

        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(sys, "executable", r"C:\Apps\Patches.exe"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(elevate.ctypes, "windll", mock.Mock(shell32=FakeShell)):
            started = elevate.relaunch_elevated(["--patch-dir", "D:/patches"])

        self.assertTrue(started)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], None)
        self.assertEqual(calls[0][1], "runas")
        self.assertEqual(calls[0][2], r"C:\Apps\Patches.exe")
        self.assertEqual(calls[0][3], "--patch-dir D:/patches")
        self.assertEqual(calls[0][5], 1)


class MissingStdStreamsTests(unittest.TestCase):
    def test_ensure_std_streams_fills_in_none(self):
        try:
            from acpatches.gui import app
        except Exception:  # pragma: no cover - depends on the environment
            self.skipTest("PySide6 is not installed")

        original_out, original_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            app._ensure_std_streams()
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            # argparse can now report a bad argument instead of raising AttributeError
            with self.assertRaises(SystemExit):
                app.build_parser().parse_args(["-m", "acpatches.gui"])
        finally:
            for name in ("stdout", "stderr"):
                stream = getattr(sys, name)
                if stream not in (original_out, original_err):
                    try:
                        stream.close()
                    except Exception:
                        pass
            sys.stdout, sys.stderr = original_out, original_err


if __name__ == "__main__":
    unittest.main()
