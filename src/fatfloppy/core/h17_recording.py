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
                250,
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
        for start in range(0, n, 10):
            cylinder = start // (10 * geometry.heads)
            if sorted(self.order[start : start + 10]) != list(range(10)):
                raise ValueError(f"Invalid H17 sector order at cylinder {cylinder}")
            if self.tracks[start : start + 10] != bytes([cylinder]) * 10:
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
