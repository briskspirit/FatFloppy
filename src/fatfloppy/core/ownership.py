"""Exact relationships between stored file bytes and decoded disk sectors."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class FileSpan:
    """One slice of a decoded sector. Offsets are zero-based.

    Only data spans with a known file offset participate in file search.
    Links, slack and other metadata remain visible to the reverse lookup.
    """

    lba: int
    sector_offset: int
    length: int
    file_offset: Optional[int]
    role: str = "data"

    def __post_init__(self):
        if self.lba < 0 or self.sector_offset < 0 or self.length <= 0:
            raise ValueError("Invalid sector range")
        if self.file_offset is not None and self.file_offset < 0:
            raise ValueError("Invalid file offset")


@dataclass(frozen=True)
class Entry:
    """Preserve opaque filesystem operation paths separately from browser names."""

    path: str
    name: str
    directory: str
    is_dir: bool = False
    size: int = 0

    @property
    def display_path(self) -> str:
        # CP/M exposes different user areas in one flat browser listing.
        # Retain that distinction without showing opaque container addresses.
        prefix, separator, filename = self.path.partition(":")
        if (
            separator
            and prefix.startswith("/U")
            and prefix[2:].isdigit()
            and filename == self.name
        ):
            return f"{prefix}/{self.name}"
        # Commodore permits '/' as a literal filename character. Keep it
        # intact and show the parent separately from an ambiguous path.
        if not self.is_dir and "/" in self.name:
            return f"{self.name}  (in {self.directory})"
        return self.directory.rstrip("/") + "/" + self.name


class OwnershipIndex:
    """A snapshot of a mounted directory tree. Retain shared allocations."""

    def __init__(self, filesystem, entries: Iterable[Entry], *, is_cancelled=None):
        self.entries = {entry.path: entry for entry in entries}
        self._spans: dict[str, tuple[FileSpan, ...]] = {}
        self._owners: dict[int, list[tuple[Entry, FileSpan]]] = defaultdict(list)
        self.errors: dict[str, str] = {}
        for entry in self.entries.values():
            if is_cancelled and is_cancelled():
                raise InterruptedError("File lookup canceled")
            try:
                spans = tuple(filesystem.iter_file_spans(entry.path))
                for span in spans:
                    info = filesystem.disk.sector_info(span.lba)
                    if span.sector_offset + span.length > info.size:
                        raise ValueError(f"Range exceeds sector {span.lba}")
            except Exception as exc:
                # An unreadable chain must not hide its neighbours, or claim a
                # plausible-looking prefix of a file that failed validation.
                self.errors[entry.path] = str(exc)
                continue
            self._spans[entry.path] = spans
            for span in spans:
                self._owners[span.lba].append((entry, span))

    def spans_for(self, path: str) -> tuple[FileSpan, ...]:
        return self._spans.get(path, ())

    def owners(self, lba: int) -> tuple[tuple[Entry, FileSpan], ...]:
        return tuple(self._owners.get(lba, ()))
