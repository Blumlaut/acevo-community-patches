"""Verify patch recipes against a baseline and a new game executable.

The normal engine only proves that a recipe's anchor still matches. It cannot
tell that a relative CALL, JMP or RIP-relative operand in inserted code now
points somewhere completely different because the game's code moved around.
This module compares each recipe's variant for the old and new builds and
checks those targets against the baseline, so a game update cannot silently
leave stale addresses behind.
"""

from __future__ import annotations

import hashlib
import pathlib
import re
import struct
from dataclasses import dataclass, field

from . import engine, kspkg, pe as pemod, recipe as recipemod, target

_JUMP_PREFIXES = ("j", "loop")
_TERMINATORS = frozenset(("ret", "retf", "iret", "iretq", "int3", "ud2", "hlt"))


class VerifyError(Exception):
    pass


@dataclass
class RecipeCheck:
    recipe_id: str
    version: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    changes_checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class _CleanExe:
    path: pathlib.Path
    data: bytes
    pe: pemod.PE64
    sha256: str
    version: str | None
    identifiers: set[str]
    imports: dict[int, str]

    @property
    def base(self) -> int:
        return self.pe.image_base

    @property
    def label(self) -> str:
        return self.version or f"build {self.pe.timestamp:08x}"


def _section_name(image: _CleanExe, address: int) -> str | None:
    rva = address - image.base
    for section in image.pe.sections:
        if section.va <= rva < section.va + section.vsize:
            return section.name
    return None


def _read_c_string(data: bytes, offset: int, limit: int = 256) -> str | None:
    if offset < 0 or offset >= len(data):
        return None
    end = data.find(b"\0", offset, min(len(data), offset + limit))
    if end < 0:
        end = min(len(data), offset + limit)
    try:
        return data[offset:end].decode("ascii")
    except UnicodeDecodeError:
        return None


def _read_imports(data: bytes, image: pemod.PE64) -> dict[int, str]:
    """Map import-address-table slot RVAs to ``dll!name`` strings."""
    try:
        e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
        opt = e_lfanew + 4 + 20
        if struct.unpack_from("<I", data, opt + 108)[0] <= 1:
            return {}
        import_rva, _ = struct.unpack_from("<II", data, opt + 120)
        if not import_rva:
            return {}
        off = image.rva_to_offset(import_rva)
    except (struct.error, pemod.PEError):
        return {}

    imports: dict[int, str] = {}
    while off + 20 <= len(data):
        original_thunk, _stamp, _forwarder, name_rva, first_thunk = struct.unpack_from(
            "<IIIII", data, off
        )
        if not (original_thunk or name_rva or first_thunk):
            break
        try:
            name_off = image.rva_to_offset(name_rva)
        except pemod.PEError:
            name_off = -1
        dll = _read_c_string(data, name_off) if name_off >= 0 else None
        thunk_rva = original_thunk or first_thunk
        if thunk_rva and first_thunk:
            try:
                thunk_off = image.rva_to_offset(thunk_rva)
            except pemod.PEError:
                thunk_off = -1
            index = 0
            while thunk_off >= 0 and index < 10000:
                at = thunk_off + index * 8
                if at + 8 > len(data):
                    break
                value = struct.unpack_from("<Q", data, at)[0]
                if not value:
                    break
                if value & (1 << 63):
                    symbol = f"#{value & 0xFFFF}"
                else:
                    try:
                        symbol_off = image.rva_to_offset(value)
                    except pemod.PEError:
                        symbol_off = -1
                    symbol = (
                        _read_c_string(data, symbol_off + 2)
                        if symbol_off >= 0
                        else None
                    )
                if symbol:
                    imports[first_thunk + index * 8] = (
                        f"{dll}!{symbol}" if dll else symbol
                    )
                index += 1
        off += 20
    return imports


def _load_exe(path: str | pathlib.Path) -> _CleanExe:
    exe_path = pathlib.Path(path)
    try:
        data = exe_path.read_bytes()
    except OSError as exc:
        raise VerifyError(f"cannot read {exe_path}: {exc}") from None
    try:
        image = pemod.PE64(str(exe_path), data)
    except pemod.PEError as exc:
        raise VerifyError(f"{exe_path}: not a PE executable ({exc})") from None
    digest = hashlib.sha256(data).hexdigest()
    version = target.image_version(data)
    identifiers = {
        f"sha256:{digest}",
        f"build:{image.timestamp:08x}:{len(data)}",
    }
    if version:
        identifiers.add(f"version:{version}")
        identifiers.add(f"version:{version.split('+', 1)[0]}")
    return _CleanExe(
        path=exe_path,
        data=data,
        pe=image,
        sha256=digest,
        version=version,
        identifiers=identifiers,
        imports=_read_imports(data, image),
    )


def _capstone():
    try:
        import capstone
        from capstone.x86_const import X86_OP_IMM, X86_OP_MEM, X86_REG_RIP
    except ImportError:
        raise VerifyError(
            'verifying updates needs capstone: pip install -e ".[verify]"'
        ) from None
    return capstone, X86_OP_IMM, X86_OP_MEM, X86_REG_RIP


class _Decoder:
    def __init__(self, cs, x86_imm: int, x86_mem: int, rip: int):
        self.cs = cs
        self.imm = x86_imm
        self.mem = x86_mem
        self.rip = rip
        self.md = cs.Cs(cs.CS_ARCH_X86, cs.CS_MODE_64)
        self.md.detail = True

    def one(self, data: bytes, address: int, offset: int = 0):
        chunk = data[offset : offset + 16]
        if not chunk:
            return None
        ins = next(self.md.disasm(chunk, address), None)
        if ins is None or ins.address != address or ins.size <= 0:
            return None
        return ins

    def is_branch(self, ins) -> bool:
        mnemonic = ins.mnemonic
        return (
            mnemonic == "call"
            or mnemonic == "jmp"
            or any(mnemonic.startswith(prefix) for prefix in _JUMP_PREFIXES)
        )

    def direct_target(self, ins) -> int | None:
        if ins.operands and ins.operands[0].type == self.imm:
            return ins.operands[0].imm
        return None

    def rip_targets(self, ins) -> list[tuple[int, int]]:
        """(operand index, absolute target) for RIP-relative memory operands."""
        out = []
        for index, operand in enumerate(ins.operands):
            if operand.type == self.mem and operand.mem.base == self.rip:
                out.append((index, ins.address + ins.size + operand.mem.disp))
        return out

    def signature(self, ins, *, keep_values: bool) -> str:
        text = ins.op_str
        text = re.sub(r"\brip\s*[+-]\s*0x[0-9a-fA-F]+", "rip", text)
        if self.is_branch(ins) and ins.operands and ins.operands[0].type == self.imm:
            text = re.sub(r"0x[0-9a-fA-F]+", "<target>", text, count=1)
        if not keep_values:
            text = re.sub(r"0x[0-9a-fA-F]+", "<n>", text)
            text = re.sub(r"\b\d+\b", "<n>", text)
            registers = set()
            for operand in ins.operands:
                if operand.type == self.cs.x86_const.X86_OP_REG:
                    registers.add(operand.reg)
                elif operand.type == self.mem:
                    if operand.mem.base:
                        registers.add(operand.mem.base)
                    if operand.mem.index:
                        registers.add(operand.mem.index)
            for reg in registers:
                name = self.md.reg_name(reg)
                if name and name not in ("rip", "eip"):
                    text = re.sub(rf"\b{re.escape(name)}\b", "<reg>", text)
        text = " ".join(text.split())
        return f"{ins.mnemonic} {text}".strip()


def _section_name_for_offset(image: pemod.PE64, offset: int) -> str | None:
    for section in image.sections:
        if section.roff <= offset < section.roff + section.rsize:
            return section.name
    return None


def _clean_site(image: _CleanExe, change: recipemod.Change) -> tuple[int | None, str]:
    offset, state, detail = engine._locate_bytes(change, image.data, image.pe)
    if state != engine.CLEAN:
        return None, detail or state
    return offset, ""


def _internal_location(
    address: int, code_changes: dict[int, tuple[int, bytes]]
) -> tuple[int, int] | None:
    for index, (site_address, code) in code_changes.items():
        if site_address <= address < site_address + len(code):
            return index, address - site_address
    return None


def _decode_variant(
    code_changes: dict[int, tuple[int, bytes]], decoder: _Decoder
) -> tuple[dict[int, dict[int, object]], list[str]]:
    """Decode all code reachable from each change, following cross-change jumps."""
    decoded: dict[int, dict[int, object]] = {
        index: {} for index in code_changes
    }
    errors: list[str] = []
    work = [(index, 0) for index in sorted(code_changes)]
    while work:
        index, offset = work.pop()
        if offset in decoded[index]:
            continue
        site_address, code = code_changes[index]
        if offset < 0 or offset >= len(code):
            continue
        ins = decoder.one(code, site_address + offset, offset)
        if ins is None:
            errors.append(
                f"change {index + 1}: cannot decode instruction at +0x{offset:x}"
            )
            continue
        decoded[index][offset] = ins
        mnemonic = ins.mnemonic
        if mnemonic in _TERMINATORS:
            continue
        fallthrough = offset + ins.size
        target = decoder.direct_target(ins)
        internal = (
            _internal_location(target, code_changes) if target is not None else None
        )
        if mnemonic == "jmp":
            if internal is not None:
                work.append(internal)
            continue
        if mnemonic == "call":
            if internal is not None:
                work.append(internal)
            if fallthrough < len(code):
                work.append((index, fallthrough))
            continue
        if decoder.is_branch(ins):
            if internal is not None:
                work.append(internal)
            if fallthrough < len(code):
                work.append((index, fallthrough))
            continue
        if fallthrough < len(code):
            work.append((index, fallthrough))
    return decoded, errors


class _Verifier:
    def __init__(self, old: _CleanExe, new: _CleanExe, decoder: _Decoder):
        self.old = old
        self.new = new
        self.decoder = decoder
        self._fingerprints: dict[tuple[int, int], tuple] = {}

    def fingerprint(self, image: _CleanExe, address: int) -> tuple:
        key = (id(image), address)
        if key in self._fingerprints:
            return self._fingerprints[key]
        value = self._compute_fingerprint(image, address)
        self._fingerprints[key] = value
        return value

    def _compute_fingerprint(self, image: _CleanExe, address: int) -> tuple:
        for _ in range(8):
            if _section_name(image, address) != ".text":
                return ("outside", address - image.base)
            try:
                offset = image.pe.rva_to_offset(address - image.base)
            except pemod.PEError:
                return ("outside", address - image.base)
            ins = self.decoder.one(image.data, address, offset)
            if ins is None:
                return ("invalid", address - image.base)
            if ins.mnemonic != "jmp":
                break
            target = self.decoder.direct_target(ins)
            if target is not None:
                if _section_name(image, target) == ".text":
                    address = target
                    continue
                return ("outside", target - image.base)
            rip_targets = self.decoder.rip_targets(ins)
            if rip_targets:
                slot = rip_targets[0][1]
                name = image.imports.get(slot - image.base)
                if name:
                    return ("import", name)
            break

        parts: list[str] = []
        position = address
        for _ in range(48):
            if _section_name(image, position) != ".text":
                break
            try:
                offset = image.pe.rva_to_offset(position - image.base)
            except pemod.PEError:
                break
            ins = self.decoder.one(image.data, position, offset)
            if ins is None or ins.mnemonic == "int3":
                break
            parts.append(self.decoder.signature(ins, keep_values=False))
            position += ins.size
            if ins.mnemonic in _TERMINATORS or ins.mnemonic == "jmp":
                break
        return ("code", tuple(parts))

    def external_signature(self, image: _CleanExe, address: int) -> tuple:
        section = _section_name(image, address)
        if section == ".idata":
            name = image.imports.get(address - image.base)
            if name:
                return ("import", name)
            try:
                offset = image.pe.rva_to_offset(address - image.base)
            except pemod.PEError:
                return ("idata-unmapped", address - image.base)
            return ("idata", image.data[offset : offset + 16])
        try:
            offset = image.pe.rva_to_offset(address - image.base)
        except pemod.PEError:
            return ("uninitialised", section)
        return ("data", section, image.data[offset : offset + 16])

    def compare_target(
        self,
        kind: str,
        old_target: int,
        new_target: int,
        old_changes: dict[int, tuple[int, bytes]],
        new_changes: dict[int, tuple[int, bytes]],
    ) -> str | None:
        old_internal = _internal_location(old_target, old_changes)
        new_internal = _internal_location(new_target, new_changes)
        if old_internal != new_internal:
            return (
                f"{kind} target moved from "
                f"{self._describe_location(old_target, old_changes, self.old)} "
                f"to {self._describe_location(new_target, new_changes, self.new)}"
            )
        if old_internal is not None:
            return None
        if kind in ("call", "jump"):
            old_sig = self.fingerprint(self.old, old_target)
            new_sig = self.fingerprint(self.new, new_target)
            if old_sig != new_sig:
                return (
                    f"{kind} target 0x{old_target - self.old.base:x} now points to a "
                    f"different function in the new build (0x{new_target - self.new.base:x})"
                )
            return None
        old_sig = self.external_signature(self.old, old_target)
        new_sig = self.external_signature(self.new, new_target)
        if old_sig != new_sig:
            return (
                f"{kind} data reference 0x{old_target - self.old.base:x} no longer "
                f"points at the same data in the new build (0x{new_target - self.new.base:x})"
            )
        return None

    def _describe_location(
        self, target: int, changes: dict[int, tuple[int, bytes]], image: _CleanExe
    ) -> str:
        internal = _internal_location(target, changes)
        if internal is not None:
            return f"change {internal[0] + 1}+0x{internal[1]:x}"
        return f"0x{target - image.base:x}"

    def compare_changes(
        self,
        old_changes: dict[int, tuple[int, bytes]],
        new_changes: dict[int, tuple[int, bytes]],
        decoded_old: dict[int, dict[int, object]],
        decoded_new: dict[int, dict[int, object]],
        change_index: int,
    ) -> list[str]:
        errors: list[str] = []
        old_code = old_changes[change_index][1]
        new_code = new_changes[change_index][1]
        old_instructions = decoded_old.get(change_index, {})
        new_instructions = decoded_new.get(change_index, {})
        old_offsets = sorted(old_instructions)
        new_offsets = sorted(new_instructions)
        if old_offsets != new_offsets:
            errors.append(
                f"change {change_index + 1}: instruction layout differs from the "
                f"baseline ({len(old_offsets)} vs {len(new_offsets)} instructions)"
            )
            return errors
        for offset in old_offsets:
            old_ins = old_instructions[offset]
            new_ins = new_instructions[offset]
            old_sig = self.decoder.signature(old_ins, keep_values=True)
            new_sig = self.decoder.signature(new_ins, keep_values=True)
            if old_sig != new_sig:
                errors.append(
                    f"change {change_index + 1}+0x{offset:x}: instruction changed from "
                    f"{old_sig!r} to {new_sig!r}"
                )
                continue
            if self.decoder.is_branch(old_ins):
                old_target = self.decoder.direct_target(old_ins)
                new_target = self.decoder.direct_target(new_ins)
                if old_target is not None and new_target is not None:
                    kind = "call" if old_ins.mnemonic == "call" else "jump"
                    problem = self.compare_target(
                        kind,
                        old_target,
                        new_target,
                        old_changes,
                        new_changes,
                    )
                    if problem:
                        errors.append(f"change {change_index + 1}+0x{offset:x}: {problem}")
                    old_internal = _internal_location(old_target, old_changes)
                    new_internal = _internal_location(new_target, new_changes)
                    if old_internal is not None and new_internal is not None:
                        old_locs = decoded_old.get(old_internal[0], {})
                        new_locs = decoded_new.get(new_internal[0], {})
                        if old_internal[1] not in old_locs or new_internal[1] not in new_locs:
                            errors.append(
                                f"change {change_index + 1}+0x{offset:x}: branch target "
                                "is not a decoded instruction in the patched region"
                            )
            for _operand_index, old_target in self.decoder.rip_targets(old_ins):
                new_targets = self.decoder.rip_targets(new_ins)
                if not new_targets:
                    errors.append(
                        f"change {change_index + 1}+0x{offset:x}: RIP-relative operand lost"
                    )
                    continue
                new_target = new_targets[0][1]
                problem = self.compare_target(
                    "RIP-relative",
                    old_target,
                    new_target,
                    old_changes,
                    new_changes,
                )
                if problem:
                    errors.append(f"change {change_index + 1}+0x{offset:x}: {problem}")
        return errors


def _resolve_changes(
    recipe: recipemod.Recipe, image: _CleanExe, which: str
) -> tuple[recipemod.Recipe | None, str | None]:
    if recipe.variants:
        selected, reason = recipe.resolve_for(set(image.identifiers))
        if reason is not None:
            return None, (
                f"{which}: no variant matches {image.label} ({', '.join(sorted(image.identifiers))})"
            )
        return selected.with_values(), None
    compatibility = recipe.game.compatibility
    if compatibility != "generic" and not (set(compatibility) & image.identifiers):
        return None, (
            f"{which}: compatibility does not include {image.label}"
        )
    return recipe.with_values(), None


def _validate_content_changes(
    recipe: recipemod.Recipe,
    new_recipe: recipemod.Recipe,
    package: kspkg.KsPkg,
) -> tuple[list[str], int]:
    errors: list[str] = []
    checked = 0
    for index, change in enumerate(new_recipe.changes):
        if change.kind not in ("bytes", "payload") or not change.container:
            continue
        try:
            entry = package.require(change.file)
            payload = package.read_payload(entry)
        except kspkg.KsPkgError as exc:
            errors.append(f"change {index + 1}: {change.file}: {exc}")
            continue
        checked += 1
        if change.kind == "bytes":
            _offset, state, detail = engine._locate_bytes(change, payload, None)
            if state != engine.CLEAN:
                errors.append(
                    f"change {index + 1}: {change.file} in {change.container}: "
                    f"{detail or state}"
                )
        else:
            try:
                replacement = (
                    recipe.directory / (change.replace or "")
                ).resolve().read_bytes()
                wanted = engine._pad_payload(change, replacement, len(payload))
            except (OSError, kspkg.KsPkgError) as exc:
                errors.append(f"change {index + 1}: {change.file}: {exc}")
                continue
            if len(wanted) != len(payload):
                errors.append(
                    f"change {index + 1}: {change.file}: replacement must be "
                    f"exactly {len(payload)} bytes"
                )
            if change.sha256_before and hashlib.sha256(payload).hexdigest() != change.sha256_before:
                errors.append(
                    f"change {index + 1}: {change.file}: entry content is not the "
                    "original this patch expects"
                )
    return errors, checked


def _check_recipe(
    recipe: recipemod.Recipe,
    old: _CleanExe,
    new: _CleanExe,
    verifier: _Verifier,
    package: kspkg.KsPkg | None,
) -> RecipeCheck:
    check = RecipeCheck(recipe.id, recipe.version)
    if recipe.deprecated:
        check.warnings.append("deprecated recipe skipped")
        return check

    if recipe.game.tested_with and not (
        set(recipe.game.tested_with) & new.identifiers
    ):
        check.errors.append(
            f"tested_with does not list the new build {new.label}"
        )

    old_recipe, old_error = _resolve_changes(recipe, old, "old build")
    if old_error:
        check.warnings.append(old_error)
    new_recipe, new_error = _resolve_changes(recipe, new, "new build")
    if new_error:
        check.errors.append(new_error)
        return check
    assert new_recipe is not None

    old_changes = old_recipe.changes if old_recipe is not None else []
    new_changes = new_recipe.changes

    if old_recipe is not None and len(old_changes) != len(new_changes):
        check.errors.append(
            f"variant change count differs from the baseline "
            f"({len(old_changes)} vs {len(new_changes)})"
        )
        old_recipe = None

    def collect_sites(
        image: _CleanExe, changes: list[recipemod.Change], which: str
    ) -> tuple[
        dict[int, tuple[int, bytes]],
        dict[int, int],
        list[str],
        int,
    ]:
        code_changes: dict[int, tuple[int, bytes]] = {}
        all_sites: dict[int, int] = {}
        errors: list[str] = []
        checked = 0
        for index, change in enumerate(changes):
            if change.kind != "bytes" or change.container:
                continue
            if change.file.lower() != recipe.game.exe.lower():
                continue
            offset, detail = _clean_site(image, change)
            if offset is None:
                errors.append(
                    f"{which} change {index + 1}: {change.file}: {detail}"
                )
                continue
            checked += 1
            all_sites[index] = offset
            if _section_name_for_offset(image.pe, offset) == ".text":
                site_rva = image.pe.offset_to_rva(offset)
                code_changes[index] = (
                    image.base + site_rva,
                    bytes(change.patch),
                )
        return code_changes, all_sites, errors, checked

    old_code, old_sites, old_errors, old_checked = collect_sites(
        old, old_changes, "old build"
    )
    new_code, new_sites, new_errors, new_checked = collect_sites(
        new, new_changes, "new build"
    )
    check.errors.extend(old_errors)
    check.errors.extend(new_errors)
    check.changes_checked += new_checked

    if package is not None:
        content_errors, content_checked = _validate_content_changes(
            recipe, new_recipe, package
        )
        check.errors.extend(content_errors)
        check.changes_checked += content_checked
    elif any(
        change.kind in ("bytes", "payload") and change.container
        for change in new_changes
    ):
        check.warnings.append(
            "packaged changes not checked (pass --content-kspkg)"
        )

    if old_recipe is None or check.errors:
        return check

    structural_problem = False
    for index in range(len(old_changes)):
        old_change = old_changes[index]
        new_change = new_changes[index]
        identity = lambda change: (
            change.kind,
            change.file,
            change.container,
        )
        if identity(old_change) != identity(new_change):
            check.errors.append(
                f"change {index + 1}: variant targets differ from the baseline "
                f"({identity(old_change)} vs {identity(new_change)})"
            )
            structural_problem = True
    if structural_problem:
        return check

    decoded_old, old_decode_errors = _decode_variant(old_code, verifier.decoder)
    decoded_new, new_decode_errors = _decode_variant(new_code, verifier.decoder)
    check.errors.extend(f"old build {e}" for e in old_decode_errors)
    check.errors.extend(f"new build {e}" for e in new_decode_errors)
    if old_decode_errors or new_decode_errors:
        return check

    for index in sorted(new_code):
        if index not in old_code:
            continue
        check.errors.extend(
            f"{index + 1}: {message}"
            for message in verifier.compare_changes(
                old_code,
                new_code,
                decoded_old,
                decoded_new,
                index,
            )
        )
    return check


def verify_update(
    patch_dir: str | pathlib.Path,
    old_exe: str | pathlib.Path,
    new_exe: str | pathlib.Path,
    *,
    content_kspkg: str | pathlib.Path | None = None,
) -> list[RecipeCheck]:
    recipes = recipemod.discover(pathlib.Path(patch_dir))
    old = _load_exe(old_exe)
    new = _load_exe(new_exe)
    cs, imm, mem, rip = _capstone()
    decoder = _Decoder(cs, imm, mem, rip)
    verifier = _Verifier(old, new, decoder)

    package = None
    if content_kspkg is not None:
        try:
            package = kspkg.KsPkg(str(content_kspkg))
        except kspkg.KsPkgError as exc:
            raise VerifyError(f"cannot open {content_kspkg}: {exc}") from None
    try:
        return [
            _check_recipe(recipe, old, new, verifier, package)
            for recipe in recipes
        ]
    finally:
        if package is not None:
            package.close()
