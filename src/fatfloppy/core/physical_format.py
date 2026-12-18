# src/fatfloppy/core/physical_format.py
"""
Defines the data structures for representing a disk's physical geometry.

This module provides the necessary classes to describe the physical layout of a
floppy disk, including its dimensions (cylinders, heads), track characteristics
(sectors, encoding), and support for variable formats across different tracks.

Classes:
    TrackFormat: Describes the format of a single track or a range of tracks.
    PhysicalFormat: Encapsulates the complete physical geometry of a disk.
"""

import logging
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
from typing import NamedTuple, Optional


@dataclass
class TrackFormat:
    """
    Describes the layout and properties of a range of tracks.

    Attributes:
        track_start: The starting cylinder number for this format.
        track_end: The ending cylinder number for this format.
        head_start: The starting head number for this format.
        head_end: The ending head number for this format.
        sectors_per_track: The number of sectors on tracks with this format.
        encoding: The data encoding method (e.g., "MFM", "FM").
        rate: The data transfer rate in kbps (e.g., 250, 500).
        interleave: The sector interleave factor.
        bytes_per_sector: The size of each sector in bytes. Inherits from
                          PhysicalFormat if not specified.
        sector_translation_table: An optional explicit mapping of logical to
                                  physical sector IDs. If None, will be auto-generated
                                  from interleave during __post_init__.
        id_start: The starting sector ID number (usually 0 or 1), only for physical
                   drivers like Greaseweazle.
        iam_present: Whether an Index Address Mark is present.
        gap1_bytes, gap2_bytes, gap3_bytes: Optional gap sizes in bytes.
        cskew, hskew: Optional cylinder and head skew values.
        software_interleave: The controller reads translated sector IDs from
            a sequential recording instead of spacing IDs around the track.
    """

    track_start: int
    track_end: int
    head_start: int
    head_end: int
    sectors_per_track: int
    encoding: str
    rate: int
    interleave: Optional[int] = 1
    bytes_per_sector: Optional[int] = None
    sector_translation_table: Optional[list[int]] = field(default=None)
    id_start: int = 1
    iam_present: bool = True
    gap1_bytes: Optional[int] = None
    gap2_bytes: Optional[int] = None
    gap3_bytes: Optional[int] = None
    cskew: Optional[int] = None
    hskew: Optional[int] = None
    software_interleave: bool = False

    @property
    def rotational_interleave(self) -> Optional[int]:
        """Spacing of sector IDs on the medium, independent of software skew."""
        return 1 if self.software_interleave else self.interleave

    def __post_init__(self):
        """
        Ensures sector_translation_table is always populated and well-formed.

        If not explicitly provided, builds it automatically from interleave. An
        explicit table whose length does not match sectors_per_track would cause
        out-of-track byte offsets or IndexError downstream, so it is rebuilt from
        interleave with a warning instead (audit physical_format.py:290).
        """
        if self.sector_translation_table is None:
            self.sector_translation_table = self._build_translation_table()
        elif len(self.sector_translation_table) != self.sectors_per_track:
            logging.warning(
                "sector_translation_table length %d != sectors_per_track %d; "
                "rebuilding from interleave",
                len(self.sector_translation_table),
                self.sectors_per_track,
            )
            self.sector_translation_table = self._build_translation_table()

    def logical_to_physical_sector(self, logical_index: int) -> int:
        """
        Converts a logical sector index (0-based) to a physical sector ID.

        Args:
            logical_index: 0-based index into the track

        Returns:
            The physical sector ID

        Raises:
            IndexError: If logical_index is out of range
        """
        if not (0 <= logical_index < self.sectors_per_track):
            raise IndexError(
                f"Logical sector index {logical_index} out of range "
                f"(0-{self.sectors_per_track - 1})"
            )

        if self.sector_translation_table is None:
            self.sector_translation_table = self._build_translation_table()

        return self.sector_translation_table[logical_index]

    def matches(self, cylinder: int, head: int) -> bool:
        """
        Checks if this TrackFormat applies to the given cylinder and head.

        Args:
            cylinder: The cylinder number to check.
            head: The head number to check.

        Returns:
            True if the CH coordinates fall within this format's range.
        """
        return (
            self.track_start <= cylinder <= self.track_end
            and self.head_start <= head <= self.head_end
        )

    def _build_translation_table(self) -> list[int]:
        """
        Builds a sector translation table based on interleave.

        Maps logical sector indices (0-based) to physical sector IDs.

        Returns:
            A list where index is logical sector index and value is physical sector ID.
        """
        spt = self.sectors_per_track
        interleave = self.interleave if self.interleave > 0 else 1
        start_id = self.id_start

        order: list[int] = []
        used: list[bool] = [False] * spt
        idx = 0

        for i in range(spt):
            order.append(start_id + idx)  # Store sector ID
            used[idx] = True
            if i < spt - 1:
                idx = (idx + interleave) % spt
                while used[idx]:
                    idx = (idx + 1) % spt

        return order


class _TrackIndex(NamedTuple):
    """Prefix sums in cylinder/head order, with a final end sentinel."""

    sectors: tuple[int, ...]
    offsets: tuple[int, ...]


@lru_cache(maxsize=64)
def _index_tracks(
    cylinders: int,
    heads: int,
    ranges: tuple[tuple[int, int, int, int, int, int], ...],
    skip_gaps: bool = False,
) -> _TrackIndex:
    """Share immutable indexes between identical geometries, including IMG copies."""
    sectors = [0]
    offsets = [0]
    for cylinder in range(cylinders):
        for head in range(heads):
            for c0, c1, h0, h1, count, size in ranges:
                if c0 <= cylinder <= c1 and h0 <= head <= h1:
                    sectors.append(sectors[-1] + count)
                    offsets.append(offsets[-1] + count * size)
                    break  # Same first-match rule as get_track_format().
            else:
                if skip_gaps:
                    sectors.append(sectors[-1])
                    offsets.append(offsets[-1])
                    continue
                # Allow recovery reads up to the first gap in an incomplete disk.
                return _TrackIndex(tuple(sectors), tuple(offsets))
    return _TrackIndex(tuple(sectors), tuple(offsets))


@dataclass
class PhysicalFormat:
    """
    Encapsulates the complete physical geometry and properties of a disk.

    This class holds the overall dimensions of the disk and a list of
    TrackFormat objects that describe the layout of its tracks.

    Attributes:
        cylinders: The total number of cylinders.
        heads: The total number of heads.
        rpm: The rotational speed of the disk in revolutions per minute.
        heads_inverted: Whether the head numbering is physically inverted.
        bytes_per_sector: The default size of a sector in bytes.
        track_formats: A list of TrackFormat objects describing the disk's layout.
        logical_view_sides: For a single logical track sequence such as CBM,
            how many physical sides it represents. Display only, never used for I/O.
        read_only_image: Archive layout that must retain its original container.
    """

    cylinders: int
    heads: int
    rpm: int
    heads_inverted: bool
    bytes_per_sector: int
    track_formats: list[TrackFormat]
    logical_view_sides: Optional[int] = field(default=None, compare=False, repr=False)
    read_only_image: Optional[str] = None

    def __post_init__(self) -> None:
        """
        Validates the provided track formats after initialization.

        Checks for overlaps and ensures all tracks are covered. Also propagates
        the default bytes_per_sector to any TrackFormat that doesn't define its own.
        """
        covered = set()
        for tf in self.track_formats:
            if tf.bytes_per_sector is None:
                tf.bytes_per_sector = self.bytes_per_sector
            for c in range(tf.track_start, tf.track_end + 1):
                for h in range(tf.head_start, tf.head_end + 1):
                    if (c, h) in covered:
                        logging.warning(f"Overlap at cylinder {c}, head {h}")
                    covered.add((c, h))
        total_tracks = self.cylinders * self.heads
        if len(covered) != total_tracks:
            logging.warning(f"Track formats cover {len(covered)}/{total_tracks} tracks")

    @property
    def has_variable_bps(self) -> bool:
        """
        Checks if any track format defines a different bytes_per_sector.

        Returns:
            True if sector sizes vary across the disk, False otherwise.
        """
        if not self.track_formats:
            return False
        first_bps = self.track_formats[0].bytes_per_sector
        return any(tf.bytes_per_sector != first_bps for tf in self.track_formats)

    def _track_index(
        self, through: Optional[int] = None, *, skip_gaps: bool = False
    ) -> _TrackIndex:
        # Formats and their track descriptors are mutable. Key the cache by
        # values that determine the track starts, including in-place changes.
        # The current sector translation table is always read at lookup time.
        ranges = tuple(
            (
                tf.track_start,
                tf.track_end,
                tf.head_start,
                tf.head_end,
                tf.sectors_per_track,
                tf.bytes_per_sector,
            )
            for tf in self.track_formats
        )
        if skip_gaps:
            return _index_tracks(self.cylinders, self.heads, ranges, True)
        index = _index_tracks(self.cylinders, self.heads, ranges)
        required = self.cylinders * self.heads if through is None else through + 1
        covered = len(index.sectors) - 1
        if covered < required:
            cylinder, head = divmod(covered, self.heads)
            raise ValueError(f"No TrackFormat for cylinder {cylinder}, head {head}")
        return index

    @property
    def sector_count(self) -> int:
        """Count described sectors in map order, skipping absent tracks."""
        return self._track_index(skip_gaps=True).sectors[-1]

    def sector_lba(self, cylinder: int, head: int, index: int) -> int:
        """Map a logical sector to its ordinal, even on mixed-size tracks."""
        self.validate_chs(cylinder, head, index)
        starts = self._track_index(skip_gaps=True).sectors
        return starts[cylinder * self.heads + head] + index

    def sector_chs(self, lba: int) -> tuple[int, int, int]:
        """Invert sector_lba without assuming uniform sector sizes or IDs."""
        return self._lookup_sector(lba, self._track_index(skip_gaps=True).sectors)

    @property
    def total_bytes(self) -> int:
        """Return storage capacity using each track's actual sector size."""
        return self._track_index().offsets[-1]

    @property
    def total_sectors(self) -> int:
        """Return the number of sectors across all tracks."""
        return self._track_index().sectors[-1]

    @classmethod
    def create_default(cls) -> "PhysicalFormat":
        """
        Creates a default PhysicalFormat instance (e.g., 1.44MB).

        Returns:
            A PhysicalFormat instance with standard 1.44MB floppy settings.
        """
        default_track_format = TrackFormat(
            track_start=0,
            track_end=79,
            head_start=0,
            head_end=1,
            sectors_per_track=18,
            encoding="MFM",
            rate=500,
            interleave=1,
            iam_present=True,
            gap3_bytes=84,
        )
        return cls(
            cylinders=80,
            heads=2,
            rpm=300,
            heads_inverted=False,
            bytes_per_sector=512,
            track_formats=[default_track_format],
        )

    def chs_to_byte_offset(self, cylinder: int, head: int, sector: int) -> int:
        """
        Converts CHS coordinates to a byte offset from the start of the disk image.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The logical sector index (0-based, sequential within track).

        Returns:
            The calculated byte offset.
        """
        self.validate_chs(cylinder, head, sector)
        track = cylinder * self.heads + head
        byte_offset = self._track_index(through=track).offsets[track]
        tf = self.get_track_format(cylinder, head)
        position = tf.logical_to_physical_sector(sector) - tf.id_start
        if not 0 <= position < tf.sectors_per_track:
            raise ValueError(
                f"Raw IMG cannot preserve the sector IDs on cylinder {cylinder}, head {head}. "
                "Keep a metadata-based image instead."
            )
        return byte_offset + position * tf.bytes_per_sector

    def get_bytes_per_sector(self, cylinder: int, head: int) -> int:
        """
        Gets the bytes per sector for a specific cylinder and head.

        Args:
            cylinder: The cylinder number.
            head: The head number.

        Returns:
            The sector size in bytes.
        """
        return self.get_track_format(cylinder, head).bytes_per_sector

    def get_physical_head(self, logical_head: int) -> int:
        """
        Maps a logical head number to a physical head number if heads are inverted.

        Args:
            logical_head: The logical head number (usually 0 or 1).

        Returns:
            The corresponding physical head number.
        """
        return 1 - logical_head if self.heads_inverted else logical_head

    def get_sectors_per_track(self, cylinder: int, head: int) -> int:
        """
        Gets the sectors per track for a specific cylinder and head.

        Args:
            cylinder: The cylinder number.
            head: The head number.

        Returns:
            The number of sectors on the specified track.
        """
        return self.get_track_format(cylinder, head).sectors_per_track

    def get_track_format(self, cylinder: int, head: int) -> TrackFormat:
        """
        Retrieves the TrackFormat for a specific cylinder and head.

        Args:
            cylinder: The cylinder number.
            head: The head number.

        Returns:
            The matching TrackFormat object.

        Raises:
            ValueError: If no applicable TrackFormat is found.
        """
        for tf in self.track_formats:
            if tf.matches(cylinder, head):
                return tf
        raise ValueError(f"No TrackFormat for cylinder {cylinder}, head {head}")

    def lba_to_chs(self, lba: int) -> tuple[int, int, int]:
        """
        Converts a Logical Block Address (LBA) to CHS coordinates.

        Args:
            lba: The LBA to convert.

        Returns:
            A tuple containing (cylinder, head, logical_sector_index) where
            logical_sector_index is 0-based and sequential within the track.

        Raises:
            ValueError: If the LBA is out of range.
            NotImplementedError: If the disk has variable sector sizes.
        """
        if self.has_variable_bps:
            raise NotImplementedError(
                "LBA to CHS is not supported for variable sector sizes."
            )
        return self._lookup_sector(lba, self._track_index().sectors)

    def _lookup_sector(self, lba: int, starts: tuple[int, ...]) -> tuple[int, int, int]:
        if not 0 <= lba < starts[-1]:
            raise ValueError(f"LBA {lba} exceeds total sectors {starts[-1]}")
        track = bisect_right(starts, lba) - 1
        cylinder, head = divmod(track, self.heads)
        return cylinder, head, lba - starts[track]

    def validate_chs(self, cylinder: int, head: int, sector: int) -> None:
        """
        Validates that the given CHS coordinates are within the disk's bounds.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The logical sector index (0-based, sequential within track).

        Raises:
            ValueError: If any CHS value is out of range.
        """
        if not (0 <= cylinder < self.cylinders and 0 <= head < self.heads):
            raise ValueError(f"Invalid CHS: {cylinder}, {head}, {sector}")

        track_format = self.get_track_format(cylinder, head)
        max_sectors = track_format.sectors_per_track

        if not (0 <= sector < max_sectors):
            raise ValueError(
                f"Sector {sector} out of range (0-{max_sectors - 1}) "
                f"for C:{cylinder} H:{head}"
            )
