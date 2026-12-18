import copy
from pathlib import Path
from typing import Any, ClassVar, Optional

from ..physical_format import PhysicalFormat, TrackFormat
from ..sectors import SectorMetadata
from ..utils.atomic_io import atomic_write
from ..utils.logging_config import get_logger
from .base_driver import DiskIODriver

MITS_TRACKS = 77
MITS_SECTORS_PER_TRACK = 32
MITS_PHYSICAL_SECTOR_SIZE = 137
MITS_LOGICAL_SECTOR_SIZE = 128
MITS_ENCODING = "FM"
MITS_RATE = 250
MITS_RPM = 360

# Altair 5.25" minifloppy: same 137-byte hard-sector framing, smaller geometry.
MITS_MINI_TRACKS = 35
MITS_MINI_SECTORS_PER_TRACK = 16
MITS_MINI_SYSTEM_TRACK_COUNT = 2
MITS_MINI_EXTENDED_SYSTEM_TRACKS = 4
MITS_MINI_NATIVE_SYSTEM_TRACKS = 12

MITS_SYSTEM_TRACK_COUNT = 6
MITS_SYSTEM_TRACK_DATA_START = 3
MITS_SYSTEM_TRACK_DATA_END = 131
MITS_SYSTEM_TRACK_STOP_BYTE_POS = 131
MITS_SYSTEM_TRACK_CHECKSUM_START = 131
MITS_SYSTEM_TRACK_CHECKSUM_END = 137
MITS_SYSTEM_TRACK_CHECKSUM_COUNT = 6

MITS_DATA_TRACK_DATA_START = 7
MITS_DATA_TRACK_DATA_END = 135
MITS_DATA_TRACK_CHECKSUM_START = 135
MITS_DATA_TRACK_CHECKSUM_END = 137
MITS_DATA_TRACK_CHECKSUM_COUNT = 2

MITS_STOP_BYTE = 0xFF
MITS_END_MARKER = 0x00
MITS_TRACK_FLAG_MASK = 0x80
MITS_CHECKSUM_SEED = 0x01

MITS_VALIDATION_TRACKS = [0, 1, 5, 6, 20, 40]
MITS_VALIDATION_SECTORS = [0, 10, 20]
MITS_VALIDATION_MIN_COUNT = 8
# Mini disks are small and often sparse, so the multi-track sample mostly hits
# blank tracks; validate the system (boot) track instead - a properly formatted
# Altair signature a non-MITS file of the same size will not have.
MITS_MINI_VALIDATION_MIN_COUNT = 8

MITS_GAP3_BYTES = 26


logger = get_logger("MITSDSKDriver")


def _native_data_checksum(frame: bytes) -> int:
    return (sum(frame[2:4]) + sum(frame[5:135])) & 0xFF


def valid_native_data_frame(frame: bytes, track: int, logical_sector: int) -> bool:
    """Altair BASIC 4.1 Appendix H, data and directory frames (also Altair DOS).

    Byte 2 is a file number, not a flag. Byte 136 is unused. Exclude the
    track and sector IDs, checksum byte itself and stop byte from the sum.
    """
    return (
        len(frame) == MITS_PHYSICAL_SECTOR_SIZE
        and frame[0] == track | MITS_TRACK_FLAG_MASK
        and frame[1] == logical_sector
        and frame[135] == MITS_STOP_BYTE
        and frame[4] == _native_data_checksum(frame)
    )


def _native_boot_checksum(frame: bytes) -> bool:
    # The load address at bytes 1:3 is outside the checksum.
    return (
        len(frame) == MITS_PHYSICAL_SECTOR_SIZE
        and frame[131] == MITS_STOP_BYTE
        and frame[132] == sum(frame[3:131]) & 0xFF
    )


def _valid_cpm_boot_frame(frame: bytes, track: int) -> bool:
    # CP/M adjusts the payload sum by 1 - header[2]. On Lifeboat images
    # header[2] is normally 1, so both boot checksum formulas agree.
    return (
        len(frame) == MITS_PHYSICAL_SECTOR_SIZE
        and frame[0] == track | MITS_TRACK_FLAG_MASK
        and frame[MITS_SYSTEM_TRACK_STOP_BYTE_POS] == MITS_STOP_BYTE
        and frame[132] == (sum(frame[3:131]) + MITS_CHECKSUM_SEED - frame[2]) & 0xFF
    )


def _has_native_file_link(data: bytes, spt: int) -> bool:
    """Corroborate data-only framing when the leading tracks are lost.

    CP/M also has checksummed data frames. Require a native directory
    entry pointing to an independently verified frame with the same owner.
    Full catalog and chain validation remain the filesystem's responsibility.
    """
    directory = 34 if spt == MITS_MINI_SECTORS_PER_TRACK else 70

    def frame_at(track: int, logical: int) -> bytes:
        slot = (logical * 17) % spt
        start = (track * spt + slot) * MITS_PHYSICAL_SECTOR_SIZE
        return data[start : start + MITS_PHYSICAL_SECTOR_SIZE]

    for logical in range(spt):
        frame = frame_at(directory, logical)
        if not valid_native_data_frame(frame, directory, logical) or frame[2]:
            return False
        for slot in range(8):
            pos = 7 + slot * 16
            if frame[pos] == 0xFF:
                return False
            if not frame[pos] or frame[pos + 10] not in (2, 4):
                continue
            track, sector = frame[pos + 8 : pos + 10]
            if track == directory or sector >= spt or sector % 8:
                continue
            target = frame_at(track, sector)
            if valid_native_data_frame(target, track, sector) and target[2] == (
                logical * 8 + slot + 1
            ):
                return True
    return False


def _native_system_tracks(data: bytes, spt: int) -> Optional[int]:
    """Identify native framing separately from the writable CP/M variants."""
    mini = spt == MITS_MINI_SECTORS_PER_TRACK
    reserved = MITS_MINI_NATIVE_SYSTEM_TRACKS if mini else MITS_SYSTEM_TRACK_COUNT
    boot_candidate = data_candidate = first_data = False
    # Missing leading tracks need not hide an intact directory and files.
    # Later boot frames must be corroborated outside the boot area.
    for track in range(reserved):
        boot = addressed_boot = records = cpm_boot = 0
        for slot in range(spt):
            start = (track * spt + slot) * MITS_PHYSICAL_SECTOR_SIZE
            frame = data[start : start + MITS_PHYSICAL_SECTOR_SIZE]
            cpm_boot += _valid_cpm_boot_frame(frame, track)
            # CP/M boot frames with byte 2 == 1 also pass the native checksum.
            if (
                _native_boot_checksum(frame)
                and frame[2] != 1
                and frame[0] & MITS_TRACK_FLAG_MASK
            ):
                boot += 1
                addressed_boot += frame[0] == track | MITS_TRACK_FLAG_MASK
            # The multiplier also works for the unskewed mini (17 mod 16 == 1).
            if track < 2:
                records += valid_native_data_frame(frame, track, (slot * 17) % spt)

        # CP/M also has correctly addressed data frames on track 12. Check
        # both system tracks before trusting leftover data on its first one.
        if cpm_boot >= MITS_VALIDATION_MIN_COUNT:
            return None
        if track == 0:
            if addressed_boot >= MITS_VALIDATION_MIN_COUNT:
                return reserved
            first_data = records >= MITS_VALIDATION_MIN_COUNT
        elif track == 1 and first_data:
            return 0 if mini else reserved
        boot_candidate |= boot >= MITS_VALIDATION_MIN_COUNT
        data_candidate |= records >= (1 if track == 0 else MITS_VALIDATION_MIN_COUNT)

    # Some distributed boot images retain track IDs from a different
    # location. Require corroborating checksums and sector IDs outside
    # the system area before accepting these or a sparse data-only disk.
    start = MITS_MINI_NATIVE_SYSTEM_TRACKS * spt * MITS_PHYSICAL_SECTOR_SIZE
    matches = 0
    for slot in range(spt):
        frame = data[start : start + MITS_PHYSICAL_SECTOR_SIZE]
        if valid_native_data_frame(
            frame, MITS_MINI_NATIVE_SYSTEM_TRACKS, (slot * 17) % spt
        ):
            matches += 1
        start += MITS_PHYSICAL_SECTOR_SIZE
    if matches >= MITS_VALIDATION_MIN_COUNT and (
        boot_candidate or data_candidate or _has_native_file_link(data, spt)
    ):
        return 0 if mini and not boot_candidate else reserved
    return None


class MITSDSKDriver(DiskIODriver):
    """
    Disk I/O driver for MITS Altair .DSK format.

    This driver handles the physical sector layout of MITS Altair disks,
    extracting 128-byte data from 137-byte physical sectors. The selected
    physical format translates logical sectors to their on-disk positions.
    """

    driver_type: ClassVar[str] = "MITS_DSK"
    driver_file_extensions: ClassVar[list[str]] = [".dsk"]
    driver_category: ClassVar[str] = "raw"
    driver_description: ClassVar[str] = "MITS Altair DSK format driver"
    driver_priority: ClassVar[int] = 100

    def __init__(self, file_path: str, image_data: Optional[bytes] = None):
        """
        Initializes the MITSDSKDriver.

        Args:
            file_path: The path to the MITS .DSK file.
            image_data: Optional byte array to initialize with.

        Raises:
            ValueError: If file format is invalid.
            FileNotFoundError: If the specified file does not exist.
        """
        super().__init__()
        self.logger = get_logger(self.__class__.__name__)
        self.file_path: str = file_path
        self.physical_format: Optional[PhysicalFormat] = None
        self.dirty: bool = False
        self.native_framing = False
        self._native_file_writes = False
        self._native_padding = b""
        self.image_data: bytearray
        self.uses_physical_heads: bool = False

        # Intrinsic on-disk geometry (8" by default; the mini is derived from
        # the file size once the image is loaded). These drive sector addressing
        # and de-framing, independent of any logical geometry set later.
        self._tracks: int = MITS_TRACKS
        self._sectors_per_track: int = MITS_SECTORS_PER_TRACK
        self._system_tracks: int = MITS_SYSTEM_TRACK_COUNT

        self.sector_cache: dict[tuple[int, int, int], bytes] = {}
        self.modified_sectors: dict[tuple[int, int, int], bytes] = {}

        if image_data is not None:
            self.image_data = bytearray(image_data)
            self.dirty = True
            self._validate_format()
            self.logger.debug(
                f"Initialized MITS DSK driver with provided data of size {len(self.image_data)}"
            )
        else:
            if not self.file_path:
                self.logger.error(
                    "MITS DSK driver initialized without file_path and no image_data."
                )
                raise ValueError(
                    "File path must be provided for MITS DSK driver if image_data is not given."
                )

            if not Path(self.file_path).exists():
                self.logger.info(
                    f"File {self.file_path} does not exist. Initializing empty for new image creation."
                )
                expected_size = (
                    MITS_TRACKS * MITS_SECTORS_PER_TRACK * MITS_PHYSICAL_SECTOR_SIZE
                )
                self.image_data = bytearray(expected_size)
                self.dirty = True
                self.logger.debug(
                    f"Initialized empty MITS DSK driver for new image creation, size {len(self.image_data)}"
                )
            else:
                try:
                    with Path(self.file_path).open("rb") as f:
                        self.image_data = bytearray(f.read())

                    self._validate_format()
                    self.logger.info(
                        f"Loaded MITS DSK file {self.file_path}, size {len(self.image_data)}"
                    )
                except FileNotFoundError:
                    self.logger.error(f"MITS DSK file not found: {self.file_path}")
                    raise
                except ValueError as ve:
                    self.logger.error(
                        f"Invalid MITS DSK format in {self.file_path}: {ve}"
                    )
                    raise
                except Exception as e:
                    self.logger.error(
                        f"Failed to read MITS DSK file {self.file_path}: {e}"
                    )
                    if isinstance(e, OSError):
                        raise
                    raise OSError(
                        f"Failed to read MITS DSK file {self.file_path}"
                    ) from e

    @property
    def allows_geometry_override(self) -> bool:
        """
        MITS DSK requires external geometry specification.

        Returns:
            True as geometry override is required.
        """
        return True

    @property
    def has_embedded_geometry(self) -> bool:
        """
        MITS DSK has fixed structure but no self-describing geometry.

        Returns:
            False as geometry is not embedded.
        """
        return False

    @property
    def read_only(self) -> bool:
        """Native frames are locked until the mounted catalog proves ownership."""
        return self.native_framing and not self._native_file_writes

    def enable_filesystem_writes(self, filesystem) -> None:
        """A CP/M probe or a damaged native catalog must never unlock raw writes."""
        if self.native_framing:
            self._native_file_writes = (
                getattr(filesystem, "filesystem_type", None) == "ALTAIR"
                and filesystem.disk.driver is self
                and not filesystem.write_block_reason
            )

    def native_frame_error(self) -> Optional[str]:
        """Check even slack and free sectors before permitting allocation changes."""
        for track in range(self._tracks):
            for slot in range(self._sectors_per_track):
                frame = self.read_frame(track, slot)
                logical = (slot * 17) % self._sectors_per_track
                # Some boot images end mid-track and retain ordinary frames.
                if valid_native_data_frame(frame, track, logical):
                    continue
                if (
                    track < self._system_tracks
                    and frame[0] == track | MITS_TRACK_FLAG_MASK
                    and _native_boot_checksum(frame)
                ):
                    continue
                return f"Unverified Altair frame at track {track}, sector {logical}"
        return None

    def update_native_frames(
        self, filesystem, changes: dict[tuple[int, int], bytearray]
    ) -> None:
        """Stage linked native frames together, preserving unused bytes and IDs."""
        if (
            not self.native_framing
            or self.read_only
            or filesystem.disk.driver is not self
            or not getattr(self, "_staged_image_write", False)
            or not getattr(filesystem, "_staged_image_write", False)
            or self.modified_sectors
        ):
            raise PermissionError(
                "Native Altair writes require a staged file operation"
            )
        updated = self.image_data.copy()
        for (track, logical), frame in changes.items():
            if not self._system_tracks <= track < self._tracks or not (
                0 <= logical < self._sectors_per_track
            ):
                raise ValueError("Altair frame outside the file area")
            slot = (logical * 17) % self._sectors_per_track
            offset = (
                track * self._sectors_per_track + slot
            ) * MITS_PHYSICAL_SECTOR_SIZE
            original = self.read_frame(track, slot)
            if (
                not valid_native_data_frame(original, track, logical)
                or len(frame) != MITS_PHYSICAL_SECTOR_SIZE
                or frame[:2] != original[:2]
                or frame[135:] != original[135:]
            ):
                raise ValueError("Cannot change invalid Altair frame or its boundaries")
            frame[4] = _native_data_checksum(frame)
            updated[offset : offset + MITS_PHYSICAL_SECTOR_SIZE] = frame
        # A data-only Mini-Disk can have file payloads on the very tracks
        # that distinguish native, bootable and CP/M layouts on the next open.
        if (
            _native_system_tracks(updated, self._sectors_per_track)
            != self._system_tracks
        ):
            raise ValueError("Edited Altair disk would reopen with different framing")
        self.image_data = updated
        self.sector_cache.clear()
        self.dirty = True

    @property
    def supports_in_place_formatting(self) -> bool:
        return not self.native_framing

    @property
    def system_tracks(self) -> int:
        """Reserved boot area, including zero for data-only mini disks."""
        return self._system_tracks

    def _require_cpm_framing(self) -> None:
        if self.native_framing:
            raise PermissionError(
                "Native Altair images require complete file operations"
            )

    def validate_conversion_source(self) -> None:
        if self.native_framing:
            raise OSError(
                "Converting native Altair sectors would discard file links and byte "
                "counts. Save a copy in MITS DSK format to preserve the full frames."
            )

    @classmethod
    def creation_extensions(cls, geometry: PhysicalFormat) -> list[str]:
        sectors = {
            MITS_TRACKS: MITS_SECTORS_PER_TRACK,
            MITS_MINI_TRACKS: MITS_MINI_SECTORS_PER_TRACK,
        }.get(geometry.cylinders)
        if (
            geometry.heads == 1
            and sectors
            and all(
                tf.bytes_per_sector == MITS_LOGICAL_SECTOR_SIZE
                and tf.sectors_per_track == sectors
                and tf.encoding == MITS_ENCODING
                for tf in geometry.track_formats
            )
        ):
            return list(cls.driver_file_extensions)
        return []

    def image_bytes(self) -> bytes:
        """Return the complete serialized image after applying sector edits."""
        return bytes(self.image_data) + self._native_padding

    def flush(self) -> None:
        """
        Writes the in-memory image data back to the file.

        Raises:
            IOError: If the file cannot be written.
        """
        if not self.dirty:
            self.logger.debug("No changes to flush")
            return
        if self.read_only or (self.native_framing and self.modified_sectors):
            raise PermissionError("Native Altair sector writes are disabled")

        try:
            for sector_key, data in self.modified_sectors.items():
                cylinder, head, sector = sector_key

                offset = (
                    cylinder * self._sectors_per_track + sector
                ) * MITS_PHYSICAL_SECTOR_SIZE

                old_sector = self.image_data[
                    offset : offset + MITS_PHYSICAL_SECTOR_SIZE
                ]

                new_sector = self._reconstruct_physical_sector(
                    old_sector, data, cylinder, sector
                )

                self.image_data[offset : offset + MITS_PHYSICAL_SECTOR_SIZE] = (
                    new_sector
                )

            with self.image_update():
                atomic_write(self.file_path, self.image_bytes())

            self.logger.info(
                f"Flushed {len(self.modified_sectors)} sectors to {self.file_path}"
            )
            self.modified_sectors.clear()
            self.dirty = False

        except Exception as e:
            self.logger.error(
                f"Failed to flush MITS DSK image to {self.file_path}: {e}"
            )
            raise OSError(f"Flush failed: {e}") from e

    def get_format_requirements(self) -> dict:
        """
        Returns format requirements for MITS DSK driver.

        Returns:
            Dictionary describing what format information is needed.
        """
        return {
            "needs_format_for_open": False,
            "needs_format_for_io": True,
            "can_derive_format": True,
            "preferred_detection_method": "auto",
        }

    def initialize_new_image(
        self, physical_format: Optional[PhysicalFormat] = None, profile: Any = None
    ) -> None:
        """
        Creates a new blank MITS DSK image.

        The geometry is taken from the requested physical format so both the 8"
        (77x32) and 5.25" minifloppy (35x16) Altair layouts can be created; it
        defaults to 8" when no format is given.

        Args:
            physical_format: The requested geometry (selects 8" vs mini).
            profile: The selected CP/M profile, if supplied.
        """
        self._require_cpm_framing()
        spt_requested = (
            physical_format.track_formats[0].sectors_per_track
            if physical_format and physical_format.track_formats
            else MITS_SECTORS_PER_TRACK
        )
        if spt_requested == MITS_MINI_SECTORS_PER_TRACK:
            self._tracks = MITS_MINI_TRACKS
            self._sectors_per_track = MITS_MINI_SECTORS_PER_TRACK
            # Follow the selected Mini BIOS when making a data disk. An
            # unprofiled conversion retains the historical two-track default.
            dpb = getattr(profile, "filesystem_config", None)
            self._system_tracks = (
                MITS_MINI_EXTENDED_SYSTEM_TRACKS
                if getattr(dpb, "off", None) == MITS_MINI_EXTENDED_SYSTEM_TRACKS
                else MITS_MINI_SYSTEM_TRACK_COUNT
            )
        else:
            self._tracks = MITS_TRACKS
            self._sectors_per_track = MITS_SECTORS_PER_TRACK
            self._system_tracks = MITS_SYSTEM_TRACK_COUNT

        self.logger.info(
            f"Creating new blank MITS DSK image "
            f"({self._tracks}x{self._sectors_per_track})"
        )

        total_size = self._tracks * self._sectors_per_track * MITS_PHYSICAL_SECTOR_SIZE
        self.image_data = bytearray(total_size)

        for track in range(self._tracks):
            for sector in range(self._sectors_per_track):
                offset = (
                    track * self._sectors_per_track + sector
                ) * MITS_PHYSICAL_SECTOR_SIZE

                sector_data = bytearray(MITS_PHYSICAL_SECTOR_SIZE)

                if track < self._system_tracks:
                    sector_data[0] = track | MITS_TRACK_FLAG_MASK
                    # BIOS wSysTrk writes a 0100h load address. These
                    # bytes are neither the cylinder nor the slot.
                    sector_data[2] = 1
                    sector_data[
                        MITS_SYSTEM_TRACK_CHECKSUM_START:MITS_SYSTEM_TRACK_CHECKSUM_END
                    ] = self._calculate_sector_checksums(sector_data, track)
                else:
                    sector_data[0] = track | MITS_TRACK_FLAG_MASK
                    # BIOS wDatTrk uses the Altair address before the
                    # odd-sector half-track swap. Mini has no such swap.
                    sector_data[1] = (sector * 17) % self._sectors_per_track
                    sector_data[
                        MITS_DATA_TRACK_CHECKSUM_START:MITS_DATA_TRACK_CHECKSUM_END
                    ] = self._calculate_sector_checksums(sector_data, track)

                self.image_data[offset : offset + MITS_PHYSICAL_SECTOR_SIZE] = (
                    sector_data
                )

        self.dirty = True
        self._create_physical_format()
        self.logger.info("Created blank MITS DSK image")

    def prepare_for_format_application(
        self, _format_info: dict
    ) -> tuple[bool, Optional[str]]:
        """
        MITS DSK allows temporary format override for filesystem validation.

        Args:
            _format_info: Dictionary containing format parameters, unused.

        Returns:
            Tuple of (is_ready, error_message).
        """
        return True, None

    def describe_sector(self, cylinder: int, head: int, sector: int) -> SectorMetadata:
        """Check the same hard-sector frame that supplies the logical payload."""
        if not self.physical_format:
            raise ValueError("Physical format not set")
        if head != 0 or not (
            0 <= cylinder < self._tracks and 0 <= sector < self._sectors_per_track
        ):
            return SectorMetadata(
                flags=frozenset({"missing"}), detail="Outside the MITS geometry"
            )
        slot = self._physical_sector(cylinder, head, sector)
        sector_id = (
            slot + self.physical_format.get_track_format(cylinder, head).id_start
        )
        if (cylinder, head, slot) in self.modified_sectors:
            return SectorMetadata(sector_id, frozenset({"modified"}))

        offset = (cylinder * self._sectors_per_track + slot) * MITS_PHYSICAL_SECTOR_SIZE
        frame = self.image_data[offset : offset + MITS_PHYSICAL_SECTOR_SIZE]
        if len(frame) < MITS_PHYSICAL_SECTOR_SIZE:
            return SectorMetadata(
                sector_id,
                frozenset({"truncated" if frame else "missing"}),
                "Incomplete MITS frame",
            )
        if self.native_framing:
            if valid_native_data_frame(
                frame, cylinder, (slot * 17) % self._sectors_per_track
            ):
                # File links and counts are outside the decoded 128-byte payload.
                detail = f"Logical sector {frame[1]}"
                if frame[2]:
                    link = f"next {frame[5]}/{frame[6]}" if any(frame[5:7]) else "end"
                    detail += f" · file #{frame[2]} · count {frame[3]} · {link}"
                return SectorMetadata(sector_id, detail=detail)
            valid = (
                (cylinder < self._system_tracks or frame[135] != MITS_STOP_BYTE)
                and frame[0] == cylinder | MITS_TRACK_FLAG_MASK
                and _native_boot_checksum(frame)
            )
        else:
            valid = self._validate_sector_checksum(
                frame, cylinder, system_tracks=self._system_tracks
            )
        if not valid:
            return SectorMetadata(
                sector_id, frozenset({"damaged"}), "MITS framing or checksum mismatch"
            )
        return SectorMetadata(sector_id)

    def read_frame(self, cylinder: int, sector: int) -> bytes:
        """Read one full hard sector by physical slot, including native file links."""
        if not (0 <= cylinder < self._tracks and 0 <= sector < self._sectors_per_track):
            raise OSError("MITS frame outside disk geometry")
        start = (
            cylinder * self._sectors_per_track + sector
        ) * MITS_PHYSICAL_SECTOR_SIZE
        frame = bytes(self.image_data[start : start + MITS_PHYSICAL_SECTOR_SIZE])
        if len(frame) != MITS_PHYSICAL_SECTOR_SIZE:
            raise OSError("Incomplete MITS frame")
        pending = self.modified_sectors.get((cylinder, 0, sector))
        if pending is not None:
            return self._reconstruct_physical_sector(frame, pending, cylinder, sector)
        return frame

    def read_sector(self, cylinder: int, head: int, sector: int) -> bytes:
        """
        Reads a logical sector (128 bytes) using the selected track format.

        Args:
            cylinder: The cylinder (track) number.
            head: The head number (always 0 for MITS).
            sector: The logical sector index (0-based, 0-31 for MITS).

        Returns:
            The 128-byte sector data.

        Raises:
            ValueError: If the physical format has not been set.
            IOError: If the sector is out of bounds.
        """
        if not self.physical_format:
            raise ValueError("Physical format not set")

        if head != 0:
            raise OSError(f"MITS DSK only supports head 0, got head {head}")

        if not (0 <= sector < self._sectors_per_track):
            raise OSError(
                f"Invalid sector index: {sector} (must be 0-{self._sectors_per_track - 1})"
            )

        sector = self._physical_sector(cylinder, head, sector)
        sector_key = (cylinder, head, sector)

        if sector_key in self.modified_sectors:
            self.logger.debug(
                f"Reading modified sector C:{cylinder} H:{head} S:{sector}"
            )
            return self.modified_sectors[sector_key]

        if sector_key in self.sector_cache:
            return self.sector_cache[sector_key]

        frame = self.read_frame(cylinder, sector)
        data = self._extract_sector_data(frame, cylinder, sector)

        self.sector_cache[sector_key] = data
        self.logger.debug(
            f"Read sector C:{cylinder} H:{head} S:{sector} from physical position {sector}"
        )
        return data

    def set_physical_format(self, physical_format: PhysicalFormat) -> None:
        """
        Sets the physical format of the disk.

        While MITS DSK has a fixed on-disk format, the physical_format can be
        temporarily overridden for filesystem validation purposes.

        Args:
            physical_format: The format to set.

        Raises:
            TypeError: If the provided object is not a PhysicalFormat.
        """
        if not isinstance(physical_format, PhysicalFormat):
            raise TypeError("Expected PhysicalFormat object")

        if self.physical_format and not self._formats_match(
            physical_format, self.physical_format
        ):
            self.logger.warning(
                f"Overriding MITS DSK native format "
                f"({self.physical_format.cylinders}C x {self.physical_format.heads}H x "
                f"{self.physical_format.bytes_per_sector}B) with "
                f"({physical_format.cylinders}C x {physical_format.heads}H x "
                f"{physical_format.bytes_per_sector}B). "
                f"This is allowed for filesystem validation but may cause I/O errors."
            )

        self.physical_format = copy.deepcopy(physical_format)
        self.logger.debug(
            f"Physical format set: {physical_format.cylinders}C x {physical_format.heads}H"
        )

    def validate_for_opening(
        self, source: str, **_kwargs
    ) -> tuple[bool, Optional[str]]:
        """
        Validates whether a file is a valid MITS Altair .DSK format.

        Uses checksum validation on multiple sectors to detect format.

        Args:
            source: Path to the .DSK file.
            **_kwargs: Unused for MITS DSK driver.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not Path(source).exists():
            return False, f"File not found: {source}"

        try:
            size = Path(source).stat().st_size
            geom = self._geometry_for_size(size)
            if geom is None:
                return False, f"Unsupported MITS DSK image size: {size} bytes"
            tracks, spt, _system_tracks = geom

            # Only the two supported frame counts get this far. Recovery
            # probes may need the directory and linked frames near the end.
            with Path(source).open("rb") as f:
                data = f.read(tracks * spt * MITS_PHYSICAL_SECTOR_SIZE)

            if _native_system_tracks(data, spt) is not None:
                return True, None

            if spt == MITS_SECTORS_PER_TRACK:
                # 8": sample the standard validation tracks/sectors (unchanged).
                validation_count = sum(
                    1
                    for track in MITS_VALIDATION_TRACKS
                    for phys_sector in MITS_VALIDATION_SECTORS
                    if (track * spt + phys_sector + 1) * MITS_PHYSICAL_SECTOR_SIZE
                    <= len(data)
                    and self._validate_sector_checksum(
                        data[
                            (track * spt + phys_sector) * MITS_PHYSICAL_SECTOR_SIZE : (
                                track * spt + phys_sector + 1
                            )
                            * MITS_PHYSICAL_SECTOR_SIZE
                        ],
                        track,
                    )
                )
                min_count = MITS_VALIDATION_MIN_COUNT
            else:
                # Mini: validate the whole system (boot) track.
                validation_count = sum(
                    1
                    for phys_sector in range(spt)
                    if self._validate_sector_checksum(
                        data[
                            phys_sector * MITS_PHYSICAL_SECTOR_SIZE : (phys_sector + 1)
                            * MITS_PHYSICAL_SECTOR_SIZE
                        ],
                        0,
                    )
                )
                min_count = MITS_MINI_VALIDATION_MIN_COUNT

            if validation_count < min_count:
                return (
                    False,
                    f"MITS DSK checksum validation failed: only {validation_count} valid sectors found",
                )

            self.logger.info(
                f"MITS DSK format validated with {validation_count} valid checksums"
            )
            return True, None

        except Exception as e:
            return False, f"Error validating MITS DSK format: {e}"

    def validate_state_for_opening(self) -> tuple[bool, Optional[str]]:
        """
        Validates MITS DSK driver state after opening.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not hasattr(self, "image_data") or not self.image_data:
            return False, "MITS DSK driver has no image data"

        if self._geometry_for_size(len(self.image_data)) is None:
            return (
                False,
                f"Unsupported MITS DSK image size: {len(self.image_data)} bytes",
            )

        return True, None

    def write_sector(self, cylinder: int, head: int, sector: int, data: bytes) -> None:
        """
        Writes a logical sector using the selected track format.

        Args:
            cylinder: The cylinder number.
            head: The head number (must be 0).
            sector: The logical sector index (0-based, 0-31 for MITS).
            data: The 128-byte sector data to write.

        Raises:
            ValueError: If parameters are invalid or data size is incorrect.
        """
        self._require_cpm_framing()
        if not self.physical_format:
            raise ValueError("Physical format not set")

        if head != 0:
            raise ValueError(f"MITS DSK only supports head 0, got head {head}")

        if not (0 <= cylinder < self._tracks):
            # Without this, flush() slice-assigns past the end of the image,
            # silently appending a malformed blob (audit mits_dsk.py:488).
            raise ValueError(
                f"Invalid cylinder: {cylinder} (must be 0-{self._tracks - 1})"
            )

        if not (0 <= sector < self._sectors_per_track):
            raise ValueError(
                f"Invalid sector index: {sector} (must be 0-{self._sectors_per_track - 1})"
            )

        if len(data) != MITS_LOGICAL_SECTOR_SIZE:
            raise ValueError(
                f"Data size must be {MITS_LOGICAL_SECTOR_SIZE} bytes, got {len(data)}"
            )

        sector = self._physical_sector(cylinder, head, sector)
        sector_key = (cylinder, head, sector)
        self.modified_sectors[sector_key] = bytes(data)
        self.dirty = True

        if sector_key in self.sector_cache:
            del self.sector_cache[sector_key]

        self.logger.debug(f"Cached write for sector C:{cylinder} H:{head} S:{sector}")

    def _physical_sector(self, cylinder: int, head: int, sector: int) -> int:
        """Translate once at the driver boundary; caches use physical positions."""
        track_format = self.physical_format.get_track_format(cylinder, head)
        physical = (
            track_format.logical_to_physical_sector(sector) - track_format.id_start
        )
        if not 0 <= physical < self._sectors_per_track:
            raise ValueError(f"Invalid physical sector position: {physical}")
        return physical

    def _calculate_sector_checksums(self, sector_bytes: bytearray, track: int) -> bytes:
        """
        Calculates MITS-style checksums from the full 137-byte sector.

        Uses the same additive algorithm as _validate_sector_checksum so that
        sectors written by FatFloppy pass its own validation on re-open.

        Args:
            sector_bytes: The full 137-byte sector with data already inserted
                          but checksum area not yet set.
            track: Track number.

        Returns:
            Checksum bytes to write at the checksum area.
        """
        if track < self._system_tracks:
            # System tracks: checksum byte at [132] makes the validate sum zero.
            # Validate formula: SEED + sum([0:131]) - [0] - [1] - 2*[2] - [132] == 0
            # So: [132] = (SEED + sum([0:131]) - [0] - [1] - 2*[2]) & 0xFF
            partial = MITS_CHECKSUM_SEED
            for i in range(MITS_SYSTEM_TRACK_DATA_END):  # 0-130
                partial = (partial + sector_bytes[i]) & 0xFF
            partial = (partial - sector_bytes[0]) & 0xFF
            partial = (partial - sector_bytes[1]) & 0xFF
            partial = (partial - sector_bytes[2]) & 0xFF
            partial = (partial - sector_bytes[2]) & 0xFF
            checksum = partial & 0xFF
            # [131] = stop byte 0xFF, [132-136] = checksum copies
            return bytes(
                [MITS_STOP_BYTE] + [checksum] * (MITS_SYSTEM_TRACK_CHECKSUM_COUNT - 1)
            )
        else:
            # Data tracks: byte [4] is the additive checksum byte. The validator
            # accepts the sector iff (over payload = bytes[0:136], where byte
            # [135] is the 0xFF stop byte):
            #   SEED + sum(payload) - payload[0] - payload[1] - 2*payload[4] == 0
            # Solving for payload[4]:
            #   payload[4] = SEED + sum(bytes[0:136] except [4]) - byte[0] - byte[1]
            # Compute over the final sector (byte[135] = stop), excluding byte [4],
            # then set it in place on the mutable buffer (audit mits_dsk.py:538/541).
            total = MITS_CHECKSUM_SEED
            for i in range(MITS_DATA_TRACK_DATA_END):  # 0..134
                if i == 4:
                    continue
                total = (total + sector_bytes[i]) & 0xFF
            total = (total + MITS_STOP_BYTE) & 0xFF  # byte [135] in the final sector
            total = (total - sector_bytes[0]) & 0xFF
            total = (total - sector_bytes[1]) & 0xFF
            sector_bytes[4] = total & 0xFF
            # [135]=stop byte, [136]=end marker.
            return bytes([MITS_STOP_BYTE, MITS_END_MARKER])

    def _create_physical_format(self) -> None:
        """
        Creates the fixed PhysicalFormat for MITS Altair disks.
        """
        track_format = TrackFormat(
            track_start=0,
            track_end=self._tracks - 1,
            head_start=0,
            head_end=0,
            sectors_per_track=self._sectors_per_track,
            encoding=MITS_ENCODING,
            rate=MITS_RATE,
            interleave=1,
            bytes_per_sector=MITS_LOGICAL_SECTOR_SIZE,
            iam_present=False,
            gap3_bytes=MITS_GAP3_BYTES,
        )

        self.physical_format = PhysicalFormat(
            cylinders=self._tracks,
            heads=1,
            rpm=MITS_RPM,
            heads_inverted=False,
            bytes_per_sector=MITS_LOGICAL_SECTOR_SIZE,
            track_formats=[track_format],
        )

        self.logger.debug(
            f"Created MITS DSK physical format: {self._tracks}C x 1H "
            f"x {self._sectors_per_track}S"
        )

    def _extract_sector_data(self, sector_bytes: bytes, track: int, slot: int) -> bytes:
        """
        Extracts 128 bytes of data from a 137-byte physical sector.

        Args:
            sector_bytes: The 137-byte physical sector.
            track: The track number.
            slot: The physical position within the track.

        Returns:
            The 128-byte data portion.
        """
        if len(sector_bytes) < MITS_PHYSICAL_SECTOR_SIZE:
            self.logger.warning(f"Short sector on track {track}, padding")
            sector_bytes = sector_bytes.ljust(MITS_PHYSICAL_SECTOR_SIZE, b"\x00")

        # Native system images end partway through a track. DOS may leave
        # data frames in the boot area, while Timesharing BASIC extends past
        # the usual six tracks. Prefer an intact data header on mixed tracks.
        system = track < self._system_tracks
        if self.native_framing:
            if system:
                system = not valid_native_data_frame(
                    sector_bytes, track, (slot * 17) % self._sectors_per_track
                )
            elif sector_bytes[135] != MITS_STOP_BYTE:
                system = _native_boot_checksum(sector_bytes)

        if system:
            return bytes(
                sector_bytes[MITS_SYSTEM_TRACK_DATA_START:MITS_SYSTEM_TRACK_DATA_END]
            )
        else:
            return bytes(
                sector_bytes[MITS_DATA_TRACK_DATA_START:MITS_DATA_TRACK_DATA_END]
            )

    def _formats_match(self, fmt1: PhysicalFormat, fmt2: PhysicalFormat) -> bool:
        """
        Checks if two physical formats are equivalent.

        Args:
            fmt1: First format.
            fmt2: Second format.

        Returns:
            True if formats match.
        """
        return (
            fmt1.cylinders == fmt2.cylinders
            and fmt1.heads == fmt2.heads
            and fmt1.bytes_per_sector == fmt2.bytes_per_sector
            and fmt1.rpm == fmt2.rpm
        )

    def _reconstruct_physical_sector(
        self, old_sector: bytes, new_data: bytes, track: int, _sector: int
    ) -> bytes:
        """
        Reconstructs a 137-byte physical sector with new data.

        Args:
            old_sector: The original 137-byte sector (for metadata).
            new_data: The new 128-byte data to insert.
            track: The track number.
            sector: The sector index (0-31).

        Returns:
            The reconstructed 137-byte sector.
        """
        sector_data = bytearray(old_sector)

        if track < self._system_tracks:
            sector_data[MITS_SYSTEM_TRACK_DATA_START:MITS_SYSTEM_TRACK_DATA_END] = (
                new_data
            )
            sector_data[
                MITS_SYSTEM_TRACK_CHECKSUM_START:MITS_SYSTEM_TRACK_CHECKSUM_END
            ] = self._calculate_sector_checksums(sector_data, track)
        else:
            sector_data[MITS_DATA_TRACK_DATA_START:MITS_DATA_TRACK_DATA_END] = new_data
            sector_data[MITS_DATA_TRACK_CHECKSUM_START:MITS_DATA_TRACK_CHECKSUM_END] = (
                self._calculate_sector_checksums(sector_data, track)
            )

        return bytes(sector_data)

    @staticmethod
    def _geometry_for_size(size: int) -> Optional[tuple[int, int, int]]:
        """
        Maps a MITS .DSK file size to its on-disk geometry.

        Args:
            size: The file size in bytes.

        Returns:
            (tracks, sectors_per_track, system_tracks) for the 8" or 5.25" mini
            Altair geometry, or None for an unsupported frame count.
        """
        # Emulator padding (typically 96 or 80 bytes) is shorter than a
        # frame. Never trim entire tracks from a short 8" disk as mini padding.
        num_sectors = size // MITS_PHYSICAL_SECTOR_SIZE
        if num_sectors == MITS_TRACKS * MITS_SECTORS_PER_TRACK:
            return MITS_TRACKS, MITS_SECTORS_PER_TRACK, MITS_SYSTEM_TRACK_COUNT
        if num_sectors == MITS_MINI_TRACKS * MITS_MINI_SECTORS_PER_TRACK:
            return (
                MITS_MINI_TRACKS,
                MITS_MINI_SECTORS_PER_TRACK,
                MITS_MINI_SYSTEM_TRACK_COUNT,
            )
        return None

    def _has_extended_mini_boot_area(self) -> bool:
        """Some mini images use system framing on tracks 2 and 3 too.

        System data starts at byte 3 instead of 7. Require independent
        checksum evidence on both tracks, with no competing valid data
        frames, before changing the framing of a previously written image.
        """
        for track in range(
            MITS_MINI_SYSTEM_TRACK_COUNT, MITS_MINI_EXTENDED_SYSTEM_TRACKS
        ):
            valid = 0
            for sector in range(self._sectors_per_track):
                start = (
                    track * self._sectors_per_track + sector
                ) * MITS_PHYSICAL_SECTOR_SIZE
                frame = self.image_data[start : start + MITS_PHYSICAL_SECTOR_SIZE]
                if self._validate_sector_checksum(
                    frame, track, system_tracks=MITS_MINI_SYSTEM_TRACK_COUNT
                ):
                    return False
                if self._validate_sector_checksum(
                    frame, track, system_tracks=MITS_MINI_EXTENDED_SYSTEM_TRACKS
                ):
                    valid += 1
            if valid < MITS_MINI_VALIDATION_MIN_COUNT:
                return False
        return True

    def _validate_format(self) -> None:
        """
        Validates that the image data is in MITS DSK format and sets geometry.

        Raises:
            ValueError: If format validation fails.
        """
        actual_size = len(self.image_data)
        geom = self._geometry_for_size(actual_size)
        if geom is None:
            raise ValueError(f"Unsupported MITS DSK image size: {actual_size} bytes")

        self._tracks, self._sectors_per_track, self._system_tracks = geom
        native = _native_system_tracks(self.image_data, self._sectors_per_track)
        if native is not None:
            self._system_tracks = native
            self.native_framing = True
            self.dirty = False
        elif self._tracks == MITS_MINI_TRACKS and self._has_extended_mini_boot_area():
            self._system_tracks = MITS_MINI_EXTENDED_SYSTEM_TRACKS
        expected_size = (
            self._tracks * self._sectors_per_track * MITS_PHYSICAL_SECTOR_SIZE
        )

        if actual_size > expected_size:
            if self.native_framing:
                self._native_padding = bytes(self.image_data[expected_size:])
            self.logger.warning(
                f"Trimming {actual_size - expected_size} bytes of padding"
            )
            self.image_data = self.image_data[:expected_size]

    def _validate_sector_checksum(
        self,
        sector_bytes: bytes,
        track: int,
        *,
        system_tracks: int = MITS_SYSTEM_TRACK_COUNT,
    ) -> bool:
        """
        Validates a sector using MITS Altair checksum algorithm.

        Args:
            sector_bytes: The 137-byte sector.
            track: The track number.
            system_tracks: Number of system-framed tracks in the image.

        Returns:
            True if sector is valid.
        """
        if len(sector_bytes) < MITS_PHYSICAL_SECTOR_SIZE:
            return False

        try:
            if track < system_tracks:
                return _valid_cpm_boot_frame(sector_bytes, track)

            else:
                expected_track = track | MITS_TRACK_FLAG_MASK
                if sector_bytes[0] != expected_track:
                    return False

                if sector_bytes[2] not in (0x00, 0x01):
                    return False

                if sector_bytes[MITS_DATA_TRACK_CHECKSUM_START] != MITS_STOP_BYTE:
                    return False
                if sector_bytes[136] != MITS_END_MARKER:
                    return False

                payload = sector_bytes[:136]
                checksum = MITS_CHECKSUM_SEED
                for byte in payload:
                    checksum = (checksum + byte) & 0xFF

                checksum = (checksum - payload[0]) & 0xFF
                checksum = (checksum - payload[1]) & 0xFF
                chk = payload[4]
                checksum = (checksum - chk) & 0xFF
                checksum = (checksum - chk) & 0xFF

                return checksum == 0

        except Exception:
            return False
