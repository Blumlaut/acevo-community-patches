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
        0xE8  uint64      FNV-1a 64 of the path (UTF-16LE; entries sorted by it)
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


def _fnv1a64_bytes(data: bytes) -> int:
    value = 0xCBF29CE484222325
    for byte in data:
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return value


def fnv1a64(text: str, encoding: str = "utf-8") -> int:
    """The hash the engine sorts entries by (also the key for path lookup).

    The shipped packages hash the UTF-16LE path; synthetic/older packages built
    from tests use UTF-8, so callers can pass either encoding.
    """
    try:
        encoded = text.encode(encoding, "surrogateescape")
    except UnicodeEncodeError:
        # UTF-16 cannot represent lone surrogates from surrogateescape'd paths;
        # keep the lookup deterministic and let the caller fall back to the index.
        encoded = text.encode(encoding, "surrogatepass")
    return _fnv1a64_bytes(encoded)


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

    The table can be 64 MB with 150k+ entries, so opening a package only
    detects its layout. `find()` binary-searches the sorted hashes on disk and
    reads one entry; the full table is parsed only when `entries`/`by_path` is
    requested or a case-insensitive miss needs a fallback index.
    """

    def __init__(self, path):
        self.path = os.fspath(path)
        try:
            self._handle = open(self.path, "rb")
        except OSError as exc:
            raise KsPkgError(f"cannot open {self.path}: {exc}") from None
        self._write_handle = None
        self._entries: list[Entry] | None = None
        self._by_path: dict[str, Entry] | None = None
        self._found: dict[str, Entry | None] = {}
        try:
            self._file_size = os.fstat(self._handle.fileno()).st_size
            if self._file_size <= min(TABLE_SIZES):
                raise KsPkgError(f"{self.path} is too small to be a package")
            self._handle.seek(-8, os.SEEK_END)
            # the table is zero-padded at its tail, so the ciphertext there is
            # the key itself
            self.key = self._handle.read(8)
            self._table_size = self._detect_table_size()
            self._table_start = self._file_size - self._table_size
        except BaseException:
            self._handle.close()
            raise

    # -- lazy table access ------------------------------------------------
    @property
    def entries(self) -> list[Entry]:
        if self._entries is None:
            self._build_index()
        return self._entries

    @property
    def by_path(self) -> dict[str, Entry]:
        if self._by_path is None:
            self._build_index()
        return self._by_path

    def _build_index(self) -> None:
        self._handle.seek(self._table_start)
        ciphertext = self._handle.read(self._table_size)
        if len(ciphertext) != self._table_size:
            raise KsPkgError(f"{self.path}: short read for the file table")
        table = xor_bytes(ciphertext, self.key)
        entries: list[Entry] = []
        by_path: dict[str, Entry] = {}
        for index in range(self._table_size // ENTRY_SIZE):
            offset = index * ENTRY_SIZE
            entry = Entry(table[offset : offset + ENTRY_SIZE], index, offset)
            if entry.path_hash == 0:
                break
            if not entry.path:
                continue
            entries.append(entry)
            by_path.setdefault(entry.key, entry)
        self._entries = entries
        self._by_path = by_path

    def _read_entry(self, index: int) -> Entry:
        offset = index * ENTRY_SIZE
        self._handle.seek(self._table_start + offset)
        raw = self._handle.read(ENTRY_SIZE)
        if len(raw) != ENTRY_SIZE:
            raise KsPkgError(f"{self.path}: short read for table entry {index}")
        return Entry(xor_bytes(raw, self.key), index, offset)

    def _read_path_hash(self, index: int) -> int:
        # 0xE8 is a multiple of the 8-byte key, so this slice decrypts with
        # the key unchanged.
        self._handle.seek(self._table_start + index * ENTRY_SIZE + 0xE8)
        raw = self._handle.read(8)
        if len(raw) != 8:
            raise KsPkgError(f"{self.path}: short read for table entry {index}")
        return struct.unpack("<Q", xor_bytes(raw, self.key))[0]

    def _find_by_hash(self, path: str, key: str, encoding: str) -> Entry | None:
        target = fnv1a64(path, encoding)
        lo = 0
        hi = self._table_size // ENTRY_SIZE
        while lo < hi:
            mid = (lo + hi) // 2
            found = self._read_path_hash(mid)
            if found == 0 or found > target:
                hi = mid
            elif found < target:
                lo = mid + 1
            else:
                hi = mid
        # Hashes can collide in principle; check every entry with this hash.
        while lo < self._table_size // ENTRY_SIZE:
            entry = self._read_entry(lo)
            if entry.path_hash != target:
                return None
            if entry.key == key:
                return entry
            lo += 1
        return None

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
            try:
                decoded_path = raw_path.decode("utf-8")
            except UnicodeDecodeError:
                return False
            if any(ord(char) < 0x20 or ord(char) == 0x7F for char in decoded_path):
                return False
            usable += 1
        return usable >= 1

    def _detect_table_size(self) -> int:
        # Try the known sizes from largest to smallest: a table starts with its
        # smallest hash, so the right start is the earliest valid one.
        for table_size in TABLE_SIZES:
            if self._file_size <= table_size:
                continue
            self._handle.seek(-table_size, os.SEEK_END)
            sample = xor_bytes(self._handle.read(ENTRY_SIZE * 8), self.key)
            if self._looks_like_table_start(sample, table_size):
                return table_size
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
        key = path.replace("/", "\\").casefold()
        if key in self._found:
            return self._found[key]
        # The fast path needs the exact stored spelling to hash it. Recipes use
        # the package's own casing, so try the common variants before paying
        # for a full table index.
        variants = []
        for candidate in (
            path.replace("/", "\\"),
            path.replace("\\", "/"),
        ):
            for spelled in (candidate, candidate.lower(), candidate.casefold()):
                if spelled not in variants:
                    variants.append(spelled)
        for variant in variants:
            for encoding in ("utf-16-le", "utf-8"):
                entry = self._find_by_hash(variant, key, encoding)
                if entry is not None:
                    self._found[key] = entry
                    return entry
        entry = self.by_path.get(key)
        self._found[key] = entry
        return entry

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
