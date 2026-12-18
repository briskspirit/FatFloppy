"""Freeze a complete IBM soft-sector recording before reviewing a disk write."""

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Optional

from .drivers.img import IMGImageDriver
from .filesystem_registry import FilesystemRegistry
from .filesystems.fat12_fs import FATVolumeInfo
from .format_profile import FormatProfile
from .physical_format import PhysicalFormat, TrackFormat

DAM = 0xFB
DDAM = 0xF8


def _profile(name: str) -> FormatProfile:
    from .drivers.greaseweazle import supports_physical_profile

    profile = FilesystemRegistry.get_all_formats().get(name)
    if (
        name != "ibm_5.25_360k"
        or not profile
        or profile.name != name
        or not supports_physical_profile(profile)
        or len(profile.media_sizes) != 1
        or profile.physical_format.heads_inverted
    ):
        raise ValueError("Select a supported IBM soft-sector profile")
    return profile


def _check_boot_sector(data: bytes, geometry: PhysicalFormat) -> None:
    bpb = FATVolumeInfo.from_bytes(data)
    if (
        not bpb.is_valid()
        or bpb.total_sectors != geometry.total_sectors
        or bpb.num_heads != geometry.heads
        or bpb.sectors_per_track != geometry.get_sectors_per_track(0, 0)
        or bpb.bytes_per_sector != geometry.get_bytes_per_sector(0, 0)
    ):
        raise ValueError("FAT boot parameters do not confirm the recording layout")


def _sector_ids(tf: TrackFormat) -> tuple[int, ...]:
    return tuple(range(tf.id_start, tf.id_start + tf.sectors_per_track))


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
        _check_boot_sector(self.tracks[0].data[0], geometry)


def _image_profile(controller) -> FormatProfile:
    driver = controller.driver
    if (
        not isinstance(driver, IMGImageDriver)
        or not driver.file_path
        or driver.dirty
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
        or len(driver.image_data) != geometry.total_bytes
    ):
        raise ValueError("The image does not match the selected soft-sector profile")
    _check_boot_sector(bytes(driver.image_data[: geometry.bytes_per_sector]), geometry)
    return profile


def soft_sector_image_format(controller) -> Optional[str]:
    """Check eligibility without reading the drive or changing the mounted image."""
    try:
        return _image_profile(controller).name
    except ValueError:
        return None


def soft_sector_image_recording(controller) -> SoftSectorRecording:
    """Include every sector, including reserved tracks and unused space."""
    profile = _image_profile(controller)
    driver = controller.driver
    driver.check_image_version()
    raw = bytes(driver.image_data)
    geometry = profile.physical_format
    tracks = []
    for c in range(geometry.cylinders):
        for h in range(geometry.heads):
            tf = geometry.get_track_format(c, h)
            ids = _sector_ids(tf)
            data = []
            for sector in range(tf.sectors_per_track):
                offset = geometry.chs_to_byte_offset(c, h, sector)
                data.append(raw[offset : offset + tf.bytes_per_sector])
            tracks.append(SoftSectorTrack(c, h, ids, tuple(data), (DAM,) * len(ids)))
    recording = SoftSectorRecording(profile.name, tuple(tracks))
    recording.validate_for_write()
    return recording
