import datetime
import struct
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Optional

from ..disk import Disk
from ..format_profile import FormatProfile
from ..northstar import is_northstar, northstar_geometry
from ..northstar_cpm import northstar_cpm_layout, northstar_cpm_parameters
from ..northstar_mount import is_northstar_drive
from ..ownership import FileSpan
from ..physical_format import PhysicalFormat
from ..utils.logging_config import get_logger
from .fs_base import FileInfo, Filesystem

CPM_SECTOR_SIZE = 128
CPM_DIRECTORY_ENTRIES_PER_SECTOR = CPM_SECTOR_SIZE // 32
CPM_EXTENT_SIZE = 16 * 1024
CPM_BLOCK_SIZE_DEFAULT = 1024
CPM_DEFAULT_DATETIME = datetime.datetime(1978, 1, 1)
CPM_ATTR_RO = 0x80
CPM_ATTR_SYS = 0x40
CPM_RECORDS_PER_EXTENT = 128
CPM_EOF_CHAR = 0x1A
CPM_DELETED_ENTRY_MARKER = 0xE5
# Per-slot validity penalty for all-zero directory entries. Tolerated (a few are
# benign empties) but scored down so the cleanest interpretation wins when a
# wrong sector skew pulls empty data into the directory (see get_validity_score).
CPM_ZERO_ENTRY_PENALTY = 3
# Characters the CP/M CCP/BDOS treat as delimiters; illegal inside file names.
CPM_ILLEGAL_NAME_CHARS = set("<>,;:=?*[] ")
# Bytes that may appear in a plain ASCII text file: TAB, LF, FF, CR, the
# printable range 0x20-0x7E, and SUB (0x1A) - the CP/M text-EOF marker, which
# CP/M-era text files end with, so it must count as text for the pure-text
# rejection in _scan_for_cpm_dpb to catch them.
CPM_TEXT_FILE_BYTES = bytes((0x09, 0x0A, 0x0C, 0x0D, CPM_EOF_CHAR)) + bytes(
    range(0x20, 0x7F)
)


@dataclass
class CPMDiskParameterBlock:
    """
    Represents the CP/M Disk Parameter Block (DPB).

    The DPB defines the logical and physical layout of the disk, including
    sector and block sizes, directory size, and reserved areas.

    Attributes:
        spt: Sectors Per Track (total logical 128-byte sectors on a track).
        bsh: Block SHift factor (log2(data allocation block size / 128)).
        blm: BLock Mask (2^BSH - 1).
        exm: EXtent Mask (0 for 16k extents, 1 for 32k, etc.).
        dsm: DiSk Max allocation block number (total blocks - 1).
        drm: DiRectory Max entry number (total directory entries - 1).
        al0: ALlocation bitmap byte 0.
        al1: ALlocation bitmap byte 1.
        cks: ChecKSUM vector size (0 means directory is not checksummed).
        off: OFFset, number of reserved tracks.
        skew: Software sector interleave factor applied per track (1 = none).
            Some controllers (e.g. the Heath/Zenith H17) store hard-sectored
            CP/M disks with a soft skew that is not reflected in the physical
            sector order, so the filesystem must de-skew when reading.
    """

    spt: int = 0
    bsh: int = 0
    blm: int = 0
    exm: int = 0
    dsm: int = 0
    drm: int = 0
    al0: int = 0
    al1: int = 0
    cks: int = 0
    off: int = 0
    skew: int = 1
    # Detectors return a config and discard the scoring filesystem. Carry
    # inference through that handoff, keeping each selectable candidate clean.
    _inferred_layouts: tuple["CPMDiskParameterBlock", ...] = field(
        default=(), compare=False, repr=False
    )

    # A verified BIOS may reserve additional allocation blocks via AL0.
    # Unconfirmed profiles historically contain unreliable AL0 defaults.
    _bios_reserved_blocks: int = field(default=0, repr=False)

    @property
    def block_size(self) -> int:
        """
        Calculates the data allocation block size in bytes.

        Returns:
            The block size in bytes.
        """
        return CPM_SECTOR_SIZE * (2**self.bsh)

    @property
    def directory_blocks(self) -> int:
        """
        Calculates how many allocation blocks are used by the directory.

        Returns:
            The number of directory blocks.
        """
        if self.block_size == 0:
            return 0
        occupied = ((self.drm + 1) * 32 + self.block_size - 1) // self.block_size
        return max(occupied, self._bios_reserved_blocks)

    @property
    def pointer_count(self) -> int:
        """A directory entry has exactly 16 bytes for its allocation vector."""
        return 16 if self.dsm <= 255 else 8

    @property
    def max_extent_mask(self) -> int:
        """Largest packed extent the allocation vector can address."""
        return self.pointer_count * self.block_size // CPM_EXTENT_SIZE - 1

    @staticmethod
    def data_geometry(pf: PhysicalFormat, off: int) -> tuple[int, int]:
        """Return SPT and usable records, allowing mixed-density system tracks."""
        tracks = pf.cylinders * pf.heads
        if not 0 <= off < tracks:
            raise ValueError("Invalid CP/M system track count.")
        if any(
            tf.bytes_per_sector < CPM_SECTOR_SIZE
            or tf.bytes_per_sector % CPM_SECTOR_SIZE
            for tf in pf.track_formats
        ):
            raise ValueError("CP/M requires whole 128-byte records per sector.")

        def records(track: int) -> int:
            tf = pf.get_track_format(*divmod(track, pf.heads))
            return tf.sectors_per_track * (tf.bytes_per_sector // CPM_SECTOR_SIZE)

        spt = records(off)
        if len(pf.track_formats) == 1:
            return spt, (tracks - off) * spt
        return spt, sum(records(track) for track in range(off, tracks))

    def validate(self, pf: PhysicalFormat) -> None:
        """Reject unrepresentable allocations before recognition or formatting."""
        spt, data_records = self.data_geometry(pf, self.off)
        if self.spt != spt or spt <= 0 or self.skew < 1:
            raise ValueError("Invalid CP/M track layout.")
        if not 3 <= self.bsh <= 7 or self.blm != (1 << self.bsh) - 1:
            raise ValueError("Invalid CP/M block shift or block mask.")
        if not 1 <= self.dsm <= 0xFFFF or (self.dsm + 1) << self.bsh > data_records:
            raise ValueError("CP/M allocation blocks exceed the data area.")
        if (
            self.drm < 0
            or (self.drm + 1) % CPM_DIRECTORY_ENTRIES_PER_SECTOR
            or self.directory_blocks > min(16, self.dsm)
        ):
            raise ValueError("Invalid CP/M directory size.")
        # Some named legacy profiles intentionally leave unused pointers.
        if self.exm not in (0, 1, 3, 7, 15) or self.exm > self.max_extent_mask:
            raise ValueError("CP/M extent exceeds the available block pointers.")

    @property
    def max_file_size(self) -> int:
        """
        Calculates the maximum theoretical file size for this disk geometry.

        Returns:
            The maximum file size in bytes.
        """
        num_pointers_per_extent = 16 if self.dsm <= 255 else 8
        return (self.exm + 1) * num_pointers_per_extent * self.block_size


@dataclass
class CPMDirectoryEntry:
    """
    Represents a 32-byte CP/M directory entry.

    Each entry describes a file's extent, which is a portion of a file's data.
    A single file can be composed of multiple extents (directory entries).

    Attributes:
        user: User number (0-15 for normal files, 0xE5 for deleted).
        name: The 8-character filename.
        ext: The 3-character file extension.
        ex: Low five bits of the logical extent number.
        s1: Reserved / System use.
        xh: High bits of the logical extent number (S2 in CP/M 2.2).
        rc: Record count in the last logical extent (up to 128 records).
        blks: Allocation block pointers.
        attributes_raw: Raw attribute bits from the directory entry.
    """

    user: int = 0
    name: str = ""
    ext: str = ""
    ex: int = 0
    s1: int = 0
    xh: int = 0
    rc: int = 0
    blks: list[int] = field(default_factory=list)
    attributes_raw: dict[str, int] = field(default_factory=dict)

    @property
    def extent_number(self) -> int:
        """Last logical extent represented by EX's low five bits and S2."""
        return (self.ex & 0x1F) | ((self.xh & 0x3F) << 5)

    @property
    def read_only(self) -> bool:
        return bool(self.attributes_raw.get("t1", 0) & CPM_ATTR_RO)

    def get_attributes(self) -> str:
        """
        Generates a human-readable string of the file's attributes.

        Returns:
            A string representing the file attributes (e.g., "U0-R-S").
        """
        attr_str_parts = [f"U{self.user}"]
        if self.read_only:
            attr_str_parts.append("R")
        if self.attributes_raw.get("t2", 0) & 0x80:
            attr_str_parts.append("S")
        if self.attributes_raw.get("t3", 0) & 0x80:
            attr_str_parts.append("A")
        return "-".join(attr_str_parts)

    def get_filename(self) -> str:
        """
        Constructs the full 8.3 filename from the entry.

        Extension-less entries render without a trailing dot ("NOEXT", the
        CP/M convention), matching what _parse_cpm_path produces so every
        consumer of the rendered name (list/read/delete/rewrite) agrees.

        Returns:
            The formatted filename string (e.g., "FILENAME.EXT" or "NOEXT").
        """
        name_clean = "".join(chr(ord(c) & 0x7F) for c in self.name).strip()
        ext_clean = "".join(chr(ord(c) & 0x7F) for c in self.ext).strip()
        return f"{name_clean}.{ext_clean}" if ext_clean else name_clean

    def is_deleted(self) -> bool:
        """
        Checks if the directory entry is marked as deleted.

        Returns:
            True if deleted, False otherwise.
        """
        return self.user == CPM_DELETED_ENTRY_MARKER


class CPMFilesystem(Filesystem):
    """
    Provides an interface to a CP/M filesystem on a disk image.

    This class handles filesystem detection, metadata parsing (DPB), and
    file operations like reading, writing, deleting, and listing files.
    """

    filesystem_type: ClassVar[str] = "CPM"
    filesystem_aliases: ClassVar[list[str]] = ["CP/M"]
    validity_threshold: ClassVar[int] = 50
    config_class: ClassVar[type] = CPMDiskParameterBlock
    VALIDITY_THRESHOLD = validity_threshold

    def __init__(self, disk: Disk, config: Optional[CPMDiskParameterBlock] = None):
        """
        Initializes the CPMFilesystem instance.

        Args:
            disk: The Disk object to operate on.
            config: Optional CP/M Disk Parameter Block for this filesystem.
        """
        super().__init__(disk)
        self.logger = get_logger(self.__class__.__name__)
        self.dpb: Optional[CPMDiskParameterBlock] = config
        self._init_completed = False
        self._cached_directory: Optional[list[CPMDirectoryEntry]] = None
        self._cached_allocation_map: Optional[set[int]] = None
        self._cached_validity_score: Optional[int] = None
        self._unnamed_extent = False
        self._skew_table_cache: dict[tuple[int, int], list[int]] = {}
        # Inferred layouts are ordered by inspection preference. Only a
        # single mapping, or an explicit DPB, can authorize modification.
        self.inferred_layouts = config._inferred_layouts if config else ()
        if self.inferred_layouts:
            self.dpb = replace(config, _inferred_layouts=())

        if self.disk and self.disk.physical_format:
            if self.dpb:
                try:
                    self._initialize_parameters()
                    self._init_completed = True
                    self.logger.info(
                        "CP/M Filesystem initialized successfully with provided DPB."
                    )
                except ValueError as e:
                    self.logger.error(
                        f"CP/M Initialization failed with provided DPB: {e}"
                    )
            else:
                if self._try_derive_dpb():
                    try:
                        self._initialize_parameters()
                        self._init_completed = True
                        self.logger.info(
                            "CP/M Filesystem initialized with derived DPB based on physical format."
                        )
                    except ValueError as e:
                        self.logger.error(
                            f"CP/M Initialization failed with derived DPB: {e}"
                        )
                else:
                    self.logger.warning(
                        "CP/M Filesystem initialized without a DPB. "
                        "get_validity_score() will be required to confirm format."
                    )
        else:
            self.logger.warning(
                "CP/M Filesystem initialized without disk or physical format."
            )

    @property
    def allocation_unit_size(self) -> int:
        """
        Returns the size of a single allocation block in bytes.

        Returns:
            The allocation unit size in bytes.
        """
        if self.dpb:
            return self.dpb.block_size
        return 0

    @classmethod
    def get_format_definitions(cls) -> dict[str, FormatProfile]:
        """
        Returns all CP/M format definitions provided by this plugin.

        Returns:
            Dictionary mapping format names to FormatProfile objects.
        """
        from .formats.cpm_formats import CPM_FORMATS

        return CPM_FORMATS

    @staticmethod
    def configs_match(config1: Any, config2: Any) -> bool:
        """
        Compares two CP/M configuration objects for equality.

        Args:
            config1: The first configuration object.
            config2: The second configuration object.

        Returns:
            True if the configurations match, False otherwise.
        """
        if not isinstance(config1, CPMDiskParameterBlock) or not isinstance(
            config2, CPMDiskParameterBlock
        ):
            return False
        return (
            config1.spt == config2.spt
            and config1.bsh == config2.bsh
            and config1.dsm == config2.dsm
            and config1.drm == config2.drm
            and config1.directory_blocks == config2.directory_blocks
            and config1.exm == config2.exm
            and config1.off == config2.off
            and config1.skew == config2.skew
        )

    @staticmethod
    def create_config_from_params(
        format_info: dict[str, Any], physical_format: PhysicalFormat
    ) -> Optional[CPMDiskParameterBlock]:
        """
        Creates a CPMDiskParameterBlock config from parameters.

        Args:
            format_info: Dictionary containing CP/M parameters.
            physical_format: The physical format of the disk.

        Returns:
            A configured CPMDiskParameterBlock object, or None on error.
        """
        logger = get_logger("CPMFilesystem")

        try:
            off = format_info.get("off", 2)
            spt, data_records = CPMDiskParameterBlock.data_geometry(
                physical_format, off
            )
            # A 1 KiB layout needs sixteen pointers per logical extent. Once
            # DSM crosses 255, each pointer doubles in width and only eight fit.
            small_dsm = format_info.get("dsm", (data_records >> 3) - 1)
            bsh = format_info.get("bsh", 3 if small_dsm <= 255 else 4)
            if not 3 <= bsh <= 7:
                return None
            dpb = CPMDiskParameterBlock(
                spt=format_info.get("spt", spt),
                bsh=bsh,
                blm=format_info.get("blm", (1 << bsh) - 1),
                dsm=format_info.get("dsm", (data_records >> bsh) - 1),
                drm=format_info.get("drm", 63),
                cks=format_info.get("cks", 0),
                off=off,
                skew=format_info.get("skew", 1),
            )
            dpb.exm = format_info.get("exm", dpb.max_extent_mask)
            dpb.validate(physical_format)
            directory_mask = (0xFFFF << (16 - dpb.directory_blocks)) & 0xFFFF
            dpb.al0 = format_info.get("al0", directory_mask >> 8)
            dpb.al1 = format_info.get("al1", directory_mask & 0xFF)
            return dpb
        except (ValueError, TypeError) as e:
            logger.debug(f"Invalid CP/M config: {e}")
            return None

    def check(self) -> bool:
        """
        Performs a basic consistency check on the filesystem.

        Returns:
            True if the filesystem appears consistent, False otherwise.
        """
        self.logger.warning("Filesystem check not implemented for this type.")
        return True

    def create_directory(self, _path: str) -> None:
        """
        CP/M does not support hierarchical directories.

        Args:
            path: The directory path, unused.

        Raises:
            NotImplementedError: Always raised as CP/M does not support directories.
        """
        self.logger.warning(
            "CP/M 2.2 does not support traditional directory creation via this method."
        )
        raise NotImplementedError(
            "CP/M create_directory not applicable in the standard sense."
        )

    def delete(self, path: str) -> None:
        """
        Deletes a file by marking its directory entries as unused (0xE5).

        Args:
            path: The path to the file to delete (e.g., "U0:FILENAME.EXT").

        Raises:
            IOError: If the filesystem is not considered valid.
            FileNotFoundError: If the specified file does not exist.
        """
        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem not valid")

        # A cached listing may contain only a recoverable directory prefix.
        # Mutations always require a fresh, complete directory scan.
        self._cached_directory, self._cached_allocation_map = self._mutation_snapshot()
        user, parsed_filename = self._parse_cpm_path(path, self._cached_directory)

        indices_to_delete = []
        for i, entry in enumerate(self._cached_directory):
            if (
                not entry.is_deleted()
                and entry.user == user
                and entry.get_filename().upper() == parsed_filename.upper()
            ):
                if entry.read_only:
                    raise PermissionError(f"CP/M file '{path}' is read-only.")
                indices_to_delete.append(i)

        if not indices_to_delete:
            raise FileNotFoundError(f"File '{path}' not found.")

        sectors_to_modify = defaultdict(bytearray)
        for index in indices_to_delete:
            cpm_track, log_sec, offset = self._map_dir_entry_index_to_location(index)
            key = (cpm_track, log_sec)

            if key not in sectors_to_modify:
                sector = self._read_logical_sector(cpm_track, log_sec)
                if len(sector) != CPM_SECTOR_SIZE:
                    raise OSError("Incomplete directory sector during deletion.")
                sectors_to_modify[key] = bytearray(sector)

            sectors_to_modify[key][offset] = CPM_DELETED_ENTRY_MARKER

        for (cpm_track, log_sec), data in sectors_to_modify.items():
            self._write_logical_sector(cpm_track, log_sec, bytes(data))

        self.logger.info(
            f"Deleted file '{path}' by marking {len(indices_to_delete)} directory entries."
        )
        self._cached_directory = None
        self._cached_allocation_map = None
        self.disk.flush()

    def delete_recursive(self, path: str) -> bool:
        """
        Deletes a file (CP/M has no directories, so this is an alias for delete).

        Args:
            path: The path to the file to delete.

        Returns:
            True if deletion was successful, False otherwise.
        """
        try:
            self.delete(path)
            return True
        except Exception:
            return False

    def format_fs(
        self,
        profile: FormatProfile,
        volume_label: Optional[str] = None,  # noqa: ARG002
    ) -> None:
        """
        Formats the disk with a CP/M filesystem layout.

        This involves clearing the system tracks and initializing the directory area
        with 0xE5 bytes.

        Args:
            profile: The FormatProfile containing the target DPB.
            volume_label: Not used for CP/M (parameter kept for interface compatibility).

        Raises:
            ValueError: If the profile does not contain a valid CPMDiskParameterBlock.
            IOError: If writing to the disk fails.
        """
        if not isinstance(profile.filesystem_config, CPMDiskParameterBlock):
            raise ValueError(
                "FormatProfile for CP/M must contain a CPMDiskParameterBlock."
            )

        original_dpb = self.dpb
        self.dpb = profile.filesystem_config
        try:
            self._initialize_parameters()
        except ValueError as e:
            self.dpb = original_dpb
            raise ValueError(
                f"Failed to re-initialize parameters with new DPB for format: {e}"
            ) from e

        self.inferred_layouts = ()
        self.logger.info(f"Formatting disk with CP/M profile: {profile.name}")

        num_reserved_cpm_tracks = self.dpb.off
        self.logger.info(f"Clearing {num_reserved_cpm_tracks} reserved CP/M tracks...")
        for i in range(num_reserved_cpm_tracks):
            phys_cyl, phys_head = self._cpm_track_to_chs_coords(i)
            spt = self.disk.physical_format.get_sectors_per_track(phys_cyl, phys_head)
            bps = self.disk.physical_format.get_bytes_per_sector(phys_cyl, phys_head)
            fill_data = bytes([CPM_DELETED_ENTRY_MARKER] * bps)
            for logical_sector_index in range(spt):
                try:
                    self.disk.write_sector(
                        phys_cyl, phys_head, logical_sector_index, fill_data
                    )
                except Exception as e:
                    self.logger.error(
                        f"Error writing to reserved track {i} "
                        f"(C:{phys_cyl} H:{phys_head} LS:{logical_sector_index}): {e}"
                    )
                    raise OSError("Failed to clear system tracks during format") from e

        dir_logical_128b_sectors_count = ((self.dpb.drm + 1) * 32) // CPM_SECTOR_SIZE
        self.logger.info(
            f"Clearing {dir_logical_128b_sectors_count} logical 128-byte sectors for directory..."
        )
        blank_sector_128b = bytes([CPM_DELETED_ENTRY_MARKER] * CPM_SECTOR_SIZE)
        current_cpm_track_idx = self.dpb.off
        current_logical_128b_sec_on_cpm_track_idx = 0

        for _ in range(dir_logical_128b_sectors_count):
            try:
                self._write_logical_sector(
                    current_cpm_track_idx,
                    current_logical_128b_sec_on_cpm_track_idx,
                    blank_sector_128b,
                )
            except Exception as e:
                self.logger.error(
                    f"Error writing to directory area CP/M_T:{current_cpm_track_idx} "
                    f"Log.S:{current_logical_128b_sec_on_cpm_track_idx}: {e}"
                )
                raise OSError("Failed to clear directory area during format") from e

            logical_spt_for_dir_track = self._get_logical_spt(current_cpm_track_idx)
            current_logical_128b_sec_on_cpm_track_idx += 1
            if (
                logical_spt_for_dir_track > 0
                and current_logical_128b_sec_on_cpm_track_idx
                >= logical_spt_for_dir_track
            ):
                current_logical_128b_sec_on_cpm_track_idx = 0
                current_cpm_track_idx += 1

        self.logger.info("Data area not explicitly cleared (standard for CP/M format).")
        self._cached_directory = []
        self._cached_allocation_map = set(range(self.dpb.directory_blocks))
        # Invalidate the cached validity score so the freshly formatted disk is
        # re-scored instead of returning a stale pre-format result. [cpm_fs.py:500]
        self._cached_validity_score = None
        self.disk.flush()
        self.logger.info(
            "CP/M formatting complete (system tracks and directory cleared)."
        )

    def get_allocated_units(self) -> list[int]:
        """
        Returns a sorted list of all allocated block numbers.

        Returns:
            A list of integers representing the used block numbers.
        """
        if self.get_validity_score() < self.validity_threshold or not self.dpb:
            return []
        if self._cached_allocation_map is None:
            self._load_allocation_map()

        return (
            sorted(self._cached_allocation_map) if self._cached_allocation_map else []
        )

    def get_disk_map_layout(self) -> dict[str, Any]:
        """
        Provides data for visualizing the disk layout.

        Returns:
            A dictionary containing layout information for disk visualization.
        """
        if (
            not self.dpb
            or not self.disk
            or not self.disk.physical_format
            or not self._init_completed
        ):
            return {}

        pf = self.disk.physical_format
        allocated = set(self.get_allocated_units())
        records_per_block = self.dpb.block_size // CPM_SECTOR_SIZE
        directory_blocks = self.dpb.directory_blocks

        # The map counts disk sectors. CP/M addresses 128-byte records, with
        # allocation block zero starting immediately after the system tracks.
        # Invert the same soft-skew translation that file reads use. The
        # driver and renderer each apply the track's physical ID table later.
        data_units: dict[int, int] = {}
        sector_types: dict[int, str] = {}
        track_lba = 0
        record = 0
        for track in range(pf.cylinders * pf.heads):
            tf = pf.get_track_format(*self._cpm_track_to_chs_coords(track))
            records_per_sector = tf.bytes_per_sector // CPM_SECTOR_SIZE
            for index in range(tf.sectors_per_track):
                if track < self.dpb.off:
                    sector_types[track_lba + index] = "system"
                    continue
                _, _, sector, _ = self._map_logical_to_sector_location(
                    track, index * records_per_sector
                )
                lba = track_lba + sector
                block = record // records_per_block
                record += records_per_sector
                if (record - 1) // records_per_block != block:
                    # A sector spanning multiple units has no single owner.
                    sector_types[lba] = "unknown"
                elif block < directory_blocks:
                    sector_types[lba] = "directory"
                elif block > self.dpb.dsm:
                    sector_types[lba] = "system"
                else:
                    data_units[lba] = block
                    sector_types[lba] = (
                        "data_used" if block in allocated else "data_free"
                    )
            track_lba += tf.sectors_per_track

        def get_cpm_sector_type_lba(lba: int) -> str:
            return sector_types.get(lba, "unknown")

        legend_colors = {
            "System Tracks": "#A0A0A0",
            "Directory": "#FFFF00",
            "Used Data Block": "#FF00FF",
            "Free Data Block": "#808080",
        }
        legend = [
            ("System Tracks", legend_colors["System Tracks"]),
            ("Directory", legend_colors["Directory"]),
            ("Used Data Block", legend_colors["Used Data Block"]),
            ("Free Data Block", legend_colors["Free Data Block"]),
        ]
        type_map = {
            "system": legend_colors["System Tracks"],
            "directory": legend_colors["Directory"],
            "data_used": legend_colors["Used Data Block"],
            "data_free": legend_colors["Free Data Block"],
            "unknown": "#008B8B",
        }

        data_track_format = pf.get_track_format(
            *self._cpm_track_to_chs_coords(self.dpb.off)
        )
        alloc_unit_phys_sectors = max(
            1, self.dpb.block_size // data_track_format.bytes_per_sector
        )

        return {
            "legend": legend,
            "get_sector_type": get_cpm_sector_type_lba,
            "allocation_unit_size_sectors": alloc_unit_phys_sectors,
            "get_allocation_unit": data_units.get,
            "first_data_sector": min(data_units, default=track_lba),
            "type_color_map": type_map,
        }

    def get_display_info(self) -> dict[str, str]:
        """
        Returns a dictionary of key CP/M filesystem parameters for display.

        Returns:
            A dictionary of filesystem properties.
        """
        if not self.dpb:
            return {"Error": "CP/M DPB not available."}
        return {
            "Filesystem Type": "CP/M",
            "Sectors Per Track (DPB SPT - logical 128b)": str(self.dpb.spt),
            "Block Shift (BSH)": str(self.dpb.bsh),
            "Block Mask (BLM)": hex(self.dpb.blm),
            "Extent Mask (EXM)": hex(self.dpb.exm),
            "Max Alloc Block (DSM)": str(self.dpb.dsm),
            "Max Dir Entries (DRM+1)": str(self.dpb.drm + 1),
            "Dir Alloc Bytes (AL0,AL1)": f"{hex(self.dpb.al0)}, {hex(self.dpb.al1)}",
            "Checksum Vector Size (CKS)": str(self.dpb.cks),
            "Reserved Tracks (OFF)": str(self.dpb.off),
            "Calculated Block Size": f"{self.dpb.block_size} bytes",
            "Calculated Directory Blocks": str(self.dpb.directory_blocks),
        }

    def get_file_allocation_units(self, path: str) -> list[int]:
        """
        Gets the list of allocation block numbers used by a specific file.

        Args:
            path: The path to the file (e.g., "FILENAME.EXT" or "U0:FILENAME.EXT").

        Returns:
            A list of allocation block numbers used by the file, in order of extents.
            Returns an empty list if the file doesn't exist or has no allocated blocks.

        Raises:
            IOError: If the filesystem is not valid.
        """
        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem is not valid or not recognized as CP/M.")

        if self._cached_directory is None:
            self._cached_directory = self._read_directory_entries()

        user, parsed_filename = self._parse_cpm_path(path, self._cached_directory)
        file_extents = []
        for entry in self._cached_directory:
            if (
                not entry.is_deleted()
                and entry.user == user
                and entry.get_filename().upper() == parsed_filename.upper()
            ):
                file_extents.append(entry)

        if not file_extents:
            self.logger.warning(f"File '{path}' not found in directory.")
            return []

        file_extents.sort(key=lambda e: e.extent_number)

        all_blocks = []
        for extent in file_extents:
            for block_num in extent.blks:
                if 0 < block_num <= self.dpb.dsm:
                    all_blocks.append(block_num)

        self.logger.debug(f"File '{path}' uses {len(all_blocks)} blocks: {all_blocks}")
        return all_blocks

    def get_free_space(self) -> tuple[int, int]:
        """
        Calculates the free and total data space on the disk.

        Returns:
            A tuple containing (free_bytes, total_bytes).
        """
        if self.get_validity_score() < self.validity_threshold or not self.dpb:
            return 0, 0

        total_alloc_blocks_on_disk = self.dpb.dsm + 1
        total_data_bytes_possible = total_alloc_blocks_on_disk * self.dpb.block_size
        allocated_block_count = len(self.get_allocated_units())
        free_blocks = total_alloc_blocks_on_disk - allocated_block_count
        free_bytes = free_blocks * self.dpb.block_size

        return free_bytes, total_data_bytes_possible

    def get_specific_config(self) -> Optional[CPMDiskParameterBlock]:
        """
        Returns the specific filesystem configuration object.

        Returns:
            The CPMDiskParameterBlock object, or None if not initialized.
        """
        if self.dpb and self.inferred_layouts:
            return replace(self.dpb, _inferred_layouts=self.inferred_layouts)
        return self.dpb

    def get_validity_score(self) -> int:
        """
        Scores the likelihood that the disk contains a valid CP/M filesystem.

        Returns:
            An integer score from 0 (not CP/M) to 100 (definitely CP/M).
        """
        if self._cached_validity_score is not None:
            return self._cached_validity_score

        if not self.disk or not self.disk.physical_format:
            self.logger.debug("Score: 0 (No disk or physical format for validation.)")
            return 0

        if not self.dpb:
            # No DPB supplied (e.g. a CP/M disk whose geometry matches no shipped
            # profile): infer one from the disk by scanning candidate layouts.
            inferred = self._scan_for_cpm_dpb()
            if inferred is None:
                self._cached_validity_score = 0
                return 0
            self.dpb = inferred

        return self._score_layout()

    def _score_layout(
        self, probe_cache: Optional[dict[tuple[int, int, int], bytes]] = None
    ) -> int:
        """Score one DPB. Share physical sector reads only during one inference."""
        try:
            self._initialize_parameters()
            score = 5

            dir_logical_sectors = ((self.dpb.drm + 1) * 32) // CPM_SECTOR_SIZE
            current_cpm_track = self.dpb.off
            logical_sector_idx = 0

            all_dir_bytes = bytearray()

            for _ in range(dir_logical_sectors):
                try:
                    if probe_cache is None:
                        sector_data = self._read_logical_sector(
                            current_cpm_track, logical_sector_idx
                        )
                    else:
                        sector_data = self._read_logical_sector(
                            current_cpm_track,
                            logical_sector_idx,
                            probe_cache=probe_cache,
                        )
                    all_dir_bytes.extend(sector_data)

                    logical_spt = self._get_logical_spt(current_cpm_track)
                    if logical_spt > 0:
                        logical_sector_idx += 1
                        if logical_sector_idx >= logical_spt:
                            logical_sector_idx = 0
                            current_cpm_track += 1
                    else:
                        break
                except Exception as e:
                    self.logger.debug(f"Score: 0 (Cannot read directory sector: {e})")
                    self._cached_validity_score = 0
                    return 0

            # Unknown status bytes are weak evidence of data sectors being
            # mistaken for a directory. Use them only to break profile ties.
            self.unrecognized_slots = sum(
                status > 0x21 and status != CPM_DELETED_ENTRY_MARKER
                for status in all_dir_bytes[::32]
            )
            complete_directory = (
                len(all_dir_bytes) == (self.dpb.drm + 1) * 32 and len(all_dir_bytes) > 0
            )
            # Deletion changes only the user byte; old names and allocations
            # in deleted slots do not make an otherwise empty directory invalid.
            if complete_directory and all(
                all_dir_bytes[i] == CPM_DELETED_ENTRY_MARKER
                for i in range(0, len(all_dir_bytes), 32)
            ):
                score += 75
                final_score = min(100, score)
                self.logger.info(
                    f"CP/M validation score (empty formatted): {final_score}"
                )
                self._cached_validity_score = final_score
                return final_score

            self._unnamed_extent = False
            total_entries = len(all_dir_bytes) // 32
            plausible_entries = 0
            active_entries_count = 0
            valid_filenames_count = 0
            empty_file_entries = 0
            zero_entries = 0

            for i in range(total_entries):
                entry_bytes = all_dir_bytes[i * 32 : (i + 1) * 32]
                user_num = entry_bytes[0]

                if not any(entry_bytes):
                    # An all-zero 32-byte slot is an unused directory entry on
                    # disks formatted with 0x00 fill (rather than the usual 0xE5).
                    # It is benign - tolerate it instead of treating it as a
                    # wrong-interleave failure (which the null-filename check
                    # below would otherwise raise). But a *wrong* sector skew on
                    # a sparse disk also pulls empty (all-zero) data sectors into
                    # the directory region, so all-zero slots are counted and
                    # penalized below: the correct interpretation is the cleanest
                    # one, and this keeps skew/interleave disambiguation intact.
                    zero_entries += 1
                    continue

                if user_num == CPM_DELETED_ENTRY_MARKER:
                    plausible_entries += 1
                    continue

                if 0 <= user_num <= 15:
                    active_entries_count += 1
                    raw_name_and_ext = entry_bytes[1:12]

                    name_hex = " ".join(f"{b:02X}" for b in entry_bytes[1:9])
                    ext_hex = " ".join(f"{b:02X}" for b in entry_bytes[9:12])
                    self.logger.debug(
                        f"Entry {i} (U{user_num}): name=[{name_hex}] ext=[{ext_hex}]"
                    )

                    significant_bytes = [
                        b for b in raw_name_and_ext if b not in (0, 0x20, 0xA0)
                    ]

                    if not significant_bytes:
                        if self._recoverable_unnamed_extent(entry_bytes):
                            self._unnamed_extent = True
                            continue
                        self.logger.debug(
                            f"Score: 0 (Entry {i}: active user {user_num} with null filename - "
                            "wrong interleave)"
                        )
                        self._cached_validity_score = 0
                        return 0

                    for b in significant_bytes:
                        if b == 0x7F or b == 0xFF:
                            self.logger.debug(
                                f"Score: 0 (Entry {i}: DEL/0xFF char 0x{b:02X}, user={user_num})"
                            )
                            self._cached_validity_score = 0
                            return 0

                        masked = b & 0x7F

                        if b >= 0x80:
                            if not (
                                (ord("A") <= masked <= ord("Z"))
                                or (ord("0") <= masked <= ord("9"))
                                or masked == ord("-")
                                or masked == ord("_")
                            ):
                                self.logger.debug(
                                    f"Score: 0 (Entry {i}: invalid high-bit char 0x{b:02X} "
                                    f"(masked={chr(masked) if 32 <= masked <= 126 else '?'}), "
                                    f"user={user_num})"
                                )
                                self._cached_validity_score = 0
                                return 0
                        else:
                            if not (0x21 <= b <= 0x7E):
                                self.logger.debug(
                                    f"Score: 0 (Entry {i}: invalid char 0x{b:02X}, "
                                    f"user={user_num})"
                                )
                                self._cached_validity_score = 0
                                return 0

                    plausible_entries += 1
                    valid_filenames_count += 1
                    # With no allocations, only a properly named initial
                    # zero-length extent supplies positive evidence. RC=0 alone
                    # is insufficient: EX/S2 can describe preceding records.
                    stem = bytes(b & 0x7F for b in entry_bytes[1:9]).rstrip(b" ")
                    ext = bytes(b & 0x7F for b in entry_bytes[9:12]).rstrip(b" ")
                    if (
                        stem
                        and all(
                            0x21 <= b <= 0x7E
                            and chr(b) not in CPM_ILLEGAL_NAME_CHARS
                            and b != ord(".")
                            for b in stem + ext
                        )
                        and entry_bytes[12] == 0
                        and not any(entry_bytes[14:32])
                    ):
                        empty_file_entries += 1
                    self.logger.debug(f"Entry {i}: VALID")

            if plausible_entries < 1 or (
                self._unnamed_extent and not valid_filenames_count
            ):
                self.logger.debug(
                    f"Score: 0 (Found {plausible_entries} plausible entries)"
                )
                self._cached_validity_score = 0
                return 0

            score += 40

            if valid_filenames_count > 0:
                filename_bonus = min(20, valid_filenames_count * 2)
                score += filename_bonus
                self.logger.debug(
                    f"Found {valid_filenames_count} valid filenames, bonus={filename_bonus}"
                )

            if active_entries_count > 0:
                valid_blocks = 0
                total_blocks = 0

                for i in range(total_entries):
                    entry_bytes = all_dir_bytes[i * 32 : (i + 1) * 32]
                    user_num = entry_bytes[0]

                    if user_num > 15 or not any(entry_bytes):
                        continue
                    entry = self._parse_directory_entry(entry_bytes)
                    if entry is None or entry.rc > CPM_RECORDS_PER_EXTENT:
                        self._cached_validity_score = 0
                        return 0
                    blocks = [block for block in entry.blks if block]
                    if len(blocks) < self._required_blocks(entry):
                        self._cached_validity_score = 0
                        return 0
                    total_blocks += len(blocks)
                    valid_blocks += sum(block <= self.dpb.dsm for block in blocks)

                if total_blocks > 0:
                    block_ratio = valid_blocks / total_blocks
                    if block_ratio < 0.8:
                        self.logger.debug(
                            f"Score: 0 (Too many invalid blocks: {valid_blocks}/{total_blocks})"
                        )
                        self._cached_validity_score = 0
                        return 0
                    score += int(30 * block_ratio)
                elif (
                    complete_directory
                    and empty_file_entries == active_entries_count
                    and plausible_entries + zero_entries == total_entries
                ):
                    # Empty files correctly allocate no blocks. Give the same
                    # consistency bonus only when every live entry is empty and
                    # no unknown directory statuses were silently skipped.
                    score += 30

            # Penalize all-zero directory slots: a few are benign empties, but a
            # wrong skew/interleave on a sparse disk produces many (misread empty
            # data), so a cleaner reading outscores a corrupt one (cpm_fs.py:834).
            score -= zero_entries * CPM_ZERO_ENTRY_PENALTY

            final_score = max(0, min(100, int(score)))
            self.logger.info(
                f"CP/M validation score: {final_score} ({valid_filenames_count} valid files)"
            )
            if (
                probe_cache is not None
                and complete_directory
                and final_score >= self.validity_threshold
            ):
                self._cached_directory = [
                    self._parse_directory_entry(all_dir_bytes[i : i + 32])
                    for i in range(0, len(all_dir_bytes), 32)
                ]
            self._cached_validity_score = final_score
            return final_score

        except Exception as e:
            self.logger.debug(f"get_validity_score check failed with exception: {e}")
            self._cached_validity_score = 0
            return 0

    def _recoverable_unnamed_extent(self, raw: bytes) -> bool:
        # Burcon system disks can have an allocated extent with an all-space
        # name. Keep its blocks, expose only named files, and never let it
        # qualify an inferred interleave. Require an independently known BIOS.
        if not self.dpb._bios_reserved_blocks or raw[1:12] != b" " * 11:
            return False
        entry = self._parse_directory_entry(raw)
        return (
            entry is not None
            and entry.rc > 0
            and self._extent_pointers_match(entry)
            and all(
                self.dpb.directory_blocks <= block <= self.dpb.dsm
                for block in entry.blks
                if block
            )
        )

    def _scan_for_cpm_dpb(self) -> Optional[CPMDiskParameterBlock]:
        """
        Infers a CP/M Disk Parameter Block by scanning candidate layouts.

        CP/M carries no on-disk geometry, so for disks with no matching profile
        this tries plausible combinations of reserved tracks (off), block size
        (bsh), directory size (drm) and software sector skew, scores each with
        the normal CP/M validator (which rejects any garbage directory entry),
        and keeps every credible layout listing at least one real file with
        a plausible CP/M filename (_plausible_inferred_filename). Requiring a
        plausibly-named listed file prevents an all-deleted/empty region - or
        one printable-garbage slot in game data - on a non-CP/M disk from
        registering as CP/M.

        The skew sweep lets hard-sectored disks (e.g. the Heath/Zenith H17,
        whose driver exposes raw physical order) be read: an interleave of 1 is
        tried first, so disks that need no skew behave exactly as before.

        Returns:
            The preferred inspection DPB, or None if CP/M is implausible.
            All credible mappings are exposed through inferred_layouts.
        """
        pf = self.disk.physical_format
        if pf.has_variable_bps or pf.bytes_per_sector % CPM_SECTOR_SIZE != 0:
            return None

        # An all-printable-text byte stream is a text file, not a disk image.
        if self._image_is_pure_text():
            self.logger.debug(
                "DPB inference rejected: image content is printable text"
                " (plus optional trailing NUL padding)"
            )
            return None

        # Distinct skew numbers may yield exactly the same permutation.
        # Compare every track shape, including sectors outside the directory.
        sector_counts = sorted({tf.sectors_per_track for tf in pf.track_formats})
        skews = {}
        for skew in (1, 4, 2, 3, 5, 6):
            mapping = tuple(tuple(self._skew_table(n, skew)) for n in sector_counts)
            skews.setdefault(mapping, skew)

        # A shorter directory can hide later files, and a wrong skew can
        # recover a perfect-looking directory but scramble the data. Rank
        # for inspection, while retaining every credible mapping for review.
        ranked = []
        recovery = []
        probe_cache = {}
        for off in (2, 1, 3, 0, 4):
            for bsh in range(3, 8):
                for drm in (63, 127, 255, 31):
                    for skew in skews.values():
                        dpb = self.create_config_from_params(
                            {"off": off, "bsh": bsh, "drm": drm, "skew": skew}, pf
                        )
                        if dpb is None:
                            continue
                        probe = CPMFilesystem(self.disk, config=dpb)
                        score = probe._score_layout(probe_cache)
                        entries = probe._cached_directory
                        if not entries:
                            continue
                        files = sum(
                            self._plausible_inferred_filename(group[0].get_filename())
                            for (user, _), group in probe._group_extents(
                                entries
                            ).items()
                            if 0 <= user <= 15
                        )
                        if not files:
                            continue
                        candidate = ((score, files, drm), dpb)
                        try:
                            probe._validate_mutation_allocation(entries)
                        except OSError:
                            recovery.append(candidate)
                        else:
                            ranked.append(candidate)
        layouts = sorted(ranked or recovery, key=lambda item: item[0], reverse=True)
        self.inferred_layouts = tuple(dpb for _, dpb in layouts)
        return self.inferred_layouts[0] if self.inferred_layouts else None

    def _image_is_pure_text(self) -> bool:
        """True if the image is a text file: every readable byte is ASCII
        text (CPM_TEXT_FILE_BYTES), except an optional trailing-only run of
        0x00 padding. Used only by DPB *inference* as a rejection signal;
        profile-based and explicit-DPB paths never call it.

        A real CP/M volume always contains non-text bytes *mid-image*: every
        valid directory entry's EX byte is 0x00 for the first extent, unused
        slots are 0xE5 or 0x00 fill, and the directory sits before the data
        area - so "text plus trailing NULs only" can never describe a
        claimable CP/M disk (inference additionally requires at least one
        plausibly-named listed file, which an empty disk cannot supply). A
        byte stream of that shape is therefore a text file - e.g. a DIR
        listing saved alongside disk images - which the layout sweep would
        otherwise claim: newline bytes (0x0A/0x0D) are valid CP/M user
        numbers and the printable words after them parse as plausible
        filenames. The trailing-NUL tolerance matters because text files
        extracted from block-oriented filesystems (e.g. the RT-11 listing
        p732i.dir.txt) commonly end in NUL padding from a block-padded
        transfer. Any other non-text byte - a 0x00 followed later by data,
        or a 0xE5 anywhere - disables the gate, so it can never block a
        real disk image. The scan covers the whole image (floppy-sized
        inputs) and exits on the first disqualifying byte.
        """
        # A text file is never physical media; never force a full-disk hardware scan.
        if self.disk.driver.driver_category == "physical":
            return False
        pf = self.disk.physical_format
        saw_text = False
        in_nul_tail = False  # inside what must be a trailing 0x00 run
        for cylinder in range(pf.cylinders):
            for head in range(pf.heads):
                for sector in range(pf.get_sectors_per_track(cylinder, head)):
                    try:
                        data = self.disk.read_sector(cylinder, head, sector)
                    except Exception:
                        # Partial image (e.g. a small text file under a
                        # synthesized geometry): an unreadable tail is not
                        # evidence either way.
                        continue
                    if not data:
                        continue
                    if in_nul_tail:
                        if any(data):
                            return False  # the 0x00 run was not trailing
                        continue
                    text = data.rstrip(b"\x00")
                    if text.translate(None, CPM_TEXT_FILE_BYTES):
                        return False  # incl. any mid-sector 0x00
                    if text:
                        saw_text = True
                    if len(text) < len(data):
                        in_nul_tail = True
        return saw_text

    @staticmethod
    def _plausible_inferred_filename(name: str) -> bool:
        """Plausibility gate for DPB *inference* only (never applied when a
        profile or explicit DPB supplies the layout).

        The sweep tries hundreds of candidate layouts, so a single
        printable-garbage directory slot in non-CP/M data can hijack a disk
        (corpus: Archon.d64, a C64 crack disk whose game data held one such
        slot). A layout is only accepted on the strength of filenames a real
        CP/M system would create: uppercase (the CCP upcases all input) and
        starting with a letter or digit.
        """
        stem = name.partition(".")[0]
        if not stem or not ("A" <= stem[0] <= "Z" or "0" <= stem[0] <= "9"):
            return False
        return not any("a" <= c <= "z" for c in name)

    def get_volume_label(self) -> Optional[str]:
        """
        CP/M does not have a standard volume label concept.

        Returns:
            Always returns None for CP/M filesystems.
        """
        return None

    def list_directory(self, path: str) -> list[FileInfo]:
        """
        Lists all files in the root directory.

        Args:
            path: Must be "/" as CP/M does not support subdirectories.

        Returns:
            A list of FileInfo objects representing the files.

        Raises:
            IOError: If the filesystem is not valid.
            NotImplementedError: If a path other than "/" is provided.
        """
        return self._list_directory(path, require_complete=False)

    def list_directory_strict(self, path: str) -> list[FileInfo]:
        """Rescan every directory sector before transferring any files."""
        return self._list_directory(path, require_complete=True)

    def _list_directory(self, path: str, *, require_complete: bool) -> list[FileInfo]:
        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem is not valid or not recognized as CP/M.")
        if path != "/":
            raise NotImplementedError("Subdirectories not supported in CP/M")

        if require_complete or self._cached_directory is None:
            self._cached_directory = self._read_directory_entries(
                require_complete=require_complete
            )
            self._cached_allocation_map = None

        file_groups = defaultdict(list)
        for entry in self._cached_directory:
            if not entry.is_deleted() and 0 <= entry.user <= 15:
                name = entry.get_filename()
                if name:
                    file_groups[entry.user, name].append(entry)

        files = []
        for key, group in file_groups.items():
            user, full_name = key
            group.sort(key=lambda e: e.extent_number)

            total_rc = sum(self._extent_record_count(e) for e in group)
            size = total_rc * CPM_SECTOR_SIZE
            # Surface protection even if only a later extent was marked.
            representative = next((e for e in group if e.read_only), group[0])
            attr = representative.get_attributes()

            files.append(
                FileInfo(
                    name=full_name,
                    size=size,
                    is_dir=False,
                    datetime=CPM_DEFAULT_DATETIME,
                    attributes=attr,
                    starting_cluster=0,
                    extra_data=group,
                    path=f"/U{user}:{full_name}",
                )
            )
        return files

    def resolve_import_path(self, parent: str, name: str) -> str:
        if parent != "/" or "/" in name:
            raise ValueError("Use a CP/M filename with an optional user number")
        self._validate_write_filename(name)
        # The browser may have recovered only the first directory sectors.
        # Missing names in that cache must never authorize a replacement.
        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem not valid")
        entries = self._read_directory_entries(require_complete=True)
        user, filename = self._parse_cpm_path(name, entries)
        path = f"/U{user}:{filename}"
        if any(
            entry.user == user and entry.get_filename().upper() == filename
            for entry in entries
        ):
            raise FileExistsError(f"{path} already exists")
        return path

    def name_hint(self) -> str:
        """Short description of CP/M naming rules, for dialogs."""
        return "8.3 format (CP/M)"

    def read_file(self, path: str) -> bytes:
        """
        Reads the complete content of a specified file.

        This method will search for the file across all user areas unless a
        specific user is provided (e.g., "U5:MYFILE.TXT"). If multiple files
        with the same name exist under different users, it reads the one from
        the lowest user number.

        Args:
            path: The path of the file to read.

        Returns:
            The original bytes of all used 128-byte records, including final
            record padding. Filename extensions never change the returned bytes;
            text decoding and CP/M EOF presentation belong to the viewer.

        Raises:
            IOError: If the filesystem is not valid.
            FileNotFoundError: If the file cannot be found.
            ValueError: If the filename format is invalid.
        """
        return self.read_file_with_status(path)[0]

    def _file_extents(self, path: str) -> list[CPMDirectoryEntry]:
        """Resolve the stored user and filename using the same rules for reads and spans."""
        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem is not valid or not recognized as CP/M.")

        if self._cached_directory is None:
            self._cached_directory = self._read_directory_entries()

        specified_user, filename = self._split_user_prefix(path)
        filename = self._catalog_filename(
            filename, specified_user, self._cached_directory
        )
        all_file_groups = self._group_extents(self._cached_directory)
        matching_groups = []
        search_filename_key = filename.upper()
        for (user, file_key), group in all_file_groups.items():
            if file_key == search_filename_key and (
                specified_user is None or user == specified_user
            ):
                matching_groups.append(group)

        if not matching_groups:
            raise FileNotFoundError(f"File {path} not found")
        if len(matching_groups) > 1:
            self.logger.warning(
                f"File '{filename}' exists for multiple users; reading from lowest user number."
            )
            matching_groups.sort(key=lambda g: g[0].user)

        return matching_groups[0]

    def _complete_file_layout(self, group: list[CPMDirectoryEntry]) -> bool:
        # A directory prefix can hide later extents even when every visible
        # extent is individually valid.
        return (
            len(self._cached_directory) == self.dpb.drm + 1
            and self._complete_extent_sequence(group)
            and all(self._extent_pointers_match(entry) for entry in group)
        )

    def _block_sector_slices(self, block: int) -> Iterator[tuple[int, int, int]]:
        """Map a CP/M block to (LBA, offset, length) slices in record order."""
        if not self.dpb.directory_blocks <= block <= self.dpb.dsm:
            raise OSError(f"Invalid CP/M data block {block}")
        geometry = self.disk.physical_format
        track, record = self._block_to_track_sector(block)
        remaining = self.dpb.block_size
        while remaining:
            c, h, index, start = self._map_logical_to_sector_location(track, record)
            length = min(remaining, geometry.get_bytes_per_sector(c, h) - start)
            if length <= 0 or length % CPM_SECTOR_SIZE:
                raise OSError("Invalid CP/M sector size for a whole-record span")
            yield geometry.sector_lba(c, h, index), start, length
            remaining -= length
            record += length // CPM_SECTOR_SIZE
            if record >= self._get_logical_spt(track):
                track += 1
                record = 0

    def iter_file_spans(self, path: str) -> Iterator[FileSpan]:
        """Map used 128-byte records, including EOF padding, with separate block slack."""
        group = self._file_extents(path)
        if not self._complete_file_layout(group):
            raise OSError(f"Incomplete CP/M extent layout for {path}")
        offset = 0
        for entry in group:
            remaining = self._extent_record_count(entry) * CPM_SECTOR_SIZE
            for block in entry.blks[: self._required_blocks(entry)]:
                for lba, start, length in self._block_sector_slices(block):
                    used = min(remaining, length)
                    if used:
                        yield FileSpan(lba, start, used, offset)
                        offset += used
                        remaining -= used
                    if used < length:
                        yield FileSpan(lba, start + used, length - used, None, "slack")

    def read_file_with_status(self, path: str) -> tuple[bytes, bool]:
        """Return the available bytes and whether the file is partial or damaged."""
        group = self._file_extents(path)
        data = bytearray()

        for entry in group:
            extent_data = bytearray()
            for block in entry.blks:
                if block != 0:
                    block_data = self._read_block(block)
                    extent_data.extend(block_data)
            used_data = extent_data[
                : self._extent_record_count(entry) * CPM_SECTOR_SIZE
            ]
            data.extend(used_data)

        partial = not self._complete_file_layout(group) or len(data) < (
            sum(self._extent_record_count(entry) for entry in group) * CPM_SECTOR_SIZE
        )
        return bytes(data), partial

    def _extent_record_count(self, entry: CPMDirectoryEntry) -> int:
        """Count all logical extents packed into one physical directory entry.

        EX identifies the last used 16 KiB logical extent, while RC counts
        records only within that final logical extent (cpmtools cpm(5)).
        """
        return (entry.extent_number & self.dpb.exm) * CPM_RECORDS_PER_EXTENT + entry.rc

    def _required_blocks(self, entry: CPMDirectoryEntry) -> int:
        """Number of allocation pointers required by the recorded file length."""
        return (self._extent_record_count(entry) + self.dpb.blm) >> self.dpb.bsh

    def suggest_import_name(
        self, host_name: str, existing_names: Iterable[str], is_dir: bool = False
    ) -> str:
        """
        Derives a valid, unique CP/M 8.3 name from a host filename.

        CP/M directory names are ASCII and its command processor treats
        '<>,;:=?*[] ' as delimiters, so those and any non-ASCII characters are
        replaced with '_' before applying the base 8.3 policy. The result
        always passes _validate_write_filename().

        Args:
            host_name: The filename from the host filesystem.
            existing_names: Names already present on the disk.
            is_dir: True when importing a directory entry (CP/M has none, but
                the base contract is preserved).

        Returns:
            A valid, unique on-disk 8.3 name.
        """
        cleaned = "".join(
            "_" if (c in CPM_ILLEGAL_NAME_CHARS or not c.isascii()) else c
            for c in host_name
        )
        return super().suggest_import_name(cleaned, existing_names, is_dir)

    def write_file(self, path: str, data: bytes) -> None:
        """
        Writes data to a file on the CP/M filesystem.

        Plans replacement using a complete directory snapshot before writing
        data blocks and committing the updated directory entries.

        Args:
            path: The path of the file to write (e.g., "U0:NEWFILE.TXT").
            data: The binary data to write to the file.

        Raises:
            IOError: If the filesystem is invalid, there's not enough space,
                     or the directory is full.
            ValueError: If the DPB is not set, or the filename is not a valid
                strict 8.3 CP/M name (see _validate_write_filename).
        """
        # Strict 8.3 gate for new names; lookups (read/delete) stay lenient so
        # existing on-disk names written by legacy tools remain reachable.
        self._validate_write_filename(path)

        if self.get_validity_score() < self.validity_threshold:
            raise OSError("Filesystem not valid")

        if not self.dpb:
            raise ValueError("DPB not set.")
        block_size = self.dpb.block_size
        if block_size == 0:
            raise OSError("Block size is zero, cannot write file.")

        num_records_total = (
            (len(data) + CPM_SECTOR_SIZE - 1) // CPM_SECTOR_SIZE if data else 0
        )
        records_per_directory_entry = (self.dpb.exm + 1) * CPM_RECORDS_PER_EXTENT
        # A zero-length file still needs one directory entry (rc=0, no blocks),
        # otherwise an empty write silently creates nothing (audit cpm_fs.py:1120).
        num_dir_entries_needed = max(
            1,
            (num_records_total + records_per_directory_entry - 1)
            // records_per_directory_entry,
        )
        num_blocks_needed = (len(data) + block_size - 1) // block_size if data else 0

        self.logger.info(
            f"Writing '{path}': {len(data)} bytes, needs {num_blocks_needed} "
            f"blocks, {num_dir_entries_needed} dir entries."
        )

        # Verify the new file fits BEFORE deleting the old one, counting the
        # blocks and directory entries the old file would release. This
        # guarantees a failed overwrite never destroys the original
        # (audit cpm_fs.py:1108).
        self._cached_directory, self._cached_allocation_map = self._mutation_snapshot()
        user, parsed_filename = self._parse_cpm_path(path, self._cached_directory)

        old_entries = [
            e
            for e in self._cached_directory
            if not e.is_deleted()
            and e.user == user
            and e.get_filename().upper() == parsed_filename.upper()
        ]
        if any(entry.read_only for entry in old_entries):
            raise PermissionError(f"CP/M file '{path}' is read-only.")
        old_entries.sort(key=lambda entry: entry.extent_number)
        if old_entries:
            # A legacy stem can contain a literal dot. Preserve the original
            # field boundary when replacing it through the editor.
            base_name, ext_name = old_entries[0].name, old_entries[0].ext
        else:
            base_name, _, ext_name = parsed_filename.partition(".")
        old_block_count = sum(sum(1 for b in e.blks if b != 0) for e in old_entries)
        old_entry_count = len(old_entries)

        free_now = len(set(range(self.dpb.dsm + 1)) - self._cached_allocation_map)
        if num_blocks_needed > free_now + old_block_count:
            raise OSError(
                f"Not enough free space. Required: {num_blocks_needed}, "
                f"Available: {free_now + old_block_count}."
            )
        free_slots_now = sum(1 for e in self._cached_directory if e.is_deleted())
        if num_dir_entries_needed > free_slots_now + old_entry_count:
            raise OSError(
                f"Directory is full. Required: {num_dir_entries_needed}, "
                f"Available: {free_slots_now + old_entry_count}."
            )

        # Reclaim the old entry's resources only in the plan. Deleting it first
        # would make a later directory read failure destroy a valid old file.
        old_blocks = {block for entry in old_entries for block in entry.blks if block}
        free_blocks = sorted(
            (set(range(self.dpb.dsm + 1)) - self._cached_allocation_map) | old_blocks
        )
        blocks_to_use = free_blocks[:num_blocks_needed]

        free_dir_slots = [
            i
            for i, e in enumerate(self._cached_directory)
            if e.is_deleted() or e in old_entries
        ]
        dir_slots_to_use = free_dir_slots[:num_dir_entries_needed]

        records_rem = num_records_total
        blocks_consumed = 0
        sectors_to_modify = defaultdict(bytearray)

        for index, entry in enumerate(self._cached_directory):
            if entry not in old_entries:
                continue
            cpm_track, log_sec, offset = self._map_dir_entry_index_to_location(index)
            key = (cpm_track, log_sec)
            if key not in sectors_to_modify:
                sector = self._read_logical_sector(cpm_track, log_sec)
                if len(sector) != CPM_SECTOR_SIZE:
                    raise OSError("Incomplete directory sector during replacement.")
                sectors_to_modify[key] = bytearray(sector)
            sectors_to_modify[key][offset] = CPM_DELETED_ENTRY_MARKER

        for i in range(num_dir_entries_needed):
            extent_records = min(records_rem, records_per_directory_entry)
            records_rem -= extent_records
            last_logical_in_entry = max(extent_records - 1, 0) // CPM_RECORDS_PER_EXTENT
            extent_number = i * (self.dpb.exm + 1) + last_logical_in_entry
            if extent_number >= (1 << 11):
                raise ValueError("File exceeds the CP/M extent number limit.")
            rc = extent_records - last_logical_in_entry * CPM_RECORDS_PER_EXTENT

            bytes_in_this_extent = extent_records * CPM_SECTOR_SIZE
            blocks_for_this_extent = (
                bytes_in_this_extent + block_size - 1
            ) // block_size
            extent_blocks = blocks_to_use[
                blocks_consumed : blocks_consumed + blocks_for_this_extent
            ]
            blocks_consumed += blocks_for_this_extent

            # Keep existing per-extent flags, inheriting the first extent's
            # attributes when a replacement grows beyond its previous size.
            attributes = {}
            if old_entries:
                source = old_entries[i] if i < old_entry_count else old_entries[0]
                attributes = source.attributes_raw
            new_entry = CPMDirectoryEntry(
                user=user,
                name=base_name,
                ext=ext_name,
                ex=extent_number & 0x1F,
                s1=0,
                xh=extent_number >> 5,
                rc=rc,
                blks=extent_blocks,
                attributes_raw=attributes,
            )
            entry_bytes = self._format_entry_to_bytes(new_entry)

            cpm_track, log_sec, offset = self._map_dir_entry_index_to_location(
                dir_slots_to_use[i]
            )
            key = (cpm_track, log_sec)

            if key not in sectors_to_modify:
                sector = self._read_logical_sector(cpm_track, log_sec)
                if len(sector) != CPM_SECTOR_SIZE:
                    raise OSError("Incomplete directory sector during write.")
                sectors_to_modify[key] = bytearray(sector)
            sectors_to_modify[key][offset : offset + 32] = entry_bytes

        # Write the data blocks first, then commit the directory entries, so a
        # failure during block writes leaves the directory unchanged rather than
        # leaving valid-looking entries pointing at stale data (audit cpm_fs.py:1108).
        data_to_write = bytearray(data)
        if len(data_to_write) > 0 and len(data_to_write) % CPM_SECTOR_SIZE != 0:
            padding_needed = CPM_SECTOR_SIZE - (len(data_to_write) % CPM_SECTOR_SIZE)
            data_to_write.extend([CPM_EOF_CHAR] * padding_needed)

        for i, block_num in enumerate(blocks_to_use):
            chunk = data_to_write[i * block_size : (i + 1) * block_size]
            self._write_block(block_num, bytes(chunk))

        for (cpm_track, log_sec), mod_data in sectors_to_modify.items():
            self._write_logical_sector(cpm_track, log_sec, bytes(mod_data))

        self.logger.info(f"Successfully wrote file '{path}'.")
        self._cached_directory = None
        self._cached_allocation_map = None
        self.disk.flush()

    def _block_to_track_sector(self, block_num: int) -> tuple[int, int]:
        """
        Converts a data block number to its starting logical track and sector.

        Args:
            block_num: The block number to convert.

        Returns:
            A tuple of (cpm_track, logical_sector_on_track).

        Raises:
            ValueError: If the DPB is not set or block_size is zero.
        """
        if not self.dpb:
            raise ValueError("DPB not set.")
        if self.dpb.block_size == 0:
            raise ValueError("DPB.block_size is zero.")

        logical_128byte_sectors_per_alloc_block = self.dpb.block_size // CPM_SECTOR_SIZE
        start_logical_128byte_sector_for_block_global = (
            block_num * logical_128byte_sectors_per_alloc_block
        )
        current_track = self.dpb.off
        sectors_remaining = start_logical_128byte_sector_for_block_global

        while True:
            spt_for_current_track = self._get_logical_spt(current_track)
            if spt_for_current_track == 0:
                raise ValueError(
                    f"Logical SPT for track {current_track} is zero, cannot map block."
                )
            if sectors_remaining < spt_for_current_track:
                return current_track, sectors_remaining
            sectors_remaining -= spt_for_current_track
            current_track += 1

    def _cpm_track_to_chs_coords(self, cpm_track: int) -> tuple[int, int]:
        """
        Converts a linear CP/M track number to physical CHS coordinates.

        Args:
            cpm_track: The CP/M track number.

        Returns:
            A tuple of (cylinder, head).

        Raises:
            ValueError: If physical format is not available.
        """
        if not self.disk.physical_format:
            raise ValueError("Physical format not available.")
        heads = self.disk.physical_format.heads
        cylinder = cpm_track // heads
        head = cpm_track % heads
        return cylinder, head

    def _format_entry_to_bytes(self, entry: CPMDirectoryEntry) -> bytes:
        """
        Serializes a CPMDirectoryEntry object into a 32-byte array.

        Args:
            entry: The directory entry to serialize.

        Returns:
            A 32-byte representation of the entry.

        Raises:
            ValueError: If the DPB is not available.
        """
        if not self.dpb:
            raise ValueError("DPB not available.")

        entry_bytes = bytearray(32)
        entry_bytes[0] = entry.user

        name_padded = entry.name.upper().ljust(8, " ")
        ext_padded = entry.ext.upper().ljust(3, " ")

        entry_bytes[1:9] = name_padded.encode("ascii")
        entry_bytes[9:12] = ext_padded.encode("ascii")

        for i in range(1, 9):
            entry_bytes[i] |= entry.attributes_raw.get(f"f{i}", 0) & 0x80
        if "t1" in entry.attributes_raw:
            entry_bytes[9] |= entry.attributes_raw.get("t1", 0) & 0x80
        if "t2" in entry.attributes_raw:
            entry_bytes[10] |= entry.attributes_raw.get("t2", 0) & 0x80
        if "t3" in entry.attributes_raw:
            entry_bytes[11] |= entry.attributes_raw.get("t3", 0) & 0x80

        entry_bytes[12] = entry.ex
        entry_bytes[13] = entry.s1
        entry_bytes[14] = entry.xh
        entry_bytes[15] = entry.rc

        if len(entry.blks) > self.dpb.pointer_count or any(
            not 0 <= block <= self.dpb.dsm for block in entry.blks
        ):
            raise ValueError("Cannot encode CP/M allocation pointers.")
        for i, block_num in enumerate(entry.blks):
            if self.dpb.dsm > 255:
                struct.pack_into("<H", entry_bytes, 16 + i * 2, block_num)
            else:
                entry_bytes[16 + i] = block_num

        return bytes(entry_bytes)

    def _get_logical_spt(self, cpm_track_num: int) -> int:
        """
        Calculates the number of logical 128-byte sectors for a CP/M track.

        Args:
            cpm_track_num: The CP/M track number.

        Returns:
            The number of logical 128-byte sectors on this track.

        Raises:
            ValueError: If disk, physical_format, or DPB is not available.
        """
        if not self.disk or not self.disk.physical_format or not self.dpb:
            raise ValueError(
                "Disk, physical_format, or DPB not available for SPT calculation."
            )

        phys_cyl, phys_head = self._cpm_track_to_chs_coords(cpm_track_num)

        if phys_cyl >= self.disk.physical_format.cylinders:
            self.logger.warning(
                f"Track number {cpm_track_num} (phys cyl {phys_cyl}) exceeds max physical "
                f"cylinder {self.disk.physical_format.cylinders - 1}. Falling back to DPB.spt"
            )
            return self.dpb.spt

        phys_spt = self.disk.physical_format.get_sectors_per_track(phys_cyl, phys_head)
        phys_bps = self.disk.physical_format.get_bytes_per_sector(phys_cyl, phys_head)

        if phys_bps < CPM_SECTOR_SIZE:
            self.logger.error(
                f"Track {cpm_track_num}: physical BPS ({phys_bps}) < "
                f"logical BPS ({CPM_SECTOR_SIZE}). Not supported."
            )
            return 0

        return phys_spt * (phys_bps // CPM_SECTOR_SIZE)

    def _group_extents(
        self, raw_entries: list[CPMDirectoryEntry]
    ) -> dict[tuple[int, str], list[CPMDirectoryEntry]]:
        """
        Groups raw directory entries by file, creating a per-file extent list.

        Args:
            raw_entries: The list of raw directory entries.

        Returns:
            A dictionary mapping (user, filename) to list of extents.
        """
        files = defaultdict(list)
        for entry in raw_entries:
            if entry.is_deleted():
                continue
            key = (entry.user, entry.get_filename().upper())
            files[key].append(entry)
        for key in files:
            files[key].sort(key=lambda e: e.extent_number)
        return files

    def _initialize_parameters(self) -> None:
        """
        Initializes filesystem parameters and prerequisite data.

        Raises:
            ValueError: If the DPB is not set.
        """
        if not self.dpb:
            raise ValueError("DPB not set for initialization.")
        self.dpb.validate(self.disk.physical_format)

    def _confirmed_northstar_layout(self) -> bool:
        """Require a size, geometry and DPB independently confirmed by system tracks."""
        if not is_northstar(self.disk.physical_format) or (
            self.disk.driver.driver_type != "IMG"
            and not is_northstar_drive(self.disk.driver)
        ):
            return False
        image = self.disk.driver.image_data
        layout = northstar_cpm_layout(image)
        if not layout or layout[1] != len(image):
            return False
        _, size, bsh = layout
        geometry = northstar_geometry(size)
        return (
            geometry == self.disk.physical_format
            and self.dpb is not None
            and self.dpb
            == self.create_config_from_params(
                northstar_cpm_parameters(size, bsh), geometry
            )
        )

    @property
    def write_block_reason(self) -> Optional[str]:
        """Keep recovered directories and uncertain North Star layouts read-only."""
        if self.dpb and self.dpb._bios_reserved_blocks:
            self.get_validity_score()
            if self._unnamed_extent:
                return "CP/M directory contains an unnamed allocation. File edits are disabled."
        if is_northstar(self.disk.physical_format):
            try:
                self._mutation_snapshot()
            except (OSError, ValueError) as exc:
                return str(exc)
        return None

    @property
    def read_only(self) -> bool:
        return self.write_block_reason is not None

    def _mutation_snapshot(self) -> tuple[list[CPMDirectoryEntry], set[int]]:
        """Recheck the layout and allocation map immediately before an edit."""
        northstar = is_northstar(self.disk.physical_format)
        if northstar:
            if not self._confirmed_northstar_layout():
                # Erased-track data disks depend on live extents for detection.
                # Removing one can change how the next open interprets the others.
                raise PermissionError(
                    "North Star CP/M writes require a matching disk format marker or BIOS."
                )
            if self.get_validity_score() < self.validity_threshold:
                raise PermissionError("Invalid North Star CP/M directory.")

        entries = self._read_directory_entries(require_complete=True)
        if northstar and any(not entry.blks for entry in entries):
            # Only the all-zero placeholder lacks a full allocation vector.
            # A mix of zero and E5 slots can stop matching after the last delete.
            raise PermissionError(
                "North Star CP/M directory contains zero-filled slots."
            )
        return entries, self._validate_mutation_allocation(entries)

    def has_consistent_file_allocations(self, *, bios_confirmed: bool = False) -> bool:
        """Require live data unless a known system layout survives the last delete."""
        try:
            entries = self._read_directory_entries(require_complete=True)
            used = self._validate_mutation_allocation(entries)
        except (OSError, ValueError):
            return False
        if bios_confirmed:
            # An intact BIOS can identify an empty directory without any
            # live extents. Reject malformed all-zero placeholder slots.
            return all(entry.blks for entry in entries)
        return (
            len(used) > self.dpb.directory_blocks or self._confirmed_northstar_layout()
        )

    def _validate_mutation_allocation(
        self, entries: list[CPMDirectoryEntry]
    ) -> set[int]:
        """Require exclusive, in-range ownership before reclaiming any blocks.

        Callers supply a fresh complete directory. Read-only recovery remains
        lenient, but no mutation may turn ambiguous ownership into data loss.
        """
        if len(self.inferred_layouts) > 1:
            raise OSError("Ambiguous CP/M layout. Select a disk layout before editing.")
        try:
            self.dpb.validate(self.disk.physical_format)
        except ValueError as exc:
            raise OSError(f"Invalid CP/M allocation parameters: {exc}") from exc
        reserved = set(range(self.dpb.directory_blocks))
        owned: set[int] = set()
        for entry in entries:
            if entry.is_deleted():
                continue
            if not 0 <= entry.user <= 15:
                raise OSError("Cannot modify unsupported CP/M allocation metadata.")
            if not entry.get_filename():
                raise OSError("Cannot modify an unnamed CP/M allocation.")
            # Do not compact sparse vectors or discard unaccounted pointers
            # when a malformed file is replaced. Recheck after every reread.
            if not self._extent_pointers_match(entry):
                raise OSError("CP/M extent length disagrees with allocation pointers.")
            for block in entry.blks:
                if block == 0:
                    continue
                if (
                    block in reserved
                    or block in owned
                    or not 1 <= block <= self.dpb.dsm
                ):
                    raise OSError(
                        f"Conflicting or invalid CP/M allocation at block {block}."
                    )
                owned.add(block)
        for group in self._group_extents(entries).values():
            if not self._complete_extent_sequence(group):
                raise OSError("Inconsistent CP/M extent allocation sequence.")
        return reserved | owned

    def _extent_pointers_match(self, entry: CPMDirectoryEntry) -> bool:
        count = self._required_blocks(entry)
        return (
            entry.rc <= CPM_RECORDS_PER_EXTENT
            and count <= len(entry.blks)
            and all(entry.blks[:count])
            and not any(entry.blks[count:])
        )

    def _complete_extent_sequence(self, group: list[CPMDirectoryEntry]) -> bool:
        # A packed entry spans EXM+1 logical extents. A missing or duplicate
        # physical extent makes concatenating the remaining records unsafe.
        for index, entry in enumerate(group):
            if entry.extent_number // (self.dpb.exm + 1) != index or (
                index < len(group) - 1
                and self._extent_record_count(entry)
                != (self.dpb.exm + 1) * CPM_RECORDS_PER_EXTENT
            ):
                return False
        return True

    def _load_allocation_map(
        self, entries: Optional[list[CPMDirectoryEntry]] = None
    ) -> None:
        """
        Builds a set of all used block numbers by scanning the directory.
        """
        if self.get_validity_score() < self.validity_threshold or not self.dpb:
            return

        self.logger.debug(
            "Building CP/M allocation map by scanning directory entries..."
        )
        if entries is None:
            entries = self._read_directory_entries()
        used_blocks = set(range(self.dpb.directory_blocks))

        self.logger.debug(
            f"Directory uses {self.dpb.directory_blocks} blocks: "
            f"{sorted([b for b in used_blocks if b < self.dpb.directory_blocks])}"
        )

        for entry in entries:
            if entry.is_deleted():
                continue
            for block_num in entry.blks:
                if 0 < block_num <= self.dpb.dsm:
                    used_blocks.add(block_num)

        self._cached_allocation_map = used_blocks
        self.logger.debug(f"Built allocation map with {len(used_blocks)} used blocks.")

    def _map_dir_entry_index_to_location(self, index: int) -> tuple[int, int, int]:
        """
        Maps a flat directory entry index to its on-disk location.

        Args:
            index: The directory entry index.

        Returns:
            A tuple of (cpm_track, logical_sector_on_track, offset_in_sector).

        Raises:
            ValueError: If the DPB is not set.
            IOError: If the SPT for a track is zero.
        """
        if not self.dpb:
            raise ValueError("DPB not set.")

        logical_dir_sector_idx = index // CPM_DIRECTORY_ENTRIES_PER_SECTOR
        offset_in_sector = (index % CPM_DIRECTORY_ENTRIES_PER_SECTOR) * 32
        current_cpm_track = self.dpb.off
        logical_sectors_left = logical_dir_sector_idx

        while True:
            spt = self._get_logical_spt(current_cpm_track)
            if spt == 0:
                raise OSError(
                    f"Cannot map directory entry: SPT for CP/M track {current_cpm_track} is zero."
                )
            if logical_sectors_left < spt:
                return current_cpm_track, logical_sectors_left, offset_in_sector
            logical_sectors_left -= spt
            current_cpm_track += 1

    def _map_logical_to_sector_location(
        self, cpm_track: int, logical_sector_on_track: int
    ) -> tuple[int, int, int, int]:
        """
        Maps a CP/M logical 128-byte sector to its location on disk.

        Args:
            cpm_track: The CP/M track number.
            logical_sector_on_track: The CP/M logical sector number on the track.

        Returns:
            A tuple of (phys_cyl, phys_head, logical_sector_index, offset_in_sector)
            where logical_sector_index is the 0-based sequential sector on the track.

        Raises:
            ValueError: If the logical sector exceeds available physical sectors.
        """
        phys_cyl, phys_head = self._cpm_track_to_chs_coords(cpm_track)
        tf = self.disk.physical_format.get_track_format(phys_cyl, phys_head)

        phys_bps = tf.bytes_per_sector
        log_per_phys = phys_bps // CPM_SECTOR_SIZE

        logical_sector_index = logical_sector_on_track // log_per_phys
        offset_in_sector = (logical_sector_on_track % log_per_phys) * CPM_SECTOR_SIZE

        if logical_sector_index >= tf.sectors_per_track:
            raise ValueError(
                f"Logical sector index {logical_sector_index} exceeds "
                f"sectors per track {tf.sectors_per_track}."
            )

        # Apply the CP/M soft sector skew (a per-track permutation). The driver
        # exposes sectors in physical order; a DPB skew > 1 de-interleaves the
        # logical CP/M order onto that physical order (e.g. Heath/Zenith H17).
        skew = self.dpb.skew if self.dpb else 1
        if skew and skew > 1:
            table = self._skew_table(tf.sectors_per_track, skew)
            logical_sector_index = table[logical_sector_index]

        return phys_cyl, phys_head, logical_sector_index, offset_in_sector

    @staticmethod
    def _build_skew_table(num_sectors: int, skew: int) -> list[int]:
        """
        Builds a CP/M soft-skew translation table for one track.

        Maps each CP/M logical sector position to a physical sector index using
        the classic CP/M sector-translation algorithm: start at sector 0 and
        step by ``skew``, wrapping and skipping already-assigned slots.

        Args:
            num_sectors: Number of physical sectors per track.
            skew: The interleave step (1 yields the identity ordering).

        Returns:
            A list of length ``num_sectors`` mapping logical -> physical index.
        """
        order: list[int] = []
        seen: set[int] = set()
        pos = 0
        for _ in range(num_sectors):
            while pos in seen:
                pos = (pos + 1) % num_sectors
            seen.add(pos)
            order.append(pos)
            pos = (pos + skew) % num_sectors
        return order

    def _skew_table(self, num_sectors: int, skew: int) -> list[int]:
        """
        Returns a cached CP/M soft-skew table for the given track geometry.

        Args:
            num_sectors: Number of physical sectors per track.
            skew: The interleave step.

        Returns:
            The logical -> physical sector translation table.
        """
        key = (num_sectors, skew)
        table = self._skew_table_cache.get(key)
        if table is None:
            table = self._build_skew_table(num_sectors, skew)
            self._skew_table_cache[key] = table
        return table

    @staticmethod
    def _split_user_prefix(path: str) -> tuple[Optional[int], str]:
        """
        Splits an optional 'Un:' user prefix from a CP/M path.

        Shared by _parse_cpm_path, _validate_write_filename and read_file so
        the three sites cannot drift in how they recognize the prefix. The
        path is uppercased and any leading '/' stripped.

        Args:
            path: The CP/M path (e.g. "/U1:NAME.EXT" or "NAME.EXT").

        Returns:
            A tuple of (user_number, filename_part). user_number is None when
            the path carries no user prefix; callers choose their own default
            (0 for parse/write, "search all users" for read_file). The number
            is not range-checked here -- lookups stay lenient, write
            validation bounds it.
        """
        path_to_parse = path.upper().lstrip("/")
        if path_to_parse.startswith("U") and ":" in path_to_parse:
            prefix, _, rest = path_to_parse.partition(":")
            if prefix[1:].isdigit():
                return int(prefix[1:]), rest
        return None, path_to_parse

    @staticmethod
    def _catalog_filename(
        filename: str, user: Optional[int], entries: Iterable[CPMDirectoryEntry]
    ) -> str:
        """Match the entire rendered name, including dots inside a legacy stem."""
        # NOEXT. is a conventional alias for NOEXT only if the directory
        # has no literal NOEXT. entry in the requested user area.
        if (
            filename.endswith(".")
            and filename.count(".") == 1
            and not any(
                not entry.is_deleted()
                and (user is None or entry.user == user)
                and entry.get_filename().upper() == filename
                for entry in entries
            )
        ):
            filename = filename[:-1]
        if not filename:
            raise ValueError("Empty CP/M filename")
        return filename

    def _parse_cpm_path(
        self, path: str, entries: Iterable[CPMDirectoryEntry] = ()
    ) -> tuple[int, str]:
        """Resolve an operation path without truncating it to a different file."""
        if not path.isascii():
            raise ValueError(f"CP/M filename must be ASCII: {path!r}")
        user, filename = self._split_user_prefix(path)
        if user is None:
            user = 0
        return user, self._catalog_filename(filename, user, entries)

    @staticmethod
    def _validate_write_filename(path: str) -> None:
        """
        Strictly validates a filename for write_file (no silent truncation).

        Parses an optional 'Un:' user prefix via _split_user_prefix (the same
        helper _parse_cpm_path uses), then rejects names that would otherwise
        be silently truncated or stored with characters the CP/M CCP cannot
        reference. The user number is bounded to the real CP/M range 0-15:
        e.g. 'U229:' would stamp 0xE5 -- the deleted-entry marker -- into the
        user byte, creating an entry that is reclaimed as free space.

        Args:
            path: The CP/M path to validate (e.g. "/U1:NAME.EXT").

        Raises:
            ValueError: If the user number exceeds 15, the base exceeds
                8 characters, the extension exceeds 3 characters or contains
                a dot, or the name contains CP/M-illegal characters.
        """
        user, filename_part = CPMFilesystem._split_user_prefix(path)
        if any(ord(char) < 32 or ord(char) == 127 for char in filename_part):
            raise ValueError("CP/M filenames cannot contain control characters.")
        if "/" in filename_part or "\\" in filename_part:
            raise ValueError("CP/M filenames cannot contain path separators.")
        if user is not None and user > 15:
            raise ValueError(f"CP/M user numbers are 0-15, got U{user}: in '{path}'")

        base, _, ext = filename_part.partition(".")
        if not base.strip():
            raise ValueError(f"Empty base filename derived from path '{path}'")
        if len(base) > 8 or len(ext) > 3 or "." in ext:
            raise ValueError(
                f"CP/M filenames must be 8.3 format (base <= 8 chars, "
                f"extension <= 3 chars): '{filename_part}'"
            )
        illegal = CPM_ILLEGAL_NAME_CHARS.intersection(base + ext)
        if illegal:
            raise ValueError(
                f"CP/M filename contains illegal character(s) "
                f"{''.join(sorted(illegal))!r}: '{filename_part}'"
            )

    def _parse_directory_entry(self, entry_bytes: bytes) -> Optional[CPMDirectoryEntry]:
        """
        Parses a 32-byte chunk into a CPMDirectoryEntry object.

        Args:
            entry_bytes: The 32-byte directory entry data.

        Returns:
            A CPMDirectoryEntry object, or None if parsing fails.

        Raises:
            ValueError: If the DPB is not available.
        """
        if len(entry_bytes) < 32:
            return None
        if not self.dpb:
            raise ValueError("DPB not available for parsing directory entry.")

        if not any(entry_bytes):
            # An all-zero slot is an unused directory entry (0x00-formatted
            # disks). Represent it as a deleted entry so it keeps its position
            # in the directory (the write path maps entry index -> on-disk slot)
            # and is reused as free space, while staying hidden from listings -
            # rather than dropping it, which would misalign every later index.
            return CPMDirectoryEntry(
                CPM_DELETED_ENTRY_MARKER, "", "", 0, 0, 0, 0, [], {}
            )

        user = entry_bytes[0]
        name_bytes = bytes(b & 0x7F for b in entry_bytes[1:9])
        ext_bytes = bytes(b & 0x7F for b in entry_bytes[9:12])
        raw_attrs = {"t1": entry_bytes[9], "t2": entry_bytes[10], "t3": entry_bytes[11]}
        for i in range(1, 9):
            if entry_bytes[i] & 0x80:
                raw_attrs[f"f{i}"] = entry_bytes[i]
        name = name_bytes.decode("ascii", errors="replace").strip()
        ext = ext_bytes.decode("ascii", errors="replace").strip()
        ex, s1, xh_s2, rc = (
            entry_bytes[12],
            entry_bytes[13],
            entry_bytes[14],
            entry_bytes[15],
        )

        block_pointers = []
        if self.dpb.dsm > 255:
            for j in range(8):
                ptr_bytes = entry_bytes[16 + j * 2 : 16 + j * 2 + 2]
                if len(ptr_bytes) == 2:
                    block_pointers.append(struct.unpack("<H", ptr_bytes)[0])
        else:
            block_pointers.extend(entry_bytes[16:32])

        return CPMDirectoryEntry(
            user, name, ext, ex, s1, xh_s2, rc, block_pointers, raw_attrs
        )

    def _read_block(self, block_num: int) -> bytes:
        """
        Reads one full data allocation block from the disk.

        Args:
            block_num: The block number to read.

        Returns:
            The block data as bytes.

        Raises:
            ValueError: If the DPB is not set.
        """
        if block_num == 0:
            return b""
        if not self.dpb:
            raise ValueError("DPB not set.")

        logical_sectors_per_block = self.dpb.block_size // CPM_SECTOR_SIZE
        data = bytearray()
        current_cpm_track, logical_sector_on_track = self._block_to_track_sector(
            block_num
        )

        for _ in range(logical_sectors_per_block):
            try:
                data.extend(
                    self._read_logical_sector(
                        current_cpm_track, logical_sector_on_track
                    )
                )
            except ValueError:
                self.logger.warning(
                    f"Read for block {block_num} went past valid disk sectors. "
                    "Padding with nulls."
                )
                data.extend(bytes(CPM_SECTOR_SIZE))

            logical_sector_on_track += 1
            spt = self._get_logical_spt(current_cpm_track)
            if spt > 0 and logical_sector_on_track >= spt:
                logical_sector_on_track = 0
                current_cpm_track += 1
        return bytes(data)

    def _read_directory_entries(
        self, *, require_complete: bool = False
    ) -> list[CPMDirectoryEntry]:
        """
        Reads all CP/M directory entries from the disk.

        Read-only recovery may return a prefix after an error. Mutators must
        request a complete scan so missing slots cannot become free storage.

        Returns:
            A list of CPMDirectoryEntry objects.

        Raises:
            ValueError: If the DPB, disk, or physical format is not available.
            OSError: If require_complete is true and any entry cannot be read.
        """
        if not self.dpb or not self.disk or not self.disk.physical_format:
            raise ValueError("DPB, disk, or physical format not available.")

        entries = []
        dir_logical_sectors = (
            (self.dpb.drm + 1) * 32 + CPM_SECTOR_SIZE - 1
        ) // CPM_SECTOR_SIZE
        current_cpm_track = self.dpb.off
        logical_sector_idx = 0

        for _ in range(dir_logical_sectors):
            if len(entries) > self.dpb.drm:
                break
            try:
                sector_data = self._read_logical_sector(
                    current_cpm_track, logical_sector_idx
                )
                if require_complete and len(sector_data) != CPM_SECTOR_SIZE:
                    raise OSError("Incomplete directory sector.")
                for i in range(CPM_DIRECTORY_ENTRIES_PER_SECTOR):
                    if len(entries) > self.dpb.drm:
                        break
                    offset = i * 32
                    entry_data = sector_data[offset : offset + 32]
                    if len(entry_data) != 32:
                        continue
                    entry = self._parse_directory_entry(entry_data)
                    if entry:
                        entries.append(entry)
                    elif require_complete:
                        raise OSError("Unreadable directory entry.")
            except Exception as e:
                self.logger.error(
                    f"Failed to read directory sector at CP/M track {current_cpm_track}, "
                    f"logical sector {logical_sector_idx}: {e}"
                )
                if require_complete:
                    raise OSError("Could not read the complete CP/M directory.") from e
                break

            logical_spt = self._get_logical_spt(current_cpm_track)
            if logical_spt > 0:
                logical_sector_idx += 1
                if logical_sector_idx >= logical_spt:
                    logical_sector_idx = 0
                    current_cpm_track += 1
            else:
                break
        if require_complete and len(entries) != self.dpb.drm + 1:
            raise OSError("Could not read the complete CP/M directory.")
        return entries

    def _read_logical_sector(
        self,
        cpm_track: int,
        logical_sector_on_track: int,
        *,
        probe_cache: Optional[dict[tuple[int, int, int], bytes]] = None,
    ) -> bytes:
        """
        Reads a single 128-byte logical sector from the disk.

        Args:
            cpm_track: The CP/M track number.
            logical_sector_on_track: The logical sector number on the track.
            probe_cache: Optional physical-sector cache scoped to one layout scan.

        Returns:
            The 128-byte sector data.

        Raises:
            ValueError: If disk or physical format is not available, or if the
                    logical sector exceeds the SPT for the track.
        """
        if not self.disk or not self.disk.physical_format:
            raise ValueError("Disk or physical format not available.")
        if logical_sector_on_track >= self._get_logical_spt(cpm_track):
            raise ValueError(
                f"Logical sector {logical_sector_on_track} exceeds SPT for CP/M track {cpm_track}."
            )

        phys_cyl, phys_head, logical_sector_index, offset_in_sector = (
            self._map_logical_to_sector_location(cpm_track, logical_sector_on_track)
        )
        location = (phys_cyl, phys_head, logical_sector_index)
        if probe_cache is None:
            phys_sector_data = self.disk.read_sector(*location)
        else:
            if location not in probe_cache:
                probe_cache[location] = self.disk.read_sector(*location)
            phys_sector_data = probe_cache[location]

        return phys_sector_data[offset_in_sector : offset_in_sector + CPM_SECTOR_SIZE]

    def _try_derive_dpb(self) -> bool:
        """
        Tries to derive a DPB for common 8-inch disk formats.

        Returns:
            True if a DPB was successfully derived, False otherwise.
        """
        pf = self.disk.physical_format
        if pf.cylinders != 77 or pf.heads != 1 or pf.rpm != 360:
            return False
        if len(pf.track_formats) == 1:
            tf = pf.track_formats[0]
            if (
                tf.encoding == "FM"
                and tf.rate in (250, 300, 500)
                and tf.sectors_per_track == 26
                and tf.bytes_per_sector == 128
            ):
                self.dpb = CPMDiskParameterBlock(
                    spt=26,
                    bsh=3,
                    blm=7,
                    exm=0,
                    dsm=242,
                    drm=63,
                    al0=0xC0,
                    al1=0x00,
                    cks=0,
                    off=2,
                )
                return True
        elif len(pf.track_formats) == 2:
            tf0, tf1 = pf.track_formats[0], pf.track_formats[1]
            if (
                tf0.track_start == 0
                and tf0.track_end == 0
                and tf0.encoding == "FM"
                and tf0.sectors_per_track == 26
                and tf0.bytes_per_sector == 128
                and tf1.track_start == 1
                and tf1.track_end == 76
                and tf1.encoding == "MFM"
                and tf1.sectors_per_track == 26
                and tf1.bytes_per_sector == 256
            ):
                self.dpb = CPMDiskParameterBlock(
                    spt=52,
                    bsh=4,
                    blm=15,
                    exm=1,
                    dsm=242,
                    drm=63,
                    al0=0xC0,
                    al1=0x00,
                    cks=0,
                    off=2,
                )
                return True
        return False

    def _write_block(self, block_num: int, data: bytes) -> None:
        """
        Writes data to a single data allocation block.

        Args:
            block_num: The block number to write to.
            data: The data to write.

        Raises:
            ValueError: If the DPB is not available or the block number is invalid.
        """
        if not self.dpb:
            raise ValueError("DPB not available for write_block.")
        if block_num <= 0 or block_num > self.dpb.dsm:
            raise ValueError(f"Invalid block number {block_num} for writing.")

        expected_size = self.dpb.block_size
        if len(data) > expected_size:
            data = data[:expected_size]
        elif len(data) < expected_size:
            data = data.ljust(expected_size, b"\x00")

        logical_sectors_per_block = expected_size // CPM_SECTOR_SIZE
        start_cpm_track, start_logical_sector_on_track = self._block_to_track_sector(
            block_num
        )
        current_cpm_track = start_cpm_track
        current_logical_sector = start_logical_sector_on_track

        for i in range(logical_sectors_per_block):
            sector_data = data[i * CPM_SECTOR_SIZE : (i + 1) * CPM_SECTOR_SIZE]
            self._write_logical_sector(
                current_cpm_track, current_logical_sector, sector_data
            )
            current_logical_sector += 1
            spt = self._get_logical_spt(current_cpm_track)
            if spt > 0 and current_logical_sector >= spt:
                current_logical_sector = 0
                current_cpm_track += 1

    def _write_logical_sector(
        self, cpm_track: int, logical_sector_on_track: int, data: bytes
    ) -> None:
        """
        Writes a single 128-byte logical sector to the disk.

        Args:
            cpm_track: The CP/M track number.
            logical_sector_on_track: The logical sector number on the track.
            data: The 128-byte data to write.

        Raises:
            ValueError: If the DPB, disk, or physical format is not available,
                    or if the data size is incorrect, or if the logical sector
                    exceeds the SPT for the track.
            IOError: If reading the physical sector returns 0 bytes.
        """
        if not self.dpb or not self.disk or not self.disk.physical_format:
            raise ValueError("DPB, disk, or physical format not available.")
        if len(data) != CPM_SECTOR_SIZE:
            raise ValueError(
                f"Data size {len(data)} != CPM_SECTOR_SIZE {CPM_SECTOR_SIZE}."
            )
        if logical_sector_on_track >= self._get_logical_spt(cpm_track):
            raise ValueError(
                f"Logical sector {logical_sector_on_track} exceeds SPT for CP/M track {cpm_track}."
            )

        phys_cyl, phys_head, logical_sector_index, offset_in_sector = (
            self._map_logical_to_sector_location(cpm_track, logical_sector_on_track)
        )
        phys_sector_data = self.disk.read_sector(
            phys_cyl, phys_head, logical_sector_index
        )
        if len(phys_sector_data) == 0:
            raise OSError(
                f"Read 0 bytes from physical sector C:{phys_cyl} H:{phys_head} "
                f"LS:{logical_sector_index}"
            )

        phys_sector_data = bytearray(phys_sector_data)
        phys_sector_data[offset_in_sector : offset_in_sector + CPM_SECTOR_SIZE] = data
        self.disk.write_sector(
            phys_cyl, phys_head, logical_sector_index, bytes(phys_sector_data)
        )
