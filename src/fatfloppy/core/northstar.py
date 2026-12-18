"""North Star Horizon .NSI sector dumps in controller track order."""

from typing import Optional

from .physical_format import PhysicalFormat, TrackFormat

# 35 tracks per side. The second side is stored back from cylinder 34
# through cylinder 0. Both operating systems address these as tracks 35–69.
NSI_SIZES = (35 * 10 * 256, 35 * 10 * 512, 70 * 10 * 512)


def northstar_geometry(size: int) -> PhysicalFormat:
    if size not in NSI_SIZES:
        raise ValueError("Unsupported North Star disk size")
    tracks = 70 if size == NSI_SIZES[2] else 35
    bps = 256 if size == NSI_SIZES[0] else 512
    return PhysicalFormat(
        cylinders=tracks,
        heads=1,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=bps,
        logical_view_sides=tracks // 35,
        read_only_image="IMG",
        track_formats=[
            TrackFormat(
                0,
                tracks - 1,
                0,
                0,
                10,
                "FM" if bps == 256 else "MFM",
                250,
                bytes_per_sector=bps,
                id_start=0,
                iam_present=False,
            )
        ],
    )


def is_northstar(geometry: Optional[PhysicalFormat]) -> bool:
    return (
        getattr(geometry, "read_only_image", None) == "IMG"
        and geometry.total_bytes in NSI_SIZES
    )


def has_cpm_marker(directory: bytes) -> bool:
    """Lifeboat BIOSes use a zero-length sixth entry for a format tag."""
    return (
        directory[0x50:0x58] in (b"FORMAT  ", b"DOUBLE-D", b"QUAD.CAP")
        and directory[0x58:0x5C] == bytes(4)
        and directory[0x5C] in (0x10, 0x90, 0xB0, 0xF0)
    )
