"""Decoded sector addresses and evidence from the image or drive."""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SectorMetadata:
    """Optional driver evidence. Absent IDs fall back to the track layout."""

    sector_id: Optional[int] = None
    flags: frozenset[str] = frozenset()
    detail: str = ""


@dataclass(frozen=True)
class SectorInfo:
    """A logical position on the map, independent of physical sector numbering."""

    lba: int
    cylinder: int
    head: int
    index: int
    sector_id: int
    size: int
    flags: frozenset[str] = frozenset()
    detail: str = ""

    @property
    def readable(self) -> bool:
        """Allow suspect bytes but never present synthesized padding as a read."""
        return self.flags.isdisjoint({"missing", "truncated", "unreadable"})

    @property
    def status(self) -> str:
        return ", ".join(sorted(self.flags)) or "No reported errors"


@dataclass(frozen=True)
class DecodedSector:
    """A complete sector, or a reason why its payload is unavailable."""

    info: SectorInfo
    data: Optional[bytes]
