"""Distinguish North Star CP/M disk layouts before scoring their directories."""

from typing import Optional

from .northstar import NSI_SIZES, has_cpm_marker

# Lifeboat CP/M2 on North Star Disk, pp. 19, 21. The sixth NS-DOS
# directory slot contains a pseudo-file with the disk type at offset 5Ch.
# Marker -> (profile name, image bytes, CP/M allocation block shift).
NORTHSTAR_CPM_LAYOUTS = {
    0x10: ("cpm_5.25_northstar_sssd", NSI_SIZES[0], 3),
    0x90: ("cpm_5.25_northstar_ssdd_1k", NSI_SIZES[1], 3),
    0xB0: ("cpm_5.25_northstar_ssdd_2k", NSI_SIZES[1], 4),
    0xF0: ("cpm_5.25_northstar_dsdd", NSI_SIZES[2], 4),
}


def northstar_cpm_parameters(size: int, bsh: int) -> dict[str, int]:
    """Canonical DPB inputs for the Lifeboat and single-density BIOS layouts."""
    single_density = size == NSI_SIZES[0]
    return {
        "bsh": bsh,
        "off": 3 if single_density else 2,
        "skew": 1 if single_density else 5,
        "cks": 16,
    }


def northstar_cpm_layout(image: bytes) -> Optional[tuple[str, int, int]]:
    """Return a candidate. Both the image size and CP/M extents must agree."""
    if len(image) <= 0x5C:
        return None
    marker = image[0x5C]
    name = image[0x50:0x58]
    if has_cpm_marker(image):
        if name == b"DOUBLE-D" and marker not in (0x90, 0xB0):
            return None
        if name == b"QUAD.CAP" and marker != 0xF0:
            return None
    elif (
        b"Digital Research" in image[:64]
        # The 2.2b single-density BIOS has no FORMAT slot. Its embedded
        # DPB specifies 20 records per track and three reserved tracks.
        and bytes.fromhex("14 00 03 07 00 4f 00 3f 00 c0 00 10 00 03 00")
        in image[: 3 * 10 * 256]
    ):
        marker = 0x10
    else:
        return None

    return NORTHSTAR_CPM_LAYOUTS.get(marker)


def erased_system_tracks_match(disk, config) -> bool:
    """Prove Lifeboat's default D16 layout on an unlabelled data disk.

    Some CP/M Users' Group NSI captures have two entirely erased tracks
    instead of a FORMAT record. Reject even a valid D16 directory if another
    block size or sector permutation can account for the same disk.
    """
    from .filesystems.cpm_fs import CPMFilesystem

    image = disk.driver.image_data
    reserved = 2 * 10 * 512
    if len(image) != NSI_SIZES[1] or image[:reserved] != b"\xe5" * reserved:
        return False

    def matches(dpb):
        fs = CPMFilesystem(disk, config=dpb)
        return (
            fs.get_validity_score() >= fs.validity_threshold
            and not fs.unrecognized_slots
            and fs.has_consistent_file_allocations()
        )

    if not matches(config):
        return False
    for bsh in (3, 4):
        for skew in range(1, 10):
            if (bsh, skew) == (config.bsh, config.skew):
                continue
            other = CPMFilesystem.create_config_from_params(
                {"bsh": bsh, "skew": skew, "off": config.off}, disk.physical_format
            )
            if other and matches(other):
                return False
    return True
