"""Named sets of checked patches and their option values.

Presets are plain JSON in the app's data folder, separate from the per-install
patch state and backups. Loading a preset never writes to the game: it only
restores the checkboxes and option values in the window.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import tempfile

from .store import data_root

SCHEMA = 1


class PresetError(Exception):
    pass


def default_path() -> pathlib.Path:
    return data_root() / "presets.json"


def _validate_name(name: str) -> str:
    if not isinstance(name, str):
        raise PresetError("preset name must be text")
    text = name.strip()
    if not text:
        raise PresetError("preset name cannot be empty")
    if len(text) > 80:
        raise PresetError("preset name is too long (80 characters max)")
    return text


def _validate_patches(patches: dict) -> dict:
    if not isinstance(patches, dict):
        raise PresetError("preset patches must be a mapping")
    clean: dict[str, dict] = {}
    for patch_id, values in patches.items():
        if not isinstance(patch_id, str) or not patch_id:
            raise PresetError("patch ids must be non-empty text")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise PresetError(f"values for {patch_id!r} must be a mapping")
        clean_values: dict[str, int | float] = {}
        for param_id, value in values.items():
            if not isinstance(param_id, str) or not param_id:
                raise PresetError(f"option ids for {patch_id!r} must be non-empty text")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PresetError(f"{patch_id}.{param_id} must be a number")
            if not math.isfinite(float(value)):
                raise PresetError(f"{patch_id}.{param_id} must be finite")
            clean_values[param_id] = value
        clean[patch_id] = clean_values
    return clean


def load(path: str | pathlib.Path | None = None) -> dict[str, dict[str, dict]]:
    """Return {preset name: {patch id: {option id: value}}}."""
    target = pathlib.Path(path) if path is not None else default_path()
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PresetError(f"cannot read presets {target}: {exc}") from None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise PresetError(f"presets file {target} has an unsupported format")
    saved = raw.get("presets")
    if not isinstance(saved, dict):
        raise PresetError(f"presets file {target} has no presets mapping")
    presets: dict[str, dict[str, dict]] = {}
    for name, entry in saved.items():
        try:
            clean_name = _validate_name(name)
            if not isinstance(entry, dict):
                raise PresetError("preset entry must be a mapping")
            presets[clean_name] = _validate_patches(entry.get("patches") or {})
        except PresetError as exc:
            raise PresetError(f"invalid preset {name!r}: {exc}") from None
    return presets


def _write(presets: dict[str, dict[str, dict]], path: str | pathlib.Path | None) -> None:
    target = pathlib.Path(path) if path is not None else default_path()
    payload = {
        "schema": SCHEMA,
        "presets": {
            name: {"patches": patches}
            for name, patches in sorted(presets.items())
        },
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=str(target.parent), prefix="presets-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def save(
    name: str,
    patches: dict[str, dict],
    path: str | pathlib.Path | None = None,
) -> str:
    """Save or replace a preset; returns the trimmed name."""
    clean_name = _validate_name(name)
    clean_patches = _validate_patches(patches)
    existing = load(path)
    existing[clean_name] = clean_patches
    _write(existing, path)
    return clean_name


def delete(name: str, path: str | pathlib.Path | None = None) -> bool:
    """Delete a preset; returns False when it did not exist."""
    clean_name = _validate_name(name)
    existing = load(path)
    if clean_name not in existing:
        return False
    del existing[clean_name]
    _write(existing, path)
    return True
