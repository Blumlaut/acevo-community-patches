"""Byte-pattern scanning: hex with `??` wildcards.

Recipes describe *what* to find; this module is the only place that knows how.
Matching is whole-pattern (no anchor-byte optimisation) because patterns are
short and the scanned region is one section, not the image.
"""

from __future__ import annotations


class PatternError(Exception):
    pass


def parse_pattern(text: str) -> tuple[bytes, tuple[bool, ...]]:
    """'48 83 EC 28 ?? !!' -> (bytes, mask). mask[i] is True where the byte is fixed.

    Accepts spaces, commas, and the usual wildcard spellings (`?`, `??`, `!!`).
    """
    tokens = text.replace(",", " ").split()
    if not tokens:
        raise PatternError("empty pattern")

    buf = bytearray()
    mask: list[bool] = []
    for tok in tokens:
        if tok in ("?", "??", "!!", "**"):
            buf.append(0)
            mask.append(False)
            continue
        if len(tok) != 2:
            raise PatternError(f"bad byte {tok!r} in pattern (expected two hex digits)")
        try:
            value = int(tok, 16)
        except ValueError:
            raise PatternError(f"bad byte {tok!r} in pattern") from None
        buf.append(value)
        mask.append(True)
    return bytes(buf), tuple(mask)


def matches_at(data: bytes, offset: int, pattern: bytes, mask: tuple[bool, ...]) -> bool:
    if offset < 0 or offset + len(pattern) > len(data):
        return False
    for i, fixed in enumerate(mask):
        if fixed and data[offset + i] != pattern[i]:
            return False
    return True


def find_all(
    data: bytes,
    pattern: bytes,
    mask: tuple[bool, ...],
    start: int = 0,
    end: int | None = None,
) -> list[int]:
    """Every offset in [start, end) where the pattern matches."""
    end = len(data) if end is None else end
    hits: list[int] = []
    # A literal prefix is a cheap search key; find it, then verify neighbours.
    fixed_idx = [i for i, f in enumerate(mask) if f]
    if not fixed_idx:
        raise PatternError("pattern has no fixed bytes; it would match everywhere")

    key_len = 1
    run_start = fixed_idx[0]
    while (
        key_len < len(mask) - run_start
        and fixed_idx.count(run_start + key_len) == 1
        and mask[run_start + key_len]
    ):
        key_len += 1
    key = pattern[run_start : run_start + key_len]

    pos = start
    while pos < end:
        i = data.find(key, pos, end)
        if i < 0:
            break
        cand = i - run_start
        if cand >= start and matches_at(data, cand, pattern, mask):
            hits.append(cand)
        pos = i + 1
    return hits
