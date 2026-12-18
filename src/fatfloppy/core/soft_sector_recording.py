"""Freeze a complete IBM soft-sector recording before reviewing a disk write."""

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from struct import unpack_from
from typing import Optional

from .drivers.imd import IMD_MODE_MAP, IMDImageDriver
from .drivers.img import IMGImageDriver
from .drivers.teledisk import TD0_FLAG_DELETED_DAM, TD0ImageDriver
from .filesystem_registry import FilesystemRegistry
from .filesystems.fat12_fs import FATVolumeInfo
from .filesystems.hdos_fs import HDOSLabelRecord
from .format_profile import FormatProfile
from .physical_format import PhysicalFormat, TrackFormat

DAM = 0xFB
DDAM = 0xF8
_EARLY_DOS = {"ibm_5.25_160k", "ibm_5.25_320k"}


def _profile(name: str) -> FormatProfile:
    from .drivers.greaseweazle import supports_physical_profile

    registry = FilesystemRegistry.get_all_formats()
    profile = registry.get(name)
    if (
        not profile
        or registry.get(profile.name) != profile
        or not supports_physical_profile(profile)
        or profile.get_filesystem_type() not in ("FAT12", "CPM", "HDOS")
        or len(profile.media_sizes) != 1
        or profile.physical_format.heads_inverted
    ):
        raise ValueError("Select a supported IBM soft-sector profile")
    return profile


def _check_boot_sector(data: bytes, profile: FormatProfile) -> None:
    bpb = FATVolumeInfo.from_bytes(data)
    if profile.get_filesystem_type() != "FAT12":
        if bpb.is_valid():
            raise ValueError("FAT boot sector conflicts with the selected profile")
        return
    geometry = profile.physical_format
    if (
        not bpb.is_valid()
        or bpb.total_sectors != geometry.total_sectors
        or bpb.num_heads != geometry.heads
        or bpb.sectors_per_track != geometry.get_sectors_per_track(0, 0)
        or bpb.bytes_per_sector != geometry.get_bytes_per_sector(0, 0)
    ):
        raise ValueError("FAT boot parameters do not confirm the recording layout")


def _check_early_dos(boot, fat1, fat2, profile):
    # DOS 1.x has no BPB. Verify its single-sector FAT layout without
    # inserting generated parameters into the original boot program.
    if (
        profile.name not in _EARLY_DOS
        or FATVolumeInfo.from_bytes(boot).is_valid()
        or fat1 != fat2
        # 320 KiB DOS 1.x uses 0xff as its media descriptor, so an
        # erased sector would otherwise pass both the header and copy checks.
        or len(set(fat1)) <= 1
        or fat1[:3] != bytes([profile.filesystem_config.media_descriptor, 0xFF, 0xFF])
    ):
        raise ValueError("The early DOS FAT copies do not confirm the selected layout")


def _check_hdos_label(data: bytes, profile: FormatProfile) -> None:
    geometry = profile.physical_format
    label = HDOSLabelRecord.from_bytes(data)
    if (
        not label.is_valid(geometry.total_sectors)
        or label.cluster_factor != profile.filesystem_config.cluster_factor
        or data[8] not in (0, 1)
    ):
        raise ValueError("Invalid HDOS label for this recording")
    # H37 has two possible cylinder counts. Require the HDOS 3 label fields
    # used for physical H37 edits. H47 has a single distinct HDOS geometry,
    # so a legacy label with no extension is also usable there.
    if geometry.cylinders == 77 and not any(data[10:17]) and not data[79]:
        return
    rgt, count, size, flags = unpack_from("<HHHB", data, 10)
    if (
        rgt != 10
        or count != geometry.total_sectors
        or size != geometry.bytes_per_sector
        or flags != (3 if geometry.cylinders == 80 else 1)
        or data[79] != geometry.get_sectors_per_track(0, 0)
    ):
        raise ValueError("HDOS label does not confirm the selected recording")


def _sector_ids(tf: TrackFormat) -> tuple[int, ...]:
    # The IBM codec handles rotation. Only software skew changes the ID
    # requested by the operating system for a logical sector.
    sequential = tuple(range(tf.id_start, tf.id_start + tf.sectors_per_track))
    ids = tuple(tf.sector_translation_table)
    if tuple(sorted(ids)) != sequential or (
        not tf.software_interleave and ids != sequential
    ):
        raise ValueError("Unsupported logical-to-physical sector mapping")
    return ids


@dataclass(frozen=True)
class SoftSectorTrack:
    """Parallel tuples in logical order, indexed by sector ID for the encoder."""

    cylinder: int
    head: int
    sector_ids: tuple[int, ...]
    data: tuple[bytes, ...]
    marks: tuple[int, ...]

    def payloads_by_id(self) -> dict[int, bytes]:
        return dict(zip(self.sector_ids, self.data))

    def marks_by_id(self) -> dict[int, int]:
        return dict(zip(self.sector_ids, self.marks))

    def _validate(self, cylinder: int, head: int, tf: TrackFormat) -> None:
        if (
            type(self.cylinder) is not int
            or type(self.head) is not int
            or (self.cylinder, self.head) != (cylinder, head)
            or self.sector_ids != _sector_ids(tf)
            or any(type(i) is not int for i in self.sector_ids)
            or not isinstance(self.data, tuple)
            or len(self.data) != tf.sectors_per_track
            or any(
                not isinstance(d, bytes) or len(d) != tf.bytes_per_sector
                for d in self.data
            )
            or not isinstance(self.marks, tuple)
            or len(self.marks) != tf.sectors_per_track
            or any(type(m) is not int or m not in (DAM, DDAM) for m in self.marks)
        ):
            raise ValueError(f"Invalid recording at cylinder {cylinder}, head {head}")


@dataclass(frozen=True)
class SoftSectorRecording:
    """The write consumes this snapshot and never rereads the source image."""

    profile_name: str
    tracks: tuple[SoftSectorTrack, ...]
    early_dos: bool = False
    _geometry: PhysicalFormat = field(init=False, repr=False)
    drive_size: str = field(init=False)

    def __post_init__(self):
        profile = _profile(self.profile_name)
        object.__setattr__(self, "_geometry", deepcopy(profile.physical_format))
        object.__setattr__(self, "drive_size", profile.media_sizes[0])

    @property
    def physical_format(self) -> PhysicalFormat:
        return deepcopy(self._geometry)

    def validate_for_write(self) -> None:
        """Recheck every address, payload and mark before accessing the drive."""
        profile = _profile(self.profile_name)
        geometry = self._geometry
        if (
            geometry != profile.physical_format
            or self.drive_size != profile.media_sizes[0]
            or not isinstance(self.tracks, tuple)
            or len(self.tracks) != geometry.cylinders * geometry.heads
        ):
            raise ValueError("Incomplete or incompatible soft-sector recording")
        for index, track in enumerate(self.tracks):
            if not isinstance(track, SoftSectorTrack):
                raise ValueError("Missing soft-sector track")
            c, h = divmod(index, geometry.heads)
            track._validate(c, h, geometry.get_track_format(c, h))
        if self.early_dos:
            _check_early_dos(*self.tracks[0].data[:3], profile)
        else:
            _check_boot_sector(self.tracks[0].data[0], profile)
        if profile.get_filesystem_type() == "HDOS":
            _check_hdos_label(self.tracks[0].data[9], profile)


def _archive_marks(
    driver, geometry: PhysicalFormat
) -> dict[tuple[int, int], tuple[int, ...]]:
    """Check the original headers before trusting a controller-selected profile."""
    from .drivers.greaseweazle import ibm

    if driver.recording_issue:
        raise ValueError(driver.recording_issue)
    if not ibm or len(driver.tracks) != geometry.cylinders * geometry.heads:
        raise ValueError("Archive does not contain the expected tracks")
    if isinstance(driver, IMDImageDriver):
        if driver.write_block_reason or driver.modified_sector_data:
            raise ValueError("Unresolved or duplicate IMD records")
    elif driver.sides != geometry.heads or driver.dos_allocation:
        raise ValueError("Incomplete or conflicting TD0 recording")

    result = {}
    for c in range(geometry.cylinders):
        for h in range(geometry.heads):
            track = driver.tracks.get((c, h))
            if not track or (track.cylinder, track.head) != (c, h):
                raise ValueError(f"Missing archive track at cylinder {c}, head {h}")
            tf = geometry.get_track_format(c, h)
            # IMD and TD0 encode the controller rate. Greaseweazle uses
            # half this value for FM. Do not infer a different spindle speed.
            rate = tf.rate * (2 if tf.encoding == "FM" else 1)
            rotation = ibm.sec_map(
                tf.sectors_per_track,
                tf.rotational_interleave,
                tf.cskew or 0,
                tf.hskew or 0,
                c,
                h,
            )
            order = [tf.id_start + index for index in rotation]
            if isinstance(driver, IMDImageDriver):
                if (
                    IMD_MODE_MAP.get(track.mode, ())[:2] != (rate, tf.encoding)
                    or track.sector_num_map != order
                    or track.num_sectors != len(order)
                    or (
                        track.has_cyl_map
                        and track.sector_cyl_map != dict.fromkeys(order, c)
                    )
                    or (
                        track.has_head_map
                        and track.sector_head_map != dict.fromkeys(order, h)
                    )
                ):
                    raise ValueError(
                        f"Incompatible IMD layout at cylinder {c}, head {h}"
                    )
            elif (
                driver.data_rate_kbps != rate
                or track.is_fm != (tf.encoding == "FM")
                or track.sector_order != order
                or any(
                    flags & ~TD0_FLAG_DELETED_DAM
                    for flags in track.sector_flags.values()
                )
            ):
                raise ValueError(f"Incompatible TD0 layout at cylinder {c}, head {h}")
            marks = []
            for index, sector_id in enumerate(_sector_ids(tf)):
                meta = driver.describe_sector(c, h, index)
                if (
                    meta.sector_id != sector_id
                    or meta.flags - {"compressed", "deleted"}
                    or driver.get_recorded_sector_size(c, h, index)
                    != tf.bytes_per_sector
                ):
                    raise ValueError(
                        f"Invalid archive sector at cylinder {c}, head {h}, ID {sector_id}"
                    )
                marks.append(DDAM if "deleted" in meta.flags else DAM)
            result[c, h] = tuple(marks)
    return result


def _image_layout(controller):
    driver = controller.driver
    if (
        not isinstance(driver, (IMGImageDriver, IMDImageDriver, TD0ImageDriver))
        or not driver.file_path
        or Path(driver.file_path).suffix.lower() in (".h8d", ".nsi")
        or getattr(driver, "dirty", False)
        or not controller.disk
        or controller.disk.driver is not driver
        or not controller.filesystem
        or not controller._detection_cached
    ):
        raise ValueError("Open a complete, saved IBM soft-sector image")
    profile = _profile(controller._cached_format_name)
    geometry = profile.physical_format
    if (
        geometry != controller.physical_format
        or geometry != controller.disk.physical_format
        or geometry != driver.physical_format
        or controller.filesystem.filesystem_type != profile.get_filesystem_type()
        or (
            isinstance(driver, IMGImageDriver)
            and len(driver.image_data) != geometry.total_bytes
        )
    ):
        raise ValueError("The image does not match the selected soft-sector profile")
    fs = controller.filesystem
    if fs.filesystem_type == "CPM" and (
        fs.dpb != profile.filesystem_config
        or fs.inferred_layouts
        or len(getattr(driver, "layout_candidates", ())) > 1
        or fs.get_validity_score() < fs.validity_threshold
    ):
        raise ValueError("Choose a confirmed CP/M layout before writing")
    marks = None
    if not isinstance(driver, IMGImageDriver):
        marks = _archive_marks(driver, geometry)
    boot = bytes(driver.read_sector(0, 0, 0))
    early_dos = (
        isinstance(driver, IMGImageDriver)
        and profile.name in _EARLY_DOS
        and not FATVolumeInfo.from_bytes(boot).is_valid()
    )
    if early_dos:
        if controller.selected_profile_name != profile.name:
            raise ValueError(
                "Reopen with the matching DOS 1.x drive profile before writing"
            )
        _check_early_dos(
            boot, driver.read_sector(0, 0, 1), driver.read_sector(0, 0, 2), profile
        )
        if not fs._verify_nobpb_structure(profile.filesystem_config):
            raise ValueError("The directory does not confirm the early DOS layout")
    else:
        _check_boot_sector(boot, profile)
    if fs.filesystem_type == "HDOS":
        _check_hdos_label(bytes(driver.read_sector(0, 0, 9)), profile)
    return profile, marks, early_dos


def soft_sector_image_format(controller) -> Optional[str]:
    """Check eligibility without reading the drive or changing the mounted image."""
    try:
        profile, _, _ = _image_layout(controller)
        return profile.name
    except (OSError, ValueError):
        return None


def soft_sector_image_recording(controller) -> SoftSectorRecording:
    """Include every sector, including reserved tracks and unused space."""
    profile, archive_marks, early_dos = _image_layout(controller)
    driver = controller.driver
    driver.check_image_version()
    geometry = profile.physical_format
    tracks = []
    for c in range(geometry.cylinders):
        for h in range(geometry.heads):
            tf = geometry.get_track_format(c, h)
            ids = _sector_ids(tf)
            data = tuple(
                bytes(driver.read_sector(c, h, sector))
                for sector in range(tf.sectors_per_track)
            )
            marks = archive_marks[c, h] if archive_marks else (DAM,) * len(ids)
            tracks.append(SoftSectorTrack(c, h, ids, data, marks))
    recording = SoftSectorRecording(profile.name, tuple(tracks), early_dos=early_dos)
    recording.validate_for_write()
    return recording
