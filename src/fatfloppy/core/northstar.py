"""North Star Horizon .NSI sector dumps in controller track order."""

from typing import Optional

from .physical_format import PhysicalFormat, TrackFormat

# 35 tracks per side. The second side is stored back from cylinder 34
# through cylinder 0. Both operating systems address these as tracks 35–69.
NSI_SIZES = (35 * 10 * 256, 35 * 10 * 512, 70 * 10 * 512)


# These are recording formats, independent of the operating system. FM
# double-sided dumps share their length with MFM single-sided dumps and
# are not one of the NSI layouts implemented here.
NORTHSTAR_FORMATS = {
    "northstar.fm.ss": NSI_SIZES[0],
    "northstar.mfm.ss": NSI_SIZES[1],
    "northstar.mfm.ds": NSI_SIZES[2],
}


def northstar_ch(logical_track: int, sides: int) -> tuple[int, int]:
    """Translate a sequential NSI track to the physical cylinder and head."""
    if sides not in (1, 2) or not 0 <= logical_track < 35 * sides:
        raise ValueError("North Star track outside the selected recording")
    return (logical_track, 0) if logical_track < 35 else (69 - logical_track, 1)


def northstar_track_detail(logical_track: int, sides: int) -> str:
    cylinder, head = northstar_ch(logical_track, sides)
    return f"North Star side {head + 1} · physical cylinder {cylinder}"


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
