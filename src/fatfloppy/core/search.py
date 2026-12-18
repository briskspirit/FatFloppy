"""Bounded searches over a mounted image and its stored files."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Optional

from .ownership import Entry

RESULT_LIMIT = 1000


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

    def add(self, match: Match) -> bool:
        if len(self.matches) >= RESULT_LIMIT:
            self.limited = True
            return False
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
