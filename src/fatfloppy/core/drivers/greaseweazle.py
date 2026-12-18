import contextlib
import copy
import logging
import types
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar, Optional

from ..drive_activity import drive_activity
from ..drive_settings import DriveSettings, DriveSettingsError, temporary_drive_settings
from ..drivers.base_driver import DiskIODriver
from ..format_profile import FormatProfile
from ..h17_drive import H17Drive
from ..h17_mount import can_write_h17
from ..h17_recording import H17_FORMATS, H17Recording, h17_geometry
from ..mits_drive import MITSDrive
from ..mits_mount import can_write_mits
from ..mits_recording import MITS_FORMATS, MITSRecording
from ..northstar import (
    NORTHSTAR_FORMATS,
    is_northstar,
    northstar_geometry,
    northstar_track_detail,
)
from ..northstar_drive import NorthStarDrive
from ..northstar_mount import can_write_northstar, capture_bytes
from ..physical_format import PhysicalFormat, TrackFormat
from ..sectors import SectorMetadata
from ..utils.logging_config import get_logger

if TYPE_CHECKING:
    from ..soft_sector_recording import SoftSectorRecording

try:
    from greaseweazle import usb
    from greaseweazle.codec import codec
    from greaseweazle.codec.ibm import ibm
    from greaseweazle.tools import read, util
    from serial import SerialException

    from ..greaseweazle_transport import drive_intervals, open_board

    GREASEWEAZLE_AVAILABLE = True
except ImportError:
    GREASEWEAZLE_AVAILABLE = False
    util = None
    read = None
    ibm = None
    codec = None


MAX_DETECTION_TRACK_READS = 16
DEFAULT_REVS = 3
DEFAULT_RETRIES = 2
DEFAULT_SEEK_RETRIES = 0
FALLBACK_TICKS_MULTIPLIER = 0.2
DEFAULT_BPS = 512
DEFAULT_CYLINDERS = 80
DEFAULT_HEADS = 2
DEFAULT_RPM = 300
DEFAULT_INTERLEAVE = 1

MAX_CYLINDERS_3_5 = 84
MAX_CYLINDERS_5_25 = 84
MAX_CYLINDERS_8 = 80
MAX_DOUBLE_STEP_CYLINDERS = 40

DRIVE_LETTER_A = "A"
DRIVE_LETTER_B = "B"
# Greaseweazle treats PC drive letters and Shugart select lines differently.
VALID_DRIVE_LETTERS = [DRIVE_LETTER_A, DRIVE_LETTER_B, "0", "1", "2", "3"]

DRIVE_SIZE_3_5 = "3.5"
DRIVE_SIZE_5_25 = "5.25"
DRIVE_SIZE_8 = "8"
VALID_DRIVE_SIZES = [DRIVE_SIZE_3_5, DRIVE_SIZE_5_25, DRIVE_SIZE_8]

ENCODING_MFM = "MFM"
ENCODING_FM = "FM"
FORMAT_IBM_MFM = "ibm.mfm"
FORMAT_IBM_FM = "ibm.fm"
FORMAT_IBM_SCAN = "ibm.scan"
FORMAT_CUSTOM = "custom"

DEFAULT_RATE_MFM = 500

RPM_MEASUREMENT_CYLINDER = 2


logger = get_logger("GreaseweazleDriver")


def _double_step_geometry(pf: PhysicalFormat) -> bool:
    return pf.cylinders <= MAX_DOUBLE_STEP_CYLINDERS and pf.rpm == DEFAULT_RPM


def supports_physical_profile(
    profile: FormatProfile, *, double_step: bool = False
) -> bool:
    """Only offer layouts that explicitly use the driver's IBM sector codec."""
    pf = profile.physical_format
    return (
        profile.ibm_soft_sectored
        and pf is not None
        and not pf.read_only_image
        and all(tf.encoding in (ENCODING_FM, ENCODING_MFM) for tf in pf.track_formats)
        and (
            not double_step
            or (DRIVE_SIZE_5_25 in profile.media_sizes and _double_step_geometry(pf))
        )
    )


@dataclass(frozen=True)
class ScannedLayout:
    """Geometry observed before any fixed decoder can filter sectors."""

    encoding: str
    rate: int
    rpm: int
    id_start: int
    count: int
    size: int

    @classmethod
    def from_track(cls, track, cylinder: int, head: int) -> "ScannedLayout":
        mode = str(track.mode)
        if mode not in ("IBM FM", "IBM MFM") or not track.sectors:
            raise OSError("No IBM sector layout found")
        ids = set()
        size = len(track.sectors[0].dam.data)
        for sector in track.sectors:
            address = sector.idam
            if (
                address.crc != 0
                or (address.c, address.h) != (cylinder, head)
                or not 0 <= address.n <= 6
                or 128 << address.n != size
                or len(sector.dam.data) != size
                or sector.dam.mark not in (ibm.Mark.DAM, ibm.Mark.DDAM)
                or address.r in ids
            ):
                raise OSError("Unexpected or damaged IBM sector address, mark or size")
            ids.add(address.r)
        first = min(ids)
        if ids != set(range(first, first + len(ids))):
            raise OSError("Noncontiguous IBM sector IDs")
        # Both IBM encodings use Greaseweazle's half-bit clock.
        return cls(
            mode.removeprefix("IBM "),
            round(0.0005 / track.clock),
            round(60 / track.time_per_rev),
            first,
            len(ids),
            size,
        )

    def matches(self, pf: PhysicalFormat, cylinder: int, head: int) -> bool:
        tf = pf.get_track_format(cylinder, head)
        return self == ScannedLayout(
            tf.encoding,
            tf.rate,
            pf.rpm,
            tf.id_start,
            tf.sectors_per_track,
            tf.bytes_per_sector,
        )

    def geometry(self, cylinders: int, heads: int) -> PhysicalFormat:
        tf = TrackFormat(
            0,
            cylinders - 1,
            0,
            heads - 1,
            self.count,
            self.encoding,
            self.rate,
            bytes_per_sector=self.size,
            id_start=self.id_start,
        )
        return PhysicalFormat(cylinders, heads, self.rpm, False, self.size, [tf])


class _ScanDecoder:
    """A fresh IBM scan independent of the selected profile and its sector IDs."""

    def __init__(self, rpm: Optional[int]):
        self.rpm = rpm

    def decode_flux(self, cylinder, head, flux):
        definition = ibm.IBMTrack_ScanDef(FORMAT_IBM_SCAN)
        definition.rpm = self.rpm
        scan = definition.mk_track(cylinder, head)
        # The default scan omits the extended-density rate.
        scan.RATES = [*scan.RATES, 1000]
        scan.decode_flux(flux)
        return scan


def _recovered(sector) -> bool:
    # Fixed codecs retain missing sectors as CRC-bad filler.
    return (
        getattr(sector, "crc", None) == 0
        and getattr(sector.idam, "crc", None) == 0
        and getattr(sector.dam, "crc", None) == 0
    )


def create_greaseweazle_diskdef(
    physical_format: PhysicalFormat, logger_instance: logging.Logger
) -> Optional["codec.DiskDef"]:
    """
    Creates a Greaseweazle DiskDef object from a PhysicalFormat definition.

    This function translates the abstract PhysicalFormat used by this application
    into the specific DiskDef object required by the Greaseweazle library to
    understand the track layout of a disk.

    Args:
        physical_format: The format definition for the disk.
        logger_instance: The logger to use for recording creation progress.

    Returns:
        A Greaseweazle DiskDef object if creation is successful, otherwise None.
    """
    if not GREASEWEAZLE_AVAILABLE:
        logger_instance.error(
            "Cannot create diskdef: Greaseweazle library not available."
        )
        return None

    if not physical_format:
        logger_instance.warning("Cannot create diskdef: No physical format provided")
        return None

    logger_instance.debug("Creating Greaseweazle disk definition")
    try:
        disk_def = codec.DiskDef()
        disk_def.cyls = physical_format.cylinders
        disk_def.heads = physical_format.heads

        for tf in physical_format.track_formats:
            if tf.encoding == ENCODING_MFM:
                format_name = FORMAT_IBM_MFM
            elif tf.encoding == ENCODING_FM:
                format_name = FORMAT_IBM_FM
            else:
                raise ValueError(f"Unsupported encoding '{tf.encoding}'")

            track_def = ibm.IBMTrack_FixedDef(format_name)
            track_def.add_param("secs", str(tf.sectors_per_track))
            track_def.add_param("bps", str(tf.bytes_per_sector))
            track_def.add_param("rate", str(tf.rate))
            track_def.add_param("rpm", str(physical_format.rpm))
            if tf.software_interleave and sorted(tf.sector_translation_table) != list(
                range(tf.id_start, tf.id_start + tf.sectors_per_track)
            ):
                raise ValueError("Software interleave must map each sector ID once")
            track_def.add_param("interleave", str(tf.rotational_interleave))
            track_def.add_param("id", str(tf.id_start))
            track_def.add_param("iam", "yes" if tf.iam_present else "no")

            if tf.gap1_bytes is not None:
                track_def.add_param("gap1", str(tf.gap1_bytes))
            if tf.gap2_bytes is not None:
                track_def.add_param("gap2", str(tf.gap2_bytes))
            if tf.gap3_bytes is not None:
                track_def.add_param("gap3", str(tf.gap3_bytes))
            if tf.cskew is not None:
                track_def.add_param("cskew", str(tf.cskew))
            if tf.hskew is not None:
                track_def.add_param("hskew", str(tf.hskew))

            # A gap that fits 18 sectors can overrun a 21-sector track.
            # Greaseweazle otherwise increases the bit rate to squeeze it in.
            layout = ibm.IBMTrack_Fixed.from_config(
                track_def, tf.track_start, tf.head_start, warn_on_oversize=False
            )
            if layout.oversized and tf.gap3_bytes is not None:
                track_def.add_param("gap3", "auto")
                layout = ibm.IBMTrack_Fixed.from_config(
                    track_def, tf.track_start, tf.head_start, warn_on_oversize=False
                )
            if layout.oversized:
                raise ValueError("Track does not fit the specified RPM and bit rate")
            track_def.finalise()

            for c in range(tf.track_start, tf.track_end + 1):
                for h in range(tf.head_start, tf.head_end + 1):
                    disk_def.track_map[(c, h)] = track_def

        disk_def.finalise()
        logger_instance.info(
            f"Disk definition created: Cyls={disk_def.cyls}, Heads={disk_def.heads}"
        )
        return disk_def
    except Exception as e:
        logger_instance.error(f"Failed to create disk definition: {e}", exc_info=True)
        return None


class GreaseweazleDriver(DiskIODriver):
    """
    Disk I/O driver for Greaseweazle hardware.

    This driver interfaces with physical floppy drives via a Greaseweazle device,
    providing low-level track read/write operations translated to sector-based I/O.
    """

    driver_type: ClassVar[str] = "physical"
    driver_file_extensions: ClassVar[list[str]] = []
    driver_category: ClassVar[str] = "physical"
    driver_description: ClassVar[str] = "Greaseweazle physical drive interface"
    driver_priority: ClassVar[int] = 50

    def __init__(
        self,
        device_name: Optional[str] = None,
        drive: str = DRIVE_LETTER_A,
        drive_size: str = DRIVE_SIZE_3_5,
        *,
        double_step: bool = False,
        drive_settings: Optional[DriveSettings] = None,
        northstar_format: Optional[str] = None,
        h17_format: Optional[str] = None,
        mits_format: Optional[str] = None,
    ):
        """
        Initializes the GreaseweazleDriver.

        Args:
            device_name: Serial port of the Greaseweazle device. If omitted,
                         discovery requires exactly one candidate.
            drive: PC cable letter ("A", "B") or Shugart select ("0", "1", "2", "3").
            drive_size: The physical size of the drive ("3.5", "5.25", etc.).
            double_step: Read 40-track media in an 80-track 5.25" drive.

        Raises:
            ImportError: If the `greaseweazle` library is not installed.
        """
        super().__init__()
        self.logger.debug(f"Initializing GreaseweazleDriver for drive {drive}")

        if not GREASEWEAZLE_AVAILABLE:
            raise ImportError("Greaseweazle library not found")

        self.device_name: Optional[str] = device_name
        self.drive: str = drive
        self.drive_size: str = drive_size
        if double_step and drive_size != DRIVE_SIZE_5_25:
            raise ValueError('Double stepping requires a 5.25" drive')
        self.double_step = double_step
        self.drive_settings = drive_settings or DriveSettings()
        self.physical_format: Optional[PhysicalFormat] = None
        self.h17_format = h17_format
        self.northstar_format = northstar_format
        self.mits_format = mits_format
        self.mits_view = None
        self._hard_sectored = any(
            value is not None for value in (northstar_format, h17_format, mits_format)
        )
        if self.drive_settings.tg43 and mits_format != "mits.8":
            raise ValueError("Select an 8-inch MITS recording to use TG43")
        self._family = "Heathkit H17" if h17_format else "North Star"
        if mits_format is not None:
            size = DRIVE_SIZE_8 if mits_format == "mits.8" else DRIVE_SIZE_5_25
            if (
                northstar_format is not None
                or h17_format is not None
                or mits_format not in MITS_FORMATS
                or drive_size != size
            ):
                raise ValueError(
                    "Select one MITS Altair recording and its matching drive size"
                )
            self._family = "MITS Altair"
            self.image_data = b""
        if h17_format is not None:
            if (
                northstar_format is not None
                or drive_size != DRIVE_SIZE_5_25
                or h17_format not in H17_FORMATS
            ):
                raise ValueError('Select one supported H17 format and a 5.25" drive')
            if double_step and H17_FORMATS[h17_format][0] != 40:
                raise ValueError("H17 double stepping requires a 40-track disk")
            self.h17_volumes = self.h17_order = self.h17_tracks = b""
            self.image_data = b""
        self._recording_writable = False
        if northstar_format is not None:
            if (
                drive_size != DRIVE_SIZE_5_25
                or northstar_format not in NORTHSTAR_FORMATS
            ):
                raise ValueError(
                    'Select a supported North Star format and a 5.25" drive'
                )
            self.image_data = b""
        self._read_only = self._hard_sectored
        self._formatting = False
        self._motor_active = False
        self.write_block_reason: Optional[str] = None
        self.last_write_error: Optional[str] = None
        self._flush_progress: Optional[tuple[int, int]] = None
        self.verify_writes: bool = True
        self.uses_physical_heads: bool = northstar_format is None

        self.initialized: bool = False
        self.dirty_sectors: dict[tuple[int, int], dict[int, bytes]] = {}
        self.dirty_tracks: set[tuple[int, int]] = set()
        self._pending_marks: dict[tuple[int, int], dict[int, int]] = {}
        self.track_data: dict[tuple[int, int], dict[int, bytes]] = {}
        self._track_marks: dict[tuple[int, int], dict[int, int]] = {}
        self.sector_cache: dict[tuple[int, int, int], bytes] = {}

        self.usb: Optional[Any] = None
        self.drive_obj: Optional[Any] = None
        self.fmt_cls: Optional[codec.DiskDef] = None
        self.drive_ticks_per_rev: Optional[float] = None
        self.measured_rpm: Optional[int] = None
        self.spindle_rpm: Optional[float] = None
        self.using_custom_diskdef: bool = False
        self._probe_cache: Optional[
            dict[tuple, tuple[dict[int, bytes], dict[int, int]]]
        ] = None

    def close(self) -> None:
        """Closes the USB connection to the Greaseweazle device."""
        self._probe_cache = None
        self._clear_read_cache()
        if self.usb is not None:
            try:
                if hasattr(self.usb, "ser") and self.usb.ser:
                    self.usb.ser.close()
                    self.logger.debug("Closed Greaseweazle USB connection")
            except Exception as e:
                self.logger.warning(f"Error closing USB connection: {e}")
            finally:
                self.usb = None
                self._recording_writable = False
                self.initialized = False

    def _clear_read_cache(self) -> None:
        self.track_data.clear()
        self._track_marks.clear()
        self.sector_cache.clear()

    @property
    def allows_geometry_override(self) -> bool:
        """
        Hard-sectored media have an explicit, fixed recording.
        """
        return not self._hard_sectored

    @property
    def dirty(self) -> bool:
        """
        Indicates whether there are pending writes to flush.

        Returns:
            True if there are dirty tracks.
        """
        return bool(self.dirty_tracks)

    @property
    def has_embedded_geometry(self) -> bool:
        """
        Physical disks can be scanned to detect geometry.

        Returns:
            True as geometry can be detected.
        """
        return True

    @property
    def requires_initialization(self) -> bool:
        """
        Greaseweazle needs initialization to measure RPM.

        Returns:
            True as initialization is required.
        """
        return True

    @property
    def read_only(self) -> bool:
        """A narrow 80-track head cannot reliably replace a 40-track recording."""
        return self.double_step or self._read_only

    @read_only.setter
    def read_only(self, value: bool) -> None:
        self._read_only = value

    @property
    def supports_in_place_formatting(self) -> bool:
        """Never offer a full-track rewrite when double stepping."""
        return not self.double_step and not self._hard_sectored

    supports_new_image_creation: ClassVar[bool] = False

    @contextlib.contextmanager
    def formatting(self):
        """Allow full-track replacement only during explicit media formatting."""
        if self.read_only:
            raise PermissionError("Physical drive opened read-only")
        if self._hard_sectored:
            raise PermissionError(
                f"Use Write {self._family} Floppy to replace a recording"
            )
        if self._formatting or self.dirty_tracks:
            raise OSError("Cannot start a format with pending physical changes")
        self._formatting = True
        try:
            yield
        finally:
            self._formatting = False

    def run_track_batch(self, operation):
        """Keep the motor on across consecutive seeks, never across UI prompts."""
        if self._motor_active:
            return operation()
        self.initialize()
        if self._hard_sectored:
            # Browse, search and export a complete, immutable capture.
            return operation()
        return self._run_selected(operation)

    def _run_selected(self, operation):
        result = []

        def selected():
            self._motor_active = True
            try:
                result.append(operation())
            finally:
                self._motor_active = False

        try:
            with temporary_drive_settings(self.usb, self.drive_settings):
                util.with_drive_selected(selected, self.usb, self.drive_obj, motor=True)
        except DriveSettingsError as error:
            self.write_block_reason = str(error)
            raise
        if not result:
            raise OSError("Drive operation did not complete")
        return result[0]

    def flush(self) -> None:
        """
        Writes all buffered (dirty) sectors to the physical disk.

        Each dirty track is written as a whole. A track is only written once
        every one of its sectors is either freshly supplied by the caller or
        successfully read back from the media, so a transient read failure can
        never cause non-dirty sectors to be overwritten with codec filler.

        Raises:
            IOError: If any track could not be safely written (failed pre-read,
                failed write, or, when verify_writes is set, a read-back
                mismatch). Failed tracks are left dirty so they can be retried.
        """
        try:
            self._flush_tracks()
        except Exception as error:
            # Some filesystem APIs report only success/failure. Retain the
            # driver's specific cause until the pending write is resolved.
            self.last_write_error = str(error)
            raise
        finally:
            self._flush_progress = None
        self.last_write_error = None

    def _flush_tracks(self) -> None:
        if self.dirty_tracks and self.read_only:
            raise PermissionError("Physical drive opened read-only")
        if self.dirty_tracks and self.write_block_reason and not self._formatting:
            raise PermissionError(self.write_block_reason)
        if not self.initialized or not self.dirty_tracks:
            self.logger.debug("Nothing to flush: not initialized or no dirty tracks")
            return

        self.logger.debug(f"Flushing {len(self.dirty_tracks)} dirty tracks")
        if not self.fmt_cls and self.physical_format:
            self._create_and_set_custom_diskdef()

        if not self.using_custom_diskdef:
            raise OSError("No supported physical write codec")
        if self.measured_rpm != self.physical_format.rpm:
            raise OSError("Drive speed does not confirm the selected physical layout")

        self.run_track_batch(self._write_verified_tracks)

    def _write_verified_tracks(self) -> None:
        # Validate every affected track before changing any part of the medium.
        prepared = {}
        tracks = set(self.dirty_tracks)
        if not self._formatting:
            tracks.add((0, 0))
            # Identical boot tracks are common. Recheck at most one more
            # previously read track (often the directory) for a disk swap.
            for track_id, data in self.track_data.items():
                if data and track_id != (0, 0) and track_id not in self._pending_marks:
                    tracks.add(track_id)
                    break
        verify = self.verify_writes or self._formatting
        steps = 2 if verify else 1
        total = len(tracks) + steps * len(self.dirty_tracks)
        for done, (cylinder, head) in enumerate(sorted(tracks)):
            self._flush_progress = done, total
            drive_activity(f"Checking cylinder {cylinder}, head {head}", done, total)
            try:
                if (cylinder, head) in self.dirty_tracks:
                    prepared[cylinder, head] = self._prepare_track(cylinder, head)
                else:
                    self._preflight_track(cylinder, head)
            except Exception as error:
                raise OSError(
                    f"Pre-write scan failed for C:{cylinder} H:{head} ({error})"
                ) from error
        for index, ((cylinder, head), plan) in enumerate(prepared.items()):
            done = len(tracks) + steps * index
            self._flush_progress = done, total
            drive_activity(f"Writing cylinder {cylinder}, head {head}", done, total)
            try:
                self._flush_track(cylinder, head, *plan)
            except Exception as error:
                raise OSError(
                    f"Failed to flush C:{cylinder} H:{head} ({error})"
                ) from error

    def _inspect_track(self, cylinder: int, head: int):
        """Inspect all addresses and marks, including sectors a fixed codec drops."""
        track = self.scan_track(cylinder, head)
        return self._checked_track(track, cylinder, head)

    def _checked_track(self, track, cylinder: int, head: int):
        """Validate a raw decode without filtering unexpected addresses."""
        layout = ScannedLayout.from_track(track, cylinder, head)
        if not layout.matches(self.physical_format, cylinder, head):
            raise OSError("Observed sector layout or timing differs from the profile")
        tf = self.physical_format.get_track_format(cylinder, head)
        if len(track.iams) != int(tf.iam_present):
            raise OSError("Unexpected index address mark count")
        ids = [s.idam.r for s in track.sectors]
        template = self.fmt_cls.track_map.get((cylinder, head)).mk_track(cylinder, head)
        if ids != [s.idam.r for s in template.sectors]:
            raise OSError("Physical sector order differs from the write codec")
        marks = {s.idam.r: s.dam.mark for s in track.sectors}
        payloads = {s.idam.r: bytes(s.dam.data) for s in track.sectors if _recovered(s)}
        if (cylinder, head) == (0, 0):
            # An explicitly selected profile bypasses auto-detection. An
            # independently valid BPB must still agree before a normal edit.
            from ..filesystems.fat12_fs import FATVolumeInfo

            try:
                bpb = FATVolumeInfo.from_bytes(payloads[tf.id_start])
            except (KeyError, ValueError):
                bpb = None
            if (
                bpb
                and bpb.is_valid()
                and (
                    bpb.total_sectors != self.physical_format.total_sectors
                    or bpb.num_heads != self.physical_format.heads
                    or bpb.sectors_per_track != layout.count
                    or bpb.bytes_per_sector != layout.size
                )
            ):
                raise OSError("Boot parameters disagree with the selected layout")
        return payloads, marks

    def _preflight_track(self, cylinder: int, head: int):
        """Check the mounted contents before overlaying edits, never on read-back."""
        payloads, marks = self._inspect_track(cylinder, head)
        track_id = (cylinder, head)
        # A failed physical write may have changed *any* sector on that
        # track. Its complete buffered copy must remain usable for a retry.
        if not self._formatting and track_id not in self._pending_marks:
            for sector_id, original in self.track_data.get(track_id, {}).items():
                if payloads.get(sector_id) != original:
                    raise OSError(
                        "Disk contents changed or became unreadable. "
                        "Check that the original disk is in the drive before retrying."
                    )
        return payloads, marks

    def _prepare_track(self, cylinder: int, head: int):
        track_id = (cylinder, head)
        dirty = self.dirty_sectors[track_id]
        if self._formatting:
            tf = self.physical_format.get_track_format(cylinder, head)
            ids = range(tf.id_start, tf.id_start + tf.sectors_per_track)
            if dirty.keys() == set(ids):
                return dict(dirty), dict.fromkeys(ids, ibm.Mark.DAM), None
        original = self._preflight_track(cylinder, head)
        payloads, marks = original
        intended = {**payloads, **dirty}
        if intended.keys() != marks.keys():
            raise OSError("Unrecovered or unexpected sector IDs")
        return intended, self._pending_marks.get(track_id, marks), original

    def _flush_track(
        self,
        cylinder: int,
        head: int,
        intended: dict[int, bytes],
        marks: dict[int, int],
        original: Optional[tuple[dict[int, bytes], dict[int, int]]],
    ) -> None:
        """Keep all intended bytes and marks until the write has been verified."""
        track_id = (cylinder, head)
        written = False

        def write_track_wrapper():
            nonlocal written
            # A missed step after preflight can persist through readback and
            # falsely verify a write to an adjacent track. The scan performs
            # the final seek. Never seek again between that scan and writing.
            if original is None and self._formatting:
                # Only explicit full-track formatting accepts blank media.
                self.usb.seek(cylinder, head)
            elif self._inspect_track(cylinder, head) != original:
                raise OSError("Disk changed after the pre-write scan")
            self.dirty_sectors[track_id] = dict(intended)
            self._pending_marks[track_id] = marks
            self.track_data[track_id] = intended
            flux_list = self._convert_to_flux(cylinder, head)
            self.usb.write_track(
                flux_list=flux_list, cue_at_index=True, terminate_at_index=True
            )
            written = True

        self.run_track_batch(write_track_wrapper)
        if not written:
            raise OSError("Track write did not complete")

        if self.verify_writes or self._formatting:
            if self._flush_progress:
                done, total = self._flush_progress
                drive_activity(
                    f"Verifying cylinder {cylinder}, head {head}", done + 1, total
                )
            self._verify_track(cylinder, head, intended)

        self.dirty_sectors.pop(track_id)
        self._track_marks[track_id] = self._pending_marks.pop(track_id)
        self.dirty_tracks.discard(track_id)
        for sector in range(len(intended)):
            self.sector_cache.pop((cylinder, head, sector), None)

    def _verify_track(
        self, cylinder: int, head: int, intended: dict[int, bytes]
    ) -> None:
        """Independently rescan all addresses, marks and bytes after a write."""
        try:
            payloads, marks = self._inspect_track(cylinder, head)
        except Exception as error:
            raise OSError(f"verify failed: {error}") from error
        expected_marks = self._pending_marks.get((cylinder, head))
        if expected_marks is not None and marks != expected_marks:
            raise OSError("verify mismatch in sector data marks")
        if payloads != intended:
            raise OSError("verify mismatch in sector IDs or data")

    def get_format_requirements(self) -> dict:
        """
        Returns format requirements for Greaseweazle driver.

        Returns:
            Dictionary describing what format information is needed.
        """
        return {
            "needs_format_for_open": False,
            "needs_format_for_io": False,
            "can_derive_format": True,
            "preferred_detection_method": "auto",
        }

    def _connect(self):
        self.drive_obj = util.Drive()(self.drive)
        self.logger.debug(f"Opening USB device: {self.device_name or 'default'}")
        drive_activity(f"Connecting to Greaseweazle · drive {self.drive}")
        self.usb = open_board(self.device_name)
        # Reopening a profile must keep timing and pin overrides on this
        # port, even if the set of discoverable boards changes.
        port = getattr(self.usb, "port_name", None)
        if isinstance(port, str):
            self.device_name = port

    def initialize(self) -> None:
        """
        Connects to the Greaseweazle USB device and measures the drive's RPM.

        This method must be called before any read or write operations.
        It is called automatically by the first I/O operation if not done manually.
        """
        if not GREASEWEAZLE_AVAILABLE:
            self.logger.error("Cannot initialize: Greaseweazle library unavailable")
            return
        if self.initialized:
            self.logger.debug("Driver already initialized")
            return

        self._connect()
        if self._hard_sectored:
            self.write_block_reason = f"Unverified {self._family} filesystem"
            self.image_data = b""
            try:
                drive = self._recording_drive()
                capture = self._run_selected(drive.capture)
                if self.mits_format:
                    self.install_mits_capture(capture)
                elif self.h17_format:
                    self.image_data = capture.data
                    self.h17_volumes = capture.volumes
                    self.h17_order = capture.order
                    self.h17_tracks = capture.tracks
                else:
                    self.image_data = capture
                self.measured_rpm = drive.rpm
                self.drive_ticks_per_rev = drive.ticks
                self.spindle_rpm = 60 * self.usb.sample_freq / drive.ticks
                if not self.mits_format:
                    self.physical_format = drive.geometry
                self.initialized = True
            except Exception:
                self.close()
                raise
            return

        drive_activity(f"Measuring drive {self.drive} speed")

        self.logger.debug("Attempting to measure drive RPM")
        self.measured_rpm = None
        try:

            def measure_rpm():
                flux = self.usb.read_track(RPM_MEASUREMENT_CYLINDER)
                self.drive_ticks_per_rev = flux.ticks_per_rev
                rpm = self.usb.sample_freq * 60 / self.drive_ticks_per_rev
                for nominal in (300, 360):
                    if abs(rpm - nominal) <= nominal * 0.05:
                        self.measured_rpm = nominal
                        break

            with temporary_drive_settings(self.usb, self.drive_settings):
                util.with_drive_selected(measure_rpm, self.usb, self.drive_obj)
            self.logger.debug(f"RPM measured: ticks_per_rev={self.drive_ticks_per_rev}")
        except (
            usb.CmdError,
            SerialException,
            TimeoutError,
            DriveSettingsError,
        ) as error:
            # A missing index or loss of the board is not a measured speed.
            # Do not probe a guessed layout or report an empty disk as mounted.
            self.close()
            if isinstance(error, usb.CmdError) and error.code == usb.Ack.NoIndex:
                raise OSError(
                    f"No index pulse from drive {self.drive}. Insert a disk, "
                    "close the drive door and check the drive selection."
                ) from error
            raise OSError(f"Cannot read drive {self.drive}: {error}") from error
        except Exception as e:
            self.logger.warning(f"RPM measurement failed: {e}")
            self.drive_ticks_per_rev = FALLBACK_TICKS_MULTIPLIER * self.usb.sample_freq
            self.logger.debug(f"Defaulting to ticks_per_rev={self.drive_ticks_per_rev}")

        if self.measured_rpm:
            drive_activity(f"Drive {self.drive} · {self.measured_rpm} RPM")
        self.initialized = True
        self.logger.info(f"Driver initialized for drive {self.drive}")

    def install_mits_capture(self, recording: MITSRecording):
        """Expose 128-byte payloads through the same translation as a DSK."""
        if recording.format != self.mits_format:
            raise ValueError("MITS capture geometry changed")
        view = recording.view()
        self.mits_view = view
        self.image_data = recording.data
        self.physical_format = copy.deepcopy(view.physical_format)

    def _mits_snapshot(self):
        if not self.mits_view or not self.image_data:
            raise OSError("Reopen the MITS Altair disk to refresh its contents")
        return self.mits_view

    @property
    def native_framing(self):
        return bool(self.mits_view and self.mits_view.native_framing)

    @property
    def system_tracks(self):
        return self._mits_snapshot().system_tracks

    def read_frame(self, cylinder, sector):
        return self._mits_snapshot().read_frame(cylinder, sector)

    def native_frame_error(self):
        return self._mits_snapshot().native_frame_error()

    def _recording_drive(self):
        if self.mits_format:
            return MITSDrive(
                self.usb,
                self.mits_format,
                self.double_step,
                tg43=self.drive_settings.tg43,
            )
        if self.h17_format:
            return H17Drive(self.usb, self.h17_format, self.double_step)
        return NorthStarDrive(self.usb, self.northstar_format, self.double_step)

    def _hard_sector_firmware_error(self) -> Optional[str]:
        if (self.usb.major, self.usb.minor) < (1, 6):
            return (
                f"Greaseweazle firmware {self.usb.major}.{self.usb.minor} can only read "
                f"{self._family} disks. Writing requires firmware 1.6 or newer."
            )
        return None

    def enable_filesystem_writes(self, filesystem) -> None:
        if self._hard_sectored and self.initialized:
            if self.mits_format:
                confirmed = can_write_mits
            else:
                confirmed = can_write_h17 if self.h17_format else can_write_northstar
            self._recording_writable = False
            self.write_block_reason = f"Unverified {self._family} filesystem"
            if confirmed(self, filesystem):
                # A valid catalog and permission to write are separate facts.
                self.write_block_reason = self._hard_sector_firmware_error()
                self._recording_writable = (
                    not self.read_only and not self.write_block_reason
                )

    def apply_northstar_image(self, replacement: bytes) -> None:
        if not self.northstar_format:
            raise ValueError("Select a North Star recording")
        self._apply_recording(replacement)

    def apply_h17_image(self, replacement: bytes) -> None:
        if not self.h17_format:
            raise ValueError("Select a Heathkit H17 recording")
        self._apply_recording(replacement)

    def apply_mits_image(self, replacement: bytes) -> None:
        if not self.mits_format:
            raise ValueError("Select a MITS Altair recording")
        self._apply_recording(replacement)

    def _apply_recording(self, replacement: bytes) -> None:
        """Commit a verified filesystem edit to the same mounted medium."""
        if (
            not self.initialized
            or self.read_only
            or self.write_block_reason
            or not self._recording_writable
        ):
            raise PermissionError(
                f"Open a verified {self._family} filesystem with writes enabled"
            )
        if not isinstance(replacement, bytes) or len(replacement) != len(
            self.image_data
        ):
            raise ValueError(f"Invalid {self._family} replacement image")
        if self.mits_format:
            original = MITSRecording.from_driver(self)
            updated = replace(original, data=replacement)
            updated.validate_for_write()
            view = updated.view()
            if (
                view.native_framing != self.native_framing
                or view.system_tracks != self.system_tracks
            ):
                raise ValueError("Cannot change Altair framing during a file edit")
        elif self.h17_format:
            original = H17Recording.from_driver(self)
            updated = replace(original, data=replacement)
        else:
            original = capture_bytes(self)
            updated = replacement
        if original == updated:
            return
        drive = self._recording_drive()
        try:
            self._run_selected(lambda: drive.apply_changes(original, updated))
            if self.mits_format:
                self.install_mits_capture(updated)
        except Exception as error:
            # Never replay a partial change on close or export stale bytes as
            # a fresh disk. A new capture is the only safe recovery.
            self._recording_writable = False
            self.read_only = True
            self.image_data = b""
            self.mits_view = None
            self.write_block_reason = f"{error} {self._family} update incomplete. Reopen the disk to check its contents."
            raise OSError(self.write_block_reason) from error
        self.image_data = replacement

    def write_soft_sector_disk(
        self, recording: "SoftSectorRecording", *, confirm_overwrite: bool = False
    ) -> None:
        """Write a complete IBM recording to a separate, explicitly chosen drive."""
        from ..soft_sector_drive import SoftSectorWriter

        if (
            self.initialized
            or self.usb is not None
            or self.dirty
            or self._hard_sectored
        ):
            raise ValueError("Use a separate, unopened soft-sector target drive")
        if (
            self.double_step
            or self.read_only
            or self.write_block_reason
            or confirm_overwrite is not True
        ):
            raise PermissionError(
                "Confirm the soft-sector disk overwrite on a writable drive"
            )
        if not self.verify_writes:
            raise PermissionError("Whole-disk writing requires verification")
        writer = SoftSectorWriter(self, recording)
        try:
            self._connect()
            self._run_selected(writer.write_disk)
        except Exception as error:
            outcome = (
                "The target may be partially written."
                if writer.write_started
                else "No tracks written."
            )
            raise OSError(
                f"Soft-sector write did not complete. {outcome} {error}"
            ) from error
        finally:
            self.close()

    def write_northstar_disk(
        self, data: bytes, *, confirm_overwrite: bool = False
    ) -> None:
        """Replace a deliberately selected disk, including unrecorded media."""
        if (
            not self.northstar_format
            or not isinstance(data, bytes)
            or len(data) != NORTHSTAR_FORMATS[self.northstar_format]
        ):
            raise ValueError("Source image does not match the North Star recording")
        self._replace_recording(data, confirm_overwrite)

    def write_h17_disk(
        self, data: H17Recording, *, confirm_overwrite: bool = False
    ) -> None:
        """Write a complete H17 image to explicitly selected punched media."""
        if (
            not self.h17_format
            or not isinstance(data, H17Recording)
            or data.format != self.h17_format
        ):
            raise ValueError("Source image does not match the H17 recording")
        self._replace_recording(data, confirm_overwrite)

    def write_mits_disk(
        self, data: MITSRecording, *, confirm_overwrite: bool = False
    ) -> None:
        """Record all native frame bytes, never 128-byte payloads or padding."""
        if (
            not self.mits_format
            or not isinstance(data, MITSRecording)
            or data.format != self.mits_format
        ):
            raise ValueError("Source image does not match the MITS Altair recording")
        data.validate_for_write()
        self._replace_recording(data, confirm_overwrite)

    def _replace_recording(self, data, confirm_overwrite):
        if self.initialized or self.usb is not None:
            raise ValueError(f"Use a separate {self._family} target drive")
        if self.read_only or self.write_block_reason or confirm_overwrite is not True:
            raise PermissionError(
                f"Confirm the {self._family} disk overwrite before writing"
            )
        try:
            self._connect()
            if reason := self._hard_sector_firmware_error():
                raise PermissionError(reason)
            drive = self._recording_drive()
            try:
                self._run_selected(lambda: drive.write_disk(data))
            except Exception as error:
                message = (
                    "The target may be partially written."
                    if drive.write_started
                    else "No tracks written."
                )
                raise OSError(
                    f"{self._family} write did not complete. {message} {error}"
                ) from error
        finally:
            self.close()

    def prepare_for_format_application(
        self, format_info: dict
    ) -> tuple[bool, Optional[str]]:
        """
        Validates format compatibility for Greaseweazle driver.

        Args:
            format_info: Dictionary containing format parameters.

        Returns:
            Tuple of (is_ready, error_message).
        """
        has_format = any(
            k in format_info for k in ["format_name", "physical_format", "cylinders"]
        )

        if not has_format:
            return True, None

        from ..filesystem_registry import FilesystemRegistry

        if "physical_format" in format_info:
            pf = format_info["physical_format"]
        elif "format_name" in format_info:
            format_name = format_info["format_name"]
            all_formats = FilesystemRegistry.get_all_formats()
            profile = all_formats.get(format_name)
            if not profile or not profile.physical_format:
                return False, f"Unknown or invalid format name: {format_name}"
            if (
                self.drive_size not in profile.media_sizes
                or not supports_physical_profile(profile, double_step=self.double_step)
            ):
                return (
                    False,
                    f"Unsupported format for this physical drive: {format_name}",
                )
            pf = profile.physical_format
        elif "cylinders" in format_info:
            try:
                cylinders = format_info.get("cylinders", DEFAULT_CYLINDERS)
                heads = format_info.get("heads", DEFAULT_HEADS)
                sectors_per_track = format_info.get("sectors_per_track", 18)
                bytes_per_sector = format_info.get("bytes_per_sector", DEFAULT_BPS)
                encoding = format_info.get("encoding", ENCODING_MFM)
                rate = format_info.get("rate", DEFAULT_RATE_MFM)

                track_format = TrackFormat(
                    track_start=0,
                    track_end=cylinders - 1,
                    head_start=0,
                    head_end=heads - 1,
                    sectors_per_track=sectors_per_track,
                    encoding=encoding,
                    rate=rate,
                    interleave=DEFAULT_INTERLEAVE,
                    bytes_per_sector=bytes_per_sector,
                )
                pf = PhysicalFormat(
                    cylinders=cylinders,
                    heads=heads,
                    rpm=DEFAULT_RPM,
                    heads_inverted=False,
                    bytes_per_sector=bytes_per_sector,
                    track_formats=[track_format],
                )
            except Exception as e:
                return False, f"Invalid geometry parameters: {e}"
        else:
            return False, "No recognizable format information provided"

        if self.double_step and not _double_step_geometry(pf):
            return False, "Double stepping requires up to 40 cylinders at 300 RPM"
        if self.drive_size == DRIVE_SIZE_3_5 and pf.cylinders > MAX_CYLINDERS_3_5:
            return (
                False,
                f'Format has {pf.cylinders} cylinders, 3.5" drives support max {MAX_CYLINDERS_3_5}',
            )
        elif self.drive_size == DRIVE_SIZE_5_25 and pf.cylinders > MAX_CYLINDERS_5_25:
            return (
                False,
                f'Format has {pf.cylinders} cylinders, 5.25" drives support max {MAX_CYLINDERS_5_25}',
            )
        elif self.drive_size == DRIVE_SIZE_8 and pf.cylinders > MAX_CYLINDERS_8:
            return (
                False,
                f'Format has {pf.cylinders} cylinders, 8" drives support max {MAX_CYLINDERS_8}',
            )

        return True, None

    def _physical_sector_id(self, cylinder: int, head: int, logical_sector: int) -> int:
        """
        Maps a 0-based logical sector index to its on-disk IDAM id.

        Ordinary rotational interleave affects only the positions of IDs on
        the track. Software-interleaved CP/M profiles instead translate the
        requested logical sector to an ID on a sequential track.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            logical_sector: The 0-based logical sector index.

        Returns:
            The physical sector id (IDAM 'r') for that logical sector.
        """
        id_start = 1
        if self.physical_format:
            with contextlib.suppress(ValueError):
                tf = self.physical_format.get_track_format(cylinder, head)
                if tf.software_interleave:
                    return tf.logical_to_physical_sector(logical_sector)
                id_start = tf.id_start
        return id_start + logical_sector

    def describe_sector(self, cylinder: int, head: int, sector: int) -> SectorMetadata:
        """Resolve the ID without starting the drive or assuming cache misses are holes."""
        if self.mits_format:
            if not self.image_data:
                return SectorMetadata(
                    None, frozenset({"unreadable"}), "Reopen the MITS Altair disk"
                )
            return self._mits_snapshot().describe_sector(cylinder, head, sector)
        sector_id = self._physical_sector_id(cylinder, head, sector)
        if self.h17_format and self.physical_format:
            if not self.image_data:
                return SectorMetadata(
                    sector_id, frozenset({"unreadable"}), "Reopen the H17 disk"
                )
            self.physical_format.validate_chs(cylinder, head, sector)
            start = (cylinder * self.physical_format.heads + head) * 10
            slot = self.h17_order[start : start + 10].index(sector)
            return SectorMetadata(
                sector_id,
                detail=f"H17 volume {self.h17_volumes[start + sector]}, slot {slot} after index",
            )
        if self.northstar_format and self.physical_format:
            if not self.image_data:
                return SectorMetadata(
                    sector_id, frozenset({"unreadable"}), "Reopen the North Star disk"
                )
            return SectorMetadata(
                sector_id,
                detail=northstar_track_detail(
                    cylinder, self.physical_format.logical_view_sides
                ),
            )
        track = (cylinder, head)
        flags = set()
        if sector_id in self.dirty_sectors.get(track, {}):
            flags.add("modified")
        marks = self._pending_marks.get(track, self._track_marks.get(track, {}))
        mark = marks.get(sector_id)
        if mark is not None and mark == ibm.Mark.DDAM:
            flags.add("deleted")
        return SectorMetadata(sector_id, frozenset(flags))

    def read_sector(self, cylinder: int, head: int, sector: int) -> bytes:
        """
        Reads a single sector from the physical disk.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The 0-based logical sector index.

        Returns:
            The recovered sector data as a bytes object.

        Raises:
            IOError: If the sector could not be recovered.
        """
        self.logger.debug(f"Reading sector C:{cylinder} H:{head} LS:{sector}")
        self.initialize()
        if self.mits_format:
            return self._mits_snapshot().read_sector(cylinder, head, sector)
        if self._hard_sectored:
            pf = self.physical_format
            pf.validate_chs(cylinder, head, sector)
            if len(self.image_data) != pf.total_bytes:
                raise OSError(f"Reopen the {self._family} disk to refresh its contents")
            start = ((cylinder * pf.heads + head) * 10 + sector) * pf.bytes_per_sector
            return self.image_data[start : start + pf.bytes_per_sector]
        physical_id = self._physical_sector_id(cylinder, head, sector)
        track_id = (cylinder, head)

        # Read-your-writes: a buffered (not-yet-flushed) write wins over the
        # stale on-disk contents.
        pending = self.dirty_sectors.get(track_id)
        if pending is not None and physical_id in pending:
            self.logger.debug(f"Sector LS:{sector} served from pending write")
            return pending[physical_id]

        sector_key = (cylinder, head, sector)
        if sector_key in self.sector_cache:
            self.logger.debug(f"Sector {sector_key} found in cache")
            return self.sector_cache[sector_key]

        if physical_id not in self.track_data.get(track_id, {}):
            try:
                self._read_track(cylinder, head)
            except Exception as e:
                raise OSError(f"Failed to read sector {sector_key}") from e

        if track_id in self.track_data and physical_id in self.track_data[track_id]:
            data = self.track_data[track_id][physical_id]
            self.sector_cache[sector_key] = data
            self.logger.debug(f"Sector {sector_key} cached")
            return data

        raise OSError(f"Unreadable sector {sector_key} (physical ID {physical_id})")

    def set_physical_format(self, physical_format: PhysicalFormat) -> None:
        """
        Sets the physical disk format and recreates the Greaseweazle diskdef.

        Args:
            physical_format: The physical format to set.

        Raises:
            TypeError: If physical_format is not a PhysicalFormat object.
        """
        self.logger.debug("Setting physical format for Greaseweazle driver")
        if not isinstance(physical_format, PhysicalFormat):
            raise TypeError("physical_format must be a PhysicalFormat object")
        if self.mits_format:
            if self._mits_snapshot().physical_format != physical_format:
                raise ValueError("Cannot override the MITS Altair recording format")
            self.physical_format = copy.deepcopy(physical_format)
            return
        if self.h17_format:
            if physical_format != h17_geometry(self.h17_format):
                raise ValueError("Cannot override the H17 recording format")
            self.physical_format = copy.deepcopy(physical_format)
            return
        if self.northstar_format:
            if physical_format != northstar_geometry(
                NORTHSTAR_FORMATS[self.northstar_format]
            ):
                raise ValueError("Cannot override the North Star recording format")
            self.physical_format = copy.deepcopy(physical_format)
            return
        if is_northstar(physical_format):
            raise ValueError(
                "Select a North Star recording format when opening the drive"
            )
        if self.double_step and not _double_step_geometry(physical_format):
            raise ValueError("Double stepping requires up to 40 cylinders at 300 RPM")

        self.physical_format = copy.deepcopy(physical_format)

        self.fmt_cls = None
        self.using_custom_diskdef = False

        # Decoded sector data and pending writes were interpreted under the
        # previous geometry; discard them so they are not served or flushed
        # under the new format.
        if self.dirty_tracks:
            self.logger.warning(
                "Discarding %d dirty track(s) on physical format change",
                len(self.dirty_tracks),
            )
        self._clear_read_cache()
        self.dirty_sectors.clear()
        self.dirty_tracks.clear()
        self._pending_marks.clear()

        self._create_and_set_custom_diskdef()

        self.logger.info(
            f"Physical format set and diskdef recreated: "
            f"Cyls={physical_format.cylinders}, Heads={physical_format.heads}"
        )

    def validate_for_opening(
        self, _source: str, **kwargs
    ) -> tuple[bool, Optional[str]]:
        """
        Validates whether the Greaseweazle can be opened.

        Args:
            _source: Device name (can be None for auto-detection), unused.
            **kwargs: Must contain 'drive_letter' and 'drive_size'.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not GREASEWEAZLE_AVAILABLE:
            return False, "Greaseweazle library not installed"

        drive_letter = kwargs.get("drive_letter", self.drive)
        drive_size = kwargs.get("drive_size", self.drive_size)

        if drive_letter not in VALID_DRIVE_LETTERS:
            return (
                False,
                f"Invalid drive: {drive_letter}. Choose PC A or B, or Shugart 0, 1, 2 or 3.",
            )

        if drive_size not in VALID_DRIVE_SIZES:
            return (
                False,
                f"Invalid drive size: {drive_size}. Must be {', '.join(VALID_DRIVE_SIZES)}",
            )

        return True, None

    def validate_state_for_opening(self) -> tuple[bool, Optional[str]]:
        """
        Validates Greaseweazle driver state after opening.

        For physical drives, physical_format is not required at open time
        since it can be detected during I/O operations.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not GREASEWEAZLE_AVAILABLE:
            return False, "Greaseweazle library not available"

        return True, None

    def write_sector(self, cylinder: int, head: int, sector: int, data: bytes) -> None:
        """
        Writes a single sector to an in-memory buffer.

        The actual write to the physical disk is deferred until `flush()` is called.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The sector number.
            data: The sector data as a bytes object.
        """
        if self.read_only:
            raise PermissionError("Physical drive opened read-only")
        if self._hard_sectored:
            raise PermissionError(f"Raw {self._family} sector writes are disabled")
        if self.write_block_reason and not self._formatting:
            raise PermissionError(self.write_block_reason)
        if self.physical_format is None:
            raise ValueError("No physical format defined for writing")
        self.physical_format.validate_chs(cylinder, head, sector)
        tf = self.physical_format.get_track_format(cylinder, head)
        if len(data) != tf.bytes_per_sector:
            raise ValueError("Sector size differs from the selected physical format")
        self.logger.debug(
            f"Writing sector C:{cylinder} H:{head} LS:{sector}, {len(data)} bytes"
        )
        self.initialize()
        physical_id = self._physical_sector_id(cylinder, head, sector)
        track_id = (cylinder, head)
        self.dirty_sectors.setdefault(track_id, {})[physical_id] = bytes(data)
        self.dirty_tracks.add(track_id)
        sector_key = (cylinder, head, sector)
        if sector_key in self.sector_cache:
            del self.sector_cache[sector_key]
            self.logger.debug(f"Cleared cache for sector {sector_key}")

    def _convert_to_flux(self, cylinder: int, head: int) -> list[int]:
        """
        Converts sector data for a track into a flux stream for writing.

        Args:
            cylinder: The cylinder number of the track to convert.
            head: The head number of the track to convert.

        Returns:
            A list of integers representing the flux stream.

        Raises:
            ValueError: If no format is defined or the format is invalid.
        """
        self.logger.debug(f"Converting track C:{cylinder} H:{head} to flux")
        if not self.fmt_cls:
            if self.physical_format:
                self._create_and_set_custom_diskdef()
                if not self.fmt_cls:
                    raise ValueError("Failed to create disk definition for writing")
            else:
                raise ValueError("No format defined for writing")

        if not hasattr(self.fmt_cls, "track_map"):
            raise TypeError(f"Invalid DiskDef object: {type(self.fmt_cls)}")

        track_id = (cylinder, head)
        master_track = self._master_track(
            cylinder,
            head,
            self.dirty_sectors.get(track_id, {}),
            self._pending_marks.get(track_id, {}),
        )
        self.drive_ticks_per_rev = self.drive_ticks_per_rev or (
            (60.0 / self.physical_format.rpm) * self.usb.sample_freq
            if self.physical_format and self.physical_format.rpm
            else FALLBACK_TICKS_MULTIPLIER * self.usb.sample_freq
        )
        master_track.time_per_rev = self.drive_ticks_per_rev / self.usb.sample_freq
        wflux = master_track.flux_for_writeout(cue_at_index=True)

        return drive_intervals(wflux, self.drive_ticks_per_rev)

    def _master_track(
        self,
        cylinder: int,
        head: int,
        intended: dict[int, bytes],
        marks: dict[int, int],
    ):
        """Encode every address, mark and payload using the selected profile."""
        track_def = self.fmt_cls.track_map.get((cylinder, head))
        if not track_def:
            raise ValueError(f"No track definition for C:{cylinder} H:{head}")

        track = track_def.mk_track(cylinder, head)
        if {s.idam.r for s in track.sectors} != intended.keys():
            raise ValueError("Sector IDs do not match the write codec")
        for s in track.sectors:
            data = intended[s.idam.r]
            if len(data) != len(s.dam.data):
                raise ValueError("Sector size differs from the write codec")
            s.dam.data = data
            s.dam.mark = marks.get(s.idam.r, ibm.Mark.DAM)
            s.crc = s.idam.crc = s.dam.crc = 0

        return track.master_track()

    def _create_and_set_custom_diskdef(self) -> None:
        """
        Creates a Greaseweazle DiskDef from the current physical format and sets it for use.
        """
        self.logger.debug("Creating and setting custom disk definition")
        if not self.physical_format:
            self.logger.warning("No physical format to create diskdef")
            self.fmt_cls = None
            self.using_custom_diskdef = False
            return

        disk_def = create_greaseweazle_diskdef(self.physical_format, self.logger)
        if disk_def:
            self.fmt_cls = disk_def
            self.using_custom_diskdef = True
            self.logger.debug("Custom diskdef set successfully")
        else:
            self.fmt_cls = None
            self.using_custom_diskdef = False
            self.logger.error("Failed to set custom diskdef")

    @contextlib.contextmanager
    def probing(self):
        """Bound physical reads across all candidates in one detection pass."""
        self._probe_cache = {}
        try:
            yield
        finally:
            # Normal reads and verification must be able to retry failures.
            self._probe_cache = None

    def _read_track(self, cylinder: int, head: int) -> bool:
        """Read a track using the configured codec, or scan an unknown disk."""
        self.logger.debug(f"Attempting to read track C:{cylinder} H:{head}")
        self.initialize()
        track_id = (cylinder, head)
        if self.fmt_cls and self.using_custom_diskdef:
            fmt = (FORMAT_CUSTOM, None)
        else:
            fmt = (FORMAT_IBM_SCAN, None)

        cache = self._probe_cache
        if cache is not None:
            # Different filesystem candidates often use the same physical
            # track. Cache even incomplete and empty results during probing.
            key = (track_id, fmt)
            if fmt[0] == FORMAT_CUSTOM:
                tf = self.physical_format.get_track_format(cylinder, head)
                key += (
                    self.physical_format.rpm,
                    tf.encoding,
                    tf.rate,
                    tf.id_start,
                    tf.bytes_per_sector,
                    tf.sectors_per_track,
                    tf.rotational_interleave,
                    tf.iam_present,
                    tf.gap1_bytes,
                    tf.gap2_bytes,
                    tf.gap3_bytes,
                    tf.cskew,
                    tf.hskew,
                )
            if key in cache:
                self.track_data[track_id], self._track_marks[track_id] = cache[key]
                return bool(self.track_data[track_id])
            if len(cache) >= MAX_DETECTION_TRACK_READS:
                raise OSError("Physical track read limit reached during detection")
            cache[key] = {}, {}

        result = self._read_track_with_format(cylinder, head, fmt)
        if cache is not None and result:
            cache[key] = result, self._track_marks[track_id]
        return bool(result)

    def _decode_track(self, cylinder: int, head: int, format_name: str, fmt_cls=None):
        if self.double_step and not 0 <= cylinder < MAX_DOUBLE_STEP_CYLINDERS:
            raise ValueError("Double-step cylinder out of range")
        self.initialize()
        if self._flush_progress is None:
            action = "Scanning" if format_name == FORMAT_IBM_SCAN else "Reading"
            seek = f" (step to {cylinder * 2})" if self.double_step else ""
            drive_activity(f"{action} cylinder {cylinder}{seek}, head {head}")
        # Let Greaseweazle seek the physical cylinder, but match the original
        # cylinder IDs. Normalise a 360 RPM drive to 300 RPM for all PLL passes.
        tracks = util.TrackSet(f"c={cylinder}:h={head}")
        if self.double_step:
            tracks.step = 2
        if format_name == FORMAT_IBM_SCAN:
            fmt_cls = _ScanDecoder(
                DEFAULT_RPM if self.double_step else self.measured_rpm
            )
        args = types.SimpleNamespace(
            format=format_name,
            revs=DEFAULT_REVS,
            raw=False,
            fmt_cls=fmt_cls,
            tracks=tracks,
            retries=DEFAULT_RETRIES,
            seek_retries=DEFAULT_SEEK_RETRIES,
            reverse=False,
            adjust_speed=60 / DEFAULT_RPM if self.double_step else None,
            fake_index=None,
            hard_sectors=False,
            gen_tg43=False,
            drive=self.drive_obj,
            ticks=0,
            drive_ticks_per_rev=self.drive_ticks_per_rev,
        )
        result = None

        def read_track_wrapper():
            nonlocal result
            track_iter = util.TrackSet.TrackIter(args.tracks)
            next(track_iter)
            _, result = read.read_with_retry(self.usb, args, track_iter)

        self.run_track_batch(read_track_wrapper)
        return result

    def scan_track(self, cylinder: int, head: int):
        """Read fresh sector addresses, marks and payloads without adopting geometry."""
        decoded = self._decode_track(cylinder, head, FORMAT_IBM_SCAN)
        if decoded is None:
            raise OSError("No track scan returned")
        return decoded.track

    def _read_track_with_format(
        self, cylinder: int, head: int, format_tuple: tuple[str, Optional[int]]
    ) -> Optional[dict[int, bytes]]:
        """Recover sectors using the selected codec, keeping bad CRCs out of caches."""
        format_name, _ = format_tuple
        try:
            if format_name == FORMAT_IBM_SCAN:
                decoded = self._decode_track(cylinder, head, format_name)
                track = decoded.track
                ScannedLayout.from_track(track, cylinder, head)
                if not all(_recovered(s) for s in track.sectors):
                    return None
                if not self.physical_format:
                    self._update_physical_format(decoded, len(track.sectors))
                    self._create_and_set_custom_diskdef()
            else:
                fmt_cls = (
                    self.fmt_cls
                    if format_name == FORMAT_CUSTOM
                    else codec.get_diskdef(format_name)
                )
                track = self._decode_track(cylinder, head, format_name, fmt_cls)
            # On a retry for a missing sector, retain the original evidence
            # for any bytes already served from this track.
            track_id = (cylinder, head)
            data = self.track_data.setdefault(track_id, {})
            marks = self._track_marks.setdefault(track_id, {})
            for sector in track.sectors:
                if _recovered(sector) and sector.idam.r not in data:
                    sector_id = sector.idam.r
                    data[sector_id], marks[sector_id] = (
                        bytes(sector.dam.data),
                        sector.dam.mark,
                    )
            if data:
                return data
        except Exception as e:
            self.logger.warning(f"Track read error with format {format_tuple}: {e}")
        return None

    def _update_physical_format(self, dat: Any, num_sectors: int) -> None:
        """Use a complete scan as a provisional layout for unconfigured reads."""
        if (
            not hasattr(dat, "track")
            or not hasattr(dat.track, "mode")
            or not hasattr(dat.track, "clock")
            or len(dat.track.sectors) != num_sectors
        ):
            return
        layout = ScannedLayout.from_track(dat.track, dat.track.cyl, dat.track.head)
        cyls = MAX_DOUBLE_STEP_CYLINDERS if self.double_step else DEFAULT_CYLINDERS
        self.physical_format = layout.geometry(cyls, DEFAULT_HEADS)
