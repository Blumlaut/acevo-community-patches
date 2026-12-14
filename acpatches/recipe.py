"""Recipe loading and validation.

A recipe is data, never code. It may only describe byte edits, whole-file
replacements, and the conditions under which they are safe.
"""

from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field

SCHEMA = 1
KINDS = ("bytes", "file", "payload")


class RecipeError(Exception):
    pass


@dataclass
class Change:
    kind: str
    file: str
    container: str | None = None  # optional .kspkg holding `file`
    # kind == "bytes"
    offset: int | None = None
    rva: int | None = None
    anchors: list[str] = field(default_factory=list)
    region: str | None = None
    write_at: int = 0
    expect: bytes = b""
    patch: bytes = b""
    guards: list[bytes] = field(default_factory=list)
    guard_window: int = 128
    # kind == "file" / "payload"
    target: str | None = None
    replace: str | None = None
    sha256_before: str | None = None
    pad: str = "protobuf"

    @property
    def length(self) -> int:
        return max(len(self.patch), 1)


@dataclass
class Game:
    exe: str = "AssettoCorsaEVO.exe"
    # "generic", or a list of build identifiers this patch is made for:
    #   sha256:<64 hex>            the exact executable
    #   build:<8 hex>:<size>       the same build stamp and size
    #   version:<text>             a version string, when the game exposes one
    compatibility: str | list[str] = "generic"
    tested_with: list[str] = field(default_factory=list)  # informational
    builds: list[str] = field(default_factory=list)  # legacy alias

    @property
    def is_generic(self) -> bool:
        return self.compatibility == "generic"


@dataclass
class Recipe:
    id: str
    name: str
    version: str
    path: pathlib.Path
    directory: pathlib.Path
    game: Game = field(default_factory=Game)
    authors: list[str] = field(default_factory=list)
    description: str = ""
    requires: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    schema: int = SCHEMA


def _hex(value, where: str, *, even: bool = True) -> bytes:
    if not isinstance(value, str):
        raise RecipeError(f"{where}: expected a hex string")
    text = value.replace(" ", "").replace(",", "")
    try:
        data = bytes.fromhex(text)
    except ValueError:
        raise RecipeError(f"{where}: {value!r} is not valid hex") from None
    if not data:
        raise RecipeError(f"{where}: empty hex string")
    return data


def _int(value, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecipeError(f"{where}: expected an integer")
    if value < 0:
        raise RecipeError(f"{where}: must not be negative")
    return value


def _str_list(value, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RecipeError(f"{where}: expected a list of strings")
    return list(value)


_IDENTIFIER = re.compile(
    r"^(sha256:[0-9a-fA-F]{64}|build:[0-9a-fA-F]{8}:\d+|version:[^\s]+|steam:\d+)$"
)


def _identifier(value: str, where: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.match(value):
        raise RecipeError(
            f"{where}: expected 'version:<x.y.z>', 'steam:<buildid>', "
            "'sha256:<64 hex>' or 'build:<8 hex>:<size>'"
        )
    return value


def _compatibility(value, where: str) -> str | list[str]:
    if isinstance(value, str):
        if value.strip().lower() != "generic":
            raise RecipeError(f"{where}: use 'generic' or a list of builds")
        return "generic"
    if isinstance(value, list):
        if not value:
            raise RecipeError(f"{where}: a list of builds cannot be empty; use 'generic'")
        return [_identifier(item, f"{where}[{index}]") for index, item in enumerate(value)]
    raise RecipeError(f"{where}: use 'generic' or a list of builds")


def _change(raw: dict, index: int, directory: pathlib.Path) -> Change:
    where = f"changes[{index}]"
    if not isinstance(raw, dict):
        raise RecipeError(f"{where}: expected an object")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise RecipeError(f"{where}.kind: expected one of {', '.join(KINDS)}")

    if kind == "bytes":
        file = raw.get("file")
        if not isinstance(file, str) or not file:
            raise RecipeError(f"{where}.file: expected a relative path")
        locators = [k for k in ("offset", "rva", "anchors") if k in raw]
        if len(locators) != 1:
            raise RecipeError(
                f"{where}: give exactly one of offset, rva, anchors "
                f"(got {', '.join(locators) or 'none'})"
            )
        change = Change(
            kind="bytes",
            file=file,
            expect=_hex(raw.get("expect"), f"{where}.expect"),
            patch=_hex(raw.get("patch"), f"{where}.patch"),
        )
        container = raw.get("container")
        if container is not None:
            if not isinstance(container, str) or not container:
                raise RecipeError(f"{where}.container: expected a package path")
            if "rva" in raw:
                raise RecipeError(f"{where}: rva cannot be used inside a container")
            if "region" in raw:
                raise RecipeError(f"{where}: region cannot be used inside a container")
            change.container = container
        if "offset" in raw:
            change.offset = _int(raw["offset"], f"{where}.offset")
        if "rva" in raw:
            change.rva = _int(raw["rva"], f"{where}.rva")
        if "anchors" in raw:
            anchors = _str_list(raw["anchors"], f"{where}.anchors")
            if not anchors:
                raise RecipeError(f"{where}.anchors: must not be empty")
            change.anchors = anchors
        if "write_at" in raw:
            change.write_at = _int(raw["write_at"], f"{where}.write_at")
        if "region" in raw:
            region = raw["region"]
            if not isinstance(region, str):
                raise RecipeError(f"{where}.region: expected a section name")
            change.region = region
        guards = raw.get("guards") or []
        if not isinstance(guards, list):
            raise RecipeError(f"{where}.guards: expected a list of hex strings")
        change.guards = [
            _hex(g, f"{where}.guards[{i}]") for i, g in enumerate(guards)
        ]
        if "guard_window" in raw:
            change.guard_window = _int(raw["guard_window"], f"{where}.guard_window")
        if len(change.patch) > len(change.expect) and not change.anchors:
            raise RecipeError(
                f"{where}: patch is longer than expect; an anchored pattern is required "
                "so the engine knows what it is overwriting"
            )
        return change

    if kind == "payload":
        container = raw.get("container")
        if not isinstance(container, str) or not container:
            raise RecipeError(f"{where}.container: required for a payload change")
        file = raw.get("file")
        if not isinstance(file, str) or not file:
            raise RecipeError(f"{where}.file: expected the path inside the package")
        replace = raw.get("replace")
        if not isinstance(replace, str) or not replace:
            raise RecipeError(f"{where}.replace: expected a path inside the recipe")
        source = (directory / replace).resolve()
        if not source.is_file():
            raise RecipeError(f"{where}.replace: {replace!r} does not exist in the recipe")
        pad = raw.get("pad") or "protobuf"
        if pad not in ("protobuf", "none"):
            raise RecipeError(f"{where}.pad: expected 'protobuf' or 'none'")
        sha = raw.get("sha256_before")
        if sha is not None and not isinstance(sha, str):
            raise RecipeError(f"{where}.sha256_before: expected a hex digest")
        return Change(
            kind="payload",
            file=file,
            container=container,
            replace=replace,
            pad=pad,
            sha256_before=sha.lower() if sha else None,
        )

    # kind == "file"
    target = raw.get("target")
    replace = raw.get("replace")
    if not isinstance(target, str) or not target:
        raise RecipeError(f"{where}.target: expected a path inside the game folder")
    if not isinstance(replace, str) or not replace:
        raise RecipeError(f"{where}.replace: expected a path inside the recipe")
    source = (directory / replace).resolve()
    if not source.is_file():
        raise RecipeError(f"{where}.replace: {replace!r} does not exist in the recipe")
    if (
        directory.resolve() not in source.parents
        and source != (directory / replace).resolve()
    ):
        raise RecipeError(f"{where}.replace: path escapes the recipe directory")
    sha = raw.get("sha256_before")
    if sha is not None and (
        not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha.lower())
    ):
        raise RecipeError(f"{where}.sha256_before: expected a 64-character hex digest")
    return Change(
        kind="file",
        file=target,
        target=target,
        replace=replace,
        sha256_before=sha.lower() if sha else None,
        patch=b"file",
    )


def load_recipe(path: str | pathlib.Path) -> Recipe:
    path = pathlib.Path(path)
    if path.is_dir():
        path = path / "recipe.json"
    if not path.is_file():
        raise RecipeError(f"recipe not found: {path}")

    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise RecipeError(f"{path}: invalid JSON ({exc})") from None
    if not isinstance(raw, dict):
        raise RecipeError(f"{path}: recipe must be a JSON object")

    if raw.get("schema") != SCHEMA:
        raise RecipeError(
            f"{path}.schema: this build supports schema {SCHEMA}, got {raw.get('schema')!r}"
        )

    rid = raw.get("id")
    if not isinstance(rid, str) or not rid:
        raise RecipeError(f"{path}.id: expected a non-empty string")
    if not all(c.isalnum() or c in "-_." for c in rid):
        raise RecipeError(f"{path}.id: use letters, digits, dash, underscore or dot")

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise RecipeError(f"{path}.name: expected a non-empty string")
    version = raw.get("version")
    if not isinstance(version, str) or not version:
        raise RecipeError(f"{path}.version: expected a non-empty string")

    game_raw = raw.get("game") or {}
    if not isinstance(game_raw, dict):
        raise RecipeError(f"{path}.game: expected an object")
    game = Game(exe=game_raw.get("exe") or "AssettoCorsaEVO.exe")
    if not isinstance(game.exe, str):
        raise RecipeError(f"{path}.game.exe: expected a string")

    compatibility = game_raw.get("compatibility")
    legacy = game_raw.get("builds")
    if compatibility is None:
        compatibility = _str_list(legacy, f"{path}.game.builds") or "generic"
    game.compatibility = _compatibility(compatibility, f"{path}.game.compatibility")
    game.builds = game.compatibility if isinstance(game.compatibility, list) else []
    game.tested_with = [
        _identifier(value, f"{path}.game.tested_with[{index}]")
        for index, value in enumerate(
            _str_list(game_raw.get("tested_with"), f"{path}.game.tested_with")
        )
    ]

    changes_raw = raw.get("changes")
    if not isinstance(changes_raw, list) or not changes_raw:
        raise RecipeError(f"{path}.changes: expected a non-empty list")
    changes = [_change(c, i, path.parent) for i, c in enumerate(changes_raw)]

    recipe = Recipe(
        id=rid,
        name=name,
        version=version,
        path=path,
        directory=path.parent,
        game=game,
        authors=_str_list(raw.get("authors"), f"{path}.authors"),
        description=(raw.get("description") or "").strip()
        if isinstance(raw.get("description") or "", str)
        else "",
        requires=_str_list(raw.get("requires"), f"{path}.requires"),
        conflicts=_str_list(raw.get("conflicts"), f"{path}.conflicts"),
        changes=changes,
    )
    if rid in recipe.requires or rid in recipe.conflicts:
        raise RecipeError(f"{path}: a recipe may not require or conflict with itself")
    return recipe


def discover(directory: str | pathlib.Path) -> list[Recipe]:
    """Load every recipe under a directory (recursively, deterministic order)."""
    root = pathlib.Path(directory)
    found: list[Recipe] = []
    for candidate in sorted(root.rglob("recipe.json")):
        found.append(load_recipe(candidate))
    if not found:
        raise RecipeError(f"no recipes found under {root}")
    seen: dict[str, pathlib.Path] = {}
    for recipe in found:
        if recipe.id in seen:
            raise RecipeError(
                f"duplicate recipe id {recipe.id!r}: {seen[recipe.id]} and {recipe.path}"
            )
        seen[recipe.id] = recipe.path
    return found
