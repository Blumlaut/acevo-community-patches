"""Finding the game, and describing which build it is."""

from __future__ import annotations

import ctypes
import hashlib
import os
import pathlib
import re
import subprocess
import sys

APPID = "3058630"
GAME_DIR_NAME = "Assetto Corsa EVO"
EXE_NAME = "AssettoCorsaEVO.exe"


class TargetError(Exception):
    pass


def _steam_root() -> pathlib.Path | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _ = winreg.QueryValueEx(key, "SteamPath")
        if value:
            return pathlib.Path(value)
    except OSError:
        pass
    for candidate in (
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
    ):
        if os.path.isdir(candidate):
            return pathlib.Path(candidate)
    return None


def library_folders(root: pathlib.Path) -> list[pathlib.Path]:
    """Steam libraries: the root itself plus everything in libraryfolders.vdf."""
    libs: list[pathlib.Path] = []
    if (root / "steamapps").is_dir():
        libs.append(root)

    vdf = root / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for match in re.finditer(r'"path"\s*"([^"]+)"', text):
            path = pathlib.Path(match.group(1).replace("\\\\", "\\"))
            if path not in libs and path.is_dir():
                libs.append(path)
    return libs


def find_game_dir() -> pathlib.Path | None:
    root = _steam_root()
    if root is None:
        return None
    for lib in library_folders(root):
        candidate = lib / "steamapps" / "common" / GAME_DIR_NAME
        if (candidate / EXE_NAME).is_file():
            return candidate
    return None


def exe_sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_running(exe_name: str = EXE_NAME) -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/NH"],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return exe_name.lower() in out.lower()


def is_admin() -> bool:
    if sys.platform != "win32":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # pragma: no cover - defensive
        return False


class Install:
    """One game folder, plus the identity of the executable in it."""

    def __init__(self, directory: str | pathlib.Path, exe_name: str = EXE_NAME):
        self.directory = pathlib.Path(directory).resolve()
        self.exe_name = exe_name
        self.exe = self.directory / exe_name
        if not self.exe.is_file():
            raise TargetError(f"{exe_name} not found in {self.directory}")
        from . import pe

        self._pe = pe.PE64(str(self.exe))

    # -- build identity --------------------------------------------------
    @property
    def timestamp(self) -> int:
        return self._pe.timestamp

    @property
    def size(self) -> int:
        return self.exe.stat().st_size

    def sha256(self) -> str:
        return exe_sha256(self.exe)

    def build_key(self) -> str:
        """Stable, cheap identity for this build; used to detect Steam updates."""
        return f"sha256:{self.sha256()}"

    def describe(self) -> dict:
        return {
            "directory": str(self.directory),
            "exe": self.exe_name,
            "size": self.size,
            "timestamp": self.timestamp,
            "sha256": self.sha256(),
        }

    def pe(self):
        return self._pe

    def path_of(self, relative: str) -> pathlib.Path:
        target = (self.directory / relative).resolve()
        if self.directory not in target.parents and target != self.directory:
            raise TargetError(f"path escapes the game folder: {relative}")
        return target

    def resolve(
        self, directory: str | pathlib.Path | None = None, exe_name: str = EXE_NAME
    ) -> "Install":
        """Use an explicit folder if given, otherwise look for the Steam install."""
        if directory:
            return Install(directory, exe_name)
        found = find_game_dir()
        if found is None:
            raise TargetError(
                "could not find Assetto Corsa EVO in any Steam library; "
                "pass --game-dir"
            )
        return Install(found, exe_name)
