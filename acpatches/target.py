"""Finding the game, and describing which build it is."""

from __future__ import annotations

import ctypes
import hashlib
import os
import pathlib
import re
import sys
from dataclasses import dataclass

GAME = "game"
SERVER = "server"

APPID = "3058630"
GAME_DIR_NAME = "Assetto Corsa EVO"
EXE_NAME = "AssettoCorsaEVO.exe"

SERVER_APPID = "4564210"
SERVER_DIR_NAME = "Assetto Corsa EVO Dedicated Server"
SERVER_EXE_NAME = "AssettoCorsaEVOServer.exe"

_VERSION_RE = re.compile(rb"\d{1,3}\.\d{1,3}\.\d{1,3}\+release\.\d{1,4}")


@dataclass(frozen=True)
class TargetSpec:
    key: str
    noun: str
    label: str
    appid: str
    dir_name: str
    exe_name: str
    dir_flag: str


TARGETS = {
    GAME: TargetSpec(
        key=GAME,
        noun="game",
        label="Assetto Corsa EVO",
        appid=APPID,
        dir_name=GAME_DIR_NAME,
        exe_name=EXE_NAME,
        dir_flag="--game-dir",
    ),
    SERVER: TargetSpec(
        key=SERVER,
        noun="dedicated server",
        label="Assetto Corsa EVO Dedicated Server",
        appid=SERVER_APPID,
        dir_name=SERVER_DIR_NAME,
        exe_name=SERVER_EXE_NAME,
        dir_flag="--server-dir",
    ),
}


class TargetError(Exception):
    pass


def target_spec(target: str | None = None) -> TargetSpec:
    key = target or GAME
    try:
        return TARGETS[key]
    except KeyError:
        raise TargetError(f"unknown target {target!r}") from None


def target_for_exe(exe_name: str | None) -> str:
    """Which install a recipe targets, inferred from its executable name."""
    folded = (exe_name or EXE_NAME).casefold()
    for key, spec in TARGETS.items():
        if spec.exe_name.casefold() == folded:
            return key
    return GAME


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


def find_install_dir(target: str = GAME) -> pathlib.Path | None:
    spec = target_spec(target)
    root = _steam_root()
    if root is None:
        return None
    for lib in library_folders(root):
        candidate = lib / "steamapps" / "common" / spec.dir_name
        if (candidate / spec.exe_name).is_file():
            return candidate
    return None


def find_game_dir() -> pathlib.Path | None:
    return find_install_dir(GAME)


def find_server_dir() -> pathlib.Path | None:
    return find_install_dir(SERVER)


def exe_sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _running_executable_names() -> set[str]:
    """Case-folded executable names of every running process (Windows only)."""
    if sys.platform != "win32":
        return set()
    from ctypes import wintypes

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessEntry32W),
    ]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessEntry32W),
    ]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    names: set[str] = set()
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE or not snapshot:
        return names
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile:
                names.add(entry.szExeFile.casefold())
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def is_running(exe_name: str = EXE_NAME) -> bool:
    if sys.platform != "win32" or not exe_name:
        return False
    try:
        return exe_name.casefold() in _running_executable_names()
    except OSError:
        return False


def running_targets() -> list[str]:
    """Target keys whose executable is currently running."""
    return [key for key in (GAME, SERVER) if is_running(TARGETS[key].exe_name)]


def is_admin() -> bool:
    if sys.platform != "win32":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # pragma: no cover - defensive
        return False


def image_version(data: bytes) -> str | None:
    """Find the game's version string in executable bytes, if it occurs once."""
    needle = b"+release."
    spans: list[tuple[int, int]] = []
    pos = 0
    while True:
        at = data.find(needle, pos)
        if at < 0:
            break
        # Only scan a small window around the marker. Running the regex over the
        # whole 100+ MB executable costs over a second.
        start = max(0, at - 32)
        end = min(len(data), at + len(needle) + 4)
        for match in _VERSION_RE.finditer(data, start, end):
            if match.start() <= at < match.end():
                span = match.span()
                if span not in spans:
                    spans.append(span)
        pos = at + 1
    if len(spans) == 1:
        start, end = spans[0]
        return data[start:end].decode("ascii")
    return None


class Install:
    """One install folder (game or dedicated server) and its executable."""

    def __init__(
        self,
        directory: str | pathlib.Path,
        exe_name: str | None = None,
        *,
        target: str | None = None,
    ):
        if target is None:
            target = target_for_exe(exe_name) if exe_name else GAME
        spec = target_spec(target)
        if exe_name is None:
            exe_name = spec.exe_name
        self.target = spec.key
        self.appid = spec.appid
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
        cached = getattr(self, "_sha256", None)
        if cached is None:
            cached = exe_sha256(self.exe)
            self._sha256 = cached
        return cached

    def build_key(self) -> str:
        """Stable identity for this build; used to detect Steam updates."""
        return f"sha256:{self.sha256()}"

    # -- version ---------------------------------------------------------
    def version(self) -> str | None:
        """The game's own version string, read from the executable.

        The game carries no Windows version resource; it has one plain string of
        the form `0.10.1+release.112` in `.rdata` (used for log and dump names).
        It occurs exactly once, so reading it is unambiguous.
        """
        cached = getattr(self, "_version", False)
        if cached is not False:
            return cached
        found = image_version(self._pe.data)
        self._version = found
        return found

    def steam_buildid(self) -> str | None:
        """Steam's build number for this install, when the manifest is present."""
        cached = getattr(self, "_steam", False)
        if cached is not False:
            return cached
        found = None
        try:
            steamapps = self.directory.parents[1]
            appid = getattr(self, "appid", APPID)
            manifest = steamapps / f"appmanifest_{appid}.acf"
            if manifest.is_file():
                text = manifest.read_text(encoding="utf-8", errors="replace")
                match = re.search(r'"buildid"\s+"(\d+)"', text)
                if match:
                    found = match.group(1)
        except (OSError, IndexError):
            found = None
        self._steam = found
        return found

    def identifiers(self) -> set[str]:
        """Every way a recipe may name this exact build."""
        names = {
            f"sha256:{self.sha256()}",
            f"build:{self.timestamp:08x}:{self.size}",
        }
        version = self.version()
        if version:
            names.add(f"version:{version}")
            names.add(f"version:{version.split('+', 1)[0]}")
        buildid = self.steam_buildid()
        if buildid:
            names.add(f"steam:{buildid}")
        return names

    def label(self) -> str:
        """Short, human readable identity for the UI."""
        version = self.version() or f"build {self.timestamp:08x}"
        buildid = self.steam_buildid()
        if buildid:
            return f"{version} · steam {buildid}"
        return version

    def describe(self) -> dict:
        spec = target_spec(getattr(self, "target", GAME))
        return {
            "target": spec.key,
            "target_label": spec.label,
            "directory": str(self.directory),
            "exe": self.exe_name,
            "size": self.size,
            "timestamp": self.timestamp,
            "label": self.label(),
            "identifiers": sorted(self.identifiers()),
            "sha256": self.sha256(),
        }

    def pe(self):
        return self._pe

    def path_of(self, relative: str) -> pathlib.Path:
        target = (self.directory / relative).resolve()
        if self.directory not in target.parents and target != self.directory:
            raise TargetError(f"path escapes the install folder: {relative}")
        return target

    def resolve(
        self,
        directory: str | pathlib.Path | None = None,
        exe_name: str | None = None,
        target: str | None = None,
    ) -> "Install":
        """Use an explicit folder if given, otherwise look for the Steam install."""
        if target is None:
            target = target_for_exe(exe_name) if exe_name else GAME
        spec = target_spec(target)
        if directory:
            return Install(directory, exe_name, target=target)
        found = find_install_dir(target)
        if found is None:
            raise TargetError(
                f"could not find {spec.label} in any Steam library; "
                f"pass {spec.dir_flag}"
            )
        return Install(found, exe_name, target=target)
