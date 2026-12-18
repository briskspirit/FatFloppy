"""Bounded searches over a mounted image and its stored files."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Optional

from .disk import Disk
from .ownership import Entry, OwnershipIndex
from .search_pattern import BytePattern
from .sectors import DecodedSector

RESULT_LIMIT = 1000
PART_LIMIT = 8192


@dataclass(frozen=True)
class MatchPart:
    lba: int
    offset: int
    length: int
    damaged: bool = False


@dataclass(frozen=True)
class Match:
    entry: Optional[Entry]
    parts: tuple[MatchPart, ...] = ()
    file_offset: Optional[int] = None
    preview: bytes = b""


@dataclass
class SearchReport:
    matches: list[Match] = field(default_factory=list)
    limited: bool = False
    unavailable: int = 0
    skipped_files: int = 0
    gaps: int = 0
    _part_count: int = field(default=0, init=False, repr=False)

    def add(self, match: Match) -> bool:
        # Split hits have a selectable row for every contributing sector.
        # Tiny records could otherwise expand 1,000 hits to a million rows.
        if (
            len(self.matches) >= RESULT_LIMIT
            or self._part_count + len(match.parts) > PART_LIMIT
        ):
            self.limited = True
            return False
        self._part_count += len(match.parts)
        self.matches.append(match)
        return True


def search_names(
    entries: Iterable[Entry], query: str, *, match_case=False
) -> SearchReport:
    """Search displayed filenames while returning exact operation identities."""
    if not query:
        raise ValueError("Enter a filename or wildcard pattern.")
    pattern = query if match_case else query.casefold()
    wildcard = "*" in pattern or "?" in pattern
    report = SearchReport()
    for entry in entries:
        if entry.is_dir:
            continue
        name = entry.name if match_case else entry.name.casefold()
        found = fnmatchcase(name, pattern) if wildcard else pattern in name
        if found and not report.add(Match(entry)):
            break
    return report


def _slice(
    parts: tuple[MatchPart, ...], start: int, length: int
) -> Iterable[MatchPart]:
    """Translate a byte interval back to all the sector ranges it covers."""
    for part in parts:
        if start >= part.length:
            start -= part.length
            continue
        used = min(length, part.length - start)
        if used:
            yield MatchPart(part.lba, part.offset + start, used, part.damaged)
        length -= used
        if not length:
            break
        start = 0


class _Scanner:
    """Carry only the last pattern.size - 1 bytes across adjacent reads."""

    def __init__(self, pattern: BytePattern, report: SearchReport):
        self.pattern = pattern
        self.report = report
        self.reset()

    def reset(self):
        self.tail = b""
        self.parts = ()

    def feed(
        self,
        sector: DecodedSector,
        start: int,
        length: int,
        entry: Optional[Entry] = None,
        file_offset: Optional[int] = None,
    ) -> bool:
        if sector.data is None:
            self.report.unavailable += 1
            self.reset()
            return True
        part = MatchPart(sector.info.lba, start, length, "damaged" in sector.info.flags)
        data = self.tail + sector.data[start : start + length]
        parts = (*self.parts, part)
        size = self.pattern.size
        for i in self.pattern.finditer(data):
            position = None if file_offset is None else file_offset - len(self.tail) + i
            match = Match(
                entry,
                tuple(_slice(parts, i, size)),
                position,
                data[i : i + min(size, 24)],
            )
            if not self.report.add(match):
                return False

        keep = min(len(data), size - 1)
        self.tail = data[len(data) - keep :]
        self.parts = tuple(_slice(parts, len(data) - keep, keep))
        return True


def search_disk(
    disk: Disk, pattern: BytePattern, *, progress_callback=None, is_cancelled=None
) -> SearchReport:
    """Search the decoded logical stream, including metadata and unused space."""
    report = SearchReport()
    scanner = _Scanner(pattern, report)
    geometry = disk.physical_format
    total = geometry.sector_count
    last_track = -1
    for lba in range(total):
        if is_cancelled and is_cancelled():
            break
        if progress_callback and lba % 32 == 0:
            progress_callback(lba, total, f"Sector {lba:,} of {total:,}")
        sector = disk.inspect_sector(lba)
        info = sector.info
        track = info.cylinder * geometry.heads + info.head
        if track > last_track + 1:
            scanner.reset()
            report.gaps += 1
        last_track = track
        if not scanner.feed(sector, 0, info.size):
            break
    else:
        if last_track + 1 < geometry.cylinders * geometry.heads:
            report.gaps += 1
    return report


def search_contents(
    disk: Disk,
    index: OwnershipIndex,
    pattern: BytePattern,
    *,
    progress_callback=None,
    is_cancelled=None,
) -> SearchReport:
    """Follow filesystem order. Never cross holes, slack or file boundaries."""
    report = SearchReport()
    scanner = _Scanner(pattern, report)
    files = [e for e in index.entries.values() if not e.is_dir]
    for number, entry in enumerate(files):
        if is_cancelled and is_cancelled():
            break
        if progress_callback:
            progress_callback(
                number, len(files), f"File {number + 1:,} of {len(files):,}"
            )
        scanner.reset()
        position = 0
        for span in index.spans_for(entry.path):
            if span.role != "data" or span.file_offset is None:
                continue
            if is_cancelled and is_cancelled():
                return report
            if span.file_offset != position:
                scanner.reset()
                report.gaps += 1
            sector = disk.inspect_sector(span.lba)
            if not scanner.feed(
                sector, span.sector_offset, span.length, entry, span.file_offset
            ):
                return report
            position = span.file_offset + span.length
        if entry.path in index.errors or (not position and entry.size):
            report.skipped_files += 1
        elif position < entry.size:
            report.gaps += 1
    return report
