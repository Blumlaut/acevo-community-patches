"""Recipe loading and validation.

A recipe is data, never code. It may only describe byte edits, whole-file
replacements, and the conditions under which they are safe.
"""

from __future__ import annotations

import copy
import json
import math
import pathlib
import re
import struct
from dataclasses import dataclass, field

from . import target as target_mod, updates

SCHEMA = 2
SUPPORTED_SCHEMAS = (1, 2)
KINDS = ("bytes", "file", "payload", "loose")
STATES = ("active", "deprecated")
PREVIEW_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


class RecipeError(Exception):
    pass


ENCODINGS = ("float32le", "float64le", "int32le", "uint32le")
_PARAM_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class ValueSlot:
    """A fixed-width parameter value embedded in a byte patch."""

    param: str
    encoding: str = "float32le"


def encode_value(value, encoding: str, where: str) -> bytes:
    try:
        if encoding == "float32le":
            return struct.pack("<f", float(value))
        if encoding == "float64le":
            return struct.pack("<d", float(value))
        if encoding == "int32le":
            return struct.pack("<i", int(value))
        if encoding == "uint32le":
            return struct.pack("<I", int(value))
    except (OverflowError, struct.error, TypeError, ValueError):
        raise RecipeError(f"{where}: value {value!r} does not fit {encoding}") from None
    raise RecipeError(f"{where}: unknown encoding {encoding!r}")


@dataclass
class Parameter:
    """A numeric, bounded option a patch exposes to the user."""

    id: str
    label: str
    type: str
    default: float | int
    minimum: float | int
    maximum: float | int
    step: float | int
    unit: str = ""
    help: str = ""

    def coerce(self, value, where: str = ""):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RecipeError(f"{where or self.id}: expected a number")
        if not math.isfinite(value):
            raise RecipeError(f"{where or self.id}: must be a finite number")
        if self.type == "integer":
            if isinstance(value, float) and not value.is_integer():
                raise RecipeError(f"{where or self.id}: expected a whole number")
            value = int(value)
        else:
            value = float(value)
        if value < self.minimum or value > self.maximum:
            raise RecipeError(
                f"{where or self.id}: {value:g} is outside "
                f"{self.minimum:g}..{self.maximum:g}"
            )
        return value

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "default": self.default,
            "min": self.minimum,
            "max": self.maximum,
            "step": self.step,
            "unit": self.unit,
            "help": self.help,
        }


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
    segments: list[bytes | ValueSlot] | None = None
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

    def resolve_segments(self, values: dict) -> bytes | None:
        if self.segments is None:
            return None
        out = bytearray()
        for index, segment in enumerate(self.segments):
            if isinstance(segment, bytes):
                out += segment
            else:
                try:
                    value = values[segment.param]
                except KeyError:
                    raise RecipeError(f"missing value for parameter {segment.param!r}") from None
                out += encode_value(value, segment.encoding, f"patch segment {index}")
        return bytes(out)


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
class Variant:
    """One complete change set for a set of game builds."""

    compatibility: list[str]
    changes: list[Change] = field(default_factory=list)


@dataclass
class Recipe:
    id: str
    name: str
    version: str
    path: pathlib.Path
    directory: pathlib.Path
    state: str = "active"
    game: Game = field(default_factory=Game)
    authors: list[str] = field(default_factory=list)
    description: str = ""
    preview: str | None = None
    requires: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    variants: list[Variant] = field(default_factory=list)
    parameters: list[Parameter] = field(default_factory=list)
    values: dict = field(default_factory=dict)
    schema: int = SCHEMA
    min_app: str = ""

    @property
    def deprecated(self) -> bool:
        return self.state == "deprecated"

    @property
    def target(self) -> str:
        """Which install this recipe patches: the game or the dedicated server."""
        return target_mod.target_for_exe(self.game.exe)

    @property
    def target_label(self) -> str:
        return target_mod.target_spec(self.target).label

    @property
    def preview_path(self) -> pathlib.Path | None:
        return (self.directory / self.preview) if self.preview else None

    def parameter_map(self) -> dict[str, Parameter]:
        return {p.id: p for p in self.parameters}

    @property
    def all_changes(self) -> list[Change]:
        """Every change, across variants as well as single-build recipes."""
        if not self.variants:
            return self.changes
        return [change for variant in self.variants for change in variant.changes]

    def resolve_for(self, identifiers: set[str]) -> tuple["Recipe", str | None]:
        """Pick the variant matching one game build, or explain why not."""
        if not self.variants:
            return self, None
        matches = [
            variant
            for variant in self.variants
            if set(variant.compatibility) & identifiers
        ]
        if len(matches) == 1:
            clone = copy.copy(self)
            clone.changes = list(matches[0].changes)
            clone.variants = []
            return clone, None
        if not matches:
            return self, "no variant matches this game version"
        return self, "multiple variants match this game version"

    def with_values(self, overrides: dict | None = None) -> "Recipe":
        """Return a copy with parameter values resolved into every byte patch."""
        base = dict(self.values) or {p.id: p.default for p in self.parameters}
        merged = dict(base)
        for pid, value in (overrides or {}).items():
            parameter = self.parameter_map().get(pid)
            if parameter is None:
                raise RecipeError(f"unknown parameter {pid!r} for patch {self.id!r}")
            merged[pid] = parameter.coerce(value, f"{self.id}.{pid}")
        # Every declared parameter must have a value, including when a caller
        # starts from a recipe that has never been resolved.
        for parameter in self.parameters:
            merged.setdefault(parameter.id, parameter.default)

        def resolve_changes(changes: list[Change]) -> list[Change]:
            out: list[Change] = []
            for change in changes:
                new_change = copy.copy(change)
                if new_change.segments is not None:
                    resolved = new_change.resolve_segments(merged)
                    if len(resolved) != len(new_change.expect):
                        raise RecipeError(
                            f"parameterized patch for {change.file!r} is "
                            f"{len(resolved)} bytes, expect is {len(new_change.expect)}"
                        )
                    new_change.patch = resolved
                out.append(new_change)
            return out

        clone = copy.copy(self)
        clone.parameters = list(self.parameters)
        clone.values = merged
        clone.changes = resolve_changes(self.changes)
        clone.variants = [
            Variant(list(variant.compatibility), resolve_changes(variant.changes))
            for variant in self.variants
        ]
        return clone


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


def _number(value, where: str, *, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RecipeError(f"{where}: expected a number")
    if not math.isfinite(value):
        raise RecipeError(f"{where}: must be a finite number")
    if integer:
        if isinstance(value, float) and not value.is_integer():
            raise RecipeError(f"{where}: expected a whole number")
        return int(value)
    return float(value)


def _parameters(raw, where: str) -> list[Parameter]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RecipeError(f"{where}: expected a list")
    out: list[Parameter] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        at = f"{where}[{index}]"
        if not isinstance(item, dict):
            raise RecipeError(f"{at}: expected an object")
        pid = item.get("id")
        if not isinstance(pid, str) or not _PARAM_ID.match(pid):
            raise RecipeError(f"{at}.id: expected letters, digits and underscores")
        if pid in seen:
            raise RecipeError(f"{at}.id: duplicate parameter {pid!r}")
        seen.add(pid)
        ptype = item.get("type", "float")
        if ptype not in ("float", "number", "integer", "int"):
            raise RecipeError(f"{at}.type: expected 'float' or 'integer'")
        ptype = "integer" if ptype in ("integer", "int") else "float"
        label = item.get("label", pid)
        if not isinstance(label, str) or not label:
            raise RecipeError(f"{at}.label: expected a non-empty string")
        if "default" not in item or "min" not in item or "max" not in item:
            raise RecipeError(f"{at}: default, min and max are required")
        default = _number(item["default"], f"{at}.default", integer=ptype == "integer")
        minimum = _number(item["min"], f"{at}.min", integer=ptype == "integer")
        maximum = _number(item["max"], f"{at}.max", integer=ptype == "integer")
        if minimum >= maximum:
            raise RecipeError(f"{at}: min must be less than max")
        if default < minimum or default > maximum:
            raise RecipeError(f"{at}: default must be between min and max")
        step = item.get("step", 1 if ptype == "integer" else 0.1)
        step = _number(step, f"{at}.step", integer=ptype == "integer")
        if step <= 0:
            raise RecipeError(f"{at}.step: must be greater than zero")
        unit = item.get("unit", "")
        if not isinstance(unit, str):
            raise RecipeError(f"{at}.unit: expected a string")
        help_text = item.get("help", "")
        if not isinstance(help_text, str):
            raise RecipeError(f"{at}.help: expected a string")
        out.append(
            Parameter(
                id=pid,
                label=label,
                type=ptype,
                default=default,
                minimum=minimum,
                maximum=maximum,
                step=step,
                unit=unit,
                help=help_text,
            )
        )
    return out



def _preview(raw, directory: pathlib.Path, where: str) -> str | None:
    if raw is None:
        for name in ("preview.png", "preview.jpg", "preview.jpeg", "preview.webp"):
            if (directory / name).is_file():
                return name
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise RecipeError(f"{where}: expected a relative image path")
    rel = pathlib.Path(raw)
    if rel.is_absolute() or ".." in rel.parts:
        raise RecipeError(f"{where}: preview must stay inside the recipe folder")
    if rel.suffix.lower() not in PREVIEW_EXTENSIONS:
        raise RecipeError(f"{where}: expected a PNG, JPEG or WebP image")
    folder = directory.resolve()
    source = (directory / rel).resolve()
    if folder not in source.parents:
        raise RecipeError(f"{where}: preview must stay inside the recipe folder")
    if not source.is_file():
        raise RecipeError(f"{where}: {raw!r} does not exist in the recipe")
    return rel.as_posix()


def _patch(raw, where: str, parameters: dict[str, Parameter]) -> tuple[bytes, list | None]:
    if isinstance(raw, str):
        return _hex(raw, where), None
    if not isinstance(raw, list):
        raise RecipeError(f"{where}: expected a hex string or a list of segments")
    segments: list[bytes | ValueSlot] = []
    used_parameter = False
    for index, item in enumerate(raw):
        at = f"{where}[{index}]"
        if isinstance(item, str):
            segments.append(_hex(item, at))
            continue
        if not isinstance(item, dict):
            raise RecipeError(f"{at}: expected a hex string or a parameter object")
        pid = item.get("param")
        if not isinstance(pid, str) or not pid:
            raise RecipeError(f"{at}.param: expected a parameter id")
        parameter = parameters.get(pid)
        if parameter is None:
            raise RecipeError(f"{at}.param: unknown parameter {pid!r}")
        encoding = item.get("as", "float32le")
        if encoding not in ENCODINGS:
            raise RecipeError(f"{at}.as: expected one of {', '.join(ENCODINGS)}")
        if parameter.type == "integer" and encoding in ("float32le", "float64le"):
            raise RecipeError(
                f"{at}.as: an integer parameter cannot use {encoding}"
            )
        if parameter.type == "float" and encoding not in ("float32le", "float64le"):
            raise RecipeError(
                f"{at}.as: a float parameter must use float32le or float64le"
            )
        segments.append(ValueSlot(pid, encoding))
        used_parameter = True
    if not used_parameter:
        raise RecipeError(f"{where}: a segment list must contain at least one parameter")
    return b"", segments


def _change(
    raw: dict,
    index: int,
    directory: pathlib.Path,
    parameters: dict[str, Parameter],
    where: str | None = None,
) -> Change:
    where = where or f"changes[{index}]"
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
        patch, segments = _patch(raw.get("patch"), f"{where}.patch", parameters)
        change = Change(
            kind="bytes",
            file=file,
            expect=_hex(raw.get("expect"), f"{where}.expect"),
            patch=patch,
            segments=segments,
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
        if (
            change.segments is None
            and len(change.patch) > len(change.expect)
            and not change.anchors
        ):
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
        if pad not in ("protobuf", "whitespace", "none"):
            raise RecipeError(
                f"{where}.pad: expected 'protobuf', 'whitespace' or 'none'"
            )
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

    if kind == "loose":
        target = raw.get("target")
        replace = raw.get("replace")
        if not isinstance(target, str) or not target:
            raise RecipeError(f"{where}.target: expected a path inside the game folder")
        if not isinstance(replace, str) or not replace:
            raise RecipeError(f"{where}.replace: expected a path inside the recipe")
        source = (directory / replace).resolve()
        if not source.is_file():
            raise RecipeError(f"{where}.replace: {replace!r} does not exist in the recipe")
        if directory.resolve() not in source.parents:
            raise RecipeError(f"{where}.replace: path escapes the recipe directory")
        return Change(
            kind="loose",
            file=target,
            target=target,
            replace=replace,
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

    schema = raw.get("schema")
    if schema not in SUPPORTED_SCHEMAS:
        raise RecipeError(
            f"{path}.schema: this build supports schema "
            f"{', '.join(str(item) for item in SUPPORTED_SCHEMAS)}, got {schema!r}"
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
    min_app = _min_app(raw.get("min_app"), f"{path}.min_app")
    state = raw.get("state", "active")
    if state not in STATES:
        raise RecipeError(
            f"{path}.state: expected one of {', '.join(STATES)}, got {state!r}"
        )
    if "deprecated" in raw:
        deprecated = raw["deprecated"]
        if not isinstance(deprecated, bool):
            raise RecipeError(f"{path}.deprecated: expected true or false")
        if "state" not in raw:
            state = "deprecated" if deprecated else "active"
        elif deprecated != (state == "deprecated"):
            raise RecipeError(
                f"{path}: state {state!r} and deprecated {deprecated!r} disagree"
            )

    game_raw = raw.get("game") or {}
    if not isinstance(game_raw, dict):
        raise RecipeError(f"{path}.game: expected an object")
    game = Game(exe=game_raw.get("exe") or "AssettoCorsaEVO.exe")
    if not isinstance(game.exe, str):
        raise RecipeError(f"{path}.game.exe: expected a string")

    compatibility = game_raw.get("compatibility")
    legacy = game_raw.get("builds")
    explicit_compatibility = compatibility is not None or legacy is not None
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

    parameters = _parameters(raw.get("parameters"), f"{path}.parameters")
    parameter_map = {p.id: p for p in parameters}

    variants: list[Variant] = []
    changes: list[Change] = []
    variants_raw = raw.get("variants")
    if variants_raw is not None:
        if schema != 2:
            raise RecipeError(f"{path}.variants: requires schema 2")
        if "changes" in raw:
            raise RecipeError(f"{path}: use either changes or variants, not both")
        if not isinstance(variants_raw, list) or not variants_raw:
            raise RecipeError(f"{path}.variants: expected a non-empty list")
        seen_compatibility: dict[str, str] = {}
        derived_compatibility: list[str] = []
        for vi, variant_raw in enumerate(variants_raw):
            at = f"{path}.variants[{vi}]"
            if not isinstance(variant_raw, dict):
                raise RecipeError(f"{at}: expected an object")
            variant_compat = _compatibility(
                variant_raw.get("compatibility"), f"{at}.compatibility"
            )
            if variant_compat == "generic":
                raise RecipeError(
                    f"{at}.compatibility: variants need build identifiers, not 'generic'"
                )
            for identifier in variant_compat:
                if identifier in seen_compatibility:
                    raise RecipeError(
                        f"{at}.compatibility: {identifier!r} is already used by "
                        f"{seen_compatibility[identifier]}"
                    )
                seen_compatibility[identifier] = at
                if identifier not in derived_compatibility:
                    derived_compatibility.append(identifier)
            variant_changes_raw = variant_raw.get("changes")
            if not isinstance(variant_changes_raw, list) or not variant_changes_raw:
                raise RecipeError(f"{at}.changes: expected a non-empty list")
            variant_changes = [
                _change(
                    c,
                    ci,
                    path.parent,
                    parameter_map,
                    f"{at}.changes[{ci}]",
                )
                for ci, c in enumerate(variant_changes_raw)
            ]
            variants.append(Variant(variant_compat, variant_changes))
        if explicit_compatibility:
            if game.compatibility == "generic" or set(game.compatibility) != set(
                derived_compatibility
            ):
                raise RecipeError(
                    f"{path}.game.compatibility: must match the builds listed in "
                    "variants"
                )
        else:
            game.compatibility = derived_compatibility
            game.builds = list(derived_compatibility)
    else:
        changes_raw = raw.get("changes")
        if not isinstance(changes_raw, list) or not changes_raw:
            raise RecipeError(f"{path}.changes: expected a non-empty list")
        changes = [
            _change(c, i, path.parent, parameter_map)
            for i, c in enumerate(changes_raw)
        ]

    recipe = Recipe(
        id=rid,
        name=name,
        version=version,
        path=path,
        directory=path.parent,
        state=state,
        game=game,
        authors=_str_list(raw.get("authors"), f"{path}.authors"),
        description=(raw.get("description") or "").strip()
        if isinstance(raw.get("description") or "", str)
        else "",
        preview=_preview(raw.get("preview"), path.parent, f"{path}.preview"),
        requires=_str_list(raw.get("requires"), f"{path}.requires"),
        conflicts=_str_list(raw.get("conflicts"), f"{path}.conflicts"),
        changes=changes,
        variants=variants,
        parameters=parameters,
        min_app=min_app,
        schema=schema,
    )
    used_parameters = {
        segment.param
        for change in recipe.all_changes
        for segment in (change.segments or [])
        if isinstance(segment, ValueSlot)
    }
    unused = [parameter.id for parameter in recipe.parameters if parameter.id not in used_parameters]
    if unused:
        raise RecipeError(
            f"{path}.parameters: unused parameter(s): {', '.join(sorted(unused))}"
        )
    # Resolve the defaults once so callers that ignore parameters still see a
    # complete, length-checked patch; with_values() validates overrides later.
    recipe = recipe.with_values({})
    if rid in recipe.requires or rid in recipe.conflicts:
        raise RecipeError(f"{path}: a recipe may not require or conflict with itself")
    return recipe


def _min_app(value, where: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise RecipeError(f"{where}: expected a version string such as '0.9.0'")
    try:
        updates.parse_version(value)
    except ValueError:
        raise RecipeError(f"{where}: {value!r} is not a simple version") from None
    return value.strip().lstrip("vV")


def _discover_dir(root: pathlib.Path) -> list[Recipe]:
    found: list[Recipe] = []
    for candidate in sorted(root.rglob("recipe.json")):
        found.append(load_recipe(candidate))
    seen: dict[str, pathlib.Path] = {}
    for recipe in found:
        if recipe.id in seen:
            raise RecipeError(
                f"duplicate recipe id {recipe.id!r}: {seen[recipe.id]} and {recipe.path}"
            )
        seen[recipe.id] = recipe.path
    return found


def discover(directory: str | pathlib.Path) -> list[Recipe]:
    """Load every recipe under a directory (recursively, deterministic order)."""
    root = pathlib.Path(directory)
    found = _discover_dir(root)
    if not found:
        raise RecipeError(f"no recipes found under {root}")
    return found


def _newer_recipe(new: Recipe, old: Recipe) -> bool:
    """True only when both recipe versions parse and ``new`` is newer."""
    try:
        return updates.is_newer(old.version, new.version)
    except ValueError:
        return False


def discover_many(directories) -> list[Recipe]:
    """Load several library roots; the newer recipe wins, earlier roots break ties."""
    merged: dict[str, Recipe] = {}
    for directory in directories:
        root = pathlib.Path(directory)
        if not root.is_dir():
            continue
        for recipe in _discover_dir(root):
            existing = merged.get(recipe.id)
            if existing is None or _newer_recipe(recipe, existing):
                merged[recipe.id] = recipe
    if not merged:
        raise RecipeError("no recipes found")
    return list(merged.values())
