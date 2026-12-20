"""Fetching the patch library from the project's main branch.

Patches are data, so a patch fix does not need a new app release. The app asks
GitHub for the latest commit that touched `patches/`, and when it differs from
the saved commit it downloads that snapshot and keeps its `patches/` tree under
the user's data folder. Every network and response error leaves the installed
library and the bundled copy untouched.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import shutil
import tempfile
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field

from . import net, updates
from . import recipe as recipes_mod
from .recipe import Recipe, RecipeError
from .store import data_root

REPO = "Blumlaut/acevo-community-patches"
BRANCH = "main"
COMMITS_API = (
    f"https://api.github.com/repos/{REPO}/commits"
    f"?path=patches&sha={BRANCH}&per_page=1"
)
ZIP_URL = f"https://codeload.github.com/{REPO}/zip/{{sha}}"

SCHEMA = 1
_TIMEOUT_SECONDS = 10.0
_MAX_ZIP_BYTES = 64 * 1024 * 1024
_MAX_EXTRACTED_BYTES = 128 * 1024 * 1024
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass
class UpdateReport:
    commit: str = ""
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    library_dir: pathlib.Path | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed)

    def summary(self) -> str:
        parts = []
        if self.added:
            parts.append(f"{len(self.added)} new")
        if self.updated:
            parts.append(f"{len(self.updated)} updated")
        if self.removed:
            parts.append(f"{len(self.removed)} removed")
        text = ", ".join(parts) if parts else "no patch versions changed"
        if self.skipped:
            text += f" ({len(self.skipped)} skipped)"
        return f"Patch library updated: {text}"


# ---------------------------------------------------------------------------
# where things live
# ---------------------------------------------------------------------------


def library_dir() -> pathlib.Path:
    return data_root() / "patches"


def default_state_path() -> pathlib.Path:
    return data_root() / "patches.json"


def bundled_dir() -> pathlib.Path | None:
    """The patches that ship inside the app, for a frozen build or a checkout."""
    import sys

    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        candidates = [
            pathlib.Path(meipass) if meipass else None,
            pathlib.Path(sys.executable).resolve().parent,
            pathlib.Path(sys.executable).resolve().parent / "_internal",
        ]
        for base in candidates:
            if base is not None and (base / "patches").is_dir():
                return base / "patches"
        return None
    source_root = pathlib.Path(__file__).resolve().parents[1]
    candidate = source_root / "patches"
    return candidate if candidate.is_dir() else None


def catalog_dirs(bundled: pathlib.Path | None = None, downloaded: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Bundled patches first, then the downloaded library if it exists."""
    dirs: list[pathlib.Path] = []
    if bundled is None:
        bundled = bundled_dir()
    if bundled is not None and bundled.is_dir():
        dirs.append(bundled)
    target = pathlib.Path(downloaded) if downloaded else library_dir()
    if target.is_dir() and all(target.resolve() != existing.resolve() for existing in dirs):
        dirs.append(target)
    if not dirs:
        dirs.append(target)
    return dirs


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------


def load_state(path: str | pathlib.Path) -> dict:
    try:
        raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return {}
    if not isinstance(raw.get("installed"), dict):
        raw["installed"] = {}
    return raw


def retry_pending(state: dict, app_version: str) -> bool:
    """True when this app version should re-evaluate an already synced commit.

    Recipes skipped because this app was too old are worth downloading again
    after the app updates; without checking the app version, the saved commit
    would hide them forever. State files from builds that did not record the
    app version are retried once so they recover as well.
    """
    if not state or not state.get("commit"):
        return False
    if state.get("app_version") == app_version:
        return False
    if "app_version" not in state:
        return True
    return bool(state.get("skipped"))


def save_state(path: str | pathlib.Path, state: dict) -> None:
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"schema": SCHEMA, **state}, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix="patches-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------
# network
# ---------------------------------------------------------------------------


def _get(url: str, *, timeout: float, opener, max_bytes: int) -> bytes:
    open_url = opener or net.open_url
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "ACEVO-Community-Patches",
        },
    )
    with open_url(request, timeout=timeout) as response:
        raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("response is larger than expected")
    return raw


def latest_commit_sha(payload: bytes | str) -> str:
    """Extract the head commit SHA from a commits-for-path JSON response."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    data = json.loads(payload)
    if not isinstance(data, list) or not data:
        raise ValueError("no commits for patches")
    first = data[0]
    sha = first.get("sha") if isinstance(first, dict) else None
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ValueError("commit response has no sha")
    return sha


def fetch_latest_sha(
    opener=None,
    timeout: float = _TIMEOUT_SECONDS,
) -> str:
    """Ask GitHub for the newest commit that touched `patches/` on main."""
    raw = _get(COMMITS_API, timeout=timeout, opener=opener, max_bytes=64 * 1024)
    return latest_commit_sha(raw)


def fetch_snapshot(sha: str, dest: pathlib.Path, *, timeout: float = _TIMEOUT_SECONDS, opener=None) -> pathlib.Path:
    """Download the repo snapshot for one commit to a file."""
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ValueError(f"not a commit sha: {sha!r}")
    raw = _get(ZIP_URL.format(sha=sha), timeout=timeout, opener=opener, max_bytes=_MAX_ZIP_BYTES)
    dest.write_bytes(raw)
    return dest


# ---------------------------------------------------------------------------
# snapshot extraction and validation
# ---------------------------------------------------------------------------


def _member_parts(name: str) -> list[str] | None:
    """Parts below `patches/` for a zip member, or None for anything else."""
    cleaned = name.replace("\\", "/")
    if cleaned.startswith("/") or (len(cleaned) > 1 and cleaned[1] == ":"):
        raise ValueError(f"unsafe path in snapshot: {name!r}")
    raw_parts = cleaned.split("/")
    if any(part == ".." for part in raw_parts):
        raise ValueError(f"unsafe path in snapshot: {name!r}")
    parts = [part for part in raw_parts if part not in ("", ".")]
    if len(parts) < 3 or parts[1] != "patches":
        return None
    return parts[2:]


def extract_patches(zip_path: str | pathlib.Path, destination: str | pathlib.Path) -> int:
    """Write only the `patches/` tree of a snapshot zip into destination."""
    destination = pathlib.Path(destination)
    total = 0
    written = 0
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            parts = _member_parts(info.filename)
            if parts is None:
                continue
            total += info.file_size
            if total > _MAX_EXTRACTED_BYTES:
                raise ValueError("snapshot is too large to extract")
            target = destination.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out, 64 * 1024)
            written += 1
    return written


def _load_recipes(root: pathlib.Path) -> dict[str, Recipe]:
    found: dict[str, Recipe] = {}
    if not root.is_dir():
        return found
    for candidate in sorted(root.rglob("recipe.json")):
        try:
            recipe = recipes_mod.load_recipe(candidate)
        except RecipeError:
            continue
        found.setdefault(recipe.id, recipe)
    return found


def _skip_reason(recipe: Recipe, bundled: dict[str, Recipe], app_version: str) -> str | None:
    if recipe.min_app:
        try:
            if updates.is_newer(app_version, recipe.min_app):
                return f"needs app v{recipe.min_app} or newer"
        except ValueError:
            return f"invalid min_app {recipe.min_app!r}"
    bundled_recipe = bundled.get(recipe.id)
    if bundled_recipe is not None:
        try:
            if updates.is_newer(recipe.version, bundled_recipe.version):
                return "bundled copy is newer"
        except ValueError:
            pass
    return None


def prepare_staging(
    staging: str | pathlib.Path,
    bundled_root: str | pathlib.Path | None,
    app_version: str,
    previous_root: str | pathlib.Path | None = None,
) -> tuple[dict[str, Recipe], list[str]]:
    """Drop recipes this app cannot run, and ones a newer bundled copy replaces.

    A skipped recipe keeps the copy from the previous library when there is one,
    so an app that is too old to read a new recipe still sees the older version
    it could run before.
    """
    staging = pathlib.Path(staging)
    bundled = _load_recipes(pathlib.Path(bundled_root)) if bundled_root else {}
    kept: dict[str, Recipe] = {}
    skipped: list[str] = []
    for candidate in sorted(staging.rglob("recipe.json")):
        folder = candidate.parent
        relative = folder.relative_to(staging)
        try:
            recipe = recipes_mod.load_recipe(candidate)
        except RecipeError as exc:
            skipped.append(f"{folder.name}: {exc}")
            _keep_previous_copy(staging, folder, relative, previous_root, kept)
            continue
        reason = _skip_reason(recipe, bundled, app_version)
        if reason is not None:
            skipped.append(f"{recipe.id}: {reason}")
            _keep_previous_copy(staging, folder, relative, previous_root, kept)
            continue
        kept[recipe.id] = recipe
    return kept, skipped


def _keep_previous_copy(
    staging: pathlib.Path,
    folder: pathlib.Path,
    relative: pathlib.Path,
    previous_root: str | pathlib.Path | None,
    kept: dict[str, Recipe],
) -> None:
    """Replace a skipped recipe folder with the previous library's copy, if any."""
    _rule_if_safe(staging, folder)
    if previous_root is None:
        return
    source = pathlib.Path(previous_root) / relative
    if not (source / "recipe.json").is_file():
        return
    try:
        shutil.copytree(source, folder)
        previous = recipes_mod.load_recipe(folder / "recipe.json")
    except (OSError, RecipeError):
        shutil.rmtree(folder, ignore_errors=True)
        return
    if previous.id in kept:
        shutil.rmtree(folder, ignore_errors=True)
        return
    kept[previous.id] = previous


def _rule_if_safe(staging: pathlib.Path, folder: pathlib.Path) -> None:
    resolved = folder.resolve()
    if resolved == staging.resolve():
        return
    shutil.rmtree(folder, ignore_errors=True)


def install_staging(staging: str | pathlib.Path, target: str | pathlib.Path) -> None:
    """Swap the staged tree into place, keeping the old one until the swap works."""
    staging = pathlib.Path(staging)
    target = pathlib.Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.with_name(f"{target.name}.old-{uuid.uuid4().hex[:8]}")
    if target.exists():
        target.rename(backup)
    try:
        staging.rename(target)
    except OSError:
        if backup.exists() and not target.exists():
            backup.rename(target)
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


# ---------------------------------------------------------------------------
# the update itself
# ---------------------------------------------------------------------------


def install_snapshot(
    sha: str,
    *,
    bundled_root: str | pathlib.Path | None = None,
    target_dir: str | pathlib.Path | None = None,
    state_path: str | pathlib.Path | None = None,
    app_version: str,
    opener=None,
    timeout: float = _TIMEOUT_SECONDS,
) -> UpdateReport:
    """Download one commit's patches and make them the installed library."""
    if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ValueError(f"not a commit sha: {sha!r}")
    target = pathlib.Path(target_dir) if target_dir else library_dir()
    state_file = pathlib.Path(state_path) if state_path else default_state_path()
    previous = load_state(state_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    old_versions = {str(k): str(v) for k, v in (previous.get("installed") or {}).items()}

    report = UpdateReport(commit=sha, library_dir=target)
    with tempfile.TemporaryDirectory(dir=str(target.parent), prefix="patches-sync-") as work:
        work_dir = pathlib.Path(work)
        zip_path = work_dir / "snapshot.zip"
        fetch_snapshot(sha, zip_path, timeout=timeout, opener=opener)
        staging = work_dir / "staging"
        extract_patches(zip_path, staging)
        kept, skipped = prepare_staging(
            staging, bundled_root, app_version, previous_root=target
        )
        report.skipped = skipped
        if kept:
            install_staging(staging, target)
            new_versions = {rid: recipe.version for rid, recipe in kept.items()}
        else:
            # Nothing in this snapshot runs on this app version yet. Keep the
            # installed library and remember the commit so the next launch does
            # not ask again; an app update will retry it.
            new_versions = dict(old_versions)

    report.added = sorted(rid for rid in new_versions if rid not in old_versions)
    report.updated = sorted(
        rid
        for rid, version in new_versions.items()
        if rid in old_versions and old_versions[rid] != version
    )
    report.removed = sorted(rid for rid in old_versions if rid not in new_versions)
    save_state(
        state_file,
        {
            "commit": sha,
            "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "app_version": app_version,
            "skipped": report.skipped,
            "installed": new_versions,
        },
    )
    return report
