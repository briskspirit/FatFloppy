"""Fixed-width byte searches over a single decoded buffer."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from string import ascii_lowercase, ascii_uppercase
from typing import Optional

from .filesystems.cbm_fs import unicode_to_petscii

MAX_PATTERN_SIZE = 1024
_TOO_LONG = f"Search patterns are limited to {MAX_PATTERN_SIZE} bytes"


def _cp437_fold() -> bytes:
    # Group equivalent encoded characters without expanding one byte into
    # several. For example, ß remains distinct from the two bytes in SS.
    groups: dict[str, int] = {}
    return bytes(
        groups.setdefault(ch.casefold(), value)
        for value, ch in enumerate(bytes(range(256)).decode("cp437"))
    )


_FOLD = {
    "ASCII": bytes(range(256)).lower(),
    "CP437": _cp437_fold(),
    "PETSCII": bytes.maketrans(
        unicode_to_petscii(ascii_lowercase), unicode_to_petscii(ascii_uppercase)
    ),
}


@dataclass(frozen=True)
class BytePattern:
    """A compiled byte pattern. All matches have the same encoded length."""

    _needle: bytes
    _fold: Optional[bytes] = field(default=None, repr=False)
    _masks: tuple[int, ...] = field(default=(), repr=False)

    @property
    def size(self) -> int:
        return len(self._needle)

    def finditer(self, data: bytes) -> Iterator[int]:
        """Yield all matching start offsets in order, including overlaps."""
        if len(data) < self.size:
            return
        if self._masks:
            # Shift-And tracks every viable prefix in one bounded integer.
            # Each input byte takes one update, even for long wildcard runs.
            last = self.size - 1
            accept = 1 << last
            state = 0
            for index, value in enumerate(data):
                state = ((state << 1) | 1) & self._masks[value]
                if state & accept:
                    yield index - last
            return

        if self._fold is not None:
            data = data.translate(self._fold)
        offset = data.find(self._needle)
        while offset >= 0:
            yield offset
            offset = data.find(self._needle, offset + 1)


def _compile_hex(query: str) -> BytePattern:
    needle = bytearray()
    wildcards = 0
    for group in re.finditer(r"\S+", query):
        start, end = group.span()
        if (end - start) % 2:
            raise ValueError("Enter complete hex byte pairs or ?? for a wildcard")
        if len(needle) + (end - start) // 2 > MAX_PATTERN_SIZE:
            raise ValueError(_TOO_LONG)
        for position in range(start, end, 2):
            pair = query[position : position + 2]
            if pair == "??":
                wildcards |= 1 << len(needle)
                needle.append(0)
            else:
                try:
                    needle.extend(bytes.fromhex(pair))
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid hex byte {pair!r}. Use two hex digits or ??"
                    ) from exc
    if not needle:
        raise ValueError("Enter at least one hex byte or ??")
    if not wildcards:
        return BytePattern(bytes(needle))
    masks = [wildcards] * 256
    for i, value in enumerate(needle):
        masks[value] |= 1 << i
    return BytePattern(bytes(needle), _masks=tuple(masks))


def compile_pattern(
    query: str, encoding: str = "ASCII", *, match_case: bool = True
) -> BytePattern:
    """Compile text or hex bytes, optionally folding single-byte letter pairs.

    Hex accepts compact or whitespace-separated pairs and whole-byte ??.
    PETSCII uses the CBM filename display mapping, including lowercase letters
    for shifted A–Z and lowercase ~hh escapes. It does not emulate screen modes.
    """
    if encoding == "Hex":
        return _compile_hex(query)
    if encoding not in _FOLD:
        raise ValueError(f"Unsupported search encoding {encoding!r}")
    if not query:
        raise ValueError("Enter text to search for")
    if len(query) > MAX_PATTERN_SIZE * (3 if encoding == "PETSCII" else 1):
        raise ValueError(_TOO_LONG)
    if encoding == "PETSCII":
        needle = unicode_to_petscii(query)
    else:
        try:
            needle = query.encode(encoding)
        except UnicodeEncodeError as exc:
            raise ValueError(
                f"Character {query[exc.start]!r} cannot be encoded in {encoding}"
            ) from exc
    if len(needle) > MAX_PATTERN_SIZE:
        raise ValueError(_TOO_LONG)
    if match_case:
        return BytePattern(needle)
    fold = _FOLD[encoding]
    return BytePattern(needle.translate(fold), fold)
