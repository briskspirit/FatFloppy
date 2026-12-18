"""A complete Heath hard-sector recording, separate from its filesystem."""

from dataclasses import dataclass
from pathlib import Path

from .physical_format import PhysicalFormat, TrackFormat

H17_FORMATS = {
    "h17.40.ss": (40, 1),
    "h17.40.ds": (40, 2),
    "h17.80.ss": (80, 1),
    "h17.80.ds": (80, 2),
}


def h17_geometry(recording: str) -> PhysicalFormat:
    if recording not in H17_FORMATS:
        raise ValueError("Unknown Heathkit H17 recording")
    cylinders, heads = H17_FORMATS[recording]
    return PhysicalFormat(
        cylinders=cylinders,
        heads=heads,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=256,
        track_formats=[
            TrackFormat(
                0,
                cylinders - 1,
                0,
                heads - 1,
                10,
                "FM",
                128,
                bytes_per_sector=256,
                id_start=0,
                iam_present=False,
            )
        ],
    )


def _format(cylinders, heads):
    return next(
        (name for name, shape in H17_FORMATS.items() if shape == (cylinders, heads)),
        None,
    )


@dataclass(frozen=True)
class H17Recording:
    """Data, volume and track bytes in H8D order. Order holds sector IDs
    in rotational order starting at the first sector hole after index.
    """

    format: str
    data: bytes
    volumes: bytes
    order: bytes
    tracks: bytes

    def __post_init__(self):
        geometry = h17_geometry(self.format)
        n = geometry.total_sectors
        if (
            not isinstance(self.data, bytes)
            or len(self.data) != n * 256
            or any(
                not isinstance(field, bytes) or len(field) != n
                for field in (self.volumes, self.order, self.tracks)
            )
        ):
            raise ValueError("Incomplete H17 recording")
        # DKH17 numbers double-sided tracks 0,1,2,3,... . Older images
        # made by FatFloppy used 0,0,1,1,... instead. Preserve either as
        # recorded, but reject mixed numbering and misplaced tracks.
        # heathkit.garlanger.com/software/library/Ultimeth/manuals/DKH17V3.pdf p. 7
        logical = geometry.heads == 2 and self.tracks[10] == 1
        for start in range(0, n, 10):
            cylinder = start // (10 * geometry.heads)
            if sorted(self.order[start : start + 10]) != list(range(10)):
                raise ValueError(f"Invalid H17 sector order at cylinder {cylinder}")
            number = start // 10 if logical else cylinder
            if self.tracks[start : start + 10] != bytes([number]) * 10:
                raise ValueError(f"Wrong H17 track number at cylinder {cylinder}")

    @classmethod
    def from_driver(cls, driver) -> "H17Recording":
        """Require real headers and complete data, never image-reader padding."""
        from .drivers.h17 import H17ImageDriver, _data_checksum

        if getattr(driver, "h17_format", None) in H17_FORMATS:
            if (
                driver.physical_format != h17_geometry(driver.h17_format)
                or not driver.image_data
            ):
                raise OSError("Incomplete H17 capture. Reopen the disk.")
            return cls(
                driver.h17_format,
                driver.image_data,
                driver.h17_volumes,
                driver.h17_order,
                driver.h17_tracks,
            )
        if not isinstance(driver, H17ImageDriver) or not driver.disk_format:
            raise ValueError("Expected a Heathkit H17 image or drive")
        fmt = _format(driver.disk_format.tracks, driver.disk_format.sides)
        count = driver.disk_format.tracks * driver.disk_format.sides * 10
        entries = driver.recorded_sector_keys()
        if (
            not fmt
            or driver.dirty
            or len(driver.sector_metadata) != count
            or len(entries) != count
        ):
            raise ValueError("Missing recorded H17 headers or checksums")
        volumes, tracks, order = bytearray(count), bytearray(count), bytearray(count)
        data = bytearray(count * 256)
        # In draft images the data fields are in slot order. In H17Disk v2
        # the SecM records are in slot order, the H8DB payload is in ID order.
        for slot, key in enumerate(entries):
            c, h, sector = key
            meta = driver.sector_metadata[key]
            start = meta.offset_to_data
            payload = driver.file_data[start : start + 256]
            if (
                not meta.is_valid()
                or start < 0
                or len(payload) != 256
                or (c, h) != divmod(slot // 10, driver.disk_format.sides)
                or meta.sector != sector
                or sector not in range(10)
                or meta.header_sync != 0xFD
                or meta.data_sync != 0xFD
                or _data_checksum(bytes([meta.volume, meta.track, sector]))
                != meta.header_checksum
                or _data_checksum(payload) != meta.data_checksum
            ):
                raise ValueError(
                    f"Invalid H17 sector or checksum at cylinder {c}, head {h}, sector {sector}"
                )
            order[slot] = sector
            lba = slot // 10 * 10 + sector
            volumes[lba] = meta.volume
            tracks[lba] = meta.track
            data[lba * 256 : (lba + 1) * 256] = payload
        return cls(fmt, bytes(data), bytes(volumes), bytes(order), bytes(tracks))

    def save(self, path: Path) -> None:
        from .drivers.h17 import H17ImageDriver
        from .utils.atomic_io import atomic_write

        cylinders, heads = H17_FORMATS[self.format]
        # The H17Disk spec has no Greaseweazle source code. Omit the optional
        # Parm block and identify the recorder in Prog instead.
        target = H17ImageDriver(str(path))
        target.metadata.program = "FatFloppy Greaseweazle H17"
        target._build_new_file(heads, cylinders, "capture", 0, capture=self)
        atomic_write(str(path), bytes(target.file_data))


def _raw_recording(controller):
    from .h17_mount import confirmed_cpm, confirmed_hdos

    driver = controller.driver
    geometry = controller.physical_format
    system = getattr(controller.filesystem, "filesystem_type", None)
    if not geometry or (geometry.cylinders, geometry.heads) not in H17_FORMATS.values():
        return None
    if driver.driver_type == "IMG" and Path(driver.file_path).suffix.lower() in {
        ".img",
        ".h8d",
        ".dsk",
    }:
        data = driver.image_data
    elif driver.driver_type == "H17" and not driver.has_recorded_headers:
        start = driver.h8d_block_offset
        data = driver.file_data[start : start + driver.h8d_block_length]
    else:
        return None
    if system == "HDOS" and confirmed_hdos(data, geometry):
        return data, data[9 * 256]
    if system == "CPM" and confirmed_cpm(data, geometry):
        return data, 0
    return None


def h17_image_format(controller):
    """Offer the write action only for an H17 image or an identified raw layout."""
    driver = controller.driver
    if (
        not driver
        or not getattr(driver, "file_path", None)
        or getattr(driver, "dirty", False)
    ):
        return None
    if driver.driver_type == "H17" and driver.has_recorded_headers:
        if driver.disk_format:
            return _format(driver.disk_format.tracks, driver.disk_format.sides)
    elif _raw_recording(controller):
        geometry = controller.physical_format
        return _format(geometry.cylinders, geometry.heads)
    return None


def h17_image_recording(controller) -> H17Recording:
    """Freeze a recording before the destructive-operation review."""
    fmt = h17_image_format(controller)
    if not fmt:
        raise ValueError("Open a complete Heathkit H17 image with a known layout")
    driver = controller.driver
    if driver.driver_type == "H17" and driver.has_recorded_headers:
        return H17Recording.from_driver(driver)
    data, volume = _raw_recording(controller)
    cylinders, heads = H17_FORMATS[fmt]
    # Raw images have no angular reference. Place ID zero after the two
    # short intervals. Only logical track zero has the boot volume.
    tracks = bytes(i // 10 for i in range(cylinders * heads * 10))
    return H17Recording(
        fmt,
        bytes(data),
        bytes(volume if c else 0 for c in tracks),
        bytes(range(10)) * (cylinders * heads),
        tracks,
    )
