"""Identify Heathkit hard-sector filesystems from the recorded bytes."""

import struct

from .h17_recording import H17_FORMATS, H17Recording
from .physical_format import PhysicalFormat

# Both stock Heath CP/M 2.2 disks in tests/resources/cpm_h17 contain
# this entire DPB followed immediately by the BIOS translation table.
# The table maps twenty 128-byte records to pairs in ten physical sectors.
_DPB = bytes.fromhex("14 00 03 07 00 5b 00 3f 00 c0 00 10 00 03 00")
_XLAT = bytes([1, 2, 9, 10, 17, 18, 5, 6, 13, 14, 3, 4, 11, 12, 19, 20, 7, 8, 15, 16])
_SYSTEM_BYTES = 3 * 10 * 256


def is_h17_drive(driver) -> bool:
    return (
        getattr(driver, "driver_category", None) == "physical"
        and getattr(driver, "h17_format", None) in H17_FORMATS
    )


def _h17_shape(geometry: PhysicalFormat) -> bool:
    return (
        geometry.cylinders in (40, 80)
        and geometry.heads in (1, 2)
        and geometry.bytes_per_sector == 256
        and geometry.total_sectors == geometry.cylinders * geometry.heads * 10
        and all(
            tf.encoding.upper() == "FM"
            and tf.sectors_per_track == 10
            and tf.bytes_per_sector == 256
            for tf in geometry.track_formats
        )
    )


def confirmed_cpm(data: bytes, geometry: PhysicalFormat) -> bool:
    """Require the matching BIOS in reserved tracks, never in a user file."""
    return (
        _h17_shape(geometry)
        and geometry.cylinders == 40
        and geometry.heads == 1
        and len(data) == geometry.total_bytes
        and _DPB + _XLAT in data[:_SYSTEM_BYTES]
    )


def confirmed_hdos(data: bytes, geometry: PhysicalFormat) -> bool:
    """Check the recorded HDOS layout before trusting its allocation map."""
    if not _h17_shape(geometry) or len(data) != geometry.total_bytes:
        return False
    # HDOS 3.02 Reference Manual, Appendix 13-E, pp. 13-129–130, 13-132.
    # LAB.VFL distinguishes two-sided 40-track and one-sided 80-track media
    # even though their raw lengths and allocation sizes are identical.
    label = data[9 * 256 : 10 * 256]
    rgt, sectors, size, flags = struct.unpack_from("<HHHB", label, 10)
    return (
        rgt == 10
        and sectors == geometry.total_sectors
        and size == 256
        and flags == (geometry.heads - 1) | (2 if geometry.cylinders == 80 else 0)
        and label[7] == sectors // 200
        and label[8] in (0, 1)
        and label[79] == 10
    )


def bios_cpm_config(disk):
    """Use the BIOS DPB only when the directory agrees with its mapping."""
    from .filesystems.cpm_fs import CPMFilesystem

    geometry = disk.physical_format
    if geometry.cylinders != 40 or geometry.heads != 1 or not _h17_shape(geometry):
        return None
    system = bytearray()
    for lba in range(_SYSTEM_BYTES // 256):
        sector = disk.inspect_sector(lba)
        if sector.info.flags or sector.data is None:
            return None
        system.extend(sector.data)
    if _DPB + _XLAT not in system:
        return None
    dpb = CPMFilesystem.create_config_from_params(
        {"bsh": 3, "off": 3, "skew": 4, "cks": 16}, geometry
    )
    if dpb:
        fs = CPMFilesystem(disk, config=dpb)
        if (
            fs.get_validity_score() >= fs.validity_threshold
            and not fs.unrecognized_slots
            and fs.has_consistent_file_allocations(bios_confirmed=True)
        ):
            return dpb
    return None


def detect_h17_capture(disk, driver):
    """Keep the drive's linear sector layout for both operating systems."""
    from .filesystems.cpm_fs import CPMFilesystem
    from .filesystems.hdos_fs import HDOSFilesystem

    recording = H17Recording.from_driver(driver)
    geometry = driver.physical_format
    disk.set_geometry(geometry)
    driver.h17_raw_export = False
    hdos = HDOSFilesystem(disk)
    if hdos.get_validity_score() >= hdos.validity_threshold:
        # The raw driver has no independent profile for 80 tracks on one
        # side. Its length also matches 40 tracks on two sides.
        driver.h17_raw_export = recording.format != "h17.80.ss" and confirmed_hdos(
            recording.data, geometry
        )
        return None, hdos.get_specific_config(), geometry
    config = bios_cpm_config(disk)
    if config:
        driver.h17_raw_export = True
    else:
        # Retain the same recovery view as an H17 image, including ambiguity.
        # A good directory score alone cannot authorize a physical write.
        cpm = CPMFilesystem(disk)
        if cpm.get_validity_score() >= cpm.validity_threshold:
            config = cpm.get_specific_config()
    return None, config, geometry


def can_write_h17(driver, filesystem) -> bool:
    """Require a matching recording, layout and complete, consistent catalog."""
    if (
        not is_h17_drive(driver)
        or not filesystem
        or filesystem.disk.driver is not driver
        or filesystem.disk.physical_format != driver.physical_format
    ):
        return False
    try:
        return valid_h17_catalog(H17Recording.from_driver(driver), filesystem)
    except (OSError, ValueError):
        return False


def valid_h17_catalog(recording: H17Recording, filesystem) -> bool:
    """Apply the same allocation checks to a physical capture and its edited copy."""
    from .filesystems.cpm_fs import CPMFilesystem
    from .filesystems.hdos_fs import HDOSFilesystem

    if not isinstance(filesystem, (HDOSFilesystem, CPMFilesystem)):
        return False
    geometry = filesystem.disk.physical_format
    try:
        if isinstance(filesystem, CPMFilesystem):
            config = bios_cpm_config(filesystem.disk)
            return (
                config is not None
                and not filesystem.inferred_layouts
                and filesystem.dpb == config
                and not any(recording.volumes)
            )
        if not confirmed_hdos(recording.data, geometry):
            return False
        filesystem._prepare_mutation()
        # DKH17V3, p. 7. Double-sided logical tracks alternate heads.
        # Only track zero has volume zero. This also preserves older images
        # that recorded the cylinder number on both heads.
        volume = filesystem.label.volume_number
        return recording.volumes == bytes(volume if t else 0 for t in recording.tracks)
    except (OSError, ValueError):
        return False
