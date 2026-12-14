"""Reader/writer for `content.kspkg` (Kunos package).

Layout, as established by two independent reconstructions of
`ResourceManager::ParseKsPkgPackedContent`:

  * the file ends with the file table (64 MB in 0.9/0.10; older builds used
    32 MB). Its size is detected from the contents rather than assumed;
  * the table is XOR-obfuscated with an 8-byte key, which the engine keeps at
    ResourceManager+0x758 and which can also be recovered from the table itself
    because its tail is zero-padded;
  * the table is an array of 0x100-byte entries, terminated by an entry whose
    path hash is zero:

        0x00  char[0xE0]  path (not necessarily NUL terminated)
        0xE0  int32       alignment
        0xE4  int16       flags   (1 = directory, 0x100 = payload is XOR-ciphered)
        0xE6  int16       path length
        0xE8  uint64      FNV-1a 64 of the path (entries are sorted by it)
        0xF0  int64       payload size
        0xF8  int64       payload offset

Payloads are not compressed. A payload carrying the 0x100 flag is XOR-ciphered
with the same 8-byte key, which means an edit is length-preserving and can be
written back in place.
"""

from __future__ import annotations

import os
import struct

# Table sizes seen in the wild, largest first. 0.10.x uses 64 MB; the 32 MB
# layout is still accepted so older packages and the synthetic test packages
# keep working. The right one is picked by validating the first entries.
TABLE_SIZES = (0x10000000, 0x8000000, 0x4000000, 0x2000000)
TABLE_SIZE = 0x4000000
ENTRY_SIZE = 0x100
PATH_SIZE = 0xE0
FLAG_DIRECTORY = 1 << 0
FLAG_XOR = 1 << 8


class KsPkgError(Exception):
    pass


def xor_bytes(data: bytes, key: bytes) -> bytes:
    """XOR with the 8-byte key.

    Done as one integer XOR rather than a per-byte loop: the file table alone is
    32 MB, and a Python loop over it costs tens of seconds per call.
    """
    if len(key) != 8:
        raise KsPkgError("the XOR key must be 8 bytes")
    if not data:
        return b""
    size = len(data)
    repeated = (key * (size // 8 + 1))[:size]
    return (
        int.from_bytes(data, "little") ^ int.from_bytes(repeated, "little")
    ).to_bytes(size, "little")


def fnv1a64(text: str) -> int:
    """The hash the engine sorts entries by (also the key for path lookup)."""
    value = 0xCBF29CE484222325
    for byte in text.encode("utf-8", "surrogateescape"):
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return value


PAD_FIELD = 4095


def pad_protobuf(data: bytes, size: int) -> bytes:
    """Grow `data` to exactly `size` bytes by appending one unknown proto field.

    Unknown fields are skipped by every protobuf parser, so a small replacement
    asset can stand in for a larger one while the entry keeps its length and its
    place in the package.
    """
    if len(data) > size:
        raise KsPkgError(
            f"replacement is {len(data)} bytes, larger than the {size} it must fill"
        )
    if len(data) == size:
        return data
    need = size - len(data)

    def varint(value: int) -> bytes:
        out = bytearray()
        while True:
            byte = value & 0x7F
            value >>= 7
            out.append(byte | (0x80 if value else 0))
            if not value:
                return bytes(out)

    key = varint((PAD_FIELD << 3) | 2)
    for extra in range(len(key) + 1, len(key) + 6):
        payload = need - extra
        if payload <= 0:
            continue
        length_prefix = varint(payload)
        if len(key) + len(length_prefix) + payload == need:
            return data + key + length_prefix + b"\x00" * payload
    raise KsPkgError(f"cannot pad {len(data)} bytes to exactly {size}")


def pad_whitespace(data: bytes, size: int) -> bytes:
    """Grow text content to exactly `size` bytes with trailing spaces.

    Useful for JS, JSON, HTML or CSS entries where trailing whitespace is harmless.
    """
    if len(data) > size:
        raise KsPkgError(
            f"replacement is {len(data)} bytes, larger than the {size} it must fill"
        )
    return data + b" " * (size - len(data))


class Entry:
    __slots__ = (
        "index",
        "path",
        "align",
        "flags",
        "path_hash",
        "size",
        "offset",
        "table_offset",
        "raw",
    )

    def __init__(self, raw: bytes, index: int, table_offset: int):
        if len(raw) != ENTRY_SIZE:
            raise KsPkgError("short file table entry")
        self.raw = raw
        self.index = index
        self.table_offset = table_offset
        path_bytes = raw[0:PATH_SIZE]
        self.align = struct.unpack_from("<i", raw, 0xE0)[0]
        self.flags = struct.unpack_from("<h", raw, 0xE4)[0]
        path_length = struct.unpack_from("<h", raw, 0xE6)[0]
        self.path_hash = struct.unpack_from("<Q", raw, 0xE8)[0]
        self.size = struct.unpack_from("<q", raw, 0xF0)[0]
        self.offset = struct.unpack_from("<q", raw, 0xF8)[0]
        if not 0 <= path_length <= PATH_SIZE:
            path_length = PATH_SIZE
        self.path = path_bytes[:path_length].split(b"\0", 1)[0].decode(
            "utf-8", "surrogateescape"
        )

    @property
    def is_directory(self) -> bool:
        return bool(self.flags & FLAG_DIRECTORY)

    @property
    def is_ciphered(self) -> bool:
        return bool(self.flags & FLAG_XOR)

    @property
    def key(self) -> str:
        return self.path.replace("/", "\\").casefold()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Entry {self.path!r} off=0x{self.offset:x} size=0x{self.size:x}>"


class KsPkg:
    """A package opened through a single file handle.

    `read_payload` returns plaintext. `write_payload` accepts plaintext of the
    same length and writes it back in place, preserving the cipher flag, so the
    table never has to change.
    """

    def __init__(self, path):
        self.path = os.fspath(path)
        try:
            self._handle = open(self.path, "rb")
        except OSError as exc:
            raise KsPkgError(f"cannot open {self.path}: {exc}") from None
        self._write_handle = None
        try:
            self._file_size = os.fstat(self._handle.fileno()).st_size
            if self._file_size <= min(TABLE_SIZES):
                raise KsPkgError(f"{self.path} is too small to be a package")
            self._handle.seek(-8, os.SEEK_END)
            # the table is zero-padded at its tail, so the ciphertext there is
            # the key itself
            self.key = self._handle.read(8)
            self._table_size, table = self._read_table()
            self.entries: list[Entry] = []
            self.by_path: dict[str, Entry] = {}
            for index in range(self._table_size // ENTRY_SIZE):
                offset = index * ENTRY_SIZE
                entry = Entry(table[offset : offset + ENTRY_SIZE], index, offset)
                if entry.path_hash == 0:
                    break
                if not entry.path:
                    continue
                self.entries.append(entry)
                self.by_path.setdefault(entry.key, entry)
        except BaseException:
            self._handle.close()
            raise

    # -- table reading ---------------------------------------------------
    def _looks_like_table_start(self, sample: bytes, table_size: int) -> bool:
        """Do the first entries look real? Used to pick the table size."""
        if len(sample) < ENTRY_SIZE * 4:
            return False
        previous = 0
        usable = 0
        for index in range(len(sample) // ENTRY_SIZE):
            entry = Entry(
                sample[index * ENTRY_SIZE : (index + 1) * ENTRY_SIZE],
                index,
                index * ENTRY_SIZE,
            )
            if entry.path_hash == 0:
                break
            if entry.path_hash <= previous:
                return False
            previous = entry.path_hash
            if entry.size < 0 or entry.offset < 0:
                return False
            if entry.offset + entry.size > self._file_size - table_size:
                return False
            path_length = struct.unpack_from("<h", entry.raw, 0xE6)[0]
            if not 0 < path_length <= PATH_SIZE:
                return False
            raw_path = entry.raw[:path_length]
            if b"\0" in raw_path:
                return False
            if any(byte < 0x20 or byte > 0x7E for byte in raw_path):
                return False
            usable += 1
        return usable >= 1

    def _read_table(self):
        # Try the known sizes from largest to smallest: a table starts with its
        # smallest hash, so the right start is the earliest valid one.
        for table_size in TABLE_SIZES:
            if self._file_size <= table_size:
                continue
            self._handle.seek(-table_size, os.SEEK_END)
            sample = xor_bytes(self._handle.read(ENTRY_SIZE * 8), self.key)
            if not self._looks_like_table_start(sample, table_size):
                continue
            self._handle.seek(-table_size, os.SEEK_END)
            ciphertext = self._handle.read(table_size)
            return table_size, xor_bytes(ciphertext, self.key)
        raise KsPkgError(f"{self.path}: no file table recognised")

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:
        if self._write_handle is not None and not self._write_handle.closed:
            self._write_handle.close()
        if not self._handle.closed:
            self._handle.close()

    def __enter__(self) -> "KsPkg":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- entries ---------------------------------------------------------
    def find(self, path: str) -> Entry | None:
        return self.by_path.get(path.replace("/", "\\").casefold())

    def require(self, path: str) -> Entry:
        entry = self.find(path)
        if entry is None:
            raise KsPkgError(f"{path!r} is not in {os.path.basename(self.path)}")
        return entry

    def read_payload(self, entry: Entry) -> bytes:
        if entry.is_directory:
            return b""
        if entry.offset < 0 or entry.size < 0:
            raise KsPkgError(f"{entry.path!r} has an invalid offset or size")
        if entry.offset + entry.size > self._file_size - self._table_size:
            raise KsPkgError(
                f"{entry.path!r} claims to extend past the payload area"
            )
        self._handle.seek(entry.offset)
        data = self._handle.read(entry.size)
        if len(data) != entry.size:
            raise KsPkgError(f"short read for {entry.path!r}")
        return xor_bytes(data, self.key) if entry.is_ciphered else data

    def write_payload(self, entry: Entry, plaintext: bytes) -> None:
        """Write plaintext back in place. The length must match exactly."""
        if len(plaintext) != entry.size:
            raise KsPkgError(
                f"{entry.path!r}: refusing to change payload length "
                f"({entry.size} -> {len(plaintext)}); packages are edited in place"
            )
        payload = xor_bytes(plaintext, self.key) if entry.is_ciphered else plaintext
        if self._write_handle is None:
            try:
                self._write_handle = open(self.path, "r+b")
            except OSError as exc:
                raise KsPkgError(f"cannot open {self.path} for writing: {exc}") from None
        self._write_handle.seek(entry.offset)
        self._write_handle.write(payload)
        self._write_handle.flush()
        os.fsync(self._write_handle.fileno())
