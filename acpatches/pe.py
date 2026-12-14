"""Minimal PE32+ reader: just enough to map RVAs to file offsets.

Deliberately small. This is not a disassembler and never will be; recipes that
need more use an explicit file offset instead.
"""

from __future__ import annotations

import struct


class PEError(Exception):
    pass


class Section:
    __slots__ = ("name", "va", "vsize", "roff", "rsize")

    def __init__(self, name: str, va: int, vsize: int, roff: int, rsize: int):
        self.name = name
        self.va = va
        self.vsize = vsize
        self.roff = roff
        self.rsize = rsize

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.name} va=0x{self.va:x} off=0x{self.roff:x} size=0x{self.rsize:x}>"


class PE64:
    """Parse the headers of a PE32+ image and expose sections and mappings."""

    def __init__(self, path: str, data: bytes | None = None):
        self.path = path
        if data is None:
            with open(path, "rb") as f:
                data = f.read()
        self.data = data

        if len(data) < 0x40 or data[:2] != b"MZ":
            raise PEError("not a PE image (missing MZ header)")

        e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
        if data[e_lfanew : e_lfanew + 4] != b"PE\0\0":
            raise PEError("not a PE image (missing PE signature)")

        coff = e_lfanew + 4
        machine, nsec, timestamp, _, _, opt_size, _ = struct.unpack_from(
            "<HHIIIHH", data, coff
        )
        opt = coff + 20
        magic = struct.unpack_from("<H", data, opt)[0]
        if magic != 0x20B:
            raise PEError("not a PE32+ image (this tool only handles 64-bit)")

        self.machine = machine
        self.timestamp = timestamp
        self.image_base = struct.unpack_from("<Q", data, opt + 24)[0]
        self.entry_rva = struct.unpack_from("<I", data, opt + 16)[0]
        self.size_of_image = struct.unpack_from("<I", data, opt + 56)[0]

        self.sections: list[Section] = []
        sec = opt + opt_size
        for i in range(nsec):
            o = sec + i * 40
            raw_name = data[o : o + 8].rstrip(b"\0")
            name = raw_name.decode("ascii", "replace")
            vsize, va, rsize, roff = struct.unpack_from("<IIII", data, o + 8)
            self.sections.append(
                Section(name, va, max(vsize, rsize), roff, rsize)
            )

    # -- lookups ---------------------------------------------------------
    def section(self, name: str) -> Section:
        for s in self.sections:
            if s.name == name:
                return s
        raise PEError(f"section {name!r} not found")

    def region_range(self, name: str | None) -> tuple[int, int]:
        """File offsets [start, end) to scan. None or 'image' means whole file."""
        if not name or name in ("image", "all"):
            return 0, len(self.data)
        s = self.section(name)
        return s.roff, s.roff + s.rsize

    def rva_to_offset(self, rva: int) -> int:
        for s in self.sections:
            if s.va <= rva < s.va + s.vsize:
                delta = rva - s.va
                if delta >= s.rsize:
                    raise PEError(
                        f"rva 0x{rva:x} is in uninitialised tail of {s.name}"
                    )
                return s.roff + delta
        raise PEError(f"rva 0x{rva:x} does not fall in any section")

    def offset_to_rva(self, offset: int) -> int:
        for s in self.sections:
            if s.roff <= offset < s.roff + s.rsize:
                return s.va + (offset - s.roff)
        raise PEError(f"file offset 0x{offset:x} does not fall in any section")
