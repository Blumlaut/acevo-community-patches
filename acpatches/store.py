"""Where patch state and backups live.

One state file per game folder, keyed by the folder path, so two installs never
share a backup. Everything needed to undo a patch is recorded here before the
patch is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import tempfile

SCHEMA = 1


def data_root() -> pathlib.Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
        return pathlib.Path(base) / "ACEVO-Community-Patches"
    base = os.environ.get("XDG_DATA_HOME") or str(pathlib.Path.home() / ".local" / "share")
    return pathlib.Path(base) / "acevo-community-patches"


def install_key(game_dir: str | pathlib.Path) -> str:
    normalised = str(pathlib.Path(game_dir).resolve()).lower().replace("\\", "/")
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:16]


class Store:
    def __init__(self, game_dir: str | pathlib.Path, root: str | pathlib.Path | None = None):
        self.game_dir = str(pathlib.Path(game_dir).resolve())
        self.key = install_key(game_dir)
        self.directory = (pathlib.Path(root) if root else data_root()) / self.key
        self.state_path = self.directory / "state.json"
        self.backup_root = self.directory / "backups"

    # -- state -----------------------------------------------------------
    def load(self) -> dict:
        if not self.state_path.is_file():
            return {"schema": SCHEMA, "game_dir": self.game_dir, "patches": {}}
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"cannot read patch state {self.state_path}: {exc}") from None
        if state.get("schema") != SCHEMA:
            raise RuntimeError(
                f"patch state {self.state_path} has schema {state.get('schema')!r}, "
                f"this build expects {SCHEMA}"
            )
        state.setdefault("patches", {})
        return state

    def save(self, state: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(self.directory), prefix="state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    # -- backups ---------------------------------------------------------
    def backup_file(self, patch_id: str, name: str, data: bytes) -> str:
        """Store a whole file. Returns a path relative to the store directory."""
        target_dir = self.backup_root / patch_id
        target_dir.mkdir(parents=True, exist_ok=True)
        safe = name.replace("\\", "/").replace("/", "__")
        digest = hashlib.sha256(data).hexdigest()[:12]
        target = target_dir / f"{safe}.{digest}.bak"
        with open(target, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return str(target.relative_to(self.directory))

    def read_backup(self, relative: str) -> bytes:
        return (self.directory / relative).read_bytes()

    def drop_backups(self, patch_id: str) -> None:
        import shutil

        folder = self.backup_root / patch_id
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
